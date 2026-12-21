# aarch64 部署包 —— 树莓派 3B/3B+ 等 64 位 Linux 板

> 目标板：Raspberry Pi 3B / 3B+ / 4B / 5 等 aarch64 板子（本包按 **64 位** Raspberry Pi OS / Ubuntu 制作）
> 系统：64 位 Raspberry Pi OS（Bookworm/Bullseye）或 Ubuntu Server 20.04+，**systemd**
> 特性：**完全离线** —— 包里自带 Python 运行时和全部依赖，板子不需要联网

---

## 1. 这套东西解决什么问题

板子没有外网，`pip install` 没法用；板载 Python 要么太旧要么没有。
所以这个包把三样东西都带上了：

| 组成 | 说明 |
|---|---|
| Python 3.11.18 运行时 | python-build-standalone 的 aarch64 预编译版（`aarch64-unknown-linux-gnu`），解压即用 |
| 29 个依赖 wheel | 24 个 pure-python + 5 个原生轮子（cryptography / greenlet / cffi / MarkupSafe / SQLAlchemy，均有 aarch64 版），**无需编译** |
| 安装/服务脚本 | 一键部署 + systemd 服务 + 开机自启 |

与 [armv7 包](../armv7/README.md) 的关键差异——**aarch64 的 wheel 覆盖率高得多**：

- **cryptography 有 aarch64 wheel**（armv7 没有）：已包含。它是 MySQL 8
  `caching_sha2_password` 认证需要的；板子用 SQLite 时走不到它，但
  `requirements.txt` 声明了就必须带上
- **greenlet 必需**（SQLAlchemy 2.0.x 的平台标记依赖含 aarch64；armv7 不需要）
- **cffi + pycparser**：cryptography 在 CPython 上的必需依赖（仓库根目录
  `constraints.txt` 漏了 cffi——freeze 脚本的闭包遍历缺陷，待修；本包按 wheel
  元数据补齐）
- MarkupSafe 用 3.0.3 即可（aarch64 有 wheel；armv7 只有 3.0.4 有，需改锁）

---

## 2. 包内容

```
deployments/aarch64/
├── README.md                                    本文档
├── install.sh                                   一键安装（在板子上跑）
├── uninstall.sh                                 卸载
├── runtime/
│   └── cpython-3.11.18+...-aarch64-...-install_only.tar.gz   Python 运行时
├── wheels/
│   └── *.whl                                    44 个依赖（含可选 S3/MQTT 组件闭包，见第 15 节）
├── scripts/
│   └── pyflask.service                          systemd 服务模板
├── config/
│   └── env.example                              板端推荐配置
├── requirements.lock.txt                        实际安装的版本（可复现）
└── SHA256SUMS                                   完整性校验（install.sh 先校验再装）
```

---

## 3. 部署前检查

在板子上执行：

```bash
uname -m                     # 必须是 aarch64（或 arm64）
ldd --version | head -1      # glibc >= 2.24（greenlet wheel 的要求；Bookworm 2.36 / Bullseye 2.31 都满足）
df -h / | tail -1            # 根分区至少留 250MB
free -m | sed -n 2p          # 至少 100MB 可用（树莓派 3B 的 1GB 足够）
```

| 检查项 | 预期 | 不满足怎么办 |
|---|---|---|
| 架构 | `aarch64` | **树莓派 3B 若装的是 32 位 Raspberry Pi OS，`uname -m` 会是 `armv7l`** —— 用 [armv7 包](../armv7/README.md)，或重装 64 位系统 |
| glibc | ≥ 2.24 | 太旧的系统装不了 greenlet/cryptography 的 wheel，先升级系统 |
| 根分区剩余 | ≥ 250MB | 清理 SD 卡或换更大的卡 |
| 可用内存 | ≥ 100MB | 服务稳定占用约 45~60MB |

