"""审计日志查询接口（只读）。

- GET /api/v1/audit/logs   分页查询审计记录（支持 action/username/result/时间范围过滤）

授权：需要权限 'audit:read'（内置 admin 角色的 '*' 自动覆盖）。
RBAC_ENABLED=false 时退化为仅校验登录（与 RBAC 管理接口同策略）。

存储：审计落库需要配置 SQLALCHEMY_URI（并迁移建 audit_log 表）；
未配置数据库时本接口返回 503 + 明确原因（审计事件本身降级为结构化日志，不丢）。
"""

from datetime import datetime

from flask.views import MethodView
from flask_smorest import Blueprint

from ..component.audit import AuditService
from ..component.rbac import require_perm
from ..schema import AuditLogQuerySchema, GraceResultSchema
from ..util import ErrorCode, GraceResult

blp = Blueprint('audit', 'audit', url_prefix='/api/v1/audit',
                description='安全审计日志（只读，需要 audit:read 权限）')


def _parse_iso(value, field):
    """解析 ISO 8601 时间参数；非法返回 None（调用方映射 400）。

    两处健壮性处理：
      - 'Z' 后缀（UTC 表示）转为 '+00:00'——Python 3.10（本项目最低支持版本）的
        datetime.fromisoformat 不识别 Z，3.11+ 才支持；统一转换两个版本行为一致；
      - 带时区的解析结果转为本地 naive 时间——audit_log.create_time 用
        datetime.now() 写入（本地 naive），aware 时间直接与 naive 列比较会报错
        或静默过滤错行；astimezone() 转到系统本地时区后去掉 tzinfo 即对齐。
    """
    if not value:
        return None, None
    text = value.strip()
    if text.endswith(('Z', 'z')):
        text = text[:-1] + '+00:00'
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None, f'{field} 不是合法的 ISO 8601 时间（示例 2026-12-01T00:00:00）'
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed, None


@blp.route('/logs')
class AuditLogView(MethodView):
    @blp.arguments(AuditLogQuerySchema, location='query')
    @blp.response(200, GraceResultSchema)
    @blp.doc(security=[{'XAuthToken': []}])
    @blp.alt_response(400, schema=GraceResultSchema, description='时间参数非法')
    @blp.alt_response(401, schema=GraceResultSchema, description='未登录（code 4002）')
    @blp.alt_response(403, schema=GraceResultSchema, description='缺少 audit:read 权限（code 4005）')
    @blp.alt_response(503, schema=GraceResultSchema, description='审计存储未配置数据库（code 5030）')
    @require_perm('audit:read')
    def get(self, query):
        """分页查询审计记录，响应体与分页工具同形：{items, page, per_page, total, pages}"""
        start_time, err1 = _parse_iso(query.get('start_time'), 'start_time')
        if err1:
            return GraceResult.param_error(data=err1), 400
        end_time, err2 = _parse_iso(query.get('end_time'), 'end_time')
        if err2:
            return GraceResult.param_error(data=err2), 400
        try:
            items, total = AuditService.query(
                action=query.get('action'), username=query.get('username'),
                result=query.get('result'), start_time=start_time, end_time=end_time,
                page=query.get('page', 1), per_page=query.get('per_page', 20),
            )
        except RuntimeError as e:
            # 数据库未配置：审计事件没有丢（降级为日志），但查询不可用
            return GraceResult.business_error(ErrorCode.DEPENDENCY_NOT_READY, str(e)), 503
        per_page = query.get('per_page', 20)
        return GraceResult.ok({
            'items': items, 'page': query.get('page', 1), 'per_page': per_page,
            'total': total, 'pages': (total + per_page - 1) // per_page if per_page else 0,
        })
