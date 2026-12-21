# 配置说明

通过环境变量配置（框架启动时自动加载项目根目录 `.env`，无需手动 export）。
也可直接编辑 `flask_server/config.py` 中的默认值。

## 环境预设档（APP_ENV）

| 预设 | debug | host | 控制台日志 |
|---|---|---|---|
| `development`（默认） | true | 127.0.0.1 | 是 |
| `staging` | false | 0.0.0.0 | 否 |
| `production` | false | 0.0.0.0 | 否 |

`APP_ENV` 一次性预设 debug / host / 控制台日志，以下变量仍可单独覆盖。

> **日志级别不是预设项**：`log_level = DEBUG if debug else INFO`（只由 `DEBUG` 派生），
> 因此 `APP_ENV=production` + `DEBUG=true` 时日志级别仍是 DEBUG。

## 环境变量表

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `APP_ENV` | `development` | 环境预设档：`development` / `staging` / `production` |
| `SERVER_PORT` | `5000` | 服务端口 |
| `SERVER_HOST` | _随 APP_ENV_ | 监听地址：`development` 默认 `127.0.0.1`，`staging`/`production` 默认 `0.0.0.0`；对外暴露设为 `0.0.0.0` |
| `DEBUG` | _随 APP_ENV_ | 调试模式（`true`/`1`/`yes` 开启）；日志级别也由它派生 |
| `THREAD_NUM` | `10` | 线程池大小（须 > 0，否则告警回退 10） |
| `ASYNC_TASK_QUEUE_MAX` | `500` | 异步任务排队上限，超限拒绝新任务并告警（须 ≥ 0，负数告警回退 500） |
| `SOCKETIO_ENABLED` | `false` | 是否启用 WebSocket（需安装 Flask-SocketIO） |
| `SOCKETIO_ASYNC_MODE` | `threading` | SocketIO 异步模式：`threading`(默认) / `eventlet`；非法值告警回退 `threading` |
| `SOCKETIO_MAX_HTTP_BUFFER_SIZE` | `1000000` | WebSocket 单条消息大小上限（字节，默认 1MB） |
| `TCP_ENABLED` | `false` | 是否启用 TCP 协议服务器（处理器见 `flask_server/handler/`，详见 [protocol-servers.md](protocol-servers.md)） |
| `TCP_HOST` | `0.0.0.0` | TCP 监听地址 |
| `TCP_PORT` | `9000` | TCP 监听端口 |
| `TCP_FRAMING` | `line` | TCP 消息定界：`line`（分隔符切分，默认）/ `fixed`（固定长度）/ `head_tail`（帧头帧尾）/ `raw`（原始 recv 流，自行拆包）；非法值回退 `line` |
| `TCP_FRAME_SEPARATOR` | `\n` | TCP 行帧分隔符（支持转义写法，如 `\r\n`） |
| `TCP_FRAME_LENGTH` | `1024` | TCP 固定长度帧长（`fixed` 模式，需 > 0，否则回退 `line`） |
| `TCP_FRAME_HEAD` | _空_ | TCP 帧头字节串（`head_tail` 模式，支持二进制转义如 `\xaa\x55`；缺任一帧头/帧尾回退 `line`） |
| `TCP_FRAME_TAIL` | _空_ | TCP 帧尾字节串（`head_tail` 模式） |
| `TCP_MAX_MESSAGE_LENGTH` | `65536` | TCP 单条消息上限（字节，超限视为协议错误断开连接，防内存 DoS） |
| `TCP_MAX_CONNECTIONS` | `256` | TCP 并发连接上限（每连接一线程，超限拒绝新连接，防线程耗尽 DoS；`≤0` 表示不限制） |
| `TCP_IDLE_TIMEOUT` | `300` | TCP 空闲连接超时（秒）：连接在此时间内没有任何数据到达即关闭。防"只连不发"占满并发槽位（慢连接耗尽 DoS）；`≤0` 表示不设超时（长连接心跳场景） |
| `UDP_ENABLED` | `false` | 是否启用 UDP 协议服务器（处理器返回 bytes 自动回发） |
| `UDP_HOST` | `0.0.0.0` | UDP 监听地址 |
| `UDP_PORT` | `9001` | UDP 监听端口 |
| `UDP_MAX_MESSAGE_LENGTH` | `65536` | UDP 单数据报大小上限（字节）。超过此大小：**Linux** 上被 recvfrom 缓冲截断后仍交给 handler；**Windows** 上因 `WSAEMSGSIZE` 被丢弃，handler 收不到回调。请按协议最大报文设置 |
| `UDP_MAX_CONCURRENCY` | `256` | UDP 并发处理数据报上限（每数据报一线程，超限丢弃数据报，防洪泛线程爆炸 DoS；`≤0` 表示不限制） |
| `MQTT_ENABLED` | `false` | 是否启用 MQTT 协议服务器（MQTT 3.1.1 broker，基于可选依赖 amqtt：`pip install amqtt`；启用即缺依赖时**启动失败**）。详见 [mqtt-server.md](mqtt-server.md) |
| `MQTT_HOST` | `0.0.0.0` | MQTT 监听地址 |
| `MQTT_PORT` | `1883` | MQTT 监听端口 |
| `MQTT_MAX_CONNECTIONS` | `256` | MQTT 并发连接上限（超限拒绝新连接；`≤0` 表示不限制）。空闲/保活按 MQTT 标准 keep_alive×1.5 机制断开 |
| `MQTT_AUTH` | `none` | MQTT 连接认证：`none` = 开放 broker（默认）；`api_key` = API Key 认证（password 字段 = Key 明文，需 `API_KEYS_ENABLED=true`），详见 [api-keys.md](api-keys.md) |
| `MQTT_TLS_ENABLED` | `false` | MQTT TLS 加密监听（证书须已存在于板子——自签/内部 CA，离线部署不依赖公网） |
| `MQTT_CERT_FILE` | _未设置_ | 服务器证书（PEM）；TLS 启用时必填，缺失/不存在启动失败 |
| `MQTT_KEY_FILE` | _未设置_ | 私钥（PEM）；TLS 启用时必填 |
| `MQTT_CA_FILE` | _未设置_ | 可选：CA 证书（mTLS 校验客户端证书） |
| `MQTT_CLIENT_CERT` | `none` | 客户端证书校验：`none`/`optional`/`required`（默认单向 TLS） |
| `MQTT_MAX_TLS_VERSION` | _空_ | TLS 版本上限：`TLSv1_2`/`TLSv1_3`；空 = Python 默认 |
| `MQTT_MAX_MSGS_PER_SEC` | `0` | 每连接每秒消息数上限（`0` = 不限制）；超限消息丢弃并节流记日志，**不断开连接** |
| `MQTT_MAX_PAYLOAD_BYTES` | `0` | 单条消息负载字节上限（`0` = 不限制）；超限丢弃并记日志 |
| `CORS_ORIGINS` | `*` | CORS 允许来源，`*` 或逗号分隔列表 |
| `API_TITLE` | `Flask Server API` | Swagger 文档标题（`/docs`、`/openapi.json`） |
| `API_VERSION` | `v1` | 接口版本（同时用于 `/api/v1/health` 返回的 version 字段） |
| `API_SPEC_URL` | `/openapi.json` | OpenAPI JSON 路径 |
| `API_DOCS_URL` | `/docs` | Swagger UI 路径（CSP 会针对该路径放宽） |
| `API_DOCS_ENABLED` | `true` | API 文档开关：`false` 时 `/openapi.json`、`/docs`（Swagger UI）与 ReDoc 等文档路由整体不注册（`OPENAPI_URL_PREFIX=None` 官方禁用方式）；**参数校验不受影响**，spec 生成照常（只是不对外暴露）。减小对外文档面/攻击面时关闭 |
| `WEBAUI_ENABLED` | `true` | Webui 开关：`false` 时 `/` 与静态资源 catch-all 路由不注册（纯 API 服务裁剪；`webui/` 目录保留）。注意关闭后未匹配路径一律 404，不再回退 `index.html` |
| `EXAMPLES_ENABLED` | `true` | 示例接口开关：`false` 时演示路由（`/hello`、`/api/v1/echo`，controller/example_controller.py）不注册。`healthz`/`readyz` 探针属部署基础设施，**始终注册、不受本开关影响**。接入真实业务前建议关闭 |
| `ADMIN_UI_ENABLED` | `false` | 管理控制台开关：`false` 时控制台页面（`ADMIN_UI_PREFIX` 前缀）与数据接口（`/api/v1/admin/*`）整体不注册。静态资源在 `adminui/` 目录，与业务 WebUI（`WEBAUI_ENABLED` + `webui/`）完全正交。详见 [admin-ui.md](admin-ui.md) |
| `ADMIN_UI_PREFIX` | `/ops-console` | 控制台 URL 前缀：必须以 `/` 开头、不以 `/` 结尾、不得占用 `/api`（非法值告警回退默认）。启动时检测与已有路由冲突，冲突即 fail-fast 并提示调整 |
| `ADMIN_UI_ALLOW_IPS` | _空_ | 控制台 IP 白名单（逗号分隔，支持精确 IP 与 CIDR 如 `172.16.0.0/12`；空 = 不限制）。复用 `get_real_ip` 的可信代理解析——置于反向代理后时须把代理网段加入 `TRUSTED_PROXIES`，否则校验到的是代理 IP。非法条目告警并丢弃 |
| `SECRET_KEY` | _默认值_ | Flask 密钥，生产环境必须修改 |
| `MAX_CONTENT_LENGTH` | `16777216` | 请求体最大字节数（默认 16MB；须 > 0——0 会让所有带 body 的请求直接 413，非法值告警回退默认） |
| `SWAGGER_UI_URL` | _CDN_ | Swagger UI 资源 URL（CSS/JS 都从这里取）。`/docs` 的 CSP 会**自动放行该 URL 的 scheme://host**，因此内网镜像/私有 CDN 可直接使用 |
| `HSTS_ENABLED` | `false` | 是否注入 `Strict-Transport-Security`（仅在 HTTPS 反代之后有意义；HTTP 下浏览器会忽略该头） |
| `HSTS_MAX_AGE` | `31536000` | HSTS max-age（秒，默认 1 年）；负数告警回退默认 |
| `LOG_FORMAT` | `text` | 日志格式：`text` / `json`（JSON 便于接入 ELK）；非法值告警回退 `text` |
| `LOG_MAX_BYTES` | `10485760` | 日志单文件最大字节数（默认 10MB） |
| `LOG_BACKUP_COUNT` | `5` | 保留的历史日志文件数 |
| `LOG_TO_CONSOLE` | _随 APP_ENV_ | 是否输出日志到控制台（`development` 预设是，`staging`/`production` 否）。文件与控制台**都**关闭时，`Logger.init` 会兜底启用控制台并打一条 WARNING |
| `LOG_FILE_PATH` | _未设置_ | 日志文件路径。**未设置（`.env.example` 中默认注释）或设为空字符串 = 不写文件日志**；是否输出控制台由 `LOG_TO_CONSOLE` 单独决定，两者互不替代。设为非空路径则写文件（如项目根 `server.log`，按 `LOG_MAX_BYTES` 轮转），目录不存在时自动创建，创建失败（权限不足等）降级为控制台日志并告警，不影响启动。**若文件日志与控制台日志都关闭，`Logger.init` 会兜底启用控制台并告警，INFO 不会被静默丢弃**。测试场景建议保持未设置/置空，避免测试运行污染日志 |
| `DEBUG_SQL` | `false` | 是否打印 SQL 语句（开发调试用） |
| `SQLALCHEMY_URI` | _无_ | SQLAlchemy 数据库 URI（ORM 与 Flask-Migrate 的唯一入口；SQLite 相对路径基于 `instance/`，如 `sqlite:///storage/app.db`） |
| `SQLITE_DB_PATH` | _无_ | SQLite 数据库文件路径（**仅** `flask_server.module.sqlite` 的裸 sqlite3 封装使用；不参与 ORM/迁移，ORM 请配 `SQLALCHEMY_URI`） |
| `DB_REFLECT_ON_START` | `true` | 启动时是否反射表结构（大数据库设 `false` 改用迁移） |
| `DB_POOL_SIZE` | `10` | 数据库连接池大小（须 > 0，否则告警回退 10；仅对 MySQL 等 QueuePool 后端生效） |
| `DB_POOL_RECYCLE` | `3600` | 连接回收时间（秒） |
| `DB_POOL_PRE_PING` | `true` | 连接前 ping 检查 |
| `DB_POOL_TIMEOUT` | `30` | 获取连接超时（秒；须 > 0，否则告警回退 30；仅对 QueuePool 后端生效） |
| `INIT_SQL_PATH` | _无_ | SQL 初始化脚本文件路径（整体以 `executescript` 执行，兼容存储过程/注释内的分号） |
| `REDIS_URL` | _无_ | Redis 连接地址，未配置时使用内存缓存 |
| `STORAGE_BACKEND` | `local` | 对象存储后端：`local`（本地文件系统 `storage/`，默认）/ `s3`（S3 兼容对象存储，需安装可选依赖 `pip install boto3`；拼错告警回退 `local`）。统一接口见 [object-storage.md](object-storage.md) |
| `S3_ENDPOINT_URL` | _无_ | S3 服务端点（MinIO 等自建服务如 `http://minio:9000`；留空 = AWS S3）。自定义端点自动使用 path-style 寻址 |
| `S3_BUCKET` | _无_ | S3 桶名（`STORAGE_BACKEND=s3` 时必填，缺失则首次使用即报错） |
| `S3_ACCESS_KEY_ID` | _无_ | S3 凭据；留空时 boto3 走默认凭据链（IAM 角色 / `~/.aws/credentials` / `AWS_*` 环境变量） |
| `S3_SECRET_ACCESS_KEY` | _无_ | S3 凭据（与 `S3_ACCESS_KEY_ID` 成对使用；两者都留空才走默认凭据链） |
| `S3_REGION` | `us-east-1` | S3 区域 |
| `S3_ADDRESSING_STYLE` | `auto` | 寻址风格：`auto`（自定义端点→`path`；AWS→`virtual`）/ `path` / `virtual`；拼错告警回退 `auto` |
| `RATE_LIMIT_ENABLED` | `false` | 是否启用接口限流（按 IP+路径 顺延窗口计数） |
| `RATE_LIMIT_PER_MINUTE` | `60` | 每个 IP+路径 每分钟允许的请求数，超出返回 429。探针/监控端点（/metrics、healthz、readyz、health，含尾斜杠写法）豁免限流；超长路径的计数键自动哈希截断 |
| `TRUSTED_PROXIES` | `127.0.0.1,::1` | 可信代理 IP 列表（支持精确 IP 与 CIDR 前缀，如 `172.16.0.0/12` 覆盖 Docker 网关网段）；`get_real_ip` 仅信任来自这些地址的 `X-Forwarded-For`。⚠️ CIDR 内任何主机都可伪造 `X-Forwarded-For`（绕过限流/污染日志），请确保网段内仅含可信服务 |
| `SECURITY_HEADERS_ENABLED` | `true` | 是否注入安全响应头（X-Frame-Options/CSP 等） |
| `ETAG_ENABLED` | `true` | 条件请求：GET/HEAD 的 JSON 成功响应自动生成 `ETag`，`If-None-Match` 命中时返回 304（静态文件/流式响应不参与） |
| `AUTH_ENABLED` | `false` | 是否启用全局认证保护（开启后 /api/ 下未豁免路径需 X-AUTH-TOKEN） |
| `AUTH_APIS_ENABLED` | `true` | 认证接口开关：`false` 时 `/api/v1/auth/*` 整组路由不注册（用户体系完全由外部 IdP 接管的项目可裁剪）。与 `AUTH_ENABLED` 正交：后者控制"拦截器是否强制 token"，本开关控制"接口是否存在" |
| `AUTH_TOKEN_TTL` | `604800` | access token 有效期（秒，默认 7 天） |
| `AUTH_REFRESH_TOKEN_TTL` | `2592000` | refresh token 有效期（秒，默认 30 天） |
| `AUTH_STORE` | `memory` | 认证用户存储：`memory`（进程内，默认）/ `sqlalchemy`（需配置 DB 并迁移建表）；拼错告警回退 `memory`（不再静默退化） |
| `AUTH_LOGIN_MAX_FAILS` | `5` | 登录防爆破：同一 (用户名, 来源 IP) 连续失败次数阈值 |
| `AUTH_LOGIN_LOCK_SECONDS` | `300` | 登录防爆破：达阈值后的锁定秒数（锁定键按 (用户名, IP) 隔离，避免他人故意打错密码锁死账号） |
| `AUTH_PBKDF2_ITERATIONS` | `600000` | 密码哈希 PBKDF2-HMAC-SHA256 迭代次数（新哈希写入用；校验以哈希串内记录的迭代次数为准，可平滑升级）。`<10000` 告警回退默认；**`>1_000_000` 同样告警回退**（`config.PBKDF2_MAX_ITERATIONS` 与校验侧 `DataEncryptUtil.verify_pbkdf2` 共用同一上限——超过它的新哈希永远无法通过校验，会导致所有登录 401） |
| `RBAC_ENABLED` | `false` | 是否启用 RBAC 权限系统（依赖 `AUTH_ENABLED=true`，否则启动失败）。角色/权限模型、`@require_perm`/`@require_roles` 装饰器与管理接口，详见 [rbac.md](rbac.md) |
| `RBAC_DEFAULT_ROLE` | `user` | 新用户注册后自动授予的默认角色（启动时确保存在；空权限） |
| `RBAC_ADMIN_ROLE` | `admin` | 管理员角色名（内置角色，持通配权限 `'*'`；RBAC 管理接口以 `rbac:manage` 权限为准，默认只有 admin 覆盖） |
| `API_KEYS_ENABLED` | `false` | 是否启用 API Key 认证（机器对机器凭据，`X-API-KEY` 头与用户 Token 并行）；管理接口 `/api/v1/api-keys` 与 `@require_api_key` 装饰器随之启用，详见 [api-keys.md](api-keys.md) |
| `AUDIT_ENABLED` | `true` | 是否记录审计日志（登录/登出/注册/改密/RBAC 变更/越权拒绝等安全事件）。配置 `SQLALCHEMY_URI` 时落库 `audit_log` 表，否则降级为结构化日志行（`[AUDIT]` 前缀），详见 [audit.md](audit.md) |
| `AUDIT_RETENTION_DAYS` | `90` | 数据库审计记录保留天数（写入时惰性清理，节流最多每小时一次；`0` = 永不过期；负数告警回退默认） |
| `METRICS_ENABLED` | `true` | 是否启用 Prometheus 指标（`/metrics`） |
| `PROMETHEUS_MULTIPROC_DIR` | _无_ | 多进程指标目录。gunicorn 多 worker 时**必须设置**（指向一个目录），否则 `/metrics` 只返回被刮到的那个 worker 的数据；目录不存在会自动创建 |
| `WORKER_NUM` | `4` | gunicorn worker 数（仅 `wsgi_gunicorn.py` 生效）。`wsgi.py` / `server.py` 会显式给启动 banner 传 `worker_num=1`，单进程运行不再读此值而误报多 worker 告警 |
| `RATE_LIMIT_STORE` | `memory` | 限流计数存储：`memory`（进程内）/ `redis`（多实例准确，需 REDIS_URL）；拼错告警回退 `memory` |
| `SNOWFLAKE_WORKER_ID` | _自动_ | 雪花 ID 机器标识（0-31，仅 **32** 个槽位）。未配置时按 `(crc32(hostname) + pid) % 32` 派生——**只是尽力分散，不是唯一性保证**：按生日问题估算，至少两个副本撞到同一槽位的概率为 2 副本 **≈3%**、4 副本 **≈18%**、8 副本 **≈61%**；一旦撞号，两个副本在同一毫秒生成的 64 位 ID 会完全相同。因此**≥2 副本应显式配置**（每个副本不同值），**≥4 副本实际上必须配置**（如 K8s StatefulSet 按序号注入 / 每副本独立环境变量）；对唯一性零容忍或不想管理机器号时，直接用 `KeyGenerator.generate_uuid7()`（时间有序 UUID，零配置） |
| `SNOWFLAKE_DATACENTER_ID` | `1` | 雪花 ID 数据中心标识（0-31）。多机房/多集群各配不同值，越界回退 1 并告警 |
| `TASK_QUEUE_STREAM` | `tasks:default` | 任务队列名（Redis Streams）。详见 [任务队列](task-queue.md) |
| `TASK_QUEUE_GROUP` | `default` | 任务队列 consumer group 名 |
| `TASK_WORKER_CONCURRENCY` | `4` | 任务消费线程数（须 > 0，否则回退默认） |
| `TASK_MAX_RETRIES` | `3` | 任务最大重试次数（`0` = 失败直接进死信） |
| `TASK_RETRY_BACKOFF` | `5` | 重试退避基数（秒）：第 n 次重试延迟 = `backoff * 2**(n-1)` |
| `TASK_VISIBILITY_TIMEOUT` | `300` | 可见性超时（秒）：worker 崩溃后超过该时长的 pending 消息会被重新投递 |
| `TASK_STATUS_TTL` | `86400` | 任务状态保留时长（秒，Redis 后端为 key TTL） |
| `TASK_DEAD_LETTER_MAX` | `1000` | 死信队列上限（超出丢弃最旧的） |
| `TASK_STATUS_MAX` | `10000` | 内存后端状态表上限（防内存无界增长） |
| `TASK_RESERVE_TIMEOUT` | `2` | 单次出队阻塞时长（秒）：越小空转越频繁，越大停止响应越慢。Redis 后端的 socket 读超时会自动按此值放大（`max(5, 该值+2)`），不会因阻塞时长超过 socket 超时而误判后端不可用 |
| `TASK_WORKER_EMBEDDED` | `false` | 是否在 Web 进程内嵌任务消费者（开发便利；生产用 `scripts/worker.py`） |
| `SCHEDULER_EMBEDDED` | `false` | 是否在 Web 进程内嵌定时调度器（开发便利；生产用 `scripts/scheduler.py`）。详见 [定时任务](scheduler.md) |
| `SCHEDULER_EXECUTION` | `auto` | 调度执行模式：`auto`（有 `REDIS_URL` 走 `queue`，否则 `direct`）/ `queue` / `direct`；`queue` 未配 `REDIS_URL` 时启动失败 |
| `SCHEDULER_MISFIRE_GRACE` | `60` | 错过触发的宽限期（秒，须 > 0）：停机期间错过的触发在宽限期内补执行一次，超过则跳过 |

