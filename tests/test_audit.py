"""持久化审计日志测试：日志降级后端 / 数据库后端 / 查询 / 保留清理 / HTTP 端点"""

import logging
from datetime import datetime, timedelta

import pytest

from flask_server import config
from flask_server.component.audit import (
    AuditService, RESULT_FAILURE, _reset_purge_state,
)
from flask_server.config import Config
from flask_server.factory import create_app


@pytest.fixture(autouse=True)
def _isolate_purge_state():
    """惰性清理的节流时间戳跨用例隔离"""
    _reset_purge_state()
    yield
    _reset_purge_state()


@pytest.fixture
def audit_logs():
    """捕获 'flask_server' logger 的日志（默认 logger 即该名字；app 级 logger
    propagate=True 也汇聚到这里）"""
    logger = logging.getLogger('flask_server')
    records = []

    class _Capture(logging.Handler):
        def emit(self, record):
            records.append((record.levelno, record.getMessage()))

    handler = _Capture()
    logger.addHandler(handler)
    yield records
    logger.removeHandler(handler)


@pytest.fixture
def audit_db_env(tmp_path, monkeypatch):
    """数据库审计环境：sqlite 文件库 + init_SQLAlchemy + audit_log 建表"""
    from importlib import import_module

    from flask import Flask

    sa_module = import_module('flask_server.module.sqlalchemy')
    monkeypatch.setattr(sa_module, 'db', None)
    monkeypatch.setattr(config, 'sqlalchemy_uri', f'sqlite:///{tmp_path / "audit.db"}')
    monkeypatch.setattr(config, 'db_reflect_on_start', False)
    app = Flask(__name__)
    sa_module.init_SQLAlchemy(app)
    db = sa_module.sqlalchemy()
    try:
        with app.app_context():
            # load_po 惰性重绑占位 AuditPO 后建表
            sa_module.load_po('flask_server.model.po.audit_log', 'AuditPO')
            db.create_all()
        yield {'app': app, 'db': db}
    finally:
        with app.app_context():
            db.session.remove()
            db.engine.dispose()
        monkeypatch.setattr(sa_module, 'db', None)


# ------------------------- 日志降级后端（无数据库） -------------------------


def test_record_falls_back_to_log_line(audit_logs):
    AuditService.record('auth.login', uid='u1', username='bob', resource='127.0.0.1')
    lines = [msg for _lv, msg in audit_logs if msg.startswith('[AUDIT]')]
    assert len(lines) == 1
    line = lines[0]
    assert 'action=auth.login' in line
    assert 'uid=u1' in line and 'username=bob' in line and 'result=success' in line


def test_record_failure_uses_warn_level(audit_logs):
    AuditService.record('auth.login', username='eve', result=RESULT_FAILURE)
    entries = [(lv, msg) for lv, msg in audit_logs if msg.startswith('[AUDIT]')]
    assert entries
    assert all(lv >= logging.WARNING for lv, _m in entries)


def test_record_success_uses_info_level(audit_logs):
    AuditService.record('auth.logout', uid='u1')
    entries = [(lv, msg) for lv, msg in audit_logs if msg.startswith('[AUDIT]')]
    assert entries and all(lv == logging.INFO for lv, _m in entries)


def test_record_disabled_produces_nothing(audit_logs, monkeypatch):
    monkeypatch.setattr(config, 'audit_enabled', False)
    AuditService.record('auth.login', uid='u1')
    assert not [msg for _lv, msg in audit_logs if msg.startswith('[AUDIT]')]


def test_record_detail_serialization(audit_logs):
    AuditService.record('rbac.role_assigned', detail={'roles': ['a', 'b']})
    line = [msg for _lv, msg in audit_logs if msg.startswith('[AUDIT]')][0]
    assert 'detail=' in line and '"roles"' in line
    AuditService.record('x.y', detail=12345)
    line = [msg for _lv, msg in audit_logs if msg.startswith('[AUDIT]')][-1]
    assert 'detail=12345' in line


