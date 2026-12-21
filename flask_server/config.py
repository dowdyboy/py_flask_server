import ipaddress
import os
import logging
from pathlib import Path

# 自动加载项目根目录下的 .env（复制 .env.example 即可生效，无需手动 export）
from dotenv import load_dotenv

_PROJECT_DIR = Path(__file__).parent.parent
load_dotenv(_PROJECT_DIR / '.env', override=False)


def _parse_int(name: str, default: int) -> int:
    """安全解析整数环境变量，非数字时回退默认值并警告"""
    val = os.environ.get(name)
    if val is None:
        return default
    try:
        return int(val)
    except ValueError:
        print(f'[Config WARNING] {name}={val!r} is not a valid integer, using default {default}')
        return default


def _parse_worker_num(default: int = 1) -> int:
    """解析 WORKER_NUM 并校验 >0（gunicorn workers 传负数/0 会直接崩溃）"""
    val = _parse_int('WORKER_NUM', default)
    if val <= 0:
        print(f'[Config WARNING] WORKER_NUM={val!r} is invalid (must be > 0), using default {default}')
        return default
    return val


def _warn_invalid(name, value, expectation, fallback):
    """统一格式的非法配置告警（返回 fallback，便于 `x = _warn_invalid(...)` 就地回退）"""
    print(f'[Config WARNING] {name}={value!r} is invalid ({expectation}), using {fallback!r}')
    return fallback


def _parse_bytes_env(name: str, default: bytes, warn_on_empty: bool = True) -> bytes:
    """安全解析字节串环境变量（支持转义写法：\\n / \\r\\n / \\xaa\\x55）。

    使用 latin-1 往返解码，保证 \\x80-\\xff 等二进制字节保持单字节不变
    （unicode_escape 会先把 \\xaa 解码为码点 U+00AA，再经 utf-8 编码会变成两字节）。
    空值或非法转义回退默认值并告警。

    warn_on_empty=False 时，**空字符串**视为"未配置"静默取默认值（用于 TCP_FRAME_HEAD /
    TCP_FRAME_TAIL 这类可选配置——.env.example 中它们默认留空，若按非法值告警，
    每次启动都会打印两条无意义的 WARN，稀释真正的配置告警）；非法转义仍然告警。
    """
    raw = os.environ.get(name)
    if raw is None:
        return default
    if not raw.strip() and not warn_on_empty:
        return default
    try:
        value = raw.encode('latin-1').decode('unicode_escape').encode('latin-1')
    except (UnicodeEncodeError, UnicodeDecodeError):
        value = b''
    if not value:
        print(f'[Config WARNING] {name}={raw!r} is empty/invalid, using default {default!r}')
        return default
    return value


# PBKDF2 迭代次数硬上限（单一事实来源）：
# 校验侧 DataEncryptUtil.verify_pbkdf2 用它防 CPU DoS（攻击者构造超大 iterations 的哈希）；
# 配置侧 AUTH_PBKDF2_ITERATIONS 用它防"配了个永远校验不过的值"。两处引用同一常量，避免漂移。
PBKDF2_MAX_ITERATIONS = 1_000_000


# APP_ENV 预设档：development / staging / production
_APP_ENV = (os.environ.get('APP_ENV', 'development') or 'development').strip().lower()
_ENV_PRESETS = {
    'development': {'debug': True, 'host': '127.0.0.1', 'log_level': logging.DEBUG, 'log_to_console': True},
    'staging': {'debug': False, 'host': '0.0.0.0', 'log_level': logging.INFO, 'log_to_console': False},
    'production': {'debug': False, 'host': '0.0.0.0', 'log_level': logging.INFO, 'log_to_console': False},
}
if _APP_ENV not in _ENV_PRESETS:
    print(f'[Config WARNING] APP_ENV={_APP_ENV!r} is unknown '
          '(development/staging/production), falling back to development preset')
_preset = _ENV_PRESETS.get(_APP_ENV, _ENV_PRESETS['development'])


