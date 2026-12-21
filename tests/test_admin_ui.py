"""管理控制台（admin_ui_controller + admin_controller）测试。

覆盖：开关裁剪 / 静态资源与路径安全 / 前缀冲突 fail-fast / IP 白名单 /
overview 各子块降级 / 死信列表与重放（权限 + 审计）/ 与业务 webui 的正交性 /
/me 扩展 / 启动告警 / 自定义前缀。
"""

import re
from pathlib import Path

import pytest

from flask_server.config import Config
from flask_server.factory import create_app

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ADMINUI_DIR = PROJECT_ROOT / 'adminui'


def _make_app(**overrides):
    return create_app(framework_config=Config(overrides))


def _rules(app):
    """app 已注册的全部 URL 规则文本集合"""
    return {rule.rule for rule in app.url_map.iter_rules()}


@pytest.fixture
def admin_app():
    """ADMIN_UI_ENABLED=true 的隔离 app（AUTH 默认关：require_perm 退化为仅校验登录）"""
    app = _make_app(admin_ui_enabled=True)
    app.config['TESTING'] = True
    return app


@pytest.fixture
def admin_client(admin_app):
    return admin_app.test_client()


@pytest.fixture
def authed_headers(admin_client):
    """注册 + 登录并返回请求头。

    AUTH_ENABLED=false 时 require_perm 仍要求登录（与 audit/rbac 管理接口同语义）；
    注册/登录接口默认开放（AUTH_APIS_ENABLED=true），内存存储 + 10k 迭代（conftest）保证快。
    """
    admin_client.post('/api/v1/auth/register',
                      json={'username': 'console_user', 'password': 'Console#123'})
    resp = admin_client.post('/api/v1/auth/login',
                             json={'username': 'console_user', 'password': 'Console#123'})
    assert resp.status_code == 200
    return {'X-AUTH-TOKEN': resp.get_json()['data']['token']}


class _FakeQueue:
    """任务队列桩：控制死信数据、重放行为与故障注入（按模块属性 patch，不碰全局单例）"""

    def __init__(self, items=None, replay_result='task-new-1', errors=None):
        self._items = items or []
        self._replay_result = replay_result
        self._errors = errors or {}
        self.replayed_indices = []

    def stats(self):
        if 'stats' in self._errors:
            raise self._errors['stats']
        return {'ready': 0, 'pending': 0, 'delayed': 0,
                'dead': len(self._items), 'tracked': 0}

    def dead_letters(self, limit=20):
        if 'dead_letters' in self._errors:
            raise self._errors['dead_letters']
        return list(self._items)[:limit]

    def replay_dead(self, index=0):
        self.replayed_indices.append(index)
        if 'replay' in self._errors:
            raise self._errors['replay']
        return self._replay_result

    def close(self):
        pass


class _AuditCapture:
    """审计桩：记录 record() 调用（patch admin_controller 模块属性，不动全局 AuditService）"""

    def __init__(self):
        self.records = []

    def record(self, action, **kwargs):
        self.records.append((action, kwargs))


# ---------------------------------------------------------------------------
# 开关与门控
# ---------------------------------------------------------------------------

class TestGating:
    def test_admin_disabled_by_default(self, client):
        """默认配置：控制台页面与数据接口都不注册（API 路径不受 webui catch-all 影响）"""
        rules = _rules(client.application)
        assert '/ops-console' not in rules
        assert '/api/v1/admin/overview' not in rules
        assert client.get('/api/v1/admin/overview').status_code == 404

    def test_admin_disabled_webui_off_gives_404(self):
        """webui 也关闭时，未知路径（含 /ops-console）一律 404"""
        app = _make_app(admin_ui_enabled=False, webui_enabled=False)
        assert app.test_client().get('/ops-console').status_code == 404

    def test_admin_enabled_registers_all_routes(self, admin_app):
        rules = _rules(admin_app)
        assert '/ops-console' in rules
        assert '/ops-console/<path:filename>' in rules
        assert '/api/v1/admin/overview' in rules
        assert '/api/v1/admin/dead-letters' in rules
        assert '/api/v1/admin/dead-letters/<int:index>/replay' in rules


# ---------------------------------------------------------------------------
# 静态资源与路径安全
# ---------------------------------------------------------------------------