def test_record_swallows_backend_errors(audit_logs, monkeypatch):
    """审计写入故障绝不向调用方抛出（业务主流程保护）"""
    def _boom(*args, **kwargs):
        raise RuntimeError('simulated storage failure')

    monkeypatch.setattr(AuditService, '_write_log', _boom)
    AuditService.record('auth.login', uid='u1')   # 不应抛异常
    # 且 record() 的外层捕获记录了错误
    assert any('AuditService.record failed' in msg for _lv, msg in audit_logs)


def test_query_without_db_raises_clear_error():
    with pytest.raises(RuntimeError, match='SQLALCHEMY_URI'):
        AuditService.query()


# ------------------------- 数据库后端 -------------------------


def test_record_persists_to_db(audit_db_env):
    AuditService.record('auth.login', uid='u9', username='carl',
                        resource='10.0.0.1', detail={'mfa': False})
    items, total = AuditService.query(action='auth.login')
    assert total == 1
    row = items[0]
    assert row['uid'] == 'u9' and row['username'] == 'carl'
    # 无请求上下文时 ip/request_id 为 None（有上下文时自动填充，见 HTTP 用例）
    assert row['ip'] is None
    assert row['result'] == 'success'
    assert '"mfa": false' in row['detail'] or '"mfa":false' in row['detail']


def test_query_filters(audit_db_env):
    AuditService.record('auth.login', uid='u1', username='alice')
    AuditService.record('auth.login', uid='u2', username='bob', result=RESULT_FAILURE)
    AuditService.record('rbac.role_assigned', uid='u2', resource='admin')
    items, total = AuditService.query(action='auth.login')
    assert total == 2
    items, total = AuditService.query(username='bob', result=RESULT_FAILURE)
    assert total == 1 and items[0]['username'] == 'bob'
    items, total = AuditService.query(uid='u2')
    assert total == 2
    items, total = AuditService.query(action='nonexistent.action')
    assert total == 0


def test_query_pagination(audit_db_env):
    for i in range(25):
        AuditService.record('auth.login', uid=f'u{i}')
    items, total = AuditService.query(page=2, per_page=10)
    assert total == 25 and len(items) == 10
    items, total = AuditService.query(page=3, per_page=10)
    assert len(items) == 5
    # 倒序：最新的在前
    items, _t = AuditService.query(per_page=100)
    assert items[0]['uid'] == 'u24'


def test_query_time_range(audit_db_env):
    from flask_server.module.sqlalchemy import load_po

    AuditService.record('auth.login', uid='u1')
    db = audit_db_env['db']
    AuditPO = load_po('flask_server.model.po.audit_log', 'AuditPO')
    with audit_db_env['app'].app_context():
        row = AuditPO.query.filter(AuditPO.uid == 'u1').first()
        row.create_time = datetime.now() - timedelta(days=2)
        db.session.commit()
    AuditService.record('auth.login', uid='u2')
    cutoff = datetime.now() - timedelta(days=1)
    items, total = AuditService.query(start_time=cutoff)
    assert total == 1 and items[0]['uid'] == 'u2'
    items, total = AuditService.query(end_time=cutoff)
    assert total == 1 and items[0]['uid'] == 'u1'


def test_retention_purges_expired_rows(audit_db_env, monkeypatch):
    from flask_server.module.sqlalchemy import load_po

    monkeypatch.setattr(config, 'audit_retention_days', 90)
    AuditService.record('auth.login', uid='old-user')
    # 把该记录改到 100 天前
    db = audit_db_env['db']
    AuditPO = load_po('flask_server.model.po.audit_log', 'AuditPO')
    with audit_db_env['app'].app_context():
        row = AuditPO.query.filter(AuditPO.uid == 'old-user').first()
        row.create_time = datetime.now() - timedelta(days=100)
        db.session.commit()
    # 第一条记录已消耗本轮节流窗口：重置后再写一条触发清理
    _reset_purge_state()
    AuditService.record('auth.login', uid='new-user')
    items, total = AuditService.query()
    assert total == 1 and items[0]['uid'] == 'new-user'


