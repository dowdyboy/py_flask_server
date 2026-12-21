"""scaffold 脚手架脚本测试"""

import os
import sys

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(PROJECT_ROOT, 'scripts'))

from scaffold import (  # noqa: E402
    MODULE_SWITCHES, apply_module_selection, copy_template, parse_module_selection,
)


def test_copy_template_excludes_git_and_caches(tmp_path):
    dst = str(tmp_path / 'proj')
    copy_template(PROJECT_ROOT, dst)
    assert os.path.exists(os.path.join(dst, 'README.md'))
    assert os.path.exists(os.path.join(dst, 'flask_server', 'factory.py'))
    # 排除项
    assert not os.path.exists(os.path.join(dst, '.git'))
    assert not os.path.exists(os.path.join(dst, '.pytest_cache'))
    assert not os.path.exists(os.path.join(dst, '.venv'))
    assert not os.path.exists(os.path.join(dst, '.ruff_cache'))
    assert not os.path.exists(os.path.join(dst, '.coverage_html'))
    assert not os.path.exists(os.path.join(dst, 'test-results.xml'))
    assert not os.path.exists(os.path.join(dst, 'server.log'))
    # .env 排除、.env.example 保留
    assert not os.path.exists(os.path.join(dst, '.env'))
    assert os.path.exists(os.path.join(dst, '.env.example'))
    # 内部评估/E2E 报告不随模板分发
    assert not os.path.exists(os.path.join(dst, 'PROJECT_EVALUATION.md'))
    assert not os.path.exists(os.path.join(dst, 'E2E_TEST_REPORT.md'))


def test_copy_template_excludes_coverage_artifacts(tmp_path):
    """覆盖率产物（.coverage 与 .coverage.<host>.<pid>.<rand> 变体）都不得进入新项目。

    回归：修复前只精确匹配 `.coverage`，`.coverage.WIN-xxx.1234.567` 会被整个复制过去。
    """
    src = tmp_path / 'tmpl'
    (src / 'pkg').mkdir(parents=True)
    (src / 'pkg' / 'a.py').write_text('x = 1\n', encoding='utf-8')
    (src / '.coverage').write_text('main', encoding='utf-8')
    (src / '.coverage.WIN-abc.1234.5678').write_text('shard', encoding='utf-8')
    dst = str(tmp_path / 'out')
    copy_template(str(src), dst)
    assert os.path.exists(os.path.join(dst, 'pkg', 'a.py'))
    assert not os.path.exists(os.path.join(dst, '.coverage'))
    assert not os.path.exists(os.path.join(dst, '.coverage.WIN-abc.1234.5678'))


def test_copy_template_excludes_deployment_binaries(tmp_path):
    """deployments 下可再生成的二进制（runtime/wheels）不随模板分发，源码脚本保留。

    两个架构都断言：EXCLUDE_REL_PATHS 漏列某个架构时，该包的 ~60MB 二进制会被
    复制进每个 scaffold 测试的 tmp 目录——边缘设备的小 tmpfs 上会撑爆（实测踩过）。
    """
    src = tmp_path / 'tmpl2'
    for arch in ('armv7', 'aarch64'):
        arm = src / 'deployments' / arch
        (arm / 'runtime').mkdir(parents=True)
        (arm / 'wheels').mkdir(parents=True)
        (arm / 'runtime' / 'cpython.tar.gz').write_text('bin', encoding='utf-8')
        (arm / 'wheels' / 'x-1.0-py3-none-any.whl').write_text('bin', encoding='utf-8')
        (arm / 'install.sh').write_text('#!/bin/sh\n', encoding='utf-8')
    dst = str(tmp_path / 'out2')
    copy_template(str(src), dst)
    for arch in ('armv7', 'aarch64'):
        assert not os.path.exists(os.path.join(dst, 'deployments', arch, 'runtime'))
        assert not os.path.exists(os.path.join(dst, 'deployments', arch, 'wheels'))
        assert os.path.exists(os.path.join(dst, 'deployments', arch, 'install.sh'))


def test_copy_template_replaces_license_author(tmp_path):
    dst = str(tmp_path / 'proj2')
    copy_template(PROJECT_ROOT, dst, author='Jane Doe')
    with open(os.path.join(dst, 'LICENSE'), 'r', encoding='utf-8') as f:
        content = f.read()
    assert 'Jane Doe' in content


def test_copy_template_keeps_examples_and_docs(tmp_path):
    dst = str(tmp_path / 'proj3')
    copy_template(PROJECT_ROOT, dst)
    assert os.path.exists(os.path.join(dst, 'examples', 'api.http'))
    assert os.path.exists(os.path.join(dst, 'docs', 'getting-started.md'))
    assert os.path.exists(os.path.join(dst, 'scripts', 'scaffold.py'))


def _run_main(args, cwd):
    """在指定 cwd 下调用 scaffold.main()（捕获 SystemExit）"""
    from scaffold import main

    old_cwd = os.getcwd()
    old_argv = sys.argv
    os.chdir(cwd)
    sys.argv = ['scaffold.py'] + args
    try:
        main()
    except SystemExit as e:
        return e.code
    finally:
        os.chdir(old_cwd)
        sys.argv = old_argv
    return None


def test_main_rejects_target_inside_template(tmp_path):
    """目标目录位于模板内部时必须拒绝（否则 copytree 边复制边递归复制自身）"""
    code = _run_main(['nested_project'], PROJECT_ROOT)
    assert code == 1
    assert not os.path.exists(os.path.join(PROJECT_ROOT, 'nested_project')), \
        '不应在模板目录内留下半成品'


