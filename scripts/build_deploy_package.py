#!/usr/bin/env python
"""部署包构建/校验工具（在有网机器上运行；板子离线安装用）。

把 deployments/<arch>/ 的离线部署包重新生成或校验一遍：

    python scripts/build_deploy_package.py --arch armv7
    python scripts/build_deploy_package.py --arch aarch64 --skip-download   # 只校验不下载
    python scripts/build_deploy_package.py --arch aarch64 --allow-missing-runtime

做这些事（对应 README 第 14 节的手工流程，全部自动化）：
  1. 解析 requirements.lock.txt（版本以 lock 为准——它手工维护、与 wheels 一一对应）
  2. 范围检查：lock 的每个版本必须满足 requirements.txt 的区间；
     requirements.txt 的每个直接依赖必须在 lock 里（防漂移，0.9.2 前科见 CHANGELOG）
  3. 逐包 `pip download --no-deps`（带 --platform/--python-version 交叉下载）：
     ⚠️ 不能 `-r requirements.txt` 整体解析——pip 按**构建机**平台评估环境标记，
     会要求 greenlet/colorama 等构建机依赖（目标板不需要），必然 ResolutionImpossible；
     也不能带上构建机不存在的包（cryptography 无 armv7 wheel）
  4. 闭包校验：解析每个 wheel 的 METADATA，按**目标板环境**（py3.11/linux/<arch>，
     不装 extras）评估 Requires-Dist 标记——缺包直接报错（cffi 漏锁前科见 CHANGELOG）
  5. 生成 SHA256SUMS（保留原注释头；runtime 行在 tarball 存在时写入；LF 无 BOM）
  6. 自验：重算全部哈希与 SHA256SUMS 比对

wheels/ 与 runtime/ 按仓库约定不进 git（二进制随介质走），本脚本只改工作区文件。
"""

import argparse
import hashlib
import os
import re
import subprocess
import sys
import tarfile
import zipfile

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 每个架构的交叉下载参数与目标环境（README 第 14 节的 --platform 组合）
ARCH_CONFIG = {
    'armv7': {
        'platforms': ['manylinux2014_armv7l', 'manylinux_2_17_armv7l', 'linux_armv7l'],
        'machine': 'armv7l',
        'runtime_glob': 'cpython-*-armv7-*.tar.gz',
        'runtime_hint': ('https://github.com/astral-sh/python-build-standalone/releases '
                         '（选 *-armv7-unknown-linux-gnueabihf-install_only.tar.gz）'),
        # 该架构下 requirements.txt 直接依赖里"有意排除"的包（不能/不需要进 lock）
        'lock_exclusions': {
            'cryptography': '无 armv7 wheel；板子默认 SQLite 用不到'
                            '（仅 MySQL 8 caching_sha2_password 认证需要）',
        },
    },
    'aarch64': {
        'platforms': ['manylinux2014_aarch64', 'manylinux_2_17_aarch64',
                      'manylinux_2_28_aarch64', 'manylinux_2_31_aarch64', 'linux_aarch64'],
        'machine': 'aarch64',
        'runtime_glob': 'cpython-*-aarch64-*.tar.gz',
        'runtime_hint': ('https://github.com/astral-sh/python-build-standalone/releases '
                         '（选 *-aarch64-unknown-linux-gnu-install_only.tar.gz）'),
        'lock_exclusions': {},
    },
}

def _canonical(name: str) -> str:
    """PEP 503 规范化（大小写/分隔符不敏感比对）"""
    return re.sub(r'[-_.]+', '-', name).lower()


def _version_key(version: str):
    """数字版本近似排序键（本依赖树全是数字版本；含 rc/dev 后缀时不保证精确）"""
    return tuple(int(x) for x in re.findall(r'\d+', version))


def parse_lock(text: str):
    """解析 lock 文本 → [(name, version)]（跳过注释/空行）"""
    entries = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        if '==' not in line:
            raise ValueError(f'lock 行格式非法（应为 name==version）: {line!r}')
        name, version = line.split('==', 1)
        entries.append((name.strip(), version.strip()))
    return entries


