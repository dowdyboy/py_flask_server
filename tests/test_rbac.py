"""RBAC 权限系统测试：校验/匹配 → 存储层 → 服务层 → 装配 → 装饰器/HTTP 集成"""


import pytest

from flask_server import config
from flask_server.component.audit import AuditService
from flask_server.component.rbac import (
    MemoryRBACStore, RBACService, _permission_matches, _validate_permission,
    _validate_role_name, require_perm, require_roles,
    _RBAC_STORE_EXT_KEY, _reset_process_store,
)
from flask_server.config import Config
from flask_server.factory import create_app
from flask_server.util import GraceResult
from flask_server.factory import json_response


@pytest.fixture(autouse=True)
def _isolate_rbac():
    """重置进程默认 RBAC store；审计默认关闭（避免 log 噪声，单测按需开启）"""
    _reset_process_store()
    saved_audit = config.audit_enabled
    config.audit_enabled = False
    yield
    _reset_process_store()
    config.audit_enabled = saved_audit


@pytest.fixture
def rbac_app():
    """AUTH+RBAC 开启的隔离 app（内存存储），带受保护测试路由"""
    app = create_app(framework_config=Config({
        'auth_enabled': True, 'rbac_enabled': True, 'auth_store': 'memory',
    }))

    @app.route('/test/admin')
    @require_perm('rbac:manage')
    @json_response
    def _admin():
        return GraceResult.ok()

    @app.route('/test/role-admin')
    @require_roles('admin')
    @json_response
    def _role_admin():
        return GraceResult.ok()

    return app.test_client()


def _register_and_login(client, username, password='secret123'):
    client.post('/api/v1/auth/register', json={'username': username, 'password': password})
    resp = client.post('/api/v1/auth/login', json={'username': username, 'password': password})
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()['data']['token']


# ------------------------- 校验与匹配（纯函数） -------------------------


def test_validate_permission_accepts_valid():
    assert _validate_permission('user:read') == 'user:read'
    assert _validate_permission('*') == '*'          # 整段通配
    assert _validate_permission('user:*') == 'user:*'  # 前缀通配
    assert _validate_permission(' user:write ') == 'user:write'  # 去空白


def test_validate_permission_rejects_invalid():
    with pytest.raises(ValueError):
        _validate_permission('')
    with pytest.raises(ValueError):
        _validate_permission('   ')
    with pytest.raises(ValueError):
        _validate_permission('user read')       # 含空白
    with pytest.raises(ValueError):
        _validate_permission('user:x:y:z:too*long*pattern:*:x:y:z:too*long*pattern:*:xx')
    with pytest.raises(ValueError):
        _validate_permission('use*r:x')          # 非法通配位置
    with pytest.raises(ValueError):
        _validate_permission(None)


def test_validate_role_name():
    assert _validate_role_name(' editor ') == 'editor'
    with pytest.raises(ValueError):
        _validate_role_name('')
    with pytest.raises(ValueError):
        _validate_role_name('a b')
    with pytest.raises(ValueError):
        _validate_role_name('x' * 65)


@pytest.mark.parametrize('granted,required,expected', [
    ('user:read', 'user:read', True),      # 精确匹配
    ('user:read', 'user:write', False),
    ('*', 'anything:at:all', True),        # 超管通配
    ('user:*', 'user:read', True),         # 前缀通配
    ('user:*', 'post:read', False),
    ('user:*', 'user', False),             # 前缀通配不匹配无 action 的裸资源
    ('user:read', '*', False),             # 通配只在"授予"侧有意义
])
def test_permission_matches(granted, required, expected):
    assert _permission_matches(granted, required) is expected


# ------------------------- MemoryRBACStore -------------------------


def test_memory_store_role_lifecycle():
    store = MemoryRBACStore()
    assert store.get_permissions('admin') is None
    assert store.ensure_role('admin', ['*'], True) is True
    # 幂等：已存在不覆盖
    assert store.ensure_role('admin', ['post:read'], True) is False
    assert store.get_permissions('admin') == ['*']
    store.save_role('editor', ['post:write'])
    assert sorted(store.list_roles()) == ['admin', 'editor']
    assert store.list_roles()['editor'] == {'permissions': ['post:write'], 'is_builtin': False}


def test_memory_store_assignments():
    store = MemoryRBACStore()
    store.ensure_role('admin', ['*'])
    assert store.assign('u1', 'nope') is False       # 角色不存在
    assert store.assign('u1', 'admin') is True
    assert store.assign('u1', 'admin') is True       # 幂等
    assert store.roles_of('u1') == ['admin']
    assert store.assignment_count() == 1
    assert store.unassign('u1', 'admin') is True
    assert store.unassign('u1', 'admin') is False    # 关联不存在
    assert store.roles_of('u1') == []