## 模块裁剪

各功能模块都可通过环境变量开关裁剪，按实际项目组合接口面/进程行为
（门控机制见 [architecture.md](architecture.md)：controller 按 app 的 framework_config
在注册阶段判定，`create_app(framework_config=...)` 可注入不同组合）：

| 开关 | 默认 | 关闭后裁剪的内容 |
|---|---|---|
| `AUTH_ENABLED` | `false` | 拦截器不再强制 token（认证功能整体停用；接口存在性见下行） |
| `AUTH_APIS_ENABLED` | `true` | `/api/v1/auth/*` 路由不注册 |
| `RBAC_ENABLED` | `false` | 权限装饰器退化为仅校验登录；`/api/v1/rbac/*` 路由不注册 |
| `API_KEYS_ENABLED` | `false` | API Key 系统整体停用（拦截器不识别 `X-API-KEY`；`/api/v1/api-keys` 路由不注册） |
| `AUDIT_ENABLED` | `true` | 不记录审计事件；`/api/v1/audit/*` 路由不注册 |
| `API_DOCS_ENABLED` | `true` | `/openapi.json`、`/docs` 等文档路由不注册（校验不受影响） |
| `WEBAUI_ENABLED` | `true` | `/` 与静态 catch-all 不注册 |
| `ADMIN_UI_ENABLED` | `false` | 管理控制台页面（`ADMIN_UI_PREFIX` 前缀）与 `/api/v1/admin/*` 数据接口不注册 |
| `EXAMPLES_ENABLED` | `true` | `/hello`、`/api/v1/echo` 演示路由不注册 |
| `MQTT_ENABLED` | `false` | 不启动 broker；`/api/v1/ops/mqtt` 路由不注册 |
| `TCP_ENABLED` / `UDP_ENABLED` | `false` | 对应协议服务器不启动 |
| `SOCKETIO_ENABLED` | `false` | SocketIO 不初始化 |
| `METRICS_ENABLED` | `true` | `/metrics` 不注册 |
| `RATE_LIMIT_ENABLED` | `false` | 限流不生效 |
| `TASK_WORKER_EMBEDDED` / `SCHEDULER_EMBEDDED` | `false` | 进程内 worker/调度器不启动（独立脚本部署不受影响） |