class TestStaticServing:
    def test_serves_index_and_assets(self, admin_client):
        resp = admin_client.get('/ops-console', follow_redirects=True)
        assert resp.status_code == 200
        assert 'text/html' in resp.headers['Content-Type']
        assert admin_client.get('/ops-console/app.js').status_code == 200
        assert admin_client.get('/ops-console/style.css').status_code == 200

    def test_index_redirects_to_trailing_slash(self, admin_client):
        """无尾斜杠首页 308 到带斜杠版本（相对资源引用才能在前缀目录下解析）"""
        resp = admin_client.get('/ops-console')
        assert resp.status_code == 308
        assert resp.headers['Location'].endswith('/ops-console/')

    def test_direct_index_html_request_resolves(self, admin_client):
        """直接请求 <prefix>/index.html 也能落到控制台首页。

        werkzeug 的 redirect_defaults 机制：精确规则（同 endpoint、带 defaults）
        会让 path 规则命中的 index.html 被重定向到 <prefix>（与 webui 的
        /index.html → / 同一机制），再经本视图的尾斜杠重定向落到首页——
        浏览器自动跟随，最终 200。
        """
        resp = admin_client.get('/ops-console/index.html', follow_redirects=True)
        assert resp.status_code == 200
        assert 'PyFlask 管理控制台' in resp.get_data(as_text=True)

    def test_direct_index_html_without_webui_catchall(self):
        """与 webui 是否启用无关：redirect_defaults 只看同 endpoint 的规则"""
        app = _make_app(admin_ui_enabled=True, webui_enabled=False)
        resp = app.test_client().get('/ops-console/index.html', follow_redirects=True)
        assert resp.status_code == 200
        assert 'PyFlask 管理控制台' in resp.get_data(as_text=True)

    def test_trailing_slash_serves_index(self, admin_client):
        assert admin_client.get('/ops-console/').status_code == 200

    def test_unknown_paths_404_no_spa_fallback(self, admin_client):
        """hash 路由不产生服务端路径：前缀下未知路径一律 404（不做 SPA 回退）"""
        assert admin_client.get('/ops-console/nope').status_code == 404
        assert admin_client.get('/ops-console/nope.js').status_code == 404

    def test_traversal_blocked(self, admin_client):
        for path in ('/ops-console/../../config.py',
                     '/ops-console/..%2f..%2fconfig.py',
                     '/ops-console/....//config.py'):
            assert admin_client.get(path).status_code == 404, path

    def test_is_path_safe_rejects_traversal(self, monkeypatch, tmp_path):
        """安全原语直测（与 webui_controller._is_path_safe 同语义）"""
        # 包级 `from flask_server import config` 拿到的是 ConfigProxy（惰性导出），
        # 直接对代理 setattr 即转发到解析出的配置对象（与 test_webui.py 同写法）
        from flask_server.config import config
        from flask_server.controller.admin_ui_controller import _is_path_safe
        monkeypatch.setattr(config, 'adminui_dir', str(tmp_path))
        (tmp_path / 'ok.js').write_text('x', encoding='utf-8')
        assert _is_path_safe('ok.js')
        for bad in ('../config.py', '..\\..\\config.py', '/etc/passwd',
                    'sub/../../x', '..', 'ok.js/../../x'):
            assert not _is_path_safe(bad), bad

    def test_index_html_has_no_inline_scripts(self):
        """CSP 为 script-src 'self'：index.html 的 <script> 必须全部带 src（防 /docs 白屏复发）"""
        text = (ADMINUI_DIR / 'index.html').read_text(encoding='utf-8')
        for match in re.finditer(r'<script\b[^>]*>', text):
            assert 'src=' in match.group(0), f'发现内联脚本: {match.group(0)}'


# ---------------------------------------------------------------------------
# 前缀冲突与自定义前缀
# ---------------------------------------------------------------------------

class TestPrefixHandling:
    def test_conflict_with_user_rule_detected(self):
        app = _make_app(admin_ui_enabled=True)
        app.add_url_rule('/ops-console/extra', 'user_view', lambda: 'x')
        from flask_server.controller.admin_ui_controller import check_prefix_conflicts
        with pytest.raises(RuntimeError, match='前缀冲突'):
            check_prefix_conflicts(app, app.framework_config)

    def test_webui_catchall_is_not_a_false_positive(self):
        """webui 的 /<path:filename> catch-all 不在前缀内：同开不冲突（装配成功即断言）"""
        app = _make_app(admin_ui_enabled=True, webui_enabled=True)
        assert '/ops-console' in _rules(app)

    def test_custom_prefix(self):
        app = _make_app(admin_ui_enabled=True, admin_ui_prefix='/my-admin',
                        webui_enabled=False)
        client = app.test_client()
        assert client.get('/my-admin', follow_redirects=True).status_code == 200
        assert client.get('/my-admin/app.js').status_code == 200
        assert client.get('/ops-console').status_code == 404
        # 数据接口前缀是固定的 /api/v1/admin，不随页面前缀变化
        assert '/api/v1/admin/overview' in _rules(app)