def test_memory_store_delete_role_cascades():
    store = MemoryRBACStore()
    store.ensure_role('tmp', [])
    store.assign('u1', 'tmp')
    assert store.delete_role('tmp') is True
    assert store.roles_of('u1') == []               # 关联被级联清理
    assert store.delete_role('tmp') is False        # 已不存在


# ------------------------- RBACService（进程默认 memory store） -------------------------


def test_register_role_and_permissions():
    created, err = RBACService.register_role('editor', ['post:write', 'post:read'])
    assert created is True and err is None
    # 更新已有角色：不新建
    created, err = RBACService.register_role('editor', ['post:write'])
    assert created is False and err is None
    assert RBACService.list_roles()['editor']['permissions'] == ['post:write']


def test_register_role_rejects_invalid_and_builtin():
    _, err = RBACService.register_role('', ['x'])
    assert err is not None
    _, err = RBACService.register_role('bad role', ['x'])
    assert err is not None
    # 内置角色保护：init 后 admin 不可覆盖
    store = RBACService._get_store()
    store.ensure_role('admin', ['*'], True)
    _, err = RBACService.register_role('admin', ['post:read'])
    assert err is not None and '内置' in err
    ok, err = RBACService.delete_role('admin')
    assert ok is False and '内置' in err


def test_delete_custom_role():
    RBACService.register_role('tmp', [])
    ok, err = RBACService.delete_role('tmp')
    assert ok is True and err is None
    ok, err = RBACService.delete_role('tmp')
    assert ok is False and '不存在' in err


def test_assign_replace_and_permissions():
    RBACService.register_role('editor', ['post:write'])
    RBACService.register_role('reviewer', ['post:review'])
    uid = 'u1'
    RBACService.assign_role(uid, 'editor')
    assert RBACService.roles_of(uid) == ['editor']
    assert RBACService.permissions_of(uid) == {'post:write'}
    # 多角色权限取并集
    RBACService.assign_role(uid, 'reviewer')
    assert RBACService.permissions_of(uid) == {'post:write', 'post:review'}
    with pytest.raises(ValueError):
        RBACService.assign_role(uid, 'ghost')
    # 整体替换
    RBACService.replace_roles(uid, ['reviewer'])
    assert RBACService.roles_of(uid) == ['reviewer']
    with pytest.raises(ValueError):
        RBACService.replace_roles(uid, ['ghost'])
    # 清空
    RBACService.replace_roles(uid, [])
    assert RBACService.roles_of(uid) == []


def test_has_permission_wildcards():
    RBACService.register_role('super', ['*'])
    RBACService.register_role('editor', ['post:*'])
    RBACService.assign_role('u1', 'super')
    assert RBACService.has_permission('u1', 'anything:goes') is True
    RBACService.replace_roles('u2', ['editor'])
    assert RBACService.has_permission('u2', 'post:write') is True
    assert RBACService.has_permission('u2', 'user:delete') is False
    # 非法权限串：防御性 False 而不是抛异常
    assert RBACService.has_permission('u2', 'bad permission') is False


def test_assign_default_role_recreates_missing():
    # bootstrap：零角色分配的第一个用户 → admin（而不是默认角色）
    config.rbac_enabled = True
    config.rbac_default_role = 'user'
    store = RBACService._get_store()
    RBACService.assign_default_role('u1')
    assert store.roles_of('u1') == ['admin']
    # 已有角色分配后：后续用户走默认角色（缺失时重建为空权限）
    RBACService.assign_default_role('u2')
    assert store.roles_of('u2') == ['user']
    assert store.get_permissions('user') == []


