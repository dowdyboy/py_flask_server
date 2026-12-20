"""定时任务调度器：按 cron / 固定间隔定时触发 flask_server/task/ 里的任务

定位：任务队列解决"稍后异步执行一次"，调度器解决"按固定时间表执行"
（每天凌晨 3 点、每 30 秒、每周一 9 点……）。两者是**触发层 + 执行层**的关系：

    @scheduled('daily_cleanup', cron='0 3 * * *')   ← 触发层（本模块）
                  │
                  ├─ queue  模式（配置了 REDIS_URL）：入队任务队列，由 worker 执行，
                  │          重试/死信/状态查询全部复用任务队列既有机制
                  │
                  └─ direct 模式（未配置 REDIS_URL）：在调度器进程内直接执行
                     （单进程语义，与内存任务队列的取舍一致）

用法：

    # 1) 定义定时任务（放在 flask_server/task/ 下，随任务一起自动发现）
    from flask_server.module.scheduler import scheduled

    @scheduled('daily_cleanup', cron='0 3 * * *')
    def daily_cleanup():
        ...

    @scheduled('heartbeat', every=30)          # 每 30 秒
    def heartbeat():
        ...

    # 2) 运行调度器
    python scripts/scheduler.py                  # 独立进程（生产推荐）
    # 或 SCHEDULER_EMBEDDED=true python server.py（开发便利，内嵌 Web 进程）

语义与保证：

    - cron 默认按服务器**本地时区**求值（与 crontab 一致），可用 tz 参数指定
      IANA 时区（如 'Asia/Shanghai'，跨国部署/多边缘节点场景）；interval 从调度器启动起计时，
      首次触发在 start + every
    - 每个触发窗口至多触发一次：多调度器实例部署且配置 REDIS_URL 时，用 Redis
      SET NX 锁（键含触发时刻）保证同一触发只被一个实例处理
    - 未配置 REDIS_URL 时没有分布式锁：只应运行**一个**实例（多实例会重复触发）
    - 错过触发（misfire）：调度器停机期间错过的触发，在 SCHEDULER_MISFIRE_GRACE
      宽限期内恢复后补执行一次，超过宽限期直接跳过（不追赶，避免停机重启后
      "触发风暴"）
    - direct 模式 handler 必须是无参函数，失败只记日志与错误状态（不重试）；
      需要重试/死信请配置 REDIS_URL 走 queue 模式
    - 调度计划在调度器启动时一次性发现（flask_server/task/ 的 @scheduled 声明），
      运行期新增文件需重启调度器
"""

import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Union
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..config import config
from ..util import Logger
from .task_queue import TaskQueueUnavailable, get_task_queue, registry

# --------------------------------------------------------------------------
# cron 表达式
# --------------------------------------------------------------------------

# crontab 常用别名（大小写不敏感）
_CRON_ALIASES = {
    '@yearly': '0 0 1 1 *',
    '@annually': '0 0 1 1 *',
    '@monthly': '0 0 1 * *',
    '@weekly': '0 0 * * 0',
    '@daily': '0 0 * * *',
    '@midnight': '0 0 * * *',
    '@hourly': '0 * * * *',
}

# 计算下次触发时间的搜索上限（天）：5 年内无匹配视为表达式不可满足（如 2 月 30 日）
_UNSATISFIABLE_HORIZON_DAYS = 366 * 5


def _parse_cron_int(text: str, lo: int, hi: int, field_name: str, raw: str) -> int:
    try:
        n = int(text)
    except ValueError:
        raise ValueError(f'cron field {field_name}: invalid value {text!r} (in {raw!r})') from None
    if not (lo <= n <= hi):
        raise ValueError(f'cron field {field_name}: {n} out of range [{lo}, {hi}] (in {raw!r})')
    return n


