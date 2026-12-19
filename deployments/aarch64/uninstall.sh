#!/bin/sh
# =============================================================================
#  py_flask_server 卸载脚本（aarch64，在板子上运行）
#
#  用法：
#      sh uninstall.sh                    # 停服务 + 删 unit + 删 /opt/pyflask
#      sh uninstall.sh --keep-python      # 保留 Python 运行时（/opt/python3.11）
#      sh uninstall.sh --prefix /srv/opt  # 安装时用了 --prefix 的，卸载指定同一目录
#
#  不指定 --prefix 时，从已安装的 /etc/systemd/system/pyflask.service 里
#  读回安装根目录（install.sh 写入），读不到按默认 /opt 处理。
# =============================================================================
set -e

KEEP_PYTHON=0
PREFIX=""
while [ $# -gt 0 ]; do
    case "$1" in
        --keep-python) KEEP_PYTHON=1; shift ;;
        --prefix)      PREFIX=$2; shift 2 ;;
        -h|--help)     sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *)             echo "未知参数: $1"; exit 2 ;;
    esac
done

if [ -z "$PREFIX" ]; then
    # 从 unit 的 WorkingDirectory=<PREFIX>/pyflask/app 反推安装根目录
    PREFIX=$(sed -n 's|^WorkingDirectory=\(.*\)/pyflask/app$|\1|p' \
        /etc/systemd/system/pyflask.service 2>/dev/null | head -1)
    [ -n "$PREFIX" ] || PREFIX=/opt
fi
# 与 install.sh 同样的规范化：去掉尾部斜杠，拒绝根目录
while [ "${PREFIX%/}" != "$PREFIX" ]; do PREFIX=${PREFIX%/}; done
[ -n "$PREFIX" ] || { echo "  !! 安装根目录不能是 /"; exit 1; }

BASE=$PREFIX/pyflask
PYROOT=$PREFIX/python3.11

echo "==> 停止服务并取消开机自启"
systemctl disable --now pyflask 2>/dev/null || true

echo "==> 删除 systemd unit"
rm -f /etc/systemd/system/pyflask.service
systemctl daemon-reload

echo "==> 删除应用与虚拟环境（$BASE）"
rm -rf "$BASE"

if [ "$KEEP_PYTHON" = "1" ]; then
    echo "==> 保留 Python：$PYROOT"
else
    echo "==> 删除 Python 运行时（$PYROOT）"
    rm -rf "$PYROOT"
fi

echo "==> 完成"
echo "    （journald 里的历史日志可用 journalctl --rotate --vacuum-time=1s 清理）"