**不可裁剪**（部署基础设施）：`healthz`/`readyz` 探针、`/api/v1/ops/queue|scheduler`、
统一异常处理与安全响应头。任务队列本体（`task/` 自动发现、`enqueue_task`）无开关：
队列为惰性构建，不用时无运行开销。

## 数据库

```bash
# MySQL（建议显式指定 charset=utf8mb4 保证中文正确）
export SQLALCHEMY_URI='mysql+pymysql://username:password@host:3306/database_name?charset=utf8mb4'

# 或 SQLite（ORM + 迁移；Flask-SQLAlchemy 3 的相对路径基于 instance/，
# 实际文件为 instance/storage/app.db；固定位置请用绝对路径 sqlite:////data/app.db）
export SQLALCHEMY_URI='sqlite:///storage/app.db'

# 或 PostgreSQL（驱动二选一，见下文"PostgreSQL"小节）
# export SQLALCHEMY_URI='postgresql+psycopg://user:pass@host:5432/dbname'
# export SQLALCHEMY_URI='postgresql+pg8000://user:pass@host:5432/dbname'

# 注意：SQLITE_DB_PATH 只用于轻量封装 flask_server.module.sqlite（裸 sqlite3），
# 不参与 SQLAlchemy ORM / Flask-Migrate
# export SQLITE_DB_PATH='storage/app.db'
```

