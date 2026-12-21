# Py Flask Server

一个基于 Flask 的生产级 Web 服务脚手架：**复制即用、建文件即出接口**。

## ✨ 特性

- 📐 **分层架构**：Controller-Service-Model-Module，目录即约定
- ⚡ **零注册接口**：在 `controller/` 新建文件定义 `blp`，路由自动注册
- 🔌 **TCP/UDP 协议服务器**：在 `handler/` 新建文件注册装饰器处理器即接收 TCP/UDP 消息（分隔符/固定长度/帧头帧尾/raw 四种定界；**UDP** 返回 bytes 自动回发，**TCP** 需在处理器里自行 `conn.sendall`）
- 📡 **MQTT 协议服务器**（可选依赖 amqtt）：同一套 handler 风格接入 MQTT 3.1.1 设备——QoS 0/1/2、主题通配、retained、遗嘱、认证钩子、服务端线程安全发布；每连接串行分发保消息时序（详见 [mqtt-server.md](docs/mqtt-server.md)）
- 🧵 **后台任务队列**：`task/` 建文件定义任务即自动发现；Redis Streams 持久化、重试退避、死信、状态查询、死信重放 CLI
- ⏰ **定时任务调度器**：`task/` 建文件用 `@scheduled` 声明 cron/固定间隔计划即生效；
  有 Redis 入队交 worker 执行（复用重试/死信），无 Redis 在调度器进程内直接执行；
  Redis 触发锁保证多实例同一触发至多执行一次，错过触发按宽限期补执行
- ✅ **参数校验 + Swagger**：flask-smorest 自动校验入参并生成 `/docs` 文档；OpenAPI 声明 `X-AUTH-TOKEN` 安全方案
- 🔐 **认证骨架**：注册/登录/双 Token/改密/登出所有设备/refresh 重用检测（默认关闭，一键开启）
- 🛡️ **RBAC 权限系统**：角色→权限（支持 `resource:*`/`*` 通配）、`@require_perm`/`@require_roles` 装饰器、角色管理接口、首个注册用户自动成管理员的 bootstrap、越权自动审计（详见 [rbac.md](docs/rbac.md)）
- 🔑 **API Key 认证**：机器对机器凭据（`X-API-KEY` 头，与用户 Token 并行），scopes 复用 RBAC 权限语法；`@require_api_key` 装饰器、管理接口（创建/列表/撤销）、过期/撤销立即生效、越权自动审计；MQTT 连接认证可复用同一套 Key（详见 [api-keys.md](docs/api-keys.md)）
- 📝 **持久化审计日志**：登录/登出/注册/改密/RBAC 变更/越权拒绝等安全事件落库（无数据库时自动降级结构化日志），保留策略惰性清理，分页查询接口（详见 [audit.md](docs/audit.md)）
- 🗃️ **对象存储**：统一 put/get/delete/exists/list/presigned_url 接口，本地文件系统 / S3 兼容（AWS S3、MinIO，可选依赖 boto3）双后端，key 安全校验内置（详见 [object-storage.md](docs/object-storage.md)）
- 🖥️ **管理控制台**（默认关闭，可选）：内置轻量运维界面——概览（健康/队列/调度器/MQTT/最近审计，各卡片独立降级）、任务队列死信一键重放、审计日志查询、API Key 管理、RBAC 角色管理；与业务 WebUI 完全正交（独立前缀 + 独立 `adminui/` 目录 + 独立开关），数据接口统一登录保护，可选 IP 白名单（详见 [admin-ui.md](docs/admin-ui.md)）
- ✂️ **模块裁剪**：webui / API 文档 / 认证接口 / 示例 / RBAC / 审计 / MQTT 等各模块均可经 `.env` 开关启停，内置接口随模块裁剪（探针等部署基础设施始终保留），按项目需要组合接口面（开关总表见 [configuration.md](docs/configuration.md) 的"模块裁剪"一节）
- 📄 **HTTP 约定**：统一响应 + 错误码枚举、分页工具（`paginate` + `PageSchema`）、ETag/304、
  `X-RateLimit-*` 配额头
- 📊 **可观测性**：request_id 全链路、JSON 日志（`Logger.debug/info/warn/error/exception`，
  按 app 隔离 handler）、Prometheus `/metrics`（请求量/延迟 + 限流拒绝/登录锁定/任务指标，
  按 app 隔离 registry，支持多进程聚合）、healthz/readyz 探针、
  运维状态端点（`/api/v1/ops/queue` / `/api/v1/ops/scheduler`）
