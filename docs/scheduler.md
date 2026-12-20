# 定时任务

按固定时间表触发任务：每天凌晨 3 点出报表、每 30 秒上报心跳、每周一 9 点同步数据……

框架内置一个**cron / 固定间隔**的调度器，与任务队列是**触发层 + 执行层**的关系：

| | 任务队列（[task-queue.md](task-queue.md)） | 调度器（本文） |
|---|---|---|
| 解决什么 | "稍后异步执行一次" | "按时间表执行" |
| 触发方式 | 业务代码 `enqueue_task()` | 到点自动触发 |
| 执行 | worker 消费（重试/死信/状态） | 入队交 worker，或调度器进程内直接执行 |

> 调度器**不替代**任务队列：queue 模式下定时任务入队后仍由 worker 执行，
> 重试/死信/状态查询全部复用任务队列机制；没有 worker 在跑时任务会在队列里等待。

---

## 1. 三步接入

### ① 定义定时任务（`flask_server/task/` 下建文件即生效）

```python
# flask_server/task/report.py
from flask_server.module.scheduler import scheduled

@scheduled('daily_report', cron='0 3 * * *')     # 每天凌晨 3 点（服务器本地时区）
def daily_report():
    # handler 是**无参**函数；queue 模式下运行在 worker 的 app 上下文内，
    # direct 模式下运行在调度器进程内（独立部署时同样有 app 上下文）
    ...

@scheduled('cache_warmup', every=300)            # 每 5 分钟
def cache_warmup():
    ...

# 跨时区部署：cron 按指定 IANA 时区求值（与服务器时区无关）
@scheduled('us_report', cron='0 9 * * *', tz='America/New_York')
def us_report():
    ...
```

约定：

- `cron` 与 `every`（秒）**二选一**，声明处即校验（非法 cron / `every <= 0` 直接报错，
  不会静默等到运行期）
- `tz`（IANA 时区名，如 `'Asia/Shanghai'`）**仅对 cron 有效**：指定后按该时区墙钟
  求值；未知时区在声明处 fail-fast。interval 计划相对启动时刻计时，传 `tz` 会报错
- `@scheduled` 与 `@task` 共用同一套自动发现：文件放在 `flask_server/task/` 下即可，
  worker 与调度器启动时都会导入
- 函数同时注册进**任务注册表**：queue 模式下 worker 按名字解析执行
  （`max_retries` 参数透传给任务队列）
- handler 应为**无参**函数（调度触发不带参数）

### ② 运行调度器

```bash
# 独立进程（生产推荐：可独立扩容/重启，不与 Web 线程争资源）
python scripts/scheduler.py

# 查看已注册的调度计划（不启动）
python scripts/scheduler.py --list

# 开发便利：内嵌 Web 进程（单进程开发/测试）
SCHEDULER_EMBEDDED=true python server.py
```

### ③ 观察运行

- **日志**：每次触发/执行/跳过都有 INFO/WARN 日志（含任务名与触发时刻）
- **状态快照**：`Scheduler.status()`（或 `get_scheduler().status()`）返回每个计划的
  下次触发时间、上次结果、运行次数等
- **指标**：Prometheus `scheduler_jobs_total{result}`（见第 5 节）

---

## 2. 执行模式

`SCHEDULER_EXECUTION`（默认 `auto`）：

| 模式 | 何时生效 | 行为 | 失败重试/死信 |
|---|---|---|---|
| `queue` | 显式指定，或 `auto` 且配置了 `REDIS_URL` | 到点**入队任务队列**，由 worker 执行 | ✅ 复用任务队列（指数退避重试、死信、状态查询、`scripts/task_replay.py` 重放） |
| `direct` | 显式指定，或 `auto` 且未配置 `REDIS_URL` | 到点**在调度器进程内直接执行**（每次触发一个线程） | ❌ 无重试：失败只记日志与错误状态 |
| `auto` | 默认 | 按有无 `REDIS_URL` 自动选择上述两者 | — |

要点：

