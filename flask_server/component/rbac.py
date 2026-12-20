import json
import threading
from datetime import datetime
from functools import wraps

from flask import has_request_context, jsonify, request

from ..config import config, CONFIG_EXT_KEY
from ..util import CommonUtil, GraceResult, ErrorCode, Logger
from .audit import AuditService, RESULT_DENIED

# RBAC 权限系统（角色 → 权限集合，用户 → 角色集合）
#
# 模型：
#   - 角色（role）：名称 → 权限列表。权限串形如 'resource:action'，支持通配：
#       '*'        匹配一切（内置 admin 角色持有）
#       'user:*'   匹配 user: 下的所有 action
#   - 用户-角色：多对多。一个用户可持多个角色，有效权限 = 各角色权限的并集。
#
# 内置角色（init_rbac 时确保存在，幂等）：
#   - config.rbac_admin_role（默认 'admin'）：权限 ['*']
#   - config.rbac_default_role（默认 'user'）：权限 []（新用户注册时自动授予）
#   自定义角色经管理接口（controller/rbac_controller.py）或 RBACService.register_role 创建。
#
# 存储后端跟随 AUTH_STORE：
#   - memory（默认）：进程内 dict，重启即失（与认证用户存储同生命周期）
#   - sqlalchemy：rbac_role / rbac_user_role 两张表（迁移建表，见 docs/rbac.md）
#
# 使用：
#   from flask_server.component.rbac import require_perm, require_roles
#
#   @blp.route('/admin/users')
#   class UserAdminView(MethodView):
#       @require_perm('user:manage')     # 已登录且持有 user:manage（或 user:* / *）
#       def get(self): ...
#
# RBAC_ENABLED=false 时装饰器退化为"仅校验登录"（与 AUTH_ENABLED 的语义正交）；
# RBAC_ENABLED=true 要求 AUTH_ENABLED=true（权限检查作用于已认证用户），否则启动失败。

# 权限串格式约束：非空、不含空白字符、长度 ≤ 128；通配只允许整段 '*' 或 '前缀:*'
_MAX_PERMISSION_LEN = 128
_MAX_ROLE_NAME_LEN = 64

# 每个 app 独立的 RBAC 存储（create_app 配置注入时 AUTH_STORE 可不同）
_RBAC_STORE_EXT_KEY = 'flask_server.rbac_store'
_RBAC_STORE_CREATE_LOCK = threading.Lock()


def _validate_permission(permission):
    """校验权限串格式；非法抛 ValueError（管理接口与内置角色共用）"""
    if not isinstance(permission, str):
        raise ValueError('权限必须是字符串')
    p = permission.strip()
    if not p:
        raise ValueError('权限不能为空')
    if len(p) > _MAX_PERMISSION_LEN:
        raise ValueError(f'权限串过长（≤{_MAX_PERMISSION_LEN}）')
    if any(ch.isspace() for ch in p):
        raise ValueError('权限串不能包含空白字符')
    if '*' in p and p != '*' and not p.endswith(':*'):
        raise ValueError("通配权限只支持整段 '*' 或 '前缀:*' 形式")
    return p


def _validate_role_name(name):
    """校验角色名格式；非法抛 ValueError"""
    if not isinstance(name, str):
        raise ValueError('角色名必须是字符串')
    n = name.strip()
    if not n or len(n) > _MAX_ROLE_NAME_LEN:
        raise ValueError(f'角色名长度须为 1-{_MAX_ROLE_NAME_LEN}')
    if any(ch.isspace() for ch in n):
        raise ValueError('角色名不能包含空白字符')
    return n


def _permission_matches(granted, required):
    """单条已授予权限是否覆盖所需权限（含通配匹配）"""
    if granted == required or granted == '*':
        return True
    if granted.endswith(':*'):
        return required.startswith(granted[:-1])
    return False


def permission_matches(granted: str, required: str) -> bool:
    """单条已授予权限是否覆盖所需权限（公开接口：API Key 的 scopes 校验复用本匹配）"""
    return _permission_matches(granted, required)


def validate_permission(permission: str) -> str:
    """权限串格式校验（公开接口：API Key scopes 复用）；非法抛 ValueError"""
    return _validate_permission(permission)


# ------------------------- 存储层 -------------------------


