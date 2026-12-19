# 定时任务示例（教学参考，不在工程运行路径内）
#
# 接入步骤：
#   1. 将本文件内容合并到 flask_server/task/（如 flask_server/task/cleanup.py）
#   2. 运行调度器：python scripts/scheduler.py（独立进程）
#      或开发时 SCHEDULER_EMBEDDED=true python server.py（内嵌 Web 进程）
#
# 要点：
#   - @scheduled 与 @task 共用 flask_server/task/ 的自动发现
#   - cron 与 every（秒）二选一；cron 按服务器本地时区求值
#   - handler 必须是无参函数
#   - 配置 REDIS_URL 后到点入队任务队列，由 worker 执行（重试/死信/状态复用任务队列）；
#     未配置时在调度器进程内直接执行（无重试）
#   - 多实例部署 + REDIS_URL：触发锁保证同一触发只被一个实例处理
#
# 详见 docs/scheduler.md

from flask_server.module.scheduler import scheduled


@scheduled('daily_report', cron='0 3 * * *')
def daily_report():
    """每天凌晨 3 点：生成日报（示例业务逻辑）"""
    # 可用 db.session / 现有 service；入队更重的子任务：
    # from flask_server.module.task_queue import enqueue_task
    # enqueue_task('send_report_email', ...)
    ...


@scheduled('cache_warmup', every=300)
def cache_warmup():
    """每 5 分钟：预热缓存（轻量幂等任务，适合 direct 模式）"""
    ...


# cron 语法速查（Vixie 子集）：
#   分 时 日 月 周
#   '0 3 * * *'      每天 03:00
#   '*/15 * * * *'   每 15 分钟
#   '0 9-17 * * 1-5' 工作日 9-17 点整点
#   '0 0 1 * *'      每月 1 日 00:00
#   '@daily'         别名，等价 '0 0 * * *'
# 日+周同时限制时为 OR 语义（crontab 经典行为）；
# 不可满足的表达式（如 '0 0 30 2 *'）在声明处直接报错。
