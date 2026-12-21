#!/bin/sh
# =============================================================================
#  py_flask_server —— armv7 (Zynq-7020 / PetaLinux 2020.2) 离线安装脚本
#
#  在【板子上】运行。依赖全部在本目录里，不需要联网。
#
#  用法：
#      sh install.sh                    # 用本包自带的 app/ 或上级目录的项目
#      sh install.sh --app /mnt/usb/py_flask_server
#      sh install.sh --prefix /opt      # 改安装根目录（默认 /opt）
#
#  装完之后：
#      /etc/init.d/pyflask status
#      curl http://127.0.0.1:5000/api/v1/healthz
# =============================================================================
set -e

HERE=$(cd "$(dirname "$0")" && pwd)
PREFIX=/opt
APP_SRC=""

usage() {
    sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
    exit 0
}

while [ $# -gt 0 ]; do
    case "$1" in
        --app)    APP_SRC=$2; shift 2 ;;
        --prefix) PREFIX=$2;  shift 2 ;;
        -h|--help) usage ;;
        *) echo "未知参数: $1"; usage ;;
    esac
done

# --prefix 必须是绝对路径（会写进 init 脚本与 venv 的绝对路径），去掉尾部斜杠
case "$PREFIX" in
    /*) ;;
    *) echo "  !! --prefix 必须是绝对路径（当前: $PREFIX）"; exit 1 ;;
esac
case "$PREFIX" in
    *[!A-Za-z0-9._/-]*) echo "  !! --prefix 只支持字母/数字/._-/（当前: $PREFIX）"; exit 1 ;;
esac
while [ "${PREFIX%/}" != "$PREFIX" ]; do PREFIX=${PREFIX%/}; done
[ -n "$PREFIX" ] || { echo "  !! --prefix 不能是根目录 /"; exit 1; }

PYROOT=$PREFIX/python3.11
BASE=$PREFIX/pyflask
APPDIR=$BASE/app
VENVDIR=$BASE/venv
WHEELDIR=$BASE/wheels

echo "=============================================="
echo " py_flask_server 离线安装"
echo "  安装根目录: $PREFIX"
echo "  包所在位置: $HERE"
echo "=============================================="

# ---------------------------------------------------------------- 0. 检查
echo
echo "[0/7] 环境检查"
ARCH=$(uname -m)
echo "  架构: $ARCH"
case "$ARCH" in
    armv7l|armv6l) ;;
    *) echo "  !! 这个包是 armv7 的，当前架构是 $ARCH，继续可能失败";;
esac

[ "$(id -u)" = "0" ] || { echo "  !! 需要 root 权限运行"; exit 1; }
command -v tar >/dev/null || { echo "  !! 缺少 tar"; exit 1; }

# 完整性校验：SHA256SUMS 覆盖 runtime/ 与 wheels/，先校验再解压/装依赖
if [ -f "$HERE/SHA256SUMS" ]; then
    if command -v sha256sum >/dev/null 2>&1; then
        echo "  校验 SHA256SUMS ..."
        SUMS=$(mktemp)
        # SHA256SUMS 带 BOM/注释行且可能是 CRLF（BusyBox 的 sha256sum 不会自己容错）：
        # 先去掉 CR，只留"64 位哈希 + 两空格 + 文件名"的记录行。
        tr -d '\r' < "$HERE/SHA256SUMS" | grep '  ' > "$SUMS" || true
        if ( cd "$HERE" && sha256sum -c "$SUMS" ); then
            echo "  校验通过"
        else
            rm -f "$SUMS"
            echo "  !! 校验失败：安装包不完整或已被改动，不要继续安装"
            echo "     重新从可信来源获取部署包，或核对 SHA256SUMS 后再试"
            exit 1
        fi
        rm -f "$SUMS"
    else
        echo "  !! 警告：缺少 sha256sum（coreutils），跳过完整性校验"
        echo "     建议先在有 sha256sum 的机器上执行 sha256sum -c SHA256SUMS"
    fi
else
    echo "  !! 警告：缺少 SHA256SUMS，跳过完整性校验"
fi

# ---------------------------------------------------------------- 1. Python
echo
echo "[1/7] 安装 Python 3.11 运行时"
if [ -x "$PYROOT/bin/python3" ]; then
    echo "  已存在: $($PYROOT/bin/python3 --version)"
else
    PY_TGZ=$(ls "$HERE"/runtime/cpython-*-armv7-*.tar.gz 2>/dev/null | head -1)
    [ -n "$PY_TGZ" ] || { echo "  !! 找不到 runtime/ 下的 Python 压缩包"; exit 1; }
    echo "  解压 $(basename "$PY_TGZ") ..."
    mkdir -p "$PREFIX"
    TMPD=$(mktemp -d)
    tar xzf "$PY_TGZ" -C "$TMPD"
    rm -rf "$PYROOT"
    mv "$TMPD/python" "$PYROOT"
    rmdir "$TMPD"
    echo "  已安装: $($PYROOT/bin/python3 --version)"
fi

# ---------------------------------------------------------------- 2. 项目
echo
echo "[2/7] 部署应用"
if [ -z "$APP_SRC" ]; then
    if [ -f "$HERE/app/wsgi.py" ]; then
        APP_SRC="$HERE/app"
    elif [ -f "$HERE/../../wsgi.py" ]; then
        APP_SRC="$HERE/../.."
    fi
fi
[ -n "$APP_SRC" ] && [ -f "$APP_SRC/wsgi.py" ] || {
    echo "  !! 找不到项目源码（需要含 wsgi.py 的目录）"
    echo "     用 --app <项目路径> 指定，或把项目拷到 $HERE/app/"
    exit 1
}
echo "  来源: $APP_SRC"
mkdir -p "$BASE"
rm -rf "$APPDIR"
mkdir -p "$APPDIR"
# 只拷运行需要的东西（不用 tar --exclude：BusyBox 的 tar 对这个选项支持不一致）
# 只拷运行需要的东西（adminui 是管理控制台的静态资源目录，随 ADMIN_UI_ENABLED 使用）
for item in flask_server webui adminui storage scripts; do
    [ -d "$APP_SRC/$item" ] && cp -r "$APP_SRC/$item" "$APPDIR"/
done
for item in wsgi.py requirements.txt; do
    [ -f "$APP_SRC/$item" ] && cp -f "$APP_SRC/$item" "$APPDIR"/
done
# storage 是上传文件根目录，也是 README 推荐的 SQLite 库所在；源码没有该目录时
# 也要创建，否则按 README 配置 SQLite 会因目录不存在而"unable to open database file"崩溃循环
mkdir -p "$APPDIR/storage"
# 依赖锁定文件随部署包走（与 wheels/ 一一对应），拷进应用目录供离线安装/日后重装
[ -f "$HERE/requirements.lock.txt" ] && cp -f "$HERE/requirements.lock.txt" "$APPDIR"/
# 清掉缓存目录
for d in $(find "$APPDIR" -name __pycache__ -type d 2>/dev/null); do
    rm -rf "$d"
done
[ -f "$APPDIR/wsgi.py" ] || { echo "  !! 部署失败：wsgi.py 没拷过来"; exit 1; }
echo "  已部署: $(du -sh "$APPDIR" | cut -f1)"

# ---------------------------------------------------------------- 3. 虚拟环境
echo
echo "[3/7] 创建虚拟环境并离线安装依赖"
if [ ! -x "$VENVDIR/bin/python" ]; then
    "$PYROOT/bin/python3" -m venv "$VENVDIR"
fi
mkdir -p "$WHEELDIR"
cp -f "$HERE"/wheels/*.whl "$WHEELDIR"/ 2>/dev/null || true
# 离线安装以 requirements.lock.txt 为准（与 wheels/ 一一对应的冻结依赖集）。
# 不用 requirements.txt 解析：它是全平台清单（cryptography 无 armv7 wheel、
# greenlet/colorama 是其它平台的传递依赖），直接解析会 ResolutionImpossible
"$VENVDIR/bin/python" -m pip install -q --no-index --find-links "$WHEELDIR" \
    -r "$APPDIR/requirements.lock.txt"
echo "  已安装 $("$VENVDIR/bin/python" -m pip list 2>/dev/null | wc -l) 个包"

# ---------------------------------------------------------------- 4. 配置
echo
echo "[4/7] 配置文件"
if [ -f "$APPDIR/.env" ]; then
    echo "  已存在 .env，保留不动"
else
    if [ -f "$HERE/config/env.example" ]; then
        cp "$HERE/config/env.example" "$APPDIR/.env"
        echo "  已从 config/env.example 生成 .env"
        echo "  ⚠ 请修改 $APPDIR/.env 里的 SECRET_KEY"
    else
        echo "  !! 缺 config/env.example，跳过（服务可能起不来）"
    fi
fi

# ---------------------------------------------------------------- 5. 服务
echo
echo "[5/7] 安装 init 服务"
[ -f "$HERE/scripts/pyflask" ] || { echo "  !! 缺 scripts/pyflask"; exit 1; }
# 把 init 脚本里的默认安装根目录改写成实际值（--prefix /opt 时就是原样拷贝），
# 否则 scripts/pyflask 里写死的 /opt 会让非默认前缀的服务启动失败。
sed "s|^PREFIX=/opt\$|PREFIX=$PREFIX|" "$HERE/scripts/pyflask" > /etc/init.d/pyflask
grep -q "^PREFIX=$PREFIX\$" /etc/init.d/pyflask || {
    echo "  !! init 脚本安装根目录改写失败（期望: $PREFIX）"
    exit 1
}
chmod 755 /etc/init.d/pyflask
if command -v update-rc.d >/dev/null 2>&1; then
    update-rc.d pyflask defaults >/dev/null 2>&1 || true
    echo "  已注册开机自启（rc5.d）"
else
    ln -sf ../init.d/pyflask /etc/rc5.d/S20pyflask 2>/dev/null || true
    echo "  已手动创建 rc5.d 链接"
fi

# ---------------------------------------------------------------- 6. 启动
echo
echo "[6/7] 启动服务"
/etc/init.d/pyflask restart || {
    echo "  !! 启动失败，看日志： /var/log/pyflask.log"
    tail -30 /var/log/pyflask.log
    exit 1
}

# ---------------------------------------------------------------- 7. 自检
echo
echo "[7/7] 自检"
PORT=$(sed -n 's/^[[:space:]]*SERVER_PORT[[:space:]]*=[[:space:]]*\([0-9]\+\).*/\1/p' "$APPDIR/.env" 2>/dev/null | tail -1)
[ -n "$PORT" ] || PORT=5000
IP=$(ip route get 1 2>/dev/null | sed -n 's/.* src \([0-9.]\+\).*/\1/p' | head -1)
echo "  监听端口: $PORT"
echo "  本机地址: ${IP:-127.0.0.1}"
if wget -q -T 3 -O /dev/null "http://127.0.0.1:$PORT/api/v1/healthz"; then
    echo "  健康检查: 通过"
else
    # 自检失败必须让脚本以非 0 退出：无人值守部署不能"报成功但服务是坏的"
    echo "  !! 健康检查: 失败（退出码 1），请依次检查："
    echo "     1) /etc/init.d/pyflask status"
    echo "     2) tail -50 /var/log/pyflask.log"
    echo "     3) curl -v http://127.0.0.1:$PORT/api/v1/healthz"
    echo "     4) 检查 $APPDIR/.env 里的 SERVER_HOST / SERVER_PORT 与数据库配置"
    exit 1
fi

echo
echo "=============================================="
echo " 安装完成"
echo
echo "  访问:    http://${IP:-<板子IP>}:$PORT/"
echo "  接口:    http://${IP:-<板子IP>}:$PORT/api/v1/health"
echo "  文档:    http://${IP:-<板子IP>}:$PORT/docs"
echo "  指标:    http://${IP:-<板子IP>}:$PORT/metrics"
echo
echo "  服务:    /etc/init.d/pyflask {start|stop|restart|status}"
echo "  日志:    /var/log/pyflask.log"
echo "  配置:    $APPDIR/.env"
echo "=============================================="
