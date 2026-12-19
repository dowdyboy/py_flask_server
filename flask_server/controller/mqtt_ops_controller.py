"""MQTT broker 状态端点（运维只读视图）。

- GET /api/v1/ops/mqtt   MQTT broker 状态快照（连接数/订阅数/retained 数；
                         已启用但本进程未运行时返回 running=False + 说明）

从 ops_controller 拆出的原因：本端点随 MQTT 模块裁剪（MQTT_ENABLED=false 时
整个路由不注册，见 controller/__init__.py 的 _CONTROLLER_GATES）；ops_controller
的 queue/scheduler 端点属任务子系统、始终注册。URL 不变。

鉴权跟随全局约定：AUTH_ENABLED=true 时拦截器要求携带有效 token（ops 不在豁免
列表里，自动受保护）。
"""

from flask.views import MethodView
from flask_smorest import Blueprint

from ..config import config
from ..module import mqtt_server
from ..schema import GraceResultSchema
from ..util import GraceResult

blp = Blueprint('ops_mqtt', 'ops_mqtt', url_prefix='/api/v1/ops',
                description='运维状态（MQTT，只读）')


@blp.route('/mqtt')
class MqttStatusView(MethodView):
    @blp.response(200, GraceResultSchema)
    @blp.doc(security=[{'XAuthToken': []}])
    @blp.alt_response(401, schema=GraceResultSchema,
                      description='未登录 / Token 过期（AUTH_ENABLED=true 时需要）')
    def get(self):
        """MQTT broker 状态快照。

        已启用但本进程未运行（多 worker 部署/未注册 on_message 处理器）：
        running=False + 说明。运行中：连接数/订阅数/retained 消息数
        （broker 进程内状态，关闭竞态下可能不可读，端点不报错）。
        """
        status = mqtt_server.status()
        if not status.get('running'):
            return GraceResult.ok({
                'running': False,
                'enabled': config.mqtt_enabled,
                'note': '本进程未运行 MQTT broker（协议服务器由入口统一启动，'
                        '多 worker 部署见 docs/mqtt-server.md）',
            })
        return GraceResult.ok(status)