def _parse_cron_field(spec: str, lo: int, hi: int, field_name: str) -> frozenset:
    """解析单个 cron 字段为取值集合。

    支持语法（Vixie cron 的实用子集）：
      - ``*``      全部取值
      - ``N``      单个值
      - ``A-B``    范围（闭区间，不支持回绕）
      - ``*/N``    全部取值按步长 N
      - ``A-B/N``  范围按步长 N
      - ``N/M``    从 N 到字段上限按步长 M（crontab 语义）
      - ``A,B,C``  逗号列表（每项可为上述任一形式）

    dow 字段特殊：取值 0-7，0 与 7 都表示周日（构造时归一为 0）。
    """
    values: set = set()
    for part in spec.split(','):
        part = part.strip()
        if not part:
            raise ValueError(f'cron field {field_name}: empty item in {spec!r}')
        step = 1
        if '/' in part:
            range_part, step_part = part.split('/', 1)
            if not step_part.isdigit() or int(step_part) < 1:
                raise ValueError(
                    f'cron field {field_name}: invalid step in {part!r} (must be integer >= 1)')
            step = int(step_part)
        else:
            range_part = part
        if range_part == '*':
            start, end = lo, hi
        elif '-' in range_part:
            a_text, b_text = range_part.split('-', 1)
            start = _parse_cron_int(a_text, lo, hi, field_name, part)
            end = _parse_cron_int(b_text, lo, hi, field_name, part)
            if start > end:
                raise ValueError(
                    f'cron field {field_name}: range start > end in {part!r} (no wrap-around)')
        else:
            n = _parse_cron_int(range_part, lo, hi, field_name, part)
            if '/' in part:
                # crontab 语义：N/M 等价于 N-hi/M
                start, end = n, hi
            else:
                values.add(n)
                continue
        values.update(range(start, end + 1, step))
    return frozenset(values)


class CronSchedule:
    """五段 cron 表达式（分 时 日 月 周）。

    缺省按服务器本地时区求值；``tz`` 指定 IANA 时区名（如 'Asia/Shanghai'）时
    按该时区的墙钟时间求值，与服务器时区无关（DST 由 zoneinfo 规则处理：
    春季跳过的时刻不触发，秋季重复的时刻取第一次出现）。

    日（day-of-month）与周（day-of-week）同时被限制时遵循 crontab 的经典
    **OR 语义**：命中任一即触发；其中一段为 ``*`` 时另一段必须命中。

    不可满足的表达式（如 ``0 0 30 2 *``，2 月 30 日）在构造时直接抛 ValueError
    ——注册期 fail-fast，而不是静默等到运行期发现永不触发。
    """

    def __init__(self, spec: str, tz: Optional[str] = None):
        self.spec = spec.strip()
        normalized = _CRON_ALIASES.get(self.spec.lower(), self.spec)
        fields = normalized.split()
        if len(fields) != 5:
            raise ValueError(
                f'invalid cron expression {spec!r}: expected 5 fields '
                f'(minute hour day month day-of-week), or one of aliases '
                f'{", ".join(sorted(_CRON_ALIASES))}')
        # 时区校验 fail-fast：未知时区在构造期报错，而不是等到首次触发才失败
        if tz:
            try:
                self._tz: Optional[ZoneInfo] = ZoneInfo(tz)
            except (ZoneInfoNotFoundError, ValueError) as e:
                raise ValueError(f'invalid timezone {tz!r}: {e}') from e
        else:
            self._tz = None
        self.minutes = _parse_cron_field(fields[0], 0, 59, 'minute')
        self.hours = _parse_cron_field(fields[1], 0, 23, 'hour')
        self.days = _parse_cron_field(fields[2], 1, 31, 'day')
        self.months = _parse_cron_field(fields[3], 1, 12, 'month')
        dow = _parse_cron_field(fields[4], 0, 7, 'day-of-week')
        # 0 与 7 都表示周日：归一为 0
        self.weekdays = frozenset(0 if v == 7 else v for v in dow)
        # 日/周是否被限制（决定 OR/AND 组合语义，见 _day_ok）
        self._dom_restricted = fields[2] != '*'
        self._dow_restricted = fields[4] != '*'
        # fail-fast：构造时就验证表达式可满足（5 年搜索上限内至少触发一次）
        if self.next_after(time.time()) is None:
            raise ValueError(f'cron expression {spec!r} never fires (unsatisfiable date combination)')

    def _day_ok(self, dt: datetime) -> bool:
        dom_ok = dt.day in self.days
        # Python weekday(): 周一=0..周日=6；cron: 周日=0..周六=6
        dow_ok = ((dt.weekday() + 1) % 7) in self.weekdays
        if self._dom_restricted and self._dow_restricted:
            return dom_ok or dow_ok      # crontab 经典 OR 语义
        if self._dom_restricted:
            return dom_ok
        if self._dow_restricted:
            return dow_ok
        return True

    def next_after(self, after_ts: float) -> Optional[float]:
        """返回严格晚于 after_ts 的下次触发时间戳（unix 秒，分钟粒度）。

        跳跃式推进（月→日→时→分逐级跳过不匹配段），不做逐分钟暴力扫描；
        搜索上限内无匹配返回 None（表达式不可满足）。

        tz 为空时按服务器本地时区（naive，旧行为）；指定时按该时区墙钟推进，
        最终 ``dt.timestamp()`` 转回 unix 时间戳。
        """
        dt = (datetime.fromtimestamp(after_ts, tz=self._tz)
              .replace(second=0, microsecond=0) + timedelta(minutes=1))
        horizon = dt + timedelta(days=_UNSATISFIABLE_HORIZON_DAYS)
        # 跳跃推进中所有 datetime(...) 重构都必须携带 dt.tzinfo：tz 模式下 dt 是
        # aware 的，丢掉 tzinfo 会与 aware 的 horizon 比较抛 TypeError
        # （tz 为 None 时 tzinfo=None，与旧 naive 行为完全一致）
        while dt <= horizon:
            if dt.month not in self.months:
                # 跳到下个月 1 日 00:00
                dt = datetime(dt.year + (1 if dt.month == 12 else 0),
                              dt.month % 12 + 1, 1, tzinfo=dt.tzinfo)
                continue
            if not self._day_ok(dt):
                dt = datetime(dt.year, dt.month, dt.day, tzinfo=dt.tzinfo) + timedelta(days=1)
                continue
            if dt.hour not in self.hours:
                if dt.hour < 23:
                    dt = dt.replace(minute=0) + timedelta(hours=1)
                else:
                    dt = datetime(dt.year, dt.month, dt.day, tzinfo=dt.tzinfo) + timedelta(days=1)
                continue
            if dt.minute not in self.minutes:
                if dt.minute < 59:
                    dt += timedelta(minutes=1)
                else:
                    dt = dt.replace(minute=0) + timedelta(hours=1)
                continue
            return dt.timestamp()
        return None

    def describe(self) -> str:
        base = f'cron "{self.spec}"'
        return f'{base} [{self._tz}]' if self._tz is not None else base