# ---------------------------------------------------------------------------
# IP 白名单
# ---------------------------------------------------------------------------

class TestIpGuard:
    def test_blocks_unlisted_ip(self):
        app = _make_app(admin_ui_enabled=True, admin_ui_allow_ips=['10.0.0.0/8'])
        client = app.test_client()   # 测试客户端 remote_addr=127.0.0.1
        assert client.get('/ops-console').status_code == 403
        assert client.get('/api/v1/admin/overview').status_code == 403
        # 无关路径不受影响
        assert client.get('/api/v1/healthz').status_code == 200

    def test_allows_listed_exact_ip(self):
        app = _make_app(admin_ui_enabled=True, admin_ui_allow_ips=['127.0.0.1'])
        assert app.test_client().get('/ops-console/', follow_redirects=True).status_code == 200

    def test_allows_cidr(self):
        app = _make_app(admin_ui_enabled=True, admin_ui_allow_ips=['127.0.0.0/8'])
        assert app.test_client().get('/ops-console/', follow_redirects=True).status_code == 200

    def test_empty_allowlist_means_open(self, admin_client):
        assert admin_client.get('/ops-console/', follow_redirects=True).status_code == 200


# ---------------------------------------------------------------------------
# overview 聚合与降级
# ---------------------------------------------------------------------------

class TestOverview:
    def test_requires_login(self, admin_client):
        assert admin_client.get('/api/v1/admin/overview').status_code == 401

    def test_shape_and_degradation(self, admin_client, authed_headers):
        resp = admin_client.get('/api/v1/admin/overview', headers=authed_headers)
        assert resp.status_code == 200
        data = resp.get_json()['data']
        assert set(data['modules']) == {'auth', 'rbac', 'api_keys', 'mqtt', 'audit_db'}
        assert data['modules']['auth'] is False          # 默认配置
        assert data['modules']['audit_db'] is False      # 无 SQLALCHEMY_URI
        assert data['health']['available'] is True
        assert data['health']['status'] == 'up'
        assert data['queue']['available'] is True
        assert data['queue']['backend'] == 'memory'      # conftest 无 REDIS_URL
        assert data['scheduler']['running'] is False
        assert 'note' in data['scheduler']
        assert data['mqtt']['available'] is False        # MQTT_ENABLED=false
        # 数据库未配置：审计查询不可用（事件本身降级为日志，不丢）
        assert data['recent_audit']['available'] is False
        assert 'error' in data['recent_audit']

    def test_queue_unavailable_degrades(self, admin_client, authed_headers, monkeypatch):
        """队列后端故障：聚合端点本身仍 200，queue 块 available=False + error"""
        from flask_server.module import TaskQueueUnavailable
        fake = _FakeQueue(errors={'stats': TaskQueueUnavailable('redis down')})
        monkeypatch.setattr('flask_server.controller.admin_controller.get_task_queue',
                            lambda: fake)
        data = admin_client.get('/api/v1/admin/overview',
                                headers=authed_headers).get_json()['data']
        assert data['queue']['available'] is False
        assert 'redis down' in data['queue']['error']

    def test_modules_reflects_config(self):
        app = _make_app(admin_ui_enabled=True, auth_enabled=True,
                        rbac_enabled=True, api_keys_enabled=True)
        app.config['TESTING'] = True
        client = app.test_client()
        client.post('/api/v1/auth/register',
                    json={'username': 'root_user', 'password': 'Console#123'})
        token = client.post('/api/v1/auth/login',
                            json={'username': 'root_user',
                                  'password': 'Console#123'}).get_json()['data']['token']
        data = client.get('/api/v1/admin/overview',
                          headers={'X-AUTH-TOKEN': token}).get_json()['data']
        assert data['modules']['auth'] is True
        assert data['modules']['rbac'] is True
        assert data['modules']['api_keys'] is True


# ---------------------------------------------------------------------------
# 死信列表与重放
# ---------------------------------------------------------------------------