> ⚠️ **树莓派注意**：Raspberry Pi OS 默认镜像有 32 位和 64 位两种，烧录时选
> **Raspberry Pi OS (64-bit)**。已经装了 32 位系统的板子，本包会在
> `[0/7] 环境检查` 直接拒绝安装。

---

## 4. 快速安装（推荐）

### 4.1 把包传到板子上

包大约 58MB（Python 运行时 ~47MB + wheels ~10MB），用 scp / U 盘 / SD 卡都行。

```powershell
# 电脑侧（Windows，包在项目里）
scp -r deployments\aarch64 pi@192.168.0.131:/tmp/deploy-aarch64
```

```bash
# 板侧
mkdir -p /opt/deploy-aarch64
cp -r /tmp/deploy-aarch64/. /opt/deploy-aarch64/    # 或直接从 U 盘复制
cd /opt/deploy-aarch64
```

### 4.2 准备项目源码

`install.sh` 需要拿到项目源码（含 `wsgi.py`）。三种方式任选：

```bash
# 方式 A：项目已经在板子上
sh install.sh --app /path/to/py_flask_server

# 方式 B：把项目拷进包里（离线场景常用）
cp -r /path/to/py_flask_server /opt/deploy-aarch64/app
sh install.sh

# 方式 C：包在项目仓库里（deployments/aarch64 的上两级就是项目）
sh install.sh
```

### 4.3 一键安装

```bash
cd /opt/deploy-aarch64
sh install.sh --app /path/to/py_flask_server
```

脚本会依次做：校验 `SHA256SUMS` → 解压 Python → 部署应用 → 建 venv 装依赖 →
生成 `.env` → 安装 systemd 服务并注册开机自启 → 启动 → 健康检查（轮询最多 30 秒）。

成功后会打印访问地址。

> **失败即非 0 退出**：`SHA256SUMS` 校验不通过、服务启动失败、健康检查失败，
> 都会让 `install.sh` 以退出码 1 结束并打印排查步骤。
> 排查看：`systemctl status pyflask`、`journalctl -u pyflask -n 50 --no-pager`、
> `/opt/pyflask/app/.env`。

### 4.4 改配置（必须）

```bash
sudo vi /opt/pyflask/app/.env
```

**至少要改 `SECRET_KEY`**：

```bash
python3 -c "import secrets;print(secrets.token_urlsafe(48))"
```

改完重启：

```bash
sudo systemctl restart pyflask
```

### 4.5 自定义安装根目录（`--prefix`，可选）

默认装在 `/opt`（`/opt/python3.11` + `/opt/pyflask`）。要换到别的**持久**目录：

```bash
sh install.sh --app /path/to/py_flask_server --prefix /srv/opt
```

- `--prefix` 必须是**绝对路径**，只支持字母/数字/`._-/`（会写进 systemd unit 做 sed 替换）
- unit 里的 `WorkingDirectory` / `ExecStart` 由 install.sh 按实际根目录改写，
  可随时确认：`systemctl cat pyflask`
- `.env` 里的 `LOG_FILE_PATH` 与数据库路径示例写的是 `/opt`，用 `--prefix` 时同步改
- 卸载时带上同一个 `--prefix`（或不带，uninstall.sh 会从 unit 里读回根目录）

---

## 5. 手动安装（不跑脚本，逐步操作）

如果自动脚本出问题，按这个顺序手工做。

### 5.1 安装 Python 运行时

```bash
sudo mkdir -p /opt
cd /opt/deploy-aarch64/runtime
sudo tar xzf cpython-3.11.18+*-aarch64-*.tar.gz
sudo mv python /opt/python3.11
/opt/python3.11/bin/python3 --version        # 应输出 Python 3.11.18
/opt/python3.11/bin/python3 -c "import ssl, sqlite3; print('ok')"
```

### 5.2 部署应用