class IntervalSchedule:
    """固定间隔调度：每 every 秒触发一次（首次触发在 start + every）。"""

    def __init__(self, every: float):
        if every <= 0:
            raise ValueError(f'every must be > 0 (seconds), got {every!r}')
        self.every = float(every)

    def next_after(self, after_ts: float) -> Optional[float]:
        return after_ts + self.every

    def describe(self) -> str:
        return f'every {self.every:g}s'


# 调度器支持的计划类型
AnySchedule = Union[CronSchedule, IntervalSchedule]


# --------------------------------------------------------------------------
# 调度注册表与 @scheduled 装饰器
# --------------------------------------------------------------------------

@dataclass
class ScheduledSpec:
    name: str
    func: Callable
    schedule: AnySchedule
    max_retries: Optional[int] = None      # None 表示用全局配置（仅 queue 模式生效）


class ScheduleRegistry:
    """定时任务名 → ScheduledSpec 的注册表（进程内，自动发现时填充）"""

    def __init__(self):
        self._items: Dict[str, ScheduledSpec] = {}
        self._lock = threading.Lock()

    def register(self, name: str, func: Callable, schedule: AnySchedule,
                 max_retries: Optional[int] = None) -> None:
        with self._lock:
            existing = self._items.get(name)
            if existing is not None and existing.func is not func:
                Logger.warn(f'schedule `{name}` already registered, overwriting')
            self._items[name] = ScheduledSpec(
                name=name, func=func, schedule=schedule, max_retries=max_retries)

    def get(self, name: str) -> Optional[ScheduledSpec]:
        return self._items.get(name)

    @property
    def names(self) -> List[str]:
        return sorted(self._items)

    def clear(self):
        with self._lock:
            self._items.clear()


schedule_registry = ScheduleRegistry()


