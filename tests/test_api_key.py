"""API Key 认证测试：校验/存储 → 服务层 → 装配 → 拦截器/装饰器/HTTP 集成 → MQTT 对接"""

import threading
from datetime import datetime, timedelta

import pytest

from flask_server import config
from flask_server.component.audit import AuditService
from flask_server.component.api_key import (
    ApiKeyService, MemoryApiKeyStore, _API_KEY_STORE_EXT_KEY, _hash_key,
    _validate_name, mqtt_authenticator, require_api_key, _reset_process_store,
)
from flask_server.component.rbac import require_perm, require_roles
from flask_server.config import Config
from flask_server.factory import create_app
from flask_server.factory import json_response
from flask_server.util import GraceResult


@pytest.fixture(autouse=True)
def _isolate_api_key():
    """重置进程默认 store；审计默认关闭（避免 log 噪声，单测按需开启）"""
    _reset_process_store()
    saved_audit = config.audit_enabled
    config.audit_enabled = False
    yield
    _reset_process_store()
    config.audit_enabled = saved_audit


@pytest.fixture
def apikey_app():
    """AUTH+API_KEYS 开启的隔离 app（内存存储），带受保护测试路由。

    返回 app 本身：Key 必须**在 app 上下文内**创建才会落到该 app 的 store
    （app 上下文外创建会落进程默认 store——存储隔离的正确行为，见
    _create_key_in_app）。
    """
    app = create_app(framework_config=Config({
        'auth_enabled': True, 'api_keys_enabled': True, 'auth_store': 'memory',
    }))

    # /test/key-only 不在拦截器的 /api/ 前缀内——验证 @require_api_key
    # **不依赖拦截器**的独立校验路径；perm/role 两个路由挂在 /api/ 下，
    # 走真实的"拦截器识别 X-API-KEY → 装饰器查身份"集成链路。
    @app.route('/test/key-only')
    @require_api_key('report:read')
    @json_response
    def _key_only():
        return GraceResult.ok()

    @app.route('/api/v1/test/perm-protected')
    @require_perm('report:read')
    @json_response
    def _perm_protected():
        return GraceResult.ok()

    @app.route('/api/v1/test/role-protected')
    @require_roles('admin')
    @json_response
    def _role_protected():
        return GraceResult.ok()

    return app


@pytest.fixture
def rbac_app():
    """AUTH+API_KEYS+RBAC 全开的 app（验证 require_perm 对 Key scopes 的强制检查）"""
    app = create_app(framework_config=Config({
        'auth_enabled': True, 'api_keys_enabled': True, 'rbac_enabled': True,
        'auth_store': 'memory',
    }))

    @app.route('/api/v1/test/perm-protected')
    @require_perm('report:read')
    @json_response
    def _perm_protected():
        return GraceResult.ok()

    return app


def _create_key_in_app(app, scopes=('report:read',), name='k1', **kw):
    """在 app 上下文内创建 Key（落该 app 的 store，拦截器/装饰器可见）"""
    with app.app_context():
        return ApiKeyService.create(name, scopes=list(scopes), **kw)


def _register_and_login(client, username, password='secret123'):
    client.post('/api/v1/auth/register', json={'username': username, 'password': password})
    resp = client.post('/api/v1/auth/login', json={'username': username, 'password': password})
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()['data']['token']


def _make_key(scopes=('report:read',), name='k1', **kw):
    record, plaintext = ApiKeyService.create(name, scopes=list(scopes), **kw)
    return record, plaintext


# ------------------------- 纯函数 -------------------------

def test_validate_name_rules():
    assert _validate_name(' device-1 ') == 'device-1'
    for bad in ('', '   ', 'a b', 'x' * 65, None):
        with pytest.raises(ValueError):
            _validate_name(bad)


def test_hash_key_deterministic():
    h1, h2 = _hash_key('fsk_abc'), _hash_key('fsk_abc')
    assert h1 == h2 and len(h1) == 64
    assert _hash_key('fsk_a') != _hash_key('fsk_b')


