#!/usr/bin/env python
"""一键生成新项目脚手架

用法：
    python scripts/scaffold.py my_new_project                 # 生成到当前目录
    python scripts/scaffold.py my_new_project --author "John"  # 指定 LICENSE 署名
    python scripts/scaffold.py my_new_project --modules auth,mqtt  # 按白名单裁剪模块开关
    python scripts/scaffold.py my_new_project --modules api        # 预设：纯 API 服务
    python scripts/scaffold.py --help

生成内容：模板源码 + 配置 + 文档（不含 .git/缓存/日志/数据文件），
自动将 LICENSE 署名替换为 --author（默认 "Your Name"）。

--modules 为白名单语义：选中的模块开关写入 .env.example 置 true，**其余模块
开关一律置 false**（含默认开启项）；未指定该参数时 .env.example 保持模板默认。
"""

import argparse
import os
import re
import shutil
import sys
from datetime import date

# 复制时排除的目录/文件
ALWAYS_EXCLUDE_DIRS = {'.git', '__pycache__', '.pytest_cache', '.venv', 'venv',
                       'htmlcov', '.coverage_html', '.ruff_cache', '.mypy_cache',
                       '.tox', '.nox', '.idea', '.vscode', '.opencode', '.venv_audit'}
EXCLUDE_FILES = {'.coverage', 'test-results.xml', '.DS_Store', 'Thumbs.db',
                 # 内部评估/审查历史报告，不应随模板分发给新项目
                 'PROJECT_EVALUATION.md', 'E2E_TEST_REPORT.md'}
# 相对模板根目录的路径（目录）：再生成的二进制产物，体积大且不应分发给新项目。
# 两个架构的 runtime/wheels 都必须列出——漏掉任何一个，scaffold 测试会把该包
# （~60MB/份）复制进 tmp 目录；边缘设备的小 tmpfs 上会直接撑爆（实测踩过）
EXCLUDE_REL_PATHS = {
    os.path.join('deployments', 'armv7', 'runtime'),
    os.path.join('deployments', 'armv7', 'wheels'),
    os.path.join('deployments', 'aarch64', 'runtime'),
    os.path.join('deployments', 'aarch64', 'wheels'),
}

# --modules 白名单：模块名 → .env.example 中的开关变量（均为布尔开关）
MODULE_SWITCHES = {
    'auth': 'AUTH_ENABLED',
    'rbac': 'RBAC_ENABLED',
    'audit': 'AUDIT_ENABLED',
    'webui': 'WEBAUI_ENABLED',
    'adminui': 'ADMIN_UI_ENABLED',
    'docs': 'API_DOCS_ENABLED',
    'examples': 'EXAMPLES_ENABLED',
    'metrics': 'METRICS_ENABLED',
    'ratelimit': 'RATE_LIMIT_ENABLED',
    'socketio': 'SOCKETIO_ENABLED',
    'tcp': 'TCP_ENABLED',
    'udp': 'UDP_ENABLED',
    'mqtt': 'MQTT_ENABLED',
    'worker': 'TASK_WORKER_EMBEDDED',
    'scheduler': 'SCHEDULER_EMBEDDED',
}
# 常用预设（展开为模块列表）：
#   all = 全部模块开启；api = 纯 API 服务（只保留安全/观测基线）
MODULE_PRESETS = {
    'all': list(MODULE_SWITCHES),
    'api': ['audit', 'metrics', 'ratelimit'],
}
# 选中后需要额外安装的可选依赖（生成结果里提示，不自动安装）
MODULE_DEP_HINTS = {
    'mqtt': 'MQTT 服务器需可选依赖：pip install amqtt（或 pip install ".[mqtt]"）',
    'socketio': 'WebSocket 需可选依赖：pip install flask-socketio simple-websocket',
}


def parse_module_selection(spec):
    """解析 --modules 参数（逗号分隔的模块名或预设名 all/api）。

    非法名/空值抛 ValueError（main 捕获后退出码 1）；预设展开为模块列表；
    去重并排序（确定性输出）。rbac 依赖 auth（启动期校验 AUTH_ENABLED），
    选中 rbac 未选 auth 时自动补上。
    """
    names = {n.strip().lower() for n in spec.split(',') if n.strip()}
    if not names:
        raise ValueError('--modules 不能为空')
    selected = []
    for n in sorted(names):
        candidates = MODULE_PRESETS.get(n, [n])
        for m in candidates:
            if m not in selected:
                selected.append(m)
        if n not in MODULE_SWITCHES and n not in MODULE_PRESETS:
            raise ValueError(
                f'未知模块 {n!r}；可用：{", ".join(sorted(MODULE_SWITCHES))}'
                f' 或预设 {", ".join(sorted(MODULE_PRESETS))}')
    if 'rbac' in selected and 'auth' not in selected:
        selected.insert(0, 'auth')
    return selected


def apply_module_selection(env_example_path, selected):
    """按选中模块重写 .env.example 的开关值，返回 [(变量名, 新值)]。

    选中的开关置 true，未选中的一律置 false（白名单语义）；模板中缺少某开关
    行时跳过（不新增行，.env.example 的结构由模板维护）。
    """
    with open(env_example_path, 'r', encoding='utf-8') as f:
        content = f.read()
    selected_set = set(selected)
    changes = []
    for module, key in MODULE_SWITCHES.items():
        new_value = 'true' if module in selected_set else 'false'
        content, n = re.subn(rf'(?m)^{key}=.*$', f'{key}={new_value}', content)
        if n:
            changes.append((key, new_value))
    with open(env_example_path, 'w', encoding='utf-8', newline='') as f:
        f.write(content)
    return changes