def scheduled(name: Optional[str] = None, *, cron: Optional[str] = None,
              every: Optional[float] = None, tz: Optional[str] = None,
              max_retries: Optional[int] = None):
    """定时任务装饰器：同时注册触发计划与任务 handler。

    cron / every 必须二选一。函数会同时注册进**任务注册表**：queue 模式下
    worker 按名字解析执行（重试/死信/状态查询复用任务队列机制）；direct 模式
    由调度器进程直接调用。定时 handler 应为**无参**函数。

    Args:
        name: 任务名（默认 `模块.函数名`，与 @task 约定一致）
        cron: 五段 cron 表达式（缺省按服务器本地时区），如 '0 3 * * *'
        every: 固定间隔（秒）
        tz: IANA 时区名（如 'Asia/Shanghai'），仅对 cron 计划有效；未知时区
            注册期 fail-fast。interval 计划相对启动时刻计时，与时区无关
        max_retries: queue 模式下的最大重试次数（默认取 TASK_MAX_RETRIES）

    Raises:
        ValueError: 参数错误（cron/every 缺失或同时给出、cron 非法或不可满足、
            every <= 0、tz 用于 interval 计划、tz 未知）——注册期 fail-fast
    """
    # 在 scheduled() 调用时就解析并校验计划（fail-fast）：非法 cron / every <= 0
    # 在声明处立刻报错，而不是等到装饰函数或调度器启动时。
    # 分支写法同时满足"二选一"校验与类型收窄（cron/every 各只在一个分支里非 None）
    if cron is not None:
        if every is not None:
            raise ValueError('@scheduled accepts only one of cron or every')
        sched: AnySchedule = CronSchedule(cron, tz=tz)
    else:
        if every is None:
            raise ValueError('@scheduled requires exactly one of cron or every')
        if tz is not None:
            raise ValueError('@scheduled tz only applies to cron schedules '
                             '(interval schedules are relative to start time, '
                             'independent of timezone)')
        sched = IntervalSchedule(every)

    def decorator(func):
        task_name = name or f'{func.__module__}.{func.__name__}'
        # 双注册：schedule_registry 驱动触发；任务注册表让 queue 模式的 worker
        # 能按名字解析到 handler（两个注册表的重名告警语义与 @task 一致）
        schedule_registry.register(task_name, func, sched, max_retries)
        registry.register(task_name, func, max_retries)
        return func

    return decorator


# --------------------------------------------------------------------------
# 触发锁（Redis SET NX；仅在配置了 REDIS_URL 时启用）
# --------------------------------------------------------------------------

_LOCK_KEY_PREFIX = 'scheduler:lock:'
# 锁 TTL 上限（秒，约 31 天）：防异常配置/时钟跳变给出荒谬的 EX 值
_LOCK_TTL_MAX = 31 * 24 * 3600


class JobLock:
    """触发锁：保证同一触发（同一任务、同一触发时刻）只被一个实例处理。

    键 = ``scheduler:lock:{任务名}:{触发时刻unix秒}``，SET NX + EX：
      - 键含触发时刻：同一任务的不同触发互不干扰；
      - 实例崩溃后重启，重放的错过触发（宽限期内）键相同，会被存活实例的锁挡住，
        不会重复执行；
      - TTL = 触发周期 + 宽限期：锁在下次触发前自然过期，无需显式释放。

    后端故障（Redis 不可达）语义：**尽力去重**——连接错误时告警并放行
    （宁可极端情况下多触发一次，也不让调度整体停摆）；queue 模式下入队本身
    依赖 Redis 会另行失败，此兜底主要服务 direct 模式的多副本场景。
    """

    def __init__(self, client: Any):
        self._client = client
        self._instance_id = uuid.uuid4().hex[:12]

    def acquire(self, name: str, fire_ts: float, ttl: float) -> bool:
        """尝试获取触发锁。

        Returns:
            True: 已获取（或后端错误，告警后放行）
            False: 锁被其它实例持有，本次触发应跳过
        """
        key = f'{_LOCK_KEY_PREFIX}{name}:{int(fire_ts)}'
        ttl_int = max(1, min(int(ttl), _LOCK_TTL_MAX))
        try:
            ok = self._client.set(key, self._instance_id, nx=True, ex=ttl_int)
        except Exception as e:
            Logger.warn(f'scheduler lock backend error, proceeding without dedup: {e}')
            return True
        return bool(ok)

    def close(self):
        try:
            self._client.close()
        except Exception:
            pass


def _build_lock_client():
    """构建触发锁专用客户端：锁操作很小，短超时即可，不该被网络黑洞长时间阻塞"""
    import redis
    return redis.Redis.from_url(
        config.redis_url, decode_responses=True,
        socket_connect_timeout=1, socket_timeout=1,
    )


