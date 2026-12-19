"""测试辅助：按项目约定用 importlib 加载 scripts/ 下的一次性脚本模块。

与 tests/test_task_replay.py 的 _load_cli 同一模式：脚本不是包，
不能直接 import，用 spec_from_file_location 按需加载。
"""

import importlib.util
import os

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_script(name):
    """加载 scripts/<name>.py 并返回模块对象"""
    path = os.path.join(_ROOT, 'scripts', f'{name}.py')
    spec = importlib.util.spec_from_file_location(f'{name}_under_test', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
