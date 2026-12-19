# 持久化审计日志

记录安全相关事件：登录成功/失败/锁定、登出（单设备/全设备）、注册、改密、
令牌刷新与重用检测、RBAC 角色变更、越权拒绝。默认开启（`AUDIT_ENABLED=true`），
**审计写入失败绝不破坏业务主流程**——DB 异常记 ERROR 日志后吞掉，请求照常返回。

## 存储后端（自动选择，无需配置）

| 条件 | 后端 | 说明 |
|---|---|---|
| 配置了 `SQLALCHEMY_URI` | `audit_log` 表 | 可查询/可导出；保留策略生效 |
| 未配置数据库 | 结构化日志行 | `[AUDIT]` 前缀，可被日志采集链路（ELK/Loki 等）收集；success 记 INFO、其余记 WARN |

```bash
# 落库流程（与 user/rbac 表同批迁移）
flask db migrate -m "create audit_log table"
flask db upgrade
```

⚠️ **配了 `SQLALCHEMY_URI` 但忘跑迁移建 `audit_log` 表**：审计写入每条都失败，
每个认证事件记一条 ERROR traceback（业务不受影响——审计是"尽力记录"），
日志会非常吵。上线前务必执行上面的迁移。

日志降级形态示例：

```
[AUDIT] action=auth.login result=failure uid=u1 username=alice ip=10.0.0.1 request_id=ab12...
```

## 动作枚举

| action | 触发点 | result |
|---|---|---|
| `auth.register` | 注册成功 | success |
| `auth.login` | 登录 | success / failure（密码错或用户不存在）/ denied（锁定） |
| `auth.token_refresh` | refresh 换发 | success / denied（重用检测判定泄露） |
| `auth.logout` / `auth.logout_all` | 登出 | success |
| `auth.password_change` | 改密 | success / failure（旧密码错） |
| `rbac.role_created` / `rbac.role_updated` / `rbac.role_deleted` | 角色管理 | success |
| `rbac.role_assigned` / `rbac.role_revoked` / `rbac.roles_replaced` | 用户角色变更 | success |
| `authz.check` | 权限拒绝（`@require_perm`/`@require_roles` 拦截） | denied |

业务代码可直接记录自定义事件：

```python
from flask_server.component.audit import AuditService

AuditService.record('order.export', uid=uid, username=username,
                    resource='orders:2026-12', detail={'rows': 1200})
```

`detail` 传 dict 自动序列化为 JSON（勿放敏感数据——审计记录可能进入日志采集链路）；
`ip` / `request_id` 在请求上下文中自动填充（ip 遵循可信代理 XFF 规则）。

## 查询接口

`GET /api/v1/audit/logs`——需要权限 `audit:read`（默认只有 admin 的 `*` 覆盖；
RBAC 关闭时退化为仅校验登录）。

| 参数 | 说明 |
|---|---|
| `page` / `per_page` | 分页（响应与分页工具同形：`{items, page, per_page, total, pages}`） |
| `action` | 按动作过滤（精确匹配） |
| `username` | 按用户名过滤（精确匹配） |
| `result` | success / failure / denied / error |
| `start_time` / `end_time` | ISO 8601 时间范围（如 `2026-12-01T00:00:00`）；支持 `Z`/`+08:00` 时区后缀，带时区的值自动转为服务器本地时间比较 |

> 查询串里带时区偏移时 `+` 必须写成 `%2B`（如 `end_time=2027-01-01T00:00:00%2B08:00`）——
> HTTP 表单编码会把裸 `+` 解码为空格（标准行为）。`Z` 后缀无此问题。

```bash
# 最近的登录失败
curl 'http://127.0.0.1:5000/api/v1/audit/logs?action=auth.login&result=failure&per_page=50' \
     -H 'X-AUTH-TOKEN: <admin-token>'
```

未配置数据库时返回 503（code 5030）+ 明确原因——审计事件本身没有丢（在日志里），
只是查询不可用。

## 保留策略

`AUDIT_RETENTION_DAYS`（默认 90 天，`0` = 永不过期）：过期记录在**写入时惰性清理**
（节流：最多每小时执行一次 DELETE），不需要调度器也无需运维干预。清理失败只记日志。

## 设计取舍

- **尽力记录而非事务成员**：审计写失败不阻断业务。需要"审计失败即阻断"的强合规
  场景，请在业务层自行检查（不推荐——审计通道故障不应放大为业务故障）。
- **不记录请求体/响应体**：只记安全语义字段；业务数据审计属于另一套机制。
- **result 级别驱动日志告警**：降级后端用 WARN 记非成功事件，日志侧无需解析字段
  即可对 `result=failure/denied` 配告警。
- **多 worker 一致性**：审计记录写共享数据库（或各自落日志），无进程内状态问题；
  惰性清理的节流时间戳是进程内的，多 worker 下清理最多重复执行（DELETE 幂等，无害）。
