# RBAC 权限系统

基于"角色 → 权限集合、用户 → 角色集合"的授权模型。认证（谁在访问）由
`AUTH_ENABLED` 负责，授权（能做什么）由本模块负责——两者正交：RBAC 关闭时
`@require_perm` 退化为仅校验登录；RBAC 开启要求认证开启。

```
用户 ──< 用户角色 >── 角色 ──< 权限列表 >
u1 ─ admin          admin  ─ ['*']
u2 ─ editor, user   editor ─ ['post:write', 'post:read']
                     user   ─ []（默认角色，空权限）
```

一个用户可持多个角色，**有效权限 = 各角色权限的并集**。

## 快速开始

```bash
# .env
AUTH_ENABLED=true
RBAC_ENABLED=true
# 可选：AUTH_STORE=sqlalchemy + SQLALCHEMY_URI（持久化用户与角色）
```

启动后内置角色自动就绪（幂等）：

- `admin`（`RBAC_ADMIN_ROLE`，默认 admin）：权限 `['*']`，覆盖一切
- `user`（`RBAC_DEFAULT_ROLE`，默认 user）：空权限，新用户注册时自动授予

**引导（bootstrap）**：启用 RBAC 后**第一个注册的用户自动成为 admin**——否则
没有人能执行角色管理（管理接口要求 `rbac:manage` 权限，默认只有 admin 覆盖）。
该窗口只在"角色分配为零"时存在；之后注册的用户一律获得默认角色。

约束与边界：

- `RBAC_DEFAULT_ROLE` 与 `RBAC_ADMIN_ROLE` **不能配置为同一角色名**（否则每个
  新用户注册都直接获得 admin 的 `*` 权限）——启动期校验，同名直接失败。
- "零分配判定 → 授予"在存储层原子完成：memory 存储全程持锁，并发注册只有一个
  能成为 admin；sqlalchemy 存储单事务收窄窗口，但**跨进程**的并发注册理论上
  仍可能同时看到零分配（彻底串行化需要行锁/咨询锁，脚手架不做；窗口极小且
  只影响启用后的首个注册窗口）。
- **memory 存储重启即失**：重启后角色分配清零，下一个注册用户会**再次**被
  bootstrap 为 admin。生产环境请用 `AUTH_STORE=sqlalchemy`（见下文"存储"）。

## 保护接口

```python
from flask_server.component.rbac import require_perm, require_roles

# 按权限保护（推荐）：解耦"谁能做什么"与具体接口
@blp.route('/reports')
class ReportListView(MethodView):
    @require_perm('report:read')          # 未登录 401（4002）；缺权限 403（4005）+ 审计
    def get(self): ...

# 按角色保护：少数强角色边界（如后台总览）
@require_roles('admin')                  # 持有任一指定角色即放行
```

权限串约定：`resource:action`（如 `user:manage`、`report:read`）。通配：

| 授予 | 匹配 | 不匹配 |
|---|---|---|
| `*` | 一切 | — |
| `user:*` | `user:read` / `user:write` | `user`（无 action 的裸资源）/ `post:read` |
| `user:read` | 仅 `user:read` | 其它 |

权限被拒绝时自动记审计事件 `authz.check`（result=denied，含 resource=所需权限），
便于事后排查"谁想访问什么被拒了"。

完整示例见 `examples/controller/rbac_demo_controller.py`。

## 角色管理接口