```bash
sudo mkdir -p /opt/pyflask/app /opt/pyflask/wheels /opt/pyflask/logs
cp -r /path/to/py_flask_server/flask_server \
      /path/to/py_flask_server/webui \
      /path/to/py_flask_server/adminui \
      /path/to/py_flask_server/storage \
      /path/to/py_flask_server/scripts \
      /path/to/py_flask_server/wsgi.py \
      /path/to/py_flask_server/requirements.txt \
      /opt/pyflask/app/
cp /opt/deploy-aarch64/requirements.lock.txt /opt/pyflask/app/
cp /opt/deploy-aarch64/wheels/*.whl /opt/pyflask/wheels/
```

### 5.3 建虚拟环境并装依赖

```bash
sudo /opt/python3.11/bin/python3 -m venv /opt/pyflask/venv
sudo /opt/pyflask/venv/bin/python -m pip install \
    --no-index --find-links /opt/pyflask/wheels \
    -r /opt/pyflask/app/requirements.lock.txt
sudo /opt/pyflask/venv/bin/python -m pip list | wc -l      # 应约 31（29 个依赖 + pip + setuptools）
```

### 5.4 写配置

```bash
sudo cp /opt/deploy-aarch64/config/env.example /opt/pyflask/app/.env
sudo vi /opt/pyflask/app/.env          # 改 SECRET_KEY
```

### 5.5 装服务

```bash
sudo sed -e "s|__APPDIR__|/opt/pyflask/app|g" -e "s|__VENV__|/opt/pyflask/venv|g" \
    /opt/deploy-aarch64/scripts/pyflask.service > /etc/systemd/system/pyflask.service
sudo systemctl daemon-reload
sudo systemctl enable --now pyflask
sudo systemctl status pyflask
curl http://127.0.0.1:5000/api/v1/healthz
```

### 5.6 手工验证

```bash
systemctl status pyflask
curl -s http://127.0.0.1:5000/api/v1/health
curl -s http://127.0.0.1:5000/api/v1/healthz
curl -s http://127.0.0.1:5000/metrics | head
journalctl -u pyflask -n 20 --no-pager
```

---

## 6. 服务管理

```bash
sudo systemctl start pyflask        # 启动
sudo systemctl stop pyflask         # 停止（SIGTERM → waitress 优雅关闭，最多 15s）
sudo systemctl restart pyflask      # 重启
sudo systemctl status pyflask       # 状态
systemctl cat pyflask               # 查看实际生效的 unit（含 install.sh 改写后的路径）
```

开机自启已随 install.sh 启用（`systemctl enable pyflask`）。

### 日志

```bash
journalctl -u pyflask -f            # 实时跟随（stdout/stderr）
journalctl -u pyflask -n 100 --no-pager
```

> ⚠️ **Raspberry Pi OS 的 journald 默认是易失的（重启即失）**。因此
> `config/env.example` 配了 `LOG_FILE_PATH=/opt/pyflask/logs/server.log`：
> 应用自己的日志（含 request_id 与轮转）写到 SD 卡持久目录。
> 用 `--prefix` 装到别处时同步改这个路径；不需要文件日志就留空（只看 journalctl）。

---

## 7. 性能与调优指引

> 下面的数字是**基于 armv7 包在 Zynq A9 上的实测做的推算**（树莓派 3B 的
> Cortex-A53 单核性能约为 A9 的 2~3 倍），**不是板上实测值**——拿到板子后
> 请按实际情况调整。

| 项 | 指引 |
|---|---|
| `THREAD_NUM` | 4（Pi 3B 是 4 核 A53；4 线程够用） |
| `AUTH_PBKDF2_ITERATIONS` | 默认 600000：A9 实测 3.1s/次 → A53 预计 1~1.5s/次（估算）。嫌慢降 300000（约 0.5~0.8s），内网可接受 50000 |
| 内存 | 服务稳定占用约 45~60MB（与 armv7 包同量级），1GB 的 Pi 3B 足够 |
| 磁盘 | Python 168MB + venv 约 40~50MB（原生轮子带 .so）+ wheels 留档 10MB + 应用 |
| SD 卡 | 日志轮转已配（`LOG_MAX_BYTES` 默认 10MB × 5 份）；频繁写卡的场景可把 `LOG_FILE_PATH` 留空改用易失 journald |

