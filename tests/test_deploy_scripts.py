"""离线部署脚本一致性测试：install.sh 的应用拷贝清单必须覆盖全部运行目录。

历史缺陷：管理控制台（adminui/）新增后，两个架构的 install.sh 拷贝清单未同步，
按脚本部署后控制台页面会 404（静态目录没上板）。本测试把"运行目录 → 拷贝清单"
的对应关系固化，README 的手动部署/升级拷贝命令同步检查。
"""

import re
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# 必须随部署上板的运行目录（对应 install.sh 的 `for item in ...` 目录拷贝循环）
REQUIRED_APP_ITEMS = {'flask_server', 'webui', 'adminui', 'storage', 'scripts'}


def _copy_list_items(script_text):
    """提取 `for item in a b c; do` 的目录清单"""
    match = re.search(r'for item in ([^\n;]+); do', script_text)
    assert match, 'install.sh 未找到目录拷贝循环（脚本结构变了？请同步更新本测试）'
    return set(match.group(1).split())


@pytest.mark.parametrize('arch', ['aarch64', 'armv7'])
def test_install_script_copies_all_runtime_dirs(arch):
    text = (PROJECT_ROOT / 'deployments' / arch / 'install.sh').read_text(encoding='utf-8')
    missing = REQUIRED_APP_ITEMS - _copy_list_items(text)
    assert not missing, f'{arch} install.sh 拷贝清单缺少运行目录: {sorted(missing)}'


@pytest.mark.parametrize('arch', ['aarch64', 'armv7'])
def test_readme_copy_commands_mention_adminui(arch):
    """README 手动部署（cp -r）与升级（scp）命令都要带 adminui（防文档与脚本漂移）"""
    readme = (PROJECT_ROOT / 'deployments' / arch / 'README.md').read_text(encoding='utf-8')
    assert readme.count('adminui') >= 2, f'{arch} README 缺少 adminui 拷贝说明'