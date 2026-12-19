# 架构说明

本文说明这个脚手架的**分层、启动流程、请求生命周期、配置体系与进程模型**，
用于回答"我要加一个功能，该动哪个文件"这类问题。

---

## 1. 设计目标

| 目标 | 落地方式 |
|---|---|
| 复制即用、建文件即出接口 | `controller/`、`handler/` 目录扫描自动装配 |
| 分层清晰、依赖单向 | controller → service → model；module/util 下沉 |
| 生产可用 | 安全基线、可观测性、限流、优雅关闭、多进程注意事项 |
| 可测试 | `create_app()` 工厂 + 配置注入，不依赖导入顺序 |

---

## 2. 分层与依赖方向

```
              HTTP 请求                        TCP / UDP 消息
                 │                                  │
        ┌────────▼────────┐              ┌──────────▼──────────┐
        │   controller/   │              │      handler/       │
        │ 路由 / 参数校验  │              │  消息处理（协议层）  │
        └────────┬────────┘              └──────────┬──────────┘
                 │                                  │
        ┌────────▼────────┐                         │
        │    service/     │  业务编排（简单业务可省略）│
        └────────┬────────┘                         │
                 │                                  │
        ┌────────▼────────┐                         │
        │   model/po/     │  ORM 模型               │
        └────────┬────────┘                         │
                 │                                  │
        ┌────────▼──────────────────────────────────▼────────┐
        │  module/  基础设施：DB / 缓存 / 文件存储 / 协议服务器 │
        └────────┬───────────────────────────────────────────┘
                 │
        ┌────────▼────────────────────────────────┐
        │  component/  横切：限流 / 认证 / 指标     │  ← 装配到 app 上
        └────────┬────────────────────────────────┘
                 │
        ┌────────▼────────────────────────────────┐
        │  util/   日志 / 结果 / ID / 加密 / 异步   │  ← 不依赖上层
        └─────────────────────────────────────────┘
```

**依赖规则（从上往下，不可反向）**

- `util/` 只依赖标准库与 `config`，不 import 任何其它业务层
- `module/` 可依赖 `util/`，不依赖 `component/`、`controller/`
- `component/` 可依赖 `module/`、`util/`，不依赖 `controller/`
- `controller/` 可依赖 `service/`、`model/`、`util/`、`schema/`，以及 `factory.json_response`
  与 `config`（`example_controller` 即 `from ..factory import json_response`）
- `factory.py` 是最上层装配者，可 import 所有层。其中 `config` / `flask` / `util` 是**模块级**导入；
  只有 `module` / `component` / `controller` 在 `create_app()` 函数内部延迟 import
  （避免循环依赖与导入期副作用）
- `flask_server/wsgi.py` 是唯一创建模块级 `app = create_app()` 的地方（entries/gunicorn 用
  `flask_server.wsgi:app`）；`import flask_server` 本身不再建 app

---

## 3. 目录职责

| 目录 | 职责 | 新文件是否自动生效 |
|---|---|---|
| `flask_server/factory.py` | `create_app()` / `create_core_app()` 工厂、请求钩子、异常处理、安全头 | —（需改装配逻辑） |
| `flask_server/wsgi.py` | 唯一的模块级 `app = create_app()`（entries/gunicorn/CLI 引用） | — |
| `flask_server/config.py` | 配置解析、`Config`、`ConfigProxy` | 改配置项需新增字段 |
| `flask_server/controller/` | 路由与入参校验 | ✅ 自动注册 Blueprint / `register(app)` |
| `flask_server/handler/` | TCP/UDP 消息处理器 | ✅ 自动导入并注册装饰器 |
| `flask_server/task/` | 后台任务（`@task` 声明）与定时计划（`@scheduled` 声明） | ✅ worker/调度器启动时自动导入（`auto_import_tasks`） |
| `flask_server/service/` | 业务编排（可选层） | ❌ 需被 controller 调用 |
| `flask_server/model/po/` | 声明式 ORM 模型 | ❌ 需在 `po/__init__.py` 手动 `from .xxx import XxxPO`（无目录扫描），否则不进入迁移检测 |
| `flask_server/module/` | 基础设施单例（DB / 缓存 / 存储 / 协议服务器 / 任务队列） | 需在 `module/__init__.py` 导出 |
| `flask_server/component/` | 横切组件（限流/认证/指标） | 需在 `init_components()` 里装配 |
| `flask_server/component/` | 横切组件（限流/认证/RBAC/审计/指标） | 需在 `init_components()` 里装配 |
| `flask_server/util/` | 无状态工具 | 需在 `util/__init__.py` 导出 |
| `flask_server/schema/` | marshmallow Schema | ❌ 需被 controller 引用 |