### PostgreSQL

`SQLALCHEMY_URI` 用 `postgresql+<驱动>://` 前缀选择驱动，ORM 代码零改动：

| 驱动 | URI 前缀 | 安装 | 适用 |
|---|---|---|---|
| **psycopg3**（推荐） | `postgresql+psycopg://` | `pip install ".[postgres]"` | 服务器（x86_64）与 64 位 ARM（aarch64）边缘设备——binary wheel **自带 libpq**，离线部署零系统依赖 |
| **pg8000** | `postgresql+pg8000://` | `pip install ".[postgres-pure]"` | **裁剪系统**（Buildroot/Yocto，无包管理器）与 32 位 ARM（armv7）等无 libpq 环境——纯 Python 直说 PG 协议，零系统依赖、全架构 wheel |

选型要点：

- **裁剪系统**没有包管理器，装不了 libpq，psycopg3 的纯 Python 模式（同样需要
  libpq）也不成立——这种环境**用 pg8000**。性能低于 libpq 系驱动，边缘场景的
  CRUD 负载足够；确需 libpq 性能时，在 rootfs 构建期把 libpq 交叉编译进镜像
  后可改用 psycopg3。
- **离线部署**：两个驱动都是 wheel 进离线包（方式同 boto3/amqtt）；psycopg[binary]
  按架构选 manylinux wheel（x86_64/aarch64/musl 均有），pg8000 为纯 Python wheel
  全架构通用。