def copy_template(src_dir, dst_dir, author='Your Name', exclude_dirs=None):
    """复制脚手架模板到新目录，返回复制文件数。

    排除：版本控制、缓存、日志、数据库文件、本地环境配置、构建产物。
    替换：LICENSE 中的署名（Copyright (c) <year> <author>）。
    """
    exclude_dirs = set(exclude_dirs or []) | ALWAYS_EXCLUDE_DIRS

    def _ignore(current, names):
        ignored = set()
        rel = os.path.relpath(current, src_dir)
        for name in names:
            full = os.path.join(current, name)
            rel_path = os.path.normpath(os.path.join(rel, name))
            if rel_path in EXCLUDE_REL_PATHS:
                ignored.add(name)
            elif name in exclude_dirs:
                ignored.add(name)
            elif name in EXCLUDE_FILES:
                ignored.add(name)
            # .coverage / .coverage.<host>.<pid>.<rand> / .coverage.xxx
            elif name == '.coverage' or name.startswith('.coverage.'):
                ignored.add(name)
            elif os.path.isfile(full) and name == '.env':
                ignored.add(name)
            elif name.endswith(('.log', '.db', '.sqlite', '.sqlite3', '.pyc', '.pyo')):
                ignored.add(name)
            # storage/ 目录下仅保留占位文件，不复制用户数据
            elif os.path.basename(current) == 'storage' and name != '.gitkeep':
                ignored.add(name)
        return ignored

    os.makedirs(dst_dir, exist_ok=True)
    shutil.copytree(src_dir, dst_dir, ignore=_ignore, dirs_exist_ok=True)

    # 替换 LICENSE 署名
    license_path = os.path.join(dst_dir, 'LICENSE')
    if os.path.exists(license_path):
        with open(license_path, 'r', encoding='utf-8') as f:
            content = f.read()
        new_content = re.sub(
            r'Copyright \(c\) \d{4}[^,\n]*',
            f'Copyright (c) {date.today().year} {author}',
            content,
        )
        with open(license_path, 'w', encoding='utf-8') as f:
            f.write(new_content)

    # 统计复制文件数
    count = 0
    for _, _, files in os.walk(dst_dir):
        count += len(files)
    return count


def main():
    parser = argparse.ArgumentParser(description='生成 Flask Server 新项目脚手架')
    parser.add_argument('project', help='新项目目录名')
    parser.add_argument('--author', default='Your Name', help='LICENSE 署名（默认 Your Name）')
    parser.add_argument('--modules', default=None,
                        help='按白名单裁剪模块开关（逗号分隔模块名，或预设 all/api；'
                             '未指定时保持 .env.example 默认值）。可用模块：'
                             + ', '.join(sorted(MODULE_SWITCHES)))
    args = parser.parse_args()

    # 模块名单校验先于复制：非法名单直接退出，不留下半成品项目
    try:
        selected = parse_module_selection(args.modules) if args.modules else None
    except ValueError as e:
        print(f'[ERROR] {e}')
        sys.exit(1)

    src_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    dst_dir = os.path.abspath(args.project)
    if os.path.exists(dst_dir) and os.listdir(dst_dir):
        print(f'[ERROR] 目标目录 {dst_dir} 已存在且非空')
        sys.exit(1)
    # 目标目录不能位于模板目录内部：否则 copytree 会边复制边把"新生成的部分"再复制一遍，
    # 形成递归嵌套（sub/sub/sub/...）直到路径过长崩溃
    try:
        src_real = os.path.realpath(src_dir)
        dst_real = os.path.realpath(dst_dir)
        if os.path.commonpath([src_real, dst_real]) == src_real:
            print(f'[ERROR] 目标目录不能位于模板目录内部（{dst_dir} 在 {src_dir} 之内）。'
                  '请使用兄弟目录或父目录下的路径，例如：python scripts/scaffold.py ../my_project')
            sys.exit(1)
    except ValueError:
        # 不同盘符（Windows）时 commonpath 抛 ValueError —— 一定不在同一棵树内
        pass

    count = copy_template(src_dir, dst_dir, author=args.author)
    print(f'[OK] 脚手架已生成: {dst_dir}（{count} 个文件）')
    if selected is not None:
        env_example = os.path.join(dst_dir, '.env.example')
        changes = apply_module_selection(env_example, selected)
        print(f'[OK] 模块裁剪已写入 .env.example（{len(changes)} 个开关）: '
              + ', '.join(f'{k}={v}' for k, v in changes))
        for m in selected:
            hint = MODULE_DEP_HINTS.get(m)
            if hint:
                print(f'     提示：{hint}')
    print()
    print('下一步：')
    print(f'  cd {args.project}')
    print('  python -m venv .venv && .venv\\Scripts\\activate   # Windows')
    print('  # source .venv/bin/activate                        # Linux/macOS')
    print('  pip install -r requirements.txt -r requirements-dev.txt')
    print('  cp .env.example .env')
    print('  python server.py                                   # http://127.0.0.1:5000/docs')


if __name__ == '__main__':
    main()