全部端点要求权限 `rbac:manage`（默认只有 admin 持有；也可把该权限授予自定义角色
实现委托管理）。`AUTH_ENABLED=true` 时全局拦截器先要求有效 token。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/rbac/roles` | 角色列表：`{名: {permissions, is_builtin}}` |
| POST | `/api/v1/rbac/roles` | 创建/更新自定义角色 `{"name", "permissions": [...]}` |
| DELETE | `/api/v1/rbac/roles/<name>` | 删除自定义角色（连同用户关联；内置角色拒绝删除） |
| GET | `/api/v1/rbac/users/<uid>/roles` | 用户的角色列表（用户不存在 → 400） |
| PUT | `/api/v1/rbac/users/<uid>/roles` | **整体替换**用户角色（`{"roles": [...]}`，空列表=清空） |
| GET | `/api/v1/rbac/users/<uid>/permissions` | 用户有效权限（排障用；用户不存在 → 400） |

用户维度的端点会先校验 uid 在用户存储中存在（400 code 1001）——防止给不存在
的用户创建悬挂的角色关联（关联表无外键约束，悬挂记录不会被级联清理）。

```bash
# 典型流程：建角色 → 授予用户
curl -X POST http://127.0.0.1:5000/api/v1/rbac/roles \
     -H 'X-AUTH-TOKEN: <admin-token>' -H 'Content-Type: application/json' \
     -d '{"name": "operator", "permissions": ["report:write"]}'

curl -X PUT http://127.0.0.1:5000/api/v1/rbac/users/<uid>/roles \
     -H 'X-AUTH-TOKEN: <admin-token>' -H 'Content-Type: application/json' \
     -d '{"roles": ["operator", "user"]}'
```

内置角色（admin / 默认角色）不可经接口覆盖或删除——防止误操作把 `*` 改没后
无人能再管理。确需调整直接改库（sqlalchemy 存储）或改 `RBAC_ADMIN_ROLE` 配置。

## 存储

RBAC 存储后端**跟随 `AUTH_STORE`**：

| AUTH_STORE | 角色/关联存储 | 特点 |
|---|---|---|
| `memory`（默认） | 进程内 dict | 零配置可跑；**重启即失**（用户存储同样重启即失，两者生命周期一致） |
| `sqlalchemy` | `rbac_role` / `rbac_user_role` 表 | 需配置 `SQLALCHEMY_URI` 并迁移建表 |

```bash
# sqlalchemy 存储的建表流程（与 user 表同批迁移）
flask db migrate -m "create rbac tables"
flask db upgrade
```

多 worker/多副本部署必须用 `sqlalchemy` 存储：memory 存储是进程内的，
A 实例授予的角色在 B 实例不存在（启动自检会对这种组合告警）。
注意 memory 存储**重启即失**：重启后角色分配清零，下一个注册用户会再次被
bootstrap 为 admin（sqlalchemy 存储无此问题）。

## 降级语义（RBAC_ENABLED=false）

RBAC 关闭时 `@require_perm` / `@require_roles` 退化为"仅校验登录"，因此
`/api/v1/rbac/*` 管理接口与 `/api/v1/audit/logs` 对**任何已登录用户**开放
（角色变更此时没有实际强制力，但会留下审计痕迹）。需要严格授权时请开启
`RBAC_ENABLED=true`，并把 `audit:read` / `rbac:manage` 只授予可信角色。

## 编程接口

```python
from flask_server.component.rbac import RBACService

RBACService.register_role('editor', ['post:write'])     # (created, error)
RBACService.assign_role(uid, 'editor')                  # 角色不存在抛 ValueError
RBACService.unassign_role(uid, 'editor')
RBACService.replace_roles(uid, ['editor', 'user'])      # 整体替换
RBACService.roles_of(uid)                               # ['editor', 'user']
RBACService.permissions_of(uid)                         # 权限并集（set）
RBACService.has_permission(uid, 'post:write')           # 含通配匹配
```

## 设计取舍

- **权限检查在视图层（装饰器）而非全局拦截器**：与 `login_required` 同风格，
  保护粒度由接口作者显式声明；未加装饰器的接口只受全局认证保护（现状不变）。
- **每次检查查存储**：sqlalchemy 存储下每次权限判定 1-2 次查询（与认证按 token
  查用户同量级）。高频接口需要缓存时自行在 service 层加短 TTL 缓存。
- **无权限继承/层级**：模板项目保持模型简单；需要时可在角色权限里用通配串模拟。
- **审计联动**：角色创建/更新/删除/授予/撤销/替换均记审计事件（见 [audit.md](audit.md)）。