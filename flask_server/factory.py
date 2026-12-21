import hashlib
import uuid
from functools import wraps

from .async_bootstrap import is_patched, requested_async_mode
from .config import config

# eventlet 的 monkey_patch 是**导入期**行为，已由入口脚本在导入 Flask 之前执行
# （见 flask_server/async_bootstrap.py）。本模块只读取"进程实际处于哪种模式"：
# 若入口脚本没调用 prepare_async_mode()（例如测试直接 import 本模块），
# 就降级为 threading —— 在这里补打补丁已经太晚，反而会让 eventlet 去打补丁
# 时遍历已导入的 werkzeug 对象并抛 "Working outside of application context"。
_socketio_will_init, _async_mode = requested_async_mode()
if _socketio_will_init and _async_mode == 'eventlet' and not is_patched():
    _async_mode = 'threading'

from flask import Flask, request, g, Response
from flask_cors import CORS
from werkzeug.exceptions import HTTPException, UnprocessableEntity
from flask_smorest import Api
from .util import Logger, GraceResult, CommonUtil

# Flask 应用工厂
#
# 0.8 起**导入本模块不会创建 app**（旧行为是模块底部 `app = create_app()`，
# 任何 import 都会完整装配：连库、扫描 controller/handler、初始化日志 handler）。
#
# 现在的入口：
#   - WSGI/容器：`from flask_server.wsgi import app`（gunicorn/flask CLI 用
#     `flask_server.wsgi:app`）；
#   - 包的惰性兼容入口：`from flask_server import app` 仍可用，但只有**首次访问**才装配；
#   - 后台 worker/CLI：`create_core_app()` 只装配配置 + DB，不加载 HTTP 栈；
#   - 多实例/测试：直接调用 `create_app(...)`。
#
# 仍然是**进程级单例**的部分（有意为之，见 create_app 的文档字符串）：
#   SQLAlchemy 的 db 对象 / Flask-Migrate、SocketIO；
#   logger / Prometheus 指标已按 app 隔离（app.extensions），见 module/container.py。

# X-Request-Id 清洗上限：控制字符会污染日志格式（log forging 面），
# 超长值会撑大每条日志与响应头；截断 + 清洗后仅保留可打印字符
_MAX_REQUEST_ID_LEN = 64

# 支持携带 body 的方法：POST/PUT/PATCH/DELETE
_BODY_METHODS = ('POST', 'PUT', 'PATCH', 'DELETE')

# 基础安全响应头（SECURITY_HEADERS_ENABLED=true 时生效）
_SECURITY_HEADERS = {
    'X-Content-Type-Options': 'nosniff',
    'X-Frame-Options': 'DENY',
    'Referrer-Policy': 'no-referrer',
}

# 其余路径收紧：不信任内联脚本与远程脚本（webui 若含内联脚本需自行放行）
_CSP_STRICT = "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'"


# Common Annotation ########

def json_response(func):
    """统一 JSON 响应装饰器。

    - GraceResult/自定义对象 → {code, msg, data} JSON
    - None → GraceResult.ok()；str/bytes → GraceResult.ok(data=值)（保证始终 application/json，
      避免视图返回字符串时被 Flask 当作 text/html 渲染，破坏统一响应格式）
    - 返回 (data, status[, headers]) 元组 / Response 对象时透传
    """
    @wraps(func)
    def wrapper(*args, **kwargs):
        resp = func(*args, **kwargs)
        if isinstance(resp, tuple):
            # 支持 Flask 2/3 元组约定：(data, status) / (data, status, headers)
            obj, status = resp[0], resp[1]
            headers = resp[2] if len(resp) >= 3 else None
            # 视图返回 Response 时直接透传，避免序列化响应对象
            if isinstance(obj, Response):
                return (obj, status, headers) if headers is not None else (obj, status)
            if obj is None:
                obj = GraceResult.ok()
            elif isinstance(obj, (str, bytes, bytearray)):
                obj = GraceResult.ok(obj)
            data = CommonUtil.obj_to_dict(obj)
            return (data, status, headers) if headers is not None else (data, status)
        # 视图直接返回 Response（send_file/redirect 等）时原样透传
        if isinstance(resp, Response):
            return resp
        if resp is None:
            resp = GraceResult.ok()
        elif isinstance(resp, (str, bytes, bytearray)):
            resp = GraceResult.ok(resp)
        return CommonUtil.obj_to_dict(resp)
    return wrapper


