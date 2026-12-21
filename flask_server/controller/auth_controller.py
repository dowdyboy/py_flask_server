from flask.views import MethodView
from flask import request, g
from flask_smorest import Blueprint
from ..config import config
from ..util import GraceResult, CommonUtil, Logger, ErrorCode
from ..schema import GraceResultSchema
from ..schema.auth_schema import (
    AuthRegisterSchema, AuthLoginSchema, AuthRefreshSchema, AuthChangePasswordSchema,
)
from ..component.auth import AuthService, login_required

# 认证接口（注册/登录/登出/刷新令牌/当前用户）
# 默认使用内存用户存储（AUTH_STORE=memory）；配置 AUTH_STORE=sqlalchemy + DB 后持久化
# AUTH_ENABLED=true 时本模块外的 /api/ 路径需要 X-AUTH-TOKEN

blp = Blueprint('auth', 'auth', url_prefix='/api/v1/auth', description='认证接口')


@blp.route('/register')
class RegisterView(MethodView):
    @blp.arguments(AuthRegisterSchema)
    @blp.response(200, GraceResultSchema)
    @blp.alt_response(400, schema=GraceResultSchema, description='用户名已存在（code 4001）')
    @blp.alt_response(422, schema=GraceResultSchema, description='参数校验失败')
    def post(self, data):
        """注册用户"""
        try:
            uid = AuthService.register(data['username'], data['password'])
        except ValueError:
            return GraceResult.business_error(ErrorCode.AUTH_INVALID, '用户名已存在'), 400
        return GraceResult.ok({'uid': uid})


@blp.route('/login')
class LoginView(MethodView):
    @blp.arguments(AuthLoginSchema)
    @blp.response(200, GraceResultSchema)
    @blp.alt_response(401, schema=GraceResultSchema, description='用户名或密码错误（code 4001）')
    @blp.alt_response(429, schema=GraceResultSchema,
                      description='失败次数过多已临时锁定（code 4003，响应头含 Retry-After）')
    @blp.alt_response(503, schema=GraceResultSchema,
                      description='登录成功但会话存储不可读（code 4002，缓存降级场景）')
    @blp.alt_response(422, schema=GraceResultSchema, description='参数校验失败')
    def post(self, data):
        """登录，返回 access token + refresh token"""
        # 传入真实来源 IP：防爆破锁定按 (用户名, IP) 隔离，避免他人故意打错密码
        # 把受害者账号锁死（锁定型 DoS）
        tokens, err = AuthService.login(
            data['username'], data['password'],
            client_ip=CommonUtil.get_real_ip(request, config.trusted_proxies),
        )
        if err == 'locked':
            # 锁定期间重试没有意义：告诉客户端"还要等多久"（锁定剩余秒数），
            # 而不是完整锁定窗口——否则锁定第 299 秒被拒的客户端会被告知再等 300s。
            remaining = AuthService.login_lock_remaining(
                data['username'],
                client_ip=CommonUtil.get_real_ip(request, config.trusted_proxies),
            )
            g.retry_after = remaining or config.auth_login_lock_seconds
            return GraceResult.business_error(ErrorCode.LOGIN_LOCKED, '失败次数过多，请稍后再试'), 429
        if tokens is None:
            return GraceResult.business_error(ErrorCode.AUTH_INVALID, '用户名或密码错误'), 401
        access, refresh = tokens
        user = AuthService.get_user_by_token(access)
        if user is None:
            # 令牌刚写入却读不出来（缓存降级/写入失败）：不能对 None 取属性 → 500
            Logger.error(f'login succeeded but session unreadable for username={data["username"]}')
            return GraceResult.business_error(ErrorCode.UNAUTHORIZED, '会话不可用，请重试'), 503
        return GraceResult.ok({
            'token': access,
            'refresh_token': refresh,
            'uid': user.uid,
            'username': user.username,
        })


