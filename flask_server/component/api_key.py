import hashlib
import json
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import wraps
from typing import List, Optional

from flask import has_request_context, jsonify, request

from ..config import config, CONFIG_EXT_KEY
from ..util import CommonUtil, GraceResult, ErrorCode, Logger, RandomGenerator
from .audit import AuditService, RESULT_FAILURE
from .rbac import _validate_permission, permission_matches

# API Key 认证组件（机器对机器凭据，与用户 Token 并行的第二条认证路径）
#
# 模型：
#   - Key = 前缀 'fsk_' + 32 字节随机串；**明文只在创建响应中出现一次**，
#     存储只落 SHA-256 哈希（与"密码不落明文"同策略）。
#   - scopes：权限串列表，语法与 RBAC 权限完全一致（'resource:action'，
#     支持 '*' / '前缀:*' 通配），匹配逻辑复用 rbac.permission_matches。
#   - 生命周期：可撤销（revoked）、可设过期时间（expires_at）；
#     verify 对 未知/已撤销/已过期 一律返回 None。
#
# 存储后端跟随 AUTH_STORE（与 RBAC 同模式）：
#   - memory（默认）：进程内 dict，重启即失
#   - sqlalchemy：api_key 表（迁移建表，见 docs/api-keys.md）
#
# 使用：
#   1. 全局门：AUTH_ENABLED=true 时拦截器识别 X-API-KEY 头（替代 X-AUTH-TOKEN），
#      通过后 request.info 带 auth_via='api_key' + api_key_scopes（见 auth.py）。
#   2. 装饰器：@require_api_key('report:read', ...) 保护机器接口（不依赖拦截器，
#      直接校验头）；@require_perm 对 API Key 身份改查 scopes。
#   3. MQTT：mqtt_authenticator 作为 on_authenticate 处理器（密码字段 = Key 明文），
#      或设 MQTT_AUTH=api_key 自动接线（需 API_KEYS_ENABLED=true）。
#
# 管理接口：/api/v1/api-keys（创建/列表/撤销，需 'api-key:manage' 权限）。
#
# 可靠性：Key 校验失败只拒绝该请求，不影响其他凭据路径；组件内部异常
# 由调用方（拦截器/装饰器）按 401/503 语义处理。

_API_KEY_STORE_EXT_KEY = 'flask_server.api_key_store'
_API_KEY_STORE_CREATE_LOCK = threading.Lock()

# Key 明文前缀（便于日志/扫描器识别与快速拒绝非本系统 Key）
_KEY_PREFIX = 'fsk_'
# 名称约束与角色名一致：非空、≤64、不含空白
_MAX_NAME_LEN = 64
# 过期间隔上限（天）：防止误设 10 万年"永久"Key 与真正永久 Key 混淆
_MAX_EXPIRES_DAYS = 3650


def _validate_name(name):
    """校验 Key 名称；非法抛 ValueError（与管理接口的 400 映射共用）"""
    if not isinstance(name, str):
        raise ValueError('Key 名称必须是字符串')
    n = name.strip()
    if not n or len(n) > _MAX_NAME_LEN:
        raise ValueError(f'Key 名称长度须为 1-{_MAX_NAME_LEN}')
    if any(ch.isspace() for ch in n):
        raise ValueError('Key 名称不能包含空白字符')
    return n


def _hash_key(plaintext: str) -> str:
    """Key 明文 → SHA-256 哈希（存储形态；64 位 hex 定长）"""
    return hashlib.sha256(plaintext.encode('utf-8')).hexdigest()


@dataclass
class ApiKeyRecord:
    """API Key 记录（**不含明文**——明文只在创建响应出现一次；校验经哈希比对）"""
    id: int
    name: str
    scopes: List[str]
    created_by: Optional[str]
    expires_at: Optional[datetime]
    revoked: bool
    create_time: datetime

    def is_expired(self, now: Optional[datetime] = None) -> bool:
        return self.expires_at is not None and (now or datetime.now()) >= self.expires_at

    def to_dict(self) -> dict:
        """管理接口的列表形态（无明文；时间转 ISO 字符串）"""
        return {
            'key_id': self.id,
            'name': self.name,
            'scopes': list(self.scopes),
            'created_by': self.created_by,
            'expires_at': self.expires_at.isoformat() if self.expires_at else None,
            'revoked': self.revoked,
            'create_time': self.create_time.isoformat() if self.create_time else None,
        }