# Request Param Parser ########

def _sanitize_request_id(raw):
    """清洗客户端传入的 X-Request-Id：去控制字符 + 截断；无效值回退自动生成"""
    if not raw:
        return None
    cleaned = ''.join(ch for ch in raw if ch.isprintable())[:_MAX_REQUEST_ID_LEN]
    return cleaned or None


def init_request_info():
    if not hasattr(request, 'info'):
        request.info = {}
    # request_id 链路追踪：从 header 透传或自动生成（清洗防日志污染/超长行）
    request_id = _sanitize_request_id(request.headers.get('X-Request-Id')) or uuid.uuid4().hex
    request.info['request_id'] = request_id
    g.request_id = request_id
    Logger.set_request_id(request_id)
    # 默认初始化 payload，防止 content-type 不匹配时 AttributeError
    request.payload = {}


def parse_request_param():
    request.params = request.args.to_dict()


def parse_request_json():
    if request.method in _BODY_METHODS and request.is_json:
        # silent=True：非法 JSON 不在这里抛裸 400。Werkzeug 的 BadRequest 只带一句英文
        # description，客户端拿不到字段级信息；静默失败后把 payload 留空，交给视图层的
        # flask-smorest/webargs 统一产出 400 + messages（→ code=1001 参数错误）。
        # 视图应使用 schema 校验或 request.payload.get(...) 显式处理缺失字段；
        # 未捕获的 KeyError 属于服务端缺陷，按 500 处理（见 key_error_handler）。
        data = request.get_json(silent=True)
        # 顶层 JSON 必须为对象：数组/字符串等非 dict 会被视图按字段访问
        # （payload['x']）抛 TypeError → 500，归一为 {} 后由视图/校验层处理
        if data is not None and not isinstance(data, dict):
            Logger.warn(f'non-dict JSON payload ignored: {type(data).__name__}')
            data = {}
        request.payload = data if isinstance(data, dict) else {}


def parse_request_form_data():
    if request.method in _BODY_METHODS and \
            str(request.content_type).lower().startswith('application/x-www-form-urlencoded'):
        request.payload = request.form.to_dict()
    if request.method in _BODY_METHODS and \
            str(request.content_type).lower().startswith('multipart/form-data'):
        request.payload = dict(request.form.to_dict(), **request.files.to_dict())


def set_request_id_header(resp):
    # 回写 X-Request-Id，客户端可据此关联服务端日志进行链路追踪
    rid = getattr(g, 'request_id', None)
    if rid:
        resp.headers['X-Request-Id'] = rid
    return resp


def set_retry_after_header(resp):
    """429 响应补 Retry-After（RFC 6585 建议）。

    限流与登录锁定都会返回 429，客户端据此退避比盲目重试更友好。具体秒数由产生 429
    的一方写入 `g.retry_after`（限流=窗口长度，锁定=锁定剩余秒数）；未设置时用默认窗口。
    """
    if resp.status_code == 429 and 'Retry-After' not in resp.headers:
        seconds = getattr(g, 'retry_after', None) or 60
        resp.headers['Retry-After'] = str(int(seconds))
    return resp


# Swagger UI 资源来源（scheme://host[:port]）：CSP 需要放行它
# —— swagger-ui.css / swagger-ui-bundle.js 都从 OPENAPI_SWAGGER_UI_URL 取。
# 修复前 CSP 写死 cdn.jsdelivr.net：① style-src 未放行 CDN → 样式表被拦截（页面无样式）；
# ② 按文档把 SWAGGER_UI_URL 指向内网镜像后脚本也被拦 → /docs 白屏。
def _swagger_origin(url=None):
    """从 SWAGGER_UI_URL 提取 scheme://host 作为 CSP 白名单来源；非法/相对路径返回空串"""
    from urllib.parse import urlsplit
    parts = urlsplit(url if url is not None else config.swagger_ui_url or '')
    if parts.scheme in ('http', 'https') and parts.netloc:
        return f'{parts.scheme}://{parts.netloc}'
    return ''