---

## 4. 启动流程

三个入口都从 `flask_server.wsgi` 取默认实例（`wsgi.py` 内 `app = create_app()`），
`import flask_server` 本身**不再**建 app。

```
server.py（开发）        wsgi.py（waitress 生产）        wsgi_gunicorn.py（多进程生产）
      │                        │                              │
 打印 banner              打印 banner                    打印 banner（含 worker 数）
      │                        │                              │
 启协议服务器*          启协议服务器                     gunicorn 启动
      │                        │                              │
 启内嵌任务 worker†     启内嵌任务 worker†              post_worker_init：
      │                        │                          workers == 1 才启协议服务器
 app.run(debug)      create_server + 信号处理器               │
      │                        │                          （内嵌 worker 见 †）
      │                   run() → 收到信号 → 停内嵌 worker →
      │                   停协议服务器 → 释放 DB/Redis → 退出
      └────────────────────────┴──────────────────────────────┘

独立部署（推荐）：python scripts/worker.py --concurrency 4
（worker 用 create_core_app()：只装配配置 + DB，不加载 HTTP 控制器/组件）
```

\* `server.py` 在 debug + reloader 模式下只由**子进程**启动协议服务器，避免父子抢端口。
† 仅 `TASK_WORKER_EMBEDDED=true` 且已注册任务时启动；内存后端下任务只在入队的进程内可见，
  多进程部署请改用独立 `scripts/worker.py`（消费 Redis 队列）。
‡ 内嵌调度器仅 `SCHEDULER_EMBEDDED=true` 且已注册 `@scheduled` 计划时启动；生产建议独立
  `scripts/scheduler.py`（gunicorn 多 worker 下每个 worker 都内嵌会重复触发）。

### create_app() 装配顺序

| 步骤 | 内容 | 说明 |
|---|---|---|
| 1 | `Flask(__name__)`，写入 `app.extensions['flask_server.config']`，`Logger.configure(app, cfg)` | 必须最先；app 独立 logger 也在此登记到 `app.extensions` |
| 2 | CORS、`SECRET_KEY`、`MAX_CONTENT_LENGTH`、默认密钥告警 | 创建期读注入的配置 |
| 3 | flask-smorest：OpenAPI/文档配置 + `Api(app)` | `/docs`、`/openapi.json` |
| 4 | SocketIO（按配置，默认关闭） | 进程级单例 |
| 5 | `init_SQLAlchemy` / `init_Migrate` | db/migrate 登记到 `app.extensions`；db 对象本身进程级单例，二次创建直接复用 |
| 6 | `register_request_hooks` | 参数解析、request_id、安全头、teardown |
| 7 | `register_error_handlers` | 4 类异常 → 统一 `{code,msg,data}` |
| 8 | `init_components` | 限流 → 认证 → 指标（指标 bundle 写入 `app.extensions`；顺序决定执行序） |
| 8 | `init_components` | 限流 → 认证 → RBAC → 指标（指标 bundle 写入 `app.extensions`；顺序决定执行序。RBAC 无 before_request 钩子——权限检查在视图层装饰器；审计是被动服务，由 auth/rbac 在动作处调用） |
| 9 | `register_controllers` | Blueprint + 模块级 `register(app)` |
| 10 | 挂 `app.api` / `app.socketio` / `app.framework_config` | 便于调用方取用 |

---

## 5. 请求生命周期

### before_request（按注册顺序执行）

| 序 | 钩子 | 作用 |
|---|---|---|
| 1 | `init_request_info` | 生成/清洗 `X-Request-Id`，写入 `g` 与日志上下文，初始化 `request.payload` |
| 2 | `parse_request_param` | `request.params = request.args.to_dict()`（**快照**，不是 MultiDict 视图；需要 `getlist()` 请直接读 `request.args`） |
| 3 | `parse_request_json` | JSON body → `request.payload`（非 dict 归一为 `{}`） |
| 4 | `parse_request_form_data` | 表单/多部分 → `request.payload` |
| 5 | `rate_limit_check` | 限流（IP+路径 与 IP 总配额） |
| 6 | `auth_interceptor` | **仅 `AUTH_ENABLED=true` 时存在**，校验 `X-AUTH-TOKEN` |
| 7 | `metrics_start_timer` | 记录开始时间（`METRICS_ENABLED=false` 时零开销） |