# ------------------------- MemoryApiKeyStore -------------------------

def test_memory_store_lifecycle():
    store = MemoryApiKeyStore()
    rec = store.create('k1', _hash_key('fsk_1'), ['a:read'], 'admin', None)
    assert rec.id == 1 and rec.name == 'k1'
    with pytest.raises(ValueError, match='已存在'):
        store.create('k1', _hash_key('fsk_2'), [], None, None)
    assert store.get_by_hash(_hash_key('fsk_1')).name == 'k1'
    assert store.get_by_hash(_hash_key('fsk_9')) is None
    assert store.revoke(rec.id) is True
    assert store.revoke(rec.id) is False        # 幂等
    assert store.revoke(999) is False
    assert store.get_by_id(rec.id).revoked is True
    assert len(store.list_all()) == 1


# ------------------------- ApiKeyService -------------------------

def test_create_verify_revoke_flow():
    rec, plain = _make_key(scopes=('report:read', 'user:*'), name='dev-1')
    assert plain.startswith('fsk_') and len(plain) == 36   # 前缀 4 + secrets_token(32)
    assert rec.scopes == ['report:read', 'user:*']
    got = ApiKeyService.verify(plain)
    assert got is not None and got.name == 'dev-1'
    # 无效/未知/无前缀一律 None（不区分原因，避免泄露 Key 是否曾存在）
    assert ApiKeyService.verify('fsk_wrong') is None
    assert ApiKeyService.verify('other_prefix_token') is None
    assert ApiKeyService.verify('') is None
    assert ApiKeyService.verify(None) is None
    # 撤销后立即失效
    assert ApiKeyService.revoke(rec.id) is True
    assert ApiKeyService.verify(plain) is None


def test_create_validation_errors():
    with pytest.raises(ValueError, match='名称'):
        ApiKeyService.create('bad name')
    with pytest.raises(ValueError):
        ApiKeyService.create('k', scopes=['has space'])       # scope 语法（复用 RBAC 校验）
    with pytest.raises(ValueError, match='expires_days'):
        ApiKeyService.create('k', expires_days=0)
    with pytest.raises(ValueError, match='expires_days'):
        ApiKeyService.create('k', expires_days=99999)
    with pytest.raises(ValueError, match='已存在'):
        _make_key(name='dup')
        _make_key(name='dup')


def test_expires_at_roundtrip():
    rec, plain = _make_key(name='short-lived', expires_days=1)
    assert rec.expires_at is not None
    assert rec.expires_at > datetime.now()
    assert rec.expires_at <= datetime.now() + timedelta(days=1, minutes=1)
    assert ApiKeyService.verify(plain) is not None


def test_has_permission_wildcards():
    rec, _ = _make_key(scopes=('user:*',))
    assert ApiKeyService.has_permission(rec, 'user:read') is True
    assert ApiKeyService.has_permission(rec, 'user:delete') is True
    assert ApiKeyService.has_permission(rec, 'post:read') is False
    star, _ = _make_key(scopes=('*',), name='star')
    assert ApiKeyService.has_permission(star, 'anything:goes') is True
    # 非法权限串：防御性 False
    assert ApiKeyService.has_permission(rec, 'bad permission') is False


