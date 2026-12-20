# 组件装配入口
#
# 组件（限流 / 认证 / 指标 / 拦截器）不再在 import 时修改"那个全局 app"，
# 而是暴露 `init_*(app)`，由 `flask_server.factory.create_app()` 显式调用。
# 这样才可能在同一进程里创建多个应用实例，也让测试无需依赖导入顺序。
#
# 注册顺序即 before_request 执行顺序：限流 → 认证 → 指标计时。
# 限流必须在认证之前（未登录请求也要受限流保护，防爆破）。
# RBAC 在认证之后装配（init_rbac 校验 AUTH_ENABLED 并预置角色存储；无 before_request 钩子，
# 权限检查发生在视图层 @require_perm/@require_roles 装饰器）。API Key（api_key）同样无
# before_request 钩子——X-API-KEY 的识别挂在 auth 拦截器内（api_keys_enabled 时），
# 装配期预置存储并可选接线 MQTT 认证（MQTT_AUTH=api_key）。审计（audit）是被动服务，
# 由 auth/rbac/api_key 在动作处直接调用，无需装配钩子。
#
# 注意"指标计时"这一项的语义：Flask 在任一 before_request 返回非 None 时短路后续钩子，
# 所以被限流/认证拦下的请求（429/401）不会执行 metrics_start_timer —— 它们会进入
# http_requests_total 计数，但不进入延迟直方图（metrics_record 中 start 为 None）。
# 这是刻意的取舍：拒绝类响应几乎没有业务耗时，混进延迟分位数反而会污染 P95/P99。

from . import interceptor  # noqa: F401  拦截器占位文件（纯注释，无副作用）
from . import rate_limit
from . import audit
from . import auth
from . import rbac
from . import api_key
from . import metrics


def init_components(app, cfg=None):
    """把全部横切组件装配到指定 app

    Args:
        app (Flask): 目标应用
        cfg (Config, optional): 应用的框架配置（注册期需要判断的开关，如 AUTH_ENABLED）
    """
    rate_limit.init_rate_limit(app, cfg)
    auth.init_auth(app, cfg)
    rbac.init_rbac(app, cfg)
    api_key.init_api_key(app, cfg)
    metrics.init_metrics(app, cfg)


__all__ = [
    'interceptor',
    'rate_limit',
    'audit',
    'auth',
    'rbac',
    'api_key',
    'metrics',
    'init_components',
]
