# 运维手册（Runbook）

按**部署方式**分节：waitress（`wsgi.py`）、gunicorn（`wsgi_gunicorn.py`）、Docker Compose、
ARMv7 离线包。先看"通用"一节，再跳到你的部署方式。

---

## 1. 通用

### 探针

| 端点 | 含义 | 失败时 |
|---|---|---|
| `GET /api/v1/healthz` | 存活（不查依赖） | 进程已死/端口不通 |
| `GET /api/v1/readyz` | 就绪（DB/Redis 连通性） | 返回 503 + `data` 里的 `db`/`redis` 状态 |
| `GET /api/v1/health` | 详细状态（短 TTL 缓存） | 仅用于人工排查 |

`/metrics` 暴露 Prometheus 指标（`METRICS_ENABLED=true` 时）。探针与 `/metrics` 默认豁免限流。

### 日志在哪

| 配置 | 行为 |
|---|---|
| `LOG_FILE_PATH` 未设置/空 | **不写文件**；控制台输出由 `LOG_TO_CONSOLE` 与 `APP_ENV` 预设决定 |
| `LOG_FILE_PATH=/app/logs/server.log` | 写文件并按 `LOG_MAX_BYTES` 轮转（目录自动创建） |
| 文件与控制台都关闭 | `Logger.init` 兜底启用控制台并打一条 WARNING（不会静默丢 INFO） |

容器部署建议**不写文件**（`LOG_FILE_PATH=`），用 `docker logs` / 采集端收 stdout。
`LOG_FORMAT=json` 便于 ELK/Loki 解析，日志里带 `request_id`。

### 优雅关闭

| 入口 | 关闭行为 |
|---|---|
| `wsgi.py`（waitress） | SIGTERM → 停止 accept → 等在途 HTTP 请求（最多 15s）→ 停内嵌 worker → 停 TCP/UDP（等在途 handler，最多 5s）→ dispose DB/关闭 Redis → 退出码 0；serve loop 崩溃则退出码 1 |
| `wsgi_gunicorn.py` | gunicorn `graceful_timeout=15s`；worker 退出前由 gunicorn 回收；`child_exit` 清理多进程指标文件 |
| `scripts/worker.py` | SIGTERM → 不再取新任务 → 等在途任务（最多 15s，`stop_grace_period` 应更大）；**未注册任务时退出码 0**（避免重启循环），异常退出才是 1 |

> Docker/K8s 的 `stop_grace_period` / `terminationGracePeriodSeconds` 必须**大于**上面的窗口，
> 否则会先 SIGKILL，在途请求/任务被强杀。

### 凭据轮换

