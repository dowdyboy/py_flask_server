"""waitress 生产入口（wsgi.py）测试：优雅关闭流程、drain、看门狗、二次信号。

关键回归点（对应实测缺陷）：不能在信号处理器里 `server.close()`——
select() 正轮询监听 socket 时关掉 fd 会抛 `OSError: [Errno 9] Bad file descriptor`
（PEP 475 会拿已关闭的 fd 重试），主循环随即走"崩溃"分支 exit(1)，在途请求被掐断。
现在的约定是：处理器只标记 + 起看门狗 + 抛 `_StopRequested` 打断主循环，
drain 由 main() 在循环跳出后执行。
"""

import importlib.util
import signal

import pytest


def _load_wsgi(monkeypatch):
    """以独立模块名加载 wsgi.py，避免与其它入口的同名模块冲突"""
    import os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location(
        'wsgi_entry_under_test', os.path.join(root, 'wsgi.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeServer:
    def __init__(self):
        self.closed = 0

    def close(self):
        self.closed += 1


class _FakeDispatcher:
    """替身 TaskDispatcher：记录 shutdown 参数，可注入异常"""

    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def shutdown(self, cancel_pending=True, timeout=5):
        self.calls.append((cancel_pending, timeout))
        if self.error is not None:
            raise self.error


class _FakeTimer:
    """替换 threading.Timer：只记录回调，不在测试中真的等 15 秒"""
    instances = []

    def __init__(self, interval, function):
        self.interval = interval
        self.function = function
        self.daemon = False
        self.started = False
        _FakeTimer.instances.append(self)

    def start(self):
        self.started = True


@pytest.fixture
def wsgi_mod(monkeypatch):
    _FakeTimer.instances = []
    mod = _load_wsgi(monkeypatch)
    monkeypatch.setattr(mod.threading, 'Timer', _FakeTimer)
    return mod


@pytest.fixture
def fake_executor(monkeypatch):
    """替换全局 AsyncTaskUtil.executor，避免真实 _cleanup_resources() 关闭生产线程池。

    真实线程池一旦 shutdown 就永久不可用，后续异步任务用例会全部失败。
    """
    from flask_server.util.async_task_util import AsyncTaskUtil

    class _FakeExecutor:
        def __init__(self):
            self.shutdown_calls = []

        def shutdown(self, wait=True):
            self.shutdown_calls.append(wait)

    fake = _FakeExecutor()
    monkeypatch.setattr(AsyncTaskUtil, 'executor', fake)
    return fake


def test_cleanup_resources_is_idempotent(wsgi_mod, fake_executor):
    """清理逻辑可重复调用且不抛异常（信号路径与正常退出路径都会调用）"""
    wsgi_mod._cleanup_resources()
    wsgi_mod._cleanup_resources()
    # 两次清理都应尝试释放线程池（wait=False：不阻塞关闭流程）
    assert fake_executor.shutdown_calls == [False, False]


def test_cleanup_stops_embedded_task_worker(wsgi_mod, fake_executor):
    """内嵌任务 worker 必须在释放 DB 之前停掉（否则在途任务会遇到已 dispose 的引擎）"""
    stopped = []

    class _FakeWorker:
        def stop(self, timeout=15):
            stopped.append(1)

    wsgi_mod._embedded_worker = _FakeWorker()
    wsgi_mod._cleanup_resources()
    assert stopped == [1]
    assert wsgi_mod._embedded_worker is None
    # 再清理一次不报错（幂等）
    wsgi_mod._cleanup_resources()
    assert stopped == [1]


def test_cleanup_survives_embedded_worker_stop_error(wsgi_mod, fake_executor):
    """内嵌 worker 停止失败不应中断后续清理（DB/Redis 仍要释放）"""
    class _BrokenWorker:
        def stop(self, timeout=15):
            raise RuntimeError('boom')

    wsgi_mod._embedded_worker = _BrokenWorker()
    wsgi_mod._cleanup_resources()
    assert wsgi_mod._embedded_worker is None


def test_waitress_options_keep_forwarded_headers(wsgi_mod, monkeypatch):
    """waitress 3 默认清除 X-Forwarded-*：必须显式关闭，否则 TRUSTED_PROXIES 逻辑失效。

    若被清除，代理后所有请求的 remote_addr 都是代理 IP：
    限流退化成全站共享一个桶、审计日志丢失真实来源。
    """
    monkeypatch.setattr(wsgi_mod.config, 'host', '0.0.0.0')
    monkeypatch.setattr(wsgi_mod.config, 'port', 8080)
    monkeypatch.setattr(wsgi_mod.config, 'thread_num', 7)
    options = wsgi_mod._waitress_options()

    assert options['clear_untrusted_proxy_headers'] is False
    assert options['host'] == '0.0.0.0'
    assert options['port'] == 8080
    assert options['threads'] == 7


def test_signal_handler_breaks_serve_loop_without_closing(wsgi_mod, monkeypatch):
    """SIGTERM：标记 + 起看门狗 + 抛 _StopRequested，**不**在处理器里 close。"""
    handlers = {}
    monkeypatch.setattr('signal.signal', lambda sig, h: handlers.__setitem__(sig, h))
    server = _FakeServer()

    state = wsgi_mod._install_signal_handlers(server, graceful_timeout=7)
    assert state['triggered'] is False
    assert signal.SIGTERM in handlers and signal.SIGINT in handlers

    with pytest.raises(wsgi_mod._StopRequested):
        handlers[signal.SIGTERM](signal.SIGTERM, None)

    assert state['triggered'] is True
    assert server.closed == 0, (
        '不能在信号处理器里 close：select() 正轮询该 fd，关闭会触发 EBADF → 退出码 1')
    timer = _FakeTimer.instances[-1]
    assert timer.started is True
    assert timer.interval == 7, '看门狗必须在优雅超时后兜底强制退出'
    assert timer.daemon is True, '看门狗线程不能阻止进程退出'


def test_drain_in_flight_waits_for_running_tasks(wsgi_mod):
    """drain：先让 dispatcher 用我们自己的超时等完在途任务，再关连接。"""
    server = _FakeServer()
    dispatcher = _FakeDispatcher()
    server.task_dispatcher = dispatcher

    wsgi_mod._drain_in_flight(server, graceful_timeout=9)

    assert dispatcher.calls == [(True, 9)], '必须传入 GRACEFUL_TIMEOUT，而不是 waitress 默认的 5s'
    assert server.closed == 1


def test_drain_in_flight_survives_errors(wsgi_mod):
    """dispatcher/close 抛异常不应阻止关闭流程（照常退出）"""
    server = _FakeServer()
    server.task_dispatcher = _FakeDispatcher(error=RuntimeError('dispatcher boom'))

    class _BrokenCloseServer(_FakeServer):
        def close(self):
            raise OSError('already closed')

    broken = _BrokenCloseServer()
    broken.task_dispatcher = _FakeDispatcher()

    wsgi_mod._drain_in_flight(server, graceful_timeout=3)
    wsgi_mod._drain_in_flight(broken, graceful_timeout=3)
    assert broken.closed == 0   # close 抛异常被吞掉，但流程继续


def test_watchdog_forces_exit_after_timeout(wsgi_mod, monkeypatch):
    """看门狗超时 → 记录原因并强制退出（防 keep-alive 空连接/卡死请求挂住进程）"""
    exit_codes = []
    handlers = {}
    monkeypatch.setattr(wsgi_mod.os, '_exit', lambda code: exit_codes.append(code))
    monkeypatch.setattr(wsgi_mod, '_cleanup_resources', lambda: None)
    monkeypatch.setattr('signal.signal', lambda sig, h: handlers.__setitem__(sig, h))

    wsgi_mod._install_signal_handlers(_FakeServer(), graceful_timeout=7)
    with pytest.raises(wsgi_mod._StopRequested):
        handlers[signal.SIGTERM](signal.SIGTERM, None)   # 触发关闭流程 → 创建看门狗
    timer = _FakeTimer.instances[-1]
    timer.function()                                # 模拟 drain 超时

    assert exit_codes == [0]


def test_second_signal_exits_immediately(wsgi_mod, monkeypatch):
    """二次信号（运维连按 Ctrl+C）→ 跳过 drain 立即退出"""
    handlers = {}
    monkeypatch.setattr('signal.signal', lambda sig, h: handlers.__setitem__(sig, h))
    cleaned = []
    monkeypatch.setattr(wsgi_mod, '_cleanup_resources', lambda: cleaned.append(1))
    monkeypatch.setattr(wsgi_mod.os, '_exit', lambda code: (_ for _ in ()).throw(SystemExit(code)))
    server = _FakeServer()

    handlers_state = wsgi_mod._install_signal_handlers(server, graceful_timeout=7)
    with pytest.raises(wsgi_mod._StopRequested):
        handlers[signal.SIGINT](signal.SIGINT, None)     # 第一次：进入关闭流程
    assert handlers_state['triggered'] is True

    with pytest.raises(SystemExit):
        handlers[signal.SIGINT](signal.SIGINT, None)  # 第二次：立即退出
    assert cleaned, '强制退出前仍应释放依赖（DB/Redis/协议服务器）'


def _stub_main(wsgi_mod, monkeypatch, server, cleaned, drained=None):
    """把 main() 的启动依赖全部替换掉，只保留"serve loop → 退出码"的判定逻辑"""
    drained = drained if drained is not None else []
    monkeypatch.setattr(wsgi_mod, 'create_server', lambda app, **kwargs: server)
    monkeypatch.setattr(wsgi_mod, 'print_startup_banner', lambda **kwargs: None)
    monkeypatch.setattr(wsgi_mod, 'start_protocol_servers', lambda: [])
    monkeypatch.setattr(wsgi_mod, 'start_embedded_task_worker', lambda app=None: None)
    monkeypatch.setattr(wsgi_mod, '_install_signal_handlers',
                        lambda server, graceful_timeout=15: {'triggered': False})
    monkeypatch.setattr(wsgi_mod, '_drain_in_flight',
                        lambda srv, graceful_timeout=15: drained.append(srv))
    monkeypatch.setattr(wsgi_mod, '_cleanup_resources', lambda: cleaned.append(1))
    exits = []

    def _fake_exit(code):
        # 真实 os._exit 不会返回：这里抛 SystemExit，避免 main() 继续往下走
        exits.append(code)
        raise SystemExit(code)

    monkeypatch.setattr(wsgi_mod.os, '_exit', _fake_exit)
    return exits


def test_main_exits_1_when_serve_loop_crashes(wsgi_mod, monkeypatch):
    """P0-3 回归：serve loop 崩溃必须 exit(1) + 打 traceback，不能伪装成优雅关闭 exit(0)"""
    class _CrashServer(_FakeServer):
        def run(self):
            raise RuntimeError('serve loop boom')

    cleaned = []
    exits = _stub_main(wsgi_mod, monkeypatch, _CrashServer(), cleaned)
    with pytest.raises(SystemExit):
        wsgi_mod.main()

    assert exits == [1], '崩溃必须以退出码 1 结束（systemd/K8s 才能按失败重启）'
    assert cleaned == [1], '崩溃退出前仍应释放依赖'


def test_main_exits_0_on_signal_and_drains(wsgi_mod, monkeypatch):
    """收到信号 → 主循环抛 _StopRequested → drain → 退出码 0（不再误判为崩溃）"""
    class _SignalServer(_FakeServer):
        def run(self):
            raise wsgi_mod._StopRequested(signal.SIGTERM)

    cleaned, drained = [], []
    exits = _stub_main(wsgi_mod, monkeypatch, _SignalServer(), cleaned, drained)
    with pytest.raises(SystemExit):
        wsgi_mod.main()

    assert exits == [0], '信号驱动的关闭必须 exit 0'
    assert len(drained) == 1, '退出前必须 drain 在途请求'
    assert cleaned == [1]


def test_main_exits_0_on_normal_shutdown(wsgi_mod, monkeypatch):
    """正常返回（例如连接全部关闭、loop 自己结束）→ drain 后优雅退出码 0"""
    class _NormalServer(_FakeServer):
        def run(self):
            return None

    cleaned, drained = [], []
    exits = _stub_main(wsgi_mod, monkeypatch, _NormalServer(), cleaned, drained)
    with pytest.raises(SystemExit):
        wsgi_mod.main()

    assert exits == [0]
    assert len(drained) == 1
    assert cleaned == [1]