def test_retention_zero_keeps_everything(audit_db_env, monkeypatch):
    from flask_server.module.sqlalchemy import load_po

    monkeypatch.setattr(config, 'audit_retention_days', 0)
    AuditService.record('auth.login', uid='old-user')
    db = audit_db_env['db']
    AuditPO = load_po('flask_server.model.po.audit_log', 'AuditPO')
    with audit_db_env['app'].app_context():
        row = AuditPO.query.filter(AuditPO.uid == 'old-user').first()
        row.create_time = datetime.now() - timedelta(days=9999)
        db.session.commit()
    AuditService.record('auth.login', uid='another')
    _items, total = AuditService.query()
    assert total == 2          # 0 = 永不过期：不清理


# ------------------------- HTTP 端点 -------------------------


def _make_auth_audit_app(tmp_path, rbac_enabled):
    """AUTH+审计（+可选 RBAC）+ sqlite 的单 app。

    注意：SQLAlchemy 的 db 是进程级单例且只能 init_app 到一个 app（见 architecture.md
    的进程模型说明），不能"app1 建表 + app2 服务"——app2 的请求里 db.session 会报
    "not registered"。这里用单 app：RBAC 存储跟随 AUTH_STORE=memory（conftest 默认），
    init_rbac 不触库，建表可以在 create_app 之后、请求之前完成。
    """
    uri = f'sqlite:///{tmp_path / "app.db"}'
    app = create_app(framework_config=Config({
        'auth_enabled': True, 'audit_enabled': True,
        'sqlalchemy_uri': uri, 'db_reflect_on_start': False,
        'rbac_enabled': rbac_enabled,
    }))
    from flask_server.module.sqlalchemy import load_po, sqlalchemy
    with app.app_context():
        for mod, cls in (('flask_server.model.po.user', 'UserPO'),
                         ('flask_server.model.po.role', 'RolePO'),
                         ('flask_server.model.po.role', 'UserRolePO'),
                         ('flask_server.model.po.audit_log', 'AuditPO')):
            load_po(mod, cls)
        sqlalchemy().create_all()
    return app


def _login_first_user(c):
    c.post('/api/v1/auth/register', json={'username': 'admin1', 'password': 'secret123'})
    resp = c.post('/api/v1/auth/login',
                  json={'username': 'admin1', 'password': 'secret123'})
    return resp.get_json()['data']['token']


def test_audit_endpoint_401_without_auth():
    # 默认 app（AUTH_ENABLED=false）：审计端点要求身份——_resolve_current_user 无用户 → 401
    from flask_server import app as default_app
    c = default_app.test_client()
    resp = c.get('/api/v1/audit/logs')
    assert resp.status_code == 401
    assert resp.get_json()['code'] == 4002


def test_audit_endpoint_503_without_db(tmp_path, monkeypatch):
    # 配了 AUTH 但没配数据库：审计事件降级日志，查询端点返回 503 + 明确原因
    monkeypatch.setattr(config, 'sqlalchemy_uri', None)
    app = create_app(framework_config=Config({'auth_enabled': True, 'audit_enabled': True}))
    c = app.test_client()
    tok = _login_first_user(c)
    resp = c.get('/api/v1/audit/logs', headers={'X-AUTH-TOKEN': tok})
    assert resp.status_code == 503
    assert resp.get_json()['code'] == 5030


def test_audit_endpoint_returns_records(tmp_path):
    app = _make_auth_audit_app(tmp_path, rbac_enabled=False)
    c = app.test_client()
    tok = _login_first_user(c)      # 注册+登录本身产生审计记录（降级→落库）
    resp = c.get('/api/v1/audit/logs', headers={'X-AUTH-TOKEN': tok})
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()['data']
    assert data['total'] >= 2       # auth.register + auth.login
    actions = {item['action'] for item in data['items']}
    assert 'auth.register' in actions and 'auth.login' in actions
    # 分页字段与分页工具同形
    assert data['page'] == 1 and data['per_page'] == 20 and data['pages'] >= 1

    # 过滤参数
    resp = c.get('/api/v1/audit/logs?action=auth.login', headers={'X-AUTH-TOKEN': tok})
    data = resp.get_json()['data']
    assert data['total'] >= 1
    assert all(item['action'] == 'auth.login' for item in data['items'])