class MemoryRBACStore:
    """进程内角色/关联存储（AUTH_STORE=memory，默认；重启即失）"""

    def __init__(self):
        self._roles = {}        # name -> (permissions: list[str], is_builtin: bool)
        self._user_roles = {}   # uid -> set[str]
        self._lock = threading.RLock()

    def ensure_role(self, name, permissions, is_builtin=False):
        """角色不存在时创建（幂等）；已存在返回 False 不覆盖"""
        with self._lock:
            if name in self._roles:
                return False
            self._roles[name] = (list(permissions), bool(is_builtin))
            return True

    def save_role(self, name, permissions, is_builtin=False):
        """创建或覆盖角色（自定义角色的更新走这里；内置角色保护在 service 层）"""
        with self._lock:
            self._roles[name] = (list(permissions), bool(is_builtin))

    def get_permissions(self, name):
        with self._lock:
            role = self._roles.get(name)
            return list(role[0]) if role else None

    def list_roles(self):
        with self._lock:
            return {name: {'permissions': list(perms), 'is_builtin': builtin}
                    for name, (perms, builtin) in self._roles.items()}

    def delete_role(self, name):
        """删除角色并清理全部用户关联；角色不存在返回 False"""
        with self._lock:
            if name not in self._roles:
                return False
            del self._roles[name]
            for uid in list(self._user_roles):
                self._user_roles[uid].discard(name)
                if not self._user_roles[uid]:
                    del self._user_roles[uid]
            return True

    def assign(self, uid, role):
        """给用户授予角色；角色不存在返回 False"""
        with self._lock:
            if role not in self._roles:
                return False
            self._user_roles.setdefault(uid, set()).add(role)
            return True

    def unassign(self, uid, role):
        """移除用户的角色；关联不存在返回 False"""
        with self._lock:
            roles = self._user_roles.get(uid)
            if not roles or role not in roles:
                return False
            roles.discard(role)
            if not roles:
                del self._user_roles[uid]
            return True

    def roles_of(self, uid):
        with self._lock:
            return sorted(self._user_roles.get(uid, set()))

    def assignment_count(self):
        """用户-角色关联总数（引导逻辑用：零关联时的第一个用户成为 admin）"""
        with self._lock:
            return sum(len(roles) for roles in self._user_roles.values())

    def bootstrap_assign(self, uid, default_role, admin_role):
        """原子化完成 bootstrap 判定与角色授予，返回 (授予的角色名, 是否 bootstrap)。

        "零分配检查 → 选角色 → 授予"在同一把锁内完成：并发注册不会同时看到
        零分配而全部成为 admin。角色缺失（存储被重置/手工删库）时按内置语义
        重建（默认角色空权限、admin 持通配），保证注册流程不因角色缺失失败。
        """
        with self._lock:
            if default_role not in self._roles:
                self._roles[default_role] = ([], True)
            bootstrap = not any(self._user_roles.values())
            role = admin_role if bootstrap else default_role
            if bootstrap and role not in self._roles:
                self._roles[role] = (['*'], True)
            self._user_roles.setdefault(uid, set()).add(role)
            return role, bootstrap


