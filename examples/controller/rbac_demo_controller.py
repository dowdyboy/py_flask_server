"""RBAC 权限装饰器示例（flask-smorest Blueprint 风格）。

前置：.env 设置 AUTH_ENABLED=true + RBAC_ENABLED=true（RBAC 依赖认证）。

模型速览（详见 docs/rbac.md）：
  - 角色 = 权限名列表；权限串 'resource:action'，通配 '*' / 'resource:*'
  - 内置角色：admin（'*'）、RBAC_DEFAULT_ROLE（默认 'user'，空权限）
  - 第一个注册用户自动成为 admin（bootstrap）；新用户注册自动获得默认角色
  - 角色管理接口：/api/v1/rbac/roles（需 rbac:manage 权限，默认只有 admin）

本文件复制到 flask_server/controller/ 即自动注册（注意：示例用内存存储演示，
生产建议 AUTH_STORE=sqlalchemy 持久化用户与角色）。
"""

from flask.views import MethodView
from flask_smorest import Blueprint

from flask_server.component.rbac import require_perm, require_roles
from flask_server.schema import GraceResultSchema
from flask_server.util import GraceResult

blp = Blueprint('rbac_demo', 'rbac_demo', url_prefix='/api/v1/demo',
                description='RBAC 权限装饰器示例')


@blp.route('/reports')
class ReportListView(MethodView):
    """报表列表：需要 report:read 权限（admin 的 '*' 自动覆盖）"""

    @blp.response(200, GraceResultSchema)
    @blp.doc(security=[{'XAuthToken': []}])
    @blp.alt_response(401, schema=GraceResultSchema, description='未登录（code 4002）')
    @blp.alt_response(403, schema=GraceResultSchema, description='缺权限（code 4005）')
    @require_perm('report:read')
    def get(self):
        return GraceResult.ok({'items': [], 'note': '接入你的业务查询'})


@blp.route('/reports/<int:report_id>')
class ReportDetailView(MethodView):
    """报表修改：需要 report:write 权限。

    给运营岗建一个只有写权限的角色：
      POST /api/v1/rbac/roles  {"name": "operator", "permissions": ["report:write"]}
      PUT  /api/v1/rbac/users/<uid>/roles  {"roles": ["operator", "user"]}
    """

    @blp.response(200, GraceResultSchema)
    @blp.doc(security=[{'XAuthToken': []}])
    @blp.alt_response(401, schema=GraceResultSchema, description='未登录（code 4002）')
    @blp.alt_response(403, schema=GraceResultSchema, description='缺权限（code 4005）')
    @require_perm('report:write')
    def put(self, report_id):
        return GraceResult.ok({'report_id': report_id})


@blp.route('/audit-view')
class AuditOnlyView(MethodView):
    """按角色保护（而不按权限）：只有 admin 角色可进。

    require_roles 与 require_perm 的取舍：权限串解耦"谁能做什么"与"具体接口"，
    角色直挂更直观但改动权限要动代码；通用接口用 require_perm，
    少数强角色边界（如后台总览）用 require_roles。
    """

    @blp.response(200, GraceResultSchema)
    @blp.doc(security=[{'XAuthToken': []}])
    @require_roles('admin')
    def get(self):
        return GraceResult.ok({'note': '仅 admin 角色可见'})