---

## 8. 配置说明

完整示例见 `config/env.example`。几个关键项：

| 变量 | 板端建议 | 说明 |
|---|---|---|
| `SERVER_HOST` | `0.0.0.0` | 允许局域网访问 |
| `SERVER_PORT` | `5000` | HTTP 端口 |
| `THREAD_NUM` | `4` | waitress 工作线程（4 核 A53） |
| `SECRET_KEY` | **必须改** | 会话/CSRF 签名密钥 |
| `LOG_FILE_PATH` | `/opt/pyflask/logs/server.log` | 应用文件日志（journald 易失，靠它持久化） |
| `AUTH_PBKDF2_ITERATIONS` | `600000`（嫌慢再降） | 越大越安全越慢，见第 7 节 |
| `AUTH_STORE` | `memory` / `sqlalchemy` | memory 重启丢用户数据 |
| `SOCKETIO_ENABLED` | `false` | waitress 不支持 WebSocket |
| `TCP_ENABLED` / `UDP_ENABLED` | `false` | 需要协议服务时再开 |
| `METRICS_ENABLED` | `true` | `/metrics` 监控 |

### 定时任务（调度器）

板子是单进程、无 Redis → 用**内嵌 + direct 模式**：`.env` 里设 `SCHEDULER_EMBEDDED=true`，
在 `flask_server/task/` 下用 `@scheduled` 声明计划（cron 或 every 秒），
`systemctl restart pyflask` 后调度器随 Web 进程运行（到点在进程内直接执行任务，
无重试——handler 请保持幂等）。断电重启后的错过触发按 `SCHEDULER_MISFIRE_GRACE`
（默认 60 秒）补执行一次。`scripts/scheduler.py` 也随 install.sh 部署了，
也可以独立起一个调度进程（`ExecStart` 换成它即可），但单进程板子上一般用内嵌即可。
详见 [docs/scheduler.md](../../docs/scheduler.md)。

### 想让用户数据持久化

```bash
SQLALCHEMY_URI=sqlite:////opt/pyflask/app/storage/app.db
AUTH_STORE=sqlalchemy
```

然后初始化表（如果项目提供了迁移脚本）：

```bash
cd /opt/pyflask/app
sudo /opt/pyflask/venv/bin/python <<'PYEOF'
from flask_server.factory import create_core_app
from flask_server.module import sqlalchemy
from flask_server.module.sqlalchemy import load_po

# create_core_app 只装配配置与数据库、不加载组件：RBAC_ENABLED=true 时完整应用的
# 启动期 init_rbac 要查角色表，表还没建就查会崩溃（鸡生蛋问题），建表必须走这条轻量路径
app = create_core_app()
# load_po 重绑真实 ORM 模型：model/po 在 DB 就绪前被导入时 metadata 里只有占位类，
# 直接 create_all 会建出空库；load_po（rbac/audit 内部同款机制）重执行模块代码
for module, cls in [('flask_server.model.po.user', 'UserPO'),
                    ('flask_server.model.po.role', 'RolePO'),
                    ('flask_server.model.po.audit_log', 'AuditPO'),
                    ('flask_server.model.po.api_key', 'ApiKeyPO')]:
    load_po(module, cls)

db = sqlalchemy()
with app.app_context():
    db.create_all()
    print(sorted(db.metadata.tables.keys()))
PYEOF
```

预期输出全部表名（user / rbac_role / rbac_user_role / audit_log / api_key）。

---

## 9. 常见问题