def _parse_direct_requirements(text: str):
    """requirements.txt 直接依赖 → [(canonical_name, spec_string)]（跳过注释/空行）"""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        m = re.match(r'^([A-Za-z0-9_.-]+)\s*(.*)$', line)
        if not m:
            continue
        name, spec = m.group(1), m.group(2).strip()
        out.append((_canonical(name), spec))
    return out


def _satisfies(version: str, spec: str) -> bool:
    """极简区间判断：支持 >=,<=,>,<,==,!= 逗号组合（本仓库 requirements.txt 的写法）"""
    for part in [p.strip() for p in spec.split(',') if p.strip()]:
        m = re.match(r'^(>=|<=|==|!=|>|<)(.+)$', part)
        if not m:
            return False      # 不认识的语法一律判不满足（宁可误报也不放过漂移）
        op, bound = m.group(1), m.group(2).strip()
        vk, bk = _version_key(version), _version_key(bound)
        ok = {'>=': vk >= bk, '<=': vk <= bk, '==': vk == bk,
              '!=': vk != bk, '>': vk > bk, '<': vk < bk}[op]
        if not ok:
            return False
    return True


def check_lock_ranges(lock_entries, requirements_text: str, exclusions=None):
    """lock 与 requirements.txt 的一致性检查 → (错误列表, 有意排除列表)。

    两个方向都查：
      - lock 里每个有约束的版本必须满足 requirements.txt 的区间（防 lock 漂移）
      - requirements.txt 的每个直接依赖必须在 lock 里（防漏锁，如当年的 cryptography）

    exclusions: {规范化名: 原因}——该架构下有意排除的包（如 armv7 没有 cryptography
    wheel），不计为"缺漏"，单独返回供展示。
    """
    errors = []
    excluded = []
    locked = {_canonical(n): v for n, v in lock_entries}
    exclusions = exclusions or {}
    for canon, spec in _parse_direct_requirements(requirements_text):
        if canon not in locked:
            if canon in exclusions:
                excluded.append((canon, exclusions[canon]))
            else:
                errors.append(f'lock 缺少 requirements.txt 的直接依赖: {canon}')
            continue
        if spec and not _satisfies(locked[canon], spec):
            errors.append(f'{locked[canon]} 不满足 requirements.txt 的约束 '
                          f'({canon}{spec})，lock 已漂移')
    return errors, excluded


def _load_packaging():
    """优先用已安装的 packaging，退回 pip 内置（构建机最小环境也能跑）"""
    try:
        from packaging.requirements import Requirement
        from packaging.markers import Marker  # noqa: F401  （确认可用性）
        return Requirement
    except ImportError:
        from pip._vendor.packaging.requirements import Requirement
        return Requirement


def target_env(machine: str, python_version: str) -> dict:
    """闭包校验用的目标板环境标记（Marker.evaluate 的输入）。

    python_version 可写 '3.11' 或 '3.11.18'。标记有两种粒度：python_version（主.次）
    与 python_full_version（补丁级）——例如 redis 5.3.1 的 async-timeout 依赖是
    `python_full_version < "3.11.3"`。调用方应传部署包**实际运行时版本**（当前
    3.11.18），补丁级标记才不会误判（3.11.0 会误判需要 async-timeout）。
    """
    parts = python_version.split('.')
    if len(parts) >= 3:
        short = '.'.join(parts[:2])
        full = python_version
    else:
        short = python_version
        full = f'{python_version}.0'
    return {
        'python_version': short,
        'python_full_version': full,
        'sys_platform': 'linux',
        'os_name': 'posix',
        'platform_machine': machine,
        'platform_system': 'Linux',
        'platform_python_implementation': 'CPython',
        'implementation_name': 'cpython',
        'implementation_version': full,
        'platform_release': '6.6',
        'platform_version': '#1 SMP',
        'extra': '',
    }


def _parse_wheel_filename(filename: str):
    """wheel 文件名 → (name, version)；非法返回 None"""
    m = re.match(r'^([A-Za-z0-9_.]+?)-([0-9][^-]*)-', filename)
    if not m:
        return None
    return m.group(1), m.group(2)


