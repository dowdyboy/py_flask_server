# MQTT 协议服务器

基于可选依赖 [amqtt](https://pypi.org/project/amqtt/) 的 **MQTT 3.1.1 broker**，
与 TCP/UDP 服务器同一套"建文件即出接口"的使用风格：在 `flask_server/handler/`
下新建文件、用装饰器注册处理器即自动生效。适合设备接入场景（传感器上报、
指令下发、状态订阅），也适合做 MQTT ↔ HTTP 的协议网关。

## 快速开始

```bash
pip install amqtt            # 可选依赖（纯 Python，含依赖闭包全部有 armv7/aarch64 wheel）
```

```bash
# .env
MQTT_ENABLED=true
MQTT_HOST=0.0.0.0
MQTT_PORT=1883
```

```python
# flask_server/handler/sensor_handler.py（新建即生效）
from flask_server.module import mqtt_server
from flask_server.util import Logger

@mqtt_server.on_message
def on_sensor(client, topic, payload, qos):
    Logger.info(f'{client.client_id} -> {topic}: {payload!r}')
    mqtt_server.publish(f'responses/{client.client_id}', b'ok')
```

```bash
# 验证（mosquitto 客户端或任何 MQTT 工具）
mosquitto_pub -h 127.0.0.1 -p 1883 -t 'sensors/room1/temp' -m '25.5'
mosquitto_sub -h 127.0.0.1 -p 1883 -t 'responses/#' -v
```

完整示例见 `examples/protocol/mqtt_demo.py`。

## 处理器

| 装饰器 | 签名 | 触发时机 |
|---|---|---|
| `@mqtt_server.on_connect` | `on_connect(client)` | 认证通过后（连接建立） |
| `@mqtt_server.on_message` | `on_message(client, topic, payload, qos)` | 收到**合法且被允许**的消息（retained 也以普通消息送达；`payload` 为 bytes） |
| `@mqtt_server.on_disconnect` | `on_disconnect(client)` | 正常断开与异常断开（遗嘱发布后）均触发 |
| `@mqtt_server.on_authenticate` | `on_authenticate(client_id, username, password) -> bool\|None` | CONNECT 时；`False` 拒绝连接，`True`/`None` 放行；**未注册 = 开放 broker** |
| `@mqtt_server.on_error` | `on_error(e, *原参数)` | 任一处理器抛异常时（异常已记 ERROR，不影响 broker） |

`client` 为 `MqttClient` 快照：`client_id` / `username` / `remote_address` / `remote_port`。

**分发模型**：每个客户端连接一个串行分发线程——同一连接的消息按到达顺序处理
（传感器时序数据不乱序），不同连接并行。与 TCP 服务器的"每连接一线程"模型一致；
线程数上界 = `MQTT_MAX_CONNECTIONS`（默认 256，空闲连接不占分发线程）。

处理器异常不会中断 broker：记 ERROR（含 traceback）后走 `on_error` 钩子。
认证处理器抛异常按**拒绝**处理（fail-closed——认证逻辑出错时宁可拒连也不裸奔）。

## 服务端发布

```python
mqtt_server.publish('responses/dev-1', b'ok')            # QoS 0
mqtt_server.publish('alerts/fire', b'...', qos=1)        # QoS 1
mqtt_server.publish('config/version', b'1.2', retain=True)  # retained：新订阅者立即收到
```

- 线程安全：可在任意 handler 线程调用（内部经事件循环线程安全投递，阻塞等待结果，
  超时 10s 抛 RuntimeError）
- `str` payload 自动按 UTF-8 编码
- broker 未启动时抛 RuntimeError（不静默丢弃）

## 协议语义（amqtt 提供，此处为契约说明）

- **协议版本**：仅 MQTT 3.1.1（level 4）；3.1/3.1.2(5.0) 连接被拒（CONNACK 拒绝码）
- **QoS**：0/1/2 全支持（PUBACK/PUBREC/PUBREL/PUBCOMP 状态机由 amqtt 实现）
- **主题通配**：`+`（单层）/ `#`（多层）订阅过滤；发布到通配主题被拒（MQTT-3.3.2-2）
- **retained 消息**：retain 标志的 PUBLISH 存入内存 retained 表；新订阅立即投递
  （投递时 RETAIN 标志置位，客户端可据此区分）；空 payload 的 retain PUBLISH 清除该主题
- **last will**：CONNECT 携带的遗嘱在异常断开时自动发布（`on_disconnect` 之后可见）
- **会话**：仅 `clean_session=1`（**不支持持久会话/离线消息队列**——设备离线期间的
  QoS1/2 消息不落盘；需要离线投递的业务请让设备重连后重发，或用任务队列补发）
- **保活**：标准 MQTT 机制——客户端 keep_alive×1.5 内无数据包即断开（amqtt 实现）
- **`$` 开头主题**：保留给系统主题，客户端发布被拒（MQTT-4.7.2-1）

amqtt 自身的运行日志走标准 logging 模块（logger 名 `amqtt.*`）：WARNING 及以上
输出到 stderr（容器 `docker logs` / journald 可见），INFO/DEBUG 默认静默。

## 配置

| 变量 | 默认 | 说明 |
|---|---|---|
| `MQTT_ENABLED` | `false` | 启用开关；**启用但 amqtt 未安装时启动直接失败**（fail-fast——协议服务器静默不监听比启动失败更危险） |
| `MQTT_HOST` | `0.0.0.0` | 监听地址 |
| `MQTT_PORT` | `1883` | 监听端口 |
| `MQTT_MAX_CONNECTIONS` | `256` | 并发连接上限（超限拒绝新连接；`≤0` 不限制） |
| `MQTT_AUTH` | `none` | 连接认证：`none` = 开放 broker（默认）；`api_key` = API Key 认证（CONNECT 的 password 字段 = Key 明文；需 `API_KEYS_ENABLED=true`，由 init_api_key 自动接线，详见 [api-keys.md](api-keys.md)） |
| `MQTT_TLS_ENABLED` | `false` | TLS 加密监听（证书文件须已存在于板子——自签/内部 CA，离线部署不依赖公网） |
| `MQTT_CERT_FILE` | _未设置_ | 服务器证书（PEM）；`MQTT_TLS_ENABLED=true` 时必填，缺失/文件不存在启动失败（fail-fast） |
| `MQTT_KEY_FILE` | _未设置_ | 私钥（PEM）；同上必填 |
| `MQTT_CA_FILE` | _未设置_ | 可选：CA 证书（mTLS 时校验客户端证书） |
| `MQTT_CLIENT_CERT` | `none` | 客户端证书校验：`none`/`optional`/`required`（amqtt ListenerVerifyMode 语义；默认单向 TLS） |
| `MQTT_MAX_TLS_VERSION` | _空_ | TLS 版本上限：`TLSv1_2`/`TLSv1_3`；空 = Python 默认 |
| `MQTT_MAX_MSGS_PER_SEC` | `0` | 每连接每秒消息数上限（`0` = 不限制）。超限消息**丢弃并节流记日志**、不断开连接（避免合法设备因抖动被踢后重连风暴） |
| `MQTT_MAX_PAYLOAD_BYTES` | `0` | 单条消息负载字节上限（`0` = 不限制）。超限丢弃并记日志 |

## 部署注意

- **多进程**：与其它协议服务器相同——gunicorn 多 worker 每进程绑定同一端口会冲突，
  由 `post_worker_init` 在 `workers>1` 时禁启（需 `WORKER_NUM=1` 或独立进程部署）
- **未注册 `on_message` 处理器时不启动**（告警，与 TCP/UDP 同语义）——避免"起了个
  空转 broker"的假象
- **认证**：默认开放（任何客户端可连可发）。暴露到公网前务必启用认证：
  `MQTT_AUTH=api_key`（API Key 认证，设备凭据统一管理，详见 [api-keys.md](api-keys.md)）
  或自行注册 `@mqtt_server.on_authenticate`（查库/校验设备密钥）
- **TLS**：`MQTT_TLS_ENABLED=true` + 证书文件即可（自签/内部 CA 均可，离线部署
  不依赖公网）；mTLS（校验客户端证书）配 `MQTT_CA_FILE` + `MQTT_CLIENT_CERT=required`
- **DoS 防护**：`MQTT_MAX_MSGS_PER_SEC` / `MQTT_MAX_PAYLOAD_BYTES`（默认 0=不限制）——
  超限消息丢弃并节流记日志（同一 client+原因最多每 10s 一条，防洪泛刷日志），
  **不断开连接**；高危场景（公网暴露）建议显式配置
- **内存**：retained 表与订阅关系在进程内存，进程重启即失（clean_session=1 语义）；
  连接数上界受 `MQTT_MAX_CONNECTIONS` 约束，无无界增长面

### ARM / 离线部署

amqtt 本体纯 Python；其依赖中 psutil/PyYAML/argon2-cffi 含原生扩展，但 **PyPI 均提供
manylinux armv7l / aarch64 wheel**——无需板上编译。离线板子启用步骤：

```bash
# 有网机器：下载 amqtt 及全部依赖的 wheel
pip download amqtt -d wheels/        # 自动带上 dacite/transitions/pyyaml/psutil/pwdlib 等

# 板子：wheels/ 放进部署包后
pip install --no-index --find-links wheels/ amqtt
```

树莓派等板子典型用法：`MQTT_ENABLED=true` + systemd 服务随应用启动（协议服务器由
入口统一拉起）；设备侧 keep_alive 建议 ≥30s（减少板子 CPU 唤醒）。