| 现象 | 原因 | 解决 |
|---|---|---|
| `[0/7]` 报"当前是 32 位 ARM 系统" | 树莓派装的是 32 位 Raspberry Pi OS | 用 [armv7 包](../armv7/README.md)，或重装 64 位系统 |
| `install.sh` 报"未找到 systemctl" | 不是 systemd 系统 | 本包面向 systemd；sysvinit 的 aarch64 板子参考 armv7 脚本模式改造 |
| `install.sh` 报 `需要 root 权限` | 不是 root | `sudo sh install.sh ...` |
| 启动后 `status` 显示 failed | 应用启动报错 | `journalctl -u pyflask -n 50 --no-pager` |
| `508` / 端口占用 | 之前手工起的进程还在 | `ps \| grep wsgi.py`，`kill` 掉 |
| `ImportError: No module named xxx` | venv 没装全 | 重跑 `pip install --no-index --find-links /opt/pyflask/wheels -r /opt/pyflask/app/requirements.lock.txt` |
| 手工用 `requirements.txt` 安装报缺包 | colorama/tomli/async-timeout 不属于本依赖树 | 板端离线安装用 `requirements.lock.txt`（install.sh 已如此） |
| 网页打不开，本机 curl 正常 | 防火墙 / 不同网段 | 检查 `SERVER_HOST=0.0.0.0`；树莓派若开了 ufw：`sudo ufw allow 5000` |
| 登录慢 | PBKDF2 迭代高 | 调 `AUTH_PBKDF2_ITERATIONS`（见第 7 节） |
| 重启后用户没了 | `AUTH_STORE=memory` | 改 `sqlalchemy` + 持久化 DB |
| 重启后应用没了 | 应用装在了非持久目录 | 必须在 SD 卡根分区（如 `/opt`），不要在 `/tmp` |
| `校验失败：安装包不完整或已被改动` | 传输损坏（U 盘拷贝易截断）/ 包被替换 | 重新传包；先在有 sha256sum 的机器上 `sha256sum -c SHA256SUMS` 核对 |
| `警告：缺少 sha256sum` | 极简 rootfs 没装 coreutils | 先在别处校验；或装 coreutils 后重跑 |
| `健康检查: 失败` 且 install.sh 退出码 1 | 服务起来了但 healthz 不通 | 依次看 `systemctl status pyflask`、`journalctl -u pyflask -n 50`、`.env` 的 `SERVER_HOST`/`SERVER_PORT` 与数据库配置 |

---

## 10. 升级与卸载

### 升级应用（只换代码）

```bash
# 传新代码上去覆盖
scp -r flask_server webui adminui scripts wsgi.py pi@<ip>:/opt/pyflask/app/
sudo systemctl restart pyflask
```

依赖没变就不用动 venv。

### 升级依赖

```bash
# 在有网机器上按 requirements.lock.txt 逐个 --no-deps 下载新的 aarch64 wheel
# （详见第 14 节；传上去后替换 wheels/ 并同步更新 requirements.lock.txt）
sudo /opt/pyflask/venv/bin/python -m pip install --no-index \
    --find-links /opt/pyflask/wheels -r /opt/pyflask/app/requirements.lock.txt
sudo systemctl restart pyflask
```

### 卸载

```bash
cd /opt/deploy-aarch64
sh uninstall.sh                 # 全部删除
sh uninstall.sh --keep-python   # 保留 Python 运行时
sh uninstall.sh --prefix /srv/opt   # 安装时用了 --prefix 的，指定同一个根目录
```

不指定 `--prefix` 时，`uninstall.sh` 从已安装的 `/etc/systemd/system/pyflask.service`
里读回安装根目录，读不到按默认 `/opt` 处理。

---

## 11. 已知限制

1. **必须 64 位系统 + systemd**：`uname -m` 要是 `aarch64`；sysvinit 的 aarch64
   板子（如某些 PetaLinux）参考 [armv7 包](../armv7/README.md) 的脚本模式改造。
2. **waitress 不支持 WebSocket**：需要 WebSocket 就得用 `server.py`（Flask 开发
   服务器/eventlet），但那样就失去了生产级可靠性。本项目默认关闭 SocketIO。
