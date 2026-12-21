# Controller 自动发现注册
#
# 用法：在 controller/ 目录下新建 .py 文件并定义 Blueprint 实例（blp），
# 无需修改本文件——框架会自动导入该模块并注册其中所有 Blueprint。
#
# 约定（两种写法都支持，可混用）：
#   1. 定义 flask_smorest.Blueprint（推荐：自动校验 + OpenAPI 文档）
#   2. 定义模块级 `def register(app)`（用于 @app.route 风格或需要在 app 上挂 URL 规则）
#
# 注册顺序按文件名排序（确定性）；URL 匹配由 Werkzeug 按路由权重决定，与顺序无关。
#
# 模块裁剪（按配置开关跳过注册）：_CONTROLLER_GATES 把内置 controller 模块映射到
# Config 上的开关属性；开关为 false 时该模块整体不注册（路由/文档面消失），
# 并记一条 INFO 日志说明裁剪了哪个模块。未列入的模块（health_controller 探针、
# ops_controller 队列/调度器状态等部署基础设施）始终注册。
# 注意：门控在**每次 create_app** 时按该 app 的 framework_config 判定
# （controller 模块本身仍只 import 一次，跳过发生在注册阶段），
# 因此 create_app(framework_config=...) 注入不同开关会得到不同的路由集合。
#
# 与 handler/ 的策略差异（刻意）：
#   - controller 导入失败 → **fail-fast**：接口缺失意味着服务对外契约不完整，
#     静默跳过会让线上少一批接口而无人察觉；此处包装错误信息便于快速定位模块。
#   - handler 导入失败 → 跳过并记 ERROR：单个消息处理器不应拖垮整个 HTTP 服务。
#   handler 侧同样会打印日志，两侧都可观测。

import importlib
import pkgutil

from flask_smorest import Blueprint

from ..config import CONFIG_EXT_KEY
from ..util import Logger

# 幂等标记：同一 app 只装配一次（重复调用会重复 add_url_rule，产生重复路由规则）
_REGISTERED_KEY = 'flask_server.controllers_registered'

# 内置 controller 的裁剪开关：模块名 → Config 属性名（默认全为 true/false 见 config.py）
_CONTROLLER_GATES = {
    'webui_controller': 'webui_enabled',        # WEBAUI_ENABLED
    'auth_controller': 'auth_apis_enabled',     # AUTH_APIS_ENABLED
    'example_controller': 'examples_enabled',   # EXAMPLES_ENABLED
    'rbac_controller': 'rbac_enabled',          # RBAC_ENABLED（管理接口随模块走）
    'audit_controller': 'audit_enabled',        # AUDIT_ENABLED（查询接口随模块走）
    'mqtt_ops_controller': 'mqtt_enabled',      # MQTT_ENABLED（/api/v1/ops/mqtt 随模块走）
    'api_key_controller': 'api_keys_enabled',   # API_KEYS_ENABLED（管理接口随模块走）
    # 管理控制台：页面壳（admin_ui_controller）与数据接口（admin_controller）
    # 随同一开关裁剪（ADMIN_UI_ENABLED，默认关闭）
    'admin_ui_controller': 'admin_ui_enabled',
    'admin_controller': 'admin_ui_enabled',
}


def register_controllers(app, api, package_name='flask_server.controller'):
    """导入 controller 包下的所有模块，并把 Blueprint / register(app) 装配到指定 app。

    幂等：同一个 app 重复调用直接返回（标记写在 app.extensions，注册成功后才落标记，
    中途失败可重试）；另一个 app 实例（新的 Api）仍会完整装配。

    Args:
        app (Flask): 目标应用实例（传给模块级 register(app) 钩子）
        api (flask_smorest.Api): 与 app 绑定的 Api，用于注册 Blueprint
        package_name (str): controller 包名
    """
    if app.extensions.get(_REGISTERED_KEY):
        return

    # 门控读取本 app 的框架配置（create_app 早期已写入 extensions）；
    # 拿不到（外部直接调 register_controllers 的非常规场景）时按"全部注册"
    # 处理，保持旧行为
    cfg = app.extensions.get(CONFIG_EXT_KEY)

    package = importlib.import_module(package_name)
    for module_info in sorted(pkgutil.iter_modules(package.__path__), key=lambda m: m.name):
        gate_attr = _CONTROLLER_GATES.get(module_info.name)
        if gate_attr is not None and cfg is not None and not getattr(cfg, gate_attr, True):
            Logger.info(f'controller `{module_info.name}` not registered '
                        f'({gate_attr}=false, module trimming)')
            continue
        try:
            module = importlib.import_module(f'{package_name}.{module_info.name}')
        except Exception as e:
            raise RuntimeError(
                f'controller 模块 `{module_info.name}` 导入失败，应用无法启动：{e}'
                '（controller 采用 fail-fast，避免接口静默缺失；排查该文件的语法/导入错误）'
            ) from e

        # 约定 2：模块级 register(app) 钩子
        hook = getattr(module, 'register', None)
        if callable(hook):
            hook(app)

        # 约定 1：模块内的 Blueprint 实例
        for attr_name in dir(module):
            obj = getattr(module, attr_name)
            if isinstance(obj, Blueprint):
                api.register_blueprint(obj)

    app.extensions[_REGISTERED_KEY] = True


__all__ = ['register_controllers']
