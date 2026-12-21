"""模块裁剪开关测试（WEBAUI_ENABLED / API_DOCS_ENABLED / AUTH_APIS_ENABLED /
EXAMPLES_ENABLED + 内置管理接口随模块走）。

验证两点：
  1. 开关关闭时对应 controller 的路由**整体不注册**（url_map 断言——不用 HTTP
     状态断言：webui 的 catch-all 会把未知非 API 路径回退到 index.html，
     '/hello' 这类路径关闭后 HTTP 层可能是 200 而非 404）；
  2. 未列入门控表的模块（healthz/readyz 探针、ops queue/scheduler）始终注册，
     参数校验不受 API_DOCS_ENABLED 影响。
"""

from flask_server.config import Config
from flask_server.factory import create_app


def _rules(app):
    """app 已注册的全部 URL 规则文本集合"""
    return {rule.rule for rule in app.url_map.iter_rules()}


def _make_app(**overrides):
    return create_app(framework_config=Config(overrides))


# ---------------- 默认组合（向后兼容基线） ----------------

def test_default_app_registers_everything_except_off_by_default_modules(client):
    """默认配置：webui/文档/auth 接口/示例/审计都在；rbac/ops-mqtt 随其模块默认关闭"""
    rules = _rules(client.application)
    # 始终注册 / 默认开启的模块
    assert '/' in rules                      # webui
    assert '/docs' in rules                  # Swagger UI
    assert '/openapi.json' in rules          # OpenAPI spec
    assert '/hello' in rules                 # 示例（@app.route 风格）
    assert '/api/v1/echo' in rules           # 示例（Blueprint 风格）
    assert '/api/v1/auth/login' in rules     # auth 接口（AUTH_APIS_ENABLED 默认开）
    assert '/api/v1/audit/logs' in rules     # 审计（AUDIT_ENABLED 默认开）
    assert '/api/v1/ops/queue' in rules      # 任务子系统运维端点（始终注册）
    assert '/api/v1/ops/scheduler' in rules
    # 默认关闭的模块：接口不注册
    assert '/api/v1/rbac/roles' not in rules   # RBAC_ENABLED 默认 false
    assert '/api/v1/ops/mqtt' not in rules     # MQTT_ENABLED 默认 false
    assert '/ops-console' not in rules           # 管理控制台默认关闭
    assert '/api/v1/admin/overview' not in rules


# ---------------- 单开关裁剪 ----------------

def test_webui_disabled():
    """WEBAUI_ENABLED=false：'/' 与静态 catch-all 都不注册；API 不受影响"""
    app = _make_app(webui_enabled=False)
    rules = _rules(app)
    assert '/' not in rules
    assert '/<path:filename>' not in rules
    # API 面完好
    assert '/api/v1/healthz' in rules
    assert app.test_client().get('/api/v1/healthz').status_code == 200


def test_api_docs_disabled_hides_docs_but_keeps_validation():
    """API_DOCS_ENABLED=false：文档路由整体不注册，参数校验照常（422 仍可触发）"""
    app = _make_app(api_docs_enabled=False)
    rules = _rules(app)
    assert '/docs' not in rules
    assert '/openapi.json' not in rules
    c = app.test_client()
    # EchoSchema 缺 message 字段 → 校验仍生效（422 code 1001）
    resp = c.post('/api/v1/echo', json={})
    assert resp.status_code == 422
    assert resp.get_json()['code'] == 1001


def test_auth_apis_disabled():
    """AUTH_APIS_ENABLED=false：/api/v1/auth/* 整组不注册（与 AUTH_ENABLED 正交）"""
    app = _make_app(auth_apis_enabled=False)
    rules = _rules(app)
    for path in ('/api/v1/auth/register', '/api/v1/auth/login', '/api/v1/auth/me'):
        assert path not in rules
    # 探针不受影响
    assert '/api/v1/healthz' in rules


def test_examples_disabled_keeps_probes():
    """EXAMPLES_ENABLED=false：演示接口裁剪；health/healthz/readyz 探针保留"""
    app = _make_app(examples_enabled=False)
    rules = _rules(app)
    assert '/hello' not in rules
    assert '/api/v1/echo' not in rules
    # 探针属部署基础设施：始终注册
    assert '/api/v1/health' in rules
    assert '/api/v1/healthz' in rules
    assert '/api/v1/readyz' in rules


def test_audit_routes_follow_audit_switch():
    """AUDIT_ENABLED=false：/api/v1/audit/* 不注册；开启时存在"""
    assert '/api/v1/audit/logs' not in _rules(_make_app(audit_enabled=False))
    assert '/api/v1/audit/logs' in _rules(_make_app(audit_enabled=True))


def test_rbac_routes_follow_rbac_switch():
    """RBAC_ENABLED=true：/api/v1/rbac/* 注册（关闭时默认不注册，见基线测试）"""
    rules = _rules(_make_app(auth_enabled=True, rbac_enabled=True))
    assert '/api/v1/rbac/roles' in rules
    assert '/api/v1/rbac/users/<string:uid>/roles' in rules


# ---------------- 组合裁剪（典型纯 API 服务） ----------------

def test_combined_trim_yields_api_only_service(client):
    """组合裁剪：去掉 webui/文档/auth 接口/示例/审计后只剩业务骨架与探针"""
    app = _make_app(webui_enabled=False, api_docs_enabled=False,
                    auth_apis_enabled=False, examples_enabled=False,
                    audit_enabled=False)
    rules = _rules(app)
    assert '/' not in rules
    assert '/docs' not in rules and '/openapi.json' not in rules
    assert '/hello' not in rules and '/api/v1/echo' not in rules
    assert '/api/v1/auth/login' not in rules
    assert '/api/v1/audit/logs' not in rules
    # 保留：探针 + 任务子系统运维端点
    assert '/api/v1/healthz' in rules
    assert '/api/v1/health' in rules
    assert '/api/v1/readyz' in rules
    assert '/api/v1/ops/queue' in rules
    assert '/api/v1/ops/scheduler' in rules
    # 服务仍可正常提供 HTTP
    assert app.test_client().get('/api/v1/healthz').status_code == 200


# ---------------- 门控按 app 的 framework_config 判定 ----------------

def test_gate_reads_per_app_config():
    """同一进程内：不同 framework_config 的 app 得到不同路由集合
    （controller 模块只 import 一次，门控发生在注册阶段）"""
    full = _make_app()
    trimmed = _make_app(examples_enabled=False, webui_enabled=False)
    assert '/hello' in _rules(full)
    assert '/hello' not in _rules(trimmed)
    assert '/<path:filename>' in _rules(full)
    assert '/<path:filename>' not in _rules(trimmed)