# ------------------------- 存储层 -------------------------


class MemoryApiKeyStore:
    """进程内 API Key 存储（AUTH_STORE=memory，默认；重启即失）"""

    def __init__(self):
        self._lock = threading.RLock()
        self._by_hash = {}    # key_hash -> ApiKeyRecord
        self._by_name = {}    # name -> key_hash
        self._next_id = 1

    def create(self, name, key_hash, scopes, created_by, expires_at):
        with self._lock:
            if name in self._by_name:
                raise ValueError(f'Key 名称 {name} 已存在')
            record = ApiKeyRecord(id=self._next_id, name=name, scopes=list(scopes),
                                  created_by=created_by, expires_at=expires_at,
                                  revoked=False, create_time=datetime.now())
            self._next_id += 1
            self._by_hash[key_hash] = record
            self._by_name[name] = key_hash
            return record

    def get_by_hash(self, key_hash):
        with self._lock:
            return self._by_hash.get(key_hash)

    def get_by_id(self, key_id):
        with self._lock:
            for record in self._by_hash.values():
                if record.id == key_id:
                    return record
            return None

    def list_all(self):
        with self._lock:
            return sorted(self._by_hash.values(), key=lambda r: r.id)

    def revoke(self, key_id):
        with self._lock:
            record = next((r for r in self._by_hash.values() if r.id == key_id), None)
            if record is None or record.revoked:
                return False
            record.revoked = True
            return True


class SqlAlchemyApiKeyStore:
    """SQLAlchemy API Key 存储（AUTH_STORE=sqlalchemy；需 SQLALCHEMY_URI + 迁移建 api_key 表）"""

    @staticmethod
    def _get_po():
        from ..module.sqlalchemy import load_po
        return load_po('flask_server.model.po.api_key', 'ApiKeyPO')

    @staticmethod
    def _to_record(row):
        try:
            scopes = json.loads(row.scopes)
        except (ValueError, TypeError):
            Logger.warn(f'api_key: row {row.id} scopes JSON invalid, treating as empty')
            scopes = []
        return ApiKeyRecord(id=row.id, name=row.name,
                            scopes=scopes if isinstance(scopes, list) else [],
                            created_by=row.created_by, expires_at=row.expires_at,
                            revoked=bool(row.revoked), create_time=row.create_time)

    @staticmethod
    def create(name, key_hash, scopes, created_by, expires_at):
        from ..module.sqlalchemy import sqlalchemy, sqlalchemy_trans
        ApiKeyPO = SqlAlchemyApiKeyStore._get_po()

        @sqlalchemy_trans
        def _do():
            # 查重 + 插入同事务：并发同名创建的残余竞态由 name 唯一约束兜底
            # （IntegrityError 会作为 500 暴露——罕见路径，不做静默重试）
            if ApiKeyPO.query.filter(ApiKeyPO.name == name).first() is not None:
                raise ValueError(f'Key 名称 {name} 已存在')
            row = ApiKeyPO(name=name, key_hash=key_hash,
                           scopes=json.dumps(list(scopes), ensure_ascii=False),
                           created_by=created_by, expires_at=expires_at,
                           revoked=False, create_time=datetime.now())
            sqlalchemy().session.add(row)
            sqlalchemy().session.flush()      # 取自增 id（不 commit——sqlalchemy_trans 负责）
            return SqlAlchemyApiKeyStore._to_record(row)

        return _do()

    @staticmethod
    def get_by_hash(key_hash):
        from ..module.sqlalchemy import in_app_context
        ApiKeyPO = SqlAlchemyApiKeyStore._get_po()

        def _query():
            row = ApiKeyPO.query.filter(ApiKeyPO.key_hash == key_hash).first()
            return SqlAlchemyApiKeyStore._to_record(row) if row else None

        return in_app_context(_query)

    @staticmethod
    def get_by_id(key_id):
        from ..module.sqlalchemy import in_app_context
        ApiKeyPO = SqlAlchemyApiKeyStore._get_po()

        def _query():
            row = ApiKeyPO.query.filter(ApiKeyPO.id == key_id).first()
            return SqlAlchemyApiKeyStore._to_record(row) if row else None

        return in_app_context(_query)

    @staticmethod
    def list_all():
        from ..module.sqlalchemy import in_app_context
        ApiKeyPO = SqlAlchemyApiKeyStore._get_po()

        def _query():
            return [SqlAlchemyApiKeyStore._to_record(row)
                    for row in ApiKeyPO.query.order_by(ApiKeyPO.id).all()]

        return in_app_context(_query)

    @staticmethod
    def revoke(key_id):
        from ..module.sqlalchemy import sqlalchemy_trans
        ApiKeyPO = SqlAlchemyApiKeyStore._get_po()

        @sqlalchemy_trans
        def _do():
            row = ApiKeyPO.query.filter(ApiKeyPO.id == key_id).first()
            if row is None or row.revoked:
                return False
            row.revoked = True
            return True

        return _do()


