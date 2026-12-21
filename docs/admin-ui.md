# 管理控制台（Admin Console）

内置的轻量运维界面：登录后可查看**服务健康、任务队列与死信重放、审计日志、API Key、RBAC 角色**，
全部数据来自既有管理 API，控制台本身不引入新的业务逻辑。

> 设计原则：**与业务 WebUI 完全正交**。页面挂独立前缀（默认 `/ops-console`）、静态资源在
> 独立的 `adminui/` 目录（不占用 `webui/`）、独立开关（`ADMIN_UI_ENABLED`，默认关闭）——
> 用户替换业务前端、关闭 webui 模块都不影响控制台，反之亦然。

## 快速开始

```bash
# .env（或环境变量）
ADMIN_UI_ENABLED=true
# 可选：换前缀 / 限制来源 IP
# ADMIN_UI_PREFIX=/my-admin
# ADMIN_UI_ALLOW_IPS=127.0.0.1,172.16.0.0/12
```

重启服务后打开 `http://127.0.0.1:5000/ops-console`：

1. 首次使用点"注册一个"创建账号（注册接口默认开放，与 `/api/v1/auth/*` 同一套）；
   **RBAC 启用时，首个注册用户自动成为管理员**（bootstrap 语义，见 [rbac.md](rbac.md)）；
2. 登录后进入概览页；Token 存于当前标签页的 sessionStorage（关标签页即失效）。

`scaffold.py` 生成的新项目可用 `--modules adminui` 直接带上本模块。

## 视图与功能

| 视图 | 功能 | 权限 |
|---|---|---|
| 概览 | 健康（DB/Redis/版本/运行时长）、队列统计、调度器状态、MQTT 状态、最近 10 条审计事件；各卡片独立降级（哪里坏了看哪里，聚合接口永不 500） | 登录 |
| 任务队列 | 队列统计 + 死信列表 + **一键重放**（按原参数重新入队） | `admin:read` / 重放 `task:replay` |
| 审计日志 | 按动作/用户/结果/时间范围过滤 + 分页查询 | `audit:read`（随 `AUDIT_ENABLED` 裁剪） |
| API Key | 列表 / 创建（明文仅显示一次）/ 撤销 | `api-key:manage`（随 `API_KEYS_ENABLED` 裁剪） |
| RBAC | 角色列表 / 创建更新 / 删除（内置角色保护） | `rbac:manage`（随 `RBAC_ENABLED` 裁剪） |

导航按 `overview.modules`（功能开关）与当前用户权限自动裁剪；权限的最终判定在服务端
（`require_perm`），前端裁剪只是体验优化。

## 认证与权限语义

- 数据接口全部带 `require_perm`：**未登录一律 401**（含 `AUTH_ENABLED=false` 时——
  与 audit/rbac/api-key 管理接口同一策略，不是控制台特例）；
- `RBAC_ENABLED=true` 时按权限判定（内置 admin 角色 `'*'` 自动覆盖）；
  `RBAC_ENABLED=false` 时退化为"仅校验登录"；
- `AUTH_ENABLED=true` 时另有全局拦截器保护（`/api/v1/admin/*` 不在豁免列表）；
- 控制台登录复用用户体系（`/api/v1/auth/login`），无第二套账号。

**注意**：注册接口默认开放（`AUTH_APIS_ENABLED=true`）。不需要自助注册的项目请关闭它
（或置于 WAF/反代之后）——否则任何能访问端口的人都可注册账号；RBAC 启用且存储为空时，
首个注册者会成为管理员。

## 安全建议

| 措施 | 说明 |
|---|---|
| 默认关闭 | `ADMIN_UI_ENABLED=false` 时路由完全不存在（404） |
| 仅内网/反代后暴露 | 控制台是运维入口，建议不对公网开放 |
| `ADMIN_UI_ALLOW_IPS` | 网络层白名单（精确 IP / CIDR）。**置于反向代理后时务必把代理网段加入 `TRUSTED_PROXIES`**，否则 `get_real_ip` 拿到的是代理 IP，白名单会误伤/误放 |
| 关闭示例与文档面 | 纯运维场景可 `EXAMPLES_ENABLED=false`、`API_DOCS_ENABLED=false` 减小接口面 |
| Token 存储 | sessionStorage（关标签页即失效）——比 localStorage 更安全的默认；需要"记住登录"的项目自行评估后可改造（httpOnly cookie 方案需处理 CSRF，故未内置） |

启动期自动告警（不阻断）：
- `AUTH_ENABLED=false` 时启用控制台 → 提示数据面仅靠登录校验保护、注册接口开放；
- `AUTH_APIS_ENABLED=false` 时启用控制台 → 提示登录接口未注册、控制台将无法登录。

## 配置项

| 变量 | 默认 | 说明 |
|---|---|---|
| `ADMIN_UI_ENABLED` | `false` | 总开关（页面 + 数据接口整体裁剪） |
| `ADMIN_UI_PREFIX` | `/ops-console` | URL 前缀；须以 `/` 开头、无尾斜杠、不得占用 `/api`。启动时与已有路由冲突即 **fail-fast**（提示调整前缀或移除冲突路由） |
| `ADMIN_UI_ALLOW_IPS` | _空_ | IP 白名单（逗号分隔，支持 CIDR）；空 = 不限制；非法条目告警丢弃 |

## 接口

新增数据接口（`/api/v1/admin`，随 `ADMIN_UI_ENABLED` 裁剪）：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/admin/overview` | 仪表盘聚合：`modules`（功能开关图）+ health/queue/scheduler/mqtt/recent_audit 五个子块（各含 `available` 标志，不可用时附 `error`） |
| GET | `/api/v1/admin/dead-letters?limit=20` | 死信列表（最新在前；`limit` 1-200） |
| POST | `/api/v1/admin/dead-letters/<index>/replay` | 重放死信（`index=0` 为最新；返回新任务 id；**记审计事件 `task.replayed`**） |

其余视图全部复用既有接口（零新增）：`/api/v1/auth/*`（登录/注册/me）、
`/api/v1/audit/logs`、`/api/v1/api-keys`、`/api/v1/rbac/roles`。
`/me` 响应包含 `roles` / `permissions` 字段（RBAC 关闭时为空列表），供前端裁剪菜单。

## 前端定制

- 静态资源在 `adminui/`（`index.html` + `app.js` + `style.css`），**原生 JS 单页、零构建步骤**；
- **CSP 约束**：全局 CSP 为 `script-src 'self'`——`index.html` 必须零内联脚本
  （有测试守护：`tests/test_admin_ui.py::test_index_html_has_no_inline_scripts`），
  所有 JS 写进 `app.js`；
- 路由为 hash 路由（`#/overview` 等）：服务端只服务前缀页面与静态资源，前缀下未知路径一律 404；
- 所有动态内容经转义后渲染（XSS 防护）；样式全部在 `style.css`。

## 边界与已知语义

- **调度器状态是进程内的**：独立部署 `scripts/scheduler.py` 时，Web 进程的概览页显示
  "本进程未运行调度器"+ 已注册计划清单（与 `/api/v1/ops/scheduler` 同语义，不是故障）；
- **死信下标是查询时刻的快照**：重放时列表可能已变化，下标越界返回 404（刷新重试即可）；
- **多 worker 部署**：队列统计/死信来自 Redis 后端时全局一致；内存后端仅本进程可见
  （与任务队列本体的部署约束一致）；
- 重放 = 按原参数重新入队，**请确保任务逻辑幂等**（at-least-once 语义，UI 上有确认提示）。