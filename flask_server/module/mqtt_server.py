"""MQTT 协议服务器：基于可选依赖 amqtt 的 MQTT 3.1.1 broker。

与 TCP/UDP 服务器同一套使用风格——在 flask_server/handler/ 下新建文件、
用装饰器注册处理器即自动生效（建文件即出接口）：

    # flask_server/handler/sensor_handler.py
    from flask_server.module import mqtt_server
    from flask_server.util import Logger

    @mqtt_server.on_message
    def on_sensor(client, topic, payload, qos):
        Logger.info(f'{client.client_id} -> {topic}: {payload!r}')
        mqtt_server.publish(f'response/{client.client_id}', b'ok')

配置：MQTT_ENABLED / MQTT_HOST / MQTT_PORT / MQTT_MAX_CONNECTIONS；
启用需安装可选依赖：pip install amqtt（ARM 离线部署见 docs/mqtt-server.md）。
MQTT_ENABLED=true 但依赖缺失时启动直接失败（fail-fast）——协议服务器静默不监听
比启动失败更危险。

语义与边界（完整说明见 docs/mqtt-server.md）：
  - 协议：MQTT 3.1.1 全量报文；QoS 0/1/2；主题通配（+/#）；retained 消息；
    last will；clean_session=1（不支持持久会话/离线消息队列）；
    TLS（MQTT_TLS_ENABLED=true，证书文件必须已存在于板子；amqtt ListenerConfig 语义）
  - 认证：@mqtt_server.on_authenticate 返回 False 拒绝连接（未注册 = 全部放行）；
    amqtt 要求至少一个认证插件给出明确结果，本桥接插件恒定返回布尔值；
    MQTT_AUTH=api_key 时由 init_api_key 自动接线 API Key 认证（component/api_key.py）
  - 分发模型：每客户端连接一个串行分发线程——同一连接的消息按到达顺序处理，
    不同连接并行（与 TCP 服务器的每连接一线程模型一致）；处理器异常记日志
    并走 on_error 钩子，不会中断 broker
  - DoS 防护：MQTT_MAX_MSGS_PER_SEC（每连接每秒消息数）与 MQTT_MAX_PAYLOAD_BYTES
    （单条负载字节数）——超限消息丢弃并节流记日志，不断开连接（避免合法设备
    因抖动被踢后重连风暴）；默认 0=不限制
  - 线程模型：amqtt 跑在独立线程 + 独立 asyncio 事件循环里，与 Flask 进程
    的线程模型互不干扰；handler 里可调 mqtt_server.publish()（线程安全）
  - 多进程：与其它协议服务器相同——gunicorn 多 worker 会端口冲突，
    由 post_worker_init 在 workers>1 时禁启（见 wsgi_gunicorn.py）
"""

import asyncio
import atexit
import os
import time
import threading
from concurrent.futures import ThreadPoolExecutor

from ..config import config
from ..util import Logger

# amqtt 是可选依赖：未安装时本模块仍可导入（MQTT_ENABLED=false 的进程零负担），
# 只有 start() 时才 fail-fast。桥接插件类在依赖可用时才定义。
try:
    from amqtt.broker import Broker
    from amqtt.contexts import ListenerTLSVersion, ListenerVerifyMode
    from amqtt.plugins.base import BaseAuthPlugin, BasePlugin
    _AMQTT_AVAILABLE = True
    _AMQTT_IMPORT_ERROR = None
except ImportError as _e:
    Broker = None
    ListenerTLSVersion = ListenerVerifyMode = None
    BaseAuthPlugin = BasePlugin = None
    _AMQTT_AVAILABLE = False
    _AMQTT_IMPORT_ERROR = _e


class MqttClient:
    """MQTT 客户端快照（传给处理器的连接信息；只读语义）"""

    def __init__(self, client_id, username=None, remote_address=None, remote_port=None):
        self.client_id = client_id
        self.username = username
        self.remote_address = remote_address
        self.remote_port = remote_port

    def __repr__(self):
        return f'<MqttClient {self.client_id}@{self.remote_address}>'


