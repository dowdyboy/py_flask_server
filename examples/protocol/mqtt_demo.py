"""MQTT 处理器示例（接入工程：复制到 flask_server/handler/ 即自动生效）。

前置：.env 设置 MQTT_ENABLED=true，并安装可选依赖 pip install amqtt。

运行：python server.py（开发）或任一生产入口——协议服务器由
start_protocol_servers() 统一启动（TCP_ENABLED/UDP_ENABLED/MQTT_ENABLED 同机制）。

测试（mosquitto_pub 或任何 MQTT 客户端）：
  mosquitto_pub -h 127.0.0.1 -p 1883 -t 'sensors/room1/temp' -m '25.5'
  mosquitto_sub -h 127.0.0.1 -p 1883 -t 'responses/#' -v
"""

from flask_server.module import mqtt_server
from flask_server.util import Logger


# 连接建立（认证通过后触发；client 为 MqttClient 快照：client_id/username/remote_address）
@mqtt_server.on_connect
def on_connect(client):
    Logger.info(f'mqtt client connected: {client.client_id} from {client.remote_address}')


# 断开（正常 DISCONNECT 与异常断开均触发；遗嘱消息由 broker 自动发布）
@mqtt_server.on_disconnect
def on_disconnect(client):
    Logger.info(f'mqtt client disconnected: {client.client_id}')


# 消息处理：同一 client 的消息按序到达（串行分发），不同 client 并行。
# 处理器异常不会中断 broker：记 ERROR 后走 on_error 钩子。
@mqtt_server.on_message
def on_message(client, topic, payload, qos):
    Logger.info(f'mqtt msg: {client.client_id} -> {topic} (qos={qos}): {payload!r}')
    if topic.startswith('sensors/'):
        # 业务处理示例：回一条响应（服务端发布，线程安全，可在 handler 内调用）
        mqtt_server.publish(f'responses/{client.client_id}', b'ok', qos=0)


# 可选：认证（返回 False 拒绝连接；处理器异常按拒绝处理——fail-closed）。
# 不注册本处理器 = 开放 broker（全部放行），开发环境常用。
# @mqtt_server.on_authenticate
# def on_authenticate(client_id, username, password):
#     return password == 'your-secret'      # 生产建议查库/校验签名，勿硬编码


# 可选：处理器异常钩子（e 为异常对象，其余参数为原处理器入参）
@mqtt_server.on_error
def on_error(e, *args):
    Logger.error(f'mqtt handler error: {e}')