def test_audit_endpoint_invalid_time_range(tmp_path):
    app = _make_auth_audit_app(tmp_path, rbac_enabled=False)
    c = app.test_client()
    tok = _login_first_user(c)
    resp = c.get('/api/v1/audit/logs?start_time=not-a-date',
                 headers={'X-AUTH-TOKEN': tok})
    assert resp.status_code == 400
    assert resp.get_json()['code'] == 1001


def test_parse_iso_normalizes_z_suffix_and_tz():
    """_parse_iso：Z 后缀与带时区值归一为本地 naive（与 create_time 的写入语义对齐）。

    回归：Python 3.10（项目最低支持版本）的 fromisoformat 不识别 'Z'，旧实现
    直接 400；aware 时间与 naive 的 DB 列比较会报错或静默过滤错行。
    """
    from flask_server.controller.audit_controller import _parse_iso

    dt, err = _parse_iso('2026-12-01T00:00:00Z', 'start_time')
    assert err is None and dt.tzinfo is None
    assert (dt.year, dt.month, dt.day) == (2026, 12, 1)

    dt2, err2 = _parse_iso('2026-12-01T08:00:00+08:00', 'start_time')
    assert err2 is None and dt2.tzinfo is None

    # 无时区后缀（纯 naive 输入）原样保留
    dt3, err3 = _parse_iso('2026-12-01T00:00:00', 'start_time')
    assert err3 is None and dt3.tzinfo is None

    _dt, err4 = _parse_iso('not-a-date', 'start_time')
    assert err4 is not None
    _dt, err5 = _parse_iso('', 'start_time')
    assert err5 is None      # 空值 = 不过滤（None, None）


def test_audit_endpoint_accepts_z_suffix_time(tmp_path):
    """Z 后缀时间参数端到端：归一化后正常过滤（旧实现会误报 400）"""
    app = _make_auth_audit_app(tmp_path, rbac_enabled=False)
    c = app.test_client()
    tok = _login_first_user(c)
    resp = c.get('/api/v1/audit/logs?start_time=2026-12-01T00:00:00Z',
                 headers={'X-AUTH-TOKEN': tok})
    assert resp.status_code == 200, resp.get_json()
    data = resp.get_json()['data']
    assert data['total'] >= 2      # 注册+登录都在 2026-12-01 之后
    # 带时区偏移同样可用——注意查询串里 '+' 必须写成 '%2B'
    # （HTTP 表单编码会把裸 '+' 解码成空格，这是标准行为而非本模块的锅）
    resp = c.get('/api/v1/audit/logs?end_time=2027-01-01T00:00:00%2B00:00',
                 headers={'X-AUTH-TOKEN': tok})
    assert resp.status_code == 200, resp.get_json()


def test_audit_endpoint_requires_permission_with_rbac(tmp_path):
    app = _make_auth_audit_app(tmp_path, rbac_enabled=True)
    c = app.test_client()
    admin_tok = _login_first_user(c)          # bootstrap → admin（'*' 覆盖 audit:read）
    assert c.get('/api/v1/audit/logs',
                 headers={'X-AUTH-TOKEN': admin_tok}).status_code == 200
    # 第二个用户：默认角色无 audit:read → 403
    c.post('/api/v1/auth/register', json={'username': 'plain', 'password': 'secret123'})
    plain_tok = c.post('/api/v1/auth/login', json={'username': 'plain',
                                                   'password': 'secret123'}
                       ).get_json()['data']['token']
    resp = c.get('/api/v1/audit/logs', headers={'X-AUTH-TOKEN': plain_tok})
    assert resp.status_code == 403
    assert resp.get_json()['code'] == 4005