# ------------------------- ApiKeyService -------------------------


class ApiKeyService:
    """API Key 服务（类方法接口，与 AuthService/RBACService 风格一致）。

    存储解析规则与 RBACService 相同：app 上下文内用该 app 的 store
    （按 app 配置隔离），无上下文（CLI/后台线程/测试直调）回退进程默认 store。
    """

    _store = None
    _store_lock = threading.Lock()

    @classmethod
    def _build_store(cls, cfg):
        """按 AUTH_STORE 构建存储；sqlalchemy 漏配 URI 时给出清晰报错（fail-fast）"""
        if cfg.auth_store == 'sqlalchemy':
            if cfg.sqlalchemy_uri is None:
                raise RuntimeError(
                    'AUTH_STORE=sqlalchemy 时 API Key 需要配置 SQLALCHEMY_URI'
                    '（并执行 flask db upgrade 建 api_key 表）')
            return SqlAlchemyApiKeyStore()
        return MemoryApiKeyStore()

    @classmethod
    def _get_store(cls):
        try:
            from flask import current_app, has_app_context
            if has_app_context():
                extensions = current_app.extensions
                store = extensions.get(_API_KEY_STORE_EXT_KEY)
                if store is not None:
                    return store
                cfg = extensions.get(CONFIG_EXT_KEY)
                if cfg is not None:
                    with _API_KEY_STORE_CREATE_LOCK:
                        store = extensions.get(_API_KEY_STORE_EXT_KEY)
                        if store is None:
                            store = cls._build_store(cfg)
                            extensions[_API_KEY_STORE_EXT_KEY] = store
                    return store
        except ImportError:
            pass
        if cls._store is None:
            with cls._store_lock:
                if cls._store is None:
                    from flask_server.config import config as config_proxy
                    cls._store = cls._build_store(config_proxy)
        return cls._store

    # ---------------- Key 生命周期 ----------------

    @classmethod
    def create(cls, name, scopes=None, created_by=None, expires_days=None):
        """创建 API Key；返回 (record, plaintext)——**明文只出现这一次，不入库**。

        Raises:
            ValueError: 名称非法/重复、scope 非法、expires_days 越界
        """
        n = _validate_name(name)
        scope_list = [_validate_permission(s) for s in (scopes or [])]
        expires_at = None
        if expires_days is not None:
            if not isinstance(expires_days, int) or isinstance(expires_days, bool) \
                    or not (1 <= expires_days <= _MAX_EXPIRES_DAYS):
                raise ValueError(
                    f'expires_days 须为 1-{_MAX_EXPIRES_DAYS} 的整数（或不传 = 永不过期）')
            expires_at = datetime.now() + timedelta(days=expires_days)
        plaintext = _KEY_PREFIX + RandomGenerator.secrets_token(32)
        store = cls._get_store()
        record = store.create(n, _hash_key(plaintext), scope_list, created_by, expires_at)
        AuditService.record('apikey.created', resource=n,
                            detail={'key_id': record.id, 'scopes': scope_list,
                                    'expires_at': record.expires_at.isoformat()
                                    if record.expires_at else None})
        return record, plaintext

    @classmethod
    def verify(cls, plaintext):
        """校验 Key 明文 → ApiKeyRecord；未知/已撤销/已过期一律 None（不区分原因，
        避免向探测方泄露"该 Key 曾存在"）"""
        if not plaintext or not plaintext.startswith(_KEY_PREFIX):
            return None
        record = cls._get_store().get_by_hash(_hash_key(plaintext))
        if record is None or record.revoked or record.is_expired():
            return None
        return record

    @classmethod
    def list_keys(cls):
        """全部 Key（含已撤销/过期——管理视图需要看到完整状态）"""
        return cls._get_store().list_all()

    @classmethod
    def revoke(cls, key_id):
        """撤销 Key（幂等：不存在/已撤销返回 False）"""
        ok = cls._get_store().revoke(key_id)
        if ok:
            AuditService.record('apikey.revoked', resource=str(key_id))
        return ok

    @classmethod
    def has_permission(cls, record, permission):
        """Key 是否持有指定权限（scopes 通配匹配，复用 RBAC 匹配语义）"""
        try:
            required = _validate_permission(permission)
        except ValueError:
            Logger.warn(f'api_key: invalid permission string requested: {permission!r}')
            return False
        return any(permission_matches(granted, required) for granted in record.scopes)


