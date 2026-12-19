# 监控与告警

> 一键可观测性栈：Prometheus（抓取/告警规则）+ Alertmanager（告警路由）+ Grafana（看板）。
> 应用侧已内置 `/metrics`（Prometheus 格式）与 `request_id` 全链路关联，本文档覆盖
> Docker 一键启动、指标目录、告警目录与自定义方法。

## 1. 指标目录

应用通过 [flask_server/component/metrics.py](../flask_server/component/metrics.py) 导出 7 个指标
（标签值全部来自固定集合，低基数；`METRICS_ENABLED=false` 或缺 prometheus-client 时 `/metrics` 返回 503）：

| 指标 | 类型 | 标签 | 含义 |
|---|---|---|---|
| `http_requests_total` | Counter | `method` `status` `route` | 请求总量（route 用路由规则而非实际路径，404 归入 `__unmatched__`） |
| `http_request_duration_seconds` | Histogram | `method` `route` | 请求延迟分布（bucket 0.005s–10s） |
| `http_rate_limited_total` | Counter | `scope`（`path`/`ip`） | 被限流拒绝的请求 |
| `auth_login_locked_total` | Counter | — | 因防爆破/锁定被拒绝的登录 |
| `task_processed_total` | Counter | `result` | worker 处理完成的任务 |
| `task_rejected_total` | Counter | `reason`（`unavailable`/`unregistered`/`max_retries`） | 入队即被拒绝/进死信的任务 |
| `scheduler_jobs_total` | Counter | `result`（`success`/`error`/`enqueued`/`misfire`/`busy`/`lock_held`） | 调度器触发结果（详见[定时任务](scheduler.md)第 5 节） |

> gunicorn 多进程部署必须设 `PROMETHEUS_MULTIPROC_DIR`（指向一个目录），否则 `/metrics`
> 只聚合单个 worker 的数据。见 [运维手册](operations-runbook.md) 第 3 节。

## 2. Docker 一键启动

监控栈以 compose **profile** 形式提供（[docker-compose.monitoring.yml](../docker-compose.monitoring.yml)），
已由 `docker-compose.yml` / `docker-compose.prod.yml` 通过 `include` 引入，与应用共享网络：

```bash
# 与应用一起启动（app 未在跑时会一并拉起；mysql/redis 按所属编排启动）
docker compose --profile monitoring up -d

# 只停监控栈（不影响应用）
docker compose stop prometheus alertmanager grafana
```

| 入口 | 地址（默认只绑定 127.0.0.1） | 说明 |
|---|---|---|
| Grafana | http://127.0.0.1:3000 | 默认 `admin` / `admin`，用 `GRAFANA_ADMIN_PASSWORD` 修改；**勿直接暴露公网** |
| Prometheus | http://127.0.0.1:9090 | Status→Targets 看抓取状态；Alerts 看告警规则 |
| Alertmanager | http://127.0.0.1:9093 | 告警路由（默认 null receiver，只记录不外发） |

相关环境变量（可选）：

| 变量 | 默认 | 作用 |
|---|---|---|
| `MONITORING_BIND` | `127.0.0.1` | 三个 UI 的宿主绑定地址 |
| `GRAFANA_ADMIN_PASSWORD` | `admin` | Grafana 管理员密码（生产必须改） |

验证抓取链路：Prometheus UI → Status → Targets，`flask-server` 目标应为 UP；
或 `curl 'http://127.0.0.1:9090/api/v1/query?query=up{job="flask-server"}'`。

## 3. 告警目录

规则文件：[monitoring/alerts.yml](../monitoring/alerts.yml)（挂载进 Prometheus，经
`rule_files` 加载）。严重度约定：`critical` 立即处理，`warning` 工作时间处理。
**阈值是脚手架建议值，上线前按业务量调整。**

| 告警 | 严重度 | 触发条件（摘要） |
|---|---|---|
| `FlaskAppDown` | critical | `up{job="flask-server"} == 0` 持续 1 分钟 |
| `HighHTTPErrorRate` | warning | 5xx 占比 > 5% 持续 5 分钟 |
| `HighP95Latency` | warning | P95 延迟 > 1s 持续 10 分钟 |
| `RateLimitRejectedSpike` | warning | 限流拒绝折算 > 30 次/分钟，持续 5 分钟 |
| `LoginLockoutSpike` | warning | 15 分钟登录锁定 > 10 次 |
| `TaskQueueUnavailable` | critical | 出现 `reason=unavailable` 的任务拒绝（Redis 队列不可用） |
| `TaskDeadLetterGrowing` | warning | 15 分钟死信增量 > 5 |

### 接真实通知渠道

默认 Alertmanager 路由到 `null` receiver（告警只在 Prometheus UI 可见）。生产环境编辑
[monitoring/alertmanager.yml](../monitoring/alertmanager.yml)：取消 webhook receiver 注释并填入
你的 on-call 网关/飞书/钉钉机器人地址，`docker compose restart alertmanager` 生效。
配置语法见 <https://prometheus.io/docs/alerting/latest/configuration/>。

## 4. Grafana 看板

[monitoring/grafana/dashboards/flask-server.json](../monitoring/grafana/dashboards/flask-server.json)
经 provisioning 自动导入（folder「Py Flask Server」，数据源 uid `prometheus` 已自动配好），
无需手工添加数据源。包含：请求速率 / 5xx 错误率 / P95 延迟 / 在线实例（概览 Stat）、
按状态码速率与延迟分位数、限流与登录锁定（安全）、任务处理/拒绝（任务队列）、
实例存活与长窗口 5xx 趋势（运行时）。

自定义：在 UI 里改（`allowUiUpdates: true`，改动存 Grafana 数据库），或复制 JSON 改
`uid`/`title` 后放进 `monitoring/grafana/dashboards/`（30 秒内自动刷新）。

## 5. 非 Docker 部署（systemd + 裸机 Prometheus）

1. 安装 Prometheus/Alertmanager/Grafana（发行版包或官方二进制）。
2. Prometheus 配置用 [monitoring/prometheus.yml](../monitoring/prometheus.yml)，把
   `targets: ['app:5000']` 改成应用实际地址（如 `127.0.0.1:5000`），
   `alertmanagers.targets` 改成 Alertmanager 实际地址。
3. 告警规则文件与 Grafana provisioning 同 Docker 布局（见上文路径）。
4. 应用侧无差别：只要 `METRICS_ENABLED=true`（默认）即可被抓取。

## 6. 扩展指标

在 [component/metrics.py](../flask_server/component/metrics.py) 的 `MetricsBundle` 里加
Counter/Histogram，并提供 `inc_*` 封装（埋点失败只影响观测、绝不影响业务返回——沿用
现有 `_inc` 的安全语义）。**标签值必须来自固定集合**（如枚举/状态码），禁止把用户输入、
请求路径、用户名放进标签（高基数会撑爆 Prometheus）。新指标记得同步：本文档的指标目录表、
dashboard JSON、alerts.yml（如需告警）。

## 7. 数据保留

Prometheus 默认保留 15 天 / 2GB（`--storage.tsdb.retention.*`，在
docker-compose.monitoring.yml 的 command 里改）。Grafana 数据在 `grafana_data` 卷；
重建监控栈不丢看板（provisioning 文件是源头）。