> `metrics_start_timer` 注册在最后。Flask 在任一 `before_request` 返回非 `None` 时短路后续钩子，
> 因此被限流（429）或认证（401）拦下的请求**不会**执行它：它们进入 `http_requests_total` 计数，
> 但不进入延迟直方图（`start is None`）。这是刻意取舍——拒绝类响应几乎没有业务耗时，
> 混进延迟分位数会污染 P95/P99。

### after_request（注册顺序的反向执行）

| 执行序 | 钩子 | 作用 |
|---|---|---|
| 1 | `metrics_record` | 计数 + 延迟直方图 |
| 2 | `set_rate_limit_headers` | 写 `X-RateLimit-Limit/Remaining/Reset`（启用限流时） |
| 3 | `set_etag_header` | JSON 200 响应生成 `ETag`，`If-None-Match` 命中转 304 |
| 4 | `set_security_headers` | CSP / HSTS / nosniff 等 |
| 5 | `set_retry_after_header` | 429 补 `Retry-After`（限流=窗口长度，登录锁定=锁定剩余秒数） |
| 6 | `set_request_id_header` | 回写 `X-Request-Id` |
| 7 | `cors_after_request` | flask-cors 注入 CORS 头 |

### 异常处理

| 异常 | HTTP | code | 说明 |
|---|---|---|---|
| `HTTPException` 4xx | 原状态码 | -1 | 404 统一文案；其余回显 description |
| `HTTPException` 4xx 且带 `messages` | 原状态码 | **1001** | 如 webargs 的 `Invalid JSON body.`，字段级信息放 `data`，与 422 同形状 |
| `HTTPException` 5xx | 原状态码 | -1 | 生产环境脱敏为"服务器内部错误" |
| `UnprocessableEntity`（422） | 422 | 1001 | 字段级错误放 `data` |
| `KeyError` | 500 | -1 | 视为服务端缺陷（字段名/数据缺失），记录 traceback；视图应对缺字段显式校验返回 400 |
| 其它 `Exception` | 500 | -1 | 记录 traceback，不回显细节 |

> 非法 JSON body 不在 `before_request` 里抛裸 400：`parse_request_json` 用
> `get_json(silent=True)` 静默失败，交给视图层的 webargs 统一产出 400 + 1001。

### 路由匹配

- 静态规则优先于 `<converter>`：`/docs`、`/metrics`、`/openapi.json` 不会被静态站点 catch-all 吞掉
- `/<path:filename>`（webui catch-all）对 `api` / `api/...` 前缀直接 404，不走 SPA 回退
- 带静态资源扩展名（`.css/.js/.png` 等）且文件不存在 → 404，而非回退 `index.html`

---

## 6. 配置体系

```
环境变量  ─┐
项目根 .env ─┼─→ Config(...) ─→ default_config（进程默认）
代码默认值  ─┘                      │
                                    │  create_app(framework_config=Config({...}))
                                    ▼
                    app.extensions['flask_server.config']
                                    │
                    config（ConfigProxy）按上下文解析
                                    │
              ┌─────────────────────┴─────────────────────┐
        有 app 上下文                               无 app 上下文
    → 该 app 注入的配置                      → default_config
```

**两条使用规则**

| 场景 | 怎么读配置 | 原因 |
|---|---|---|
| 创建期（`create_app` 内、`init_*` 注册函数） | 用传入的 `cfg` 局部变量 | 此时还没有请求上下文，代理会回退默认配置 |
| 请求期（钩子、视图、组件） | 直接用 `config.xxx` | 代理自动解析到当前 app 的配置 |

**优先级**：`Config(overrides)` > 环境变量 > `.env` > 代码默认值。

**兼容性**：`from flask_server import config` 拿到的仍是同一个对象（代理），
`config.xxx` 读写与改造前完全一致；`monkeypatch.setattr(config, 'x', y)` 在无
app 上下文时作用于进程默认配置，既有测试无需修改。

---

## 7. 进程模型与单例边界