3. **单进程多线程**：`AUTH_STORE=memory` 和内存缓存都是进程内的，
   多进程部署（gunicorn 多 worker）会导致 token 不共享 —— 要么单进程，要么上 Redis。
4. **没有 HTTPS**：板子是 HTTP 明文。要对外暴露请在前面挂 nginx 或走内网。
5. **journald 易失**（Raspberry Pi OS 默认）：靠 `LOG_FILE_PATH` 的应用文件日志
   持久化，见第 6 节。
6. **Python 运行时不能随便挪**：venv 里的路径是绝对路径，移动 `/opt/pyflask` 后
   需要重建 venv（或 `python -m venv --upgrade`）。

---

## 12. 与 armv7 包的关系

同一个仓库、两套架构，**wheel 与运行时不能混用**：

| | [armv7 包](../armv7/README.md) | 本包（aarch64） |
|---|---|---|
| 运行时 | `cpython-3.11.18-...-armv7-unknown-linux-gnueabihf` | `cpython-3.11.18-...-aarch64-unknown-linux-gnu` |
| wheels | 25 个（无 cryptography/greenlet） | 29 个（含 cryptography/greenlet/cffi/pycparser） |
| MarkupSafe | 3.0.4（3.x 里唯一有 armv7 wheel 的版本） | 3.0.3（与 constraints 一致） |
| 服务 | SysV init（PetaLinux） | systemd（Raspberry Pi OS / Ubuntu） |
| 目标板 | Zynq-7020（32 位 Cortex-A9） | 树莓派 3B/3B+ 等（64 位 Cortex-A53） |

两边的 `requirements.lock.txt` 各自与自己的 `wheels/` 一一对应，不要互换。

---

## 13. 关于放进 git

这个包约 58MB（Python 运行时 ~47MB + wheels ~10MB）。仓库沿用 armv7 包的约定：
**`runtime/` 与 `wheels/` 不进 git**（见根目录 `.gitignore`），文档和脚本进 git，
二进制随 U 盘/SD 卡或内部制品库走。需要重建时用第 14 节的命令重新下载。

---

## 14. 怎么重新生成这个包（换版本 / 换板子时）

> 下面的手工流程已脚本化：`python scripts/build_deploy_package.py --arch aarch64`
> （或 `make package-aarch64`）自动完成"范围检查 → 逐包下载 → 闭包校验 →
> SHA256SUMS → 自验"。手工步骤保留，用于对照与特殊场景。

在有网的 x86 Linux（或 WSL）上：

```bash
# 1) 换 Python 版本：去 python-build-standalone 找对应的 aarch64 包
#    https://github.com/astral-sh/python-build-standalone/releases
#    文件名形如 cpython-3.11.18+20261110-aarch64-unknown-linux-gnu-install_only.tar.gz
mkdir -p runtime && cd runtime
curl -LO <上面的下载地址>

# 2) 下载 aarch64 wheel：以 requirements.lock.txt 为准，逐个 --no-deps 下载。
#    ⚠️ 不要用 `pip download -r requirements.txt` 整体解析：colorama/tomli/
#    async-timeout 不属于本依赖树，整体解析会缺包失败。
cd ..
rm -rf wheels && mkdir wheels
while read -r spec; do
    case "$spec" in ''|\#*) continue ;; esac
    pip download "$spec" \
        --platform manylinux2014_aarch64 \
        --platform manylinux_2_17_aarch64 \
        --platform manylinux_2_28_aarch64 \
        --platform manylinux_2_31_aarch64 \
        --platform linux_aarch64 \
        --python-version 3.11 \
        --only-binary=:all: \
        --no-deps -d wheels/ || echo "FAILED: $spec"
done < requirements.lock.txt

# 3) 重新算校验和（在包根目录执行；可保留原文件的注释头。
#    runtime tarball 不在本机时，把旧 SHA256SUMS 的 runtime 行合并进新文件）
sha256sum runtime/*.tar.gz wheels/*.whl > SHA256SUMS
```