- 🗄️ **数据库**：SQLAlchemy + Flask-Migrate（MySQL/PostgreSQL/SQLite）、缓存（内存/Redis 自动降级；
  内存缓存有**条目上限**，超出淘汰最久未写入的键，不会无界增长）；PostgreSQL 双驱动
  （psycopg3 服务器/64 位 ARM，pg8000 纯 Python 零系统依赖适配裁剪系统/32 位 ARM）
- 🧪 **质量门禁**：`ruff`（全仓库）+ `mypy`（仅 `flask_server/`）静态检查、`pytest` 覆盖率门槛 85%、
  单测 `--timeout=120` 防挂死
- 🛡️ **安全基线**：路径穿越防护、URI 脱敏、限流、安全响应头（CSP/HSTS）、可信代理 XFF 最右解析
- 🐳 **容器化**：多阶段 Dockerfile（含 HEALTHCHECK）+ dev/prod compose + CI（`.github/workflows/` 2 个 workflow：
  `ci.yml` 的 11 个 job + `release.yml`；含真实 MySQL/Redis、Windows、多进程冒烟、类型检查、依赖锁定）

## 🚀 快速开始（5 分钟）

**前置要求**：Python >= 3.10，pip

```bash
# 1. 安装依赖（-c constraints.txt 锁定到与 CI/镜像完全相同的版本组合；
#    不加约束时最新发布的 SQLAlchemy 2.1 与当前 ORM 用法不兼容）
pip install -r requirements.txt -c constraints.txt -r requirements-dev.txt

# 2. 配置（可选，默认零配置即可启动）
cp .env.example .env

# 3. 启动
python server.py          # 或 make dev / .\scripts\dev.ps1 (Windows)
```

打开 `http://127.0.0.1:5000/docs` 查看 Swagger UI，`/api/v1/healthz` 验证服务。

**生成新项目**（而非复制粘贴）：

```bash
python scripts/scaffold.py my_project --author "Your Name"
# 或按白名单裁剪模块（写入生成项目的 .env.example）：
python scripts/scaffold.py my_project --modules api        # 预设：纯 API 服务
python scripts/scaffold.py my_project --modules auth,mqtt  # 自由组合（all=全部）
```

## 📁 项目结构

```
py_flask_server/
├── flask_server/              # 主应用
│   ├── factory.py             # Flask 核心：create_app()/create_core_app() + CORS/安全/异常处理
│   ├── wsgi.py                # 唯一的模块级 app = create_app()（gunicorn: flask_server.wsgi:app）
│   ├── config.py              # 配置（环境变量 + .env 自动加载）
│   ├── component/             # 组件：认证 / 限流 / Prometheus / 拦截器
│   ├── controller/            # 路由层（★ 新建文件即自动注册）
│   ├── handler/               # 协议处理器层（★ 新建文件即接收 TCP/UDP 消息）
│   ├── task/                  # 后台任务层（★ 新建文件即被 worker 发现；@scheduled 定时计划同在此声明）
│   ├── schema/                # marshmallow 校验 Schema
│   ├── service/               # 业务层（简单业务可省略）
│   ├── model/po/              # ORM 模型
│   ├── module/                # 基础设施：DB / 缓存 / 文件存储 / TCP·UDP 服务器
│   └── util/                  # 工具：日志 / 加密 / ID / 异步任务 / banner
├── examples/                  # 可运行的教学样例（含 api.http 测试集）
├── scripts/                   # 脚手架 / 迁移 / 任务消费者 / 冒烟与压测脚本
├── tests/                     # 984 个用例（门槛 85%；实测 90.15%）
├── webui/                     # 静态前端（webui_controller 提供页面与静态资源）
├── adminui/                   # 管理控制台前端（ADMIN_UI_ENABLED 开启时由 admin_ui_controller 服务）
├── storage/                   # 上传文件根目录（运行期生成，勿提交）
├── deployments/               # ARMv7/aarch64 等离线部署资料
├── monitoring/                # 可观测性栈配置（prometheus/grafana/alertmanager + dashboard/告警规则）
├── _e2e/                      # 跨进程 / 真实依赖的 E2E 脚本
├── docs/                      # 详细文档
├── Makefile                   # 统一命令入口
├── Dockerfile / docker-compose*.yml
└── server.py / wsgi.py / wsgi_gunicorn.py   # 三个启动入口
```

> 覆盖率快照（2026-12-19）：`pytest tests/ --cov=flask_server --cov=wsgi --cov-report=term` 实测 **90.30%**（门槛 85%）。965 个用例中 6 个默认跳过——1 个依赖可选包 Flask-SocketIO，5 个是需真实 Redis 的 `redis_live` 用例（CI 的 `test-redis` job 会跑它们）。S3 后端测试需可选依赖 boto3、MQTT 测试需可选依赖 amqtt（requirements-dev.txt 已含，CI 全量执行；缺失时自动跳过）。