# ------------------------- 请求身份解析 -------------------------


def _resolve_request_api_key():
    """从当前请求解析 API Key 身份 → (record|None, status)。

    status: 'ok' / 'missing'（无头）/ 'invalid'（撤销/过期/未知，已记审计）/
    'disabled'（API_KEYS_ENABLED=false）。
    """
    if not config.api_keys_enabled:
        return None, 'disabled'
    if not has_request_context():
        return None, 'missing'
    plaintext = request.headers.get('X-API-KEY')
    if not plaintext:
        return None, 'missing'
    record = ApiKeyService.verify(plaintext)
    if record is None:
        AuditService.record('apikey.verify', result=RESULT_FAILURE,
                            detail={'reason': 'unknown_or_revoked_or_expired'})
        return None, 'invalid'
    return record, 'ok'


def _unauthorized_response(message='缺少或无效的 API Key'):
    return jsonify(CommonUtil.obj_to_dict(
        GraceResult.business_error(ErrorCode.UNAUTHORIZED, message))), 401


def _forbidden_response(record, permission):
    AuditService.record('authz.check', resource=permission, result='denied',
                        detail={'via': 'api_key', 'key': record.name})
    return jsonify(CommonUtil.obj_to_dict(
        GraceResult.business_error(ErrorCode.FORBIDDEN,
                                   f'API Key 缺少权限：{permission}'))), 403


def require_api_key(*scopes):
    """接口保护装饰器：要求 API Key 认证（机器对机器；不接受用户 Token）。

    与 @require_perm 的差异：本装饰器**不依赖全局拦截器**（直接校验
    X-API-KEY 头），AUTH_ENABLED=false 时也可用；权限按 Key 的 scopes 判定
    （不走用户 RBAC）。

    - API_KEYS_ENABLED=false → 503（功能未开启：明确报错而非静默 401）
    - X-API-KEY 缺失/无效（撤销/过期）→ 401（code 4002）+ 审计
    - 缺少任一 scope → 403（code 4005）+ 审计 authz.check(denied)
    """
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            record, status = _resolve_request_api_key()
            if status == 'disabled':
                return jsonify(CommonUtil.obj_to_dict(GraceResult.business_error(
                    ErrorCode.DEPENDENCY_NOT_READY,
                    'API Key 系统未启用（API_KEYS_ENABLED=false）'))), 503
            if status != 'ok':
                return _unauthorized_response()
            for scope in scopes:
                if not ApiKeyService.has_permission(record, scope):
                    return _forbidden_response(record, scope)
            return func(*args, **kwargs)
        return wrapper
    return decorator


