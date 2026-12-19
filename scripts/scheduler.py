#!/usr/bin/env python
"""定时任务调度器（独立进程）

用法：
    python scripts/scheduler.py                     # 启动并运行到 SIGTERM/SIGINT
    python scripts/scheduler.py --list              # 打印已注册的调度计划后退出
    python scripts/scheduler.py --execution direct  # 强制 direct 执行模式

部署建议：
    - 与 Web 进程**分开**起（未开 SCHEDULER_EMBEDDED 时 Web 进程不触发调度）
    - 多实例：配置 REDIS_URL 后触发锁（SET NX）保证同一触发只被一个实例处理，
      可直接起多个进程；**未配置 REDIS_URL 时只应运行一个实例**（无分布式锁，
      多实例会重复触发）
    - queue 模式（有 REDIS_URL）下任务入队后由 worker 执行：重试/死信/状态查询
      复用任务队列机制，worker 需另行运行（scripts/worker.py）
    - 容器里用 `stop_grace_period` 给足时间：收到 SIGTERM 后不再触发新任务，
      等在途 direct 执行完成
"""

import argparse
import os
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask_server import config                            # noqa: E402
from flask_server.factory import create_core_app           # noqa: E402
from flask_server.module.scheduler import (                # noqa: E402
    Scheduler, schedule_registry,
)
from flask_server.task import auto_import_tasks            # noqa: E402
from flask_server.util import Logger                       # noqa: E402

# 与 worker.py 一致：只装配"配置 + DB"的最小 app，不加载 HTTP 路由/组件。
# 调度 handler 里仍可用 current_app / db.session；需要完整应用语义的能力请显式自建。
app = create_core_app()


def _print_schedules():
    print(f'已注册调度（{len(schedule_registry.names)}）：')
    for name in schedule_registry.names:
        spec = schedule_registry.get(name)
        if spec is not None:
            print(f'  - {name}: {spec.schedule.describe()}')


def main(argv=None):
    parser = argparse.ArgumentParser(description='定时任务调度器')
    parser.add_argument('--list', action='store_true',
                        help="打印已注册的调度计划后退出（不启动调度器）")
    parser.add_argument('--execution', choices=['auto', 'queue', 'direct'], default=None,
                        help=f'执行模式（默认 {config.scheduler_execution}：'
                             '有 REDIS_URL 用 queue，否则 direct）')
    args = parser.parse_args(argv)

    # 1) 发现任务与调度（flask_server/task/ 下建文件用 @scheduled 声明即注册）
    auto_import_tasks()
    _print_schedules()
    if args.list:
        return 0
    if not schedule_registry.names:
        # 与 worker.py 同一约定："没有活可干"不是故障，退出码 0。
        # 非零退出码会让 restart: on-failure / unless-stopped 的容器无限重启。
        Logger.warn('未注册任何调度计划：请在 flask_server/task/ 下用 @scheduled 声明；'
                    '本次以退出码 0 结束（避免容器重启循环）')
        print('没有可用调度，退出（退出码 0）。')
        return 0

    # 2) 启动调度器（配置错误 fail-fast：如 execution=queue 但未配置 REDIS_URL）
    scheduler = Scheduler(app=app, execution=args.execution)
    try:
        scheduler.start()
    except ValueError as e:
        Logger.error(f'调度器启动失败: {e}')
        return 1
    if not scheduler.running:
        # 理论上不可达（上面已检查 names）；防御性兜底
        Logger.warn('调度器未运行（无可用调度？），以退出码 0 结束')
        return 0
    snap = scheduler.status()
    print(f'执行模式：{snap["mode"]}  触发锁：{snap["lock"] or "none"}  环境：{config.app_env}')
    for name, info in snap['jobs'].items():
        print(f'  - {name}: {info["schedule"]}，下次触发 {info["next_fire"]}')

    # 3) 信号：优雅停止（容器 stop / Ctrl+C）
    def _handle(signum, frame):
        Logger.info(f'scheduler 收到信号 {signum}，准备停止（等在途任务完成）')
        scheduler.stop()

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)

    # 4) 运行直到被停止
    scheduler.run_forever()
    return 0


if __name__ == '__main__':
    sys.exit(main())
