# API Key 认证（机器对机器凭据）

与用户 Token 并行的**第二条认证路径**：长随机字符串凭据，供设备/服务/脚本调用
API——无登录流程、无过期焦虑（也可设过期）、可独立撤销。`API_KEYS_ENABLED=true`
启用（默认关闭）。

```
用户 Token（X-AUTH-TOKEN）  ← 人/前端会话，有登录/刷新/登出流程
API Key （X-API-KEY）       ← 设备/服务，创建即用、随时撤销
```

## 快速开始

```bash
# .env
AUTH_ENABLED=true        # API Key 的全局门挂在认证拦截器上（建议开启）
API_KEYS_ENABLED=true
```

```bash
# 1. 用管理员账号创建 Key（明文只在本次响应出现，务必保存）
curl -X POST http://127.0.0.1:5000/api/v1/api-keys \
     -H 'X-AUTH-TOKEN: <admin-token>' -H 'Content-Type: application/json' \
     -d '{"name": "edge-gateway-01", "scopes": ["sensor:write", "sensor:read"]}'
# → {"key_id": 1, "name": "edge-gateway-01", "key": "fsk_xxxx...", ...}

# 2. 设备侧用 Key 调 API（替代 X-AUTH-TOKEN）
curl http://127.0.0.1:5000/api/v1/some-endpoint -H 'X-API-KEY: fsk_xxxx...'
```

Key 格式：`fsk_` + 32 字节随机串。**存储只落 SHA-256 哈希**（与"密码不落明文"
同策略）——丢失只能撤销重建，无法找回。

## 认证语义

- **全局门**（`AUTH_ENABLED=true` 时）：拦截器对 `/api/` 未豁免路径识别
  `X-API-KEY` 头——有效 Key 视为已认证（`request.info['auth_via']='api_key'`
  + `api_key_scopes`），**替代** Token；无效 Key **回退** Token 校验（"旧 Key 头
  + 有效 Token"并存的客户端不被误伤），无效 Key 本身记审计（探测可见）。
- **`AUTH_ENABLED=false` 时**：服务整体开放，Key 无意义（但 `@require_api_key`
  装饰器仍独立工作——它不依赖拦截器）。
- **撤销/过期立即生效**：`verify` 对 已撤销/已过期/未知 一律拒绝（不区分原因，
  避免向探测方泄露"该 Key 曾存在"）。

## 接口保护

```python
from flask_server.component.api_key import require_api_key
from flask_server.component.rbac import require_perm

@blp.route('/devices/<string:device_id>/telemetry')
class TelemetryView(MethodView):
    # 只接受 API Key（机器接口推荐）：按 Key 的 scopes 判定，用户 Token 不放行
    @require_api_key('sensor:write')
    def post(self, device_id): ...

@blp.route('/reports')
class ReportView(MethodView):
    # 双通道：用户走 RBAC 权限，Key 走 scopes（RBAC 开启时）；
    # RBAC 关闭时退化为"仅认证"（有效 Key 或有效 Token 均放行）
    @require_perm('report:read')
    def get(self): ...
```

| 装饰器 | 用户 Token | API Key | RBAC 关闭时 |
|---|---|---|---|
| `@require_api_key(*scopes)` | 401（不接受） | scopes 判定（403 缺权限） | 照常生效（不依赖 RBAC） |
| `@require_perm(perm)` | RBAC 权限判定 | scopes 判定（RBAC 开启时） | 退化为仅认证 |
| `@require_roles(*roles)` | 角色判定 | 403（Key 持 scopes 非角色） | 退化为仅认证 |

**scopes 语法与 RBAC 权限完全一致**：`resource:action`，通配支持 `*` 与
`前缀:*`（如 `sensor:*`）；匹配逻辑复用 `rbac.permission_matches`。

## 管理接口

全部端点要求权限 `api-key:manage`（内置 admin 的 `*` 覆盖；也可授予自定义角色
实现委托管理）。`RBAC_ENABLED=false` 时退化为仅校验登录。

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/v1/api-keys` | 创建：`{"name", "scopes": [...], "expires_days": 90}`；**明文仅本次响应返回** |
| GET | `/api/v1/api-keys` | 列表（无明文；含已撤销/过期的完整状态） |
| DELETE | `/api/v1/api-keys/<key_id>` | 撤销（幂等：已撤销/不存在 → 400） |

名称约束：1-64 字符、不含空白、唯一。`expires_days` 1-3650（不传 = 永不过期）。
`created_by` 自动记录创建者（用户名或 Key 名）。

## MQTT 对接

设备经 MQTT 接入时，用同一套 Key 认证连接（CONNECT 的 **password 字段 = Key 明文**，
username 不参与认证、仅作日志标识）：

```bash
# .env
API_KEYS_ENABLED=true
MQTT_AUTH=api_key        # 自动接线 mqtt_server.on_authenticate
```

或手动接线（需要自定义逻辑时）：

```python
from flask_server.component.api_key import mqtt_authenticator
from flask_server.module import mqtt_server

mqtt_server.on_authenticate(mqtt_authenticator)
```

认证语义：Key 有效 → 放行；无效/撤销/过期 → 拒绝（CONNACK 拒绝码）；存储异常
**fail-closed**（拒绝）。主题级权限：`on_message` 处理器里可按 Key 的 scopes
进一步过滤（见 `docs/mqtt-server.md`）。

## 存储

跟随 `AUTH_STORE`（与 RBAC 同模式）：

| AUTH_STORE | 存储 | 特点 |
|---|---|---|
| `memory`（默认） | 进程内 dict | 零配置可跑；**重启即失**（Key 全部作废，需重新分发） |
| `sqlalchemy` | `api_key` 表 | 需配置 `SQLALCHEMY_URI` 并迁移建表 |

```bash
# sqlalchemy 存储的建表流程（与 user/rbac/audit 表同批迁移）
flask db migrate -m "create api_key table"
flask db upgrade
```

## 审计事件

| action | 触发点 | result |
|---|---|---|
| `apikey.created` / `apikey.revoked` | 管理接口创建/撤销 | success |
| `apikey.verify` | 无效 Key 被使用（探测行为） | failure |
| `authz.check` | Key 缺 scope 被拒（`@require_api_key`/`@require_perm`） | denied |
| `mqtt.connect` | MQTT 连接认证结果 | success / failure |

## 设计取舍

- **哈希存储而非明文**：库被拖走不等于 Key 被拖走；代价是丢失不可找回
  （与密码策略一致，设备凭据应走"撤销重建"流程）。
- **无效 Key 回退 Token 而非直接 401**：兼容"换凭据过程中新旧头并存"的客户端；
  安全性不受影响（无效 Key 本身不授予任何权限，且记审计）。
- **`@require_api_key` 不依赖全局拦截器**：机器接口在 `AUTH_ENABLED=false` 的
  服务里也能单独要求 Key 认证（装饰器自校验头）。
- **管理接口用用户 Token 而非 Key**：Key 的 scopes 可以包含 `api-key:manage`
  从而用 Key 管理 Key（自举），但默认推荐 admin 用户管理——撤销链路的权限
  收敛到人类管理员。
