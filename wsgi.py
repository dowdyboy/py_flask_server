import os
import signal
import threading

from flask_server.wsgi import app
from flask_server import config
from flask_server.module import (
    start_embedded_scheduler, start_embedded_task_worker, start_protocol_servers,
    stop_protocol_servers,
)
from flask_server.util import Logger
from flask_server.util.banner import print_startup_banner
from waitress.server import create_server

socketio = app.socketio


# waitress 是纯 WSGI 服务器，不支持 WebSocket；启用 SocketIO 时给出明确警告
if socketio is not None:
    Logger.warn('SOCKETIO_ENABLED=true but waitress does not support WebSocket. '
                'WebSocket 请求将失效，请改用 server.py（eventlet/threading 模式）。')

# 优雅关闭超时（秒）：停止接收新连接后，等待在途请求完成的最长时间。
# 超时后强制退出，避免 keep-alive 空闲连接或卡死请求把进程永久挂住。
GRACEFUL_TIMEOUT = 15


# 内嵌任务消费者（TASK_WORKER_EMBEDDED=true 时由 main() 赋值，关闭时先停它）
_embedded_worker = None
# 内嵌调度器（SCHEDULER_EMBEDDED=true 时由 main() 赋值；关闭时最先停它：
# 调度任务可能用到 DB/Redis，必须在释放依赖之前停止触发）
_embedded_scheduler = None


def _cleanup_resources():
    """停止内嵌调度器/worker / 协议服务器 → 释放 DB 连接池 / Redis / 线程池（幂等，可被多次调用）"""

    # 内嵌调度器先停：不再触发新任务，等在途 direct 执行完成（任务可能用到 DB）
    global _embedded_scheduler
    if _embedded_scheduler is not None:
        try:
            _embedded_scheduler.stop()
            Logger.info('Embedded scheduler stopped')
        except Exception as e:
            Logger.warn(f'Embedded scheduler stop error: {e}')
        _embedded_scheduler = None

    # 内嵌任务在 Web 进程内执行：再停它，避免 DB 被 dispose 后仍在跑的任务报错
    global _embedded_worker
    if _embedded_worker is not None:
        try:
            _embedded_worker.stop()
            Logger.info('Embedded task worker stopped')
        except Exception as e:
            Logger.warn(f'Embedded task worker stop error: {e}')
        _embedded_worker = None

    # 先停止 TCP/UDP 协议服务器：处理中的 on_message 可能用到 DB/Redis，
    # 必须在关闭依赖之前停止消息入口，给在途消息一个完成窗口
    try:
        stop_protocol_servers()
        Logger.info('Protocol servers stopped')
    except Exception as e:
        Logger.warn(f'Protocol servers stop error: {e}')

    try:
        # db.engine 需要 app context（Flask-SQLAlchemy 3.x 内部用 current_app），
        # 而本函数只从信号处理器 / main() 的 finally / 看门狗线程调用，均无 app context。
        # 修复前直接调用会抛 RuntimeError("Working outside of application context")，
        # 被下面 except 吞掉后只打一条 "SQLAlchemy dispose error"，连接池实际从未释放。
        from flask_server.module import sqlalchemy
        db = sqlalchemy()
        if db is not None:
            with app.app_context():
                db.engine.dispose()
            Logger.info('SQLAlchemy engine disposed')
    except Exception as e:
        Logger.warn(f'SQLAlchemy dispose error: {e}')

    try:
        from flask_server.module import redis_cache
        if redis_cache is not None:
            redis_cache.close()
            Logger.info('Redis connection closed')
    except Exception as e:
        Logger.warn(f'Redis close error: {e}')

    try:
        from flask_server.util.async_task_util import AsyncTaskUtil
        AsyncTaskUtil.executor.shutdown(wait=False)
        Logger.info('AsyncTask executor shutdown')
    except Exception as e:
        Logger.warn(f'AsyncTask shutdown error: {e}')


def _graceful_exit(reason='graceful shutdown complete'):
    """清理依赖并立即退出。

    信号处理器里 sys.exit 会抛 SystemExit，可能被 WSGI 主循环吞掉导致进程不退，
    因此用 os._exit 确保立即退出（此时在途请求已 drain 或已超时）。
    """
    Logger.info(reason)
    _cleanup_resources()
    os._exit(0)


class _StopRequested(BaseException):
    """信号处理器抛出它，用来**打断** waitress 阻塞中的 select()。

    为什么不是直接 `server.close()`（旧实现）：
      select() 正轮询监听 socket 时，在信号处理器里把它 close 掉，
      主循环会立刻 `OSError: [Errno 9] Bad file descriptor`（PEP 475 对 EINTR
      的自动重试会拿已关闭的 fd 再 select 一次）。该异常穿出 `server.run()`，
      被当成"serve loop 崩溃"→ 日志写 crash、退出码 1、在途请求被 os._exit 掐断。

    抛异常是可靠跳出 select 的方式（与 KeyboardInterrupt 同理）：
    异常传播期间 PEP 475 不再重试，主循环干净退出，随后再做 drain。
    继承 BaseException 是刻意的——它不该被业务代码的 `except Exception` 吞掉。
    """


def _drain_in_flight(server, graceful_timeout=GRACEFUL_TIMEOUT):
    """停止 accept 并等在途请求处理完（最多 graceful_timeout 秒）。

    顺序很重要：
      1. `task_dispatcher.shutdown()`：不再派发新任务，等待正在执行的任务结束
         （waitress 默认只等 5s，这里显式传入自己的超时）；
      2. `server.close()`：关闭监听 socket 与所有连接（二次 shutdown 立即返回）。
    只有第 1 步真正完成了 drain 才能关连接，否则客户端会收到 RST。
    """
    dispatcher = getattr(server, 'task_dispatcher', None)
    if dispatcher is not None:
        try:
            dispatcher.shutdown(cancel_pending=True, timeout=graceful_timeout)
        except Exception as e:      # 清理失败不应阻断后续关闭
            Logger.warn(f'waitress task dispatcher shutdown error: {e}')
    try:
        server.close()
    except Exception as e:
        Logger.warn(f'waitress server close error: {e}')


