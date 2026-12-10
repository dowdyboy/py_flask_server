"""eventlet `monkey_patch()` 的**导入期**引导。

为什么必须有这个模块
--------------------
eventlet 的 monkey_patch 是通过替换标准库里的 `socket` / `select` / `threading`
等对象来工作的，官方要求它必须在**任何**相关模块被导入之前执行。若在
Flask / Werkzeug 已经导入之后再打补丁，eventlet 会尝试遍历并"升级"已存在的对象，
遇到 werkzeug 的 LocalProxy 时抛：

    An exception was thrown while monkey_patching for eventlet ...
    RuntimeError: Working outside of application context
    Error: do not call blocking functions from the mainloop

表现为每个 gunicorn worker 刷若干条异常 / SIGTERM 退出码异常。

正确用法（三个入口脚本的第一句）
--------------------------------
    from flask_server.async_bootstrap import prepare_async_mode
    prepare_async_mode()          # 必须在 `import flask_server.wsgi` 之前
    from flask_server.wsgi import app

`prepare_async_mode()` 只读配置（含项目根 `.env`），不返回 app，也不导入 Flask。
未启用 SocketIO 或未选择 eventlet 时它是零副作用的空操作。
"""

import os
import sys
from pathlib import Path

# 进程内只 patch 一次（重复 monkey_patch 会二次替换标准库对象）
_PATCHED = False

_TRUTHY = ('1', 'true', 'yes', 'on')

_PROJECT_DIR = Path(__file__).resolve().parent.parent
_DOTENV_CACHE = None


def _dotenv_values():
    """项目根 `.env` 的键值（懒加载并缓存）。

    使用 python-dotenv 而**不是** `flask_server.config`：后者对外暴露的是 ConfigProxy，
    读任意属性都会 `from flask import current_app`（见 config.py 的代理实现），
    等于在打补丁之前就把 Flask/Werkzeug 拉进来——正是要避免的事。
    """
    global _DOTENV_CACHE
    if _DOTENV_CACHE is None:
        try:
            from dotenv import dotenv_values
            _DOTENV_CACHE = dotenv_values(_PROJECT_DIR / '.env')
        except Exception:      # 依赖缺失/文件损坏都不该阻断启动
            _DOTENV_CACHE = {}
    return _DOTENV_CACHE


def _env(name, default=''):
    """读环境变量：进程环境优先，其次项目根 `.env`（与 config.py 的 load_dotenv 一致）。"""
    value = os.environ.get(name)
    if value is None:
        value = _dotenv_values().get(name)
    if value is None:
        return default
    # 去空白 → 去引号 → 再去空白（.env 里常见 KEY=" value " 这种写法）
    return str(value).strip().strip('"\'').strip()


def requested_async_mode():
    """返回 (socketio_enabled, async_mode)，同时考虑环境变量与项目根 `.env`。

    刻意**不**导入 `flask_server.config`：它的 ConfigProxy 一被访问就会导入 Flask，
    而本函数存在的意义就是在 Flask 导入前完成 eventlet 补丁。
    """
    enabled = _env('SOCKETIO_ENABLED', 'false').lower() in _TRUTHY
    mode = _env('SOCKETIO_ASYNC_MODE', 'threading').lower() or 'threading'
    return enabled, mode


def _make_repatch_noop(eventlet_module):
    """把 `eventlet.monkey_patch` 替换成空操作（本进程已经打过补丁）。

    为什么需要：gunicorn 的 `EventletWorker.init_process()` 会**无条件**再打一次补丁
    （`gunicorn/workers/geventlet.py::patch → eventlet.monkey_patch()`），
    而 eventlet 的 monkey_patch **不是幂等的**：第二次调用会遍历 `sys.modules` 里
    已导入的模块并"升级"其中的对象，碰到 werkzeug 的 LocalProxy 就抛
    "An exception was thrown while monkey_patching ... Working outside of application
    context"（每个 worker 刷若干条，SIGTERM 退出码也会变 1）。

    主进程在导入 Flask 之前已经打过补丁，worker 是从主进程 fork 出来的，
    补丁状态已继承，再打一次没有意义。这里在"已打补丁"之后把入口替换为空操作，
    等效于给 eventlet 补上它缺失的幂等性。保留原函数引用便于排查。
    """
    original = getattr(eventlet_module, 'monkey_patch', None)
    if original is None or getattr(original, '_flask_server_noop', False):
        return
    def _already_patched(*args, **kwargs):
        return None
    _already_patched._flask_server_noop = True
    _already_patched._flask_server_original = original
    eventlet_module.monkey_patch = _already_patched


def prepare_async_mode():
    """按配置在导入期执行 `eventlet.monkey_patch()`。

    Returns:
        str: 实际生效的 async_mode（`eventlet` 或 `threading`）。
        请求 eventlet 但未安装 eventlet 时降级为 `threading` 并告警。
    """
    global _PATCHED
    enabled, mode = requested_async_mode()
    if not enabled or mode != 'eventlet':
        return mode
    try:
        import eventlet
    except ImportError:
        print('[WARN] SOCKETIO_ASYNC_MODE=eventlet but eventlet is not installed; '
              'falling back to threading (SocketIO will still work over polling)',
              file=sys.stderr)
        return 'threading'
    if not _PATCHED:
        # os=False 是刻意的：eventlet 会把 os.read/os.write 也换成"绿色"版本，
        # 而 gunicorn 的 arbiter 在信号处理里对自己的 wakeup 管道做 os.write()
        # （gunicorn/arbiter.py::wakeup），在主线程（hub）里调绿色 os.write 会抛
        #   RuntimeError: do not call blocking functions from the mainloop
        # → gunicorn 以退出码 1 结束（容器里表现为"优雅停止=失败"）。
        # 不打 os 补丁不影响 SocketIO：网络 I/O 走的是被补丁的 socket/select，
        # 而 os 补丁主要影响 os.fork / 管道读写 —— 这两者交给原生实现才对。
        eventlet.monkey_patch(os=False)
        _PATCHED = True
        # worker 里 gunicorn 会再打一次（不幂等）→ 让它变成 no-op
        _make_repatch_noop(eventlet)
    return 'eventlet'


def is_patched():
    """本进程是否已执行过 eventlet monkey_patch（工厂据此决定是否降级）。"""
    return _PATCHED


def reset_for_tests():      # pragma: no cover - 仅测试使用
    """重置内部状态，便于测试重复调用不同分支。"""
    global _PATCHED
    _PATCHED = False