class TestDeadLetters:
    def test_empty_list(self, admin_client, authed_headers):
        resp = admin_client.get('/api/v1/admin/dead-letters', headers=authed_headers)
        assert resp.status_code == 200
        assert resp.get_json()['data'] == {'backend': 'memory', 'items': []}

    def test_invalid_limit_422(self, admin_client, authed_headers):
        for bad in ('limit=0', 'limit=999', 'limit=abc'):
            resp = admin_client.get(f'/api/v1/admin/dead-letters?{bad}',
                                    headers=authed_headers)
            assert resp.status_code == 422, bad

    def test_list_items_passthrough(self, admin_client, authed_headers, monkeypatch):
        items = [{'id': 'd1', 'name': 'demo', 'args': [], 'kwargs': {},
                  'last_error': 'boom'}]
        fake = _FakeQueue(items=items)
        monkeypatch.setattr('flask_server.controller.admin_controller.get_task_queue',
                            lambda: fake)
        data = admin_client.get('/api/v1/admin/dead-letters',
                                headers=authed_headers).get_json()['data']
        assert data['items'] == items
        assert data['backend'] == 'memory'

    def test_unavailable_503(self, admin_client, authed_headers, monkeypatch):
        from flask_server.module import TaskQueueUnavailable
        fake = _FakeQueue(errors={'dead_letters': TaskQueueUnavailable('down')})
        monkeypatch.setattr('flask_server.controller.admin_controller.get_task_queue',
                            lambda: fake)
        resp = admin_client.get('/api/v1/admin/dead-letters', headers=authed_headers)
        assert resp.status_code == 503
        assert resp.get_json()['code'] == 5030


class TestReplay:
    def test_success_returns_task_id_and_audits(self, admin_client, authed_headers,
                                                 monkeypatch):
        audit = _AuditCapture()
        monkeypatch.setattr('flask_server.controller.admin_controller.AuditService', audit)
        fake = _FakeQueue(replay_result='task-new-1')
        monkeypatch.setattr('flask_server.controller.admin_controller.get_task_queue',
                            lambda: fake)
        resp = admin_client.post('/api/v1/admin/dead-letters/0/replay',
                                 headers=authed_headers)
        assert resp.status_code == 200
        assert resp.get_json()['data']['task_id'] == 'task-new-1'
        assert fake.replayed_indices == [0]
        assert len(audit.records) == 1
        action, kwargs = audit.records[0]
        assert action == 'task.replayed'
        assert kwargs['resource'] == 'task-new-1'
        assert kwargs['detail'] == {'dead_letter_index': 0}

    def test_index_out_of_range_404(self, admin_client, authed_headers, monkeypatch):
        from flask_server.module import TaskNotFound
        fake = _FakeQueue(errors={'replay': TaskNotFound('dead letter index 5')})
        monkeypatch.setattr('flask_server.controller.admin_controller.get_task_queue',
                            lambda: fake)
        resp = admin_client.post('/api/v1/admin/dead-letters/5/replay',
                                 headers=authed_headers)
        assert resp.status_code == 404

    def test_corrupt_payload_400(self, admin_client, authed_headers, monkeypatch):
        fake = _FakeQueue(errors={'replay': ValueError('dead letter has no task name')})
        monkeypatch.setattr('flask_server.controller.admin_controller.get_task_queue',
                            lambda: fake)
        resp = admin_client.post('/api/v1/admin/dead-letters/0/replay',
                                 headers=authed_headers)
        assert resp.status_code == 400

    def test_unavailable_503(self, admin_client, authed_headers, monkeypatch):
        from flask_server.module import TaskQueueUnavailable
        fake = _FakeQueue(errors={'replay': TaskQueueUnavailable('down')})
        monkeypatch.setattr('flask_server.controller.admin_controller.get_task_queue',
                            lambda: fake)
        resp = admin_client.post('/api/v1/admin/dead-letters/0/replay',
                                 headers=authed_headers)
        assert resp.status_code == 503
        assert resp.get_json()['code'] == 5030

    def test_requires_login(self, admin_client):
        assert admin_client.post('/api/v1/admin/dead-letters/0/replay').status_code == 401


# ---------------------------------------------------------------------------
# RBAC 授权（AUTH + RBAC 全开）
# ---------------------------------------------------------------------------

@pytest.fixture
def rbac_client():
    app = _make_app(admin_ui_enabled=True, auth_enabled=True, rbac_enabled=True)
    app.config['TESTING'] = True
    return app.test_client()