def closure_check(wheel_paths, env: dict):
    """依赖闭包校验 → (missing, problems)。

    missing:  {依赖名: [需要它的包]}——按目标环境评估标记后仍需要、但不在 wheel 集合里的包
    problems: 结构性问题（METADATA 缺失 / Requires-Python 不兼容）
    """
    Requirement = _load_packaging()
    present = set()
    parsed = {}     # path -> (canon_name, version)
    for path in wheel_paths:
        fn = os.path.basename(path)
        pv = _parse_wheel_filename(fn)
        if pv is None:
            # 文件名解析不了就不参与闭包，后面的 problems 报告会列出它
            parsed[path] = None
            continue
        canon = _canonical(pv[0])
        parsed[path] = (canon, pv[1])
        present.add(canon)

    problems = []
    required = {}    # canon dep -> set(requirer display)
    for path, info in parsed.items():
        if info is None:
            problems.append(f'wheel 文件名无法解析: {os.path.basename(path)}')
            continue
        canon, _ver = info
        with zipfile.ZipFile(path) as zf:
            meta_name = next((n for n in zf.namelist()
                              if n.endswith('.dist-info/METADATA')), None)
            if meta_name is None:
                problems.append(f'{os.path.basename(path)}: 缺少 METADATA')
                continue
            text = zf.read(meta_name).decode('utf-8')
        for line in text.splitlines():
            if line.startswith('Requires-Python:'):
                rp = line.split(':', 1)[1].strip()
                # 只查下界（>=）与上界（<）的简单形式；复杂语法跳过（本树用不到）
                for part in [p.strip() for p in rp.split(',') if p.strip()]:
                    m = re.match(r'^(>=|<|>|<=)\s*(.+)$', part)
                    if m and not _satisfies(env['python_full_version'],
                                            f'{m.group(1)}{m.group(2).strip()}'):
                        problems.append(
                            f'{os.path.basename(path)}: Requires-Python {rp} '
                            f'与目标 {env["python_full_version"]} 不兼容')
            elif line.startswith('Requires-Dist:'):
                spec = line.split(':', 1)[1].strip()
                try:
                    req = Requirement(spec)
                except Exception:
                    continue
                if req.extras:
                    continue          # 不安装 extras
                if req.marker is not None and not req.marker.evaluate(env):
                    continue          # 目标板不需要（平台/Python 版本标记）
                required.setdefault(_canonical(req.name), set()).add(canon)

    missing = {dep: sorted(reqs) for dep, reqs in required.items() if dep not in present}
    return missing, problems


def download_wheels(lock_entries, wheels_dir: str, platforms, python_version: str,
                    arch: str):
    """逐包 pip download --no-deps；已有对应 wheel 的跳过。返回 (失败列表, 跳过数)"""
    os.makedirs(wheels_dir, exist_ok=True)
    have = set()
    for fn in os.listdir(wheels_dir):
        pv = _parse_wheel_filename(fn)
        if pv:
            have.add((_canonical(pv[0]), pv[1]))
    failures = []
    skipped = 0
    for name, version in lock_entries:
        if (_canonical(name), version) in have:
            skipped += 1
            continue
        cmd = [sys.executable, '-m', 'pip', 'download', f'{name}=={version}',
               '--python-version', python_version, '--only-binary=:all:', '--no-deps',
               '-d', wheels_dir]
        for p in platforms:
            cmd += ['--platform', p]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            hint = ''
            if arch == 'armv7' and _canonical(name) == 'markupsafe':
                hint = ('（已知坑：armv7 只有部分 3.x 版本提供 wheel——3.0.4 有、'
                        '3.0.3/3.1.0 没有；改 lock 到有 wheel 的版本再试）')
            failures.append((f'{name}=={version}', (result.stderr or '').strip()[-300:] + hint))
    return failures, skipped


