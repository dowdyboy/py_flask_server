from .sqlite import SQLite
from .simple_memory_cache import memory_cache
from .local_file_storage import local_file_storage
from .sqlalchemy import sqlalchemy_trans, init_SQLAlchemy, init_Migrate, sqlalchemy, get_migrate, in_app_context
from .container import get_db
from .redis_cache import redis_cache
from .tcp_server import tcp_server
from .udp_server import udp_server
from .object_storage import object_storage, StorageError
from .mqtt_server import mqtt_server
from .task_queue import (
    TaskQueueUnavailable, TaskNotFound, enqueue_task, get_task_queue,
    get_task_status, registry as task_registry, task_queue_stats,
)
from .task_worker import TaskWorker, start_worker
from .scheduler import (
    Scheduler, JobLock, CronSchedule, IntervalSchedule, ScheduledSpec, ScheduleRegistry,
    schedule_registry, scheduled, get_scheduler, start_scheduler, stop_scheduler,
)
from ..config import config

# 导出所有的功能模块
# 可使用已经有的模块，也可以自己写新的模块

__all__ = [
    'SQLite',
    'memory_cache',
    'local_file_storage',
    'sqlalchemy', 'sqlalchemy_trans', 'init_SQLAlchemy', 'init_Migrate', 'get_migrate', 'in_app_context',
    'get_db',
    'redis_cache',
    'tcp_server', 'udp_server',
    'object_storage', 'StorageError',
    'mqtt_server',
    'start_protocol_servers', 'stop_protocol_servers', 'start_embedded_task_worker',
    # 任务声明装饰器刻意不从这里导出：`task` 与子包 `flask_server.task` 同名，
    # 经 `from .module import *` 会在包属性上互相覆盖。规范写法：
    #   from flask_server.module.task_queue import task
    'task_registry', 'enqueue_task', 'get_task_status', 'get_task_queue',
    'task_queue_stats', 'TaskQueueUnavailable', 'TaskNotFound',
    'TaskWorker', 'start_worker',
    # 定时任务调度器（触发层；@scheduled 声明的计划在 task/ 下随任务一起自动发现）
    'Scheduler', 'JobLock', 'CronSchedule', 'IntervalSchedule', 'ScheduledSpec',
    'ScheduleRegistry', 'schedule_registry', 'scheduled',
    'get_scheduler', 'start_scheduler', 'stop_scheduler',
    'start_embedded_scheduler',
]


def start_protocol_servers():
    """启动配置启用的协议服务器（TCP/UDP），返回已启动的服务器名称列表。

    由入口（server.py / wsgi.py / wsgi_gunicorn.py）调用；
    处理器在 flask_server/handler/ 下注册（此处显式自动导入，不再依赖包导入副作用），
    无 on_message 处理器时告警不启动。
    """
    from ..util import Logger
    started: list = []
    # 回滚映射：名称 → 服务器实例（start 部分成功后逐个 stop 再上抛）。
    # 注解为 dict（值 Any）：三个服务器类无公共基类带 stop()，不注解时 mypy 推断为 object
    servers: dict = {'tcp': tcp_server, 'udp': udp_server, 'mqtt': mqtt_server}
    try:
        if not (config.tcp_enabled or config.udp_enabled or config.mqtt_enabled):
            return started
        # 0.8：`import flask_server` 不再加载 handler；协议服务器启动时显式扫描一次
        from ..handler import auto_import_handlers
        auto_import_handlers()
        if config.tcp_enabled and tcp_server.start():
            started.append('tcp')
        if config.udp_enabled and udp_server.start():
            started.append('udp')
        if config.mqtt_enabled:
            # amqtt 依赖缺失时 start() 抛 RuntimeError（fail-fast：用户显式启用了
            # 协议服务器，静默不监听比启动失败更危险）；回滚逻辑统一处理
            if mqtt_server.start():
                started.append('mqtt')
    except BaseException:
        # 部分成功不做回滚时，已监听的服务器会把异常抛给入口，
        # 进程带着"半启动"的协议服务器退出。先回滚已启动的再上抛。
        for name in started:
            servers[name].stop()
        Logger.error(f'protocol servers start failed, rolled back: {", ".join(started) or "none"}')
        raise
    if started:
        Logger.info(f'protocol servers started: {", ".join(started)}')
    return started


def stop_protocol_servers():
    """停止所有协议服务器（幂等；入口优雅关闭时调用，atexit 亦有兜底）"""
    mqtt_server.stop()
    tcp_server.stop()
    udp_server.stop()


def start_embedded_task_worker(app=None):
    """按 TASK_WORKER_EMBEDDED 在 Web 进程内启动任务消费者（开发/单进程便捷模式）。

    生产建议用独立进程 `python scripts/worker.py`：不占 Web 线程、可独立扩容重启。
    Returns:
        TaskWorker | None
    """
    from ..util import Logger
    if not config.task_worker_embedded:
        return None
    from ..task import auto_import_tasks
    from .task_worker import TaskWorker

    names = auto_import_tasks()
    if not names:
        Logger.warn('TASK_WORKER_EMBEDDED=true 但未注册任何任务（flask_server/task/）')
        return None
    if not config.redis_url:
        Logger.warn('TASK_WORKER_EMBEDDED=true 且未配置 REDIS_URL：使用进程内内存队列，'
                    '只有本进程入队的任务会被消费（多 worker 部署请改用 scripts/worker.py + Redis）')
    # 任务子系统的可用性问题不能拖死 Web 进程：Redis 配置了但启动瞬间不可达时，
    # get_task_queue() → RedisTaskQueue.__init__ 会抛 TaskQueueUnavailable。
    # 修复前该异常从 server.py / wsgi.py 的入口直接逃逸 → 进程退出 → 容器重启循环。
    # 这里降级为"不启动内嵌 worker 并明确告警"，HTTP 服务照常可用（与缓存降级策略一致）。
    from .task_queue import TaskQueueUnavailable
    try:
        return TaskWorker(app=app).start()
    except TaskQueueUnavailable as e:
        Logger.error('内嵌任务 worker 未启动（任务队列不可用），HTTP 服务继续运行：'
                     f'{e}')
        return None


def start_embedded_scheduler(app=None):
    """SCHEDULER_EMBEDDED=true 时在 Web 进程内启动调度器（开发/单进程便捷模式）。

    生产建议用独立进程 `python scripts/scheduler.py`：可独立扩容/重启，
    不与 Web 线程争资源；gunicorn 多 worker 更必须独立部署（每个 worker 都会
    触发，无 REDIS_URL 时没有锁去重）。

    Returns:
        Scheduler | None: 未启用 / 未注册任何调度 / 启动失败时返回 None
        （调度器问题绝不拖垮 Web 进程，与内嵌 worker 的降级策略一致）
    """
    from ..util import Logger
    if not config.scheduler_embedded:
        return None
    # 计划与任务同在 flask_server/task/ 下：自动导入时 @scheduled 一并注册
    from ..task import auto_import_tasks
    auto_import_tasks()
    if not schedule_registry.names:
        Logger.warn('SCHEDULER_EMBEDDED=true 但未注册任何调度计划'
                    '（flask_server/task/ 下用 @scheduled 声明）')
        return None
    try:
        return start_scheduler(app=app)
    except Exception as e:
        # 配置/启动失败（如 execution=queue 但未配置 REDIS_URL）不能拖垮 Web 进程：
        # 降级为"不启动并明确告警"，HTTP 服务照常可用
        Logger.error(f'内嵌调度器未启动，HTTP 服务继续运行：{e}')
        return None