# ------------------------- MQTT 认证对接 -------------------------


def mqtt_authenticator(client_id, username, password):
    """MQTT on_authenticate 处理器：以 API Key 认证连接（password 字段 = Key 明文）。

    接线方式（二选一）：
      1. MQTT_AUTH=api_key（API_KEYS_ENABLED=true 时由 init_api_key 自动接线）
      2. 手动：``mqtt_server.on_authenticate(mqtt_authenticator)``

    语义：Key 存在且未撤销/未过期 → 放行；否则拒绝；内部异常 fail-closed（拒绝，
    与 mqtt_server 既有认证语义一致）。username 不参与认证（仅作日志标识）。
    主题级权限：on_message 处理器可按 Key 的 scopes 进一步过滤
    （见 docs/api-keys.md 的 MQTT 一节）。
    """
    try:
        record = ApiKeyService.verify(password or '')
        if record is None:
            AuditService.record('mqtt.connect', username=username or client_id,
                                result=RESULT_FAILURE,
                                detail={'reason': 'invalid_api_key'})
            return False
        AuditService.record('mqtt.connect', username=username or client_id,
                            detail={'api_key': record.name})
        return True
    except Exception as e:      # noqa: BLE001  认证钩子异常一律 fail-closed
        Logger.error(f'mqtt api_key auth failed, rejecting: {e}', exc_info=True)
        return False


# ------------------------- 装配 -------------------------


def init_api_key(app, cfg=None):
    """把 API Key 组件装配到指定 app。

    - API_KEYS_ENABLED=false 且 MQTT_AUTH != api_key → 不做任何事
    - MQTT_AUTH=api_key 依赖 API_KEYS_ENABLED=true（否则启动失败 fail-fast）；
      MQTT_ENABLED=true 时自动接线 mqtt_server.on_authenticate(mqtt_authenticator)
    - 存储跟随 AUTH_STORE（memory/sqlalchemy），预构建并预置到 app.extensions
      （消除首次并发请求的建店竞态；sqlalchemy 漏配 URI 时启动失败）

    Raises:
        RuntimeError: MQTT_AUTH 取值非法、MQTT_AUTH=api_key 但 API_KEYS_ENABLED=false、
            或 AUTH_STORE=sqlalchemy 漏配 SQLALCHEMY_URI
    """
    cfg = cfg if cfg is not None else config
    mqtt_auth = (cfg.mqtt_auth or 'none').strip().lower()
    if mqtt_auth not in ('none', 'api_key'):
        raise RuntimeError(
            f"MQTT_AUTH 取值非法：{cfg.mqtt_auth!r}（仅支持 none / api_key）")
    if mqtt_auth == 'api_key' and not cfg.api_keys_enabled:
        raise RuntimeError('MQTT_AUTH=api_key 依赖 API_KEYS_ENABLED=true'
                           '（连接认证需要 API Key 存储）')
    if not cfg.api_keys_enabled:
        return
    try:
        store = ApiKeyService._build_store(cfg)
    except RuntimeError as e:
        raise RuntimeError(f'API Key 模块初始化失败：{e}') from e
    app.extensions[_API_KEY_STORE_EXT_KEY] = store
    Logger.info(f'API Key module: enabled (store={cfg.auth_store})')
    if mqtt_auth == 'api_key':
        if not cfg.mqtt_enabled:
            Logger.warn('MQTT_AUTH=api_key 但 MQTT_ENABLED=false：'
                        '无 broker 运行，接线跳过')
        else:
            from ..module import mqtt_server
            mqtt_server.on_authenticate(mqtt_authenticator)
            Logger.info('MQTT: on_authenticate wired to API Key authenticator '
                        '(MQTT_AUTH=api_key)')


# 供测试隔离：重置进程默认 store（app 上下文内的 per-app store 不受影响）
def _reset_process_store():
    ApiKeyService._store = None