| 组件 | 作用域 | 多 worker / 多副本时的行为 |
|---|---|---|
| `db` / Flask-Migrate | 进程内单例，登记到每个 app 的 `app.extensions` | 各 worker 独立连接池；**不同 URI 需多进程部署**——同进程第二次 `init_SQLAlchemy` 传入不同 URI 会直接报错（不再静默复用第一个库） |
| SocketIO | 进程内 | eventlet monkey patch 是**导入期**决定的 |
| Prometheus 指标 | **每个 app 独立 bundle**（`app.extensions['flask_server.metrics']`，独立 registry） | 多进程聚合仍需 `PROMETHEUS_MULTIPROC_DIR` |
| 内存缓存 / 限流计数 / 认证 token | 进程内 | 需 `REDIS_URL` 才能跨 worker 一致；内存缓存有**条目上限**（超出淘汰最旧，带限流告警） |
| 认证用户存储 | 每个 app（`app.extensions`）；无 app 上下文回退进程默认 | 多 app 注入时按 `AUTH_STORE` 隔离；`memory` 为进程内，多 worker 需 `sqlalchemy` |
| 任务队列 | 内存（默认）/ Redis | 多 worker 必须配 `REDIS_URL`，否则各消费各的；生产用独立 `scripts/worker.py` |
| 日志 handler | **每个 app 独立 logger**（`app.extensions['flask_server.logger']`） | 多 worker 写同一文件有轮转竞态，建议容器日志 |
| TCP/UDP 协议服务器 | **每进程绑定同一端口** | 由 `post_worker_init` 在 `workers > 1` 时禁启；`stop()` 先关连接、再等待在途 handler（默认最多 5s），之后入口才释放 DB/Redis |
| 雪花 ID worker | 进程内 | 按 `crc32(hostname)+pid` 派生；严格唯一请显式配置或改用 UUIDv7 |

> 结论：**同进程多实例只适合"共享同一份外部资源、配置不同"的场景**；
> 需要完全隔离（不同 DB/不同缓存）时应多进程/多容器部署。

---

## 8. 扩展点

### 新增一个 HTTP 接口

```python
# flask_server/controller/user_controller.py
from flask.views import MethodView
from flask_smorest import Blueprint
from ..util import GraceResult
from ..schema import GraceResultSchema

blp = Blueprint('user', 'user', url_prefix='/api/v1/users')

@blp.route('/<string:uid>')
class UserView(MethodView):
    @blp.response(200, GraceResultSchema)
    def get(self, uid):
        return GraceResult.ok({'uid': uid})
```

保存即生效（自动注册 Blueprint）。需要 `@app.route` 风格时用模块级 `def register(app)`。

**模块裁剪**：`register_controllers` 维护一张"内置 controller 模块 → 配置开关"
门控表（`controller/__init__.py` 的 `_CONTROLLER_GATES`）：开关关闭时该模块整体
不注册并记 INFO 日志。内置的 webui / auth 接口 / 示例 / rbac / audit / ops-mqtt
分别跟随 `WEBAUI_ENABLED` / `AUTH_APIS_ENABLED` / `EXAMPLES_ENABLED` /
`RBAC_ENABLED` / `AUDIT_ENABLED` / `MQTT_ENABLED`；探针（health_controller）与
ops queue/scheduler 属部署基础设施，不在门控表内、始终注册。门控按**每个 app
的 framework_config** 在注册阶段判定（controller 模块本身只 import 一次），
`create_app(framework_config=...)` 注入不同开关即得到不同路由集合。

### 新增一个 TCP/UDP 消息处理器

```python
# flask_server/handler/my_handler.py
from flask_server.module import tcp_server

@tcp_server.on_message
def on_message(conn, data, addr):
    conn.sendall(b'ack')
```

保存即生效；服务器由入口的 `start_protocol_servers()` 启动（`TCP_ENABLED=true`）。

### 新增一个定时任务

```python
# flask_server/task/cleanup.py（与 @task 同目录，自动发现共用一套导入）
from flask_server.module.scheduler import scheduled

@scheduled('daily_cleanup', cron='0 3 * * *')    # 或 every=300（每 5 分钟）
def daily_cleanup():
    ...
```

运行：`python scripts/scheduler.py`（独立进程）或 `SCHEDULER_EMBEDDED=true` 内嵌 Web 进程。
执行模式与触发锁详见 [定时任务](scheduler.md)。

### 新增一个横切组件（中间件）

1. `component/my_component.py` 提供 `def init_my_component(app, cfg=None)`
2. 在 `component/__init__.py::init_components()` 里按顺序调用

### 新增基础设施

`module/xxx.py` 暴露单例 → 在 `module/__init__.py` 导出（注意装配顺序）。

---

## 9. 改动决策表