- 密码含特殊字符时按 URI 规范百分号编码（`urllib.parse.quote_plus`）。
- `scripts/backup.py` / `restore.py` 支持 MySQL 与 PostgreSQL（`postgres` 子命令 /
  `all` 按方言自动分发；pg_dump/psql 经 PGPASSWORD 传递密码，容器内执行用
  `--exec-prefix`），详见 [operations-runbook.md](operations-runbook.md)「备份与恢复」。

### 反射与迁移共存约束

`DB_REFLECT_ON_START=true`（默认）时启动会将库中**未被声明式模型占用**的表反射到 metadata
（便于查询已有库表）；声明式模型（如认证的 `user` 表）先导入占据表名，同名表不会被重复
反射——"迁移建表后重启"不会因 `Table already defined` 崩溃。

建议：已有库用反射；新建表用声明式 + Migrate。超大库（数千表）反射会拖慢启动，
建议设 `DB_REFLECT_ON_START=false`。

## 缓存

- 配置 `REDIS_URL` 后自动使用 Redis 缓存（多进程/多实例场景）
- 未配置时使用内存缓存 `memory_cache`（线程安全，TTL 后台自动清理）。内存缓存**有容量上限**
  （默认 `10_000` 条，可用 `SimpleMemoryCache(max_entries=...)` 为单实例覆盖）：写入超过上限时
  按写入顺序淘汰最久未写入的键（刚写入的键不会被淘汰），并按"每累计 1000 次淘汰"限频打一条
  `WARN`，便于发现缓存长期欠配。TTL 键仍由后台线程定期清理；容量淘汰与 TTL 过期互不替代