def _install_signal_handlers(server, graceful_timeout=GRACEFUL_TIMEOUT):
    """注册 SIGTERM/SIGINT：打断主循环 → 停止 accept → 等在途请求完成 → 退出。

    实现要点：
      - 处理器只负责"标记 + 起看门狗 + 抛 _StopRequested"，**不**碰 server.close()：
        见 _StopRequested 的说明，在 select() 期间关 fd 会把优雅关闭变成崩溃退出；
      - drain 由 main() 在循环跳出后执行（_drain_in_flight），因此退出码是 0；
      - 看门狗线程在 graceful_timeout 后兜底强制退出，防止卡死请求挂住进程；
      - 二次信号（运维连按 Ctrl+C）立即退出，不等 drain。

    Returns:
        dict: 状态字典（'triggered' 表示已进入关闭流程），便于测试断言。
    """
    state = {'triggered': False}

    def _handler(signum, frame):
        if state['triggered']:
            Logger.warn(f'signal {signum} received again, forcing exit')
            _cleanup_resources()
            os._exit(0)
        state['triggered'] = True
        Logger.info(f'Graceful shutdown initiated (signal {signum}): '
                    f'stop accepting, drain in-flight requests up to {graceful_timeout}s')

        watchdog = threading.Timer(
            graceful_timeout,
            lambda: _graceful_exit(f'graceful shutdown timed out after {graceful_timeout}s, forcing exit'),
        )
        watchdog.daemon = True
        watchdog.start()
        # 打断 select()：main() 捕获它后进入 drain；若此时还没开始 serve，
        # 同样会在 main() 的 try 外层被捕获（见 main 的 except _StopRequested）。
        raise _StopRequested(signum)

    signal.signal(signal.SIGTERM, _handler)
    signal.signal(signal.SIGINT, _handler)
    return state


def _waitress_options():
    """waitress 启动参数（含代理头策略）。

    ⚠️ waitress 3 起 `clear_untrusted_proxy_headers` **默认 True**：未配置
    `trusted_proxy` 时会直接删除请求中的 `X-Forwarded-*`。这会让框架的
    `TRUSTED_PROXIES` + `CommonUtil.get_real_ip()` 逻辑彻底失效——置于反向代理之后时
    所有请求的 `remote_addr` 都是代理 IP，直接后果：
      - 限流按 IP 计数退化成一个全局桶（全站共享 60 次/分钟）
      - 审计日志/链路追踪记录的都是代理 IP
    这里显式关闭该清理：信任决策统一由 `get_real_ip` 按 `TRUSTED_PROXIES`（支持 CIDR）
    完成——来源不在可信列表时 XFF 一律被忽略，不会引入伪造风险。
    """
    return {
        'host': config.host,
        'port': config.port,
        'threads': config.thread_num,
        'clear_untrusted_proxy_headers': False,
    }


def main():
    """启动 waitress 生产服务器（单进程多线程）"""
    global _embedded_worker, _embedded_scheduler
    # waitress 是单进程多线程：必须显式传 worker_num=1，否则 _multi_worker 会去读
    # WORKER_NUM（.env.example 为 gunicorn 设的 4），误报一串"多 worker"告警
    print_startup_banner(worker_num=1)
    # 协议服务器随主进程启动（TCP_ENABLED / UDP_ENABLED 为 true 时生效）
    start_protocol_servers()
    # 内嵌任务消费者（TASK_WORKER_EMBEDDED=true；生产建议独立进程跑 scripts/worker.py）
    _embedded_worker = start_embedded_task_worker(app=app)
    # 内嵌调度器（SCHEDULER_EMBEDDED=true；生产建议独立进程跑 scripts/scheduler.py）
    _embedded_scheduler = start_embedded_scheduler(app=app)

    options = _waitress_options()
    server = create_server(app, **options)
    try:
        _install_signal_handlers(server)
        Logger.info(f'waitress serving on http://{config.host}:{config.port} '
                    f'(threads={config.thread_num}, graceful_timeout={GRACEFUL_TIMEOUT}s)')
        server.run()
    except _StopRequested:
        # 信号驱动的关闭：主循环已被打断，此刻起不再 accept 新连接。
        # 必须先把在途请求处理完再关连接，否则客户端收到 RST（滚动更新时表现为 502）。
        Logger.info(f'draining in-flight requests up to {GRACEFUL_TIMEOUT}s before closing')
        _drain_in_flight(server)
    except BaseException:
        # 服务循环异常退出：绝不能伪装成"优雅关闭"。此前用 try/finally 直接走
        # _graceful_exit()（内部 os._exit(0)），崩溃会变成退出码 0 + 日志写
        # "Graceful shutdown complete" + 无 traceback —— systemd Restart=on-failure /
        # K8s 重启策略都不会重启，排障时还会被日志误导。
        Logger.error('waitress serve loop crashed, exiting with code 1', exc_info=True)
        _cleanup_resources()
        os._exit(1)
    else:
        # 主循环自行返回（例如 CloseRequested 之外的空 map 场景）也要先 drain
        _drain_in_flight(server)
    _graceful_exit('Graceful shutdown complete')


if __name__ == '__main__':
    main()