class Config:
    def __init__(self, overrides=None):
        # 项目根目录绝对路径
        self.project_dir = _PROJECT_DIR

        # 环境标识
        self.app_env = _APP_ENV

        # 系统配置（支持环境变量覆盖；APP_ENV 提供预设档）
        self.port = _parse_int('SERVER_PORT', 5000)
        self.host = os.environ.get('SERVER_HOST', _preset['host'])
        self.thread_num = _parse_int('THREAD_NUM', 10)
        if self.thread_num <= 0:
            # ThreadPoolExecutor(0) 会在 import flask_server.util 时抛 ValueError，
            # 报错信息与配置项完全无关（"max_workers must be greater than 0"）
            self.thread_num = _warn_invalid('THREAD_NUM', self.thread_num, 'must be > 0', 10)
        self.async_task_queue_max = _parse_int('ASYNC_TASK_QUEUE_MAX', 500)   # 异步任务队列上限
        if self.async_task_queue_max < 0:
            # 负数会让 BoundedExecutor 内部的 threading.Semaphore 构造失败（同样是导入期崩溃）
            self.async_task_queue_max = _warn_invalid(
                'ASYNC_TASK_QUEUE_MAX', self.async_task_queue_max, 'must be >= 0', 500)
        self.debug = os.environ.get('DEBUG', str(_preset['debug'])).lower() in ('1', 'true', 'yes')

        # SocketIO 配置（默认关闭，纯 HTTP 项目零负担）
        self.socketio_enabled = os.environ.get('SOCKETIO_ENABLED', 'false').lower() in ('1', 'true', 'yes')
        self.socketio_async_mode = (os.environ.get('SOCKETIO_ASYNC_MODE', 'threading')
                                    or 'threading').strip().lower()
        if self.socketio_async_mode not in ('threading', 'eventlet'):
            # 拼错时 Flask-SocketIO 会在 create_app 阶段抛 ValueError（错误信息与本配置项无关）；
            # 与 tcp_framing 一致：告警并回退到默认模式
            self.socketio_async_mode = _warn_invalid(
                'SOCKETIO_ASYNC_MODE', self.socketio_async_mode,
                'must be threading/eventlet', 'threading')
        # WebSocket 单条消息大小上限（默认 1MB，防止超大消息内存 DoS）
        self.socketio_max_http_buffer_size = _parse_int('SOCKETIO_MAX_HTTP_BUFFER_SIZE', 1_000_000)

        # TCP 协议服务器配置（默认关闭；处理器注册见 flask_server/handler/）
        self.tcp_enabled = os.environ.get('TCP_ENABLED', 'false').lower() in ('1', 'true', 'yes')
        self.tcp_host = os.environ.get('TCP_HOST', '0.0.0.0')
        self.tcp_port = _parse_int('TCP_PORT', 9000)
        # 消息定界：line（分隔符）/ fixed（固定长度）/ head_tail（帧头帧尾）/ raw（原始流，自行拆包）
        self.tcp_framing = (os.environ.get('TCP_FRAMING', 'line') or 'line').strip().lower()
        if self.tcp_framing not in ('line', 'fixed', 'head_tail', 'raw'):
            print(f'[Config WARNING] TCP_FRAMING={self.tcp_framing!r} is invalid '
                  '(line/fixed/head_tail/raw), falling back to line')
            self.tcp_framing = 'line'
        # 行帧分隔符（line 模式）：支持转义写法（\n / \r\n）
        self.tcp_frame_separator = _parse_bytes_env('TCP_FRAME_SEPARATOR', b'\n')
        # 固定长度帧长（fixed 模式）：非法值（≤0）告警并回退 line
        self.tcp_frame_length = _parse_int('TCP_FRAME_LENGTH', 1024)
        if self.tcp_framing == 'fixed' and self.tcp_frame_length <= 0:
            print(f'[Config WARNING] TCP_FRAME_LENGTH={self.tcp_frame_length!r} is invalid '
                  '(must be > 0), falling back to line framing')
            self.tcp_framing = 'line'
        # 帧头/帧尾（head_tail 模式）：支持二进制转义写法（如 \xaa\x55）；
        # 空值属"未配置"（.env.example 留空），静默取默认值不告警；
        # 配置不完整（缺任一）告警并回退 line
        self.tcp_frame_head = _parse_bytes_env('TCP_FRAME_HEAD', b'', warn_on_empty=False)
        self.tcp_frame_tail = _parse_bytes_env('TCP_FRAME_TAIL', b'', warn_on_empty=False)
        if self.tcp_framing == 'head_tail' and (not self.tcp_frame_head or not self.tcp_frame_tail):
            print('[Config WARNING] TCP_FRAME_HEAD / TCP_FRAME_TAIL must be set for '
                  'head_tail framing, falling back to line')
            self.tcp_framing = 'line'
        # 单条消息上限（超限视为协议错误断开连接，防内存 DoS；≤0 非法回退默认，
        # 否则 max=0 时 line/head_tail 每条消息都"超长"断开、raw 模式 recv(0) 秒断连接）
        self.tcp_max_message_length = _parse_int('TCP_MAX_MESSAGE_LENGTH', 64 * 1024)
        if self.tcp_max_message_length <= 0:
            print(f'[Config WARNING] TCP_MAX_MESSAGE_LENGTH={self.tcp_max_message_length!r} '
                  'is invalid (must be > 0), using default 65536')
            self.tcp_max_message_length = 64 * 1024
        # 每连接一线程：并发连接上限（超限拒绝新连接，防线程耗尽 DoS；≤0 表示不限制）
        self.tcp_max_connections = _parse_int('TCP_MAX_CONNECTIONS', 256)
        # 空闲连接超时（秒）：连接建立后若在此时长内没有任何数据到达即关闭。
        # 没有它时，攻击者建立 TCP_MAX_CONNECTIONS 个"只连不发"的空闲连接即可占满全部
        # 槽位（正常客户端被 verify_request 拒绝）——典型的慢连接耗尽 DoS。
        # ≤0 表示不设超时（长连接心跳场景可关闭）。
        self.tcp_idle_timeout = _parse_int('TCP_IDLE_TIMEOUT', 300)
        # fixed 模式帧长与消息上限的语义提示（固定帧可以合法地大于消息上限，
        # 但若大于默认 64KB 大概率是配置失误，给出告警）
        if self.tcp_framing == 'fixed' and self.tcp_frame_length > self.tcp_max_message_length:
            print(f'[Config WARNING] TCP_FRAME_LENGTH={self.tcp_frame_length} > '
                  f'TCP_MAX_MESSAGE_LENGTH={self.tcp_max_message_length}：固定帧可超过消息上限，'
                  '请确认配置是否符合预期')

        # UDP 协议服务器配置（默认关闭；处理器注册见 flask_server/handler/）
        self.udp_enabled = os.environ.get('UDP_ENABLED', 'false').lower() in ('1', 'true', 'yes')
        self.udp_host = os.environ.get('UDP_HOST', '0.0.0.0')
        self.udp_port = _parse_int('UDP_PORT', 9001)
        # 单数据报大小上限（recvfrom 缓冲大小）：超过此大小时 Linux 截断后仍交给 handler，
        # Windows 因 WSAEMSGSIZE 整包丢弃（handler 收不到回调）；
        # ≤0 非法回退默认，否则 recvfrom(0) 收到空数据报
        self.udp_max_message_length = _parse_int('UDP_MAX_MESSAGE_LENGTH', 64 * 1024)
        if self.udp_max_message_length <= 0:
            print(f'[Config WARNING] UDP_MAX_MESSAGE_LENGTH={self.udp_max_message_length!r} '
                  'is invalid (must be > 0), using default 65536')
            self.udp_max_message_length = 64 * 1024
        # 每数据报一线程：并发上限（超限丢弃数据报，防洪泛线程爆炸 DoS；≤0 表示不限制）
        self.udp_max_concurrency = _parse_int('UDP_MAX_CONCURRENCY', 256)

        # MQTT 协议服务器配置（默认关闭；基于可选依赖 amqtt 的 MQTT 3.1.1 broker，
        # 处理器注册见 flask_server/handler/ 与 module/mqtt_server.py，详见 docs/mqtt-server.md）
        self.mqtt_enabled = os.environ.get('MQTT_ENABLED', 'false').lower() in ('1', 'true', 'yes')
        self.mqtt_host = os.environ.get('MQTT_HOST', '0.0.0.0')
        self.mqtt_port = _parse_int('MQTT_PORT', 1883)
        # 并发连接上限（超限拒绝新连接，防线程/文件句柄耗尽；≤0 表示不限制）
        self.mqtt_max_connections = _parse_int('MQTT_MAX_CONNECTIONS', 256)
        # 连接认证模式：none = 开放 broker（默认；除非自行注册 on_authenticate）；
        # api_key = 用 API Key 系统认证（CONNECT 的 password 字段 = Key 明文，
        # 需 API_KEYS_ENABLED=true；由 init_api_key 自动接线，详见 docs/api-keys.md）
        self.mqtt_auth = (os.environ.get('MQTT_AUTH', 'none') or 'none').strip().lower()
        # TLS 加密（MQTT_TLS_ENABLED=true；证书文件必须已存在于板子——自签或内部 CA，
        # 离线部署不依赖公网；缺 cert/key 配置时启动 fail-fast）
        self.mqtt_tls_enabled = os.environ.get('MQTT_TLS_ENABLED', 'false').lower() in ('1', 'true', 'yes')
        self.mqtt_cert_file = os.environ.get('MQTT_CERT_FILE') or None
        self.mqtt_key_file = os.environ.get('MQTT_KEY_FILE') or None
        # 可选：CA 证书（mTLS 时校验客户端证书）与客户端证书校验模式
        # none/optional/required（amqtt ListenerVerifyMode 语义；默认 none = 单向 TLS）
        self.mqtt_ca_file = os.environ.get('MQTT_CA_FILE') or None
        self.mqtt_client_cert = (os.environ.get('MQTT_CLIENT_CERT', 'none') or 'none').strip().lower()
        if self.mqtt_client_cert not in ('none', 'optional', 'required'):
            self.mqtt_client_cert = _warn_invalid(
                'MQTT_CLIENT_CERT', self.mqtt_client_cert, 'must be none/optional/required', 'none')
        # TLS 版本上限（TLSv1_2/TLSv1_3；空 = Python 默认）
        self.mqtt_max_tls_version = (os.environ.get('MQTT_MAX_TLS_VERSION', '') or '').strip() or None
        if self.mqtt_max_tls_version and self.mqtt_max_tls_version not in ('TLSv1_2', 'TLSv1_3'):
            self.mqtt_max_tls_version = _warn_invalid(
                'MQTT_MAX_TLS_VERSION', self.mqtt_max_tls_version,
                'must be TLSv1_2/TLSv1_3', None)
        # 每连接消息限速（条/秒；0 = 不限制，默认）。超限消息**丢弃并记日志**、
        # 不断开连接（避免合法设备因抖动被踢后重连风暴）。高危场景建议显式配置
        self.mqtt_max_msgs_per_sec = _parse_int('MQTT_MAX_MSGS_PER_SEC', 0)
        if self.mqtt_max_msgs_per_sec < 0:
            self.mqtt_max_msgs_per_sec = _warn_invalid(
                'MQTT_MAX_MSGS_PER_SEC', self.mqtt_max_msgs_per_sec, 'must be >= 0', 0)
        # 单条消息负载上限（字节；0 = 不限制，默认）。超限丢弃并记日志
        self.mqtt_max_payload_bytes = _parse_int('MQTT_MAX_PAYLOAD_BYTES', 0)
        if self.mqtt_max_payload_bytes < 0:
            self.mqtt_max_payload_bytes = _warn_invalid(
                'MQTT_MAX_PAYLOAD_BYTES', self.mqtt_max_payload_bytes, 'must be >= 0', 0)

        # CORS 允许的来源
        _cors_raw = os.environ.get('CORS_ORIGINS', '*')
        self.cors_origins = _cors_raw if _cors_raw == '*' else [o.strip() for o in _cors_raw.split(',') if o.strip()]
        # 显式设为空字符串（CORS_ORIGINS=）会解析为 [] → CORS 静默失效，告警并回退 *
        if not self.cors_origins:
            print('[Config WARNING] CORS_ORIGINS is empty (parsed to []), '
                  'CORS would be silently disabled, falling back to *')
            self.cors_origins = '*'

        # API 文档配置（flask-smorest）
        self.api_title = os.environ.get('API_TITLE', 'Flask Server API')
        self.api_version = os.environ.get('API_VERSION', 'v1')
        self.api_spec_url = os.environ.get('API_SPEC_URL', '/openapi.json')
        self.api_docs_url = os.environ.get('API_DOCS_URL', '/docs')
        self.swagger_ui_url = os.environ.get('SWAGGER_UI_URL', 'https://cdn.jsdelivr.net/npm/swagger-ui-dist/')
        # API 文档开关（默认开启）：关闭后 /openapi.json、/docs（Swagger UI）与
        # /docs/redoc 等文档路由整体不注册（OPENAPI_URL_PREFIX=None 是 flask-smorest
        # 的官方禁用方式）；参数校验（webargs）与 OpenAPI spec 生成不受影响，
        # 只隐藏对外文档面。对外契约敏感/减小攻击面的项目可关闭。
        self.api_docs_enabled = os.environ.get('API_DOCS_ENABLED', 'true').lower() in ('1', 'true', 'yes')

        # 安全配置
        self.default_secret_key = 'flask-server-scaffold-default-key-change-in-production'
        self.secret_key = os.environ.get('SECRET_KEY', self.default_secret_key)
        self.secret_key_is_default = (self.secret_key == self.default_secret_key)
        self.max_content_length = _parse_int('MAX_CONTENT_LENGTH', 16 * 1024 * 1024)   # 默认 16MB
        if self.max_content_length <= 0:
            # 0/负数会让所有带 body 的请求直接 413（常见误用是"0 表示不限制"，
            # 实际表示"任何 body 都超标"），按本项目惯例回退默认
            self.max_content_length = _warn_invalid(
                'MAX_CONTENT_LENGTH', self.max_content_length, 'must be > 0', 16 * 1024 * 1024)
        # HSTS（Strict-Transport-Security）：默认关闭——HTTP 明文下浏览器会忽略该头，
        # 本地开发/内网 HTTP 场景无需开启；置于 HTTPS 反向代理之后时建议开启
        self.hsts_enabled = os.environ.get('HSTS_ENABLED', 'false').lower() in ('1', 'true', 'yes')
        self.hsts_max_age = _parse_int('HSTS_MAX_AGE', 31536000)   # 默认 1 年
        if self.hsts_max_age < 0:
            print(f'[Config WARNING] HSTS_MAX_AGE={self.hsts_max_age!r} is invalid '
                  '(must be >= 0), using default 31536000')
            self.hsts_max_age = 31536000
        # logger配置
        # LOG_FILE_PATH：日志文件路径。未设置或设为空字符串 → 不写文件日志；
        # 此时输出是否可见取决于 LOG_TO_CONSOLE / APP_ENV 预设（两者皆关闭时
        # Logger.init 会兜底启用控制台日志并告警，不会静默丢弃 INFO）
        _log_file_path = os.environ.get('LOG_FILE_PATH')
        self.log_to_file = _log_file_path is not None and bool(_log_file_path.strip())
        self.log_filename = _log_file_path.strip() if _log_file_path and _log_file_path.strip() \
            else os.path.join(self.project_dir, 'server.log')
        self.log_level = logging.DEBUG if self.debug else logging.INFO
        self.log_max_bytes = _parse_int('LOG_MAX_BYTES', 10 * 1024 * 1024)
        self.log_backup_count = _parse_int('LOG_BACKUP_COUNT', 5)
        _log_to_console_env = os.environ.get('LOG_TO_CONSOLE')
        # 空字符串视为未设置（.env.example 中留空时不应覆盖 APP_ENV 预设档）
        self.log_to_console = (_log_to_console_env.strip().lower() in ('1', 'true', 'yes')) \
            if (_log_to_console_env is not None and _log_to_console_env.strip()) else _preset['log_to_console']
        self.log_format = (os.environ.get('LOG_FORMAT', 'text') or 'text').strip().lower()   # text / json
        if self.log_format not in ('text', 'json'):
            self.log_format = _warn_invalid(
                'LOG_FORMAT', self.log_format, 'must be text/json', 'text')
        # 是否打印 SQL 语句（开发调试用，默认关闭）
        self.debug_sql = os.environ.get('DEBUG_SQL', 'false').lower() in ('1', 'true', 'yes')

        # sqlite相关配置（默认不启用；空值视为未配置）
        self.db_file_path = os.environ.get('SQLITE_DB_PATH') or None
        # S4: 支持从外部 SQL 文件加载初始化脚本（保存原始文本，由 sqlite 模块 executescript 执行，
        # 避免按分号拆分破坏存储过程/字符串内的分号）
        self.db_init_sql = None
        _init_sql_path = os.environ.get('INIT_SQL_PATH') or None
        if _init_sql_path and os.path.isfile(_init_sql_path):
            with open(_init_sql_path, 'r', encoding='utf-8') as f:
                self.db_init_sql = f.read()
        self.db_init_sql_list = []
        if self.db_init_sql:
            # 兼容旧接口：按分号拆分一份语句列表（简单建表脚本场景可用）
            self.db_init_sql_list = [s.strip() for s in self.db_init_sql.split(';') if s.strip()]

        # sqlalchemy相关配置（默认不启用；空值视为未配置）
        self.sqlalchemy_uri = os.environ.get('SQLALCHEMY_URI') or None
        self.sqlalchemy_track_modify = False
        self.db_reflect_on_start = os.environ.get('DB_REFLECT_ON_START', 'true').lower() in ('1', 'true', 'yes')

        # S3: 数据库连接池参数
        self.db_pool_size = _parse_int('DB_POOL_SIZE', 10)
        if self.db_pool_size <= 0:
            # QueuePool 不接受非正数（会在 init_SQLAlchemy 建 engine 时抛 TypeError）
            self.db_pool_size = _warn_invalid('DB_POOL_SIZE', self.db_pool_size, 'must be > 0', 10)
        self.db_pool_recycle = _parse_int('DB_POOL_RECYCLE', 3600)
        self.db_pool_pre_ping = os.environ.get('DB_POOL_PRE_PING', 'true').lower() in ('1', 'true', 'yes')
        self.db_pool_timeout = _parse_int('DB_POOL_TIMEOUT', 30)
        if self.db_pool_timeout <= 0:
            # pool_timeout=0 表示"取连接不等待"，高并发下会大量抛 TimeoutError
            self.db_pool_timeout = _warn_invalid(
                'DB_POOL_TIMEOUT', self.db_pool_timeout, 'must be > 0', 30)

        # Redis 缓存配置（默认不启用；空值视为未配置）
        self.redis_url = os.environ.get('REDIS_URL') or None

        # 限流配置（默认关闭）
        self.rate_limit_enabled = os.environ.get('RATE_LIMIT_ENABLED', 'false').lower() in ('1', 'true', 'yes')
        self.rate_limit_per_minute = _parse_int('RATE_LIMIT_PER_MINUTE', 60)
        # ≤0 非法：计数 1 即超限（所有非豁免请求 429），告警并回退默认
        if self.rate_limit_per_minute <= 0:
            print(f'[Config WARNING] RATE_LIMIT_PER_MINUTE={self.rate_limit_per_minute!r} '
                  'is invalid (must be > 0), using default 60')
            self.rate_limit_per_minute = 60
        # 限流存储：memory（默认，进程内）/ redis（多实例准确，需配置 REDIS_URL）
        self.rate_limit_store = (os.environ.get('RATE_LIMIT_STORE', 'memory') or 'memory').strip().lower()
        if self.rate_limit_store not in ('memory', 'redis'):
            # 拼错会静默退化成内存存储 → 多实例下限流实际失效且无任何提示
            self.rate_limit_store = _warn_invalid(
                'RATE_LIMIT_STORE', self.rate_limit_store, 'must be memory/redis', 'memory')

        # 认证模块配置（默认关闭；AUTH_STORE=sqlalchemy 时需配置 SQLALCHEMY_URI 并迁移建表）
        self.auth_enabled = os.environ.get('AUTH_ENABLED', 'false').lower() in ('1', 'true', 'yes')
        # 认证接口开关（默认开启）：AUTH_APIS_ENABLED=false 时 /api/v1/auth/* 整组
        # 路由不注册（用户体系完全由外部 IdP 接管的项目可裁剪）。与 AUTH_ENABLED
        # 正交：AUTH_ENABLED 控制"拦截器是否强制 token"，本开关控制"接口是否存在"。
        # 默认 true 保持向后兼容（当前 AUTH_ENABLED=false 时 /api/v1/auth/* 仍存在）。
        self.auth_apis_enabled = os.environ.get('AUTH_APIS_ENABLED', 'true').lower() in ('1', 'true', 'yes')
        self.auth_token_ttl = _parse_int('AUTH_TOKEN_TTL', 7 * 24 * 3600)   # token 有效期（秒，默认 7 天）
        # ≤0 非法：0 → 永久 token；负数 → Redis setex 报错降级 / 内存缓存立即过期（行为分裂），告警回退默认
        if self.auth_token_ttl <= 0:
            print(f'[Config WARNING] AUTH_TOKEN_TTL={self.auth_token_ttl!r} '
                  'is invalid (must be > 0), using default 604800')
            self.auth_token_ttl = 7 * 24 * 3600
        self.auth_refresh_token_ttl = _parse_int('AUTH_REFRESH_TOKEN_TTL', 30 * 24 * 3600)   # refresh token 有效期（秒，默认 30 天）
        if self.auth_refresh_token_ttl <= 0:
            print(f'[Config WARNING] AUTH_REFRESH_TOKEN_TTL={self.auth_refresh_token_ttl!r} '
                  'is invalid (must be > 0), using default 2592000')
            self.auth_refresh_token_ttl = 30 * 24 * 3600
        self.auth_store = (os.environ.get('AUTH_STORE', 'memory') or 'memory').strip().lower()   # memory / sqlalchemy
        if self.auth_store not in ('memory', 'sqlalchemy'):
            # 拼错（或带尾空格的 'sqlalchemy '）会静默使用进程内用户表：重启丢用户、
            # 多 worker 数据不一致，且没有任何告警——必须显式提示
            self.auth_store = _warn_invalid(
                'AUTH_STORE', self.auth_store, 'must be memory/sqlalchemy', 'memory')
        # 登录防爆破：同一 (用户名, 来源 IP) 连续失败 N 次锁定 M 秒
        # 注意：锁定键按 (用户名, IP) 隔离——若只按用户名计数，攻击者遍历已知用户名
        # 各打 5 次错误密码即可把全站账号逐个锁死（锁定型 DoS）
        self.auth_login_max_fails = _parse_int('AUTH_LOGIN_MAX_FAILS', 5)
        # ≤0 非法：首次失败即锁定（=0/负数），告警并回退默认
        if self.auth_login_max_fails <= 0:
            print(f'[Config WARNING] AUTH_LOGIN_MAX_FAILS={self.auth_login_max_fails!r} '
                  'is invalid (must be > 0), using default 5')
            self.auth_login_max_fails = 5
        self.auth_login_lock_seconds = _parse_int('AUTH_LOGIN_LOCK_SECONDS', 300)
        # ≤0 非法：ttl=0 会写成永久键（锁定永不解除），告警并回退默认
        if self.auth_login_lock_seconds <= 0:
            print(f'[Config WARNING] AUTH_LOGIN_LOCK_SECONDS={self.auth_login_lock_seconds!r} '
                  'is invalid (must be > 0), using default 300')
            self.auth_login_lock_seconds = 300
        # 密码哈希 PBKDF2-HMAC-SHA256 迭代次数（新写入的哈希使用该值；
        # 校验时以哈希串中记录的 iteration 为准，历史哈希不受影响，可平滑升级）
        # 默认 600000：对齐 OWASP 2023 对 PBKDF2-HMAC-SHA256 的建议（原 100000 偏低）
        self.auth_pbkdf2_iterations = _parse_int('AUTH_PBKDF2_ITERATIONS', 600000)
        if self.auth_pbkdf2_iterations < 10000:
            print(f'[Config WARNING] AUTH_PBKDF2_ITERATIONS={self.auth_pbkdf2_iterations!r} '
                  'is too low (must be >= 10000), using default 600000')
            self.auth_pbkdf2_iterations = 600000
        elif self.auth_pbkdf2_iterations > PBKDF2_MAX_ITERATIONS:
            # 校验侧（DataEncryptUtil.verify_pbkdf2）有硬上限 PBKDF2_MAX_ITERATIONS（防 CPU DoS）。
            # 配置超过它时，新写入的哈希永远无法通过校验 → 全体登录 401。两处共用同一常量。
            self.auth_pbkdf2_iterations = _warn_invalid(
                'AUTH_PBKDF2_ITERATIONS', self.auth_pbkdf2_iterations,
                f'must be <= {PBKDF2_MAX_ITERATIONS} (verify-side hard limit)', 600000)

        # RBAC 权限系统（默认关闭；依赖 AUTH_ENABLED=true——权限检查作用于已认证用户）
        # 角色/权限模型与装饰器见 flask_server/component/rbac.py，管理接口见 controller/rbac_controller.py
        self.rbac_enabled = os.environ.get('RBAC_ENABLED', 'false').lower() in ('1', 'true', 'yes')
        # 新用户注册后自动授予的默认角色（内置注册 'user' 角色；RBAC_ENABLED 启动时校验其存在性）
        self.rbac_default_role = (os.environ.get('RBAC_DEFAULT_ROLE', 'user') or 'user').strip()
        # 管理员角色名（内置角色持有通配权限 '*'；RBAC 管理接口以它作为授权依据）
        self.rbac_admin_role = (os.environ.get('RBAC_ADMIN_ROLE', 'admin') or 'admin').strip()

        # API Key 系统（默认关闭；机器对机器凭据，与用户 Token 并行的认证路径）。
        # 开启后：AUTH_ENABLED=true 时拦截器识别 X-API-KEY 头（替代 Token）；
        # 管理接口 /api/v1/api-keys 需 'api-key:manage' 权限；@require_api_key 装饰器
        # 保护机器接口（不依赖拦截器）。MQTT_AUTH=api_key 依赖本开关。详见 docs/api-keys.md
        self.api_keys_enabled = os.environ.get('API_KEYS_ENABLED', 'false').lower() in ('1', 'true', 'yes')

        # 持久化审计日志（默认开启；配置 SQLALCHEMY_URI 时落库，否则降级为结构化日志行）
        # 记录登录/登出/注册/改密/RBAC 变更/越权拒绝等安全事件，实现见 component/audit.py
        self.audit_enabled = os.environ.get('AUDIT_ENABLED', 'true').lower() in ('1', 'true', 'yes')
        # 数据库存储的保留天数：写入时惰性清理过期记录（节流，最多每小时一次）；0 表示永不过期
        self.audit_retention_days = _parse_int('AUDIT_RETENTION_DAYS', 90)
        if self.audit_retention_days < 0:
            # 负数语义不明确（0 已表示永不过期），告警并回退默认
            self.audit_retention_days = _warn_invalid(
                'AUDIT_RETENTION_DAYS', self.audit_retention_days, 'must be >= 0', 90)

        # Prometheus 指标（/metrics，依赖 prometheus-client，未安装或关闭时自动降级）
        self.metrics_enabled = os.environ.get('METRICS_ENABLED', 'true').lower() in ('1', 'true', 'yes')
        # 多进程指标目录：gunicorn 多 worker 时必须设置（PROMETHEUS_MULTIPROC_DIR），
        # 否则每个 worker 各自计数，/metrics 只能看到被刮到的那个进程的数据
        self.metrics_multiprocess_dir = os.environ.get('PROMETHEUS_MULTIPROC_DIR') or None

        # 任务队列（flask_server/module/task_queue.py + scripts/worker.py）
        # 配置 REDIS_URL 时用 Redis Streams（多 worker/多实例正确、消息持久化）；
        # 未配置时退化为进程内内存队列（单进程开发/测试，进程退出即丢）
        self.task_queue_stream = os.environ.get('TASK_QUEUE_STREAM') or 'tasks:default'
        self.task_queue_group = os.environ.get('TASK_QUEUE_GROUP') or 'default'
        # worker 并发消费线程数
        self.task_worker_concurrency = _parse_int('TASK_WORKER_CONCURRENCY', 4)
        if self.task_worker_concurrency <= 0:
            print(f'[Config WARNING] TASK_WORKER_CONCURRENCY={self.task_worker_concurrency!r} '
                  'is invalid (must be > 0), using default 4')
            self.task_worker_concurrency = 4
        # 最大重试次数（0 表示不重试，失败直接进死信）
        self.task_max_retries = _parse_int('TASK_MAX_RETRIES', 3)
        if self.task_max_retries < 0:
            print(f'[Config WARNING] TASK_MAX_RETRIES={self.task_max_retries!r} '
                  'is invalid (must be >= 0), using default 3')
            self.task_max_retries = 3
        # 重试退避基数（秒）：第 n 次重试延迟 = backoff * 2**(n-1)
        self.task_retry_backoff = _parse_int('TASK_RETRY_BACKOFF', 5)
        if self.task_retry_backoff <= 0:
            print(f'[Config WARNING] TASK_RETRY_BACKOFF={self.task_retry_backoff!r} '
                  'is invalid (must be > 0), using default 5')
            self.task_retry_backoff = 5
        # 可见性超时（秒）：worker 崩溃后，pending 消息超过该时长会被重新投递（会重复执行，靠 handler 幂等）
        self.task_visibility_timeout = _parse_int('TASK_VISIBILITY_TIMEOUT', 300)
        if self.task_visibility_timeout <= 0:
            print(f'[Config WARNING] TASK_VISIBILITY_TIMEOUT={self.task_visibility_timeout!r} '
                  'is invalid (must be > 0), using default 300')
            self.task_visibility_timeout = 300
        # 任务状态保留时长（秒，Redis 后端用作 key TTL）
        self.task_status_ttl = _parse_int('TASK_STATUS_TTL', 86400)
        if self.task_status_ttl <= 0:
            print(f'[Config WARNING] TASK_STATUS_TTL={self.task_status_ttl!r} '
                  'is invalid (must be > 0), using default 86400')
            self.task_status_ttl = 86400
        # 死信队列上限（超出后丢弃最旧的）
        self.task_dead_letter_max = _parse_int('TASK_DEAD_LETTER_MAX', 1000)
        if self.task_dead_letter_max <= 0:
            print(f'[Config WARNING] TASK_DEAD_LETTER_MAX={self.task_dead_letter_max!r} '
                  'is invalid (must be > 0), using default 1000')
            self.task_dead_letter_max = 1000
        # 内存后端的状态表上限（防内存无界增长）
        self.task_status_max = _parse_int('TASK_STATUS_MAX', 10000)
        if self.task_status_max <= 0:
            self.task_status_max = 10000
        # 单次出队阻塞时长（秒）：越小空转越频繁，越大停止响应越慢
        self.task_reserve_timeout = _parse_int('TASK_RESERVE_TIMEOUT', 2)
        if self.task_reserve_timeout <= 0:
            self.task_reserve_timeout = 2
        # 是否在 Web 进程内嵌一个 worker（仅开发/单进程方便；生产建议独立进程跑 scripts/worker.py）
        # 注意：内存后端下任务只在"入队的进程内"可见，内嵌 worker 才能在单进程里跑通全链路
        self.task_worker_embedded = os.environ.get('TASK_WORKER_EMBEDDED', 'false').lower() in ('1', 'true', 'yes')

        # 定时任务调度器（flask_server/module/scheduler.py + scripts/scheduler.py）
        # 触发层：task/ 下用 @scheduled 声明 cron/固定间隔计划，到点触发任务
        # （queue 模式入队由 worker 执行；direct 模式在调度器进程内直接执行）
        self.scheduler_embedded = os.environ.get('SCHEDULER_EMBEDDED', 'false').lower() in ('1', 'true', 'yes')
        # 执行模式：auto（默认，有 REDIS_URL 用 queue，否则 direct）/ queue / direct
        self.scheduler_execution = (os.environ.get('SCHEDULER_EXECUTION', 'auto') or 'auto').strip().lower()
        if self.scheduler_execution not in ('auto', 'queue', 'direct'):
            # 拼错会静默走 auto（行为分裂），与其他枚举配置一致：告警并回退默认
            self.scheduler_execution = _warn_invalid(
                'SCHEDULER_EXECUTION', self.scheduler_execution, 'must be auto/queue/direct', 'auto')
        # 错过触发的宽限期（秒）：调度器停机期间错过的触发，宽限期内恢复后补执行一次，
        # 超过则跳过（不追赶，避免长时间停机后重启造成"触发风暴"）。≤0 非法回退默认
        self.scheduler_misfire_grace = _parse_int('SCHEDULER_MISFIRE_GRACE', 60)
        if self.scheduler_misfire_grace <= 0:
            print(f'[Config WARNING] SCHEDULER_MISFIRE_GRACE={self.scheduler_misfire_grace!r} '
                  'is invalid (must be > 0), using default 60')
            self.scheduler_misfire_grace = 60

        # 雪花 ID 机器标识（多副本部署时每个进程/副本应配置不同值；未配置时按
        # (crc32(hostname) + pid) % 32 派生——容器内 hostname 可区分副本，但仍非严格保证）
        # 非法（非数字）或越界（非 0-31）时告警并视为未配置，避免 KeyGenerator 初始化崩溃
        _worker_id_raw = os.environ.get('SNOWFLAKE_WORKER_ID')
        if _worker_id_raw:
            _parsed_worker_id = _parse_int('SNOWFLAKE_WORKER_ID', -1)
            if 0 <= _parsed_worker_id <= 31:
                self.snowflake_worker_id = _parsed_worker_id
            else:
                print(f'[Config WARNING] SNOWFLAKE_WORKER_ID={_worker_id_raw!r} is invalid '
                      '(must be 0-31), falling back to PID-derived worker id')
                self.snowflake_worker_id = None
        else:
            self.snowflake_worker_id = None

        # 雪花 ID 数据中心标识（0-31）。多机房/多集群部署时各集群应配置不同值，
        # 否则 worker_id 相同的数据中心之间仍可能重复（默认 1，兼容历史行为）
        _dc_raw = os.environ.get('SNOWFLAKE_DATACENTER_ID')
        if _dc_raw:
            _parsed_dc = _parse_int('SNOWFLAKE_DATACENTER_ID', -1)
            if 0 <= _parsed_dc <= 31:
                self.snowflake_datacenter_id = _parsed_dc
            else:
                print(f'[Config WARNING] SNOWFLAKE_DATACENTER_ID={_dc_raw!r} is invalid '
                      '(must be 0-31), using default 1')
                self.snowflake_datacenter_id = 1
        else:
            self.snowflake_datacenter_id = 1

        # 可信代理配置（get_real_ip 仅在来自可信代理时才信任 X-Forwarded-For）
        _trusted_raw = os.environ.get('TRUSTED_PROXIES', '127.0.0.1,::1')
        self.trusted_proxies = [t.strip() for t in _trusted_raw.split(',') if t.strip()]

        # 安全响应头（默认开启）
        self.security_headers_enabled = os.environ.get('SECURITY_HEADERS_ENABLED', 'true').lower() in ('1', 'true', 'yes')

        # 条件请求：GET/HEAD 的 JSON 200 响应自动生成 ETag，并处理 If-None-Match → 304
        # （减少轮询类接口的带宽；静态文件/流式响应不参与）
        self.etag_enabled = os.environ.get('ETAG_ENABLED', 'true').lower() in ('1', 'true', 'yes')

        # 静态文件存储配置
        self.file_saved_path = os.path.join(self.project_dir, 'storage')

        # 对象存储后端（local=本地文件系统，默认；s3=S3 兼容对象存储，需安装可选依赖 boto3）。
        # 统一接口见 module/object_storage.py：put/get/delete/exists/list/presigned_url
        self.storage_backend = (os.environ.get('STORAGE_BACKEND', 'local') or 'local').strip().lower()
        if self.storage_backend not in ('local', 's3'):
            # 拼错会静默使用本地存储——用户以为写进了 S3 实际写在本地，数据去向不一致
            self.storage_backend = _warn_invalid(
                'STORAGE_BACKEND', self.storage_backend, 'must be local/s3', 'local')
        # S3 后端配置（STORAGE_BACKEND=s3 时生效；MinIO 等 S3 兼容实现同样适用）
        # 自定义服务端点（如 http://minio:9000）；留空 = AWS S3
        self.s3_endpoint_url = os.environ.get('S3_ENDPOINT_URL') or None
        self.s3_bucket = os.environ.get('S3_BUCKET') or None
        # 凭据：留空时 boto3 走默认凭据链（IAM 角色 / ~/.aws/credentials / AWS_* 环境变量）
        self.s3_access_key_id = os.environ.get('S3_ACCESS_KEY_ID') or None
        self.s3_secret_access_key = os.environ.get('S3_SECRET_ACCESS_KEY') or None
        self.s3_region = os.environ.get('S3_REGION') or 'us-east-1'
        # 寻址风格：auto（自定义端点→path-style；AWS→virtual-host）/ path / virtual。
        # MinIO 等自建端点需要 path-style；AWS S3 推荐 virtual-host
        self.s3_addressing_style = (os.environ.get('S3_ADDRESSING_STYLE', 'auto') or 'auto').strip().lower()
        if self.s3_addressing_style not in ('auto', 'path', 'virtual'):
            self.s3_addressing_style = _warn_invalid(
                'S3_ADDRESSING_STYLE', self.s3_addressing_style, 'must be auto/path/virtual', 'auto')

        # Webui配置
        self.webui_dir = os.path.join(self.project_dir, 'webui')
        # 管理控制台静态资源目录（独立于 webui/：用户替换业务前端不影响控制台；
        # 由 admin_ui_controller 服务，随 ADMIN_UI_ENABLED 裁剪）
        self.adminui_dir = os.path.join(self.project_dir, 'adminui')
        # Webui 开关（默认开启）：关闭后 '/' 与静态资源 catch-all 路由不注册
        # （纯 API 服务可裁剪；webui/ 目录本身保留）。注意：关闭后未匹配路径
        # 不再回退 index.html，未知路径一律 404。
        self.webui_enabled = os.environ.get('WEBAUI_ENABLED', 'true').lower() in ('1', 'true', 'yes')
        # 示例接口开关（默认开启）：controller/example_controller.py 的演示路由
        # （/hello、/api/v1/echo）随之裁剪；healthz/readyz 探针属部署基础设施，
        # 始终注册、不受本开关影响。接入真实业务前建议关闭以减小接口面。
        self.examples_enabled = os.environ.get('EXAMPLES_ENABLED', 'true').lower() in ('1', 'true', 'yes')

        # 管理控制台（默认关闭；内置运维界面 adminui/：概览/任务队列死信/审计/API Key/RBAC，
        # 详见 docs/admin-ui.md）。页面挂 admin_ui_prefix 前缀、数据接口在 /api/v1/admin/*，
        # 与业务 WebUI（webui_enabled）正交；数据面接口带 require_perm（未登录一律 401，
        # 与 audit/rbac 管理接口同策略），AUTH_ENABLED=true 时另有全局拦截器保护
        self.admin_ui_enabled = os.environ.get('ADMIN_UI_ENABLED', 'false').lower() in ('1', 'true', 'yes')
        # 控制台 URL 前缀：必须以 / 开头、不以 / 结尾，且不得占用 /api 接口面
        # （/api/* 是统一响应与 webui catch-all 豁免的 reserved 区）
        _admin_prefix = (os.environ.get('ADMIN_UI_PREFIX', '') or '').strip()
        if not _admin_prefix:
            self.admin_ui_prefix = '/ops-console'
        elif (_admin_prefix.startswith('/') and not _admin_prefix.endswith('/')
                and _admin_prefix != '/api' and not _admin_prefix.startswith('/api/')):
            self.admin_ui_prefix = _admin_prefix
        else:
            self.admin_ui_prefix = _warn_invalid(
                'ADMIN_UI_PREFIX', _admin_prefix,
                "must start with '/' and not end with '/', and must not occupy /api", '/ops-console')
        # 控制台 IP 白名单（逗号分隔；支持精确 IP 与 CIDR 如 172.16.0.0/12；空 = 不限制）。
        # 置于反向代理后时须把代理网段加入 TRUSTED_PROXIES，否则 get_real_ip 拿到的是代理 IP。
        # 非法条目（无法解析为 IP/CIDR）告警并丢弃，不影响其余条目
        self.admin_ui_allow_ips = []
        for _entry in (os.environ.get('ADMIN_UI_ALLOW_IPS', '') or '').split(','):
            _entry = _entry.strip()
            if not _entry:
                continue
            try:
                if '/' in _entry:
                    ipaddress.ip_network(_entry, strict=False)
                else:
                    ipaddress.ip_address(_entry)
                self.admin_ui_allow_ips.append(_entry)
            except ValueError:
                print(f'[Config WARNING] ADMIN_UI_ALLOW_IPS entry {_entry!r} '
                      'is not a valid IP/CIDR, ignored')

        # 自定义配置

        # 注入覆盖：Config({'auth_enabled': True, 'api_version': 'v9'})
        # 用于 create_app(framework_config=...) 构造隔离配置（测试/多实例场景），
        # 也可覆盖任意环境变量派生出的字段
        if overrides:
            for key, value in overrides.items():
                setattr(self, key, value)

    def to_dict(self):
        """导出为普通 dict（调试/日志用；不含 _ 开头的内部字段）"""
        return {k: v for k, v in self.__dict__.items() if not k.startswith('_')}

    def __repr__(self):
        return f'<Config env={self.app_env} api_version={self.api_version}>'


