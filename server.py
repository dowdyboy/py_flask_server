# eventlet 的 monkey_patch 必须发生在任何 socket/Flask 导入之前，
# 因此这两行必须是本文件最先执行的代码（详见 flask_server/async_bootstrap.py）
from flask_server.async_bootstrap import prepare_async_mode

prepare_async_mode()

from werkzeug.serving import is_running_from_reloader
from flask_server.wsgi import app
from flask_server import config
from flask_server.module import (
    start_embedded_scheduler, start_embedded_task_worker, start_protocol_servers,
    stop_protocol_servers, stop_scheduler,
)
from flask_server.util.banner import print_startup_banner

socketio = app.socketio


def should_start_protocol_servers():
    """协议服务器是否应在当前进程启动。

    debug 模式启用 Werkzeug reloader：父进程（reloader 监督者）只负责监控文件变化
    并重启子进程，不提供 HTTP 服务（HTTP socket 以 FD 形式传给子进程，但协议服务器
    不走 FD 继承）。若父进程也调用 start_protocol_servers() 绑定 TCP/UDP 端口，
    子进程重新执行本文件时二次绑定会 EADDRINUSE 崩溃 → 无限重启循环。
    因此仅在非 debug 模式，或 reloader 子进程（真实服务进程）中启动。
    """
    if not config.debug:
        return True
    return is_running_from_reloader()


if __name__ == '__main__':
    # 启动服务（开发调试）
    # 单进程 dev server：显式 worker_num=1，避免读 WORKER_NUM 误报多 worker 告警
    print_startup_banner(worker_num=1)
    # 启动 TCP/UDP 协议服务器（TCP_ENABLED / UDP_ENABLED 为 true 时生效；
    # debug+reloader 模式下仅真实服务进程启动，避免父子进程端口冲突）
    if should_start_protocol_servers():
        start_protocol_servers()
    # 内嵌任务消费者（TASK_WORKER_EMBEDDED=true，开发便利；生产用 scripts/worker.py）
    start_embedded_task_worker(app=app)
    # 内嵌调度器（SCHEDULER_EMBEDDED=true，开发便利；生产用 scripts/scheduler.py）
    start_embedded_scheduler(app=app)

    try:
        # 启动服务（部署、支持websocket）
        if socketio is not None:
            socketio.run(app, host=config.host, debug=config.debug, port=config.port, allow_unsafe_werkzeug=True, )
        else:
            app.run(host=config.host, debug=config.debug, port=config.port)
    finally:
        # 退出时停止调度器与协议服务器（atexit 亦有兜底）
        stop_scheduler()
        stop_protocol_servers()
