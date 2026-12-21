"""管理控制台数据接口（随 ADMIN_UI_ENABLED 开关裁剪，见 controller/__init__.py 门控表）。

- GET  /api/v1/admin/overview                        仪表盘聚合（各子块独立降级，永不 500）
- GET  /api/v1/admin/dead-letters?limit=20           死信列表（最新在前）
- POST /api/v1/admin/dead-letters/<int:index>/replay 重放一条死信（记审计 task.replayed）

授权：require_perm('admin:read') / require_perm('task:replay')。语义与 audit/rbac
管理接口一致：未登录一律 401（含 AUTH_ENABLED=false 时）；RBAC_ENABLED=true 时
校验权限（内置 admin 角色 '*' 自动覆盖），false 时退化为仅校验登录。

鉴权跟随全局约定：AUTH_ENABLED=true 时拦截器要求 /api/ 下未豁免路径携带有效 token
（admin 不在豁免列表里，自动受保护）。

overview 的各子块（health/queue/scheduler/mqtt/recent_audit）独立降级：后端不可用
时返回 available=False + error 说明（沿用 ops_controller 的模式），聚合端点本身
永远 200——仪表盘的意义就是"哪里坏了看哪里"。
"""

from flask import request
from flask.views import MethodView
from flask_smorest import Blueprint

from ..component.audit import AuditService
from ..component.rbac import require_perm
from ..config import config
from ..module import (
    TaskNotFound, TaskQueueUnavailable, get_scheduler, get_task_queue, mqtt_server,
    schedule_registry,
)
from ..schema import GraceResultSchema
from ..schema.admin_schema import DeadLetterQuerySchema
from ..util import ErrorCode, GraceResult

blp = Blueprint('admin', 'admin', url_prefix='/api/v1/admin',
                description='管理控制台数据接口（需登录；RBAC 开启时需 admin:read / task:replay 权限）')


def _block_health():
    """健康子块：复用 health_controller 的快照实现（两处口径一致，含依赖连通性缓存）"""
    from .health_controller import health_snapshot
    try:
        return {'available': True, **health_snapshot()}
    except Exception as e:
        # health_snapshot 内部已对依赖故障降级（db/redis=error），这里只兜底极端异常
        return {'available': False, 'error': str(e)}


def _block_queue():
    """任务队列子块：与 /api/v1/ops/queue 同口径（后端不可用时 available=False）"""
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
    return data


def _block_scheduler():
    """调度器子块：与 /api/v1/ops/scheduler 同口径（本进程未运行时 running=False + note）"""
    scheduler = get_scheduler()
    if scheduler is None:
        return {
            'available': True,
            'running': False,
            'mode': None,
            'lock': None,
            'fired': 0,
            'jobs': {},
            'registered': schedule_registry.names,
            'note': '本进程未运行调度器（独立部署见 scripts/scheduler.py；'
                    '内嵌模式见 SCHEDULER_EMBEDDED）',
        }
    try:
        return {'available': True, **scheduler.status()}
    except Exception as e:
        return {'available': False, 'error': str(e)}


def _block_mqtt():
    """MQTT 子块：未启用时明确说明；已启用但状态不可读（关闭竞态）时降级"""
    if not config.mqtt_enabled:
        return {'available': False, 'error': 'MQTT_ENABLED=false'}
    try:
        return {'available': True, **mqtt_server.status()}
    except Exception as e:
        return {'available': False, 'error': str(e)}


def _block_recent_audit():
    """最近审计子块：数据库未配置时审计事件降级为日志、查询不可用（available=False）"""
    try:
        items, total = AuditService.query(page=1, per_page=10)
        return {'available': True, 'items': items, 'total': total}
    except RuntimeError as e:
        return {'available': False, 'error': str(e)}