@blp.route('/refresh')
class RefreshView(MethodView):
    @blp.arguments(AuthRefreshSchema)
    @blp.response(200, GraceResultSchema)
    @blp.alt_response(401, schema=GraceResultSchema,
                      description='refresh_token 无效/已使用/已过期（code 4002）')
    @blp.alt_response(422, schema=GraceResultSchema, description='参数校验失败')
    def post(self, data):
        """用 refresh_token 换取新令牌（旧 refresh 作废，单次使用）"""
        tokens = AuthService.refresh_access_token(data['refresh_token'])
        if tokens is None:
            return GraceResult.business_error(ErrorCode.UNAUTHORIZED, 'refresh_token 无效或已过期'), 401
        access, new_refresh = tokens
        user = AuthService.get_user_by_token(access)
        if user is None:
            # 用户已被删除/存储被重置：refresh_access_token 已拦截，这里兜底竞态
            return GraceResult.business_error(ErrorCode.UNAUTHORIZED, 'refresh_token 无效或已过期'), 401
        return GraceResult.ok({
            'token': access,
            'refresh_token': new_refresh,
            'uid': user.uid,
            'username': user.username,
        })


@blp.route('/logout')
class LogoutView(MethodView):
    @blp.response(200, GraceResultSchema)
    def post(self):
        """登出（使当前 access token 失效；body 可选携带 refresh_token 一并吊销，
        否则 refresh token 到期自然失效）"""
        # 使用 request.payload（框架已归一为非 dict JSON → {}），body 可不传保持向后兼容
        payload = request.payload if isinstance(request.payload, dict) else {}
        AuthService.logout(request.headers.get('X-AUTH-TOKEN'),
                           refresh_token=payload.get('refresh_token'))
        return GraceResult.ok()


@blp.route('/password')
class ChangePasswordView(MethodView):
    @blp.arguments(AuthChangePasswordSchema)
    @blp.response(200, GraceResultSchema)
    @blp.doc(security=[{'XAuthToken': []}])
    @blp.alt_response(401, schema=GraceResultSchema,
                      description='未登录 / Token 过期 / 旧密码不正确（code 4001/4002）')
    @blp.alt_response(422, schema=GraceResultSchema, description='参数校验失败')
    @login_required
    def post(self, data):
        """修改密码（成功后该用户全部旧 access/refresh token 立即失效，需重新登录）"""
        ok, _err = AuthService.change_password(
            request.info.get('username'), data['old_password'], data['new_password'])
        if not ok:
            # 不区分"用户不存在"与"旧密码错误"，避免账号枚举
            return GraceResult.business_error(ErrorCode.AUTH_INVALID, '旧密码不正确'), 401
        return GraceResult.ok({'relogin_required': True})


@blp.route('/logout_all')
class LogoutAllView(MethodView):
    @blp.response(200, GraceResultSchema)
    @blp.doc(security=[{'XAuthToken': []}])
    @blp.alt_response(401, schema=GraceResultSchema,
                      description='未登录或 Token 已过期（code 4002）')
    @login_required
    def post(self):
        """登出所有设备：吊销该用户全部 access/refresh token"""
        AuthService.logout_all(request.info.get('uid'))
        return GraceResult.ok()


@blp.route('/me')
class MeView(MethodView):
    @blp.response(200, GraceResultSchema)
    @blp.doc(security=[{'XAuthToken': []}])
    @blp.alt_response(401, schema=GraceResultSchema,
                      description='未登录或 Token 已过期（code 4002）')
    @login_required
    def get(self):
        """当前登录用户信息（需要登录）"""
        # login_required 已校验 token 并把 uid 写入 request.info，这里直接按 uid 查询
        uid = request.info.get('uid')
        if uid is None:
            return GraceResult.business_error(ErrorCode.UNAUTHORIZED, '未登录或 Token 已过期'), 401
        user = AuthService.get_user_by_uid(uid)
        if user is None:
            return GraceResult.business_error(ErrorCode.UNAUTHORIZED, '未登录或 Token 已过期'), 401
        # 注意：只返回安全字段，绝不泄露 passwd 哈希
        data = CommonUtil.dict_map(
            CommonUtil.obj_to_dict(user), mapper_list=['uid', 'username', 'create_time'])
        # RBAC 角色/权限（RBAC_ENABLED=false 时为空列表）：管理控制台前端据此裁剪菜单。
        # 向后兼容的字段扩展：不读这两个字段的既有客户端不受影响。
        # 延迟导入 rbac 组件（与 component 内部对 auth 的延迟导入对称，避免装配期循环）
        if config.rbac_enabled:
            from ..component.rbac import RBACService
            data['roles'] = sorted(RBACService.roles_of(user.uid))
            data['permissions'] = sorted(RBACService.permissions_of(user.uid))
        else:
            data['roles'] = []
            data['permissions'] = []
        return GraceResult.ok(data)
