"""定时任务调度器测试：cron 解析 / @scheduled 注册 / 触发引擎 / 分布式锁 / CLI / 配置"""

import threading
import time
from datetime import datetime

import pytest

from flask_server import config
from flask_server.module import scheduler as sched_mod
from flask_server.module.scheduler import (
    CronSchedule, IntervalSchedule, JobLock, Scheduler,
    schedule_registry, scheduled,
)
from flask_server.module.task_queue import (
    MemoryTaskQueue, TaskQueueUnavailable, registry,
)

from ._script_loader import load_script


def _ts(year, month, day, hour, minute):
    return datetime(year, month, day, hour, minute).timestamp()


def _sync_runner(fn, *args):
    """同步执行入口（替代默认的起线程）：让 direct 模式测试完全确定"""
    fn(*args)


@pytest.fixture(autouse=True)
def _clean_scheduler_state():
    """每个用例在干净的调度/任务注册表与调度器单例下运行，结束后恢复。

    快照而非直接 clear：避免清掉其它测试模块注册的既有任务/调度。
    """
    saved_tasks = dict(registry._tasks)
    saved_schedules = dict(schedule_registry._items)
    sched_mod.reset_scheduler()
    yield
    sched_mod.reset_scheduler()
    schedule_registry._items.clear()
    schedule_registry._items.update(saved_schedules)
    registry._tasks.clear()
    registry._tasks.update(saved_tasks)


# ---------------------------------------------------------------------------
# cron 表达式解析
# ---------------------------------------------------------------------------

class TestCronSchedule:
    def test_daily_next_day(self):
        c = CronSchedule('0 3 * * *')
        # 2026-12-19 10:00 之后 → 次日 03:00
        assert datetime.fromtimestamp(c.next_after(_ts(2026, 12, 19, 10, 0))) \
            == datetime(2026, 12, 20, 3, 0)

    def test_daily_same_day_when_before(self):
        c = CronSchedule('0 3 * * *')
        assert datetime.fromtimestamp(c.next_after(_ts(2026, 12, 19, 2, 0))) \
            == datetime(2026, 12, 19, 3, 0)

    def test_every_15_minutes(self):
        c = CronSchedule('*/15 * * * *')
        assert datetime.fromtimestamp(c.next_after(_ts(2026, 12, 19, 10, 7))) \
            == datetime(2026, 12, 19, 10, 15)

    def test_list_and_range(self):
        c = CronSchedule('0 6,18 * * *')
        assert datetime.fromtimestamp(c.next_after(_ts(2026, 12, 19, 12, 0))) \
            == datetime(2026, 12, 19, 18, 0)
        c2 = CronSchedule('0 9-17 * * *')
        assert datetime.fromtimestamp(c2.next_after(_ts(2026, 12, 19, 8, 0))) \
            == datetime(2026, 12, 19, 9, 0)

    def test_range_with_step(self):
        c = CronSchedule('*/20 9-17 * * *')
        assert datetime.fromtimestamp(c.next_after(_ts(2026, 12, 19, 9, 5))) \
            == datetime(2026, 12, 19, 9, 20)

    def test_weekday(self):
        # 2026-12-19 是周六；'0 9 * * 1' → 下周一（12-21）09:00
        c = CronSchedule('0 9 * * 1')
        ts = c.next_after(_ts(2026, 12, 19, 10, 0))
        dt = datetime.fromtimestamp(ts)
        assert dt.weekday() == 0 and dt.hour == 9
        assert (dt.year, dt.month, dt.day) == (2026, 12, 21)

    def test_dow_7_normalized_to_sunday(self):
        c7 = CronSchedule('0 0 * * 7')
        c0 = CronSchedule('0 0 * * 0')
        after = _ts(2026, 12, 20, 12, 0)   # 2026-12-20 是周日
        assert c7.next_after(after) == c0.next_after(after)
        assert datetime.fromtimestamp(c0.next_after(after)) == datetime(2026, 12, 27, 0, 0)

    def test_monthly_first_day(self):
        c = CronSchedule('0 0 1 * *')
        assert datetime.fromtimestamp(c.next_after(_ts(2026, 12, 19, 10, 0))) \
            == datetime(2027, 1, 1, 0, 0)

    def test_yearly(self):
        c = CronSchedule('0 0 1 1 *')
        assert datetime.fromtimestamp(c.next_after(_ts(2026, 12, 19, 10, 0))) \
            == datetime(2027, 1, 1, 0, 0)

    def test_aliases_case_insensitive(self):
        assert CronSchedule('@daily').next_after(_ts(2026, 12, 19, 10, 0)) \
            == CronSchedule('0 0 * * *').next_after(_ts(2026, 12, 19, 10, 0))
        assert CronSchedule('@HOURLY').next_after(_ts(2026, 12, 19, 10, 30)) \
            == CronSchedule('0 * * * *').next_after(_ts(2026, 12, 19, 10, 30))
        assert CronSchedule('@weekly').next_after(_ts(2026, 12, 19, 10, 0)) \
            == CronSchedule('0 0 * * 0').next_after(_ts(2026, 12, 19, 10, 0))

    def test_dom_and_dow_or_semantics(self):
        # crontab 经典 OR 语义：'0 0 13 * 5' = 13 号 或 周五
        # 2026-12-12 12:00 之后：12-13（周日，13 号）比 12-18（周五）更近
        c = CronSchedule('0 0 13 * 5')
        assert datetime.fromtimestamp(c.next_after(_ts(2026, 12, 12, 12, 0))) \
            == datetime(2026, 12, 13, 0, 0)

    def test_dom_only_requires_day(self):
        # 日限制、周为 *：只看日（AND 语义中周不参与）
        c = CronSchedule('0 0 15 * *')
        assert datetime.fromtimestamp(c.next_after(_ts(2026, 12, 1, 0, 0))) \
            == datetime(2026, 12, 15, 0, 0)

    def test_invalid_specs_raise(self):
        for bad in ['61 * * * *', '* * * *', 'a b c d e', '0 0 * * * *',
                    '*/0 * * * *', '0 0 32 * *', '5-1 * * * *', '0 24 * * *',
                    '0 0 * 13 *', '1, * * * *']:
            with pytest.raises(ValueError):
                CronSchedule(bad)

    def test_unsatisfiable_feb30_raises_at_construction(self):
        with pytest.raises(ValueError):
            CronSchedule('0 0 30 2 *')

    def test_describe(self):
        assert CronSchedule('0 3 * * *').describe() == 'cron "0 3 * * *"'
        assert IntervalSchedule(30).describe() == 'every 30s'