def find_runtime(pkg_dir: str, arch: str):
    """定位 runtime tarball（按架构 glob）；返回路径或 None"""
    import glob as _glob
    runtime_dir = os.path.join(pkg_dir, 'runtime')
    matches = _glob.glob(os.path.join(runtime_dir, ARCH_CONFIG[arch]['runtime_glob']))
    return matches[0] if matches else None


def write_sums(sums_path: str, runtime_path, wheel_paths):
    """生成 SHA256SUMS：保留原注释头 + runtime 行（存在时）+ wheels 行；LF 无 BOM"""
    header = []
    if os.path.isfile(sums_path):
        with open(sums_path, encoding='utf-8') as f:
            for line in f.read().splitlines():
                if line.startswith('#'):
                    header.append(line)
    if not header:
        header = ['# SHA256 校验（在部署包根目录执行： sha256sum -c SHA256SUMS）']
    lines = list(header)
    if runtime_path:
        h = hashlib.sha256(open(runtime_path, 'rb').read()).hexdigest()
        lines.append(f'{h}  runtime/{os.path.basename(runtime_path)}')
    for path in sorted(wheel_paths, key=os.path.basename):
        h = hashlib.sha256(open(path, 'rb').read()).hexdigest()
        lines.append(f'{h}  wheels/{os.path.basename(path)}')
    with open(sums_path, 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(lines) + '\n')
    return lines