# --------------------------------------------------------------------------
# 调度引擎
# --------------------------------------------------------------------------

# scheduler_jobs_total{result} 的固定标签值（只增不改，保持指标低基数）：
#   success   direct 模式执行成功
#   error     direct 模式执行失败 / queue 模式入队失败
#   enqueued  queue 模式入队成功（实际执行结果看任务队列的 task_processed_total）
#   misfire   错过触发超过宽限期，跳过
#   busy      上一次触发仍在执行（任务慢于调度间隔），跳过本次
#   lock_held 触发锁被其它实例持有，跳过本次
SCHEDULER_RESULTS = ('success', 'error', 'enqueued', 'misfire', 'busy', 'lock_held')


def _fmt_ts(ts: Optional[float]) -> str:
    if ts is None:
        return '-'
    return datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M:%S')


def _count_scheduler_job(result: str):
    """调度触发/执行结果计数（metrics 依赖缺失或关闭时自动跳过）"""
    # 延迟 import：module/ 不依赖 component/（与 task_worker 的埋点方式一致）
    from ..component.metrics import inc_scheduler_job
    inc_scheduler_job(result)


@dataclass
class _JobState:
    """单个调度任务的运行状态（引擎与 job 线程共享，字段写入靠 GIL 原子性）"""
    name: str
    spec: ScheduledSpec
    next_run: float = 0.0
    last_fire: Optional[float] = None
    last_result: Optional[str] = None
    last_error: Optional[str] = None
    last_task_id: Optional[str] = None
    last_duration: Optional[float] = None
    runs: int = 0          # 实际派发次数（入队/执行），不含 misfire/busy/lock_held 跳过
    running: bool = False  # direct 模式：上一次触发是否仍在执行