| 想做的事 | 该动哪里 |
|---|---|
| 加接口 / 改入参校验 | `controller/` + `schema/` |
| 加业务逻辑 | `service/`（或先写在 controller，后续再抽） |
| 加表 / 改字段 | `model/po/` + `flask db migrate` |
| 加中间件（鉴权/审计/灰度） | `component/` + `init_components()` |
| 加中间件（鉴权/审计/灰度） | `component/` + `init_components()` |
| 加接口级权限要求 | 视图加 `@require_perm('资源:动作')`（RBAC_ENABLED=true 时生效，见 [rbac.md](rbac.md)） |
| 记录安全/业务审计事件 | `AuditService.record('动作名', ...)`（落库或日志降级，见 [audit.md](audit.md)） |
| 文件存取（可换后端） | `module/object_storage.py` 统一接口（local/s3，见 [object-storage.md](object-storage.md)） |
| 加缓存/队列/对象存储 | `module/` + `module/__init__.py` |
| 加配置项 | `config.py::Config` + `.env.example` + `docs/configuration.md` |
| 加协议接入 | `handler/` + 配置 `TCP_*/UDP_*` |
| 加协议接入 | `handler/` + 配置 `TCP_*/UDP_*/MQTT_*`（MQTT 需可选依赖 amqtt，见 [mqtt-server.md](mqtt-server.md)） |
| 加定时任务 | `task/` 下 `@scheduled`（cron/间隔）+ 运行 `scripts/scheduler.py` |
| 改统一响应/错误码 | `util/grace_result.py` + `factory.py` 的异常处理 |
| 改启动/关闭行为 | `server.py` / `wsgi.py` / `wsgi_gunicorn.py` |

---

## 10. 已知约束与取舍

1. **0.9 的 app 容器**：logger 与 metrics 已按 app 隔离（`app.extensions`）；`db`/Migrate
   实例登记到每个 app，但 **SQLAlchemy 对象本身仍是进程级单例**——第二次 `init_SQLAlchemy`
   传入**不同** URI 会抛 `RuntimeError`，而不是悄悄继续用第一个库（那会导致"以为在写测试库、
   实际写生产库"）。SocketIO / 内存缓存 / 限流计数仍是进程内共享
2. **只有 eventlet monkey patch 是导入期行为**：`SOCKETIO_ASYNC_MODE=eventlet` 的 patch
   必须在 import 前完成，由 `flask_server/async_bootstrap.py` 统一负责 ——
   三个入口脚本最早的代码就是 `prepare_async_mode()`（在 `import flask_server.wsgi`
   之前）。`SOCKETIO_ENABLED` / `SOCKETIO_ASYNC_MODE` 本身仍可按 app 注入
   （`create_app(framework_config=...)`）。若该 app 要求 eventlet 但导入期未打补丁，
   会降级为 `threading` 并告警（在已导入 Flask/Werkzeug 之后补打会触发 eventlet
   的实例遍历异常 `Working outside of application context`）
3. **日志配置在 create_app 时按 cfg 确定（每个 app 独立 logger）**：`DEBUG` / `LOG_FORMAT` /
   `LOG_FILE_PATH` 在 `Logger.configure(app, cfg)` 执行时读取；运行期改这些配置不会重建
   handler，也不随其它 app 的配置变化（无 app 上下文的脚本回退进程默认 logger）
4. **DB 反射在首次绑定时执行**：大库建议 `DB_REFLECT_ON_START=false`
5. **静态站点 catch-all 会拦截任意路径**：新增 `@app.route` 时不必担心顺序，
   Werkzeug 按规则权重匹配；但纯路径型规则（`/<x>`）与 catch-all 并存时要注意优先级
6. **包导入无应用副作用（0.8 起）**：`import flask_server` 只加载 `config`；
   `from flask_server import app` 才惰性创建（PEP 562），模块级实例只存在于
   `flask_server/wsgi.py`；`from flask_server.factory import create_app/create_core_app`
   可显式创建完整/最小应用
7. **仍未容器化的部分（0.10 候选）**：SQLAlchemy 的 `db` 对象、内存缓存、限流计数仍是
   进程级单例；要支持"同进程两套完全独立的 DB/缓存"，需要按 app 构造独立扩展实例并改造
   model 绑定（当前建议用多进程）。Prometheus 多 worker 聚合仍依赖
   `PROMETHEUS_MULTIPROC_DIR`（这是 prometheus_client 的机制，与 app 容器无关）