class SqlAlchemyRBACStore:
    """SQLAlchemy 角色存储（AUTH_STORE=sqlalchemy，需配置 SQLALCHEMY_URI 并迁移建表）"""

    @staticmethod
    def _get_pos():
        from ..module.sqlalchemy import load_po
        RolePO = load_po('flask_server.model.po.role', 'RolePO')
        UserRolePO = load_po('flask_server.model.po.role', 'UserRolePO')
        return RolePO, UserRolePO

    @staticmethod
    def ensure_role(name, permissions, is_builtin=False):
        from ..module.sqlalchemy import sqlalchemy, sqlalchemy_trans
        RolePO, _ = SqlAlchemyRBACStore._get_pos()

        @sqlalchemy_trans
        def _do():
            existing = RolePO.query.filter(RolePO.name == name).first()
            if existing is not None:
                return False
            sqlalchemy().session.add(RolePO(
                name=name,
                permissions=json.dumps(list(permissions), ensure_ascii=False),
                is_builtin=bool(is_builtin),
                create_time=datetime.now(),
            ))
            return True

        return _do()

    @staticmethod
    def save_role(name, permissions, is_builtin=False):
        from ..module.sqlalchemy import sqlalchemy, sqlalchemy_trans
        RolePO, _ = SqlAlchemyRBACStore._get_pos()

        @sqlalchemy_trans
        def _do():
            role = RolePO.query.filter(RolePO.name == name).first()
            payload = json.dumps(list(permissions), ensure_ascii=False)
            if role is None:
                sqlalchemy().session.add(RolePO(
                    name=name, permissions=payload, is_builtin=bool(is_builtin),
                    create_time=datetime.now(),
                ))
            else:
                role.permissions = payload
            return True

        return _do()

    @staticmethod
    def get_permissions(name):
        from ..module.sqlalchemy import in_app_context
        RolePO, _ = SqlAlchemyRBACStore._get_pos()

        def _query():
            role = RolePO.query.filter(RolePO.name == name).first()
            if role is None:
                return None
            try:
                perms = json.loads(role.permissions)
            except (ValueError, TypeError):
                Logger.warn(f'RBAC: role {name} permissions JSON invalid, treating as empty')
                return []
            return perms if isinstance(perms, list) else []

        return in_app_context(_query)

    @staticmethod
    def list_roles():
        from ..module.sqlalchemy import in_app_context
        RolePO, _ = SqlAlchemyRBACStore._get_pos()

        def _query():
            result = {}
            for role in RolePO.query.all():
                try:
                    perms = json.loads(role.permissions)
                except (ValueError, TypeError):
                    perms = []
                result[role.name] = {
                    'permissions': perms if isinstance(perms, list) else [],
                    'is_builtin': bool(role.is_builtin),
                }
            return result

        return in_app_context(_query)

    @staticmethod
    def delete_role(name):
        from ..module.sqlalchemy import sqlalchemy, sqlalchemy_trans
        RolePO, UserRolePO = SqlAlchemyRBACStore._get_pos()

        @sqlalchemy_trans
        def _do():
            role = RolePO.query.filter(RolePO.name == name).first()
            if role is None:
                return False
            # 先清关联再删角色（单事务，避免悬挂关联）
            UserRolePO.query.filter(UserRolePO.role_name == name).delete()
            sqlalchemy().session.delete(role)
            return True

        return _do()

    @staticmethod
    def assign(uid, role):
        from ..module.sqlalchemy import sqlalchemy, sqlalchemy_trans
        RolePO, UserRolePO = SqlAlchemyRBACStore._get_pos()

        @sqlalchemy_trans
        def _do():
            if RolePO.query.filter(RolePO.name == role).first() is None:
                return False
            existing = UserRolePO.query.filter(
                UserRolePO.uid == uid, UserRolePO.role_name == role).first()
            if existing is not None:
                return True      # 幂等：已授予视为成功
            sqlalchemy().session.add(UserRolePO(
                uid=uid, role_name=role, create_time=datetime.now(),
            ))
            return True

        return _do()

    @staticmethod
    def unassign(uid, role):
        from ..module.sqlalchemy import sqlalchemy_trans
        _, UserRolePO = SqlAlchemyRBACStore._get_pos()

        @sqlalchemy_trans
        def _do():
            deleted = UserRolePO.query.filter(
                UserRolePO.uid == uid, UserRolePO.role_name == role).delete()
            return deleted > 0

        return _do()

    @staticmethod
    def roles_of(uid):
        from ..module.sqlalchemy import in_app_context
        _, UserRolePO = SqlAlchemyRBACStore._get_pos()

        def _query():
            rows = UserRolePO.query.filter(UserRolePO.uid == uid).all()
            return sorted(row.role_name for row in rows)

        return in_app_context(_query)

    @staticmethod
    def assignment_count():
        from ..module.sqlalchemy import in_app_context
        _, UserRolePO = SqlAlchemyRBACStore._get_pos()

        def _query():
            return UserRolePO.query.count()

        return in_app_context(_query)

    @staticmethod
    def bootstrap_assign(uid, default_role, admin_role):
        """bootstrap 判定与授予（单事务；角色缺失按内置语义重建）。

        返回 (授予的角色名, 是否 bootstrap)。注意：跨进程的并发注册仍可能同时
        看到零分配（两个事务各自 count 为 0）——窗口极小且只影响首个窗口，
        彻底串行化需要行锁/咨询锁，脚手架不做；详见 docs/rbac.md。
        """
        from ..module.sqlalchemy import sqlalchemy, sqlalchemy_trans
        RolePO, UserRolePO = SqlAlchemyRBACStore._get_pos()

        @sqlalchemy_trans
        def _do():
            if RolePO.query.filter(RolePO.name == default_role).first() is None:
                sqlalchemy().session.add(RolePO(
                    name=default_role, permissions=json.dumps([], ensure_ascii=False),
                    is_builtin=True, create_time=datetime.now(),
                ))
            bootstrap = UserRolePO.query.count() == 0
            role = admin_role if bootstrap else default_role
            if bootstrap and RolePO.query.filter(RolePO.name == admin_role).first() is None:
                sqlalchemy().session.add(RolePO(
                    name=admin_role, permissions=json.dumps(['*'], ensure_ascii=False),
                    is_builtin=True, create_time=datetime.now(),
                ))
            if UserRolePO.query.filter(UserRolePO.uid == uid,
                                       UserRolePO.role_name == role).first() is None:
                sqlalchemy().session.add(UserRolePO(
                    uid=uid, role_name=role, create_time=datetime.now(),
                ))
            return role, bootstrap

        return _do()