- **显式 `queue` 但未配置 `REDIS_URL` → 启动失败**（fail-fast）：queue 模式依赖 Redis
  入队，静默降级 direct 会让"有重试/死信保障"的预期落空
- direct 模式的任务**不经过队列**：没有重试/死信/状态查询（`get_task_status` 查不到），
  适合幂等、失败可容忍的轻量任务（缓存预热、心跳上报）；需要可靠性就配置 `REDIS_URL` 走 queue
- queue 模式需要 worker 在跑（`python scripts/worker.py`）：调度器只负责入队，
  worker 不在时任务在队列里等待，不会丢
- 内嵌模式（`SCHEDULER_EMBEDDED=true`）的调度器问题**不会拖垮 Web 进程**：
  启动失败会降级为"不启动并告警"，与内嵌 worker 的策略一致

---

## 3. cron 表达式参考

五段：**分 时 日 月 周**，缺省按**服务器本地时区**求值（与 crontab 一致）；
`@scheduled(..., tz='Asia/Shanghai')` 指定 IANA 时区后按该时区的墙钟时间求值
（DST 由 zoneinfo 规则处理：春季跳过的时刻不触发，秋季重复的时刻取第一次出现）。

| 语法 | 含义 | 示例 |
|---|---|---|
| `*` | 全部取值 | `* * * * *` 每分钟 |
| `N` | 单个值 | `0 3 * * *` 每天 03:00 |
| `A-B` | 范围（闭区间） | `0 9-17 * * *` 9 点到 17 点整点 |
| `*/N` | 全部取值按步长 | `*/15 * * * *` 每 15 分钟 |
| `A-B/N` | 范围按步长 | `*/20 9-17 * * *` 9-17 点内每 20 分钟 |
| `N/M` | 从 N 到字段上限按步长 | `5/10 * * * *` 每小时的 5,15,25,35,45,55 分 |
| `A,B,...` | 列表（每项可为上述形式） | `0 6,18 * * *` 每天 6 点与 18 点 |

别名（大小写不敏感）：`@yearly` / `@annually`（每年 1 月 1 日 00:00）、
`@monthly`（每月 1 日 00:00）、`@weekly`（每周日 00:00）、`@daily` / `@midnight`（每天 00:00）、
`@hourly`（每小时整点）。

特殊规则：

- **周字段**取值 0-7，`0` 与 `7` 都表示周日
- **日 + 周同时被限制**时遵循 crontab 的经典 **OR 语义**：命中任一即触发
  （`0 0 13 * 5` = 每月 13 号**或**每周五 00:00）；其中一段为 `*` 时另一段必须命中
- **不可满足的表达式**（如 `0 0 30 2 *`，2 月 30 日）在**声明处直接报错**，
  不会静默等到运行期发现永不触发
- 不支持秒级粒度与月份/星期英文缩写；更复杂的调度需求（一次性任务、
  作业存储等）可自行集成 APScheduler（参考 [examples/scheduler_demo.py](../examples/scheduler_demo.py)）

---

## 4. 语义与保证

| 项 | 说明 |
|---|---|
| 触发锁（多实例去重） | 配置 `REDIS_URL` 时，每次触发先抢 Redis 锁（`SET NX`，键含**触发时刻**：`scheduler:lock:{任务名}:{触发unix秒}`），同一触发至多被一个实例处理；锁 TTL = 触发周期 + 宽限期，自然过期无需释放 |
| 未配置 Redis 时 | **没有分布式锁**：只应运行**一个**调度器实例，多实例会重复触发（banner 自检会对"内嵌 + 多 worker + 无 Redis"告警） |
| 锁后端故障 | **尽力去重**：Redis 不可达时告警并放行（宁可极端情况下多触发一次，也不让调度整体停摆）；queue 模式下入队本身会失败并记 error |
| 错过触发（misfire） | 调度器停机期间错过的触发：`SCHEDULER_MISFIRE_GRACE`（默认 60s）宽限期内恢复后**补执行一次**，超过则**跳过**（不追赶——避免长时间停机后重启造成"触发风暴"） |
| 在途保护（direct） | 任务慢于调度间隔时，上一次触发未结束则**跳过本次**（记 `busy`），不堆积线程、不并发重入 |
| queue 模式执行语义 | 与任务队列一致：**at-least-once**，handler 必须幂等（崩溃恢复/锁过期重放可能重复触发） |
| 发现时机 | 调度计划在调度器**启动时**一次性发现（`flask_server/task/` 的 `@scheduled` 声明）；运行期新增文件需重启调度器 |
| 无计划时 | 调度器不启动循环、`scripts/scheduler.py` 以**退出码 0** 结束（"没有活可干"不是故障，避免容器重启循环——与 worker 同约定） |