def _register_and_login(client, username):
    client.post('/api/v1/auth/register',
                json={'username': username, 'password': 'Console#123'})
    resp = client.post('/api/v1/auth/login',
                       json={'username': username, 'password': 'Console#123'})
    assert resp.status_code == 200
    return {'X-AUTH-TOKEN': resp.get_json()['data']['token']}


class TestRbacAuthorization:
    def test_first_user_bootstraps_admin_and_passes(self, rbac_client):
        """首个注册用户自动成为管理员（bootstrap）：admin:read 被 '*' 覆盖"""
        headers = _register_and_login(rbac_client, 'root_user')
        assert rbac_client.get('/api/v1/admin/overview',
                               headers=headers).status_code == 200
        data = rbac_client.get('/api/v1/auth/me', headers=headers).get_json()['data']
        assert data['roles'] == ['admin']
        assert data['permissions'] == ['*']

    def test_second_user_denied_403(self, rbac_client):
        """第二个用户拿到默认角色（无权限）：overview 403 + code 4005"""
        _register_and_login(rbac_client, 'root_user')
        headers = _register_and_login(rbac_client, 'normal_user')
        resp = rbac_client.get('/api/v1/admin/overview', headers=headers)
        assert resp.status_code == 403
        assert resp.get_json()['code'] == 4005

    def test_replay_denied_without_permission(self, rbac_client):
        _register_and_login(rbac_client, 'root_user')
        headers = _register_and_login(rbac_client, 'normal_user')
        resp = rbac_client.post('/api/v1/admin/dead-letters/0/replay', headers=headers)
        assert resp.status_code == 403

    def test_me_empty_roles_when_rbac_off(self, admin_client, authed_headers):
        data = admin_client.get('/api/v1/auth/me',
                                headers=authed_headers).get_json()['data']
        assert data['roles'] == []
        assert data['permissions'] == []


# ---------------------------------------------------------------------------
# 与业务 webui 的正交性
# ---------------------------------------------------------------------------

class TestWebuiOrthogonality:
    def test_webui_disabled_admin_still_works(self):
        """WEBAUI_ENABLED=false 不影响控制台：页面可用、业务 catch-all 消失"""
        app = _make_app(admin_ui_enabled=True, webui_enabled=False)
        client = app.test_client()
        assert client.get('/ops-console/', follow_redirects=True).status_code == 200
        assert client.get('/').status_code == 404
        assert '/<path:filename>' not in _rules(app)

    def test_both_enabled_coexist(self):
        """同开：'/' 回业务首页、/ops-console 回控制台；业务 SPA 路由不被控制台吞掉"""
        app = _make_app(admin_ui_enabled=True)   # webui 默认开
        client = app.test_client()
        webui_html = client.get('/').get_data(as_text=True)
        console_html = client.get('/ops-console', follow_redirects=True).get_data(as_text=True)
        assert 'PyFlask 管理控制台' in console_html
        assert 'PyFlask 管理控制台' not in webui_html
        # 业务侧未知路径仍回退业务 index.html（控制台不截胡）
        resp = client.get('/some-business-route')
        assert resp.status_code == 200
        assert 'PyFlask 管理控制台' not in resp.get_data(as_text=True)


# ---------------------------------------------------------------------------
# 启动告警（factory 装配期）
# ---------------------------------------------------------------------------

@pytest.fixture
def _capture_warns(monkeypatch):
    """捕获 factory 装配期的 Logger.warn 调用"""
    import flask_server.factory as factory_module
    warnings = []
    monkeypatch.setattr(factory_module.Logger, 'warn',
                        lambda txt, exc_info=False: warnings.append(txt))
    return warnings


class TestStartupWarnings:
    def test_warns_when_auth_disabled(self, _capture_warns):
        """AUTH 关闭时启用控制台：提示数据面仅靠 require_perm 保护 + 注册接口开放"""
        _make_app(admin_ui_enabled=True)
        assert any('ADMIN_UI_ENABLED' in w and 'AUTH_ENABLED=false' in w
                   for w in _capture_warns)

    def test_no_warning_when_auth_on(self, _capture_warns):
        _make_app(admin_ui_enabled=True, auth_enabled=True, rbac_enabled=True)
        assert not any('ADMIN_UI_ENABLED' in w for w in _capture_warns)

    def test_warns_when_auth_apis_disabled(self, _capture_warns):
        """AUTH_APIS_ENABLED=false 时控制台无法登录：给出明确告警"""
        _make_app(admin_ui_enabled=True, auth_enabled=True,
                  rbac_enabled=True, auth_apis_enabled=False)
        assert any('登录接口未注册' in w for w in _capture_warns)
