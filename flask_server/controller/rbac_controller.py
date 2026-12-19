"""RBAC 角色与权限管理接口。

- GET    /api/v1/rbac/roles               角色列表（名称 → 权限 + 是否内置）
- POST   /api/v1/rbac/roles               创建/更新自定义角色
- DELETE /api/v1/rbac/roles/<name>        删除自定义角色（连同用户关联）
- GET    /api/v1/rbac/users/<uid>/roles        用户的角色列表
- PUT    /api/v1/rbac/users/<uid>/roles        整体替换用户的角色集合
- GET    /api/v1/rbac/users/<uid>/permissions  用户的有效权限（调试用）

授权：全部端点要求权限 'rbac:manage'（内置 admin 角色的 '*' 自动覆盖；也可把
'rbac:manage' 授予自定义角色实现委托管理）。RBAC_ENABLED=false 时退化为仅校验登录。

鉴权跟随全局约定：AUTH_ENABLED=true 时拦截器先要求有效 token；本模块再叠加权限检查。
"""

from flask.views import MethodView
from flask_smorest import Blueprint

from ..component.auth import AuthService
from ..component.rbac import RBACService, require_perm
from ..schema import GraceResultSchema, RoleAssignSchema, RoleCreateSchema
from ..util import GraceResult

blp = Blueprint('rbac', 'rbac', url_prefix='/api/v1/rbac',
                description='RBAC 角色与权限管理（需要 rbac:manage 权限）')

_SECURITY_DOC: dict = {'security': [{'XAuthToken': []}]}


def _user_not_found(uid):
    """uid 存在性检查：用户不存在时返回错误响应（400），存在返回 None。

    防止给不存在的用户创建悬挂的角色关联（关联表无外键约束，悬挂记录不会
    被级联清理，还会让"该用户有哪些角色"的查询产生误导）。
    """
    if AuthService.get_user_by_uid(uid) is None:
        return GraceResult.param_error(data=f'用户 {uid} 不存在'), 400
    return None


@blp.route('/roles')
class RoleListView(MethodView):
    @blp.response(200, GraceResultSchema)
    @blp.doc(**_SECURITY_DOC)
    @blp.alt_response(401, schema=GraceResultSchema, description='未登录（code 4002）')
    @blp.alt_response(403, schema=GraceResultSchema, description='缺少 rbac:manage 权限（code 4005）')
    @require_perm('rbac:manage')
    def get(self):
        """角色列表：{角色名: {permissions: [...], is_builtin: bool}}"""
        return GraceResult.ok(RBACService.list_roles())

    @blp.arguments(RoleCreateSchema)
    @blp.response(200, GraceResultSchema)
    @blp.doc(**_SECURITY_DOC)
    @blp.alt_response(400, schema=GraceResultSchema, description='名称/权限格式非法或试图覆盖内置角色')
    @blp.alt_response(401, schema=GraceResultSchema, description='未登录（code 4002）')
    @blp.alt_response(403, schema=GraceResultSchema, description='缺少 rbac:manage 权限（code 4005）')
    @require_perm('rbac:manage')
    def post(self, data):
        """创建或更新自定义角色（内置角色不可覆盖）"""
        created, err = RBACService.register_role(data['name'], data['permissions'])
        if err is not None:
            return GraceResult.param_error(data=err), 400
        return GraceResult.ok({'name': data['name'], 'created': created})


@blp.route('/roles/<string:name>')
class RoleDetailView(MethodView):
    @blp.response(200, GraceResultSchema)
    @blp.doc(**_SECURITY_DOC)
    @blp.alt_response(400, schema=GraceResultSchema, description='内置角色不可删除 / 角色不存在')
    @blp.alt_response(401, schema=GraceResultSchema, description='未登录（code 4002）')
    @blp.alt_response(403, schema=GraceResultSchema, description='缺少 rbac:manage 权限（code 4005）')
    @require_perm('rbac:manage')
    def delete(self, name):
        """删除自定义角色（连同用户-角色关联；内置角色拒绝删除）"""
        ok, err = RBACService.delete_role(name)
        if not ok:
            return GraceResult.param_error(data=err), 400
        return GraceResult.ok()


@blp.route('/users/<string:uid>/roles')
class UserRolesView(MethodView):
    @blp.response(200, GraceResultSchema)
    @blp.doc(**_SECURITY_DOC)
    @blp.alt_response(400, schema=GraceResultSchema, description='用户不存在（code 1001）')
    @blp.alt_response(401, schema=GraceResultSchema, description='未登录（code 4002）')
    @blp.alt_response(403, schema=GraceResultSchema, description='缺少 rbac:manage 权限（code 4005）')
    @require_perm('rbac:manage')
    def get(self, uid):
        """用户的角色列表"""
        missing = _user_not_found(uid)
        if missing is not None:
            return missing
        return GraceResult.ok({'uid': uid, 'roles': RBACService.roles_of(uid)})

    @blp.arguments(RoleAssignSchema)
    @blp.response(200, GraceResultSchema)
    @blp.doc(**_SECURITY_DOC)
    @blp.alt_response(400, schema=GraceResultSchema, description='角色名不存在 / 用户不存在')
    @blp.alt_response(401, schema=GraceResultSchema, description='未登录（code 4002）')
    @blp.alt_response(403, schema=GraceResultSchema, description='缺少 rbac:manage 权限（code 4005）')
    @require_perm('rbac:manage')
    def put(self, data, uid):
        """整体替换用户的角色集合（空列表 = 清空；全部角色必须已存在）"""
        missing = _user_not_found(uid)
        if missing is not None:
            return missing
        try:
            RBACService.replace_roles(uid, data['roles'])
        except ValueError as e:
            return GraceResult.param_error(data=str(e)), 400
        return GraceResult.ok({'uid': uid, 'roles': RBACService.roles_of(uid)})


@blp.route('/users/<string:uid>/permissions')
class UserPermissionsView(MethodView):
    @blp.response(200, GraceResultSchema)
    @blp.doc(**_SECURITY_DOC)
    @blp.alt_response(400, schema=GraceResultSchema, description='用户不存在（code 1001）')
    @blp.alt_response(401, schema=GraceResultSchema, description='未登录（code 4002）')
    @blp.alt_response(403, schema=GraceResultSchema, description='缺少 rbac:manage 权限（code 4005）')
    @require_perm('rbac:manage')
    def get(self, uid):
        """用户的有效权限集合（各角色权限的并集，调试/排障用）"""
        missing = _user_not_found(uid)
        if missing is not None:
            return missing
        return GraceResult.ok({'uid': uid,
                              'permissions': sorted(RBACService.permissions_of(uid))})
