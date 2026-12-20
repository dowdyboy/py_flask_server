"""API Key 管理接口（创建 / 列表 / 撤销）。

- POST   /api/v1/api-keys               创建（**明文仅本次响应返回，不入库**）
- GET    /api/v1/api-keys               列表（无明文；含已撤销/过期的完整状态）
- DELETE /api/v1/api-keys/<int:key_id>  撤销（幂等：已撤销/不存在 → 400）

授权：全部端点要求权限 'api-key:manage'（内置 admin 角色的 '*' 自动覆盖；也可把
该权限授予自定义角色实现委托管理）。RBAC_ENABLED=false 时退化为仅校验登录。
鉴权跟随全局约定：AUTH_ENABLED=true 时拦截器先要求有效 token/Key；本模块再叠加
权限检查（注意：管理接口用 X-AUTH-TOKEN 用户身份，X-API-KEY 身份没有 uid，
require_perm 会走 Key scopes 分支——'api-key:manage' 需授予对应 scope 才能用
Key 管理 Key，通常用 admin 用户 Token 管理）。
"""

from flask.views import MethodView
from flask_smorest import Blueprint

from ..component.api_key import ApiKeyService
from ..component.rbac import require_perm
from ..schema import GraceResultSchema, ApiKeyCreateSchema
from ..util import GraceResult

blp = Blueprint('api_key', 'api_key', url_prefix='/api/v1/api-keys',
                description='API Key 管理（需要 api-key:manage 权限）')

_SECURITY_DOC: dict = {'security': [{'XAuthToken': []}]}


@blp.route('')
class ApiKeyListView(MethodView):
    @blp.arguments(ApiKeyCreateSchema)
    @blp.response(200, GraceResultSchema)
    @blp.doc(**_SECURITY_DOC)
    @blp.alt_response(400, schema=GraceResultSchema,
                      description='名称非法/重复、scope 非法、expires_days 越界')
    @blp.alt_response(401, schema=GraceResultSchema, description='未登录（code 4002）')
    @blp.alt_response(403, schema=GraceResultSchema,
                      description='缺少 api-key:manage 权限（code 4005）')
    @require_perm('api-key:manage')
    def post(self, data):
        """创建 API Key：响应中的 key 字段为**唯一一次**的明文展示"""
        try:
            record, plaintext = ApiKeyService.create(
                data['name'], scopes=data.get('scopes') or [],
                expires_days=data.get('expires_days'))
        except ValueError as e:
            return GraceResult.param_error(data=str(e)), 400
        # 创建者标识：用户身份取 username；API Key 身份取 Key 名（审计友好）
        from flask import request
        created_by = (getattr(request, 'info', None) or {}).get('username') \
            or (getattr(request, 'info', None) or {}).get('api_key_name')
        return GraceResult.ok({
            'key_id': record.id,
            'name': record.name,
            'key': plaintext,          # 明文仅此一次；后续列表/校验都不返回
            'scopes': record.scopes,
            'expires_at': record.expires_at.isoformat() if record.expires_at else None,
            'created_by': created_by,
        })

    @blp.response(200, GraceResultSchema)
    @blp.doc(**_SECURITY_DOC)
    @blp.alt_response(401, schema=GraceResultSchema, description='未登录（code 4002）')
    @blp.alt_response(403, schema=GraceResultSchema,
                      description='缺少 api-key:manage 权限（code 4005）')
    @require_perm('api-key:manage')
    def get(self):
        """全部 Key 的状态列表（无明文）"""
        return GraceResult.ok({'items': [r.to_dict() for r in ApiKeyService.list_keys()]})


@blp.route('/<int:key_id>')
class ApiKeyDetailView(MethodView):
    @blp.response(200, GraceResultSchema)
    @blp.doc(**_SECURITY_DOC)
    @blp.alt_response(400, schema=GraceResultSchema, description='Key 不存在')
    @blp.alt_response(401, schema=GraceResultSchema, description='未登录（code 4002）')
    @blp.alt_response(403, schema=GraceResultSchema,
                      description='缺少 api-key:manage 权限（code 4005）')
    @require_perm('api-key:manage')
    def delete(self, key_id):
        """撤销 Key（立即生效：verify 对已撤销 Key 一律拒绝）"""
        if not ApiKeyService.revoke(key_id):
            return GraceResult.param_error(data=f'API Key {key_id} 不存在'), 400
        return GraceResult.ok()