def verify_sums(sums_path: str):
    """重算 SHA256SUMS 里每个文件的哈希并比对 → 错误列表（空 = 全部通过）"""
    base = os.path.dirname(os.path.abspath(sums_path))
    errors = []
    with open(sums_path, encoding='utf-8') as f:
        for line in f.read().splitlines():
            if not line.strip() or line.startswith('#'):
                continue
            m = re.match(r'^([0-9a-f]{64})  (.+)$', line)
            if not m:
                errors.append(f'SHA256SUMS 行格式非法: {line!r}')
                continue
            expected, rel = m.group(1), m.group(2)
            full = os.path.join(base, rel.replace('/', os.sep))
            if not os.path.isfile(full):
                errors.append(f'SHA256SUMS 引用的文件不存在: {rel}')
                continue
            actual = hashlib.sha256(open(full, 'rb').read()).hexdigest()
            if actual != expected:
                errors.append(f'哈希不一致: {rel}')
    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description='构建/校验离线部署包')
    parser.add_argument('--arch', required=True, choices=sorted(ARCH_CONFIG),
                        help='目标架构（对应 deployments/<arch>/）')
    parser.add_argument('--python-version', default='3.11.18',
                        help='目标 Python 版本（默认 3.11.18，与部署包运行时一致；'
                             'redis 等包的补丁级依赖标记按此评估）')
    parser.add_argument('--skip-download', action='store_true',
                        help='不下载，只做范围/闭包校验 + 重算 SHA256SUMS + 自验')
    parser.add_argument('--allow-missing-runtime', action='store_true',
                        help='runtime tarball 缺失时继续（SHA256SUMS 不含 runtime 行）')
    args = parser.parse_args(argv)

    cfg = ARCH_CONFIG[args.arch]
    pkg_dir = os.path.join(PROJECT_ROOT, 'deployments', args.arch)
    lock_path = os.path.join(pkg_dir, 'requirements.lock.txt')
    wheels_dir = os.path.join(pkg_dir, 'wheels')
    sums_path = os.path.join(pkg_dir, 'SHA256SUMS')

    print('=' * 50)
    print(f' 部署包构建/校验: {args.arch}  (Python {args.python_version})')
    print(f' 包目录: {pkg_dir}')
    print('=' * 50)

    # 1) lock 解析
    if not os.path.isfile(lock_path):
        print(f'[1/6] !! 缺 {lock_path}')
        return 1
    with open(lock_path, encoding='utf-8') as f:
        lock_text = f.read()
    lock_entries = parse_lock(lock_text)
    print(f'[1/6] lock 解析: {len(lock_entries)} 个包')

    # 2) 范围检查（lock vs requirements.txt）
    with open(os.path.join(PROJECT_ROOT, 'requirements.txt'), encoding='utf-8') as f:
        req_text = f.read()
    range_errors, excluded = check_lock_ranges(lock_entries, req_text,
                                               cfg.get('lock_exclusions'))
    if range_errors:
        print('[2/6] !! lock 与 requirements.txt 不一致:')
        for e in range_errors:
            print(f'      - {e}')
        return 1
    for name, reason in excluded:
        print(f'[2/6] 有意排除: {name}（{reason}）')
    print('[2/6] lock 与 requirements.txt 范围一致')

    # 3) 下载
    if args.skip_download:
        print('[3/6] 跳过下载（--skip-download）')
    else:
        print('[3/6] 逐包下载（--no-deps 交叉下载）...')
        # pip 的 --python-version 用主.次粒度；标记评估用完整版本（见 target_env）
        short_version = '.'.join(args.python_version.split('.')[:2])
        failures, skipped = download_wheels(lock_entries, wheels_dir, cfg['platforms'],
                                            short_version, args.arch)
        print(f'      已存在跳过 {skipped} 个，新下载 {len(lock_entries) - skipped - len(failures)} 个')
        if failures:
            print(f'      !! {len(failures)} 个下载失败:')
            for spec, err in failures:
                print(f'      - {spec}: {err}')
            return 1

    # 4) 闭包校验
    wheel_paths = [os.path.join(wheels_dir, fn) for fn in sorted(os.listdir(wheels_dir))
                   if fn.endswith('.whl')]
    if not wheel_paths:
        print('[4/6] !! wheels/ 下没有任何 wheel')
        return 1
    env = target_env(cfg['machine'], args.python_version)
    missing, problems = closure_check(wheel_paths, env)
    if problems:
        print('[4/6] !! 结构问题:')
        for p in problems:
            print(f'      - {p}')
        return 1
    if missing:
        print('[4/6] !! 依赖闭包不完整（lock 缺包——补进 requirements.lock.txt 再打包）:')
        for dep, reqs in sorted(missing.items()):
            print(f'      - {dep}  被需要于: {", ".join(reqs)}')
        return 1
    print(f'[4/6] 依赖闭包完整（{len(wheel_paths)} 个 wheel，目标 {cfg["machine"]}）')

    # 5) runtime + SHA256SUMS
    runtime_path = find_runtime(pkg_dir, args.arch)
    if runtime_path is None:
        if not args.allow_missing_runtime:
            print(f'[5/6] !! 缺 runtime tarball（{cfg["runtime_glob"]}）')
            print(f'      下载: {cfg["runtime_hint"]}')
            print('      放到 deployments/%s/runtime/ 后重跑（或 --allow-missing-runtime 先校验 wheels）'
                  % args.arch)
            return 1
        print('[5/6] !! runtime 缺失，--allow-missing-runtime：SHA256SUMS 不含 runtime 行')
    else:
        if not tarfile.is_tarfile(runtime_path):
            print(f'[5/6] !! runtime tarball 损坏: {runtime_path}')
            return 1
        print(f'[5/6] runtime: {os.path.basename(runtime_path)} '
              f'({os.path.getsize(runtime_path) / 1024 / 1024:.1f} MB)')
    lines = write_sums(sums_path, runtime_path, wheel_paths)
    print(f'      SHA256SUMS 已生成（{len(lines)} 行）')

    # 6) 自验
    errors = verify_sums(sums_path)
    if errors:
        print('[6/6] !! 自验失败:')
        for e in errors:
            print(f'      - {e}')
        return 1
    data_files = len(wheel_paths) + (1 if runtime_path else 0)
    print(f'[6/6] 自验通过（{data_files} 个文件哈希一致）')

    total = sum(os.path.getsize(p) for p in wheel_paths)
    print()
    print(f'完成（wheels 合计 {total / 1024 / 1024:.1f} MB）。wheels/ 与 runtime/ 不进 git'
          f'——把整个 deployments/{args.arch}/ 目录')
    print('拷到介质（U 盘/SD 卡/内部制品库），板子上运行 install.sh 即可离线安装。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