@blp.route('/overview')
class OverviewView(MethodView):
    @blp.response(200, GraceResultSchema)
    @blp.doc(security=[{'XAuthToken': []}])
    @blp.alt_response(401, schema=GraceResultSchema, description='未登录（code 4002）')
    @blp.alt_response(403, schema=GraceResultSchema, description='缺少 admin:read 权限（code 4005）')
    @require_perm('admin:read')
    def get(self):
        """仪表盘聚合。

        data: modules（各功能开关，前端据此裁剪导航）+ health/queue/scheduler/mqtt/
        recent_audit 五个子块（各含 available 标志，不可用时附 error 说明）。
        """
        return GraceResult.ok({
            'modules': {
                'auth': config.auth_enabled,
                'rbac': config.rbac_enabled,
                'api_keys': config.api_keys_enabled,
                'mqtt': config.mqtt_enabled,
                # 审计查询需要数据库落库；未配置时审计事件降级为日志、查询不可用
                'audit_db': bool(config.sqlalchemy_uri),
            },
            'health': _block_health(),
            'queue': _block_queue(),
            'scheduler': _block_scheduler(),
            'mqtt': _block_mqtt(),
            'recent_audit': _block_recent_audit(),
        })


@blp.route('/dead-letters')
class DeadLetterListView(MethodView):
    @blp.arguments(DeadLetterQuerySchema, location='query')
    @blp.response(200, GraceResultSchema)
    @blp.doc(security=[{'XAuthToken': []}])
    @blp.alt_response(401, schema=GraceResultSchema, description='未登录（code 4002）')
    @blp.alt_response(403, schema=GraceResultSchema, description='缺少 admin:read 权限（code 4005）')
    @blp.alt_response(503, schema=GraceResultSchema, description='任务队列后端不可用（code 5030）')
    @require_perm('admin:read')
    def get(self, query):
        """死信列表（最新在前；重放接口按此下标寻址，index=0 即最新一条）"""
        try:
            queue = get_task_queue()
            items = queue.dead_letters(limit=query.get('limit', 20))
        except TaskQueueUnavailable as e:
            return GraceResult.business_error(ErrorCode.DEPENDENCY_NOT_READY, str(e)), 503
        return GraceResult.ok({
            'backend': 'redis' if config.redis_url else 'memory',
            'items': items,
        })


@blp.route('/dead-letters/<int:index>/replay')
class DeadLetterReplayView(MethodView):
    @blp.response(200, GraceResultSchema)
    @blp.doc(security=[{'XAuthToken': []}])
    @blp.alt_response(400, schema=GraceResultSchema, description='死信记录损坏（无任务名），无法重放')
    @blp.alt_response(401, schema=GraceResultSchema, description='未登录（code 4002）')
    @blp.alt_response(403, schema=GraceResultSchema, description='缺少 task:replay 权限（code 4005）')
    @blp.alt_response(404, schema=GraceResultSchema, description='下标越界（死信列表已变化）')
    @blp.alt_response(503, schema=GraceResultSchema, description='任务队列后端不可用（code 5030）')
    @require_perm('task:replay')
    def post(self, index):
        """重放一条死信：按死信列表下标（0=最新）重新入队，返回新任务 id。

        重放是写操作，记审计事件 task.replayed（含操作者与下标）。
        """
        try:
            queue = get_task_queue()
            new_task_id = queue.replay_dead(index)
        except TaskQueueUnavailable as e:
            return GraceResult.business_error(ErrorCode.DEPENDENCY_NOT_READY, str(e)), 503
        except TaskNotFound:
            # 下标越界：列表在查询与重放之间变化（他人消费/清理）属正常竞态
            return GraceResult.error(data='死信下标不存在（列表已变化，请刷新后重试）'), 404
        except ValueError as e:
            # 脏数据（无法反序列化、无任务名）没有可重放的目标
            return GraceResult.param_error(data=str(e)), 400
        AuditService.record('task.replayed',
                            uid=request.info.get('uid'),
                            username=request.info.get('username'),
                            resource=new_task_id,
                            detail={'dead_letter_index': index})
        return GraceResult.ok({'task_id': new_task_id})