# ------------------------- RBACService -------------------------


class RBACService:
    """RBAC 服务（类方法接口，与 AuthService 风格一致）。

    存储解析规则与 AuthService 相同：app 上下文内用该 app 的 store（按 app 配置隔离），
    无上下文（CLI/后台线程/测试直调）回退进程默认 store。
    """

    # 进程默认存储（无 app 上下文时使用）
    _store = None
    _store_lock = threading.Lock()

    @classmethod
    def _build_store(cls, cfg):
        """按 AUTH_STORE 构建角色存储；sqlalchemy 漏配 URI 时给出清晰报错（fail-fast）"""
        if cfg.auth_store == 'sqlalchemy':
            if cfg.sqlalchemy_uri is None:
                raise RuntimeError(
                    'AUTH_STORE=sqlalchemy 时 RBAC 需要配置 SQLALCHEMY_URI'
                    '（并执行 flask db upgrade 建 rbac_role / rbac_user_role 表）')
            return SqlAlchemyRBACStore()
        return MemoryRBACStore()

    @classmethod
    def _get_store(cls):
        try:
            from flask import current_app, has_app_context
            if has_app_context():
                extensions = current_app.extensions
                store = extensions.get(_RBAC_STORE_EXT_KEY)
                if store is not None:
                    return store
                cfg = extensions.get(CONFIG_EXT_KEY)
                if cfg is not None:
                    with _RBAC_STORE_CREATE_LOCK:
                        store = extensions.get(_RBAC_STORE_EXT_KEY)
                        if store is None:
                            store = cls._build_store(cfg)
                            extensions[_RBAC_STORE_EXT_KEY] = store
                    return store
        except ImportError:
            pass
        if cls._store is None:
            with cls._store_lock:
                if cls._store is None:
                    from flask_server.config import config as config_proxy
                    cls._store = cls._build_store(config_proxy)
        return cls._store

    # ---------------- 角色管理 ----------------

    @classmethod
    def register_role(cls, name, permissions):
        """注册自定义角色；返回 (created: bool, error: str|None)。

        名称/权限格式非法或覆盖内置角色时 error 给出原因（不抛异常，便于控制器直接映射 400）。
        内置角色（admin / 默认角色）的权限只能通过直接改库调整——防止误操作把管理员
        的 '*' 权限改没后无人能再管理。
        """
        try:
            role = _validate_role_name(name)
            perms = [_validate_permission(p) for p in permissions]
        except ValueError as e:
            return False, str(e)
        store = cls._get_store()
        existing = store.list_roles().get(role)
        if existing and existing.get('is_builtin'):
            return False, f'内置角色 {role} 不可覆盖'
        created = existing is None
        store.save_role(role, perms)
        AuditService.record('rbac.role_created' if created else 'rbac.role_updated',
                            resource=role, detail={'permissions': perms})
        return created, None

    @classmethod
    def delete_role(cls, name):
        """删除自定义角色（连同用户关联）；内置角色/不存在时返回 (False, 原因)"""
        store = cls._get_store()
        role = store.list_roles().get(name)
        if role is None:
            return False, f'角色 {name} 不存在'
        if role.get('is_builtin'):
            return False, f'内置角色 {name} 不可删除'
        store.delete_role(name)
        AuditService.record('rbac.role_deleted', resource=name)
        return True, None

    @classmethod
    def list_roles(cls):
        """全部角色：{name: {permissions: [...], is_builtin: bool}}"""
        return cls._get_store().list_roles()

    # ---------------- 用户-角色 ----------------

    @classmethod
    def assign_role(cls, uid, role):
        """授予用户角色；角色不存在抛 ValueError（调用方映射 400）"""
        store = cls._get_store()
        if not store.assign(uid, role):
            raise ValueError(f'角色 {role} 不存在')
        AuditService.record('rbac.role_assigned', uid=uid, resource=role)

    @classmethod
    def unassign_role(cls, uid, role):
        """移除用户角色；关联不存在时返回 False"""
        removed = cls._get_store().unassign(uid, role)
        if removed:
            AuditService.record('rbac.role_revoked', uid=uid, resource=role)
        return removed

    @classmethod
    def replace_roles(cls, uid, roles):
        """用新集合整体替换用户的角色（管理接口语义；全部角色必须存在）"""
        store = cls._get_store()
        all_roles = store.list_roles()
        unknown = [r for r in roles if r not in all_roles]
        if unknown:
            raise ValueError(f'角色不存在: {", ".join(unknown)}')
        old = set(store.roles_of(uid))
        new = set(roles)
        for role in old - new:
            store.unassign(uid, role)
        for role in new - old:
            store.assign(uid, role)
        if old != new:
            AuditService.record('rbac.roles_replaced', uid=uid,
                                detail={'added': sorted(new - old), 'removed': sorted(old - new)})

    @classmethod
    def roles_of(cls, uid):
        return cls._get_store().roles_of(uid)

    @classmethod
    def assign_default_role(cls, uid):
        """新用户注册后授予角色（AuthService.register 调用；RBAC 关闭时静默跳过）。

        引导（bootstrap）语义：存储中完全没有角色分配时（如启用 RBAC 后的第一个
        用户）授予 admin 角色——否则没有人能执行角色管理（管理端点全部要求
        rbac:manage 权限，默认只有 admin 持有）。该窗口仅在"零角色分配"时存在；
        一旦有任何用户持有角色，后续注册一律走默认角色。
        "零分配判定 → 选角色 → 授予"的原子性由存储层 bootstrap_assign 保证
        （memory 存储全程持锁；sqlalchemy 存储单事务，跨进程残余窗口见
        docs/rbac.md）。默认/admin 角色缺失时按内置语义重建，注册流程不因
        角色缺失而失败。
        """
        if not config.rbac_enabled:
            return
        store = cls._get_store()
        role, bootstrap = store.bootstrap_assign(uid, config.rbac_default_role,
                                                 config.rbac_admin_role)
        AuditService.record('rbac.role_assigned', uid=uid, resource=role,
                            detail={'by': 'register', 'bootstrap': bootstrap})

    # ---------------- 权限判定 ----------------

    @classmethod
    def permissions_of(cls, uid):
        """用户的有效权限集合（各角色权限的并集）"""
        store = cls._get_store()
        perms = set()
        for role in store.roles_of(uid):
            role_perms = store.get_permissions(role)
            if role_perms:
                perms.update(role_perms)
        return perms

    @classmethod
    def has_permission(cls, uid, permission):
        """用户是否持有指定权限（支持 resource:* / * 通配匹配）"""
        try:
            required = _validate_permission(permission)
        except ValueError:
            # 代码内写死的权限串不可能非法；防御性返回 False 而不是抛异常
            Logger.warn(f'RBAC: invalid permission string requested: {permission!r}')
            return False
        for granted in cls.permissions_of(uid):
            if _permission_matches(granted, required):
                return True
        return False