> `--platform` 是关键：不加的话 pip 会按当前机器（x86_64）下载，装到板子上会报
> `not a supported wheel on this platform`。

重新生成后必须做的三件事：

1. **lock 与 wheels 一一对应**：增删依赖/升版本时同步更新 `requirements.lock.txt`
   （名字与版本都要对上，否则板端 `--no-index` 安装会缺包）
2. **校验依赖闭包**：每个 wheel 的 `Requires-Dist`（按 py3.11 / linux / aarch64
   目标环境评估标记、不装 extras）都应落在集合内。可解析每个 wheel 的
   `*.dist-info/METADATA` 核对（本次打包即如此验证：29 个 wheel 闭包完整；
   注意 cryptography 需要 cffi，而仓库 constraints.txt 目前漏了它）
3. **原生轮子确认**：aarch64 上 cryptography / greenlet / MarkupSafe / SQLAlchemy
   是原生 wheel（其余 pure-python）；换 Python 小版本时确认 cp311 标签仍覆盖

换 32 位板子（如树莓派 3B 装 32 位系统）请用 [armv7 包](../armv7/README.md)
的 `--platform ...armv7l` 参数重新打包，不要改本包。

---

## 15. 可选组件（S3 对象存储 / MQTT 服务器 / PostgreSQL 驱动）

离线包已内置三个可选功能的完整依赖闭包（`requirements.lock.txt` 末尾三组条目，
install.sh 会一并安装）——**不启用时零影响**（不会被 import，仅占包体积）。

| 组件 | 启用方式 | 依赖 | 板端配置 |
|---|---|---|---|
| S3 对象存储后端 | `STORAGE_BACKEND=s3` | boto3（纯 Python）+ 闭包 7 包 | `S3_ENDPOINT_URL` / `S3_BUCKET` / 凭据，见 `config/env.example` |
| MQTT 协议服务器 | `MQTT_ENABLED=true` | amqtt + 闭包 20 包（含 pydantic_core 等 aarch64 原生 wheel） | `MQTT_HOST` / `MQTT_PORT` / `MQTT_MAX_CONNECTIONS` |
| PostgreSQL 驱动 | `SQLALCHEMY_URI` 用 `postgresql+psycopg://` 前缀 | psycopg + psycopg-binary（2 包，wheel 自带 libpq） | `SQLALCHEMY_URI`，选型见 `docs/configuration.md` |

> **裁剪/musl 系统的 aarch64 板子**：psycopg-binary 提供 manylinux（glibc）与
> musllinux wheel，但若 rootfs 为自定义构建、上述 wheel 均不适用时，改用纯
> Python 驱动 pg8000（`postgresql+pg8000://` 前缀）——把 armv7 包 lock 中的
> pg8000/scramp/asn1crypto 三个条目移入本包 lock，重跑打包脚本即可。

典型组合（树莓派 + 板内 MinIO + 设备 MQTT 接入）：

```bash
# /opt/pyflask/app/.env
STORAGE_BACKEND=s3
S3_ENDPOINT_URL=http://127.0.0.1:9000    # 板内 MinIO（或内网其他机器）
S3_BUCKET=app-files
S3_ACCESS_KEY_ID=你的ak
S3_SECRET_ACCESS_KEY=你的sk
MQTT_ENABLED=true
MQTT_MAX_CONNECTIONS=256                 # 每连接一个分发线程，树莓派建议 ≤256
```

改完 `systemctl restart pyflask` 生效。功能细节见仓库文档：
`docs/object-storage.md`、`docs/mqtt-server.md`。

**不需要时如何瘦身**：从 `requirements.lock.txt` 删除对应条目组，重跑
`python scripts/build_deploy_package.py --arch aarch64` 重新打包即可。