def _csp_docs(swagger_origin):
    """/docs 的 CSP：放行 Swagger UI 资源的来源与内联脚本/样式"""
    cdn = f' {swagger_origin}' if swagger_origin else ''
    return (
        "default-src 'self'; "
        f"style-src 'self' 'unsafe-inline'{cdn}; "
        f"script-src 'self' 'unsafe-inline'{cdn}; "
        f"img-src 'self' data:{cdn}; "
        f"font-src 'self'{cdn}; "
        "connect-src 'self'"
    )


def set_etag_header(resp):
    """为 GET/HEAD 的 JSON 成功响应加 ETag，并处理 If-None-Match → 304。

    轮询类接口（探针/列表）重复返回同一份内容时，客户端带 If-None-Match 即可拿到
    空 body 的 304（`make_conditional` 负责比较 ETag 与 If-None-Match）。
    静态文件（send_file）、流式响应不参与：它们可能很大且已有自己的缓存语义。
    """
    if not config.etag_enabled:
        return resp
    if request.method not in ('GET', 'HEAD') or resp.status_code != 200:
        return resp
    if resp.is_streamed or resp.direct_passthrough:
        return resp
    if resp.mimetype != 'application/json':
        return resp
    digest = hashlib.sha256(resp.get_data()).hexdigest()[:32]
    resp.set_etag(digest)
    return resp.make_conditional(request)


def set_security_headers(resp):
    if config.security_headers_enabled:
        for k, v in _SECURITY_HEADERS.items():
            resp.headers.setdefault(k, v)
        # HSTS 仅在显式开启时注入（HTTP 明文场景浏览器会忽略，默认关闭避免影响本地开发）
        if config.hsts_enabled:
            resp.headers.setdefault(
                'Strict-Transport-Security',
                f'max-age={config.hsts_max_age}; includeSubDomains',
            )
        if request.path == config.api_docs_url:
            resp.headers.setdefault('Content-Security-Policy', _csp_docs(_swagger_origin()))
        else:
            resp.headers.setdefault('Content-Security-Policy', _CSP_STRICT)
    return resp


def clear_request_id(exc=None):
    """请求结束时清除 request_id，避免线程复用时串号"""
    Logger.clear_request_id()


# Exception Handler ########
# 恢复 RESTful 状态码：HTTP 异常保留原状态码，业务异常返回 500，参数错误返回 400

# 生产环境（非 development）5xx 响应不向客户端回显内部异常详情（可能含 SQL/路径/连接串），
# 详情只写入服务端日志（含 traceback）；development 环境保留详情便于本地调试。
def _internal_error_detail(e):
    return str(e) if config.app_env == 'development' else '服务器内部错误'


@json_response
def http_exception_handler(e):
    # 4xx（404/405 等）多为客户端/扫描器行为，记 WARNING 避免刷屏；5xx 才记 ERROR
    if e.code is not None and 400 <= e.code < 500:
        Logger.warn(f'http_exception_handler : {e}')
    else:
        Logger.error(f'http_exception_handler : {e}', exc_info=True)
    if e.code == 404:
        return GraceResult.error(data='资源不存在'), 404
    # 参数类客户端错误（如 webargs 的 400 invalid JSON / 缺字段）会附带字段级 messages。
    # 这类错误的业务码应与 422 保持一致（code=1001 参数错误 + data=messages），
    # 而不是落到下面通用分支被标成 -1（内部错误）——否则客户端无法区分"我发错了"和"服务端炸了"。
    err_data = getattr(e, 'data', None)
    if isinstance(err_data, dict):
        messages = err_data.get('messages') or err_data.get('errors')
        if messages:
            return GraceResult.param_error(data=messages), e.code
    # 5xx 脱敏：只回显通用消息；4xx 客户端错误信息可安全回显，
    # 但只回显 description（去掉 "405 Method Not Allowed:" 这类英文前缀长句，保持响应文案简洁）
    if e.code is not None and e.code < 500:
        data = getattr(e, 'description', None) or str(e)
    else:
        data = _internal_error_detail(e)
    return GraceResult.error(data=data), e.code