# 进程默认配置：导入期从环境变量 / .env 读取一次
default_config = Config()

# 当前 app 注入配置的存放位置（create_app 写入 app.extensions）
CONFIG_EXT_KEY = 'flask_server.config'


def _resolve_config():
    """解析当前应使用的配置对象。

    优先级：当前 Flask app 注入的配置 > 进程默认配置。
    在 app/请求上下文之外（后台线程、导入期、CLI 脚本）一律回退默认配置，
    与改造前的行为一致。
    """
    try:
        from flask import current_app, has_app_context
    except ImportError:      # 极端情况下 Flask 未安装（纯脚本用 config）时也能工作
        return default_config
    if has_app_context():
        cfg = current_app.extensions.get(CONFIG_EXT_KEY)
        if cfg is not None:
            return cfg
    return default_config


class ConfigProxy:
    """模块级 `config` 的代理对象。

    为什么用代理而不是把 100+ 处 `config.xxx` 全改成显式传参：
      - 读取：自动解析到"当前 app 注入的配置"，请求内行为可随 app 变化；
      - 写入：转发到解析出的配置对象，`monkeypatch.setattr(config, 'x', y)` 等
        既有测试写法保持可用；
      - 上下文外：回退进程默认配置，后台线程/脚本不受影响。
    这样既拿到了"配置可注入"，又不需要改动所有调用点。
    """

    __slots__ = ()

    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        return getattr(_resolve_config(), name)

    def __setattr__(self, name, value):
        setattr(_resolve_config(), name, value)

    def __repr__(self):
        return f'<ConfigProxy -> {_resolve_config()!r}>'


# 对外暴露的配置单例（保持 `from ..config import config` 用法不变）
config = ConfigProxy()
