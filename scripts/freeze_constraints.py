#!/usr/bin/env python
"""从**当前已安装环境**导出运行时依赖的完整锁定版本（constraints.txt）。

为什么需要：`requirements.txt` 只写了下界（`Flask>=3.1.2,<4.0`），CI 与生产每次装出来的
版本可能不同（`flask-smorest 0.42` 与 `0.47` 行为就有差异），线上问题难以复现。

用法：
    # 在一个干净环境里装好运行时依赖（不要装 dev 依赖，避免把 pytest 等锁进去）
    pip install -r requirements.txt
    python scripts/freeze_constraints.py            # 生成/覆盖 constraints.txt

    # 之后用它锁定安装（CI 与生产）
    pip install -r requirements.txt -c constraints.txt

只会收录 requirements.txt 中直接依赖及其传递依赖的闭包，不会把环境里其它包写进去。

闭包按**支持矩阵的并集**计算：依赖标记同时对当前环境与最低支持 Python（3.10）
求值，任一环境需要即收录——否则在 3.11+ 环境生成时会丢掉只有 3.10 才需要的
backport（redis 的 async-timeout、alembic 的 tomli），3.10 的 CI 矩阵随即红。
当前环境未安装但现有锁文件已有 pin 的成员（即这类 backport）保留原 pin。

闭包里有包未安装时**拒绝生成**（退出码 1）：残缺的约束比没有约束更危险——
它让人以为"已经锁定"，实际缺的包在 CI/生产装的是未锁定版本。
（历史教训：0.9.2 加 cryptography 时 lock 被手工编辑，漏了它的传递依赖
cffi/pycparser，直到 aarch64 离线打包才发现。）
"""

import argparse
import os
import sys
from importlib.metadata import PackageNotFoundError, version

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# CI 测试矩阵的最低 Python 版本：backport 依赖按此版本评估（并集闭包的另一半）
OLDEST_SUPPORTED_PYTHON = '3.10'
HEADER = """\
# 运行时依赖锁定（constraints）：只锁定版本，不改变依赖关系
# 生成方式：python scripts/freeze_constraints.py（需先 pip install -r requirements.txt）
# 使用方式：pip install -r requirements.txt -c constraints.txt
# 升级依赖时：改 requirements.txt → 重装 → 重新生成本文件 → 跑全量测试
# 注：平台相关的传递依赖（如 Windows 才用的 colorama）会一并锁定，
#     其它平台安装时不会被用到，对安装结果无影响。
"""


def _requirement_name(spec):
    """从 PEP 508 需求串里取包名（去掉 extras / 版本区间 / marker）"""
    from packaging.requirements import Requirement
    return Requirement(spec).name


def _direct_requirements():
    """读取 requirements.txt 中的直接依赖声明（跳过注释/空行）"""
    path = os.path.join(PROJECT_ROOT, 'requirements.txt')
    with open(path, 'r', encoding='utf-8') as f:
        return [line.strip() for line in f
                if line.strip() and not line.strip().startswith('#')]


def _runtime_closure(direct_specs):
    """计算依赖闭包（只保留当前平台上真正生效的依赖）

    依赖标记同时对**当前环境**与**最低支持 Python 环境**求值（并集）——
    保证生成的锁文件覆盖整个支持矩阵（如 <3.11 才需要的 async-timeout/tomli
    不会因为在 3.11+ 环境运行本脚本而丢失）。

    返回 {规范化包名: 展示用包名}：包名大小写在不同依赖声明里可能不一致
    （`Flask` / `flask`、`MarkupSafe` / `markupsafe`），需按 PEP 503 规范化去重，
    否则会生成两行重复的约束。
    """
    from importlib.metadata import requires

    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    # 两个评估环境：当前 + 最低支持版本（仅覆盖 Python 版本相关键，平台键沿用
    # 当前环境——freeze 通常在 Linux/CI 跑，平台差异由 colorama 先例与"跨平台
    # 一并锁定"的头部注释覆盖）。环境字典手工构建（PEP 508 标准 marker 键集，
    # 只用 stdlib）：packaging 的 DefaultContext 并非所有版本都导出，不可依赖
    import platform
    import sys as _sys

    current_env = {
        'python_version': f'{_sys.version_info.major}.{_sys.version_info.minor}',
        'python_full_version': platform.python_version(),
        'os_name': os.name,
        'sys_platform': _sys.platform,
        'platform_machine': platform.machine(),
        'platform_system': platform.system(),
        'platform_release': platform.release(),
        'platform_version': platform.version(),
        'platform_python_implementation': platform.python_implementation(),
        'implementation_name': platform.python_implementation().lower(),
        'implementation_version': platform.python_version(),
        'extra': '',
    }
    oldest_env = dict(current_env)
    oldest_env['python_version'] = OLDEST_SUPPORTED_PYTHON
    oldest_env['python_full_version'] = f'{OLDEST_SUPPORTED_PYTHON}.13'
    marker_envs = (current_env, oldest_env)

    names = {}          # canonical -> 展示名

    def _add(name):
        key = canonicalize_name(name)
        names.setdefault(key, name)
        return key

    for spec in direct_specs:
        _add(_requirement_name(spec))

    pending = list(names)
    processed = set()
    while pending:
        key = pending.pop()
        if key in processed:
            continue
        processed.add(key)
        display = names[key]
        try:
            deps = requires(display) or []
        except PackageNotFoundError:
            print(f'[WARN] 未安装：{display}（跳过其传递依赖）', file=sys.stderr)
            continue
        for raw in deps:
            try:
                req = Requirement(raw)
            except Exception:      # 非法/带环境标记的需求串，跳过
                continue
            if req.marker is not None:
                # 并集评估：任一环境（当前 / 最低支持版本）需要即收录。
                # 注意不能先按当前环境短路——否则 3.11+ 环境里 <3.11 才需要的
                # backport（async-timeout/tomli）会被丢掉，3.10 CI 矩阵随即红
                if not any(req.marker.evaluate(env) for env in marker_envs):
                    continue       # 两个环境都不适用
            dep_key = _add(req.name)
            if dep_key not in processed:
                pending.append(dep_key)
    return names