@json_response
def unprocessable_entity_handler(e):
    # 参数校验失败（flask-smorest/webargs 422）：统一为 GraceResult 格式，
    # 保留字段级错误信息供客户端定位问题。
    # 记 WARNING 且不带 traceback：这是客户端错误，与 http_exception_handler 的 4xx
    # 一致；否则客户端每次发错参数都会产生一条 ERROR+traceback，易刷屏并触发误告警。
    Logger.warn(f'unprocessable_entity_handler : {e}')
    data = getattr(e, 'data', None) or {}
    errors = data.get('messages') or data.get('errors')
    return GraceResult.param_error(data=errors), 422


@json_response
def key_error_handler(e):
    """未捕获的 KeyError 按 500 处理：它几乎总是服务端缺陷（字段名写错/数据缺失），
    把它映射成 400 会让监控看不到真实错误，还会向客户端泄漏内部字段名。

    视图若想对"缺字段"返回 400，请显式校验（schema 或 payload.get + 参数错误）。
    """
    Logger.error(f'unhandled KeyError (server bug): {e}', exc_info=True)
    return GraceResult.error(data=_internal_error_detail(e)), 500


@json_response
def all_exception_handler(e):
    # 防御性双保险：若 HTTPException 意外落入此 handler，仍按原状态码返回
    if isinstance(e, HTTPException):
        Logger.error(f'http_exception_fallback : {e}', exc_info=True)
        return GraceResult.error(data=_internal_error_detail(e)), e.code
    Logger.error(f'all_exception_handler : {e}', exc_info=True)
    return GraceResult.error(data=_internal_error_detail(e)), 500


# 注册函数 ########

def register_request_hooks(app):
    """注册请求生命周期钩子（顺序即执行顺序，务必与历史行为一致）。

    before_request 执行顺序：参数解析 → 限流 → 认证 → 指标计时
    （限流/认证/指标由 component 层在 create_app 中随后注册）
    """
    app.before_request(init_request_info)
    app.before_request(parse_request_param)
    app.before_request(parse_request_json)
    app.before_request(parse_request_form_data)
    app.after_request(set_request_id_header)
    app.after_request(set_retry_after_header)
    app.after_request(set_security_headers)
    # 注册顺序的逆序执行：ETag/条件请求先算（可能在 304 上继续叠加其它头）
    app.after_request(set_etag_header)
    app.teardown_request(clear_request_id)


def register_error_handlers(app):
    """注册统一异常处理（HTTPException / 422 / KeyError / 兜底 Exception）"""
    app.register_error_handler(HTTPException, http_exception_handler)
    app.register_error_handler(UnprocessableEntity, unprocessable_entity_handler)
    # KeyError 是服务端缺陷（不是参数错误）：见 key_error_handler 的说明
    app.register_error_handler(KeyError, key_error_handler)
    app.register_error_handler(Exception, all_exception_handler)


def _init_socketio(app, cfg):
    """按配置初始化 SocketIO（默认关闭；未安装依赖时告警降级）

    注意：eventlet 的 monkey_patch 必须在导入 socket 相关模块前执行，属于**导入期**
    行为；但 create_app(framework_config=...) 可能注入与进程默认不同的
    SOCKETIO_ENABLED / SOCKETIO_ASYNC_MODE。因此这里以 cfg 为准：
      - cfg 关闭 → 不初始化；
      - cfg 开启且 async_mode=threading → 可直接初始化；
      - cfg 开启且 async_mode=eventlet，但导入期未按该模式 monkey_patch →
        降级为 threading 并告警（不能事后打 eventlet 补丁）。
    """
    if not cfg.socketio_enabled:
        return None
    async_mode = cfg.socketio_async_mode or 'threading'
    if async_mode == 'eventlet' and (not _socketio_will_init or _async_mode != 'eventlet'):
        Logger.warn('SOCKETIO_ASYNC_MODE=eventlet requested by config, but eventlet '
                    'monkey_patch was not applied at import time; falling back to threading')
        async_mode = 'threading'
    try:
        from flask_socketio import SocketIO
        return SocketIO(
            app,
            async_mode=async_mode,
            ping_timeout=120,
            ping_interval=30,
            max_http_buffer_size=cfg.socketio_max_http_buffer_size,
            cors_allowed_origins=cfg.cors_origins,
        )
    except ImportError:
        Logger.warn('SOCKETIO_ENABLED=true but Flask-SocketIO not installed, skipping SocketIO init')
        return None


