# Changelog

本模板项目的变更记录。格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/)，
版本号遵循 [Semantic Versioning](https://semver.org/lang/zh-CN/)。

## [Unreleased]

### 修复（边缘设备 aarch64/树莓派 实测发现的问题）

- **install.sh 拷贝清单漏 `adminui/`**：按脚本部署管理控制台后页面 404（静态目录没上板）；
  两架构同步修复，并新增 tests/test_deploy_scripts.py 锁定"运行目录 → 拷贝清单"
  的对应关系（含 README 手动部署/升级拷贝命令的检查）
- **install.sh 不创建 `storage/` 目录**：按 README 配
  `SQLALCHEMY_URI=sqlite:////.../storage/app.db` 全新部署时目录不存在 →
  "unable to open database file" 崩溃循环；两架构脚本主动 `mkdir -p`
- **README 建表片段鸡生蛋**：`from flask_server import app` 会装配完整应用，
  RBAC 启动期 init_rbac 要查角色表（表未建 → 崩溃）；改为 `create_core_app()` +
  `load_po()` 重绑真实模型再 create_all——注意单纯 `import flask_server.model`
  时 metadata 里只有占位类，create_all 会建出空库
- **aarch64 离线包依赖冲突**：MQTT 组的 pydantic 2.14.4 / pydantic_core 2.50.5
  要求 typing-extensions>=4.16.0，而 lock 钉在 4.15.0（打包闭包校验只查成员资格、
  漏了版本下界）→ 板端 pip ResolutionImpossible；升 4.16.0（纯 Python backport，
  wheel 已替换、SHA256SUMS 重算、lock 头注释说明）
- **scaffold EXCLUDE_REL_PATHS 漏 aarch64 二进制**：scaffold 复制测试每份把
  ~60MB 的 runtime/wheels 拷进 tmp，边缘设备小 tmpfs 会撑爆（实测崩溃）；
  排除清单补 aarch64 + 回归测试双架构断言

### 新增（管理控制台：内置运维界面）

- **管理控制台**（`ADMIN_UI_ENABLED`，默认关闭；页面挂 `ADMIN_UI_PREFIX` 前缀
  （默认 `/ops-console`），静态资源在独立的 `adminui/` 目录，数据接口在
  `/api/v1/admin/*`——与业务 WebUI（`WEBAUI_ENABLED` + `webui/`）完全正交：
  独立前缀/目录/开关，用户替换业务前端或关闭 webui 模块互不影响）：
  - 五个视图：概览（健康/队列/调度器/MQTT/最近审计，**各子块独立降级**——
    后端不可用时 available=False + error，聚合接口永不 500）、任务队列
    （死信列表 + 一键重放，记审计事件 `task.replayed`）、审计日志（过滤 + 分页）、
    API Key（创建/撤销，明文仅显示一次）、RBAC（角色 CRUD，内置角色保护）；
    导航按功能开关（overview.modules）与用户权限自动裁剪
  - 新增 3 个数据接口：`GET /api/v1/admin/overview`（聚合降级）、
    `GET /api/v1/admin/dead-letters`（包 task_queue.dead_letters）、
    `POST /api/v1/admin/dead-letters/<index>/replay`（包 replay_dead，
    TaskNotFound→404 / 脏数据→400）；其余视图复用既有 auth/audit/api-keys/rbac 接口
  - 授权：数据接口统一 `require_perm`（`admin:read` / `task:replay`；未登录一律 401，
    与 audit/rbac 管理接口同策略）；`/me` 响应扩展 `roles`/`permissions` 字段
    （RBAC 关闭时为空列表，向后兼容）供前端裁剪菜单
  - 安全：前缀与已有路由冲突启动期 **fail-fast**（检测必须在 controller 注册完成后——
    controller 按字母序注册、admin 排第一，自身注册时看不到用户路由）；
    可选 `ADMIN_UI_ALLOW_IPS` 白名单（精确 IP/CIDR，复用 get_real_ip 可信代理解析）；
    AUTH 关闭/登录接口裁剪时启动期显著告警；页面壳公开（与 webui 同模型），
    路径穿越防护与 webui_controller 同套 realpath 校验
  - 前端：原生 JS 单页（零构建步骤）、hash 路由、CSP 合规（script-src 'self'，
    index.html 零内联脚本——测试守护）；token 存 sessionStorage（关标签页即失效）；
    所有动态内容转义渲染（XSS 防护）
  - 已知边界（文档明示）：直接请求 `<prefix>/index.html` 经 werkzeug redirect_defaults
    重定向两跳落到首页（与 webui `/index.html` → `/` 同机制，浏览器自动跟随）；
    调度器状态为进程内语义（独立部署时显示 note，非故障）；死信下标为查询时快照
    （越界 404 刷新重试）
- 测试：tests/test_admin_ui.py **41 例**（开关裁剪/静态资源与路径安全/重定向链/
  前缀冲突 fail-fast/自定义前缀/IP 白名单/overview 降级/死信与重放（权限+审计+
  404/400 语义）/RBAC 授权（bootstrap admin vs 默认角色 403）/与 webui 正交性/
  启动告警/CSP 内联脚本守护）；test_scaffold.py +2 例（adminui 白名单/端到端）；
  test_module_switches.py 基线断言随动
- 工程接线：`_CONTROLLER_GATES` 双模块门控（页面+数据接口随同一开关）；
  scaffold `--modules adminui`；`.env.example` 新配置段；
  health_controller 抽出 `health_snapshot()`（/health 与 overview 共用口径）
- 文档：新增 docs/admin-ui.md；configuration.md 配置表（3 变量）+ 模块裁剪表；
  README 特性/结构/文档表

### 修复（Python 3.10 CI 矩阵红）

- **constraints.txt 补齐版本条件 backport 锁定**：CI 测试矩阵含 Python 3.10，
  该版本下运行时闭包多出 redis 的 async-timeout（`python_full_version < "3.11.3"`）
  与 alembic 的 tomli（`python_version < "3.11"`）——而锁文件在 3.11+ 环境生成，
  未包含两者，`test_freeze_constraints` 在 3.10 job 必红（run 43 起持续失败，
  其余 14 个 job 全绿）。现补 `async-timeout==5.0.1` / `tomli==2.5.0`
  （与 colorama 的"平台相关传递依赖一并锁定"同一原则：3.11+ 安装时环境标记
  不生效、不会安装，对安装结果无影响）
- **freeze_constraints.py 按支持矩阵并集生成**：依赖标记同时对当前环境与最低
  支持 Python（3.10）求值（任一环境需要即收录）；当前环境未安装但现有锁文件
  已有 pin 的成员保留原 pin——3.11+ 环境重新生成不再丢 backport。环境字典
  手工构建（PEP 508 标准 marker 键集，只用 stdlib；不依赖 packaging 的
  DefaultContext——并非所有版本都导出）。验证：3.10/3.12 双版本全量测试通过；
  freeze 在 3.12 重新生成 32 包（30 + 2 backport 保留），幂等

### 新增（第二批：API Key 认证 + MQTT 认证对接 / TLS / DoS 防护）

- **API Key 认证系统**（`API_KEYS_ENABLED`，默认关闭；机器对机器凭据，与用户
  Token 并行的第二条认证路径）：
  - `fsk_` 前缀 + 32 字节随机 Key；**明文只在创建响应出现一次**，存储只落
    SHA-256 哈希；scopes 复用 RBAC 权限语法（`resource:action` + 通配）
  - 全局门：`AUTH_ENABLED=true` 时拦截器识别 `X-API-KEY`（有效 Key 替代 Token；
    无效 Key 回退 Token 校验不误伤并存场景，且记审计）
  - `@require_api_key(*scopes)` 装饰器（不依赖拦截器，`AUTH_ENABLED=false` 也可用；
    功能未开启 → 503 明确报错）；`@require_perm`/`@require_roles` 对 Key 身份的
    scopes 判定/拒绝语义
  - 管理接口 `/api/v1/api-keys`（创建/列表/撤销，需 `api-key:manage` 权限，
    随模块裁剪）；存储跟随 AUTH_STORE（memory / sqlalchemy `api_key` 表）
  - 审计事件：apikey.created/revoked/verify、authz.check（Key 越权）、mqtt.connect
- **MQTT 认证对接**：`MQTT_AUTH=api_key` 自动接线 `on_authenticate`（CONNECT 的
  password 字段 = Key 明文；存储异常 fail-closed）；或手动
  `mqtt_server.on_authenticate(mqtt_authenticator)`
- **MQTT TLS**：`MQTT_TLS_ENABLED` + `MQTT_CERT_FILE`/`MQTT_KEY_FILE`（自签/内部
  CA 均可——离线部署不依赖公网）；mTLS（`MQTT_CA_FILE` + `MQTT_CLIENT_CERT=
  optional/required`）；`MQTT_MAX_TLS_VERSION`；证书缺失/不存在启动期 fail-fast
- **MQTT DoS 防护**：`MQTT_MAX_MSGS_PER_SEC`（每连接每秒消息数）与
  `MQTT_MAX_PAYLOAD_BYTES`（单条负载上限）——超限消息丢弃并节流记日志（同一
  client+原因每 10s 最多一条），**不断开连接**（避免合法设备被踢后重连风暴）
- 测试：tests/test_api_key.py 24 例（校验/存储/服务/装配/拦截器/装饰器/管理接口/
  审计/MQTT 对接，含并发同名创建唯一性）、tests/test_mqtt_server.py +6 例
  （自签证书 TLS 往返端到端、TLS 配置 fail-fast ×2、限速固定窗口单元、限速端到端
  不断连、负载上限）
- 文档：新增 docs/api-keys.md；mqtt-server.md 配置表/部署注意同步（TLS/限速/
  MQTT_AUTH）；configuration.md 10 个新变量行 + 模块裁剪表；README 特性条目；
  .env.example 同步

### 新增（PostgreSQL 支持）

- **PostgreSQL 作为一等数据库后端**：`SQLALCHEMY_URI` 用 `postgresql+<驱动>://` 前缀
  选择驱动，ORM 代码零改动（SQLAlchemy dialect）。双驱动按部署形态选型：
  - **psycopg3**（`.[postgres]` extras）：服务器（x86_64）与 64 位 ARM 边缘设备——
    binary wheel 自带 libpq（静态打包），离线部署零系统依赖
  - **pg8000**（`.[postgres-pure]` extras）：**裁剪系统**（Buildroot/Yocto，无包管理器）
    与 32 位 ARM（armv7）等无 libpq 环境——纯 Python 直说 PG 协议，零系统依赖、
    全架构 wheel；边缘 CRUD 负载性能足够
- **测试**：`tests/test_sqlalchemy_integration.py` 的建库逻辑按 URI 驱动分发
  （MySQL: pymysql / PostgreSQL: psycopg→pg8000，幂等）；同一套用例两驱动各跑一遍
- **CI**：新增 `test-postgres` job（postgres:16 service；psycopg3 跑全量集成+sqlite，
  pg8000 跑集成），与 `test-mysql` 对称
- 文档：configuration.md 新增"PostgreSQL"小节（驱动选型表/裁剪系统要点/离线部署/
  URI 编码）；README 数据库特性更新；requirements 注释段与 extras 同步
- 已知边界：`scripts/verify_real_env.py` 仍为 MySQL 专用（真实环境验证工具）；
  `scripts/backup.py` / `restore.py` 的 PostgreSQL 支持见下方"备份与恢复"条目
- **备份与恢复脚本支持 PostgreSQL**：`backup.py postgres`（pg_dump 纯 SQL + gzip，
  PGPASSWORD 传递密码，`--exec-prefix` 容器内执行）；`restore.py postgres`（psql
  灌入，演练直接 `--target-uri` 指向演练库——pg_dump 不带 CREATE DATABASE/USE，
  无需 rewrite）；`all` 子命令按 SQLALCHEMY_URI 方言自动分发；`mysql`/`postgres`
  子命令带方言守卫（拿错引擎给可操作报错）。测试 +16 例（命令构造/密码不落
  argv/失败删残文件/缺客户端指引/exec-prefix/方言守卫/确认门槛）。
  runbook 与 configuration.md 同步
- **离线部署包内置 PG 驱动**：aarch64 包 += psycopg + psycopg-binary（wheel 自带
  libpq，闭包校验 58 wheel 通过，SHA256SUMS 重算自验通过）；armv7 包 += pg8000 +
  scramp + asn1crypto（纯 Python 零系统依赖，闭包校验 35 wheel 通过）；两包 lock
  新增带注释的条目组、README 第 15 节同步（aarch64 注明裁剪/musl 系统的 pg8000
  回退路径）

### 新增（功能增强第一批：HEALTHCHECK / scaffold --modules / 预签名 PUT / 调度器时区）

- **Dockerfile HEALTHCHECK**：镜像内置健康检查（`python:3.12-slim` 无 curl，用标准库
  urllib 探测 `healthz`；端口跟随 `SERVER_PORT`）。刻意用 liveness 语义（healthz）
  而非 readyz——依赖故障属"就绪"语义，不应触发容器重启循环
- **scaffold.py `--modules`**：生成新项目时按白名单裁剪模块开关（写入生成的
  `.env.example`：选中→true，未选→false，含默认开启项）。14 个模块名 + 预设
  `all`/`api`；rbac 自动补 auth（启动期依赖）；mqtt/socketio 给出可选依赖提示；
  非法模块名校验先于复制（不留半成品）。纯函数 `parse_module_selection` /
  `apply_module_selection` 可单测
- **对象存储预签名 PUT**：`object_storage.presigned_put_url(key, expires,
  content_type)`（仅 S3 后端；local 抛 StorageError）。`content_type` 参与 SigV4
  签名——上传方必须携带相同 Content-Type 头（文档明示），补齐"前端直传"闭环
- **调度器时区支持**：`@scheduled(..., tz='Asia/Shanghai')`（IANA 名，zoneinfo）——
  cron 按指定时区墙钟求值，与服务器时区无关；未知时区声明处 fail-fast；tz 用于
  interval 计划报错（相对启动时刻计时与时区无关）；describe 输出带 `[时区]`。
  实现中修复了跳跃推进的 aware/naive 混用（datetime 重构未携带 tzinfo 的 TypeError）
- 测试：test_scheduler.py +8 例（时区求值/未知时区/旧行为回归/describe/装饰器联动）、
  test_object_storage.py +4 例（PUT URL 形态/假 S3 真实 PUT 往返/local 不支持/门面委托）、
  test_scaffold.py +9 例（解析/白名单语义/缺失键跳过/CLI 端到端/校验先于复制）

### 新增（模块裁剪开关）

- **按配置开关裁剪功能模块**：脚手架功能面可按实际项目组合，全部经 `.env` 开关控制
  （门控在 `register_controllers` 按每个 app 的 framework_config 于注册阶段判定，
  `create_app(framework_config=...)` 注入不同组合即得到不同路由集合）：
  - 新开关 4 个（默认全开，向后兼容）：`WEBAUI_ENABLED`（'/' 与静态 catch-all）、
    `API_DOCS_ENABLED`（/openapi.json + /docs 整组文档路由，OPENAPI_URL_PREFIX=None
    官方禁用方式，参数校验不受影响）、`AUTH_APIS_ENABLED`（/api/v1/auth/* 整组，
    与 AUTH_ENABLED 正交）、`EXAMPLES_ENABLED`（/hello、/api/v1/echo 演示路由）
  - 内置管理/查询接口随所属模块走：`RBAC_ENABLED=false` → /api/v1/rbac/* 不注册；
    `AUDIT_ENABLED=false` → /api/v1/audit/* 不注册；`MQTT_ENABLED=false` →
    /api/v1/ops/mqtt 不注册（该视图拆至 mqtt_ops_controller.py）
  - 不可裁剪（部署基础设施）：healthz/readyz 探针（hello_controller 拆分为
    health_controller + example_controller）、/api/v1/ops/queue|scheduler、
    统一异常处理与安全响应头
  - 裁剪的模块记 INFO 日志说明；docs/configuration.md 新增"模块裁剪"开关总表，
    .env.example / architecture.md / README 同步；tests/test_module_switches.py 9 例
    （url_map 断言，默认组合基线 + 单开关 + 组合裁剪 + 按 app 注入）

### 新增（RBAC 权限 / 审计日志 / 对象存储 / MQTT 服务器）

- **RBAC 权限系统**（`RBAC_ENABLED`，默认关闭）：角色→权限集合 / 用户→角色集合模型，
  权限串 `resource:action` 支持 `*` 与 `resource:*` 通配；`@require_perm` /
  `@require_roles` 视图装饰器（未登录 401 code 4002 / 缺权限 403 code 4005 + 自动审计）；
  内置 admin（`*`）与默认角色（新用户注册自动授予，空权限）；**bootstrap**：启用 RBAC 后
  第一个注册的用户自动成为 admin（否则无人能执行角色管理）；管理接口 `/api/v1/rbac/*`
  （要求 rbac:manage 权限，默认只有 admin 覆盖；内置角色不可经接口覆盖/删除）；
  存储跟随 AUTH_STORE（memory / sqlalchemy，`rbac_role` + `rbac_user_role` 表）；
  RBAC_ENABLED=true 但 AUTH_ENABLED=false → 启动失败（fail-fast）。
  详见 docs/rbac.md 与 examples/controller/rbac_demo_controller.py
- **持久化审计日志**（`AUDIT_ENABLED`，默认开启）：登录成功/失败/锁定、登出、注册、改密、
  令牌刷新与重用检测、RBAC 角色变更、越权拒绝（authz.check/denied）等安全事件落库
  `audit_log` 表；未配置数据库时自动降级为 `[AUDIT]` 前缀结构化日志行
  （success→INFO、其余→WARN，便于日志侧告警过滤）；审计写入失败只记日志、绝不破坏
  业务主流程；`AUDIT_RETENTION_DAYS`（默认 90）写入时惰性清理过期记录（节流最多每小时
  一次）；分页查询接口 `/api/v1/audit/logs`（action/username/result/时间范围过滤，
  要求 audit:read 权限）。详见 docs/audit.md
- **对象存储**（`STORAGE_BACKEND=local|s3`，默认 local）：统一 put/get/delete/exists/list/
  presigned_url 接口；本地后端复用 LocalFileStorage（路径穿越防护内置）；S3 后端基于可选
  依赖 boto3（纯 Python，全架构 wheel），支持 AWS S3 / MinIO 等，自定义端点自动 path-style
  寻址、凭据留空走 boto3 默认凭据链；key 校验（反斜杠归一/前导斜杠去除/`..` 拒绝）两后端
  安全语义一致；s3 后端缺 boto3 或缺 S3_BUCKET → 首次使用 fail-fast 并给出明确原因
  （绝不静默写本地）。详见 docs/object-storage.md
- **MQTT 协议服务器**（`MQTT_ENABLED`，默认关闭；可选依赖 amqtt）：基于 amqtt 的 MQTT 3.1.1
  broker，与 TCP/UDP 相同的 `handler/` 自动发现风格——`@mqtt_server.on_message(client, topic,
  payload, qos)` 等 5 个钩子；QoS 0/1/2、主题通配（+/#）、retained 消息、last will、保活
  均由 amqtt 实现；分发模型为每连接一个串行分发线程（连接内保序、连接间并行，与 TCP 服务器
  线程模型一致）；`on_authenticate` 认证钩子（False 拒绝、异常 fail-closed、未注册=开放
  broker）；`mqtt_server.publish()` 线程安全服务端发布（handler 线程内可调用）；
  MQTT_ENABLED=true 但缺 amqtt → 启动失败（fail-fast）；并入 `start_protocol_servers()`
  （复用 gunicorn 多 worker 端口冲突防护）。详见 docs/mqtt-server.md 与
  examples/protocol/mqtt_demo.py
- **运维状态端点**：`GET /api/v1/ops/mqtt`（MQTT broker 状态快照：连接数/订阅数/retained 数；
  未运行时 running=False + 配置说明，与 queue/scheduler 端点同约定）
- **配置与装配**：新增环境变量 RBAC_ENABLED / RBAC_DEFAULT_ROLE / RBAC_ADMIN_ROLE /
  AUDIT_ENABLED / AUDIT_RETENTION_DAYS / STORAGE_BACKEND / S3_* / MQTT_*（.env.example、
  configuration.md 同步）；`init_components` 装配顺序 限流→认证→RBAC→指标；启动 banner 新增
  RBAC/AUDIT/MQTT/STORAGE 行；生产自检新增：多 worker + RBAC memory 存储、s3 后端缺
  S3_BUCKET、协议服务器端口冲突告警扩展含 MQTT
- **错误码**：新增 `ErrorCode.FORBIDDEN = 4005`（已登录但缺少角色/权限；4004 保持示例/文档
  中"资源不存在"的非正式用法，不混用）
- **测试**：tests/test_rbac.py 30 例、tests/test_audit.py 18 例、tests/test_object_storage.py
  16 例（含假 S3 HTTP 服务 + boto3 端到端）、tests/test_mqtt_server.py 15 例（原生 socket
  构造 MQTT 报文端到端验证，不依赖 amqtt 客户端）、tests/test_ops_controller.py 增 2 例
  （ops/mqtt 端点）；全量 965 例、覆盖率 90.30%（代码评审修复与模块裁剪后
  最终为 984 例、90.15%）
- **依赖**：boto3 / amqtt 均为可选依赖（pyproject `[s3]` / `[mqtt]` 分组 + requirements.txt
  注释段 + requirements-dev.txt 测试覆盖）；零依赖启动不受影响；ARM 离线部署包已内置两组件
  闭包（aarch64 含 MQTT+S3，armv7 含 S3——amqtt 原生依赖无 armv7 wheel），详见各部署 README
  第 15 节
### 修复（代码评审）

- **gunicorn 入口 MQTT fail-fast 不再引发 worker 崩溃循环**：`post_worker_init`
  的异常捕获从 `OSError` 扩展为 `(OSError, RuntimeError)`——MQTT 的 fail-fast
  （amqtt 未安装/启动超时）抛 RuntimeError，穿出钩子会导致 master 无限重拉
  worker；多 worker 跳过告警文案同步为 TCP/UDP/MQTT。生产自检新增
  "MQTT_ENABLED=true 但 amqtt 未安装"告警（test_gunicorn/test_banner 覆盖）
- **RBAC bootstrap 原子化**：`assignment_count()==0 → assign` 两步合并为存储层
  `bootstrap_assign`（memory 存储全程持锁，sqlalchemy 存储单事务），并发注册
  不再可能同时看到零分配而全部成为 admin；`RBAC_DEFAULT_ROLE` 与
  `RBAC_ADMIN_ROLE` 同名时启动期报错（否则新用户直接获得 `*` 权限）；
  docs/rbac.md 补充 memory 存储重启再引导、跨进程残余窗口与 RBAC 关闭时的
  降级语义说明
- **RBAC 用户端点校验 uid 存在性**：`/api/v1/rbac/users/<uid>/*` 对不存在的
  用户返回 400（code 1001），防止创建无外键约束的悬挂角色关联
- **审计时间参数归一化**：`start_time`/`end_time` 支持 `Z`/时区偏移后缀
  （Python 3.10 的 `fromisoformat` 不识别 Z），带时区的值转为服务器本地
  naive 时间再比较（与 `create_time` 写入语义对齐）
- **审计查询 503 响应改用 `ErrorCode.DEPENDENCY_NOT_READY`**（消除魔法数字 5030，
  与 error_code.py 单一事实来源约定一致）
- **文档修正**：README 删除两处重复的特性 bullet；`audit_log` 模型注释的动作
  枚举示例修正为 `auth.login`/`authz.check`（结果由 result 字段区分）；
  docs/audit.md 增加"配了 SQLALCHEMY_URI 但忘跑迁移 → 每条审计写失败刷 ERROR"
  的上线提醒

### 新增（freeze 锁定加固 + 部署打包脚本化 + 运维状态端点）

- **freeze_constraints 加固**：闭包内有包未安装时**拒绝生成**（退出码 1）——
  残缺的约束比没有约束更危险。历史教训：0.9.2 给 requirements.txt 加 cryptography
  时 constraints.txt 被手工编辑，漏了它的传递依赖 cffi/pycparser，直到 aarch64
  离线打包按 wheel 元数据做闭包校验才暴露。**重新生成 constraints.txt 补齐
  `cffi==2.1.1` / `pycparser==3.12`**（28 → 30 个包）；新增
  `tests/test_freeze_constraints.py` 机器校验"闭包内的包都被锁定"+ cryptography
  的传递依赖在闭包内（防手工编辑漂移与闭包计算回归）
- **部署打包脚本化**：`scripts/build_deploy_package.py --arch armv7|aarch64`
  （`make package-armv7` / `make package-aarch64`）——lock 解析、与 requirements.txt
  的范围检查（防漂移；各架构有意排除如 armv7 的 cryptography 在 ARCH_CONFIG 声明）、
  逐包 `pip download --no-deps` 交叉下载（`--platform`；不能整体解析——pip 按构建机
  平台评估标记）、按目标板环境做依赖闭包校验（redis 的 async-timeout 等补丁级标记
  按包实际运行时 3.11.18 评估）、SHA256SUMS 生成（保留注释头、LF 无 BOM、规范排序、
  幂等）、重算哈希自验。17 个单测；两个既有包验证通过（aarch64 全链路 exit 0，
  生成内容与既有文件一致；armv7 缺 runtime tarball 时正确拒绝并给下载指引）
- **运维状态端点**：`flask_server/controller/ops_controller.py`——
  `GET /api/v1/ops/queue`（队列统计；后端不可用时 `available=false` + 原因，端点
  不报 500）、`GET /api/v1/ops/scheduler`（调度器快照；本进程未运行调度器时返回
  `running=false` + 已注册计划清单 + 说明）。`AUTH_ENABLED=true` 时由全局拦截器
  自动保护（ops 不在豁免列表）；OpenAPI 声明 XAuthToken 安全方案；6 个测试。
  api-conventions/task-queue/scheduler/README 文档同步

### 新增（定时任务调度器）

- **定时任务调度器**：`flask_server/module/scheduler.py` + `scripts/scheduler.py`——
  补上"按时间表执行"这块与任务队列配套的触发层能力：
  - 声明：`flask_server/task/` 下 `@scheduled('name', cron='0 3 * * *')` 或
    `@scheduled('name', every=300)` 即自动发现（与 `@task` 共用一套自动导入）；
    cron 支持 Vixie 子集（`*` / 范围 / 步长 / 列表）与 `@daily` 等别名，按服务器
    本地时区求值；不可满足的表达式（如 2 月 30 日）与非法参数在**声明处 fail-fast**
  - 执行模式（`SCHEDULER_EXECUTION=auto|queue|direct`）：`auto` 按有无 `REDIS_URL`
    自动选择——queue 模式入队任务队列由 worker 执行（重试/死信/状态查询/重放全部
    复用任务队列机制）；direct 模式在调度器进程内直接执行（每次触发一个线程，
    在途保护：上一次未结束跳过本次记 busy）。显式 queue 但未配置 Redis 时启动失败
  - 多实例去重：配置 Redis 时每次触发抢 `SET NX` 锁（键含触发时刻，TTL=周期+宽限期），
    同一触发至多被一个实例处理；锁后端故障尽力去重（告警放行，不停摆）；
    未配置 Redis 时无锁，只应运行一个实例（banner 对"内嵌+多 worker+无 Redis"告警）
  - 错过触发（misfire）：`SCHEDULER_MISFIRE_GRACE`（默认 60s）宽限期内恢复后补执行
    一次，超过则跳过（不追赶，避免停机重启后触发风暴）
  - 运行：独立进程 `python scripts/scheduler.py`（`--list` 查看计划；无计划时退出码 0
    避免容器重启循环，与 worker 同约定）；开发便利 `SCHEDULER_EMBEDDED=true` 内嵌
    Web 进程（启动失败降级为不启动并告警，不拖垮 HTTP 服务）
  - 可观测性：新指标 `scheduler_jobs_total{result}`（success/error/enqueued/misfire/
    busy/lock_held）；`Scheduler.status()` 状态快照（下次触发/上次结果/运行次数等）
  - 配置：`SCHEDULER_EMBEDDED` / `SCHEDULER_EXECUTION` / `SCHEDULER_MISFIRE_GRACE`
  - 文档：`docs/scheduler.md`（三步接入/执行模式/cron 参考/语义保证/部署注意）；
    README、architecture、configuration、api-conventions、monitoring 同步；
    `make scheduler`；examples 新增 `task/scheduled_demo.py`
  - 测试：`tests/test_scheduler.py` 75 例（cron 解析/装饰器/引擎 direct+queue/
    触发锁/misfire/busy/生命周期边界（僵尸循环保护、停止超时、循环异常）/
    单例函数/配置回退/banner/CLI/内嵌降级）

### 新增（P0 生产就绪补强）

- **可观测性一键栈**：`docker-compose.monitoring.yml`（prometheus + alertmanager + grafana，
  `--profile monitoring` 启用；经 `include` 并入 dev/prod 编排，与应用同网络，Prometheus 以
  服务名抓 `app:5000/metrics`，无需宿主端口）。预置 Grafana dashboard
  （`monitoring/grafana/dashboards/flask-server.json`，基于应用 6 个指标，provisioning 自动导入）
  与 7 条告警规则（`monitoring/alerts.yml`：可用性/错误率/延迟/限流/锁定/任务队列）；
  Alertmanager 默认 null receiver，文档给出真实通知渠道接法。详见 `docs/monitoring.md`。
- **备份/恢复工具**：`scripts/backup.py`（mysqldump 逻辑备份——密码经 MYSQL_PWD 环境变量
  传递不落 argv；Redis 键值逻辑备份含剩余 TTL，stream 键默认跳过；`--retain` 过期自动清理；
  `--exec-prefix` 支持容器内执行）与 `scripts/restore.py`（交互确认/`--yes` 门槛，MySQL 经
  stdin 灌入，Redis 按类型重放 + TTL 续期）；新增 30 个单测（全部 fake 客户端，不依赖真实
  中间件）；运维手册新增「备份与恢复」一节（cron/systemd 定时示例、恢复演练清单、保留策略）。
- **发布门禁**：`release.yml` 的 `test` job 升级为与 CI 对齐的完整门禁——`constraints.txt`
  锁版本安装 + ruff + mypy + 85% 覆盖率门槛（此前只跑裸 pytest，lint/类型问题可随 tag 发布）。
- **密钥生成工具**：`scripts/gen_secrets.py`（SECRET_KEY / MySQL / Redis 口令；urlsafe 字符集
  不破坏 shell 与 compose `${VAR}` 插值；`--out` 落盘 0600、已存在拒绝覆盖）；`docs/secrets.md`
  覆盖密钥清单、存放与注入方式、轮换影响矩阵与常见错误。

## [0.9.2] - 2026-12-10

### 修复（Docker / Linux 全链路实测发现）

- **Docker 部署默认连不上 MySQL（P0）**：`mysql:8.0` 官方镜像建的是
  `caching_sha2_password` 账号，PyMySQL 在非 TLS 连接下完成该认证需要 `cryptography`，
  而依赖清单里没有它——dev/prod 两套编排首次启动都会 app `unhealthy`、`readyz` 503，
  日志是 `'cryptography' package is required for sha256_password or
  caching_sha2_password auth methods`。现在 `requirements.txt` / `pyproject.toml`
  显式声明并锁进 `constraints.txt`；文档同时给出 `--default-authentication-plugin=
  mysql_native_password` 的替代方案。
- **waitress 的"优雅关闭"实际是崩溃退出（P0）**：信号处理器里 `server.close()` 关掉了
  正被 `select()` 轮询的监听 fd，主循环抛 `OSError: [Errno 9] Bad file descriptor`
  （PEP 475 会拿已关闭的 fd 重试）→ 日志写 "serve loop crashed"、**退出码 1**、
  在途请求被 `os._exit` 掐断（实测 6s 慢请求在 SIGTERM 后 27ms 内断开）。
  改为：处理器只标记 + 起看门狗 + 抛 `_StopRequested` 打断主循环，`main()` 用
  `task_dispatcher.shutdown(timeout=GRACEFUL_TIMEOUT)` drain 后再关连接 → **退出码 0**。
  新增回归：`test_signal_handler_breaks_serve_loop_without_closing`、
  `test_drain_in_flight_*`、`test_main_exits_0_on_signal_and_drains`。
- **`restart` 与 worker 退出码共同导致重启风暴**：`scripts/worker.py` 在"未注册任务"时
  返回 1，而 prod compose 的 worker 是 `restart: unless-stopped` → 无限重启。
  两处都改：worker 在"没有活可干"时返回 **0**；worker 服务的 restart 策略改为
  `on-failure:5`（`unless-stopped` 对退出码 0 同样会重启，只改退出码止不住循环）。
- **prod 编排日志不落盘**：`./logs` 是 bind mount，Docker 把它建成 `root:root 755`，
  容器内 `appuser(1000)` 写不进去，`server.log` 从不生成（且不易察觉）。
  改为 named volume `logs_data`（镜像里预建 `/app/logs` 且属主为 appuser，
  空卷初始化时继承属主），并在 Dockerfile 里预建目录；bind mount 用法与
  `chown 1000:1000` 的要求写进文档。
- **dev 与 prod 共用数据卷**：两套编排在同一目录下共享 compose project name，
  同名卷会让"先跑 dev 再跑 prod"直接复用开发库。prod 卷改名为
  `mysql_data_prod` / `redis_data_prod`。
- **SQLAlchemy 2.1 不兼容**：`Flask-SQLAlchemy` 只要求 `>=2.0`，不锁上限时
  `pip install -r requirements.txt` 会装到 2.1，触发
  `TypeError: 'InternalTraversal' object is not callable`（2.1.10 实测 9 个用例失败）。
  `requirements.txt` / `pyproject.toml` 增加 `SQLAlchemy>=2.0.36,<2.1`，
  文档与快速开始统一加 `-c constraints.txt`。
- **eventlet monkey_patch 打得太晚**：补丁原先在 `factory.py` 导入期执行，此时
  Flask/Werkzeug 已导入，eventlet 遍历已存在对象时抛
  `Working outside of application context`，每个 gunicorn worker 刷 5 条异常。
  新增 `flask_server/async_bootstrap.py`：入口脚本（`server.py` / `wsgi_gunicorn.py`）
  在导入 Flask **之前**调用 `prepare_async_mode()`。该模块刻意不读 `ConfigProxy`
  （读它的属性会 `from flask import current_app`，等于又把 Flask 拉进来），
  而是直接读环境变量 + 项目根 `.env`。
  另修两处 eventlet 细节：① gunicorn 的 `EventletWorker` 会**无条件**再打一次补丁，
  而 eventlet 的 `monkey_patch` 不幂等 → 打完后把入口替换为 no-op；
  ② 用 `monkey_patch(os=False)`，避免 eventlet 把 `os.write` 也变绿后，
  gunicorn arbiter 的 wakeup 管道写入触发
  `RuntimeError: do not call blocking functions from the mainloop`（SIGTERM 退出码 1）。
  新增 `tests/test_async_bootstrap.py`。
- **`[gunicorn] starting on ...` 被打印多次**：fork 前 stdout 未 flush，
  每个 worker 各刷一次缓冲区。加 `flush=True`。
- **`verify_real_env.py` 两处必然失败**：① `--mysql-uri` 传参时 migrate 子进程拿不到
  URI（`flask db` 命令组不存在 → "No such command 'db'"），现在显式注入子进程环境；
  ② 末尾"user 行落在 MySQL"断言隐含要求 `AUTH_STORE=sqlalchemy`，而 `.env.example`
  默认 `memory`，现在脚本内强制切到 sqlalchemy 并注释说明。
- **`_e2e` 与代码/文档漂移**（长期不在 CI 里跑，已积压）：`base_env()` 会清空
  `SQLALCHEMY_URI`/`REDIS_URL`，导致 README 承诺的"export 环境变量优先"实际不生效
  （导入期快照原始环境修复，`redis_url()` 同源）；UDP 截断期望 58B→64B（实现按
  `max_message_length` 截断）；非法 JSON 期望 `code=-1`→`1001`；refresh 重用检测后
  新 token 应被一并吊销（原用例断言相反）；scaffold 版本/README 用例数/覆盖率/
  `stop_grace_period` 改为与源文件动态比对而不是硬编码；死信重放改为校验 CLI 文档与
  `replay_dead` 的 args/kwargs 实现；`e2e_misc` 的 `split('重放一条死信')` IndexError
  与"Windows 专属断言在 POSIX 上误报"一并修掉。

## [0.9.1] - 2026-11-21

### 修复（GitHub Actions 首轮）

- **TCP `stop()` 在 Linux 上会卡住**：`_close_all_connections()` 只 `close()` 不保证唤醒
  另一线程中阻塞的 `recv()`，在途 handler 计数永远不归零，`stop()` 会等到
  `TCP_IDLE_TIMEOUT`（默认 300s）。改为先 `shutdown(SHUT_RDWR)` 再 `close()`；
  补 `test_close_all_connections_shuts_down_before_close`
- **`_is_path_safe` 跨平台不一致**：POSIX 上把 `..\\..\\etc\\passwd` 当普通文件名，
  CI（Linux）的穿越用例失败。校验前把反斜杠归一为正斜杠，安全边界跨平台一致
- **默认 logger 在复用外部 handler 时吞掉 INFO**：conftest 把父 logger level 恢复成
  `NOTSET` 后，`_default_logger` 复用缓存实例却没有补默认级别，`DEBUG_SQL` 的 INFO
  在只跑 sqlite 用例的 CI job 里不输出。现在缓存命中时也会补齐 `config.log_level`；
  补回归用例
- CI 失败详情：`test (3.12)` / `test-locked-deps` 各 2 例（TCP 关闭 + WebUI 路径），
  `test-mysql` 1 例（DEBUG_SQL 日志）

### 验证

- 全量：**742 个用例**（736 passed / 6 skipped），覆盖率 **91.86%**

## [0.9.0] - 2026-11-21

### 变更（app 容器）

- **日志按 app 隔离**：新增 `Logger.configure(app, cfg)`，每个 app 在
  `app.extensions['flask_server.logger']` 持有独立 `logging.Logger`
  （独立 handler/级别/格式，名字 `flask_server.app.<id>`）；无 app 上下文时回退
  进程默认 logger（首次使用时按默认配置初始化）。移除 `import flask_server.util`
  时的日志初始化副作用
- **指标按 app 隔离**：新增 `MetricsBundle`（独立 `CollectorRegistry` + Counter/Histogram），
  `init_metrics(app, cfg)` 把 bundle 写入 `app.extensions['flask_server.metrics']`；
  `/metrics` 输出当前 app 的 registry，多 app 不再在默认 registry 里重名冲突。
  埋点统一为 `inc_rate_limited/inc_login_locked/inc_task_rejected/inc_task_processed`
- **DB 登记到 app 容器**：`init_SQLAlchemy/init_Migrate` 把实例写入
  `app.extensions['flask_server.db']` / `['flask_server.migrate']`；新增
  `flask_server/module/container.py`（扩展键 + `get_db/get_logger/get_metrics`）与
  `flask_server.module.get_db`；health/auth 改为按当前 app 解析 db
- 新增测试 `tests/test_app_container.py`：logger/metrics/db 的 app 隔离、
  `create_core_app` 不装配 HTTP 栈、无上下文回退行为

### 说明（仍未完成）

- SQLAlchemy 的 `db` **对象本身仍是进程级单例**（Flask-SQLAlchemy 限制）：同进程只能绑一个
  `SQLALCHEMY_URI`（换库会抛 `RuntimeError`），现在只是把该实例登记进每个 app 的容器。
  真正"同进程两套独立 DB"仍需多进程；Prometheus 多进程聚合仍用 `PROMETHEUS_MULTIPROC_DIR`
- 全量：**740 个用例**（734 passed / 6 skipped），覆盖率 **91.85%**

## [0.8.0] - 2026-11-21

### 变更（架构）

- **移除导入期应用装配**：`import flask_server` 现在只加载 `config`，不再执行
  `create_app()`（不连 DB、不扫描 controller/handler、不初始化 HTTP 栈）。
  `from flask_server import app` 仍兼容，但改为 PEP 562 惰性创建、首次访问才装配
- **入口拆分**：`flask_server/app.py` 重命名为 `flask_server/factory.py`（只放
  `create_app()` / `create_core_app()`）；新增 `flask_server/wsgi.py` 作为**唯一**的
  模块级 `app = create_app()`；`FLASK_APP` / gunicorn 统一改为 `flask_server.wsgi:app`
- **worker 最小应用**：新增 `create_core_app()`（配置 + SQLAlchemy/Migrate，无 CORS/
  OpenAPI/限流/认证/指标/控制器）；`scripts/worker.py` 改用它，不再为了 app context
  装配整个 HTTP 应用；`init_SQLAlchemy` 增加 `reflect=` 参数，worker 启动不反射表结构
- **handler 自动发现不再依赖导入副作用**：`flask_server.handler` 包导入不再扫描文件；
  由 `start_protocol_servers()` 在真正需要协议服务器时显式调用 `auto_import_handlers()`
- `flask_server/__init__.py` 改为轻量惰性导出（config/app/api/socketio/create_app/
  create_core_app/json_response + util 常用工具），其余名字仍按普通子模块导入

### 测试（覆盖率补齐）

- `flask_server/module/sqlite.py`：75% → **92%**（补 execute/fetch 的 locked 重试与
  非 locked 回滚、未启用报错、DEBUG_SQL、工作线程独立连接与 PRAGMA 失败、init SQL 失败回滚）
- `flask_server/util/async_task_util.py`：75% → **95%**（补 async_run_func/do_run_func、
  命令启动失败、executor.submit 失败释放信号量、submit 透传、SubprocessTask 启动/停止
  异常路径与 watch_process 非 0 退出回调）
- 全量：**735 个用例**（729 passed / 6 skipped），覆盖率 **91.76%**

### 文档

- `docs/architecture.md` 更新启动流程、入口职责、导入语义与"0.9 候选"（db/metrics/logger
  仍是进程级单例）；`docs/development.md` 更新 `flask_server.factory` / `flask_server.wsgi`
  用法；README 目录结构、示例与审计报告同步；`examples/component` 注释改为
  "不要依赖模块级 app 单例"

## [0.7.0] - 2026-11-21

### 新增

- **错误码枚举**：新增 `flask_server/util/error_code.py::ErrorCode`，controller 不再散落
  `4001/4002/5030` 魔法数字；`GraceResult.OK/PARAM_ERROR/INNER_ERROR` 改为引用同一枚举，
  数值契约不变（有回归用例锁定）
- **OpenAPI 安全方案**：`/openapi.json` 新增 `components.securitySchemes.XAuthToken`
  （`X-AUTH-TOKEN` 请求头），`/api/v1/auth/me` 等受保护接口用 `@blp.doc(security=...)`
  标注，生成的 SDK 能识别认证要求
- **ETag / 条件请求**：`ETAG_ENABLED=true`（默认）时，GET/HEAD 的 JSON 成功响应自动生成
  `ETag`，`If-None-Match` 命中返回 304（空 body）；静态文件/流式响应不参与
- **分页工具**：`flask_server.util.paginate` + `PageSchema` / `PaginationQuerySchema`，
  SQLAlchemy Query 走原生分页、普通列表按切片，响应体统一为
  `{items, page, per_page, total, pages}`
- **限流配额响应头**：所有响应（含 429）带 `X-RateLimit-Limit` / `-Remaining` / `-Reset`
- **任务可观测性**：新增 `task_processed_total{result}`（succeeded/retried/dead）；
  新增 `scripts/task_replay.py`（`--list` / `--replay N` / `--replay-all` / `--dry-run`），
  队列侧新增 `replay_dead()`（先入队、后移除，避免重放失败丢记录）
- **认证能力**：
  - `POST /api/v1/auth/password`：校验旧密码后改密，成功后该用户全部旧会话失效（需重新登录）
  - `POST /api/v1/auth/logout_all`：吊销该用户全部 access/refresh token（登出所有设备）
  - **refresh 重用检测**：已使用的 refresh_token 在 5 分钟内再次出现（被窃取/重放）时，
    判定泄露并吊销该用户全部会话
  - 按用户维护 token 索引（每用户上限 20），支撑改密/全端登出时的批量吊销

### 变更

- **`KeyError` 不再映射为 400**：未捕获的 KeyError 是服务端缺陷，改为 500 + traceback；
  示例 controller 改为显式校验缺字段（`request.payload.get` + `GraceResult.param_error`）
- 覆盖率统计纳入生产入口 `wsgi.py`（`--cov=flask_server --cov=wsgi`），使 P0-3
  崩溃退出码的修复进入门禁；`server.py` / `wsgi_gunicorn.py` 因平台限制仍不计入
- mypy 对 `flask_server.module.*` 与 `flask_server.util.*` 打开 `check_untyped_defs`
  （45 文件零错误）；controller/component 后续版本再收紧
- CI `test` 矩阵加入 Python 3.11，并为 `test` / `test-windows` 启用 pip 依赖缓存

### 文档

- 新增 [CI 与本地命令](docs/ci.md)（11 个 job ↔ 本地命令、额外依赖/环境变量、失败排查）
  与 [运维手册](docs/operations-runbook.md)（waitress/gunicorn/Docker/ARMv7 的日志、重启、
  优雅关闭、探针、故障速查）
- `docs/api-conventions.md` 补分页工具、全局 ETag、X-RateLimit 头、认证新接口与
  refresh 重用检测；`docs/task-queue.md` 补死信重放 CLI 与 `task_processed_total`；
  `docs/development.md` 更新覆盖率口径与 Python 矩阵
- prod compose 日志挂载由单个 `./server.log` 改为 `./logs` 目录 +
  `LOG_FILE_PATH=/app/logs/server.log`（宿主文件不存在时 Docker 会把挂载点建成目录，
  导致文件日志初始化失败）

## [0.6.1] - 2026-11-21

### 修复（第三轮审计）

- **协议服务器优雅关闭不等待在途 handler**：`stop()` 之前只关连接、不 join 处理线程
  （`ThreadingMixIn` 不跟踪 daemon 线程），`wsgi.py` 紧接着就 `db.engine.dispose()` /
  关闭 Redis —— 滚动更新时正在执行的 `on_message` 会用到已释放的依赖，TCP 消息无重投。
  现在 `ProtocolServer` 记录在途 handler 计数：先停止 accept、关闭连接，再有界等待
  （默认 5s，超时打 WARN）；TCP/UDP 各有回归用例
- **任务队列入队状态写失败被当成入队失败**：`RedisTaskQueue.enqueue` 在 `XADD/ZADD`
  已成功后若状态写入失败会抛 `TaskQueueUnavailable`，调用方重试即**重复执行**。改为
  `_write_status_best_effort`；同时把 `to_json()` 提前，不可序列化抛 `ValueError`
  （不再伪装成"Redis 不可用"），内存后端也补了同样的 JSON 校验
- **retry/dead 的 MULTI/EXEC 仍有丢任务窗口**：Redis 事务运行期错误（`WRONGTYPE`/OOM）
  不回滚已执行命令。改为 Lua 原子脚本，且顺序固定为"先写目标结构、再 ACK/DEL"——
  失败方向只能是重复投递（at-least-once），不会出现"已 ACK 但延迟/死信没写进去"
- **`TASK_RESERVE_TIMEOUT` 与 Redis socket 超时耦合**：阻塞读超过 `socket_timeout=5s`
  时，空闲队列的 `reserve()` 会被 socket 超时打断 → 误判后端不可用。socket 读超时改为
  按 `max(5, TASK_RESERVE_TIMEOUT+2)` 自动放大
- **崩溃回收不尊重重试预算**：`reclaim_stale` 之前每次回收都 `retry()`+1 attempts，
  慢任务/崩溃 worker 会烧光重试预算或无限重投；现在预算耗尽直接进死信、退避按
  `backoff * 2**attempts` 增长、异常打 WARN 且失败不推进节流时间戳
- **`TaskWorker.stop()` 超时后丢线程引用**：join 超时后无条件 `clear()`，而 `start()`
  会 `_stop.clear()` 让残留线程复活成 N+1 个消费者。现在只移除已退出线程、存活线程
  保留引用并告警；`start()` 拒绝在有存活线程时重启
- **时序均衡虚拟哈希与注入配置脱钩**：导入期按默认迭代数算死的 dummy 哈希，注入更小
  `AUTH_PBKDF2_ITERATIONS` 后"用户不存在"反而慢几十倍。改为按当前配置懒计算并缓存
- **`AUTH_STORE=sqlalchemy` 漏配 URI 推迟到首个请求才 500**：`create_app` 现在启动期
  构建用户存储，配置错误直接失败（fail-fast），并预置到 `app.extensions` 消除首次
  并发请求的 check-then-act 竞态；banner 增加对应自检
- **`RATE_LIMIT_STORE=redis` 漏配 `REDIS_URL` 静默退化内存**：启动期告警 + banner 显示
  `store=`，避免"多实例准确"的配置承诺无声落空
- **429 告警可被用于日志放大**：限流日志原样拼接完整请求路径且逐条 WARN；现在路径与
  缓存键一样做 SHA-256 截断，告警按 5s 窗口限频并汇总被抑制条数
- **Redis 黑洞时登出阻塞**：`delete()` 为绕过冷却期会真连普通客户端（3s connect +
  3s read），登出/吊销最多阻塞 ~6s。新增独立的 0.5s 超时吊销客户端，失败语义不变
- **429 `Retry-After` 返回完整锁定窗口**：改为返回锁定剩余秒数（新增
  `AuthService.login_lock_remaining()`）
- 文档/注释同步：`logger.py` 的 `LOG_LEVEL`、`.env.example` 与 `config.py` 的 UDP
  截断/丢弃平台差异、`protocol-servers.md` 的多 worker 端口冲突表述、README 的 ruff
  覆盖范围、`SECURITY.md` 混用的 ARMv7 路径、`getting-started.md` 的 `UserPO` 重复
  定义示例、`CHANGELOG` 的 `RATE_LIMIT_WINDOW` 说法；`pip-audit` 进入 dev 依赖，
  `make e2e` 补跑 `probe_logging.py`
- 回归补测：`wsgi.main()` 崩溃退出码（第一轮 P0-3）、`verify_real_env` 迁移/库名护栏
  （第一轮 P0-5）、`start_protocol_servers` 半启动回滚、内嵌 worker 降级路径

### 修复（第二轮审计）

- **示例拦器会让全站失效**：`examples/component/interceptor_example.py` 曾把
  `@app.before_request` 叠在 `@json_response` 上——`json_response` 永远返回非 None，
  于是**每个请求都在 before_request 阶段被短路成 200 `{"code":0}`**，视图永不执行；
  且 `from flask_server import app` 在 `component/` 被导入时是循环导入。改为
  `init_interceptor_example(app)` 形式（与 auth/metrics 一致），失败路径显式构造
  统一响应，并补「返回值即短路」的说明
- **SQLite 写锁泄漏**：`execute()`/`fetch()` 此前只对 `database is locked` 回滚。
  sqlite3 在 DML 执行前就隐式 BEGIN，语句失败后事务仍持有 RESERVED 写锁，
  一次可预期的业务错误（如唯一约束冲突）会把整库写入阻塞到 `busy_timeout`(30s)。
  现在任何 `sqlite3.Error` 都先回滚，仅对 locked 做退避重试
- **`DateTimeUtil.add_time_delta` 丢毫秒**：结果被截断到整秒，任何调用都向前回退
  最多 999ms，`milliseconds` 参数完全无效。改为纯整数毫秒运算
- **gunicorn 多 worker 共用同一条 MySQL 连接**：master 在 fork 前建库（反射），
  N 个 worker 继承同一 socket → `Commands out of sync` / 报文错位，`pool_pre_ping`
  无法识别。`post_worker_init` 现在 `engine.dispose(close=False)`（SQLAlchemy 官方 fork 建议）
- **`verify_real_env.py` 可能 DROP 真实库**：`--reflect-db`/`--test-db` 可被误传成应用库名，
  脚本会创建并在 finally 里 `DROP DATABASE`，却仍打印「未改动其它库」。现在两者不得等于
  应用库、彼此不得相同，命名不符约定时告警
- **Redis 缓存把参数错误当故障**：`RedisCache.set` 的 `json.dumps` 曾与网络操作共用
  一个 try——传一个不可序列化的值就会让整个缓存降级 30s（登录态/限流/防爆破计数一起失效）。
  序列化改为单独 try，失败只告警并返回 False
- **`LocalFileStorage.copy` 两处语义缺陷**：`copytree` 默认解引用树内符号链接（可把存储根
  之外的内容复制进来，绕过根边界校验）；目标是已存在目录时直接 `FileExistsError`（与文件的
  `shutil.copy` 语义不一致）。改为 `symlinks=True` + 已存在目录时拷进该目录
- **`pbkdf2_hmac(salt=...)` 契约与实现相反**：文档说任意「盐值」，实现是 `bytes.fromhex`，
  传普通字符串在注册流程里抛 `ValueError` → 500。现在明确要求 32 位 hex 并给出可读错误
- **交付脚本卫生**：`scripts/freeze_constraints.py` 在依赖全未安装时仍覆盖 `constraints.txt`
  （只剩 header 且退出码 0）→ 现在无解析结果即拒绝覆盖，并改临时文件 + `os.replace` 原子写；
  `scripts/smoke_gunicorn.py` 只 kill master 会留下孤儿 worker → 改为对独立进程组
  SIGTERM→SIGKILL；`scripts/benchmark.py` 的 p95/p99 用 `int(n*p)-1`，小样本严重低估
  （n=2 时 p95 报最小值）→ 改 nearest-rank
- **雪花 ID 撞号风险被低估**：`worker_id` 派生只有 32 个槽，注释仅说「仍非严格保证」。
  实际 2 副本≈3%、4 副本≈18%、8 副本≈61%，撞号且同毫秒发号即产生完全相同的 ID。
  注释与文档给出量化结论，启动自检在多 worker 且未配 `SNOWFLAKE_WORKER_ID` 时告警
- **`app.py` 头部注释失实**：声称「`from flask_server.util import Logger` 不再初始化整个应用」，
  实际包 `__init__` 仍会执行 `create_app()`（含连库）。改为如实说明工厂化解决的是
  「可替换配置 / 多实例」，不是「导入零副作用」

### 加固

- **任务队列延迟提升原子化**：`_promote_delayed` 的 `ZREM → XADD` 改为 **Lua 原子脚本**
  （`register_script`），只有赢家入队；消除「已从 ZSET 移除但未进 stream」的崩溃丢失窗口。
  `FakeRedis` 相应支持 `register_script`/`eval`，并补「单赢家 / 脚本失败重试」回归
- **第二个数据库不再被静默忽略**：`init_SQLAlchemy` 记录绑定 URI，第二次 `create_app` 传入
  **不同** URI 时抛 `RuntimeError`（含脱敏 URI），避免「以为在写测试库、实际写生产库」
- **内存缓存加上限**：`SimpleMemoryCache(max_entries=10000)`，超出按「最久未写入」淘汰
  （刚写入的键不会被淘汰），淘汰按间隔限流告警；防止无 TTL 的键无界增长撑爆内存
- **日志 API 补全**：`Logger.debug()` / `Logger.exception()`（ERROR + 强制 traceback）/
  `warning` 别名，全部走同一命名 logger 与 `\r\n` 转义
- **可观测性补指标**：新增 `http_rate_limited_total{scope}`、`auth_login_locked_total`、
  `task_rejected_total{reason}`，接入限流、登录锁定、任务 worker；`_inc()` 在指标不可用时
  静默跳过，埋点绝不影响主流程
- **`TRUSTED_PROXIES` 默认收窄**：prod compose 从信任整个 `172.16.0.0/12` 改为
  `${TRUSTED_PROXIES:-127.0.0.1,::1}`，并在文档说明应填反向代理的具体地址/网关 IP
  （信任整个私网段意味着网段内任意容器都能伪造 `X-Forwarded-For` 绕过限流）
- **`deployments/armv7` 三个缺陷**：自检失败不再以退出码 0 伪装成功；安装前
  `sha256sum -c SHA256SUMS`（缺 coreutils 时明确告警）；`--prefix` 真正贯通到
  `scripts/pyflask` / init 脚本 / `uninstall.sh`（原先硬编码 `/opt/pyflask`）
- **`SHA256SUMS` 编码**：由 CRLF + UTF-8 BOM 改为 LF 无 BOM（BusyBox `sha256sum` 不容错），
  28 条校验逐条复核仍全部匹配

### 工程化

- **CI 扩到 11 个 job**：新增 `test-redis`（真实 `redis:7-alpine` service + healthcheck +
  先自检 PING，跑 `redis_live` 标记的真实 Redis 用例：`GETDEL` 原子性、Streams
  `XREADGROUP/XACK/XDEL`、`XAUTOCLAIM`、`XPENDING` 形状、真实队列 enqueue→reserve→ack）
  与 `typecheck`（mypy）；全部 job 加 `timeout-minutes`
- **`release.yml` 加门禁**：`release` 依赖新增的 `test` job；tag 必须是
  `v<major>.<minor>.<patch>[-预发布]`；CHANGELOG 对应版本段落为空时直接失败
  （此前任何 `v*` tag 都会立刻发版，且段落缺失只产生空正文）
- **类型检查渐进门禁**：`[tool.mypy]` + `make typecheck` + CI job，目前覆盖
  `flask_server/`（43 个文件，零错误）；修掉 `sqlite`/`redis_cache`/`webui_controller`/
  `model.po.user`/`metrics` 的类型问题（用显式收窄与最小 `# type: ignore` + 说明）
- **单测超时保护**：`pytest --timeout=120`（`pytest-timeout`），死锁用例不再把 CI 挂到上限
- **测试质量整改**：新增 autouse 快照/还原 fixture（logger handlers、`sqlalchemy`
  的 `db/_bound_uri/_app`、`AsyncTaskUtil.executor`、`config`、`model.po.user`、
  `AuthService._store`），消除文件字母序依赖；**27 处 `sleep` 改为事件/注入时钟**；
  一批恒真或名不副实的弱断言改为真正可失败的断言；新增 `tests/test_redis_live.py`
  （真实 Redis）与 `tests/test_docs_consistency.py`（配置键 ↔ `.env.example` ↔
  配置文档三方一致、Markdown 相对链接可解析、`pyproject` 版本 ↔ CHANGELOG 段落）
- **`_e2e` 明确定性为手动**：新增 `requirements-e2e.txt`（含此前未声明的 PyYAML）、
  `_e2e/README.md`、`make e2e`；脚本缺环境变量时打印可读提示并以退出码 2 结束（不再 traceback）
- **仓库治理补齐**：`SECURITY.md`（漏洞报告渠道、`.env` 凭据轮换步骤）、`CONTRIBUTING.md`、
  issue forms、PR 模板；根 `.gitattributes` 固定 `*.sh` / `SHA256SUMS` 为 LF（Windows 的
  `core.autocrlf` 会把脚本转成 CRLF，拷到板子上 shebang 直接失效）
- **打包元数据**：`pyproject.toml` 补 `classifiers` / `keywords` / `[project.urls]` /
  `optional-dependencies`（dev / mysql / redis / wsgi / websocket）

### 文档

- `docs/AUDIT_REPORT.md` 新增「第二轮审计与加固」章节（17 项新发现 + 修复状态，
  并记录一条被否定的误报：`examples/api.http` 实际存在且受版本控制）
- 同步 `docs/architecture.md`（after_request 钩子表补 `set_retry_after_header`、
  `request.args.to_dict()` 是快照、DB 换 URI 会报错、内存缓存有上限）、
  `docs/development.md`（11 个 CI job、mypy、`make e2e`、发布流程、单测超时）、
  `docs/configuration.md` / `docs/deployment.md`（雪花 ID 撞号量化、eventlet worker 三条件、
  `TRUSTED_PROXIES` 收窄）、`docs/api-conventions.md`（新指标清单、非法 JSON → 1001、
  OpenAPI 已声明错误码、429 的 `Retry-After`）、`docs/task-queue.md`（原子提升保证）
- `examples/README.md` 修正两条失实说明（ORM 应配 `SQLALCHEMY_URI`；`BuyRecordPO` 已提供），
  并补「`@app.route` 与 `create_app` 注入」「协议示例用 `-m` 运行」两条注意事项

## [0.6.0] - 2026-11-19

### 修复

- **非法 JSON 统一为参数错误**：`before_request` 的 JSON 解析改用 `get_json(silent=True)`，
  不再抢先抛 Werkzeug 裸 400（客户端只能看到一句英文 description、code=-1）；带
  `@blp.arguments` 的接口由 webargs 产出 `400 + code=1001 + 字段级 messages`（与 422 同形状），
  body 可选的接口（如 `/logout`）按 `payload={}` 继续执行
- **OpenAPI 补充错误响应**：controller 用 `@blp.alt_response` 声明 400/401/429/503 并统一
  引用 `GraceResult` schema。此前 `/openapi.json` 只有 200/422/default，用这份 spec 生成的
  SDK 会把错误响应当成未知
- **429 补 `Retry-After`**：限流按窗口长度（`rate_limit.py` 的常量 `RATE_LIMIT_WINDOW=60s`，
  不可用环境变量配置）、登录锁定按锁定秒数写入响应头（RFC 6585），客户端可据此退避而不是盲目重试
- **生产环境日志黑洞**：`staging`/`production` 预设关闭控制台日志，而未设置
  `LOG_FILE_PATH` 时也不写文件，`Logger.init()` 曾一个 handler 都不加（`propagate=False`），
  INFO 全部被静默丢弃。现在文件与控制台都关闭时兜底启用控制台 handler 并打 WARNING；
  prod compose 同时显式设置 `LOG_FILE_PATH=/app/server.log`（文档不再声称默认写 `server.log`）
- **`wsgi.py` 崩溃伪装成优雅退出**：`server.run()` 异常曾被 `finally` 吞掉并 `os._exit(0)`，
  表现为退出码 0、日志写「优雅关闭」且无 traceback；现区分正常退出与异常（异常记 ERROR +
  traceback、退出码 1），systemd/K8s 才能按失败重启
- **`verify_real_env.py` 误删迁移历史**：检测到已有 `migrations/` / `alembic.ini` 时默认拒绝
  执行，需显式 `--force-migrations` 才覆盖；`finally` 只清理本次运行新建的产物
- **`LocalFileStorage` 拒绝操作存储根**：`delete('.')` 曾会把 `storage/` 整个 `rmtree`，
  现在变更类操作（save/copy/move/delete）对存储根自身一律抛 `ValueError`
- **`head_tail` 定界不确定**：改为「首个帧头 + 其后首个帧尾」定界，负载内出现帧头字节时
  不再按更靠后的帧头重同步；同一字节流无论 TCP 如何分包都切出同一帧。重同步只在累计
  超限、帧必然损坏时作为最后手段
- **Redis 任务队列状态迁移原子化**：`ack` / `retry` / `dead` 的 `XACK`+`XDEL`（以及
  `ZADD`/`LPUSH`）改为同一 `MULTI/EXEC` pipeline 提交；中途失败时消息仍留在 pending，
  不会出现「stream/delayed/dead 三处都没有」的永久丢失
- **Redis 冷却期登出吊销失效**：`RedisCache.delete()` 不再受冷却期降级影响（登出/refresh
  吊销必须送达）；`AuthService.logout` 吊销失败会告警但不阻塞响应，Redis 恢复后旧 token
  不会重新生效
- **配置校验补全**：`THREAD_NUM` / `ASYNC_TASK_QUEUE_MAX` / `MAX_CONTENT_LENGTH` /
  `DB_POOL_SIZE` / `DB_POOL_TIMEOUT` 增加范围校验（非法值告警回退）；`AUTH_STORE` /
  `RATE_LIMIT_STORE` / `SOCKETIO_ASYNC_MODE` / `LOG_FORMAT` 增加白名单（拼错告警回退，
  不再静默退化）；`AUTH_PBKDF2_ITERATIONS` 增加 `PBKDF2_MAX_ITERATIONS=1_000_000` 上限
  校验（与校验侧共用同一常量，超过上限的新哈希永远无法校验 → 全体登录 401）
- **SQLite 内存库不再因连接池参数崩溃**：`sqlite:///:memory:` 使用 StaticPool，
  传 `pool_size`/`pool_timeout` 会让 `create_engine` 抛 TypeError；现按后端只对
  QueuePool 族传池参数
- **`worker.age` 告警永不触发**：gunicorn 首个 worker 的 `age` 已是 1，`age == 0` 永不成立，
  多 worker 跳过协议服务器的告警从未打印；改用闭包标志只告警一次
- **`wsgi.py` 连接池从未释放**：`db.engine.dispose()` 在无 app context 下调用会抛
  `RuntimeError` 并被吞掉；现在 `app.app_context()` 内执行，关闭时真正释放连接池
- **内嵌任务 worker 不再拖垮启动**：Redis 暂不可达时 `TaskQueueUnavailable` 不再从入口
  逃逸，内嵌 worker 降级为不启动并打 ERROR，HTTP 服务照常可用
- **`/metrics` 降级与 Content-Type**：prometheus-client 缺失时仍注册 `/metrics` 并返回 503
  （修复前路由不注册 → 404，`503` 分支是死代码）；内容类型改用 `content_type=`，
  不再出现重复的 `charset=utf-8`
- **`app_config` 合并时机**：`create_app(app_config=...)` 改为在任何装配之前合并，
  `{'TESTING': True}` 等 Flask 级配置对 `Api`/DB/SocketIO/组件开关真正生效

### 文档

- **本轮文档与代码全量对齐**（2026-11-18 审计）：
  - `docs/getting-started.md`：SQLite 教程改教 `SQLALCHEMY_URI=sqlite:///storage/app.db`
    （`SQLITE_DB_PATH` 只服务轻量 sqlite 封装，按原教程 `db.Model` 必抛 AttributeError）；
    PBKDF2 存储长度 168 → **104** 字符；补充 Flask-SQLAlchemy 3 相对路径落在 `instance/`
  - `docs/api-conventions.md`：分页示例改用 flask-smorest 0.47 的 `@blp.paginate()` +
    `@blp.response(200, Schema(many=True))`（`Page` 是分页器不是 Schema），说明元数据在
    `X-Pagination` 响应头；错误码表补 `1001`→400/422、`4002`→401/503；统一 JSON 的表述
    限定为业务接口（`/metrics`、`/docs`、静态文件例外）；补「携带 webargs messages 的 4xx
    返回 1001」与 OpenAPI 错误响应未逐个声明的说明
  - `docs/configuration.md`：UDP 超长数据报区分 Linux 截断 / Windows 丢弃；`LOG_FILE_PATH`
    与 `LOG_TO_CONSOLE` 解耦并说明兜底控制台；`APP_ENV` 表删去不存在的「日志级别」列
    （级别只由 `DEBUG` 派生）；`SERVER_HOST` 默认随预设；补 PBKDF2 上限与各项数值/枚举校验；
    `WORKER_NUM` 说明单进程入口显式传 1；结尾把 `storage/` 改回「上传根目录」
  - `docs/deployment.md`：日志段改写（未设 `LOG_FILE_PATH` 不写文件）；`docker run` 示例
    改为显式 `-e APP_ENV=production -e SERVER_HOST=0.0.0.0 ...` 并解释 `.env` 的两个坑；
    补 compose `init: true` 与 prod `stop_grace_period: 25s` > `GRACEFUL_TIMEOUT=15s`
  - `docs/architecture.md`：`model/po/` 标注为需手动导出；SocketIO 仅 eventlet patch 是
    导入期行为（可按 app 注入，未 patch 降级 threading）；删去不存在的 `LOG_LEVEL`，
    改为 `DEBUG` / `LOG_FORMAT` / `LOG_FILE_PATH`；修正 app.py 延迟 import 范围与 controller
    依赖（含 `app.json_response` / `config`）；补指标计时因 429/401 短路只计数不计时的说明
  - `docs/development.md` / `README.md`：lint 命令纳入 `scripts/`、`_e2e/`；依赖区间改为
    「上下界都有」；覆盖率 91.3% → **91.04%**（注明命令与 2026-11-18 快照）；README 的
    CI 由「九流水线」改为「2 个 workflow / ci.yml 9 个 job」；TCP 自动回发限定 UDP；
    项目树补 `webui/`、`storage/`、`deployments/`、`_e2e/`；文档表补审计报告
  - `CHANGELOG.md`：修正任务队列与配置注入的测试计数（50→59、11→14）

### 工程化

- **scaffold 排除规则**：新增 `.venv_audit`、`E2E_TEST_REPORT.md`、`.coverage.*` 通配，
  以及 `deployments/armv7/{runtime,wheels}` 等大体积二进制产物，避免生成的新项目夹带
- **compose 健壮性**：app/worker 服务均启用 `init: true`（tini 回收僵尸进程）；prod app 的
  `stop_grace_period` 提到 25s（大于 `wsgi.py` 的 15s `GRACEFUL_TIMEOUT`，避免 drain 前
  SIGKILL），worker 为 60s；prod app 显式设置 `LOG_FILE_PATH=/app/server.log`
- **ARM 部署包版本显式化**：`deployments/armv7/requirements.lock.txt` 与实际 `wheels/` 的
  27 个 wheel 逐一对齐（此前只有 25 条，缺 `async_timeout`/`tomli`），并补来源说明——
  它是"部署包冻结版本"，与 `constraints.txt`（仓库/CI 锁定版本）是两套，各自漂移，
  不要为了看起来一致手改其中一份
- **`deployments/armv7/.gitattributes`**：`*.sh` 与 `pyflask` 固定 `eol=lf`，避免 Windows 上
  `core.autocrlf=true` 把工作区副本转成 CRLF 后打包到 ARM 设备，导致 shebang 失效

### 修复（任务队列与 E2E 自查，2026-10-29）

- **E2E 测试发现的问题修复**（2026-10-29，新增回归用例后 582 例通过 / 覆盖率 91.3%）：
  - `RedisTaskQueue.stats()` 兼容 redis-py 5.x 的 `XPENDING` 摘要 dict；修复前
    `pending` 恒为 0、`ready` 把 pending 也算进去（积压统计虚高）
  - 内存/Redis 死信记录补存 `args`/`kwargs`；`docs/task-queue.md` 重放示例按原参数重放
    （此前带参任务重放会丢参数）
  - `TaskWorker` 的崩溃恢复检查移到消费循环顶部（仍按 30s 节流）；修复前只在
    `reserve()` 返回 `None` 时检查，持续有任务时不会接管 stale pending
  - `create_app(framework_config=...)` 的 SocketIO 开关改为按注入配置生效；
    eventlet 未在导入期 monkey_patch 时降级 threading 并告警
  - `AuthService` 用户存储改为 per-app（`app.extensions`），修复同进程多 app
    共用 `AUTH_STORE`、以及 sqlalchemy 漏配 URI 的报错被其它 app 的 memory store 掩盖
  - `.env.example` 补 `TASK_STATUS_MAX`；`scripts/benchmark.py` 依赖说明改为
    `requirements-dev.txt`；UDP 超长数据报文档补充 Windows 丢弃行为
  - 脚手架排除 `.ruff_cache` / `.coverage_html` / `.mypy_cache` / `.tox` / `.nox`
    与 `test-results.xml`；`examples/api.http` 404 示例补充认证开启时的 401 说明
  - 限流文档措辞由“固定窗口”改为“顺延窗口”（实现每次自增都会刷新 TTL）
- **任务队列自查修正**（随功能上线前的一轮自审）：
  - `scripts/worker.py --once` 原先会先 `start()` 起消费线程、主线程再同步消费，语义混乱且
    可能在线程仍工作时退出；改为 `TaskWorker.process_one()` 同步处理（不开线程）
  - `RedisTaskQueue.__init__` 建 consumer group 失败时抛出裸 `ConnectionError`，
    与"入队失败抛 `TaskQueueUnavailable`"的契约不一致（控制器会漏成 500）；
    现统一包装为 `TaskQueueUnavailable`；`get_status` 读取失败同样包装
  - 补 `RedisTaskQueue.dead_letters()`（与内存后端对齐，运维排查用）
  - `TASK_WORKER_EMBEDDED=true` 时内嵌 worker 收到 SIGTERM 未停止（在途任务会被直接杀掉）：
    `wsgi.py` 关闭流程现在**先停内嵌 worker**，再停协议服务器、释放 DB/Redis
  - 装饰器 `task` 不再从 `flask_server.module` 的 `__all__` 导出（与子包 `flask_server.task`
    同名，经 `from .module import *` 会在包属性上互相覆盖，与早前 `config` 的坑同类）
- **文档与代码同步（本轮全量核对）**：
  - `docs/configuration.md` / `.env.example` 补齐 `API_TITLE`、`API_VERSION`、
    `API_SPEC_URL`、`API_DOCS_URL`（此前代码支持但两处文档均未列出）
  - `docs/architecture.md` 启动流程补内嵌 worker 与退出顺序；`module/` 职责补任务队列
  - `docs/deployment.md` 多进程注意事项补"任务消费者独立部署"；优雅退出表补
    `scripts/worker.py` 与内嵌 worker 的停止行为
  - `docs/task-queue.md` 死信重放示例改用 `dead_letters()`；配置表补 `TASK_STATUS_MAX`
  - README：CI 流水线数（七 → 九）、`scripts/` 职责、用例数与覆盖率（当时 576 / 91.1%）
  - `docs/development.md` 补 worker 命令；用例数同步

### 新增

- **可持久化的后台任务队列**（`flask_server/module/task_queue.py` + `task_worker.py` +
  `scripts/worker.py`）——补上脚手架最后一个"业务必然自己造轮子"的能力：
  - 后端：配置 `REDIS_URL` 用 **Redis Streams**（consumer group/XACK，多 worker 正确、
    重启不丢、崩溃可接管）；未配置时退化为进程内内存队列（单进程开发/测试）
  - 声明：`flask_server/task/` 下 `@task('name', max_retries=N)` 即自动发现
    （worker 启动时 `auto_import_tasks()`）
  - 入队：`enqueue_task(name, *args, delay=..., **kwargs)` 返回 `task_id`；
    后端不可用时抛 `TaskQueueUnavailable`（**不静默丢弃**，与缓存降级策略刻意不同）
  - 消费：`scripts/worker.py --concurrency 4`（`make worker`），失败按
    `backoff * 2**(n-1)` 指数退避重投，超上限进死信（`{stream}:dead`）；
    worker 崩溃留下的 pending 消息超过 `TASK_VISIBILITY_TIMEOUT` 由 `XAUTOCLAIM` 接管
  - 状态：`get_task_status(task_id)` → `queued/running/succeeded/retrying/dead` + `attempts` + `last_error`
  - 开发便利：`TASK_WORKER_EMBEDDED=true` 在 Web 进程内嵌 worker（`server.py` / `wsgi.py`），
    内存后端下也能单进程跑通全链路
  - 交付语义 **at-least-once**，handler 必须幂等（文档已强调）
- **配置**：`TASK_QUEUE_STREAM` / `TASK_QUEUE_GROUP` / `TASK_WORKER_CONCURRENCY` /
  `TASK_MAX_RETRIES` / `TASK_RETRY_BACKOFF` / `TASK_VISIBILITY_TIMEOUT` /
  `TASK_STATUS_TTL` / `TASK_DEAD_LETTER_MAX` / `TASK_STATUS_MAX` / `TASK_RESERVE_TIMEOUT` /
  `TASK_WORKER_EMBEDDED`
- **`docs/task-queue.md`**：三步接入、语义与保证、状态机、配置表、死信运维与重放、注意事项
- `tests/test_task_queue.py` + `tests/test_task_queue_redis.py`（59 例）：注册表/内存后端/
  worker 端到端（成功·重试·死信·未注册·并发·停止·后端故障恢复）/CLI/内嵌 worker，
  以及 Redis 后端的命令级验证（假客户端模拟 Streams/ZSET/LIST 语义）

### 新增

- **配置注入**：`Config(overrides)` + `create_app(framework_config=...)`，配合
  `ConfigProxy` 实现"按 app 解析配置"而不改动任何 `config.xxx` 调用点：
  - `Config({'api_version': 'v9', 'auth_enabled': True})` 可覆盖任意环境变量派生字段
  - `create_app(framework_config=cfg)`：创建期装配（CORS/SECRET_KEY/OpenAPI/SocketIO/
    DB/组件开关）与请求期 `config.xxx` 都解析到该对象（存于
    `app.extensions['flask_server.config']`，亦可通过 `app.framework_config` 取用）
  - app 上下文之外（后台线程、CLI、导入期）回退进程默认配置，
    `monkeypatch.setattr(config, 'x', y)` 等既有写法与测试**完全不受影响**
- **`docs/architecture.md`**：架构总览——分层与依赖方向、目录职责、启动流程、
  create_app 装配顺序、请求生命周期（钩子顺序/异常映射/路由匹配）、配置解析链、
  进程模型与单例边界、扩展点、改动决策表、已知约束
- `tests/test_config_injection.py`（14 例）：覆盖 Config 覆盖、创建期/请求期注入、
  按 app 隔离的 AUTH_ENABLED、上下文外回退默认、代理写入语义

### 变更

- **引入 `create_app()` 应用工厂**（架构重构，用法向后兼容）：
  - `flask_server/app.py` 新增 `create_app(app_config=None)`，显式创建并装配应用；
    模块底部的 `app = create_app()` 保留 `from flask_server import app`、
    `FLASK_APP=flask_server.app:app` 等既有用法
  - 组件（限流 / 认证 / 指标）不再在 import 时修改全局 app，改为暴露
    `init_rate_limit(app)` / `init_auth(app)` / `init_metrics(app)`，
    由 `component.init_components(app)` 统一装配（顺序：限流 → 认证 → 指标）
  - controller 自动发现改为 `register_controllers(app, api)`：除 Blueprint 外，
    模块可定义 `def register(app)` 挂载 `@app.route` 风格路由
    （`hello_controller` / `webui_controller` 已改用该方式），装配幂等（标记在
    `app.extensions`，重复调用不会产生重复路由）
  - 修复 `init_SQLAlchemy()` 二次调用会把已初始化的 `db` 重置为 `None` 的问题
    （否则第二个 app 实例会丢掉 ORM 绑定）
  - `flask_server/__init__.py` 先导入 config 再导入 app，避免子模块导入把包的
    `config` 属性覆盖成模块对象（`from flask_server import config` 拿到模块的坑）
  - 仍是进程级单例的部分（SQLAlchemy / Migrate / SocketIO / Prometheus 指标 /
    缓存）已在 `create_app()` 文档字符串与 `docs/development.md` 中说明

### 新增

- `tests/test_factory.py`（10 例）：独立实例、路由装配完整性、钩子注册顺序、
  异常处理、重复创建可重入、controller 装配幂等、`db` 单例复用

- **gunicorn 多进程冒烟脚本**（`scripts/smoke_gunicorn.py` / `make smoke-gunicorn`）：
  在真实 gunicorn 下校验——`WORKER_NUM=2 + TCP_ENABLED=true` 时协议服务器被跳过
  且全部 worker 存活（避免 0.5.0 修复的那条崩溃循环回归）、`WORKER_NUM=1` 时协议
  服务器正常监听、SIGTERM 后 master 退出码为 0。已接入 CI
  （`test-gunicorn-multiprocess` job，Linux）
- **依赖锁定**：新增 `constraints.txt`（由 `scripts/freeze_constraints.py` 生成，
  只锁版本不改依赖关系）与 `test-locked-deps` CI job；Dockerfile 构建时应用约束，
  保证"CI 测的版本"与"镜像里的版本"一致
- **`/docs` CSP 与真实页面一致性用例**：从 `/docs` 返回的 HTML 中提取每个 CSS/JS 的
  origin，逐个校验对应 CSP 指令已放行——比"断言包含某个域名"更强，能直接捕获
  "头部看着对、浏览器却拦了资源"这类问题（0.5.0 修复的正是这一类）
- **启动自检补一条**：`AUTH_ENABLED=true` 且 `RATE_LIMIT_ENABLED=false` 时告警。
  防爆破锁定按 (用户名, IP) 隔离后，单个 IP 仍可轮换用户名试探，没有全局限流时
  撞库只受 PBKDF2 的 CPU 成本约束

## [0.5.0] - 2026-10-22

### 行为变更（升级前必读）

本版修复了多处"生产部署才暴露"的问题，其中 5 项会改变既有行为：

1. **X-Forwarded-For 改为取最右**：由"取第一个非空项"改为从右向左取第一个非可信 IP。
   若你的部署依赖"取最左"（例如多级代理但只把第一跳配进 `TRUSTED_PROXIES`），
   真实客户端 IP 的判定结果会变化，请复核 `TRUSTED_PROXIES` 配置。
2. **waitress 不再丢弃 `X-Forwarded-*`**（`clear_untrusted_proxy_headers=False`）：
   信任决策统一交给 `TRUSTED_PROXIES` + `get_real_ip()`。若此前依赖 waitress 清除
   代理头来做隔离，请确认 `TRUSTED_PROXIES` 只包含可信代理。
3. **登录锁定键格式变化**：`auth:login_lock:{username}` → `auth:login_lock:{username}:{ip}`
   （失败计数同理）。滚动升级期间旧键不再生效，进行中的锁定会提前解除，影响可忽略。
4. **PBKDF2 迭代次数默认 100000 → 600000**：旧哈希照常校验（迭代次数写在哈希串里），
   但新写入哈希的登录/注册 CPU 成本约 **×6**（单次约 50ms → 250ms）。
   高并发登录场景请评估：可调回 `AUTH_PBKDF2_ITERATIONS=310000`，或改用 Argon2id。
5. **`requests` 移出运行时依赖**：`scripts/benchmark.py` 需安装 `requirements-dev.txt`。

（`flask_server/controller/` 的导入失败现在会给出明确的 `RuntimeError`，行为仍是
fail-fast，仅报错信息变化。）

### 修复

- **gunicorn 多 worker + 协议服务器崩溃循环（P0）**：`post_worker_init` 在每个 worker
  都会执行，原实现让每个 worker 都 `start_protocol_servers()` —— worker 2..N 因端口已被
  占用抛 `OSError`，异常穿出钩子导致 worker 退出 → master 重拉 → 无限重启（HTTP 只剩
  1 个 worker 可用）。现在 `WORKER_NUM>1` 时跳过启动并只告警一次；单 worker 下绑定失败
  也只记 ERROR，不再让 worker 崩溃
- **waitress 优雅关闭（P0）**：`wsgi.py` 改为 `waitress.create_server()` + 信号驱动
  `server.close()`（停止 accept，等在途请求处理完）→ 释放依赖 → 退出；空闲 keep-alive
  连接由 15s 看门狗兜底，二次信号立即退出。修复前信号处理器直接 `os._exit(0)`，
  在途请求被强杀（滚动更新偶发 502）
- **X-Forwarded-For 解析可被伪造（P1）**：由"取最左非空项"改为**从右向左取第一个
  非可信且合法的 IP**。反向代理普遍是追加语义（`$proxy_add_x_forwarded_for`），最左项
  由客户端提供、可任意伪造——修复前攻击者每个请求换一个假 XFF 即可绕过 IP 限流、
  污染审计日志。整条链路均为可信代理时回退最左项，非法字面量跳过
- **waitress 默认丢弃 X-Forwarded-For（P1，实机验证发现）**：waitress 3 的
  `clear_untrusted_proxy_headers` 默认 True，未配置 `trusted_proxy` 时会**删除**请求中的
  `X-Forwarded-*`。这会让上面的可信代理逻辑在生产入口下完全失效——置于反向代理之后时
  所有请求的 `remote_addr` 都是代理 IP，IP 限流退化成全站共享一个桶、审计日志丢失真实来源。
  `wsgi.py` 现显式传 `clear_untrusted_proxy_headers=False`，信任决策仍由
  `TRUSTED_PROXIES` + `get_real_ip()` 统一负责
- **`/docs` 被自身 CSP 打残（P1）**：CSP 改为按 `SWAGGER_UI_URL` 动态放行
  `scheme://host`，并补齐 `img-src`/`font-src`。修复前 `style-src` 未放行 CDN
  （swagger-ui.css 被拦 → 页面无样式），按文档改内网镜像后脚本也被拦（/docs 白屏）
- **容器内雪花 ID 撞号（P1）**：worker_id 由 `pid % 32` 改为
  `(crc32(hostname) + pid) % 32`（容器内 PID 恒为 1，原实现所有副本同为 1）；
  新增 `SNOWFLAKE_DATACENTER_ID`；worker 改为惰性初始化（导入期不再读配置/建对象）；
  新增 `KeyGenerator.generate_uuid7()`（时间有序 UUID，无需分配机器号）
- **TCP 空闲连接耗尽并发槽位（P1）**：新增 `TCP_IDLE_TIMEOUT`（默认 300s），
  只连不发的连接由服务端关闭并释放槽位；`≤0` 关闭超时。修复前 256 个空连接即可
  占满 `TCP_MAX_CONNECTIONS`，正常客户端被拒
- **登录锁定型 DoS（P1）**：防爆破计数/锁定键由"仅按用户名"改为**(用户名, 来源 IP)**，
  攻击者无法再靠故意打错密码把受害者账号锁死；跨 IP 失败累计 50 次打告警日志
  （观测分布式撞库，不阻断）。`login()` 新增 `client_ip` 参数
- **refresh token 换取令牌可能 500（P1）**：`refresh_access_token` 校验用户是否仍存在
  （已删除 → 返回 401），`/login` 与 `/refresh` 均对 `user is None` 兜底，
  修复前对 `None` 取 `user.uid` 触发 AttributeError
- **密码哈希强度与比较方式**：PBKDF2 迭代次数默认值改为 `AUTH_PBKDF2_ITERATIONS`
  （默认 600000，对齐 OWASP 2023）；校验改用 `hmac.compare_digest`（常量时间）。
  时序均衡用的虚拟哈希与真实哈希参数保持一致
- **日志伪造（log forging）**：`Logger` 出口统一转义消息中的 CR/LF，用户可控输入
  （URL/用户名/请求头）中的换行不再能拆出伪造日志行；**新注册**用户名收敛为
  `[A-Za-z0-9_.@-]`，**登录**仅禁止控制字符（不用严格白名单，避免存量中文/带空格
  用户名在升级后 422 登录失败）
- **SQLite 标识符注入面**：表名/列名改为白名单校验 + 引用（`ValueError` 拒绝
  `users; DROP TABLE ...` 之类），`limit` 强制整数；`conditions`/`order_by`
  明确标注为原始 SQL 片段（仅可传常量）
- **scaffold 自嵌套**：目标目录位于模板目录内部时拒绝执行（修复前 `copytree`
  会边复制边递归复制自身，直到路径过长）
- **`SafeThread` 崩溃日志**：`traceback.print_exc()`（stderr，容器里可能丢弃）改为
  `Logger.error(exc_info=True)`，与统一日志/JSON 格式一致
- **controller 自动发现的报错可读性**：模块导入失败时包装为明确的 `RuntimeError`
  （指出模块名与排查方向），并文档化"controller fail-fast / handler 容错跳过"的差异
- **启动噪音**：`TCP_FRAME_HEAD`/`TCP_FRAME_TAIL` 默认留空不再触发
  `[Config WARNING]`（空值属未配置；非法转义仍告警）。修复前 `cp .env.example .env`
  后每次启动都打两条无意义告警
- **banner 多 worker 判定与 gunicorn 默认对齐**：`check_production_config` /
  `print_startup_banner` 新增 `worker_num` 参数，gunicorn 入口（`wsgi_gunicorn.py`）
  传入实际 worker 数（未设 `WORKER_NUM` 时默认 4），使 Redis/token/TCP/日志的多
  worker 告警在默认配置下也能触发；waitress（wsgi.py）单进程不误报
- **Logger request_id 上下文线程安全**：`_request_id_ctx` 改为模块级创建
  `ContextVar`，移除惰性 `_ensure_ctx` 的并发竞态（多线程首个请求窗口个别日志
  rid 关联错位）
- **文档事实修正**：`LOG_FILE_PATH` 说明改为"未设置/为空时仅控制台、不写文件"
  （此前文档称默认写 `server.log`，与代码行为不符）

### 新增

- **Prometheus 多进程指标**：支持 `PROMETHEUS_MULTIPROC_DIR`，`/metrics` 聚合所有
  worker 的指标（目录不存在自动创建），gunicorn 通过 `child_exit` 调用
  `mark_process_dead` 清理退出 worker 的指标文件。修复前多 worker 下每个进程各自计数，
  `/metrics` 只能看到被刮到的那一个进程
- **HSTS**：`HSTS_ENABLED`（默认 false）/ `HSTS_MAX_AGE`，置于 HTTPS 反代之后建议开启
- **配置项**：`TCP_IDLE_TIMEOUT`、`AUTH_PBKDF2_ITERATIONS`、`SNOWFLAKE_DATACENTER_ID`、
  `PROMETHEUS_MULTIPROC_DIR`、`HSTS_ENABLED` / `HSTS_MAX_AGE`
- **测试**：424 → 490 用例（覆盖率实测 91.9%），新增多 worker 钩子、优雅关闭、
  XFF 伪造、CSP/HSTS、UUIDv7、TCP 空闲超时、IP 隔离锁定、refresh 兜底、
  日志注入、SQLite 标识符、scaffold 守卫等回归用例

### 变更

- `requests` 从运行时依赖移至 `requirements-dev.txt`（仅 `scripts/benchmark.py` 使用，
  生产镜像少装 urllib3/certifi/idna/charset-normalizer 等 5 个传递依赖）

### 文档

- 同步 `docs/configuration.md`（新增环境变量表项）、`docs/api-conventions.md`
  （XFF 解析规则、防爆破语义、refresh 兜底）、`docs/deployment.md`（多 worker 防护、
  优雅关闭、多进程指标、HSTS、CSP 与 SWAGGER_UI_URL、waitress 代理头清理）、
  `docs/protocol-servers.md`（空闲超时）

## [0.4.0] - 2026-08-13

### 修复

- **文档事实修正**：`/metrics` 不在 `/api/` 下、不受全局认证拦截（无需 X-AUTH-TOKEN），
  修正部署指南中的错误说法；教程模型 passwd 列宽 128→256（PBKDF2 存储实为 104 字符，
  128 列宽在 MySQL 严格模式下插入报 Data too long）
- **examples 密码示例统一**：`user_crud_service.py` 的 create/update 改用
  `pbkdf2_hmac`（与 `user_service.py` 一致，修复前两处仍用 sha256，教学样例自相矛盾）
- **scaffold 排除内部评估报告**：生成新项目不再复制 `PROJECT_EVALUATION.md`
  （内部评估/审查历史不应随模板分发）
- **WORKER_NUM 校验**：≤0 告警回退默认（gunicorn workers 传负数/0 直接崩溃）；
  新增 `_parse_worker_num` 统一 banner 与 gunicorn 入口的解析
- **banner 多 worker 告警补全**：`AUTH_ENABLED=true` + `AUTH_STORE=memory` 多 worker
  部署时告警（用户表进程内，注册/登录跨 worker 不一致）
- **集成测试库名标识符校验**：`test_sqlalchemy_integration.py` 建库前校验库名为
  合法标识符（与 verify_real_env 风格一致，防标识符注入）
- **反射与声明式模型共存**：`DB_REFLECT_ON_START=true`（默认）+ 已建表（如
  `flask db upgrade` 建好的 user 表）+ 声明式 UserPO 时，二次启动不再崩溃
  （修复前 reflect 先于模型导入执行，`Table 'user' is already defined`
  InvalidRequestError）；现在先导入声明式模型占据表名，仅反射未声明的表
- **auth token TTL 校验**：`AUTH_TOKEN_TTL` / `AUTH_REFRESH_TOKEN_TTL` ≤0 告警回退默认
  （修复前 0=永久 token、负数=Redis setex 报错降级与内存立即过期的分裂行为）
- **SQLite 初始化脚本容错**：`INIT_SQL_PATH` 脚本语法错误时告警降级继续启动，
  不再因 `executescript` 异常导致应用 import 即崩溃
- **`@json_response` 统一 JSON**：视图返回 str/bytes（含元组首元素）时归一为
  `GraceResult.ok(data=值)`，修复前被 Flask 渲染为 text/html 破坏统一响应格式
- **socketio 示例 None 保护**：`SOCKETIO_ENABLED=false`（默认）时跳过注册并告警，
  修复前直接 `@socketio.on` 触发 AttributeError
- **登出吊销 refresh token**：`POST /api/v1/auth/logout` 支持可选 body `{"refresh_token"}`，
  传入即一并吊销（旧 refresh 无法再换取新令牌，会话真正结束；不携带保持向后兼容，
  refresh 到期自然失效）
- **限流/认证计数参数范围校验**：`RATE_LIMIT_PER_MINUTE`（≤0 时计数 1 即全量 429）、
  `AUTH_LOGIN_MAX_FAILS`（≤0 时首次失败即锁定）、`AUTH_LOGIN_LOCK_SECONDS`（≤0 时
  ttl=0 写成永久锁定键）非法值告警并回退默认
- **CORS 空配置兜底**：`CORS_ORIGINS` 显式设为空字符串时告警并回退 `*`
  （修复前解析为 `[]` 导致 CORS 静默失效）
- **4xx 响应体精简**：HTTP 异常 4xx 只回显 `description`，去掉
  `"405 Method Not Allowed:"` 这类英文前缀长句（保持响应文案简洁一致）
- **X-Request-Id 清洗**：透传的 `X-Request-Id` 清洗控制字符并截断至 64 字符
  （防日志格式污染/超长日志行与响应头），全控制字符回退自动生成
- **`LocalFileStorage.resolve_path` 公开接口**：对外提供经路径穿越校验的路径解析
  （examples 文件样例不再调用私有 `_gen_final_path`）
- **examples 教学修正**：`user_service.py` 密码存储改 PBKDF2（原 sha256 违背安全最佳
  实践，配套 `user_declared.py` passwd 列宽 128→256）；`article_service.modify_by_aid`
  补 None 判空；`user_crud_controller.py` 注册说明改为自动注册（原注释与机制矛盾）
- **`verify_real_env.py` 加固**：限流步骤显式开启 `RATE_LIMIT_ENABLED`（不再依赖 .env
  是否启用，修复前未启用时限流步骤必然 FAIL）；`CREATE/DROP DATABASE` 增加库名标识符
  校验（MySQL 不支持参数化 DDL，防标识符注入）
- **日志路径兜底**：`LOG_FILE_PATH` 指向不存在的目录时自动创建；创建/打开失败
  （权限不足、父路径为文件等）降级为控制台日志并告警，不再因日志路径问题导致
  应用 import 即崩溃
- **JSON 日志补堆栈**：`LOG_FORMAT=json` 时 `exc_info=True` 的日志附带 `exception`
  字段（完整 traceback），修复前 JSON 模式下堆栈被丢弃、ELK 排查生产故障困难
- **密码脱敏完整性**：`mask_uri` 对含 `@` 的密码（如 `p@ssw0rd`）完整脱敏到凭据
  分隔符，修复前 `user:p@ss@host` 会泄漏 `@` 后残段；`@` 出现在 query 中不受影响
- **探针尾斜杠豁免**：限流豁免路径判定对尾斜杠归一（`/metrics/` 与 `/metrics`
  同豁免），防 Prometheus 等采集端配置尾斜杠 URL 时被误限流 429
- **webui 尾斜杠重定向**：带尾斜杠的路径命中已注册路由（`/metrics/` `/docs/`
  `/hello/` 等）时返回 308 重定向到规范路径，修复前落入 SPA 回退被吞掉
  （Prometheus 抓 `/metrics/` 拿到 200 index.html，指标解析失败且无感知）
- **内存缓存写契约**：`SimpleMemoryCache.set` 返回 `True`（与 RedisCache 一致），
  修复认证 `_cache_set` 在内存模式下恒返回 False 的契约误导
- **限流键截断**：限流计数键的路径部分超长（>512 字符）时改用 SHA-256 哈希，
  防超长 URL（`MAX_CONTENT_LENGTH` 不管 URL 长度）撑爆缓存键内存
- **多 worker 日志告警**：生产自检新增多 worker 写同一日志文件轮转竞态告警
  （建议 `LOG_FILE_PATH=` 改用容器日志采集），与 Redis/token/TCP 告警风格一致

### 新增

- **TCP / UDP 协议服务器**：零新依赖（stdlib socketserver 线程模型，Windows/Linux 可用），
  在 `flask_server/handler/` 下新建文件用装饰器注册处理器即接收消息（复用 controller
  自动发现模式，建文件即出接口）
  - TCP：每连接一线程，`on_connect` / `on_message` / `on_disconnect` / `on_error` 钩子；
    消息定界支持 `line`（默认，分隔符可配如 `\n`/`\r\n`，自动处理粘包/拆包，纯空帧跳过）、
    `fixed`（固定长度 `TCP_FRAME_LENGTH`）、`head_tail`（帧头帧尾定界，回调负载；
    帧头前垃圾自动丢弃、帧尾缺失时以新帧头重同步、超限断开）与 `raw`（原始 recv 流）；
    单条消息超限（`TCP_MAX_MESSAGE_LENGTH`）视为协议错误断开连接（防内存 DoS）
  - UDP：每数据报一线程，`on_message(data, addr)` 返回 bytes 自动回发到来源地址
    （返回 None 可用 `udp_server.send` 主动发送）
  - 配置默认关闭（`TCP_ENABLED` / `UDP_ENABLED`），三个入口（server.py / wsgi.py /
    wsgi_gunicorn.py）启动时自动拉起，优雅关闭时停止（atexit 兜底）；启用但未注册
    处理器时告警不启动，端口占用直接报错不静默
  - banner 新增 TCP/UDP 状态行；gunicorn 多 worker 部署会端口冲突，启动告警提示
    （`WORKER_NUM=1` 或独立进程部署）
  - 配置解析新增 `_parse_bytes_env`（latin-1 保真的字节串转义解析，`\xaa\x55` 二进制可用）
  - **并发防护**：`TCP_MAX_CONNECTIONS`（默认 256，超限拒绝新连接）/ `UDP_MAX_CONCURRENCY`
    （默认 256，超限丢弃数据报）信号量限流，防线程耗尽 DoS；`≤0` 表示不限制；
    超限告警带冷却窗口（10s 内仅首次告警并累计拒绝计数，冷却结束输出摘要，
    防洪泛场景日志刷屏）
  - **帧硬上限**：line/head_tail 切帧后校验负载长度，分隔符/帧尾与超长帧同包到达时
    同样断开（修复 max 判定存在 recv 块粒度窗口的问题）；head_tail 重同步次数超限
    （256 次）断开连接（防"帧头+垃圾"反复重同步无限持有连接）
  - **stop() 关闭活动连接**：TCP 服务器停止时统一关闭已建立的连接（热重启无残留）；
    连接登记竞态闭合——stop 置 `_server=None` 后到达的 handler 线程在登记时即被
    拒绝并关闭，不会成为 close_all 的漏网之鱼
  - **dev reloader 修复**：`server.py` 在 debug+reloader 模式下仅子进程（真实服务进程）
    启动协议服务器，父进程（监督者）不绑定端口——修复子进程二次绑定 EADDRINUSE
    崩溃循环（应用永远起不来）
  - handler 自动发现导入容错：单个模块导入失败记录 ERROR 后跳过，不中断其他模块
  - **UDP 非 bytes 返回值告警**：`on_message` 返回 `str` 等非 bytes 类型时 WARN 提示
    且不回发（修复前静默忽略，类型错误难排查）
  - **优雅关闭顺序**：wsgi.py 先停止协议服务器再关闭 DB/Redis 连接池
    （修复前先关依赖，处理中的消息可能因 DB 已关而失败）
  - 文档补充：fixed 模式内存与帧长成正比、协议 handler 内 DB 访问需 app context、
    TCP/UDP 默认 0.0.0.0 暴露面、UDP 在途数据报说明
  - **帧解析异常兜底**：TCP 读帧循环捕获意外异常统一进 Logger 后断开
    （修复前 socketserver 把裸 traceback 打到 stderr，绕过统一日志）；
    `frame_head`/`frame_tail` 增加 bytes 类型校验（str 等非 bytes 回退 line，
    修复 `buffer.find(str)` TypeError 断连）
  - **消息上限范围校验**：`TCP_MAX_MESSAGE_LENGTH` / `UDP_MAX_MESSAGE_LENGTH` ≤0
    告警回退默认 65536（修复 max=0 时 line/head_tail 全部帧"超长"断开、
    raw 模式 recv(0) 秒断连接、UDP recvfrom(0) 收到空数据报）
  - **并发槽位前置检查**：TCP/UDP 槽位检查上移到 `verify_request`（spawn 线程前），
    超限连接/数据报被直接拒绝/丢弃且不创建线程——修复洪泛场景下被拒请求仍消耗
    线程创建成本的 CPU 放大（10 万数据报/秒 ≈ 数倍 CPU 开销）；
    `process_request` 线程 spawn 失败时释放槽位（防泄漏）
  - **重同步计数语义修正**：head_tail 重同步计数在成功切帧后重置（"连续未完成帧"
    语义）——修复合法长连接累计 256 次偶发损坏被误断；"帧头+垃圾"攻击永不完成帧，
    上限照常生效
  - **start() 线程启动失败回滚**：serve 线程启动异常时重置状态并关闭 socket
    （修复 is_running 误报 True 与端口泄漏）
  - 测试 26+ 例（行帧拆包/粘包/超长断开/raw 模式/多客户端/多来源回发/异常钩子/生命周期/
    并发上限/stop 关连接/告警冷却）；文档 `docs/protocol-servers.md` +
    `examples/protocol/` 教学样例与客户端

### 修复

- **异常日志携带 traceback**：`Logger.error/warn` 新增 `exc_info` 参数；
  全局 errorhandler 与 `sqlalchemy_trans` 记录完整堆栈（修复前全局 handler 接管异常后
  Flask 不再打印 traceback，线上 500 仅一行消息无法定位）
- **500 错误详情脱敏**：非 development 环境 5xx 响应只回显通用消息，
  内部异常详情（SQL/路径/连接串）仅入日志
- **限流原子化**：固定窗口计数改用原子 INCR（并发下不再绕过阈值）；
  Redis 主存储不可用时回退内存计数（与 auth 模块降级策略一致，单实例限流仍生效）
- **Docker 网关限流误伤**：`get_real_ip` 支持 CIDR 可信代理（如 `172.16.0.0/12`），
  compose 默认信任 Docker 网关网段，修复容器部署下所有客户端共享同一限流桶的误报 429
- **`@json_response` 透传 Response**：视图返回 `Response`（send_file/redirect）时原样返回，
  不再被序列化为对象字典
- **健康检查依赖探测缓存**：非 debug 模式结果短 TTL 缓存（5s），
  探针高频轮询不再每次真实连库/连 Redis；readyz 保持实时
- **测试日志隔离**：新增 `LOG_FILE_PATH` 配置，测试环境默认禁用文件日志
  （修复前 pytest 运行向项目根 `server.log` 追加写入）
- **SQLite 并发改进**：per-thread 连接替代单连接+全局锁（长查询不再阻塞全部操作）；
  初始化脚本改 `executescript` 整体执行（兼容存储过程/字符串内分号）
- `async_run_func` 改为 `asyncio.to_thread` 真正在线程中异步执行（修复前为同步直调）
- `/metrics` 豁免限流（监控抓取不再被误伤 429）
- `/me` 视图去掉重复 token 查询（`login_required` 已写 uid，新增 `AuthService.get_user_by_uid`）
- `obj_to_dict` 对 datetime/date 输出 ISO 8601（修复前为 `str()` 本地格式）
- `wsgi.py` 优雅关闭改用 `os._exit`（避免 SystemExit 在信号处理器中被吞导致进程不退）

### 新增

- `LOG_FILE_PATH` 配置项：自定义日志文件路径；空字符串禁用文件日志
- **限流 IP 级总配额**：`rate:{ip}` 兜底计数，封堵「随机路径绕过路径级配额」的漏洞
  （webui catch-all 使任意唯一路径各有独立计数键，攻击者可拼随机路径绕过原实现）
- `json_response` 支持 Flask 3 元组 `(data, status, headers)`（修复前 3 元组抛 ValueError）
- SQLite 并发写容错：连接级 `busy_timeout` + WAL 模式 + `database is locked` 有限重试
  （修复前 per-thread 连接在高并发写下会抛锁冲突异常；重试前回滚避免重复写入）
- pyproject.toml 补齐 `prometheus-client` 依赖（修复 deps-sync CI job 必然失败的清单不一致，
  `pip install -e .` 依赖残缺）
- `test_subprocess_task_sentinel_to_subprocess_queue` 修复 multiprocessing.Queue
  feeder 线程刷新竞态（带超时轮询，消除 CI/本机偶发失败）
- `SQLite._get_conn` 未配置 `SQLITE_DB_PATH` 时工作线程复用模块级连接（修复注入场景 TypeError）
- CI lint job 覆盖 `wsgi_gunicorn.py`/`scripts/`（与 Makefile 一致）
- README/docs 用例数与覆盖率数字同步（313 用例 / 91.90%）
- **探针端点豁免限流**：`/metrics`、`/api/v1/healthz`、`/api/v1/readyz`、`/api/v1/health`
  不再计数（修复 readyz 被 429 导致编排系统摘除实例 → 流量集中 → 更 429 的雪崩循环）
- `get_real_ip` 跳过 `X-Forwarded-For` 空条目（修复 `, 1.2.3.4` 首项为空时 IP 归一为空串，
  全空时回退 remote_addr）
- **认证并发注册竞态修复**：`SqlAlchemyAuthStore.create` 捕获唯一索引 `IntegrityError`
  映射为重复注册语义（修复先查重后插入的 TOCTOU 竞态在并发下返回 500）
- docker-compose.prod.yml：`REDIS_URL` 带上 `${REDIS_PASSWORD}`（修复设置 Redis 密码后
  app 无法认证连接的不一致）
- 文档：CIDR 可信代理的 XFF 伪造风险、多 worker 日志轮转建议、gunicorn 优雅关闭措辞修正、
  `AUTH_ENABLED` 下 `/metrics` 抓取需 token 说明
- requirements-dev.txt 补 `ruff`（`make lint` 依赖）
- scaffold.py 排除 `.opencode/` 与 `storage/` 下用户数据文件
- `verify_real_env.py` 适配双层限流：阈值调至 100、burst 增至 110
  （修复 IP 级总配额使流程第 11 个请求即 429、防爆破断言必然失败的回归）
- 文档：api-conventions.md 限流章节同步（双层配额/探针豁免/降级语义）、
  deployment.md 补 gunicorn 多 worker 下 `/metrics` 进程级计数说明
- Redis 降级路径去除逐请求重复 warn（冷却期内刷屏；故障开始/恢复仍由 RedisCache 告警）
- scaffold.py 移除未使用的 `STORAGE_EXCLUDE_NAMES` 常量
- **认证拦截放行 CORS 预检**：`auth_interceptor` 对 `OPTIONS` 请求不再要求 token
  （修复 AUTH_ENABLED=true 时跨域前端 preflight 被 401 拦截、所有 API 调用失败的缺陷）；
  api-conventions.md 同步说明
- **异步命令超时**：`async_run_command` 支持 timeout（默认 600s），超时 kill 子进程并走
  on_error 回调（修复挂死命令永久占用有界线程池工作线程）
- `RedisCache.getdel` 解析损坏 JSON 时清除该键（与 get 的自愈行为一致）
- 限流：`OPTIONS` 预检豁免计数；`remote_addr` 为空时用 `unknown` 兜底（防 `rate:None` 键）
- **非 dict JSON body 归一化**：顶层数组/字符串 body 归一为 `{}`（修复视图按字段访问
  payload['x'] 抛 TypeError 导致 500 的问题，统一走 KeyError → 400 参数错误）
- `RedisCache.getdel` 损坏值自愈删除行为补测试断言
- `SimpleMemoryCache.expire(ttl=None)` 直接返回（与 RedisCache 行为一致，修复 TypeError 隐患）
- `sqlalchemy_trans`/`in_app_context` 对 `_app` 未初始化给出清晰 RuntimeError（替代 AttributeError）
- 文档：deployment.md 提示 bind mount `storage/`/`server.log` 在 Linux 宿主的 appuser 写入权限要求
- **路径大小写归一化**：`webui` 的 `/api` 404 保护与 `auth_interceptor` 前缀/豁免匹配改为
  大小写不敏感（修复 `/API/...` 变体绕过 SPA 回退保护与认证前缀匹配，属防御纵深）

## [0.3.2] - 2026-08-08

### 修复

- **雪花 ID 配置兜底**：`SNOWFLAKE_WORKER_ID` 非数字/越界（非 0-31）不再导致启动崩溃，
  告警后回退按 PID 派生
- **认证原子化**：refresh 轮换改 GETDEL（并发复用同一 refresh_token 仅一次成功）、
  防爆破计数改 INCR（多实例一致），消除先查后删竞态
- **登录时序均衡**：用户名不存在时也执行等价 PBKDF2 校验（防用户名枚举时序侧信道）
- **登录入参限长**：username 与注册对齐限 3-64、refresh_token 限 ≤256
  （防超大缓存 key/日志行 DoS）
- `verify_pbkdf2` 防御：盐值非合法 hex（数据损坏）返回 False 而非登录 500；
  iterations 超上限（>100 万）拒绝校验（防 DB 中毒 CPU DoS）
- **认证存储配置校验**：`AUTH_STORE=sqlalchemy` 未配置 `SQLALCHEMY_URI` 时启动即报清晰错误
  （修复前运行期 AttributeError 500）；修正占位模型说明（加载顺序保证真实 ORM 模型，无 reload）
- **缓存计数损坏值防御**：`incr` 遇到非数字值（内存/Redis）按 0 重计或清理，不再抛异常
  （防登录 500）
- **`/api` 精确路径 404**：修复前 `GET /api` 落入 SPA 回退返回 index.html（/api/xxx 才 404）
- `APP_ENV` 未知值（如拼写错误）打印告警并回退 development 预设（修复前静默）
- **Docker 生产默认入口**：镜像默认 `APP_ENV=production` + waitress（`python wsgi.py`），
  开发调试由 docker-compose.yml 显式覆盖（server.py + development）
- **metrics 运行时开关**：`METRICS_ENABLED=false` 时 before/after_request 零开销
- **健康检查尊重 Redis 冷却**：`RedisCache.ping()` 冷却期内快速返回，不真实连接
- 404/405 等 4xx 日志降级 WARNING（不再刷 ERROR）
- 移除 SQLite 未转义字面量拼接死代码 `_parse_value/_parse_values`（统一占位符参数化）；
  `SQLITE_DB_PATH` 目录不存在时自动创建
- CHANGELOG 移除真实云服务器 IP（公开仓库信息脱敏）

### 新增

- `RedisCache`/`SimpleMemoryCache` 原子操作 `getdel`/`incr`（refresh 轮换、防爆破计数专用）
- CI **deps-sync** job：pyproject.toml 与 requirements.txt 依赖清单一致性检查
  （CI 四 → 七流水线）

### 测试

- 用例 283 → **291**，覆盖率 92.98% → **93.36%**（配置校验、损坏值防御、/api 边界、
  redis 未覆盖分支、APP_ENV 告警补测）

## [0.3.1] - 2026-08-08

### 新增

- **真实环境自检脚本** `scripts/verify_real_env.py`：连接探测 → 自动建库 → CI 对齐集成测试 →
  Flask-Migrate 建表 → HTTP 全流程（认证/防爆破/限流/readyz）→ 反射容错 → 真实启动冒烟，
  幂等可复跑，密码自动脱敏
- **CI test-windows job**：Windows + Python 3.12 全量测试（覆盖 Windows 专属路径）
- **认证 token 落 Redis**：配置 `REDIS_URL` 后 access/refresh token 与防爆破计数自动改用
  Redis（多 worker 共享），未配置回退进程内内存

### 修复

- `.env.example` 空值配置导致启动崩溃：`SQLALCHEMY_URI`/`REDIS_URL`/`SQLITE_DB_PATH`
  空字符串归一化为未配置（按文档 `cp .env.example .env` 即可启动）
- `LOG_TO_CONSOLE` 空值不再静默覆盖 APP_ENV 预设档
- **认证存储降级兜底**：Redis 不可达时 token/防爆破计数自动回退内存缓存（登录不再
  "假成功"），Redis 恢复后自动回 Redis（读/删双向兜底）
- 认证豁免路径改整段精确匹配（防 `/docsanything` 前缀绕过）
- 注册/登录密码校验改用 `validate.Length`（兼容 marshmallow 3/4，修复返回 bool 的
  lambda 校验在 marshmallow 4 下静默失效）；登录密码增加长度上限（防 PBKDF2 CPU DoS）
- CSP 收紧：仅 `/docs` 放行 CDN/内联脚本，其余路径 `script-src 'self'`
- `/metrics` 未匹配路由使用固定标签（防高基数）；`METRICS_ENABLED=false` 运行时返回
  503 并告警
- `flask_server` 启动链导入 model：`flask db migrate` 才能识别 UserPO 生成建表迁移
- `scripts/db.py` 改用 `python -m flask`（虚拟环境 PATH 外可用）、migrate 消息整体传参
  （含空格不再拆分）
- examples 文件下载端点路径穿越防护
- tests/conftest 中和本地 `.env`，测试不被真实配置（认证/限流/真实数据库）污染
- benchmark p95/p99 小样本索引越界保护；memory_cache 标注 pickle 安全边界

### 测试

- 用例 224 → **261**，覆盖率 88.68% → **93.88%**（健康检查故障/成功分支、缓存降级
  与自愈、防御分支、配置/边界分支补测）

### 验证

- 真实 MySQL 8.4 + Redis 7.4（云服务器）全链路 20 项通过：迁移建表、
  auth 全流程、token 落 Redis、Redis 限流、防爆破锁定、反射容错、healthz/readyz/health

## [0.3.0] - 2026-08-08

### 新增

- **登录防爆破**：连续失败 `AUTH_LOGIN_MAX_FAILS`（默认 5）次锁定 `AUTH_LOGIN_LOCK_SECONDS`（默认 300）秒，锁定期间正确密码也拒绝（code 4003）
- **Refresh Token 轮换**：登录返回 `{token, refresh_token}`；`POST /api/v1/auth/refresh` 单次使用换新（`AUTH_REFRESH_TOKEN_TTL` 默认 30 天）
- **雪花 ID 多进程隔离**：`SNOWFLAKE_WORKER_ID` 显式配置或按 PID 自动派生（修复 gunicorn 多 worker 生成重复 ID）
- **分布式限流**：`RATE_LIMIT_STORE=redis`（多实例准确，需 REDIS_URL）
- **性能基准脚本** `scripts/benchmark.py`：并发压测，输出 QPS/平均/P50/P95/P99 延迟
- **示例补齐**：SocketIO 事件演示（`examples/socketio_demo.py`）、文件上传/下载/删除端点（`examples/controller/file_controller.py`）、APScheduler 定时任务（`examples/scheduler_demo.py`）
- **发布流程**：`v*` tag 自动创建 GitHub Release（notes 提取自 CHANGELOG）
- **CI docker-build job**：多阶段构建验证 + 容器启动冒烟 + 镜像体积输出
- **启动自检增强**：多 worker 未配 Redis 时 banner 告警（memory_cache 进程内不一致）

### 修复

- 认证 `SqlAlchemyAuthStore` 无 app context 崩溃（新增 `in_app_context` 通用辅助）
- 认证 sqlalchemy 存储补集成测试（含占位模型 reload 语义）

### 测试

- 认证 9 → 18 例（防爆破 3、refresh 轮换 2、sqlalchemy store 4）
- 新增 benchmark 4 例、分布式限流 3 例、雪花 PID 派生 3 例、banner 多 worker 告警 2 例
- 用例总数 184 → **206**，覆盖率 ~87%

### 文档

- docs 补充：benchmark 用法、登录防爆破与 refresh 说明、多进程部署注意事项

## [0.2.0] - 2026-08-08

### 新增

- **认证模块**（默认关闭）：注册/登录/登出 + Token 签发（缓存 TTL 可配）、`@login_required` 装饰器、`AUTH_ENABLED=true` 全局保护（豁免 auth/文档/健康检查）、`AUTH_STORE=memory`（零配置）或 `sqlalchemy`（UserPO 持久化）
- **Prometheus 指标**：`/metrics` 端点（请求计数 + 延迟直方图，路由规则聚合防高基数），`METRICS_ENABLED` 可配，缺库优雅降级
- **gunicorn 生产入口**：`wsgi_gunicorn.py`（多 worker；`SOCKETIO_ENABLED=true` 自动 eventlet worker 支持 WebSocket；Windows 守卫明确报错）
- **覆盖率门槛**：pytest-cov（分支覆盖率阈值 80%）接入本地与 CI
- **pre-commit hooks**：ruff + 空白/文件结尾/合并冲突检查
- **Docker 多阶段构建**：builder 层安装依赖，最终层仅运行时文件（镜像体积显著减小）
- **CI security job**：pip-audit 依赖漏洞扫描（当前零漏洞）

### 测试

- 认证 9 例（注册/重复注册/登录/错误密码/登出/me/全局拦截/装饰器）
- 指标 3 例、gunicorn 配置 3 例
- 用例总数 160 → **175**，行覆盖率 ~85%

### 文档

- README：认证模块、指标、gunicorn 选型表、质量工具命令、配置表
- .env.example：AUTH_*/METRICS_ENABLED

## [0.1.0] - 2026-08-08

### 新增

- **分层架构脚手架**：Controller-Service-Model-Module 四层 + 统一响应（GraceResult）
- **参数校验与 API 文档**：flask-smorest + marshmallow，`/docs` Swagger UI 自动生成
- **基础设施模块**：SQLAlchemy（连接池/事务装饰器/启动反射容错）、SQLite、内存缓存（TTL+后台清理）、Redis 缓存（socket 超时 + 冷却式自动恢复）、本地文件存储（路径穿越防护）
- **工具库**：日志（request_id 链路 + JSON 格式 + 轮转）、加密（PBKDF2 `salt$iterations$hash`）、雪花 ID、随机数、日期时间（含 UTC）、异步任务（有界线程池 + 命令执行 + SafeThread + SubprocessTask 哨兵停止协议）
- **安全加固**：URI 密码脱敏、可信代理 IP（TRUSTED_PROXIES）、安全响应头、限流组件（可配）、请求体/WebSocket 消息大小上限、默认 SECRET_KEY 生产告警
- **可观测性**：request_id 请求头透传 + 响应回写 + JSON 日志字段
- **健康检查**：`/api/v1/health`（详情）、`/healthz`（存活）、`/readyz`（就绪，依赖故障 503）
- **部署**：Dockerfile + docker-compose（dev/prod，app healthcheck 用 readyz）、waitress 生产入口（SIGTERM/SIGINT 优雅关闭）、MySQL charset=utf8mb4
- **工程化**：GitHub Actions CI（Python 3.10/3.12 + 真实 MySQL 集成测试 + ruff lint）、pyproject.toml（支持 `pip install -e .`）、.env 自动加载、CHANGELOG
- **测试**：156 个用例（HTTP 集成、事务提交/回滚、缓存降级恢复、限流、安全回归等）

### 修复

- flask-smorest 版本范围（PyPI 无 1.x，修正为 `>=0.42.0,<1.0`）
- 422 校验错误统一为 GraceResult 格式（保留字段级错误）
- `sqlalchemy_trans` 自动管理 app context（原在 context 外调用崩溃）
- `SubprocessTask.stop()` 永久挂死（哨兵解除阻塞 + join 超时）
- Windows 下 `shlex` 命令拆分吞反斜杠路径
- `LocalFileStorage.exists()` 副作用（不再创建目录）
- SQLite `LIMIT 0` 语义、`_parse_value(None)`
- Redis 每次操作 ping 的多余 RTT（改为零探测直通）
- webui 静态缓存无界增长（OrderedDict LRU + 上限）
- 异步线程池无界队列（BoundedExecutor）
- `import *` 命名空间污染、雪花算法锁、PBKDF2 迭代次数硬编码等历史问题

### 文档

- README（958 行）：快速开始、完整教程、配置表、部署、FAQ、分页/ETag 用法
- PROJECT_EVALUATION.md：四轮评估与修复归档
- examples/：可运行的完整教学样例（用户 CRUD / 文章 / 鉴权拦截器）
