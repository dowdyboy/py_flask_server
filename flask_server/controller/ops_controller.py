"""运维状态端点：任务队列与调度器的只读 HTTP 视图。

- GET /api/v1/ops/queue      任务队列统计（后端类型、stream 名、ready/pending/delayed/dead）
- GET /api/v1/ops/scheduler  调度器状态快照（运行状态、执行模式、触发锁、每个计划的
                             下次触发/上次结果/运行次数）
- GET /api/v1/ops/mqtt       MQTT broker 状态快照（连接数/订阅数/retained 数；未运行时
                             返回 running=False + 说明）

鉴权跟随全局约定：AUTH_ENABLED=true 时拦截器要求 /api/ 下未豁免路径携带有效
token（ops 不在豁免列表里，自动受保护）；AUTH_ENABLED=false 时服务整体开放
（与 /metrics 同约定）。两个端点都是只读的，不触发任何任务。

调度器通常跑在独立进程（scripts/scheduler.py）：本进程未启动调度器时，
/scheduler 返回 running=False + 已注册的计划清单 + 说明，而不是报错。
"""

from flask.views import MethodView
from flask_smorest import Blueprint

from ..config import config
from ..module import (TaskQueueUnavailable, get_scheduler, get_task_queue, mqtt_server,
                      schedule_registry)
from ..schema import GraceResultSchema
from ..util import GraceResult

blp = Blueprint('ops', 'ops', url_prefix='/api/v1/ops', description='运维状态（只读）')


@blp.route('/queue')
class QueueStatsView(MethodView):
    @blp.response(200, GraceResultSchema)
    @blp.doc(security=[{'XAuthToken': []}])
    @blp.alt_response(401, schema=GraceResultSchema,
                      description='未登录 / Token 过期（AUTH_ENABLED=true 时需要）')
    def get(self):
        """任务队列统计。

        data: backend（redis/memory）、stream、available、stats（ready/pending/
        delayed/dead，内存后端另含 tracked）。队列后端不可用时 available=False +
        error 说明（端点本身正常，不报 500）。
        """
        data = {
            'backend': 'redis' if config.redis_url else 'memory',
            'stream': config.task_queue_stream,
        }
        try:
            data['stats'] = get_task_queue().stats()
            data['available'] = True
        except TaskQueueUnavailable as e:
            data['available'] = False
            data['error'] = str(e)
        return GraceResult.ok(data)


@blp.route('/scheduler')
class SchedulerStatusView(MethodView):
    @blp.response(200, GraceResultSchema)
    @blp.doc(security=[{'XAuthToken': []}])
    @blp.alt_response(401, schema=GraceResultSchema,
                      description='未登录 / Token 过期（AUTH_ENABLED=true 时需要）')
    def get(self):
        """调度器状态快照。

        本进程运行着调度器（SCHEDULER_EMBEDDED=true）：返回 Scheduler.status()
        （running/mode/lock/fired/jobs{...}）。未运行：running=False + registered
        （已注册计划名）+ note 说明。
        """
        scheduler = get_scheduler()
        if scheduler is None:
            return GraceResult.ok({
                'running': False,
                'mode': None,
                'lock': None,
                'fired': 0,
                'jobs': {},
                'registered': schedule_registry.names,
                'note': '本进程未运行调度器（独立部署见 scripts/scheduler.py；'
                        '内嵌模式见 SCHEDULER_EMBEDDED）',
            })
        return GraceResult.ok(scheduler.status())


@blp.route('/mqtt')
class MqttStatusView(MethodView):
    @blp.response(200, GraceResultSchema)
    @blp.doc(security=[{'XAuthToken': []}])
    @blp.alt_response(401, schema=GraceResultSchema,
                      description='未登录 / Token 过期（AUTH_ENABLED=true 时需要）')
    def get(self):
        """MQTT broker 状态快照。

        未启用/未运行：running=False + 配置说明。运行中：连接数/订阅数/
        retained 消息数（broker 进程内状态，关闭竞态下可能不可读，端点不报错）。
        """
        status = mqtt_server.status()
        if not status.get('running'):
            return GraceResult.ok({
                'running': False,
                'enabled': config.mqtt_enabled,
                'note': '本进程未运行 MQTT broker（MQTT_ENABLED=true 启用；'
                        '协议服务器由入口统一启动，多 worker 部署见 docs/mqtt-server.md）',
            })
        return GraceResult.ok(status)