class Scheduler:
    """定时任务调度引擎。

    触发循环：每轮计算最近的到期时间，sleep 到点（stop 事件可随时打断），
    依次处理到期任务。执行模式（SCHEDULER_EXECUTION）：

      - ``auto``（默认）：配置了 REDIS_URL 用 queue，否则 direct
      - ``queue`` ：入队任务队列，worker 执行（重试/死信/状态复用任务队列）；
        未配置 REDIS_URL 时 start() 抛 ValueError（fail-fast，避免每次触发静默失败）
      - ``direct``：调度器进程内直接执行（每次触发一个线程；在途保护：
        上一次触发未结束时跳过本次并记 busy）

    多实例：配置 REDIS_URL 时用 JobLock 保证同一触发至多一个实例处理；
    未配置时没有分布式锁，**只应运行一个实例**。
    """

    EXECUTION_MODES = ('auto', 'queue', 'direct')

    def __init__(self, app=None, execution: Optional[str] = None,
                 clock: Optional[Callable[[], float]] = None,
                 queue: Any = None, lock_client: Any = None,
                 runner: Optional[Callable[..., None]] = None):
        self.app = app
        self.execution = execution
        self._clock = clock or time.time
        # queue：None → 用全局任务队列单例（首次入队时惰性构建）；测试可注入假队列
        self._queue = queue
        # 触发锁：显式注入 lock_client，或配置了 REDIS_URL 时自建
        self._job_lock: Optional[JobLock] = self._make_job_lock(lock_client)
        # runner：执行入口（默认起线程；测试可注入同步 runner 获得确定性）
        self._runner = runner or self._spawn_thread
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._states: Dict[str, _JobState] = {}
        self._lock = threading.Lock()
        self._mode: Optional[str] = None
        self.fired = 0

    # ---------------- 生命周期 ----------------

    def start(self) -> 'Scheduler':
        """初始化作业状态并启动触发循环（幂等：已在运行/仍有存活循环线程时忽略）。

        没有注册任何调度计划时不启动循环（"没有活可干"不是故障，与 worker 一致），
        调用方据 running 决定后续（CLI 以退出码 0 结束）。

        Raises:
            ValueError: execution=queue 但未配置 REDIS_URL
        """
        if self.running:
            Logger.warn('Scheduler already running, start() ignored')
            return self
        # stop() 超时后循环线程可能仍存活：此时不能再 start，否则 _stop.clear()
        # 会让旧循环复活成不受管理的"僵尸调度器"（与 TaskWorker 同一陷阱）
        if self._thread is not None and self._thread.is_alive():
            Logger.warn('Scheduler loop thread still alive (previous stop() timed out?), '
                        'start() ignored')
            return self
        self._mode = self._resolve_mode()
        if not schedule_registry.names:
            Logger.warn('未注册任何调度计划：请在 flask_server/task/ 下用 @scheduled 声明；'
                        '调度器未启动')
            return self
        now = self._clock()
        states: Dict[str, _JobState] = {}
        for name in schedule_registry.names:
            spec = schedule_registry.get(name)
            if spec is None:      # 理论上不可达：names 来自注册表自身
                continue
            first = spec.schedule.next_after(now)
            states[name] = _JobState(name=name, spec=spec, next_run=first or now)
        with self._lock:
            self._states = states
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name='scheduler', daemon=True)
        self._thread.start()
        Logger.info(f'Scheduler started: mode={self._mode}, jobs={len(self._states)}, '
                    f'lock={"redis" if self._job_lock else "none"}')
        return self

    def stop(self, timeout: float = 10):
        """停止调度：不再触发新任务，等待在途 direct 执行完成（超时后线程为 daemon，随进程退出）。

        循环线程 join 超时后**保留引用**（不能置 None）：否则 start() 的存活检查
        失效，重启会产生两个循环线程。
        """
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=timeout)
            if thread.is_alive():
                Logger.warn(f'Scheduler loop thread still alive after {timeout}s stop timeout')
            else:
                self._thread = None
        # 等待在途 direct 执行（running 标志）完成
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._lock:
                still_running = any(s.running for s in self._states.values())
            if not still_running:
                break
            time.sleep(0.05)
        with self._lock:
            stuck = [n for n, s in self._states.items() if s.running]
        if stuck:
            Logger.warn(f'Scheduler stop timed out: {len(stuck)} job(s) still running: {stuck} '
                        '(they will exit with the process)')
        Logger.info(f'Scheduler stopped: fired={self.fired}')

    @property
    def running(self) -> bool:
        """触发循环是否存活（不能只看 _thread 非空：线程可能已崩溃/已停止）"""
        return self._thread is not None and not self._stop.is_set() and self._thread.is_alive()

    @property
    def mode(self) -> Optional[str]:
        """解析后的执行模式（start() 后可用）"""
        return self._mode

    @property
    def has_lock(self) -> bool:
        """是否启用触发锁（配置了 REDIS_URL 或显式注入 lock_client）"""
        return self._job_lock is not None

    def run_forever(self):
        """阻塞运行直到 stop() 被调用（或 KeyboardInterrupt）"""
        if not self.running:
            self.start()
            if not self.running:
                return      # 没有可运行的调度：不阻塞（调用方决定退出码语义）
        try:
            while not self._stop.is_set():
                self._stop.wait(0.5)
        except KeyboardInterrupt:      # pragma: no cover - 交互式场景
            Logger.warn('Scheduler interrupted by user')
        finally:
            self.stop()

    # ---------------- 触发循环 ----------------

    def _resolve_mode(self) -> str:
        mode = (self.execution or config.scheduler_execution or 'auto')
        mode = str(mode).strip().lower()
        if mode not in self.EXECUTION_MODES:
            Logger.warn(f'invalid scheduler execution mode {mode!r} '
                        '(auto/queue/direct), using auto')
            mode = 'auto'
        if mode == 'auto':
            mode = 'queue' if config.redis_url else 'direct'
        if mode == 'queue' and not config.redis_url:
            # fail-fast：queue 模式依赖 Redis 入队；静默降级 direct 会让用户
            # 以为有重试/死信保障，实际没有
            raise ValueError('SCHEDULER_EXECUTION=queue requires REDIS_URL to be configured '
                             '(queue mode enqueues into the task queue); '
                             'use SCHEDULER_EXECUTION=auto for automatic fallback')
        return mode

    def _make_job_lock(self, lock_client: Any) -> Optional[JobLock]:
        if lock_client is not None:
            return JobLock(lock_client)
        if not config.redis_url:
            return None
        try:
            return JobLock(_build_lock_client())
        except Exception as e:
            # redis 依赖缺失/URL 非法：降级为无锁（告警），不让调度器起不来
            Logger.warn(f'scheduler lock client unavailable, running without dedup lock: {e}')
            return None

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as e:      # 防御：不让单次异常打死触发线程
                Logger.error(f'Scheduler loop error: {e}', exc_info=True)
                self._stop.wait(1)
                continue
            wait = self._seconds_to_next_due()
            # stop 事件可随时打断；0.05s 下限防极端情况下紧循环
            self._stop.wait(timeout=max(0.05, wait))

    def _seconds_to_next_due(self) -> float:
        now = self._clock()
        upcoming = [s.next_run - now for s in self._states.values()]
        if not upcoming:
            return 3600.0
        return max(0.0, min(upcoming))

    def tick(self, now: Optional[float] = None) -> Dict[str, str]:
        """检查并触发到期任务；返回 {任务名: 本次触发结果}。

        正常运行由 _loop 线程自动调用；测试/外部驱动可手动调用（now 可注入，
        默认取 self._clock()）。direct 模式触发是异步的，返回值记为 'running'，
        完成结果（success/error）异步写入任务状态。
        """
        now = self._clock() if now is None else now
        results: Dict[str, str] = {}
        for name in sorted(self._states):
            state = self._states[name]
            if state.next_run > now:
                continue
            fire_ts = state.next_run
            # 先推进下次触发时间，再执行：保证执行抛错/卡住也不会重复评估本次触发
            nxt = state.spec.schedule.next_after(fire_ts)
            if nxt is None:
                # 理论上不可达（注册期已验证可满足）；防御性禁用该任务
                Logger.error(f'Schedule `{name}` has no next fire time, disabling it')
                with self._lock:
                    self._states.pop(name, None)
                continue
            state.next_run = nxt
            try:
                results[name] = self._fire(state, fire_ts, now)
            except BaseException as e:
                # 兜住 handler 里的 BaseException（如 sys.exit()）：不能让触发线程死掉
                Logger.error(f'Scheduler _fire crashed for `{name}`: {e}', exc_info=True)
                results[name] = 'error'
        return results

    def _fire(self, state: _JobState, fire_ts: float, now: float) -> str:
        """处理一次触发：misfire 检查 → 在途检查 → 锁去重 → 入队/执行。返回结果标签。"""
        state.last_fire = fire_ts

        # 错过触发宽限期：调度器停机期间错过的触发，超过宽限期直接跳过
        # （不追赶，避免长时间停机后重启造成"触发风暴"）
        grace = config.scheduler_misfire_grace
        if now - fire_ts > grace:
            state.last_result = 'misfire'
            Logger.warn(f'Schedule `{state.name}` misfire skipped: scheduled at {_fmt_ts(fire_ts)}, '
                        f'{int(now - fire_ts)}s late (grace {grace}s)')
            _count_scheduler_job('misfire')
            return 'misfire'

        # 在途保护（direct 模式）：任务慢于调度间隔时跳过本次，避免线程堆积。
        # 放在锁之前：busy 是本副本的本地状态，不应占住锁挡住其它副本处理该触发
        if self._mode == 'direct' and state.running:
            state.last_result = 'busy'
            Logger.warn(f'Schedule `{state.name}` still running, skip this fire '
                        f'(fire_at={_fmt_ts(fire_ts)})')
            _count_scheduler_job('busy')
            return 'busy'

        # 锁去重（仅 Redis 可用时）：同一触发至多一个实例处理
        if self._job_lock is not None:
            period = max(1.0, state.next_run - fire_ts)
            if not self._job_lock.acquire(state.name, fire_ts, period + grace):
                state.last_result = 'lock_held'
                Logger.info(f'Schedule `{state.name}` fire_at={_fmt_ts(fire_ts)} '
                            'handled by another instance, skipped')
                _count_scheduler_job('lock_held')
                return 'lock_held'

        self.fired += 1
        if self._mode == 'queue':
            return self._fire_queue(state)
        return self._fire_direct(state)

    def _fire_queue(self, state: _JobState) -> str:
        """queue 模式：入队任务队列，worker 执行（重试/死信/状态复用既有机制）"""
        try:
            queue = self._queue if self._queue is not None else get_task_queue()
            task_id = queue.enqueue(state.name)
        except TaskQueueUnavailable as e:
            state.last_result = 'error'
            state.last_error = f'{type(e).__name__}: {e}'
            Logger.error(f'Schedule `{state.name}` enqueue failed (task queue unavailable): {e}')
            _count_scheduler_job('error')
            return 'error'
        state.runs += 1
        state.last_result = 'enqueued'
        state.last_task_id = task_id
        state.last_error = None
        Logger.info(f'Schedule `{state.name}` enqueued task id={task_id} '
                    '(queue mode, worker will execute)')
        _count_scheduler_job('enqueued')
        return 'enqueued'

    def _fire_direct(self, state: _JobState) -> str:
        """direct 模式：调度器进程内执行（每次触发一个线程；running 已在本副本检查过）"""
        state.running = True
        state.runs += 1
        state.last_result = None      # 执行中
        self._runner(self._run_direct, state)
        return 'running'

    def _run_direct(self, state: _JobState):
        """执行 handler（调度器线程），完成后更新状态并计数"""
        started = time.perf_counter()
        try:
            if self.app is not None:
                # 与任务队列 handler 一致：在 app 上下文内执行（可用 db.session / service）
                with self.app.app_context():
                    state.spec.func()
            else:
                state.spec.func()
        except Exception as e:
            error = f'{type(e).__name__}: {e}'
            state.last_result = 'error'
            state.last_error = error
            Logger.error(f'Schedule `{state.name}` execution failed: {error}', exc_info=True)
            _count_scheduler_job('error')
        else:
            state.last_result = 'success'
            state.last_error = None
            Logger.info(f'Schedule `{state.name}` done, '
                        f'elapsed={(time.perf_counter() - started) * 1000:.1f}ms')
            _count_scheduler_job('success')
        finally:
            state.last_duration = time.perf_counter() - started
            state.running = False

    def _spawn_thread(self, fn: Callable, *args):
        threading.Thread(target=fn, args=args, name='scheduler-job', daemon=True).start()

    # ---------------- 状态查询 ----------------

    def status(self) -> Dict[str, Any]:
        """调度器状态快照（CLI / 脚本 / 后续管理接口用）"""
        with self._lock:
            jobs: Dict[str, Any] = {}
            for name, s in sorted(self._states.items()):
                jobs[name] = {
                    'schedule': s.spec.schedule.describe(),
                    'next_fire': _fmt_ts(s.next_run),
                    'last_fire': _fmt_ts(s.last_fire),
                    'last_result': s.last_result,
                    'last_error': s.last_error,
                    'last_task_id': s.last_task_id,
                    'last_duration': s.last_duration,
                    'runs': s.runs,
                    'running': s.running,
                }
        return {
            'running': self.running,
            'mode': self._mode,
            'lock': 'redis' if self._job_lock else None,
            'fired': self.fired,
            'jobs': jobs,
        }


