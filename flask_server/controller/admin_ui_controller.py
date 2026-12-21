"""管理控制台页面与静态资源服务（随 ADMIN_UI_ENABLED 开关裁剪，见 controller/__init__.py 门控表）。

只负责"页面壳"：控制台单页应用与静态资源挂在 admin_ui_prefix 前缀下（默认 /ops-console）。
控制台的数据接口全部在 admin_controller.py（/api/v1/admin/*），随同一开关裁剪；
IP 白名单守卫由 factory.py 在装配期统一注册（见 make_ip_guard）。

与业务 WebUI（webui_controller）正交共存的四个设计点：
- 独立静态目录（config.adminui_dir，不占用 webui/）：用户替换业务前端不影响控制台；
- 前缀具体规则按 Werkzeug 权重必然优先于 webui 的 /<path:filename> catch-all，
  不会被业务侧 SPA 回退吞掉；
- 页面壳公开（与 webui 同安全模型）：壳只暴露 UI 结构，全部数据接口需登录
  （require_perm，未登录 401）；
- 路径穿越防护与 webui_controller._is_path_safe 同一套 realpath 校验逻辑。

前端为原生 JS 单页（adminui/，hash 路由，零构建步骤）：除 index.html 外只有
app.js / style.css 两个真实文件，前缀下的未知路径一律 404（hash 路由不产生
服务端路径，无 SPA 回退需求）。
"""

import ipaddress
import os

from flask import abort, redirect, request, send_from_directory

from ..config import CONFIG_EXT_KEY, config
from ..util import CommonUtil, Logger

# 数据接口的 URL 前缀（admin_controller 的 Blueprint url_prefix 与此保持一致；
# IP 白名单守卫同时覆盖本模块的页面路径与该前缀）
ADMIN_API_PREFIX = '/api/v1/admin'

Logger.info('admin_ui_controller.py loaded')


def _is_path_safe(filename):
    """校验 filename 经 realpath 解析后仍在 adminui 目录内，防止 .. 路径探测。

    与 webui_controller._is_path_safe 同一套逻辑（两处独立实现避免跨 controller
    耦合；都是 ~10 行的稳定安全原语，改动需同步）。统一把反斜杠归一为正斜杠再
    校验：Windows 上反斜杠是分隔符，POSIX 上只是普通字符，让安全边界跨平台一致。
    """
    adminui_real = os.path.realpath(config.adminui_dir)
    normalized = filename.replace('\\', '/')
    filepath_real = os.path.realpath(os.path.join(config.adminui_dir, normalized))
    return filepath_real.startswith(adminui_real + os.sep) or filepath_real == adminui_real


def admin_console(filename):
    """控制台静态资源：adminui/ 内的真实文件才返回，未知路径一律 404（无 SPA 回退）

    尾斜杠规范化：经精确前缀规则（规则文本不含 <path>）命中首页且路径无尾斜杠时，
    308 重定向到带斜杠版本——index.html 的相对引用（app.js / style.css）只有在
    前缀目录下才能正确解析。真实文件请求（如 /ops-console/app.js，命中 <path>
    规则）不重定向。

    已知重定向链（werkzeug 行为，非缺陷）：直接请求 <prefix>/index.html 时，
    werkzeug 的 redirect_defaults 会把它重定向到 <prefix>（精确规则与 path 规则
    共用 endpoint 且精确规则带 defaults——与 webui 的 /index.html → / 同一机制），
    再经本函数的尾斜杠规范化落到 <prefix>/ 首页。浏览器自动跟随，无循环。
    """
    rule = request.url_rule.rule if request.url_rule is not None else ''
    if '<' not in rule and not request.path.endswith('/'):
        return redirect(request.path + '/', code=308)
    if not _is_path_safe(filename):
        abort(404)
    filepath = os.path.join(config.adminui_dir, filename)
    if not os.path.isfile(filepath):
        abort(404)
    return send_from_directory(config.adminui_dir, filename)


def _ip_allowed(ip, allowed):
    """精确 IP 或 CIDR 匹配；ip 无法解析（异常来源）时拒绝"""
    try:
        addr = ipaddress.ip_address(ip or '')
    except ValueError:
        return False
    for entry in allowed:
        try:
            if '/' in entry:
                if addr in ipaddress.ip_network(entry, strict=False):
                    return True
            elif entry == ip:
                return True
        except ValueError:
            # 非法条目在 config 解析期已告警丢弃，这里防御性跳过
            continue
    return False


def make_ip_guard(cfg):
    """生成 IP 白名单守卫（before_request；仅 ADMIN_UI_ENABLED=true 时由 factory 注册）。

    覆盖控制台页面路径（cfg.admin_ui_prefix）与数据接口前缀（ADMIN_API_PREFIX）。
    白名单为空时守卫直接放行（零开销）。IP 解析复用 CommonUtil.get_real_ip
    （尊重 TRUSTED_PROXIES，防 XFF 伪造）；精确 IP 与 CIDR 均支持。
    """
    allowed = list(cfg.admin_ui_allow_ips or [])
    prefix = cfg.admin_ui_prefix

    def guard():
        if not allowed:
            return None
        path = request.path
        if not (path == prefix or path.startswith(prefix + '/')
                or path.startswith(ADMIN_API_PREFIX)):
            return None
        ip = CommonUtil.get_real_ip(request, cfg.trusted_proxies)
        if _ip_allowed(ip, allowed):
            return None
        Logger.warn(f'admin ui access denied for ip={ip} path={path} (ADMIN_UI_ALLOW_IPS)')
        abort(403)

    return guard


def check_prefix_conflicts(app, cfg):
    """前缀冲突检测（factory 在全部 controller 注册完成后调用）。

    必须晚于 register_controllers：controller 按文件名字母序注册，本模块排第一，
    自身注册时看不到用户路由。发现其他 endpoint 占用前缀内规则时 fail-fast
    （静默互相遮蔽比启动失败更危险，与 controller fail-fast 哲学一致）。

    业务侧 webui 的 catch-all（/<path:filename>）不在前缀内，不会误报；
    前缀规则本身（endpoint='admin_ui'）跳过。
    """
    prefix = cfg.admin_ui_prefix
    for rule in app.url_map.iter_rules():
        if rule.endpoint == 'admin_ui':
            continue
        if rule.rule == prefix or rule.rule.startswith(prefix + '/'):
            raise RuntimeError(
                f'管理控制台前缀冲突：路由 {rule.rule}（endpoint={rule.endpoint}）'
                f'与 ADMIN_UI_PREFIX={prefix} 重叠。'
                '请调整 ADMIN_UI_PREFIX 或移除冲突路由后重启')


def register(app):
    """把控制台页面路由挂到指定 app（两条规则共用 endpoint 'admin_ui'）。

    前缀在注册期从本 app 的配置解析（与 register_controllers 读 cfg 的方式一致；
    此时 create_app 已把 framework_config 写入 app.extensions）。
    strict_slashes=False 使 '<prefix>/' 也能命中首页（与 '<prefix>' 等价）。
    """
    cfg = app.extensions.get(CONFIG_EXT_KEY)
    prefix = cfg.admin_ui_prefix if cfg is not None else config.admin_ui_prefix
    app.add_url_rule(prefix, 'admin_ui', admin_console,
                     defaults={'filename': 'index.html'}, methods=['GET'],
                     strict_slashes=False)
    app.add_url_rule(prefix + '/<path:filename>', 'admin_ui', admin_console, methods=['GET'])