---

## 5. 可观测性

**指标**：`scheduler_jobs_total{result}`（`METRICS_ENABLED=true` 默认开），
`result` 为固定低基数标签：

| result | 含义 |
|---|---|
| `success` | direct 模式执行成功 |
| `error` | direct 模式执行失败 / queue 模式入队失败 |
| `enqueued` | queue 模式入队成功（实际执行结果看任务队列的 `task_processed_total`） |
| `misfire` | 错过触发超过宽限期，跳过 |
| `busy` | 上一次触发仍在执行，跳过本次 |
| `lock_held` | 触发锁被其它实例持有，跳过本次 |

**状态快照**（`get_scheduler().status()`）：

```python
{
    'running': True,
    'mode': 'queue',          # 解析后的执行模式
    'lock': 'redis',          # 触发锁后端（None = 无锁）
    'fired': 12,              # 实际派发次数
    'jobs': {
        'daily_report': {
            'schedule': 'cron "0 3 * * *"',
            'next_fire': '2026-12-20 03:00:00',
            'last_fire': '2026-12-19 03:00:00',
            'last_result': 'enqueued',
            'last_error': None,
            'last_task_id': '1734567890123-ab12cd34ef56',
            'last_duration': None,      # direct 模式：上次执行耗时（秒）
            'runs': 5,
            'running': False,
        },
    },
}
```

**HTTP 视图**：`GET /api/v1/ops/scheduler` 返回同一份快照（`AUTH_ENABLED=true` 时需要
有效 token；响应格式见 [API 约定](api-conventions.md)）。本进程未运行调度器
（独立部署 `scripts/scheduler.py`）时返回 `running=false` + 已注册计划清单
（`registered`）+ 说明，而不是报错。

---

## 6. 配置

| 变量 | 默认 | 说明 |
|---|---|---|
| `SCHEDULER_EMBEDDED` | `false` | 是否在 Web 进程内嵌调度器（开发便利；生产用 `scripts/scheduler.py`） |
| `SCHEDULER_EXECUTION` | `auto` | `auto`（有 `REDIS_URL` 走 `queue`，否则 `direct`）/ `queue` / `direct`；`queue` 未配 `REDIS_URL` 时启动失败 |
| `SCHEDULER_MISFIRE_GRACE` | `60` | 错过触发的宽限期（秒，须 > 0）：宽限期内补执行一次，超过则跳过 |

---

## 7. 部署注意

- **与 Web 进程分开**：未开 `SCHEDULER_EMBEDDED` 时 Web 进程不触发调度；
  gunicorn 多 worker 部署**必须**用独立进程跑 `scripts/scheduler.py`
  （每个 worker 都内嵌会重复触发）
- **多实例扩容**：配置 `REDIS_URL` 后可直接起多个调度器进程，触发锁保证同一触发
  只被一个实例处理；未配置 Redis 时**只应运行一个实例**
- **容器**：调度器与 worker 用同一镜像、不同启动命令即可
  （`python scripts/scheduler.py` / `python scripts/worker.py`）；
  `stop_grace_period` 给足时间：收到 SIGTERM 后不再触发新任务，等在途 direct 执行完成
- **worker 依赖**：queue 模式下请同时运行 worker（`scripts/worker.py`），
  否则任务只入队不执行
- 调度器进程用 `create_core_app()` 启动（与 worker 一致：只装配配置 + DB，
  不加载 HTTP 栈）；handler 里可用 `current_app` / `db.session`