# --------------------------------------------------------------------------
# 单例与便捷函数
# --------------------------------------------------------------------------

_scheduler: Optional[Scheduler] = None
_scheduler_lock = threading.Lock()


def get_scheduler() -> Optional[Scheduler]:
    """当前调度器单例（未创建过时为 None）"""
    return _scheduler


def start_scheduler(app=None, **kwargs) -> Scheduler:
    """创建并启动调度器单例（幂等：已在运行时忽略并告警）。

    没有注册任何调度计划时返回的实例 running 为 False（不启动循环线程）。
    """
    global _scheduler
    with _scheduler_lock:
        if _scheduler is not None:
            if _scheduler.running:
                Logger.warn('Scheduler already running, start_scheduler() ignored')
                return _scheduler
            # 上一个实例没在跑（如启动时无任务/已停止）：清理后重建
            _scheduler.stop()
        sched = Scheduler(app=app, **kwargs)
        sched.start()
        _scheduler = sched
        return sched


def stop_scheduler():
    """停止调度器单例（幂等；实例保留，status() 仍可查历史）"""
    with _scheduler_lock:
        if _scheduler is not None:
            _scheduler.stop()


def reset_scheduler(scheduler: Optional[Scheduler] = None):
    """重置调度器单例（测试注入 / 清理）；不传参则只清空引用"""
    global _scheduler
    with _scheduler_lock:
        old, _scheduler = _scheduler, scheduler
    if old is not None and scheduler is not old:
        try:
            old.stop()
        except Exception:
            pass


__all__ = [
    'CronSchedule', 'IntervalSchedule', 'ScheduledSpec', 'ScheduleRegistry',
    'schedule_registry', 'scheduled', 'JobLock', 'Scheduler',
    'SCHEDULER_RESULTS', 'get_scheduler', 'start_scheduler', 'stop_scheduler',
    'reset_scheduler',
]
