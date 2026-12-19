"""freeze_constraints 回归测试：constraints.txt 必须覆盖 requirements.txt 的依赖闭包。

背景：0.9.2 给 requirements.txt 加 cryptography 时，constraints.txt 被手工编辑而
没有重跑 freeze，漏掉了它的传递依赖 cffi/pycparser——直到 aarch64 离线打包按 wheel
元数据做闭包校验时才暴露。本测试把"闭包 ⊆ constraints"变成机器检查：CI 环境装齐
了运行时依赖，_runtime_closure 算出的每个包都必须出现在锁文件里。
"""

import importlib.util
import os
import re

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT_PATH = os.path.join(PROJECT_ROOT, 'scripts', 'freeze_constraints.py')
CONSTRAINTS_PATH = os.path.join(PROJECT_ROOT, 'constraints.txt')


def _load_freeze_module():
    """scripts/ 下的脚本不是包，按项目约定用 importlib 按需加载"""
    spec = importlib.util.spec_from_file_location('freeze_constraints_under_test', SCRIPT_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _canonical(name):
    """PEP 503 规范化（不依赖 packaging，测试保持零额外依赖）"""
    return re.sub(r'[-_.]+', '-', name).lower()


def _locked_names():
    names = set()
    with open(CONSTRAINTS_PATH, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith('#') and '==' in line:
                names.add(_canonical(line.split('==', 1)[0]))
    return names


def test_constraints_cover_runtime_closure():
    """依赖闭包里的每个包都必须在 constraints.txt 里（防手工编辑漏锁）"""
    mod = _load_freeze_module()
    direct = mod._direct_requirements()
    assert direct, '未能从 requirements.txt 解析出直接依赖'
    closure = mod._runtime_closure(direct)   # {canonical: display}
    assert len(closure) > 10, '闭包计算结果异常偏小（环境未装运行时依赖？）'
    locked = _locked_names()
    missing = sorted(disp for key, disp in closure.items() if key not in locked)
    assert not missing, (
        f'constraints.txt 缺少依赖闭包中的包: {missing} '
        '（运行 python scripts/freeze_constraints.py 重新生成）'
    )


def test_closure_includes_cryptography_transitive_deps():
    """具体回归：cryptography 的传递依赖 cffi（及 cffi 的 pycparser）必须在闭包内。

    上一个用例只保证"闭包内的都锁了"——若闭包计算本身回归（比如标记评估被改坏，
    cffi 从闭包里消失），它会空转通过。本用例直接锁定闭包计算的正确性。
    """
    mod = _load_freeze_module()
    closure = mod._runtime_closure(mod._direct_requirements())
    assert 'cffi' in closure, 'cryptography 的传递依赖 cffi 不在闭包内（标记评估回归？）'
    assert 'pycparser' in closure, 'cffi 的传递依赖 pycparser 不在闭包内'
    # 且它们确实被锁定
    locked = _locked_names()
    assert 'cffi' in locked and 'pycparser' in locked
