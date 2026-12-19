"""build_deploy_package 纯函数测试：lock 解析 / 范围检查 / 闭包校验 / SHA256SUMS 生成与自验。

下载步骤（联网）不在单测里；端到端用
`python scripts/build_deploy_package.py --arch <arch> --skip-download` 对真实包目录校验。
"""

import importlib.util
import os
import tempfile
import zipfile

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT_PATH = os.path.join(PROJECT_ROOT, 'scripts', 'build_deploy_package.py')


def _load_module():
    spec = importlib.util.spec_from_file_location('build_deploy_package_under_test', SCRIPT_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_wheel(root, name, version, requires=(), requires_python=None):
    """构造最小假 wheel（zip + dist-info/METADATA），够闭包校验解析即可"""
    stem = name.replace('-', '_')
    dist_info = f'{stem}-{version}.dist-info'
    meta = ['Metadata-Version: 2.1', f'Name: {name}', f'Version: {version}']
    if requires_python:
        meta.append(f'Requires-Python: {requires_python}')
    for r in requires:
        meta.append(f'Requires-Dist: {r}')
    os.makedirs(root, exist_ok=True)
    fname = os.path.join(root, f'{stem}-{version}-py3-none-any.whl')
    with zipfile.ZipFile(fname, 'w') as zf:
        zf.writestr(f'{dist_info}/METADATA', '\n'.join(meta) + '\n')
    return fname


class TestParseLock:
    def test_parses_entries_skips_comments(self):
        mod = _load_module()
        text = '# comment\n\nalembic==1.18.5\nFlask==3.1.2\n'
        assert mod.parse_lock(text) == [('alembic', '1.18.5'), ('Flask', '3.1.2')]

    def test_rejects_bad_line(self):
        mod = _load_module()
        with pytest.raises(ValueError):
            mod.parse_lock('badline-no-version\n')


class TestCheckLockRanges:
    def test_ok_when_versions_satisfy(self):
        mod = _load_module()
        req = 'Flask>=3.1.2,<4.0\nSQLAlchemy>=2.0.36,<2.1\n'
        entries = [('Flask', '3.1.2'), ('SQLAlchemy', '2.0.46')]
        errors, excluded = mod.check_lock_ranges(entries, req)
        assert errors == [] and excluded == []

    def test_detects_drifted_version(self):
        mod = _load_module()
        req = 'SQLAlchemy>=2.0.36,<2.1\n'
        entries = [('SQLAlchemy', '2.1.8')]
        errors, _ = mod.check_lock_ranges(entries, req)
        assert len(errors) == 1 and '漂移' in errors[0]

    def test_detects_missing_direct_dep(self):
        mod = _load_module()
        req = 'Flask>=3.1.2,<4.0\nSQLAlchemy>=2.0.36,<2.1\n'
        entries = [('SQLAlchemy', '2.0.46')]
        errors, _ = mod.check_lock_ranges(entries, req)
        assert any('flask' in e for e in errors)

    def test_transitive_not_in_requirements_not_checked(self):
        # greenlet 这类传递依赖不在 requirements.txt 里，不做范围检查（也不报错）；
        # 直接依赖 Flask 正常满足约束
        mod = _load_module()
        entries = [('Flask', '3.1.2'), ('greenlet', '3.3.1')]
        errors, _ = mod.check_lock_ranges(entries, 'Flask>=3.1.2,<4.0\n')
        assert errors == []

    def test_arch_exclusions_honored(self):
        # armv7 没有 cryptography wheel：声明为有意排除后不算"缺漏"
        mod = _load_module()
        req = 'Flask>=3.1.2,<4.0\ncryptography>=46.0,<52.0\n'
        entries = [('Flask', '3.1.2')]
        errors, excluded = mod.check_lock_ranges(
            entries, req, exclusions={'cryptography': '无 armv7 wheel'})
        assert errors == []
        assert excluded == [('cryptography', '无 armv7 wheel')]


class TestClosureCheck:
    def test_unconditional_dep_missing(self):
        mod = _load_module()
        with tempfile.TemporaryDirectory() as tmp:
            a = _make_wheel(tmp, 'pkg-a', '1.0', requires=['pkg-b>=1'])
            missing, problems = mod.closure_check([a], mod.target_env('aarch64', '3.11'))
            assert problems == []
            assert missing == {'pkg-b': ['pkg-a']}

    def test_platform_marker_respected(self):
        # greenlet 式平台标记：aarch64 目标需要，x86_64 目标不需要
        mod = _load_module()
        with tempfile.TemporaryDirectory() as tmp:
            a = _make_wheel(tmp, 'pkg-a', '1.0',
                            requires=['greenlet>=1; platform_machine == "aarch64"'])
            m_a, _ = mod.closure_check([a], mod.target_env('aarch64', '3.11'))
            m_x, _ = mod.closure_check([a], mod.target_env('x86_64', '3.11'))
            assert m_a == {'greenlet': ['pkg-a']}
            assert m_x == {}

    def test_extra_marker_never_required(self):
        # bcrypt 式 extras 依赖：不装 extras 时永远不需要
        mod = _load_module()
        with tempfile.TemporaryDirectory() as tmp:
            a = _make_wheel(tmp, 'pkg-a', '1.0', requires=['bcrypt>=3; extra == "ssh"'])
            missing, problems = mod.closure_check([a], mod.target_env('aarch64', '3.11'))
            assert missing == {} and problems == []

    def test_python_version_marker(self):
        # tomli 式 Python 版本标记：3.11 目标不需要
        mod = _load_module()
        with tempfile.TemporaryDirectory() as tmp:
            a = _make_wheel(tmp, 'pkg-a', '1.0',
                            requires=['tomli>=2; python_version < "3.11"'])
            m, _ = mod.closure_check([a], mod.target_env('aarch64', '3.11'))
            assert m == {}

    def test_requires_python_incompat_problem(self):
        mod = _load_module()
        with tempfile.TemporaryDirectory() as tmp:
            a = _make_wheel(tmp, 'pkg-a', '1.0', requires_python='>=3.99')
            _missing, problems = mod.closure_check([a], mod.target_env('aarch64', '3.11'))
            assert any('Requires-Python' in p for p in problems)

    def test_patch_level_marker_uses_full_version(self):
        # redis 5.3.1 的真实标记：async-timeout>=4.0.3; python_full_version < "3.11.3"
        # 包实际运行时 3.11.18 不需要它；若环境误用 3.11.0 会误判需要（端到端验证时
        # 真实踩过这个坑）——target_env 必须用完整版本号评估补丁级标记
        mod = _load_module()
        with tempfile.TemporaryDirectory() as tmp:
            r = _make_wheel(tmp, 'redis', '5.3.1',
                            requires=['async-timeout>=4.0.3; python_full_version < "3.11.3"'])
            m18, _ = mod.closure_check([r], mod.target_env('aarch64', '3.11.18'))
            m0, _ = mod.closure_check([r], mod.target_env('aarch64', '3.11.0'))
            assert m18 == {}
            assert m0 == {'async-timeout': ['redis']}

    def test_satisfies_cffi_style_marker(self):
        # 本次 cffi 漏锁的原始形态：platform_python_implementation != 'PyPy'
        mod = _load_module()
        with tempfile.TemporaryDirectory() as tmp:
            crypto = _make_wheel(tmp, 'cryptography', '51.0.1',
                                 requires=['cffi>=2.0.0; platform_python_implementation != "PyPy"'])
            missing, _ = mod.closure_check([crypto], mod.target_env('aarch64', '3.11'))
            assert missing == {'cffi': ['cryptography']}


class TestSumsRoundTrip:
    def _pkg(self, tmp):
        """按真实包布局放 wheel（write_sums 的相对路径固定为 wheels/ 与 runtime/）"""
        wdir = os.path.join(tmp, 'wheels')
        return _make_wheel(wdir, 'pkg-a', '1.0'), os.path.join(tmp, 'SHA256SUMS')

    def test_write_and_verify(self):
        mod = _load_module()
        with tempfile.TemporaryDirectory() as tmp:
            wheel, sums = self._pkg(tmp)
            lines = mod.write_sums(sums, None, [wheel])
            assert mod.verify_sums(sums) == []
            assert any(ln.startswith('#') for ln in lines)   # 注释头保留
            with open(wheel, 'ab') as f:                     # 篡改 → 自验必须报
                f.write(b'x')
            errors = mod.verify_sums(sums)
            assert len(errors) == 1 and '哈希不一致' in errors[0]

    def test_header_preserved_on_rewrite(self):
        mod = _load_module()
        with tempfile.TemporaryDirectory() as tmp:
            wheel, sums = self._pkg(tmp)
            with open(sums, 'w', encoding='utf-8', newline='\n') as f:
                f.write('# 自定义头一行\n# 自定义头二行\n')
            mod.write_sums(sums, None, [wheel])
            with open(sums, encoding='utf-8') as f:
                content = f.read()
            assert content.startswith('# 自定义头一行\n# 自定义头二行\n')
            assert mod.verify_sums(sums) == []

    def test_missing_file_reported(self):
        mod = _load_module()
        with tempfile.TemporaryDirectory() as tmp:
            wheel, sums = self._pkg(tmp)
            mod.write_sums(sums, None, [wheel])
            os.remove(wheel)
            errors = mod.verify_sums(sums)
            assert any('不存在' in e for e in errors)