def create_app(app_config=None, framework_config=None):
    """创建并装配一个 Flask 应用实例。

    Args:
        app_config (dict, optional): 合并进 `app.config` 的 Flask 级配置
            （如 `{'TESTING': True}`）。
        framework_config (Config, optional): 框架配置对象（`flask_server.config.Config`）。
            不传则使用进程默认配置。传入后：
              - 创建期的装配（CORS / SECRET_KEY / OpenAPI / SocketIO / DB / 组件开关）
                全部读这个对象；
              - 请求期代码里的 `config.xxx` 通过 ConfigProxy 解析到它
                （见 flask_server/config.py::_resolve_config）。

    Returns:
        Flask: 已注册安全钩子、异常处理、限流/认证/指标与全部路由的应用实例。

    ⚠️ 进程级单例（同进程内多实例会共享，属已知设计约束）：
        - SQLAlchemy 的 `db` 与 Flask-Migrate（`init_SQLAlchemy` 只在首次绑定）。
          第二次 `create_app` 传入**不同** `SQLALCHEMY_URI` 会抛 `RuntimeError`
          （而不是静默复用第一个库——那会让"以为在写测试库、实际写生产库"成为可能）；
          需要多个数据库请用多进程/多容器部署。
        - SocketIO（eventlet 模式下必须全局唯一；eventlet monkey patch 是导入期决定的）
        - logger / Prometheus 指标已按 app 隔离（`app.extensions`），但每个 app 的 handler/
          registry 会持续存在；无 app 上下文时回退进程默认 logger/bundle
        - 内存缓存（有条目上限，超出淘汰最久未写入的键）/ 限流计数 / 认证 token 缓存
    """
    from .config import CONFIG_EXT_KEY, default_config
    from .module import init_SQLAlchemy, init_Migrate
    from .component import init_components
    from .controller import register_controllers

    cfg = framework_config if framework_config is not None else default_config

    app = Flask(__name__)
    # app_config 必须在任何装配之前合并：Api / SQLAlchemy / SocketIO / 组件开关都在
    # 装配期读 app.config，放在 create_app 末尾合并对它们完全不生效（历史缺陷）。
    app_config = dict(app_config or {})
    app.config.update(app_config)
    # 先落配置：组件注册与请求期钩子都从这里解析（必须早于任何装配）
    app.extensions[CONFIG_EXT_KEY] = cfg
    # 0.9：日志、指标等运行时对象按 app 隔离（见 module/container.py）
    Logger.configure(app, cfg)

    CORS(app, origins=cfg.cors_origins)

    # 安全配置：framework_config 派生值，但 app_config 显式指定时以其为准
    # （保持旧的"后写覆盖"语义，便于测试/调用方覆盖 SECRET_KEY 等）
    app.config['SECRET_KEY'] = app_config.get('SECRET_KEY', cfg.secret_key)
    app.config['MAX_CONTENT_LENGTH'] = app_config.get('MAX_CONTENT_LENGTH', cfg.max_content_length)

    # 非 development 环境使用默认 SECRET_KEY 时告警（生产环境必须修改）
    if cfg.app_env != 'development' and cfg.secret_key_is_default:
        Logger.warn('SECRET_KEY is set to the default scaffold value. '
                    'Please set a strong custom SECRET_KEY in production!')

    # flask-smorest API 文档 + 参数校验
    app.config.update({
        'API_TITLE': cfg.api_title,
        'API_VERSION': cfg.api_version,
        'OPENAPI_VERSION': '3.0.3',
        # API_DOCS_ENABLED=false 时整组文档路由（spec/Swagger UI/ReDoc）不注册：
        # OPENAPI_URL_PREFIX=None 是 flask-smorest 的官方禁用方式（DocBlueprintMixin
        # 对 None 直接跳过注册）；参数校验与 spec 生成不受影响
        'OPENAPI_URL_PREFIX': '/' if cfg.api_docs_enabled else None,
        'OPENAPI_JSON_PATH': cfg.api_spec_url,
        'OPENAPI_SWAGGER_UI_PATH': cfg.api_docs_url,
        'OPENAPI_SWAGGER_UI_URL': cfg.swagger_ui_url,
    })
    api = Api(app)
    # OpenAPI 安全方案：受保护接口在 spec 里引用 XAuthToken，生成客户端才能知道
    # 需要 X-AUTH-TOKEN 头（此前 /me 等接口在 /openapi.json 里看不出如何认证）。
    api.spec.components.security_scheme('XAuthToken', {
        'type': 'apiKey',
        'in': 'header',
        'name': 'X-AUTH-TOKEN',
        'description': '登录接口返回的 access token；AUTH_ENABLED=true 时 /api/ 下未豁免路径需要它',
    })


    socketio = _init_socketio(app, cfg)

    init_SQLAlchemy(app, cfg)
    init_Migrate(app)

    register_request_hooks(app)
    register_error_handlers(app)
    # 组件按 限流 → 认证 → 指标 的顺序注册（与历史 import 顺序一致，决定 before_request 执行序）
    init_components(app, cfg)
    register_controllers(app, api)

    # 管理控制台（ADMIN_UI_ENABLED）：前缀冲突检测 + IP 白名单守卫 + 启动告警。
    # 冲突检测必须晚于 register_controllers——controller 按文件名字母序注册，
    # admin_ui_controller 排第一，自身注册时看不到用户路由（见该模块 check_prefix_conflicts）
    if cfg.admin_ui_enabled:
        from .controller.admin_ui_controller import check_prefix_conflicts, make_ip_guard
        check_prefix_conflicts(app, cfg)
        app.before_request(make_ip_guard(cfg))
        if not cfg.auth_enabled:
            Logger.warn('ADMIN_UI_ENABLED=true 但 AUTH_ENABLED=false：全局认证拦截器未生效，'
                        '控制台数据接口仅靠 require_perm 的登录校验保护，且注册接口默认开放——'
                        '任何能访问本端口的人都可以注册账号进入控制台。'
                        '建议仅内网启用，或配置 ADMIN_UI_ALLOW_IPS')
        if not cfg.auth_apis_enabled:
            Logger.warn('ADMIN_UI_ENABLED=true 但 AUTH_APIS_ENABLED=false：登录接口未注册，'
                        '管理控制台将无法登录（用户体系由外部 IdP 接管时可忽略本告警）')

    # 便于调用方拿到与本 app 绑定的扩展对象（不依赖模块级全局）
    app.api = api
    app.socketio = socketio
    app.framework_config = cfg
    return app


