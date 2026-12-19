# 密钥管理（Secrets Management）

> 本文覆盖：项目用到哪些密钥/凭据、如何生成、如何存放与注入、如何轮换。
> 轮换的操作步骤（含 ARMv7 专有部分）见 [SECURITY.md](../SECURITY.md#轮换凭据)；
> 本文与其配合使用。

## 1. 密钥清单

| 密钥 | 用途 | 读取位置 | 泄露后果 |
|---|---|---|---|
| `SECRET_KEY` | Flask 会话签名等框架用途 | `.env` / 环境变量 → `config.py` | 可伪造会话/签名数据 |
| `MYSQL_PASSWORD` | 应用账号（compose 的 `app` 用户） | `SQLALCHEMY_URI` 插值 | 业务库数据泄露/篡改 |
| `MYSQL_ROOT_PASSWORD` | MySQL root（仅管理/备份用） | compose 必填项 | 数据库完全失控 |
| `REDIS_PASSWORD` | Redis 认证（为空则无认证） | `REDIS_URL` 插值 | 缓存/会话/限流数据被读写 |
| `GRAFANA_ADMIN_PASSWORD` | 监控栈 Grafana 管理员 | `docker-compose.monitoring.yml` | 监控数据/配置被改 |

> 注意：本项目的**认证 token 是随机串存缓存**（`component/auth.py`，`RandomGenerator.secrets_token`），
> 不是 JWT——与 `SECRET_KEY` 无关。轮换 `SECRET_KEY` 不会把已登录用户踢下线（Flask 签名的
> 会话 cookie 会失效，但认证体系独立）。

## 2. 生成

```bash
# 全部密钥的 .env 片段（SECRET_KEY + MySQL/Redis 口令）
python scripts/gen_secrets.py

# 只要 SECRET_KEY
python scripts/gen_secrets.py --secret-key-only

# 直接写入文件（权限 0600；已存在需 --force）
python scripts/gen_secrets.py --out .env.production
```

生成器用 `secrets.token_urlsafe`（字符集 `A-Z a-z 0-9 - _`），**不含** shell 与 docker compose
`${VAR}` 插值的特殊字符（`$` `` ` `` `"` `'` 空格等），可安全用于 `.env` 与 compose 变量。
替代方案：`openssl rand -hex 32`（SECRET_KEY）、`openssl rand -base64 24`（口令，注意 base64
的 `+/=` 在 shell 里需引号包裹——生成器已替你规避）。

## 3. 存放与注入

按优先级（从轻到重）：

1. **`.env` 文件**（脚手架默认方式）：项目根 `.env`，`chmod 600 .env`。已被 `.gitignore`
   覆盖（`.env` 与 `*.env`，如 `production.env`），`.dockerignore` 也排除了它——不会进镜像。
   ⚠️ 注意命名：`.env.production` 这种**不以 `.env` 结尾**的文件名不在 `*.env` 通配内，
   用其它命名（`prod.secrets` 等）时请自行补 ignore 条目。
2. **`docker compose --env-file`**：`docker compose --env-file /etc/pyflask/.env.prod -f docker-compose.prod.yml up -d`，
   env 文件放在仓库外（如 `/etc/`，root 600）。
3. **Docker secrets / K8s Secrets**：compose `secrets:` 挂载为文件、应用内读文件路径；
   K8s 用 Secret + envFrom。适合有编排平台的环境。
4. **密钥管理系统**（Vault / 云 KMS+Secrets Manager）：CI/CD 在部署时注入。脚手架不内置
   客户端，按平台文档接入即可。

CI/CD 场景：GitHub Actions 用仓库 Secrets（`Settings → Secrets and variables → Actions`），
workflow 里以 `${{ secrets.X }}` 注入；**不要**把值写进 workflow 明文或日志。

## 4. 轮换

步骤见 [SECURITY.md](../SECURITY.md#轮换凭据)。要点与影响面：

| 密钥 | 轮换动作 | 影响 |
|---|---|---|
| `SECRET_KEY` | 改 `.env` → 重启应用 | Flask 签名会话失效（需重新建立）；**认证 token 不受影响** |
| `MYSQL_PASSWORD` | MySQL 里 `ALTER USER 'app'@'%' IDENTIFIED BY '新密码';` → 改 `.env` → 重启 app/worker | 切换瞬间旧连接失效（连接池会重连，`DB_POOL_PRE_PING` 兜底） |
| `MYSQL_ROOT_PASSWORD` | `ALTER USER 'root'@'localhost'/'root'@'%' ...` → 更新 compose env | 仅管理操作受影响 |
| `REDIS_PASSWORD` | Redis `CONFIG SET requirepass`（或配置文件）→ 更新 `REDIS_URL` → 重启 | 旧连接断开；客户端重连即恢复 |
| `GRAFANA_ADMIN_PASSWORD` | Grafana UI 改密 或 `GF_SECURITY_ADMIN_PASSWORD` 后重建容器 | 仅监控 UI 登录 |

多实例部署：所有实例的 `.env` 必须同步更新后再统一重启（滚动重启时新旧密钥并存窗口内，
`SECRET_KEY` 不一致会导致跨实例签名校验失败——认证 token 走缓存不受此影响）。

## 5. 常见错误

- **用模板默认 `SECRET_KEY` 上生产**：非 development 环境启动会告警（banner + 日志），
  prod compose 直接 `:?` 必填拦截。看到告警必须处理。
- **口令含特殊字符**：`$` 会被 compose 当变量插值吃掉、反引号/引号破坏 shell——
  用 `scripts/gen_secrets.py` 生成即可规避；已有口令含特殊字符时，compose 里改用
  secrets 文件或转义。
- **`.env` 权限过宽**：`chmod 600 .env`（644 时同机其他用户可读）。
- **把密钥写进代码/文档/提交历史**：一旦提交进 git，即使后续删除，历史里仍可找回——
  必须按泄露处理（轮换全部相关密钥，见 SECURITY.md）。
- **Redis 无认证跑生产**：`REDIS_PASSWORD` 为空时 redis-server 不开认证；compose 网络内
  虽不暴露宿主端口（prod），但同网络任意容器可直连。生产建议始终设置。