def test_main_accepts_sibling_directory(tmp_path):
    """模板之外的目标目录正常生成"""
    code = _run_main([str(tmp_path / 'sibling_proj')], PROJECT_ROOT)
    assert code is None
    assert os.path.exists(os.path.join(str(tmp_path / 'sibling_proj'), 'README.md'))


def test_main_rejects_non_empty_target(tmp_path):
    """已存在且非空的目标目录必须拒绝（避免覆盖用户文件）"""
    target = tmp_path / 'occupied'
    target.mkdir()
    (target / 'keep.txt').write_text('do not overwrite', encoding='utf-8')
    code = _run_main([str(target)], PROJECT_ROOT)
    assert code == 1
    assert (target / 'keep.txt').read_text(encoding='utf-8') == 'do not overwrite'


# ---------------------------------------------------------------------------
# --modules 模块裁剪
# ---------------------------------------------------------------------------

def test_parse_module_selection_preset_all():
    assert set(parse_module_selection('all')) == set(MODULE_SWITCHES)


def test_parse_module_selection_preset_api():
    assert set(parse_module_selection('api')) == {'audit', 'metrics', 'ratelimit'}


def test_parse_module_selection_dedupe_and_order():
    # 去重 + 确定性排序（与输入顺序无关）
    assert parse_module_selection('mqtt, auth ,auth') == ['auth', 'mqtt']


def test_parse_module_selection_rbac_implies_auth():
    # RBAC_ENABLED 依赖 AUTH_ENABLED（启动期校验）：自动补上且排在前
    assert parse_module_selection('rbac') == ['auth', 'rbac']


def test_parse_module_selection_rejects_unknown_and_empty():
    with pytest.raises(ValueError, match='未知模块'):
        parse_module_selection('nope')
    with pytest.raises(ValueError, match='不能为空'):
        parse_module_selection('  , ')


def test_adminui_module_in_whitelist():
    """管理控制台模块：进入白名单（all 预设自动包含），开关映射到 ADMIN_UI_ENABLED"""
    assert MODULE_SWITCHES.get('adminui') == 'ADMIN_UI_ENABLED'
    assert 'adminui' in parse_module_selection('adminui')
    assert 'adminui' in parse_module_selection('all')


def test_main_with_adminui_module_end_to_end(tmp_path):
    """CLI 端到端：--modules adminui 生成的 .env.example 开启控制台、关闭 webui"""
    target = str(tmp_path / 'adminui_proj')
    code = _run_main([target, '--modules', 'adminui'], PROJECT_ROOT)
    assert code is None
    with open(os.path.join(target, '.env.example'), encoding='utf-8') as f:
        content = f.read()
    assert 'ADMIN_UI_ENABLED=true' in content
    assert 'WEBAUI_ENABLED=false' in content   # 未选 → 关


def test_apply_module_selection_whitelist_semantics(tmp_path):
    """白名单语义：选中→true；未选→false（含模板中默认开启的项）；无关行不动"""
    env = tmp_path / '.env.example'
    env.write_text(
        '# 注释行\n'
        'AUTH_ENABLED=false\n'
        'RBAC_ENABLED=false\n'
        'AUDIT_ENABLED=true\n'      # 默认开启 → 未选中时必须置 false
        'WEBAUI_ENABLED=true\n'     # 同上
        'MQTT_ENABLED=false\n'
        'UNKNOWN_KEY=keep\n',
        encoding='utf-8')
    changes = apply_module_selection(str(env), ['auth', 'mqtt'])
    content = env.read_text(encoding='utf-8')
    assert 'AUTH_ENABLED=true' in content
    assert 'MQTT_ENABLED=true' in content
    assert 'AUDIT_ENABLED=false' in content
    assert 'WEBAUI_ENABLED=false' in content
    assert 'RBAC_ENABLED=false' in content
    assert 'UNKNOWN_KEY=keep' in content
    assert '# 注释行' in content
    assert ('AUTH_ENABLED', 'true') in changes


def test_apply_module_selection_missing_key_skipped(tmp_path):
    """模板缺少某开关行时跳过（不新增行，结构由模板维护）"""
    env = tmp_path / '.env.example'
    env.write_text('AUTH_ENABLED=false\n', encoding='utf-8')
    changes = apply_module_selection(str(env), ['auth'])
    assert changes == [('AUTH_ENABLED', 'true')]


def test_main_with_modules_end_to_end(tmp_path):
    """CLI 端到端：--modules 生成后 .env.example 已按白名单裁剪"""
    target = str(tmp_path / 'mod_proj')
    code = _run_main([target, '--modules', 'auth,mqtt'], PROJECT_ROOT)
    assert code is None
    with open(os.path.join(target, '.env.example'), encoding='utf-8') as f:
        content = f.read()
    assert 'AUTH_ENABLED=true' in content
    assert 'MQTT_ENABLED=true' in content
    assert 'WEBAUI_ENABLED=false' in content   # 未选 → 关
    assert 'TCP_ENABLED=false' in content


def test_main_rejects_unknown_module_before_copy(tmp_path):
    """模块名校验先于复制：非法名单退出码 1 且不留半成品目录"""
    target = str(tmp_path / 'bad_proj')
    code = _run_main([target, '--modules', 'nope'], PROJECT_ROOT)
    assert code == 1
    assert not os.path.exists(target)