def test_concurrent_create_single_winner():
    """同名并发创建：唯一约束语义下至多一个成功（内存 store 持锁）"""
    results = []
    lock = threading.Lock()
    barrier = threading.Barrier(4)

    def _create():
        barrier.wait()
        try:
            rec, _plain = ApiKeyService.create('race-key')
            with lock:
                results.append(('ok', rec.id))
        except ValueError:
            with lock:
                results.append(('dup', None))

    threads = [threading.Thread(target=_create) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(1 for kind, _ in results if kind == 'ok') == 1


# ------------------------- 装配（init_api_key） -------------------------

def test_init_disabled_no_store():
    app = create_app(framework_config=Config({'auth_enabled': True}))
    assert _API_KEY_STORE_EXT_KEY not in app.extensions


def test_init_mqtt_auth_requires_api_keys():
    with pytest.raises(RuntimeError, match='API_KEYS_ENABLED'):
        create_app(framework_config=Config({
            'auth_enabled': True, 'api_keys_enabled': False, 'mqtt_auth': 'api_key',
        }))


def test_init_invalid_mqtt_auth_value():
    with pytest.raises(RuntimeError, match='MQTT_AUTH'):
        create_app(framework_config=Config({
            'auth_enabled': True, 'api_keys_enabled': True, 'mqtt_auth': 'bogus',
        }))


# ------------------------- 装饰器（不依赖拦截器） -------------------------

def test_require_api_key_direct(apikey_app):
    _rec, plain = _create_key_in_app(apikey_app)
    apikey_app = apikey_app.test_client()
    # 无头 → 401
    assert apikey_app.get('/test/key-only').status_code == 401
    # 有效 Key → 200
    resp = apikey_app.get('/test/key-only', headers={'X-API-KEY': plain})
    assert resp.status_code == 200
    # 无效 Key → 401
    assert apikey_app.get('/test/key-only',
                          headers={'X-API-KEY': 'fsk_invalid'}).status_code == 401


def test_require_api_key_disabled_503():
    app = create_app(framework_config=Config({
        'auth_enabled': True, 'api_keys_enabled': False,
    }))

    @app.route('/test/need-key')
    @require_api_key('anything')
    @json_response
    def _need_key():
        return GraceResult.ok()

    c = app.test_client()
    # 功能未开启：503 + 明确原因（而非静默 401）
    resp = c.get('/test/need-key')
    assert resp.status_code == 503


# ------------------------- 拦截器 + require_perm/require_roles 集成 -------------------------

def test_interceptor_api_key_auth(apikey_app):
    """RBAC 关闭：require_perm 退化为"仅登录校验"——有效 Key 即放行（统一语义）。

    scopes 强制检查在 RBAC 开启时生效，见 test_require_perm_scope_check_with_rbac；
    需要"始终按 scopes 强制"的机器接口用 @require_api_key（不依赖 RBAC）。
    """
    _rec, plain = _create_key_in_app(apikey_app, scopes=('report:read',))
    c = apikey_app.test_client()
    # X-API-KEY 通过拦截器（auth_via 标记）→ require_perm 退化分支放行
    resp = c.get('/api/v1/test/perm-protected', headers={'X-API-KEY': plain})
    assert resp.status_code == 200


def test_require_perm_scope_check_with_rbac(rbac_app):
    """RBAC 开启：require_perm 对 API Key 身份按 scopes 强制检查"""
    c = rbac_app.test_client()
    _rec, plain = _create_key_in_app(rbac_app, scopes=('report:read',))
    assert c.get('/api/v1/test/perm-protected',
                 headers={'X-API-KEY': plain}).status_code == 200
    # scope 不覆盖 → 403 code 4005 + 审计
    _rec2, plain2 = _create_key_in_app(rbac_app, scopes=('post:write',), name='k2')
    resp = c.get('/api/v1/test/perm-protected', headers={'X-API-KEY': plain2})
    assert resp.status_code == 403
    assert resp.get_json()['code'] == 4005


def test_require_roles_rejects_api_key(apikey_app):
    _rec, plain = _create_key_in_app(apikey_app)
    c = apikey_app.test_client()
    # API Key 持 scopes 而非角色 → require_roles 403
    resp = c.get('/api/v1/test/role-protected', headers={'X-API-KEY': plain})
    assert resp.status_code == 403
    assert resp.get_json()['code'] == 4005


def test_invalid_key_falls_back_to_token(apikey_app):
    """无效 X-API-KEY + 有效 Token 并存：不误伤（回退 Token 校验）"""
    c = apikey_app.test_client()
    token = _register_and_login(c, 'fallback-user')
    resp = c.get('/api/v1/test/perm-protected',
                 headers={'X-API-KEY': 'fsk_stale', 'X-AUTH-TOKEN': token})
    # 用户身份无 RBAC（rbac 关闭 → 退化登录校验）→ 200
    assert resp.status_code == 200


# ------------------------- 管理接口 -------------------------

def test_api_key_management_endpoints(apikey_app):
    c = apikey_app.test_client()
    token = _register_and_login(c, 'manager')
    hdr = {'X-AUTH-TOKEN': token}

    # 创建：明文仅本次返回
    resp = c.post('/api/v1/api-keys', headers=hdr,
                  json={'name': 'device-1', 'scopes': ['report:read']})
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()['data']
    assert data['key'].startswith('fsk_') and data['name'] == 'device-1'
    key_id = data['key_id']

    # 列表：无明文、含完整状态
    resp = c.get('/api/v1/api-keys', headers=hdr)
    items = resp.get_json()['data']['items']
    assert len(items) == 1 and items[0]['key_id'] == key_id
    assert 'key' not in items[0] and items[0]['revoked'] is False

    # 列表里的 Key 可用于认证
    assert c.get('/test/key-only',
                 headers={'X-API-KEY': data['key']}).status_code == 200

    # 非法入参 → 400
    assert c.post('/api/v1/api-keys', headers=hdr,
                  json={'name': 'dup'}).status_code == 200     # 第一个 dup 成功
    resp = c.post('/api/v1/api-keys', headers=hdr,
                  json={'name': 'dup'})
    assert resp.status_code == 400 and '已存在' in resp.get_json()['data']

    # 撤销 → 立即失效；重复撤销 → 400
    assert c.delete(f'/api/v1/api-keys/{key_id}', headers=hdr).status_code == 200
    assert ApiKeyService.verify(data['key']) is None
    assert c.delete(f'/api/v1/api-keys/{key_id}', headers=hdr).status_code == 400


def test_api_key_management_requires_auth(apikey_app):
    c = apikey_app.test_client()
    # 未登录 → 401（拦截器）
    assert c.get('/api/v1/api-keys').status_code == 401
    assert c.post('/api/v1/api-keys', json={'name': 'x'}).status_code == 401


# ------------------------- 审计联动 -------------------------

def test_audit_records_key_lifecycle(apikey_app, monkeypatch):
    calls = []
    monkeypatch.setattr(AuditService, 'record', lambda *a, **k: calls.append((a, k)))
    rec, _plain = _create_key_in_app(apikey_app, name='audited-key')
    # revoke 同样在 app 上下文内执行（否则查进程默认 store，找不到该 Key）
    with apikey_app.app_context():
        ApiKeyService.revoke(rec.id)
    # calls 元素为 (args, kwargs)：action 是 args[0]
    actions = [a[0][0] for a in calls]
    assert 'apikey.created' in actions and 'apikey.revoked' in actions
    # 无效 Key 校验也记审计（探测可见）
    apikey_app.test_client().get('/test/key-only', headers={'X-API-KEY': 'fsk_probe'})
    assert any(a[0][0] == 'apikey.verify' for a in calls)


# ------------------------- MQTT 认证对接 -------------------------

def test_mqtt_authenticator_accepts_valid_key():
    _rec, plain = _make_key(name='mqtt-dev')
    assert mqtt_authenticator('client-1', 'dev-user', plain) is True


def test_mqtt_authenticator_rejects_invalid():
    assert mqtt_authenticator('client-1', 'dev-user', 'wrong-password') is False
    assert mqtt_authenticator('client-1', None, None) is False


def test_mqtt_authenticator_fail_closed_on_error(monkeypatch):
    """存储异常 → 拒绝（fail-closed，与 mqtt_server 既有认证语义一致）"""
    def _boom(_plain):
        raise RuntimeError('store down')

    monkeypatch.setattr(ApiKeyService, 'verify', staticmethod(_boom))
    assert mqtt_authenticator('client-1', 'u', 'fsk_x') is False


def test_revoked_key_rejected_by_mqtt():
    rec, plain = _make_key(name='mqtt-revoked')
    assert mqtt_authenticator('c', None, plain) is True
    ApiKeyService.revoke(rec.id)
    assert mqtt_authenticator('c', None, plain) is False