# ------------------------- 装饰器 -------------------------


def _resolve_current_user():
    """解析当前请求的 (uid, username)；未登录返回 (None, None)。

    优先使用 auth_interceptor / login_required 已解析的结果（request.info），
    避免重复查库；只有视图未挂认证钩子时才按 token 现查。
    """
    if not has_request_context():
        return None, None
    info = getattr(request, 'info', None) or {}
    uid = info.get('uid')
    if uid:
        return uid, info.get('username')
    token = request.headers.get('X-AUTH-TOKEN')
    if not token:
        return None, None
    from .auth import AuthService
    user = AuthService.get_user_by_token(token)
    if user is None:
        return None, None
    return user.uid, user.username


def _unauthorized_response():
    return jsonify(CommonUtil.obj_to_dict(
        GraceResult.business_error(ErrorCode.UNAUTHORIZED, '未登录或 Token 已过期'))), 401


def _forbidden_response(uid, username, reason):
    AuditService.record('authz.check', uid=uid, username=username, resource=reason,
                        result=RESULT_DENIED)
    return jsonify(CommonUtil.obj_to_dict(
        GraceResult.business_error(ErrorCode.FORBIDDEN, f'无权限访问：{reason}'))), 403


def require_perm(permission):
    """视图保护装饰器：要求当前用户持有指定权限。

    - 未登录 → 401（code 4002）
    - RBAC_ENABLED=false → 退化为仅校验登录（放行）
    - 已登录但缺权限 → 403（code 4005）+ 审计 authz.check(denied)

    API Key 身份（拦截器经 X-API-KEY 认证、request.info['auth_via']=='api_key'、
    无 uid）：权限检查改走 Key 的 scopes；RBAC 关闭时同样退化为"仅登录校验"。
    机器接口如需**只**接受 API Key（拒绝用户 Token），用 @require_api_key。
    """
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            uid, username = _resolve_current_user()
            if uid is None:
                info = getattr(request, 'info', None) or {}
                if info.get('auth_via') == 'api_key':
                    if not config.rbac_enabled:
                        return func(*args, **kwargs)
                    scopes = info.get('api_key_scopes') or []
                    if not any(permission_matches(g, permission) for g in scopes):
                        return _forbidden_response(None, info.get('api_key_name'),
                                                   permission)
                    return func(*args, **kwargs)
                return _unauthorized_response()
            if not config.rbac_enabled:
                return func(*args, **kwargs)
            if not RBACService.has_permission(uid, permission):
                return _forbidden_response(uid, username, permission)
            return func(*args, **kwargs)
        return wrapper
    return decorator