def _client_snapshot(client_session, client_id):
    """从 amqtt Session 构造客户端快照（Session 缺失时退化为仅 client_id）"""
    if client_session is None:
        return MqttClient(client_id)
    return MqttClient(
        getattr(client_session, 'client_id', None) or client_id,
        getattr(client_session, 'username', None),
        getattr(client_session, 'remote_address', None),
        getattr(client_session, 'remote_port', None),
    )


class MqttServer:
    """MQTT broker 封装：处理器注册 + 生命周期（独立线程/事件循环）+ 线程安全发布。

    单例语义与 tcp_server/udp_server 一致：模块级 `mqtt_server`，由入口的
    start_protocol_servers()/stop_protocol_servers() 启停，atexit 兜底。
    """

    # start() 等待 broker 真正开始监听的上限（秒）
    _START_TIMEOUT = 10
    # publish()/stop() 跨线程等待 broker 循环处理的上限（秒）
    _PUBLISH_TIMEOUT = 10
    # 超限丢弃日志的节流间隔（秒）：同一 client+原因最多每 10s 记一条（防洪泛时刷日志）
    _DROP_LOG_INTERVAL = 10.0

    def __init__(self, name='mqtt'):
        self.name = name
        self._handlers = {}
        self._lock = threading.RLock()
        self._thread = None
        self._loop = None
        self._broker = None
        self._started_event = threading.Event()
        self._start_error = None
        # 每客户端一个串行分发执行器（保连接内顺序）+ 客户端快照表
        self._session_executors = {}
        self._clients = {}
        self._executors_lock = threading.Lock()
        # DoS 防护状态：每连接每秒消息计数（固定窗口）+ 超限丢弃日志节流表
        self._rate_windows = {}      # client_id -> [window_start_ts, count]
        self._drop_log_ts = {}       # client_id -> {kind: last_log_ts}
        self._rate_lock = threading.Lock()
        self._atexit_registered = False

    # ---------------- 处理器注册（装饰器，风格同 ProtocolServer） ----------------

    def _register(self, hook, func):
        with self._lock:
            if hook in self._handlers and self._handlers[hook] is not func:
                Logger.warn(f'{self.name}: handler `{hook}` already registered, overwriting')
            self._handlers[hook] = func
        return func

    def on_connect(self, func):
        """注册连接建立处理器（认证通过后触发）：on_connect(client: MqttClient)"""
        return self._register('on_connect', func)

    def on_message(self, func):
        """注册消息处理器：on_message(client, topic: str, payload: bytes, qos: int)。

        只收到"合法且被允许"的消息（retained 消息也会以普通消息送达处理器）。
        同一 client 的消息串行到达（保序），不同 client 并行。
        """
        return self._register('on_message', func)

    def on_disconnect(self, func):
        """注册断开处理器（正常 DISCONNECT 与异常断开/遗嘱发布后均触发）：
        on_disconnect(client: MqttClient)"""
        return self._register('on_disconnect', func)

    def on_authenticate(self, func):
        """注册认证处理器：on_authenticate(client_id, username, password) -> bool | None。

        返回 False 拒绝连接（CONNACK 拒绝码）；True/None 放行。处理器抛异常
        按"拒绝"处理（fail-closed——认证逻辑出错时宁可拒连也不裸奔）。
        未注册本处理器 = 开放 broker（全部放行）。
        """
        return self._register('on_authenticate', func)

    def on_error(self, func):
        """注册处理器异常钩子：on_error(e, *原处理器参数)，返回值被忽略"""
        return self._register('on_error', func)

    def _has_handler(self, hook):
        return hook in self._handlers

    # ---------------- 生命周期 ----------------

    @property
    def is_running(self):
        return self._broker is not None

    def start(self):
        """启动 broker（独立线程 + 独立事件循环）。

        Returns:
            True 已启动 / False 未注册 on_message 处理器（告警不启动，与 TCP/UDP 一致）
        Raises:
            RuntimeError: amqtt 未安装（fail-fast）/ TLS 证书配置缺失或文件不存在 /
                绑定失败 / 启动超时
        """
        if not _AMQTT_AVAILABLE:
            raise RuntimeError(
                'MQTT_ENABLED=true 需要可选依赖 amqtt：pip install amqtt'
                f'（导入失败：{_AMQTT_IMPORT_ERROR}）')
        self._validate_tls_config()
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            if not self._has_handler('on_message'):
                Logger.warn(f'{self.name}: enabled but no on_message handler registered, '
                            'server not started')
                return False
            self._started_event.clear()
            self._start_error = None
            thread = threading.Thread(target=self._run_loop, name=f'{self.name}-broker',
                                      daemon=True)
            self._thread = thread
            try:
                thread.start()
            except Exception:
                self._thread = None
                raise
        if not self._started_event.wait(timeout=self._START_TIMEOUT):
            self._thread = None
            raise RuntimeError(f'{self.name} broker start timed out after '
                               f'{self._START_TIMEOUT}s')
        if self._start_error is not None:
            err = self._start_error
            self._thread = None
            raise err
        if not self._atexit_registered:
            atexit.register(self.stop)
            self._atexit_registered = True
        return True

    def _validate_tls_config(self):
        """TLS 配置校验（fail-fast，与 amqtt 缺失同策略）：
        MQTT_TLS_ENABLED=true 时 cert/key 必须已配置且文件存在——证书在板子本地
        （自签/内部 CA），离线部署不依赖公网；路径错误在启动期给出明确原因，
        而不是等 amqtt 抛笼统的 BrokerError"""
        if not config.mqtt_tls_enabled:
            return
        missing = [name for name, val in (('MQTT_CERT_FILE', config.mqtt_cert_file),
                                          ('MQTT_KEY_FILE', config.mqtt_key_file))
                   if not val]
        if missing:
            raise RuntimeError(
                'MQTT_TLS_ENABLED=true 需要配置证书：' + '、'.join(missing)
                + '（自签或内部 CA 证书，文件须已存在于板子；见 docs/mqtt-server.md）')
        for var, path in (('MQTT_CERT_FILE', config.mqtt_cert_file),
                          ('MQTT_KEY_FILE', config.mqtt_key_file)):
            if not os.path.isfile(path):
                raise RuntimeError(f'{var} 指向的文件不存在：{path}（检查路径/挂载）')

    def _run_loop(self):
        """broker 线程主体：新建事件循环 → 构建并启动 Broker → run_forever 直到 stop()"""
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            # Broker 构造要求显式传 loop（内部 PluginManager/Queue 都绑定它）；
            # set_event_loop 先行，保证构造期 get_event_loop() 拿到的是本线程的循环
            self._broker = Broker(self._build_broker_config(), loop=loop)
            loop.run_until_complete(self._broker.start())
            Logger.info(f'{self.name} listening on {config.mqtt_host}:{config.mqtt_port}')
            self._started_event.set()
            loop.run_forever()
        except BaseException as e:
            self._start_error = (e if not isinstance(e, SystemExit)
                                 else RuntimeError('mqtt start aborted'))
            # 无论成败都唤醒 start()（失败路径让它拿到 _start_error）
            self._started_event.set()
            Logger.error(f'{self.name} broker error: {e}', exc_info=True)
        finally:
            self._drain_loop(loop)

    @staticmethod
    def _drain_loop(loop):
        """关闭循环前取消残留任务并关闭循环（broker 线程退出时执行）"""
        try:
            if loop.is_running():
                loop.stop()
            pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        except Exception as e:
            Logger.warn(f'mqtt loop drain error: {e}')
        finally:
            try:
                loop.close()
            except Exception:
                pass

    def stop(self):
        """停止 broker（幂等）：shutdown → 停循环 → join 线程 → 清理分发执行器。

        必须从 broker 线程之外调用（入口/主线程；atexit 亦为主线程）。
        在途 on_message 处理器不等待完成（分发线程是用户代码，阻塞属于处理器自身
        的责任）；需要"等在途处理完成"的场景请让处理器自行快速返回。
        """
        with self._lock:
            broker, loop, thread = self._broker, self._loop, self._thread
            self._broker = None
            self._loop = None
            self._thread = None
        if broker is None:
            return
        if loop is not None and loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(
                    broker.shutdown(), loop).result(timeout=self._PUBLISH_TIMEOUT)
            except Exception as e:
                Logger.error(f'{self.name} shutdown error: {e}')
            loop.call_soon_threadsafe(loop.stop)
        if thread is not None and thread.is_alive():
            thread.join(timeout=self._START_TIMEOUT)
        self._shutdown_executors()
        Logger.info(f'{self.name} stopped')

    def _build_broker_config(self):
        """把框架配置翻译成 amqtt Broker 配置（listeners + 桥接插件）"""
        max_conn = config.mqtt_max_connections
        listener = {
            'type': 'tcp',
            'bind': f'{config.mqtt_host}:{config.mqtt_port}',
            # amqtt 用 -1 表示不限制（与框架 ≤0=不限制的语义对齐）
            'max_connections': max_conn if max_conn > 0 else -1,
        }
        # TLS：MQTT_TLS_ENABLED=true 时传证书给 amqtt（ListenerConfig 语义；
        # 配置完整性已在 start() 的 _validate_tls_config 校验）
        if config.mqtt_tls_enabled:
            listener.update({
                'ssl': True,
                'certfile': config.mqtt_cert_file,
                'keyfile': config.mqtt_key_file,
                # 字符串→枚举显式转换：amqtt 的 ListenerConfig._validate 只转换
                # max_tls_version；client_cert 以字符串进入时 _CLIENT_CERT_VERIFY_MODE
                # 的查找依赖 StrEnum 的 hash/eq 行为（跨版本不保证）——这里转成
                # 枚举成员最稳妥（已是枚举时幂等）
                'client_cert': ListenerVerifyMode(config.mqtt_client_cert),
            })
            if config.mqtt_ca_file:
                listener['cafile'] = config.mqtt_ca_file
            if config.mqtt_max_tls_version:
                listener['max_tls_version'] = ListenerTLSVersion(config.mqtt_max_tls_version)
        return {
            'listeners': {'default': listener},
            'plugins': {
                'flask_server.module.mqtt_server.MqttBridgePlugin': {},
            },
        }

    # ---------------- 服务端发布（线程安全） ----------------

    def publish(self, topic, payload, qos=0, retain=False):
        """服务端主动发布（可在 handler 线程调用——内部经事件循环线程安全投递）。

        Args:
            topic: 主题（不含通配符）
            payload: bytes/str（str 按 UTF-8 编码）
            qos: 0/1/2
            retain: True 时先写入 retained 表（新订阅者立即收到），再广播给当前订阅者
        Raises:
            RuntimeError: broker 未启动 / 循环处理超时
        """
        broker, loop = self._broker, self._loop
        if broker is None or loop is None or not loop.is_running():
            raise RuntimeError(f'{self.name} server not started, cannot publish')
        if isinstance(payload, str):
            payload = payload.encode('utf-8')

        async def _publish():
            if retain:
                await broker.retain_message(None, topic, payload, qos)
            await broker.internal_message_broadcast(topic, payload, qos)

        future = asyncio.run_coroutine_threadsafe(_publish(), loop)
        return future.result(timeout=self._PUBLISH_TIMEOUT)

    def status(self):
        """运行状态快照（供运维端点/日志；未启动返回 {'running': False}）"""
        broker = self._broker
        if broker is None:
            return {'running': False}
        try:
            return {
                'running': True,
                'host': config.mqtt_host,
                'port': config.mqtt_port,
                'connections': len(broker.sessions),
                'subscriptions': sum(len(v) for v in broker.subscriptions.values()),
                'retained': len(broker.retained_messages),
                'tls': bool(config.mqtt_tls_enabled),
            }
        except Exception:
            # broker 内部状态在关闭竞态下可能不可读；状态查询永远不抛
            return {'running': True, 'note': 'broker state unavailable during shutdown'}

    # ---------------- 客户端分发（每连接串行） ----------------

    def _track_session(self, client):
        """会话建立：登记快照并新建单工作线程分发执行器（同 id 旧连接先清理）"""
        with self._executors_lock:
            old = self._session_executors.pop(client.client_id, None)
            self._session_executors[client.client_id] = ThreadPoolExecutor(
                max_workers=1, thread_name_prefix=f'{self.name}-hdl')
            self._clients[client.client_id] = client
        if old is not None:
            old.shutdown(wait=False)

    def _untrack_session(self, client_id):
        """会话断开：移除快照并关闭执行器（在途任务不等待，见 stop() 说明）"""
        with self._executors_lock:
            executor = self._session_executors.pop(client_id, None)
            self._clients.pop(client_id, None)
        with self._rate_lock:
            self._rate_windows.pop(client_id, None)
            self._drop_log_ts.pop(client_id, None)
        if executor is not None:
            executor.shutdown(wait=False)

    def _session_executor(self, client_id):
        """取（或建）客户端的分发执行器；断开竞态下可能已被移除，按需重建"""
        with self._executors_lock:
            executor = self._session_executors.get(client_id)
            if executor is None:
                executor = ThreadPoolExecutor(max_workers=1,
                                              thread_name_prefix=f'{self.name}-hdl')
                self._session_executors[client_id] = executor
            return executor

    def _shutdown_executors(self):
        with self._executors_lock:
            executors = list(self._session_executors.values())
            self._session_executors.clear()
            self._clients.clear()
        with self._rate_lock:
            self._rate_windows.clear()
            self._drop_log_ts.clear()
        for executor in executors:
            executor.shutdown(wait=False)

    # ---------------- DoS 防护（每连接限速 + 负载上限） ----------------

    def _rate_allow(self, client_id):
        """每连接每秒消息数检查（固定窗口；True=放行）。

        MQTT_MAX_MSGS_PER_SEC<=0 时调用方不会走到这里（不限制）。
        """
        now = time.time()
        with self._rate_lock:
            win = self._rate_windows.get(client_id)
            if win is None or now - win[0] >= 1.0:
                self._rate_windows[client_id] = [now, 1]
                return True
            win[1] += 1
            return win[1] <= config.mqtt_max_msgs_per_sec

    def _log_dropped(self, client_id, kind, detail):
        """超限丢弃日志（节流：同一 client+原因最多每 _DROP_LOG_INTERVAL 一条，
        防洪泛时日志被刷爆）"""
        now = time.time()
        with self._rate_lock:
            kinds = self._drop_log_ts.setdefault(client_id, {})
            if now - kinds.get(kind, 0.0) < self._DROP_LOG_INTERVAL:
                return
            kinds[kind] = now
        Logger.warn(f'{self.name}: dropped message from {client_id} '
                    f'({kind} limit exceeded: {detail})')

    def _dispatch(self, hook, args):
        """执行用户处理器并捕获异常：异常 → Logger.error(traceback) → on_error 钩子
        （与 ProtocolServer._dispatch 同策略：处理器故障不影响 broker）"""
        func = self._handlers.get(hook)
        if func is None:
            return None
        try:
            return func(*args)
        except Exception as e:
            Logger.error(f'{self.name} handler `{hook}` error: {e}', exc_info=True)
            err_hook = self._handlers.get('on_error')
            if err_hook is not None:
                try:
                    err_hook(e, *args)
                except Exception as e2:
                    Logger.error(f'{self.name} on_error hook failed: {e2}', exc_info=True)
            return None

    def _dispatch_message(self, client_id, topic, data, qos):
        """消息分发入口（amqtt 事件协程调用，立即返回）：投递到该客户端的串行执行器。

        先做 DoS 防护检查（负载上限 + 每连接限速；0=不限制）——超限消息丢弃
        并节流记日志，不投递给处理器。

        连接刚断开的竞态下执行器可能已关闭——此时丢弃消息并告警（客户端都不在了，
        投递也没有意义）。
        """
        if not topic:
            return
        handler = self._handlers.get('on_message')
        if handler is None:
            return
        client = self._clients.get(client_id) or MqttClient(client_id)
        payload = bytes(data) if data else b''
        # DoS 防护：单条负载上限
        if config.mqtt_max_payload_bytes > 0 \
                and len(payload) > config.mqtt_max_payload_bytes:
            self._log_dropped(client_id, 'payload',
                              f'{len(payload)} > {config.mqtt_max_payload_bytes} bytes')
            return
        # DoS 防护：每连接每秒消息数
        if config.mqtt_max_msgs_per_sec > 0 and not self._rate_allow(client_id):
            self._log_dropped(client_id, 'rate',
                              f'> {config.mqtt_max_msgs_per_sec}/sec')
            return
        try:
            executor = self._session_executor(client_id)
        except RuntimeError:
            Logger.warn(f'{self.name}: dropped message for disconnected client {client_id}')
            return

        def _run():
            self._dispatch('on_message', (client, topic, payload, qos or 0))

        try:
            executor.submit(_run)
        except RuntimeError:
            # 提交瞬间执行器恰好被关闭（断开竞态）：丢弃
            pass