# ---------------------------------------------------------------------------
# cron 时区（tz 参数）
# ---------------------------------------------------------------------------

class TestCronTimezone:
    """tz 指定 IANA 时区时按该时区墙钟求值，与服务器时区无关"""

    def test_next_after_uses_target_timezone(self):
        from zoneinfo import ZoneInfo
        c = CronSchedule('0 9 * * *', tz='Asia/Shanghai')
        sh = ZoneInfo('Asia/Shanghai')
        # 锚点：2026-12-20 09:00 上海墙钟（恰为触发分钟；next_after 须严格晚于）
        anchor = datetime(2026, 12, 20, 9, 0, tzinfo=sh).timestamp()
        # 下次触发：次日同一上海墙钟时刻 = 2026-12-21 09:00+08:00
        expected = datetime(2026, 12, 21, 9, 0, tzinfo=sh).timestamp()
        assert c.next_after(anchor) == expected

    def test_same_cron_different_tz_different_moment(self):
        from zoneinfo import ZoneInfo
        c_sh = CronSchedule('0 9 * * *', tz='Asia/Shanghai')
        c_utc = CronSchedule('0 9 * * *', tz='UTC')
        anchor = datetime(2026, 12, 20, 0, 0, tzinfo=ZoneInfo('UTC')).timestamp()
        # 同一表达式不同时区 → 绝对触发时刻相差 8 小时
        assert c_sh.next_after(anchor) != c_utc.next_after(anchor)
        assert c_sh.next_after(anchor) \
            == datetime(2026, 12, 20, 9, 0, tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()
        assert c_utc.next_after(anchor) \
            == datetime(2026, 12, 20, 9, 0, tzinfo=ZoneInfo('UTC')).timestamp()

    def test_invalid_timezone_rejected_at_construction(self):
        with pytest.raises(ValueError, match='invalid timezone'):
            CronSchedule('0 3 * * *', tz='Not/AZone')

    def test_no_tz_keeps_local_behavior(self):
        # 回归：不指定 tz 保持旧行为（服务器本地时区、naive 求值）
        c = CronSchedule('0 3 * * *')
        assert datetime.fromtimestamp(c.next_after(_ts(2026, 12, 19, 10, 0))) \
            == datetime(2026, 12, 20, 3, 0)
        assert c._tz is None

    def test_describe_includes_tz(self):
        assert CronSchedule('0 3 * * *', tz='Asia/Shanghai').describe() \
            == 'cron "0 3 * * *" [Asia/Shanghai]'


# ---------------------------------------------------------------------------
# @scheduled 装饰器
# ---------------------------------------------------------------------------

class TestScheduledDecorator:
    def test_registers_both_registries(self):
        @scheduled('my_job', every=30)
        def my_job():
            pass

        assert 'my_job' in schedule_registry.names
        spec = registry.get('my_job')
        assert spec is not None and spec.func is my_job
        assert schedule_registry.get('my_job').schedule.every == 30.0

    def test_cron_registration(self):
        @scheduled('daily', cron='0 3 * * *')
        def daily():
            pass

        sched = schedule_registry.get('daily').schedule
        assert isinstance(sched, CronSchedule)
        assert registry.get('daily') is not None

    def test_default_name_is_module_dot_func(self):
        @scheduled(cron='0 3 * * *')
        def some_job():
            pass

        expected = f'{some_job.__module__}.{some_job.__name__}'
        assert expected in schedule_registry.names
        assert expected in registry.names

    def test_exactly_one_schedule_required(self):
        with pytest.raises(ValueError):
            scheduled('x', cron='* * * * *', every=10)
        with pytest.raises(ValueError):
            scheduled('x')

    def test_invalid_cron_raises_at_decoration(self):
        with pytest.raises(ValueError):
            scheduled('x', cron='not a cron')

    def test_invalid_every_raises_at_decoration(self):
        with pytest.raises(ValueError):
            scheduled('x', every=0)
        with pytest.raises(ValueError):
            scheduled('x', every=-5)

    def test_tz_with_every_rejected(self):
        # interval 计划相对启动时刻计时，与时区无关——tz 只适用于 cron
        with pytest.raises(ValueError, match='tz only applies to cron'):
            scheduled('x', every=60, tz='Asia/Shanghai')

    def test_invalid_tz_fail_fast_at_decoration(self):
        with pytest.raises(ValueError, match='invalid timezone'):
            scheduled('bad_tz', cron='0 3 * * *', tz='Nope/Nope')

    def test_tz_registered_on_schedule(self):
        @scheduled('tz_job', cron='0 3 * * *', tz='Asia/Shanghai')
        def tz_job():
            pass

        sched = schedule_registry.get('tz_job').schedule
        assert isinstance(sched, CronSchedule)
        assert sched.describe() == 'cron "0 3 * * *" [Asia/Shanghai]'
        assert registry.get('tz_job') is not None

    def test_max_retries_passed_to_task_registry(self):
        @scheduled('retried_job', every=60, max_retries=7)
        def retried_job():
            pass

        assert registry.get('retried_job').max_retries == 7
        assert schedule_registry.get('retried_job').max_retries == 7


# ---------------------------------------------------------------------------
# 调度引擎（direct 模式）
# ---------------------------------------------------------------------------

def _make_direct(clock, **kwargs):
    kwargs.setdefault('runner', _sync_runner)
    return Scheduler(execution='direct', clock=clock, **kwargs)


class TestSchedulerDirect:
    def test_interval_fires_after_period(self, fake_clock):
        calls = []
        schedule_registry.register('j', lambda: calls.append(1), IntervalSchedule(60))
        s = _make_direct(fake_clock.time)
        s.start()
        # 启动后首次触发在 start + every
        s.tick(now=fake_clock.now)
        assert calls == []
        fake_clock.advance(61)
        results = s.tick(now=fake_clock.now)
        assert results['j'] == 'running'
        assert calls == [1]
        state = s.status()['jobs']['j']
        assert state['last_result'] == 'success'
        assert state['runs'] == 1
        assert state['last_error'] is None
        s.stop()

    def test_cron_job_fires_at_scheduled_minute(self, fake_clock):
        calls = []
        # 每分钟触发：任何时刻推进 61s 都应命中一次
        schedule_registry.register('j', lambda: calls.append(1), CronSchedule('* * * * *'))
        s = _make_direct(fake_clock.time)
        s.start()
        fake_clock.advance(61)
        s.tick(now=fake_clock.now)
        assert len(calls) == 1
        s.stop()

    def test_failure_recorded_as_error(self, fake_clock):
        def boom():
            raise RuntimeError('boom')

        schedule_registry.register('j', boom, IntervalSchedule(60))
        s = _make_direct(fake_clock.time)
        s.start()
        fake_clock.advance(61)
        s.tick(now=fake_clock.now)
        state = s.status()['jobs']['j']
        assert state['last_result'] == 'error'
        assert 'boom' in state['last_error']
        assert state['runs'] == 1
        # 失败不阻塞后续触发：下一次照常执行
        fake_clock.advance(61)
        s.tick(now=fake_clock.now)
        assert s.status()['jobs']['j']['runs'] == 2
        s.stop()

    def test_misfire_skipped_beyond_grace(self, fake_clock, monkeypatch):
        monkeypatch.setattr(config, 'scheduler_misfire_grace', 60)
        calls = []
        schedule_registry.register('j', lambda: calls.append(1), IntervalSchedule(60))
        s = _make_direct(fake_clock.time)
        s.start()
        # 停机 600s（>> 宽限 60s）：错过的那次触发跳过，不补执行
        fake_clock.advance(600)
        results = s.tick(now=fake_clock.now)
        assert results['j'] == 'misfire'
        assert calls == []
        # 下次触发时间已推进（本次触发不会被重复评估）
        assert s.status()['jobs']['j']['last_result'] == 'misfire'
        s.stop()

    def test_misfire_within_grace_fires_once(self, fake_clock, monkeypatch):
        monkeypatch.setattr(config, 'scheduler_misfire_grace', 60)
        calls = []
        schedule_registry.register('j', lambda: calls.append(1), IntervalSchedule(60))
        s = _make_direct(fake_clock.time)
        s.start()
        # 首次触发在 t0+60；推进到 t0+100（迟到 40s < 宽限 60s）：恢复后补执行一次
        fake_clock.advance(100)
        results = s.tick(now=fake_clock.now)
        assert results['j'] == 'running'
        assert calls == [1]
        s.stop()

    def test_busy_skipped_while_running(self, fake_clock):
        release = threading.Event()
        started = threading.Event()

        def slow():
            started.set()
            release.wait(5)

        schedule_registry.register('j', slow, IntervalSchedule(60))
        # 不用 _make_direct（它注入同步 runner）：busy 语义需要真实的异步执行线程
        s = Scheduler(execution='direct', clock=fake_clock.time)
        s.start()
        fake_clock.advance(61)
        s.tick(now=fake_clock.now)
        assert started.wait(5)
        # 上一次还在跑：本次触发跳过（busy），不堆积线程
        fake_clock.advance(61)
        results = s.tick(now=fake_clock.now)
        assert results['j'] == 'busy'
        release.set()
        s.stop()
        assert s.status()['jobs']['j']['last_result'] == 'success'

    def test_direct_runs_in_app_context(self, fake_clock):
        from flask import Flask, current_app

        app = Flask(__name__)
        seen = {}

        def job():
            seen['app'] = current_app._get_current_object()

        schedule_registry.register('j', job, IntervalSchedule(60))
        s = Scheduler(app=app, execution='direct', clock=fake_clock.time, runner=_sync_runner)
        s.start()
        fake_clock.advance(61)
        s.tick(now=fake_clock.now)
        assert seen.get('app') is app
        s.stop()

    def test_start_without_jobs_does_not_start_loop(self, fake_clock):
        s = _make_direct(fake_clock.time)
        s.start()
        assert not s.running
        s.stop()   # 幂等，不应报错

    def test_restart_after_stop(self, fake_clock):
        calls = []
        schedule_registry.register('j', lambda: calls.append(1), IntervalSchedule(60))
        s = _make_direct(fake_clock.time)
        s.start()
        s.stop()
        s.start()
        assert s.running
        fake_clock.advance(61)
        s.tick(now=fake_clock.now)
        assert calls == [1]
        s.stop()

    def test_mode_resolution(self, fake_clock, monkeypatch):
        schedule_registry.register('j', lambda: None, IntervalSchedule(60))
        monkeypatch.setattr(config, 'redis_url', None)
        s = Scheduler(clock=fake_clock.time)
        s.start()
        assert s.mode == 'direct'
        assert not s.has_lock
        s.stop()

        monkeypatch.setattr(config, 'redis_url', 'redis://localhost:6379')
        s2 = Scheduler(clock=fake_clock.time, queue=MemoryTaskQueue(), lock_client=_FakeLockClient())
        s2.start()
        assert s2.mode == 'queue'
        assert s2.has_lock
        s2.stop()

    def test_queue_without_redis_raises_at_start(self, fake_clock, monkeypatch):
        monkeypatch.setattr(config, 'redis_url', None)
        schedule_registry.register('j', lambda: None, IntervalSchedule(60))
        s = Scheduler(execution='queue', clock=fake_clock.time)
        with pytest.raises(ValueError):
            s.start()

    def test_invalid_execution_falls_back_to_auto(self, fake_clock, monkeypatch):
        monkeypatch.setattr(config, 'redis_url', None)
        schedule_registry.register('j', lambda: None, IntervalSchedule(60))
        s = Scheduler(execution='typo', clock=fake_clock.time)
        s.start()
        assert s.mode == 'direct'
        s.stop()


# ---------------------------------------------------------------------------
# 调度引擎（queue 模式）与触发锁
# ---------------------------------------------------------------------------

class _FakeLockClient:
    """触发锁假客户端：只实现 set(nx=, ex=) 的字典语义"""

    def __init__(self, fail=False):
        self.store = {}
        self.fail = fail
        self.calls = []

    def set(self, key, value, nx=False, ex=None):
        self.calls.append((key, nx, ex))
        if self.fail:
            raise ConnectionError('redis down')
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True

    def close(self):
        pass


class _UnavailableQueue:
    def enqueue(self, *args, **kwargs):
        raise TaskQueueUnavailable('backend down')


class TestSchedulerQueue:
    def test_enqueues_and_lock_key(self, fake_clock, monkeypatch):
        monkeypatch.setattr(config, 'redis_url', 'redis://localhost:6379')
        monkeypatch.setattr(config, 'scheduler_misfire_grace', 60)
        queue = MemoryTaskQueue()
        lock = _FakeLockClient()
        schedule_registry.register('j', lambda: None, IntervalSchedule(60))
        s = Scheduler(execution='queue', clock=fake_clock.time, queue=queue, lock_client=lock)
        s.start()
        fire_ts = int(s._states['j'].next_run)
        fake_clock.advance(61)
        results = s.tick(now=fake_clock.now)
        assert results['j'] == 'enqueued'
        assert queue.stats()['ready'] == 1
        state = s.status()['jobs']['j']
        assert state['last_result'] == 'enqueued'
        assert state['last_task_id']
        # 锁键含触发时刻；TTL = 周期(60) + 宽限(60)
        key, nx, ex = lock.calls[0]
        assert key == f'scheduler:lock:j:{fire_ts}'
        assert nx is True and ex == 120
        s.stop()

    def test_lock_held_skips_fire(self, fake_clock, monkeypatch):
        monkeypatch.setattr(config, 'redis_url', 'redis://localhost:6379')
        queue = MemoryTaskQueue()
        lock = _FakeLockClient()
        schedule_registry.register('j', lambda: None, IntervalSchedule(60))
        s = Scheduler(execution='queue', clock=fake_clock.time, queue=queue, lock_client=lock)
        s.start()
        fire_ts = int(s._states['j'].next_run)
        # 模拟另一实例已处理本次触发
        lock.store[f'scheduler:lock:j:{fire_ts}'] = 'other-instance'
        fake_clock.advance(61)
        results = s.tick(now=fake_clock.now)
        assert results['j'] == 'lock_held'
        assert queue.stats()['ready'] == 0
        s.stop()

    def test_lock_backend_error_proceeds(self, fake_clock, monkeypatch):
        monkeypatch.setattr(config, 'redis_url', 'redis://localhost:6379')
        queue = MemoryTaskQueue()
        lock = _FakeLockClient(fail=True)
        schedule_registry.register('j', lambda: None, IntervalSchedule(60))
        s = Scheduler(execution='queue', clock=fake_clock.time, queue=queue, lock_client=lock)
        s.start()
        fake_clock.advance(61)
        results = s.tick(now=fake_clock.now)
        # 锁后端故障：尽力去重语义 → 告警后放行（不让调度整体停摆）
        assert results['j'] == 'enqueued'
        s.stop()

    def test_queue_unavailable_records_error(self, fake_clock, monkeypatch):
        monkeypatch.setattr(config, 'redis_url', 'redis://localhost:6379')
        schedule_registry.register('j', lambda: None, IntervalSchedule(60))
        s = Scheduler(execution='queue', clock=fake_clock.time,
                      queue=_UnavailableQueue(), lock_client=_FakeLockClient())
        s.start()
        fake_clock.advance(61)
        results = s.tick(now=fake_clock.now)
        assert results['j'] == 'error'
        state = s.status()['jobs']['j']
        assert 'TaskQueueUnavailable' in state['last_error']
        s.stop()


class TestJobLock:
    def test_acquire_sets_nx_key(self):
        client = _FakeLockClient()
        lock = JobLock(client)
        assert lock.acquire('j', 1000.0, 120) is True
        key, nx, ex = client.calls[0]
        assert key == 'scheduler:lock:j:1000'
        assert nx is True and ex == 120

    def test_second_acquire_fails_while_held(self):
        client = _FakeLockClient()
        lock = JobLock(client)
        assert lock.acquire('j', 1000.0, 120) is True
        assert lock.acquire('j', 1000.0, 120) is False
        # 不同触发时刻（不同键）互不干扰
        assert lock.acquire('j', 2000.0, 120) is True

    def test_ttl_clamped(self):
        client = _FakeLockClient()
        lock = JobLock(client)
        lock.acquire('j', 1000.0, 0)          # 下限 1
        assert client.calls[-1][2] == 1
        lock.acquire('j', 1000.0, 10 ** 12)   # 上限 31 天
        assert client.calls[-1][2] == 31 * 24 * 3600


# ---------------------------------------------------------------------------
# 配置 / banner / 指标 / 内嵌启动
# ---------------------------------------------------------------------------

class TestSchedulerConfig:
    def test_defaults(self, monkeypatch):
        monkeypatch.delenv('SCHEDULER_EMBEDDED', raising=False)
        monkeypatch.delenv('SCHEDULER_EXECUTION', raising=False)
        monkeypatch.delenv('SCHEDULER_MISFIRE_GRACE', raising=False)
        from flask_server.config import Config
        cfg = Config()
        assert cfg.scheduler_embedded is False
        assert cfg.scheduler_execution == 'auto'
        assert cfg.scheduler_misfire_grace == 60

    def test_invalid_values_fall_back_with_warning(self, monkeypatch, capsys):
        monkeypatch.setenv('SCHEDULER_EXECUTION', 'typo')
        monkeypatch.setenv('SCHEDULER_MISFIRE_GRACE', '-5')
        from flask_server.config import Config
        cfg = Config()
        assert cfg.scheduler_execution == 'auto'
        assert cfg.scheduler_misfire_grace == 60
        captured = capsys.readouterr().out
        assert 'SCHEDULER_EXECUTION' in captured
        assert 'SCHEDULER_MISFIRE_GRACE' in captured


class TestBanner:
    def test_banner_shows_scheduler_line(self, monkeypatch):
        from flask_server.util.banner import build_banner
        monkeypatch.setattr(config, 'scheduler_embedded', False)
        lines = build_banner()
        assert any('SCHEDULER' in line for line in lines)

    def test_banner_embedded_desc(self, monkeypatch):
        from flask_server.util.banner import build_banner
        monkeypatch.setattr(config, 'scheduler_embedded', True)
        monkeypatch.setattr(config, 'scheduler_execution', 'queue')
        lines = build_banner()
        assert any('ON embedded mode=queue' in line for line in lines)

    def test_prod_warning_embedded_without_redis_multiworker(self, monkeypatch):
        from flask_server.util.banner import check_production_config
        monkeypatch.setattr(config, 'app_env', 'production')
        monkeypatch.setattr(config, 'scheduler_embedded', True)
        monkeypatch.setattr(config, 'redis_url', None)
        warnings = check_production_config(worker_num=2)
        assert any('SCHEDULER_EMBEDDED' in w for w in warnings)

    def test_no_warning_when_redis_configured(self, monkeypatch):
        from flask_server.util.banner import check_production_config
        monkeypatch.setattr(config, 'app_env', 'production')
        monkeypatch.setattr(config, 'scheduler_embedded', True)
        monkeypatch.setattr(config, 'redis_url', 'redis://localhost:6379')
        monkeypatch.setattr(config, 'scheduler_execution', 'auto')
        warnings = check_production_config(worker_num=2)
        assert not any('SCHEDULER_EMBEDDED' in w for w in warnings)

    def test_prod_warning_queue_mode_without_redis(self, monkeypatch):
        # queue 模式依赖 Redis 入队：未配置时内嵌调度器会启动失败（与 worker 数无关）
        from flask_server.util.banner import check_production_config
        monkeypatch.setattr(config, 'app_env', 'production')
        monkeypatch.setattr(config, 'scheduler_embedded', True)
        monkeypatch.setattr(config, 'redis_url', None)
        monkeypatch.setattr(config, 'scheduler_execution', 'queue')
        warnings = check_production_config(worker_num=1)
        assert any('SCHEDULER_EXECUTION=queue' in w for w in warnings)


class TestSchedulerMetrics:
    def test_inc_scheduler_job_is_safe(self):
        # 指标关闭/依赖缺失时静默跳过，绝不抛错
        from flask_server.component.metrics import inc_scheduler_job
        inc_scheduler_job('success')
        inc_scheduler_job('misfire')

    def test_bundle_has_scheduler_counter(self):
        from flask_server.component import metrics as metrics_mod
        if not metrics_mod._METRICS_AVAILABLE:
            pytest.skip('prometheus-client not installed')
        bundle = metrics_mod.MetricsBundle()
        assert bundle.scheduler_jobs is not None


class TestEmbeddedScheduler:
    def test_disabled_returns_none(self, monkeypatch):
        from flask_server.module import start_embedded_scheduler
        monkeypatch.setattr(config, 'scheduler_embedded', False)
        assert start_embedded_scheduler() is None

    def test_no_schedules_returns_none(self, monkeypatch):
        from flask_server.module import start_embedded_scheduler
        monkeypatch.setattr(config, 'scheduler_embedded', True)
        schedule_registry._items.clear()
        assert start_embedded_scheduler() is None

    def test_starts_when_enabled_with_schedule(self, monkeypatch):
        from flask_server.module import start_embedded_scheduler
        monkeypatch.setattr(config, 'scheduler_embedded', True)
        schedule_registry.register('j', lambda: None, IntervalSchedule(60))
        s = start_embedded_scheduler()
        try:
            assert s is not None
            assert s.running
        finally:
            sched_mod.reset_scheduler()

    def test_queue_mode_without_redis_degrades_to_none(self, monkeypatch):
        # 启动失败（execution=queue 但无 REDIS_URL）不能拖垮 Web 进程
        from flask_server.module import start_embedded_scheduler
        monkeypatch.setattr(config, 'scheduler_embedded', True)
        monkeypatch.setattr(config, 'redis_url', None)
        monkeypatch.setattr(config, 'scheduler_execution', 'queue')
        schedule_registry.register('j', lambda: None, IntervalSchedule(60))
        assert start_embedded_scheduler() is None


# ---------------------------------------------------------------------------
# scripts/scheduler.py CLI
# ---------------------------------------------------------------------------

class TestSchedulerScript:
    def test_list_prints_registered_schedules(self, capsys):
        schedule_registry.register('demo_job', lambda: None, IntervalSchedule(30))
        mod = load_script('scheduler')
        assert mod.main(['--list']) == 0
        out = capsys.readouterr().out
        assert 'demo_job' in out
        assert 'every 30s' in out

    def test_no_schedules_exits_zero(self, capsys):
        # "没有活可干"不是故障：退出码 0（避免容器重启循环，与 worker.py 同约定）
        schedule_registry._items.clear()
        mod = load_script('scheduler')
        assert mod.main([]) == 0
        assert '退出码 0' in capsys.readouterr().out


# ---------------------------------------------------------------------------
# 生命周期边界：僵尸循环保护 / 停止超时 / 循环异常 / 单例函数 / cron N/M 语法
# ---------------------------------------------------------------------------

class TestSchedulerLifecycle:
    def test_cron_n_over_m_syntax(self):
        # crontab 语义：分钟字段 5/10 = 5,15,25,35,45,55 分
        c = CronSchedule('5/10 * * * *')
        assert datetime.fromtimestamp(c.next_after(_ts(2026, 12, 19, 10, 7))) \
            == datetime(2026, 12, 19, 10, 15)

    def test_duplicate_schedule_overwrites_with_warning(self):
        schedule_registry.register('j', lambda: None, IntervalSchedule(60))
        def second():
            pass
        schedule_registry.register('j', second, IntervalSchedule(60))
        assert schedule_registry.get('j').func is second

    def test_registry_clear(self):
        schedule_registry.register('j', lambda: None, IntervalSchedule(60))
        schedule_registry.clear()
        assert schedule_registry.names == []

    def test_job_lock_close_is_safe(self):
        JobLock(_FakeLockClient()).close()

        class BadClient:
            def close(self):
                raise ConnectionError('close failed')

        JobLock(BadClient()).close()   # 关闭失败不抛错

    def test_lock_client_built_from_redis_url(self, monkeypatch):
        # 配置了 REDIS_URL 时自动构建锁客户端（from_url 不连接，构建后关闭）
        monkeypatch.setattr(config, 'redis_url', 'redis://localhost:6379')
        s = Scheduler(clock=time.time)
        assert s.has_lock
        s._job_lock._client.close()

    def test_lock_client_failure_degrades_to_none(self, monkeypatch):
        monkeypatch.setattr(config, 'redis_url', 'redis://localhost:6379')

        def boom():
            raise ValueError('bad url')

        monkeypatch.setattr(sched_mod, '_build_lock_client', boom)
        s = Scheduler(clock=time.time)
        assert not s.has_lock   # 锁客户端构建失败：降级为无锁，调度器照常可用

    def test_fmt_ts_none(self):
        assert sched_mod._fmt_ts(None) == '-'

    def test_start_twice_while_running_ignored(self, fake_clock):
        schedule_registry.register('j', lambda: None, IntervalSchedule(60))
        s = _make_direct(fake_clock.time)
        s.start()
        try:
            s.start()   # 已在运行：告警并忽略，不产生第二个循环
            assert s.running
        finally:
            s.stop()

    def test_zombie_loop_thread_blocks_restart(self, fake_clock):
        # stop() 超时后旧循环仍存活的场景：_stop 已置位但线程 alive → start() 必须拒绝
        schedule_registry.register('j', lambda: None, IntervalSchedule(60))
        s = _make_direct(fake_clock.time)
        dummy = threading.Thread(target=lambda: time.sleep(0.3), daemon=True)
        dummy.start()
        s._stop.set()
        s._thread = dummy
        s.start()
        assert s._thread is dummy   # 未被替换：_stop.clear() 不会让旧循环复活
        dummy.join()

    def test_stop_timeout_keeps_alive_loop_thread(self, fake_clock, monkeypatch):
        schedule_registry.register('j', lambda: None, IntervalSchedule(60))
        s = _make_direct(fake_clock.time)
        release = threading.Event()
        # tick 阻塞模拟"卡住的循环"：stop() join 超时后必须保留线程引用
        monkeypatch.setattr(s, 'tick', lambda *a, **k: release.wait(5))
        s.start()
        s.stop(timeout=0.2)
        assert s._thread is not None
        release.set()
        s._thread.join(3)

    def test_stop_timeout_with_stuck_job(self, fake_clock):
        # 任务永不结束：stop(timeout) 等 running 标志到时限 → 告警 stuck 后返回
        release = threading.Event()
        schedule_registry.register('j', lambda: release.wait(10), IntervalSchedule(60))
        s = Scheduler(execution='direct', clock=fake_clock.time)   # 真实线程 runner
        s.start()
        fake_clock.advance(61)
        s.tick(now=fake_clock.now)   # 触发：job 线程等待 release
        s.stop(timeout=0.15)         # 时限内任务未结束：stuck 告警（不无限等待）
        release.set()

    def test_run_forever_without_jobs_returns_immediately(self):
        s = _make_direct(time.time)
        s.run_forever()      # 无调度计划：直接返回，不阻塞
        assert not s.running

    def test_run_forever_stops_via_stop(self, fake_clock):
        schedule_registry.register('j', lambda: None, IntervalSchedule(60))
        s = _make_direct(fake_clock.time)
        timer = threading.Timer(0.3, s.stop)
        timer.start()
        try:
            s.run_forever()   # 阻塞约 0.3s 后被 stop() 结束
        finally:
            timer.cancel()
        assert not s.running

    def test_loop_survives_tick_exception(self, fake_clock, monkeypatch):
        # 单次 tick 异常不能打死触发线程：告警后退避重试
        schedule_registry.register('j', lambda: None, IntervalSchedule(60))
        s = _make_direct(fake_clock.time)
        calls = {'n': 0}

        def flaky(*a, **k):
            calls['n'] += 1
            if calls['n'] == 1:
                raise RuntimeError('boom')
            return {}

        monkeypatch.setattr(s, 'tick', flaky)
        s.start()
        deadline = time.time() + 3
        while calls['n'] < 2 and time.time() < deadline:
            time.sleep(0.05)
        assert calls['n'] >= 2
        s.stop()

    def test_seconds_to_next_due_without_jobs(self):
        s = Scheduler(clock=time.time)
        assert s._seconds_to_next_due() == 3600.0

    def test_tick_disables_unsatisfiable_schedule(self, fake_clock):
        # 防御分支：计划的 next_after 返回 None（理论上注册期已拦截）→ 禁用该任务
        class DeadSchedule:
            def next_after(self, after_ts):
                return None

            def describe(self):
                return 'dead'

        schedule_registry.register('j', lambda: None, DeadSchedule())
        s = _make_direct(fake_clock.time)
        s.start()
        fake_clock.advance(61)
        results = s.tick(now=fake_clock.now)
        assert results == {}
        assert s.status()['jobs'] == {}
        s.stop()

    def test_tick_catches_baseexception_from_handler(self, fake_clock):
        # handler 抛 BaseException（如 sys.exit）：tick 兜住记 error，
        # _run_direct 的 finally 已复位 running（后续触发不被阻塞）
        def die():
            raise SystemExit('bye')

        schedule_registry.register('j', die, IntervalSchedule(60))
        s = _make_direct(fake_clock.time)
        s.start()
        fake_clock.advance(61)
        results = s.tick(now=fake_clock.now)
        assert results['j'] == 'error'
        assert not s.status()['jobs']['j']['running']
        s.stop()

    def test_singleton_lifecycle(self, fake_clock):
        schedule_registry.register('j', lambda: None, IntervalSchedule(60))
        try:
            s1 = sched_mod.start_scheduler(clock=fake_clock.time)
            assert s1.running
            assert sched_mod.get_scheduler() is s1
            # 已在运行：重复 start_scheduler 返回同一实例
            assert sched_mod.start_scheduler(clock=fake_clock.time) is s1
            sched_mod.stop_scheduler()
            assert not s1.running
            # 停止后重建：新实例
            s3 = sched_mod.start_scheduler(clock=fake_clock.time)
            assert s3 is not s1 and s3.running
        finally:
            sched_mod.reset_scheduler()

    def test_reset_scheduler_swallows_stop_error(self):
        class BadScheduler:
            def stop(self):
                raise RuntimeError('stop failed')

        sched_mod._scheduler = BadScheduler()
        sched_mod.reset_scheduler()   # stop 异常被吞掉，引用被清空
        assert sched_mod._scheduler is None