## 🔧 常用命令

```bash
make dev        # 启动开发服务器           python server.py
make test       # 测试 + 覆盖率            pytest tests/ --cov=flask_server --cov=wsgi
make lint       # 代码风格                 ruff check flask_server/ tests/ ...
make typecheck  # 静态类型检查（mypy，只覆盖 flask_server/）
make audit      # 依赖安全审计            pip-audit -r requirements.txt
make verify     # 真实环境自检（MySQL/Redis 全链路，需配置 .env）
make smoke-gunicorn  # 多进程冒烟（Linux/WSL；校验协议服务器不被重复绑定）
make e2e        # 真实环境端到端（仅手动：需 MySQL/Redis/Docker，见 _e2e/README.md）
make worker     # 启动任务队列消费者        python scripts/worker.py --concurrency 4
make scheduler  # 启动定时任务调度器        python scripts/scheduler.py（--list 查看计划）
make migrate m="create users table"  # 生成迁移   make upgrade   # 执行迁移
python scripts/scaffold.py my_project   # 生成新项目
```

## 📚 文档

| 文档 | 内容 |
|---|---|
| [架构说明](docs/architecture.md) | 分层与依赖方向、启动流程、请求生命周期、配置体系、进程模型、扩展点 |
| [快速上手与教程](docs/getting-started.md) | 从零创建第一个完整接口（DB/校验/文档全流程） |
| [配置说明](docs/configuration.md) | 环境变量表、APP_ENV 预设档、依赖说明 |
| [TCP/UDP 协议服务器](docs/protocol-servers.md) | 在 handler/ 注册处理器接收 TCP/UDP 消息（帧格式/回发/部署注意） |
 | [TCP/UDP 协议服务器](docs/protocol-servers.md) | 在 handler/ 注册处理器接收 TCP/UDP 消息（帧格式/回发/部署注意） |
| [MQTT 协议服务器](docs/mqtt-server.md) | MQTT 3.1.1 broker：handler 注册/QoS/retained/遗嘱/认证/ARM 离线部署 |
| [RBAC 权限系统](docs/rbac.md) | 角色/权限模型、装饰器、管理接口、存储与引导 |
| [审计日志](docs/audit.md) | 安全事件落库/日志降级、动作枚举、查询与保留策略 |
| [对象存储](docs/object-storage.md) | 本地/S3 双后端、MinIO 配置、预签名、ARM 离线部署 |
| [管理控制台](docs/admin-ui.md) | 内置运维界面：概览/死信重放/审计/API Key/RBAC，与业务 WebUI 正交 |
| [任务队列](docs/task-queue.md) | 后台任务：定义/入队/消费、重试与死信、状态查询、运维 |
| [定时任务](docs/scheduler.md) | 调度器：@scheduled 声明 cron/间隔计划、执行模式、触发锁与 misfire 语义 |
| [部署指南](docs/deployment.md) | Docker、生产入口选型、健康检查、安全建议 |
| [API 约定](docs/api-conventions.md) | 统一响应、错误码表、分页/ETag、认证、限流 |
| [开发与 FAQ](docs/development.md) | 测试、lint、类型检查、E2E、发布流程、常见问题 |
| [CI 与本地命令](docs/ci.md) | 11 个 CI job ↔ 本地等价命令、额外依赖/环境变量、失败排查 |
| [运维手册](docs/operations-runbook.md) | waitress/gunicorn/Docker/ARMv7 的日志、重启、优雅关闭、健康检查、备份与恢复、故障速查 |
| [监控与告警](docs/monitoring.md) | Prometheus/Grafana/Alertmanager 一键栈（`--profile monitoring`）、指标目录、告警规则目录 |
| [密钥管理](docs/secrets.md) | 生产密钥的生成、存放、注入与轮换影响矩阵（配合 SECURITY.md） |
| [代码/文档审计报告](docs/AUDIT_REPORT.md) | 三轮全量审计：发现的问题、判定依据、修复状态 |
| [贡献指南](CONTRIBUTING.md) | 开发环境、`make` 目标、自动发现约定、提交与 PR 要求 |
| [安全策略](SECURITY.md) | 漏洞报告渠道、凭据轮换步骤、安全配置建议 |

## 📄 许可证

本项目为模板项目，可自由使用和修改（MIT）。

## 📞 联系方式

- 功能问题 / Bug：[Issue](https://github.com/dowdyboy/py_flask_server/issues)
- **安全漏洞**：请勿开公开 Issue，按 [SECURITY.md](SECURITY.md) 走私密渠道