def test_concurrent_bootstrap_yields_single_admin():
    """零分配窗口下的并发注册：原子判定只允许一个用户成为 admin。

    回归：旧实现"assignment_count()==0 → assign"两步分离，8 个并发线程可能
    同时看到零分配、全部成为 admin。memory 存储在 bootstrap_assign 内持锁
    完成"判定→授予"，结果必须恰好一个 admin、其余默认角色。
    """
    import threading

    config.rbac_enabled = True
    config.rbac_default_role = 'user'
    config.rbac_admin_role = 'admin'
    store = RBACService._get_store()
    results = []
    results_lock = threading.Lock()
    barrier = threading.Barrier(8)

    def _register(uid):
        barrier.wait()          # 最大化并发窗口：8 线程同时进入
        role, _bootstrap = store.bootstrap_assign(uid, 'user', 'admin')
        with results_lock:
            results.append(role)

    threads = [threading.Thread(target=_register, args=(f'u{i}',)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count('admin') == 1, f'并发 bootstrap 产生了多个 admin: {results}'
    assert results.count('user') == 7


# ------------------------- 装配（init_rbac） -------------------------


def test_init_rbac_requires_auth_enabled():
    from flask_server.factory import create_app as _ca
    with pytest.raises(RuntimeError, match='AUTH_ENABLED'):
        _ca(framework_config=Config({'rbac_enabled': True, 'auth_enabled': False}))


def test_init_rbac_creates_builtin_roles():
    app = create_app(framework_config=Config({
        'auth_enabled': True, 'rbac_enabled': True, 'auth_store': 'memory',
        'rbac_default_role': 'user', 'rbac_admin_role': 'admin',
    }))
    with app.app_context():
        store = app.extensions[_RBAC_STORE_EXT_KEY]
        roles = store.list_roles()
        assert roles['admin'] == {'permissions': ['*'], 'is_builtin': True}
        assert roles['user'] == {'permissions': [], 'is_builtin': True}


def test_init_rbac_rbac_disabled_no_store():
    app = create_app(framework_config=Config({'auth_enabled': True}))
    assert _RBAC_STORE_EXT_KEY not in app.extensions


def test_init_rbac_rejects_same_default_and_admin_role():
    """RBAC_DEFAULT_ROLE == RBAC_ADMIN_ROLE → 启动失败。

    同名时内置角色只建一份（admin 的 '*' 权限），之后每个新用户注册都直接
    拿到超管权限——配置错误必须在启动期拦下而不是静默放行。
    """
    from flask_server.factory import create_app as _ca
    with pytest.raises(RuntimeError, match='RBAC_DEFAULT_ROLE'):
        _ca(framework_config=Config({
            'auth_enabled': True, 'rbac_enabled': True,
            'rbac_default_role': 'admin', 'rbac_admin_role': 'admin',
        }))


# ------------------------- 注册引导（bootstrap） -------------------------


def test_first_user_becomes_admin_then_default_role(rbac_app):
    # 第一个注册用户：零角色分配 → bootstrap 为 admin
    _register_and_login(rbac_app, 'first')
    # 第二个用户：默认角色
    _register_and_login(rbac_app, 'second')
    # 通过受保护端点验证角色差异：admin 通过 rbac:manage，second 403
    tok_first = rbac_app.post('/api/v1/auth/login',
                              json={'username': 'first', 'password': 'secret123'}
                              ).get_json()['data']['token']
    tok_second = rbac_app.post('/api/v1/auth/login',
                               json={'username': 'second', 'password': 'secret123'}
                               ).get_json()['data']['token']
    assert rbac_app.get('/test/admin', headers={'X-AUTH-TOKEN': tok_first}).status_code == 200
    resp = rbac_app.get('/test/admin', headers={'X-AUTH-TOKEN': tok_second})
    assert resp.status_code == 403
    assert resp.get_json()['code'] == 4005


# ------------------------- 装饰器 HTTP 集成 -------------------------


def test_require_perm_unauthenticated(rbac_app):
    resp = rbac_app.get('/test/admin')
    assert resp.status_code == 401
    assert resp.get_json()['code'] == 4002


def test_require_roles_semantics(rbac_app):
    _register_and_login(rbac_app, 'ra1')      # bootstrap → admin
    tok = rbac_app.post('/api/v1/auth/login',
                        json={'username': 'ra1', 'password': 'secret123'}
                        ).get_json()['data']['token']
    assert rbac_app.get('/test/role-admin', headers={'X-AUTH-TOKEN': tok}).status_code == 200


def test_rbac_disabled_degrades_to_login_only():
    # RBAC 关闭：require_perm 退化为仅校验登录（有 token 即放行）
    app = create_app(framework_config=Config({'auth_enabled': True, 'rbac_enabled': False}))

    @app.route('/test/lenient')
    @require_perm('anything:required')
    @json_response
    def _lenient():
        return GraceResult.ok()

    c = app.test_client()
    assert c.get('/test/lenient').status_code == 401        # 仍未登录
    _register_and_login(c, 'lens')
    tok = c.post('/api/v1/auth/login', json={'username': 'lens',
                                          'password': 'secret123'}).get_json()['data']['token']
    assert c.get('/test/lenient', headers={'X-AUTH-TOKEN': tok}).status_code == 200


# ------------------------- RBAC 管理接口 -------------------------


def test_rbac_api_endpoints(rbac_app):
    _register_and_login(rbac_app, 'boss')     # bootstrap admin
    tok = rbac_app.post('/api/v1/auth/login', json={'username': 'boss',
                                                     'password': 'secret123'}
                        ).get_json()['data']['token']
    hdr = {'X-AUTH-TOKEN': tok}

    # 角色列表（内置两个）
    resp = rbac_app.get('/api/v1/rbac/roles', headers=hdr)
    assert resp.status_code == 200
    assert set(resp.get_json()['data']) == {'admin', 'user'}

    # 创建自定义角色
    resp = rbac_app.post('/api/v1/rbac/roles', headers=hdr,
                         json={'name': 'editor', 'permissions': ['post:write']})
    assert resp.status_code == 200 and resp.get_json()['data']['created'] is True

    # 非法权限 → 400
    resp = rbac_app.post('/api/v1/rbac/roles', headers=hdr,
                         json={'name': 'bad', 'permissions': ['has space']})
    assert resp.status_code == 400

    # 用户角色查询/替换
    _register_and_login(rbac_app, 'worker')
    # worker 的 uid 通过注册接口拿（me 返回的是 token 持有者 boss）
    reg = rbac_app.post('/api/v1/auth/register',
                        json={'username': 'worker2', 'password': 'secret123'})
    uid = reg.get_json()['data']['uid']
    resp = rbac_app.put(f'/api/v1/rbac/users/{uid}/roles', headers=hdr,
                        json={'roles': ['editor', 'user']})
    assert resp.status_code == 200
    assert resp.get_json()['data']['roles'] == ['editor', 'user']
    resp = rbac_app.get(f'/api/v1/rbac/users/{uid}/permissions', headers=hdr)
    assert 'post:write' in resp.get_json()['data']['permissions']

    # 删除自定义角色
    resp = rbac_app.delete('/api/v1/rbac/roles/editor', headers=hdr)
    assert resp.status_code == 200
    resp = rbac_app.delete('/api/v1/rbac/roles/editor', headers=hdr)
    assert resp.status_code == 400     # 已不存在


def test_rbac_api_requires_permission(rbac_app):
    _register_and_login(rbac_app, 'plain')   # bootstrap → 第一个用户是 admin；
    # 再注册一个普通用户（默认角色，无 rbac:manage）
    _register_and_login(rbac_app, 'plain2')
    tok = rbac_app.post('/api/v1/auth/login', json={'username': 'plain2',
                                                     'password': 'secret123'}
                        ).get_json()['data']['token']
    resp = rbac_app.get('/api/v1/rbac/roles', headers={'X-AUTH-TOKEN': tok})
    assert resp.status_code == 403
    assert resp.get_json()['code'] == 4005


def test_rbac_api_rejects_unknown_uid(rbac_app):
    """用户维度的端点先校验 uid 存在：不存在的用户 → 400（防悬挂关联）"""
    _register_and_login(rbac_app, 'boss3')   # bootstrap admin
    tok = rbac_app.post('/api/v1/auth/login',
                        json={'username': 'boss3', 'password': 'secret123'}
                        ).get_json()['data']['token']
    hdr = {'X-AUTH-TOKEN': tok}

    # GET/PUT 角色端点：ghost uid → 400 code 1001
    resp = rbac_app.get('/api/v1/rbac/users/ghost-uid/roles', headers=hdr)
    assert resp.status_code == 400, resp.get_json()
    assert resp.get_json()['code'] == 1001
    resp = rbac_app.put('/api/v1/rbac/users/ghost-uid/roles',
                        headers=hdr, json={'roles': []})
    assert resp.status_code == 400, resp.get_json()
    assert resp.get_json()['code'] == 1001

    resp = rbac_app.get('/api/v1/rbac/users/ghost-uid/permissions', headers=hdr)
    assert resp.status_code == 400, resp.get_json()
    assert resp.get_json()['code'] == 1001


# ------------------------- 审计联动 -------------------------


def test_authz_denied_recorded_in_audit(rbac_app, monkeypatch):
    calls = []
    monkeypatch.setattr(AuditService, 'record', lambda *a, **k: calls.append((a, k)))
    _register_and_login(rbac_app, 'ad1')
    _register_and_login(rbac_app, 'ad2')
    tok = rbac_app.post('/api/v1/auth/login', json={'username': 'ad2',
                                                     'password': 'secret123'}
                        ).get_json()['data']['token']
    rbac_app.get('/test/admin', headers={'X-AUTH-TOKEN': tok})   # 403
    actions = [a[0][0] for a in calls]
    assert 'authz.check' in actions
    # 注意：calls 元素为 (args, kwargs)；解包后 a 已是 args 元组，action 是 a[0]
    denied = [k for a, k in calls if a[0] == 'authz.check']
    assert denied and denied[0].get('result') == 'denied'


def test_register_records_audit(rbac_app, monkeypatch):
    calls = []
    monkeypatch.setattr(AuditService, 'record', lambda *a, **k: calls.append((a, k)))
    _register_and_login(rbac_app, 'au1')
    actions = [a[0][0] for a in calls]
    assert 'auth.register' in actions
    assert 'rbac.role_assigned' in actions      # bootstrap admin
