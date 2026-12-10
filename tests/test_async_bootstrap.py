"""eventlet 导入期引导（flask_server.async_bootstrap）测试。

覆盖：模式判定、未启用时零副作用、eventlet 缺失时降级、只 patch 一次。
"""

import sys
import types

import pytest

from flask_server import async_bootstrap


@pytest.fixture(autouse=True)
def _reset_patch_state():
    async_bootstrap.reset_for_tests()
    yield
    async_bootstrap.reset_for_tests()


def test_requested_async_mode_reads_env(monkeypatch):
    """模式来自环境变量（与项目根 .env），返回 (enabled, mode)"""
    monkeypatch.setenv('SOCKETIO_ENABLED', 'true')
    monkeypatch.setenv('SOCKETIO_ASYNC_MODE', 'eventlet')
    assert async_bootstrap.requested_async_mode() == (True, 'eventlet')


def test_requested_async_mode_defaults_to_threading(monkeypatch):
    monkeypatch.delenv('SOCKETIO_ENABLED', raising=False)
    monkeypatch.delenv('SOCKETIO_ASYNC_MODE', raising=False)
    monkeypatch.setattr(async_bootstrap, '_dotenv_values', lambda: {})
    assert async_bootstrap.requested_async_mode() == (False, 'threading')


def test_requested_async_mode_falls_back_to_dotenv(monkeypatch):
    """环境变量缺失时读项目根 .env（用户常把 SOCKETIO_* 写在 .env 里）"""
    monkeypatch.delenv('SOCKETIO_ENABLED', raising=False)
    monkeypatch.delenv('SOCKETIO_ASYNC_MODE', raising=False)
    monkeypatch.setattr(async_bootstrap, '_dotenv_values',
                        lambda: {'SOCKETIO_ENABLED': 'true', 'SOCKETIO_ASYNC_MODE': 'eventlet'})
    assert async_bootstrap.requested_async_mode() == (True, 'eventlet')


def test_requested_async_mode_strips_quotes(monkeypatch):
    monkeypatch.setenv('SOCKETIO_ENABLED', 'true')
    monkeypatch.setenv('SOCKETIO_ASYNC_MODE', '" eventlet "')
    assert async_bootstrap.requested_async_mode() == (True, 'eventlet')


def test_bootstrap_does_not_import_flask():
    """核心约束：本模块（及 prepare_async_mode 的判定路径）不得导入 Flask。

    一旦导入，eventlet 的 monkey_patch 就"打晚了"——这正是修复前的缺陷
    （ConfigProxy 读属性会 from flask import current_app）。
    """
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    code = ('import sys; import flask_server.async_bootstrap as b; '
            'b.requested_async_mode(); '
            'mods = [m for m in sys.modules if m.split(".")[0] in ("flask", "werkzeug")]; '
            'print(len(mods))')
    out = subprocess.run([sys.executable, '-c', code], cwd=str(root),
                         capture_output=True, text=True, check=True)
    assert out.stdout.strip() == '0', f'导入期拉进了 Flask/Werkzeug: {out.stdout}'


def test_prepare_is_noop_when_socketio_disabled(monkeypatch):
    """未启用 SocketIO：不导入 eventlet、不 patch"""
    monkeypatch.setattr(async_bootstrap, 'requested_async_mode', lambda: (False, 'eventlet'))
    assert async_bootstrap.prepare_async_mode() == 'eventlet'
    assert async_bootstrap.is_patched() is False


def test_prepare_is_noop_for_threading_mode(monkeypatch):
    monkeypatch.setattr(async_bootstrap, 'requested_async_mode', lambda: (True, 'threading'))
    assert async_bootstrap.prepare_async_mode() == 'threading'
    assert async_bootstrap.is_patched() is False


def test_prepare_falls_back_when_eventlet_missing(monkeypatch, capsys):
    """请求 eventlet 但未安装：降级 threading 并告警，不阻断启动"""
    monkeypatch.setattr(async_bootstrap, 'requested_async_mode', lambda: (True, 'eventlet'))
    monkeypatch.setitem(sys.modules, 'eventlet', None)   # 让 `import eventlet` 抛 ImportError
    assert async_bootstrap.prepare_async_mode() == 'threading'
    assert async_bootstrap.is_patched() is False
    assert 'eventlet is not installed' in capsys.readouterr().err


def test_prepare_patches_exactly_once(monkeypatch):
    """重复调用只 patch 一次（二次 monkey_patch 会重复替换标准库对象）"""
    calls = []

    def fake_patch(**kwargs):
        calls.append(kwargs)

    fake = types.SimpleNamespace(monkey_patch=fake_patch)
    monkeypatch.setitem(sys.modules, 'eventlet', fake)
    monkeypatch.setattr(async_bootstrap, 'requested_async_mode', lambda: (True, 'eventlet'))

    assert async_bootstrap.prepare_async_mode() == 'eventlet'
    assert async_bootstrap.is_patched() is True
    assert async_bootstrap.prepare_async_mode() == 'eventlet'
    assert len(calls) == 1
    # os=False 是刻意配置：否则 gunicorn arbiter 的 wakeup 管道写入会报
    # "do not call blocking functions from the mainloop"，SIGTERM 退出码变 1
    assert calls[0] == {'os': False}


def test_repatch_becomes_noop_for_gunicorn_worker(monkeypatch):
    """打补丁后 `eventlet.monkey_patch` 必须变成空操作。

    gunicorn 的 EventletWorker.init_process() 会无条件再打一次，而 eventlet 的
    monkey_patch 不幂等（第二次遍历已导入模块会抛
    "Working outside of application context"）。worker 是 fork 出来的，
    继承主进程的补丁状态，再打一次毫无意义。
    """
    calls = []
    fake = types.SimpleNamespace(monkey_patch=lambda **kwargs: calls.append(kwargs))
    monkeypatch.setitem(sys.modules, 'eventlet', fake)
    monkeypatch.setattr(async_bootstrap, 'requested_async_mode', lambda: (True, 'eventlet'))

    async_bootstrap.prepare_async_mode()
    assert len(calls) == 1

    # 模拟 gunicorn worker 里的第二次调用
    import sys as _sys
    _sys.modules['eventlet'].monkey_patch()
    assert len(calls) == 1, '第二次调用必须是 no-op'
    assert _sys.modules['eventlet'].monkey_patch._flask_server_original is not None