if _AMQTT_AVAILABLE:

    class MqttBridgePlugin(BaseAuthPlugin):
        """amqtt 事件 → flask_server 处理器桥接插件。

        经 broker 配置的 plugins 段加载（见 _build_broker_config）。认证语义：
        amqtt 要求"至少一个认证插件给出布尔结果"否则拒连——本插件恒定返回布尔值：
          - 未注册 on_authenticate → True（开放 broker）
          - 注册了 → 按回调结果（异常按 False，fail-closed）
        """

        def __init__(self, context):
            # 刻意不调 BaseAuthPlugin.__init__：它读取 amqtt 的 'auth' 配置段并对
            # 缺失发出告警；本插件用 on_authenticate 回调而非 amqtt 的 auth 配置
            BasePlugin.__init__(self, context)
            self._server = mqtt_server

        async def authenticate(self, *, session):
            callback = self._server._handlers.get('on_authenticate')
            if callback is None:
                return True
            try:
                result = callback(session.client_id, session.username, session.password)
            except Exception as e:
                Logger.error(f'mqtt on_authenticate handler error, '
                             f'rejecting connection: {e}', exc_info=True)
                return False
            return result is not False

        async def on_broker_client_connected(self, *, client_id=None, client_session=None):
            client = _client_snapshot(client_session, client_id)
            self._server._track_session(client)
            self._server._dispatch('on_connect', (client,))

        async def on_broker_client_disconnected(self, *, client_id=None, client_session=None):
            client = _client_snapshot(client_session, client_id)
            self._server._dispatch('on_disconnect', (client,))
            self._server._untrack_session(client_id)

        async def on_broker_message_broadcast(self, *, client_id=None, message=None):
            """MESSAGE_BROADCAST：已通过主题过滤、即将分发的合法消息。

            用 BROADCAST 而非 RECEIVED 事件：RECEIVED 包含被主题过滤拒绝的消息，
            分发给业务处理器应当只处理"合法且被允许"的消息。
            """
            if message is None:
                return
            self._server._dispatch_message(
                client_id,
                getattr(message, 'topic', None),
                getattr(message, 'data', b''),
                getattr(message, 'qos', 0),
            )


# 进程级单例（module/__init__ 导出；handler/ 下装饰器注册即生效）
mqtt_server = MqttServer()