def require_roles(*roles):
    """视图保护装饰器：要求当前用户持有任一指定角色（语义同 require_perm）"""
    if not roles:
        raise ValueError('require_roles 至少需要一个角色名')

    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            uid, username = _resolve_current_user()
            if uid is None:
                info = getattr(request, 'info', None) or {}
                if info.get('auth_via') == 'api_key':
                    # API Key 持 scopes 而非角色——按角色的接口请改用
                    # @require_perm（scopes 语法）或 @require_api_key
                    return _forbidden_response(
                        None, info.get('api_key_name'),
                        ','.join(roles) + '（角色不适用 API Key）')
                return _unauthorized_response()
            if not config.rbac_enabled:
                return func(*args, **kwargs)
            user_roles = set(RBACService.roles_of(uid))
            if not (user_roles & set(roles)):
                return _forbidden_response(uid, username, ','.join(roles))
            return func(*args, **kwargs)
        return wrapper
    return decorator


# ------------------------- 装配 -------------------------


def init_rbac(app, cfg=None):
    """把 RBAC 装配到指定 app（RBAC_ENABLED=false 时不注册任何钩子）。

    启动期行为（fail-fast，与认证模块同策略）：
      - RBAC_ENABLED=true 但 AUTH_ENABLED=false → RuntimeError（权限检查依赖已认证用户）
      - AUTH_STORE=sqlalchemy 漏配 URI → RuntimeError
    然后确保内置角色存在（admin=['*']、默认角色=[]，幂等），并把 store 预置到
    app.extensions（消除首次并发请求的建店竞态）。
    """
    cfg = cfg if cfg is not None else config
    if not cfg.rbac_enabled:
        return
    if not cfg.auth_enabled:
        raise RuntimeError('RBAC_ENABLED=true 依赖 AUTH_ENABLED=true'
                           '（权限检查作用于已认证用户），请先开启全局认证')
    if cfg.rbac_default_role == cfg.rbac_admin_role:
        # 同名时 ensure_role 只会创建一份（admin 的 '*' 权限），之后每个新用户
        # 注册都直接拿到超管权限——配置错误，启动期拦下
        raise RuntimeError('RBAC_DEFAULT_ROLE 与 RBAC_ADMIN_ROLE 不能是同一个角色名'
                           f'（当前均为 {cfg.rbac_admin_role!r}：新用户会直接获得 admin 权限）')
    try:
        store = RBACService._build_store(cfg)
    except RuntimeError as e:
        raise RuntimeError(f'RBAC 模块初始化失败：{e}') from e
    app.extensions[_RBAC_STORE_EXT_KEY] = store
    # 内置角色：admin 持有通配权限；默认角色供新用户自动授予（均已存在时幂等跳过）
    store.ensure_role(cfg.rbac_admin_role, ['*'], True)
    store.ensure_role(cfg.rbac_default_role, [], True)
    Logger.info(f'RBAC module: enabled (admin={cfg.rbac_admin_role}, '
                f'default={cfg.rbac_default_role}, store={cfg.auth_store})')


# 供测试隔离：重置进程默认 store（app 上下文内的 per-app store 不受影响）
def _reset_process_store():
    RBACService._store = None