- Redis 不可达时自动降级并冷却重试，不影响业务
- **认证 token / 防爆破计数同此策略**：配置 `REDIS_URL` 后自动落 Redis（多 worker 共享），
  不可达时回退内存缓存（单实例仍可用），恢复后自动回 Redis

## 依赖列表

```
Flask, flask-cors, Flask-SQLAlchemy, flask-migrate, flask-smorest,
marshmallow, Werkzeug, PyMySQL, waitress, MarkupSafe,
redis, python-dotenv, prometheus-client
```

可选：`Flask-SocketIO` + `simple-websocket`（WebSocket）、`eventlet`（eventlet 模式）、
`gunicorn`（Linux 生产多进程）。

> `requests` 仅 `scripts/benchmark.py` 使用，已移至 `requirements-dev.txt`，
> 不进入生产镜像。

> 配置 `LOG_FILE_PATH`（非空）时日志写入对应文件（按 `LOG_MAX_BYTES` 轮转）；
> 未配置时不写文件，控制台输出由 `LOG_TO_CONSOLE` 决定——两者都关闭时 `Logger.init`
> 会兜底启用控制台并告警（容器场景可直接用 Docker logs 采集）。
> **`storage/` 是上传文件根目录（`config.file_saved_path`），不是日志目录。**