def _existing_pins(path):
    """读取现有 constraints.txt → {规范化包名: 'Name==version'}。

    用于保留"当前环境未安装、但锁文件已有 pin"的版本条件 backport
    （在 3.11+ 环境重新生成时 async-timeout/tomli 不会丢）。
    """
    from packaging.utils import canonicalize_name

    pins = {}
    if os.path.isfile(path):
        with open(path, encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '==' in line:
                    name, ver = line.split('==', 1)
                    pins[canonicalize_name(name)] = f'{name}=={ver.strip()}'
    return pins


def main():
    parser = argparse.ArgumentParser(description='导出运行时依赖锁定文件')
    parser.add_argument('--output', default=os.path.join(PROJECT_ROOT, 'constraints.txt'))
    args = parser.parse_args()

    direct = _direct_requirements()
    names = _runtime_closure(direct)
    # 保留 pin 的来源是**规范锁文件**（不是 --output——输出到别处时也要能保留
    # 现有锁文件里的 backport pin）
    existing = _existing_pins(os.path.join(PROJECT_ROOT, 'constraints.txt'))

    lines = []
    missing = []
    for key in sorted(names, key=str.lower):
        display = names[key]
        try:
            lines.append(f'{display}=={version(display)}')
        except PackageNotFoundError:
            pin = existing.get(key)
            if pin:
                # 版本条件 backport（当前环境不需要、锁文件已有 pin）：保留原 pin
                lines.append(pin)
                print(f'[note] 保留现有 pin（当前环境未安装）：{pin}',
                      file=sys.stderr)
            else:
                missing.append(display)
                print(f'[WARN] 未安装，未锁定：{display}', file=sys.stderr)

    # 一个包都没解析到 => 当前环境显然没装运行时依赖。此时**绝不能**覆盖已有锁文件：
    # 修复前无条件 open(..., 'w') 会把 constraints.txt 清成只剩 header 且退出码为 0，
    # 之后 `pip install -c constraints.txt` 就变成"无约束安装"，锁文件静默失效。
    if not lines:
        print('[ERROR] 未解析到任何依赖（当前环境可能未安装运行时依赖），'
              f'拒绝覆盖 {args.output}', file=sys.stderr)
        sys.exit(1)
    if missing:
        # 不完整的 lock 比没有 lock 更危险（见模块 docstring 的历史教训）：拒绝写入
        print(f'[ERROR] 闭包中有 {len(missing)} 个包未安装，无法生成完整锁定：'
              f'{", ".join(missing)}', file=sys.stderr)
        print('        请先在一个干净环境里 pip install -r requirements.txt 再重新生成',
              file=sys.stderr)
        sys.exit(1)

    # 原子替换：先写临时文件再 os.replace，避免中途失败把已有锁文件截断
    tmp_path = f'{args.output}.tmp'
    with open(tmp_path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(HEADER)
        f.write('\n'.join(lines))
        f.write('\n')
    os.replace(tmp_path, args.output)

    print(f'[OK] 已写入 {args.output}（{len(lines)} 个包）')


if __name__ == '__main__':
    main()