def create_core_app(framework_config=None):
    """创建"最小应用"：配置 + SQLAlchemy/Migrate，不含路由、组件与请求钩子。

    供后台 worker、CLI、脚本使用：任务/服务代码仍可在 `with app.app_context()` 下
    使用 `current_app` / `db.session`，但不需要装配 HTTP 栈（CORS/OpenAPI/限流/认证/
    指标/控制器），也不会扫描 controller/handler 目录。

    Args:
        framework_config (Config, optional): 框架配置；不传则用进程默认配置。

    Returns:
        Flask: 只装配了配置与数据库的最小应用实例。
    """
    from .config import CONFIG_EXT_KEY, default_config
    from .module import init_SQLAlchemy, init_Migrate

    cfg = framework_config if framework_config is not None else default_config
    app = Flask(__name__)
    app.config['SECRET_KEY'] = cfg.secret_key
    app.extensions[CONFIG_EXT_KEY] = cfg
    Logger.configure(app, cfg)
    # worker 不需要反射（反射会真实连库且拖慢启动）；DB 仍按 SQLALCHEMY_URI 初始化，
    # 任务里第一次查询时才真正建立连接。
    init_SQLAlchemy(app, cfg, reflect=False)
    init_Migrate(app)
    app.framework_config = cfg
    return app