见 [SECURITY.md](../SECURITY.md#轮换凭据)。步骤里区分了通用路径与 ARMv7 专有路径。

---

## 2. waitress（`python wsgi.py`）

```bash
# 启动（前台）
APP_ENV=production SERVER_HOST=0.0.0.0 python wsgi.py

# systemd 示例
sudo systemctl restart pyflask        # 服务名以你的 unit 为准
journalctl -u pyflask -f
```

- 单进程多线程（`THREAD_NUM`）；**不要**在 waitress 后面再套多进程共享同一端口。
- WebSocket 不支持：`SOCKETIO_ENABLED=true` 时启动会告警，请改用 `server.py` 或 gunicorn+eventlet。
- 日志：默认控制台（systemd 捕获）；需要文件时设 `LOG_FILE_PATH`（单进程写文件安全）。

---

## 3. gunicorn（`python wsgi_gunicorn.py`）

```bash
WORKER_NUM=4 PROMETHEUS_MULTIPROC_DIR=/tmp/prometheus-multiproc python wsgi_gunicorn.py
kill -TERM <master_pid>      # 优雅退出
```

- **多 worker 时协议服务器不会启动**（`workers > 1` 直接跳过并告警）；需要 TCP/UDP 请
  `WORKER_NUM=1` 或把协议服务器拆成独立进程。
- 多 worker **必须**配 `PROMETHEUS_MULTIPROC_DIR`，否则 `/metrics` 只看到被刮到的那个 worker。
- 多 worker 写同一个 `LOG_FILE_PATH` 存在轮转竞态：建议 `LOG_FILE_PATH=` 用 stdout 采集。
- 多 worker 的 token/限流/会话共享需要 `REDIS_URL`；`AUTH_STORE=memory` 会导致各 worker 用户表不一致。

---

## 4. Docker Compose

```bash
# 开发
docker compose up -d --build
docker compose logs -f app

# 生产（需要 .env 里的 SECRET_KEY / MYSQL_ROOT_PASSWORD 等）
docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml --profile worker up -d --build   # 可选 worker
```

- **日志挂载**：prod compose 把 `./logs` 挂到 `/app/logs`，并设 `LOG_FILE_PATH=/app/logs/server.log`。
  不要挂载单个 `./server.log` 文件——宿主文件不存在时 Docker 会把它建成**目录**，导致应用
  文件日志初始化失败（会降级为控制台）。
- 健康检查用 `/api/v1/readyz`；依赖没起来时容器保持 unhealthy，`depends_on: service_healthy`
  会阻止 app 启动。
- 停止：`docker compose stop` 会先发 SIGTERM，`stop_grace_period` 已设为大于优雅关闭窗口。

---

## 5. ARMv7 离线包（`deployments/armv7`）

```bash
# 板端安装（校验 SHA256SUMS 后解包）
cd deployments/armv7 && ./install.sh --prefix /opt/pyflask

# 服务管理
/etc/init.d/pyflask restart
tail -f /var/log/pyflask.log
```

- 该包使用自己的 `config/env.example`（不完全等同根目录 `.env.example`）。
- 日志在 `/var/log/pyflask.log`（仅此部署方式）；其它部署方式默认不写文件。
- 卸载：`./uninstall.sh --prefix /opt/pyflask`。

---

## 6. 常见故障速查

| 现象 | 先查 |
|---|---|
| `readyz` 503 且 `db=error` | `SQLALCHEMY_URI`、网络、MySQL 健康；`DB_REFLECT_ON_START=false` 的大库更稳 |
| `readyz` 503 且 `redis=error` | `REDIS_URL`、密码、Redis AUTH；框架会降级内存（单实例可用） |
| 登录后另一台机器 401 | 多 worker 未配 `REDIS_URL`（token 只在签发 worker 内有效） |
| 429 且 `Retry-After` 很大 | 触发的是登录锁定（剩余秒数），不是限流；等锁定结束 |
| 任务长时间 `pending` | worker 是否在跑、`TASK_VISIBILITY_TIMEOUT` 是否小于任务耗时、consumer group 名是否一致 |
| 死信堆积 | `python scripts/task_replay.py --list`，确认 handler 幂等后 `--replay` |
| 容器启动即退出 | 看 `docker compose logs app`：`AUTH_STORE=sqlalchemy` 漏配 URI 会在启动期直接失败（fail-fast） |
| 静态页面 404 | `webui/` 是否挂载/存在；`/api/...` 前缀不会走 SPA 回退 |

---

## 7. 备份与恢复

工具：[scripts/backup.py](../scripts/backup.py) / [scripts/restore.py](../scripts/restore.py)
（含单测 `tests/test_backup.py` / `tests/test_restore.py`；设计说明见各文件头部 docstring）。

### 备份什么

| 数据 | 重要性 | 备份方式 |
|---|---|---|
| MySQL 业务库 | **核心**（丢了不可再生） | `backup.py mysql`（mysqldump 逻辑备份，InnoDB 一致性快照不锁表） |
| PostgreSQL 业务库 | **核心**（丢了不可再生） | `backup.py postgres`（pg_dump 纯 SQL + gzip，与 mysql 备份同形态） |
| Redis | 缓存/会话/认证 token/限流计数——丢了用户需重新登录；**任务队列是工作数据**（死信可重放，见 [任务队列](task-queue.md)） | `backup.py redis`（键值逻辑备份，含剩余 TTL；stream 类键默认跳过） |

`backup.py all` 按 `SQLALCHEMY_URI` 的方言自动选数据库引擎（`mysql+*` → mysqldump，
`postgresql+*` → pg_dump）+ Redis；`mysql`/`postgres` 子命令带方言守卫（拿错引擎
给出可操作的报错而非协议错误）。

需要 Redis **整实例** RDB 快照时（迁移实例/容灾演练）：

```bash
# Docker：触发 BGSAVE 后从卷里拷出 dump.rdb
docker compose exec redis sh -c 'redis-cli ${REDIS_PASSWORD:+-a "$REDIS_PASSWORD"} BGSAVE'
docker compose cp redis:/data/dump.rdb ./backups/redis_$(date +%Y%m%d-%H%M%S).rdb
```

### 定时备份（cron 示例）

```cron
# 每天 03:30 全量备份，保留 7 天（脚本自动清理过期文件）
30 3 * * * cd /srv/py_flask_server && .venv/bin/python scripts/backup.py all --retain 7 >> /var/log/pyflask-backup.log 2>&1
```

systemd timer 等价物（`pyflask-backup.service` + `.timer`，`OnCalendar=*-*-* 03:30:00`）。

### Docker 编排下备份（数据库客户端在容器内）

```bash
# 备份：--exec-prefix 让命令在 mysql 容器内执行；-e MYSQL_PWD 把宿主环境变量
# （脚本已设置）转发进容器——密码不出现在进程命令行里
python scripts/backup.py mysql --exec-prefix "docker compose exec -T -e MYSQL_PWD mysql"

# PostgreSQL 同理（PGPASSWORD 转发）：
python scripts/backup.py postgres --exec-prefix "docker compose exec -T -e PGPASSWORD postgres"

# 恢复演练（同服务器）：--rewrite-db 把 dump 里的库名重写为演练库，不碰生产库。
# dump 自带 CREATE DATABASE/USE 语句，所以同服务器演练必须重写库名；
# 跨服务器恢复才用 --target-uri（只换连接目标，库名仍是备份里的）。
python scripts/restore.py mysql backups/mysql_appdb_<ts>.sql.gz \
    --rewrite-db appdb:appdb_drill --yes \
    --exec-prefix "docker compose exec -T -e MYSQL_PWD mysql"

# PostgreSQL 演练更简单：pg_dump 纯 SQL 不带 CREATE DATABASE/USE，对象恢复到
# --target-uri 指向的库——直接指向演练库即可，无需 rewrite：
python scripts/restore.py postgres backups/postgres_appdb_<ts>.sql.gz \
    --target-uri "postgresql+psycopg://u:p@127.0.0.1:5432/appdb_drill" --yes \
    --exec-prefix "docker compose exec -T -e PGPASSWORD postgres"
```

### 恢复演练清单（建议每月一次）

1. 取最近一份备份，恢复到**演练库**：同服务器用 `--rewrite-db appdb:appdb_drill`，
   跨服务器用 `--target-uri`。不碰生产库。
   （PostgreSQL：直接 `--target-uri` 指向演练库，无需 rewrite；恢复是"追加式"
   执行——同名对象已存在时对应语句报错，演练前用空库或先 drop。）
2. 校验：`zcat 备份文件 | head -50` 看 SQL 头；演练库里抽查行数/关键键
   （Redis：`redis-cli DBSIZE`、抽查 TTL）。
3. 用演练库起一个应用实例（改 `.env` 后 `python server.py`），过一遍核心接口。
4. 记录演练结果；失败则检查备份脚本退出码与日志，排查后重备。

### 保留策略建议

每日备份保留 7 天 + 每周备份保留 4 周（`--retain` 按天数粗粒度控制；需要周备长期保留时，
把每周文件移到独立目录或用 cron 区分 retain 值）。备份文件含业务数据，存放目录权限
`chmod 700 backups/`，加密后异地存放（rsync/rclone + 加密）。
