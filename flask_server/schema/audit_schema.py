from marshmallow import Schema, fields

# 审计日志查询接口的入参 Schema（controller/audit_controller.py 使用）


class AuditLogQuerySchema(Schema):
    """审计日志分页查询参数（全部可选，组合过滤）"""
    page = fields.Integer(load_default=1, validate=lambda v: v >= 1,
                          metadata={'description': '页码（从 1 开始）'})
    per_page = fields.Integer(load_default=20, validate=lambda v: 1 <= v <= 100,
                              metadata={'description': '每页条数（1-100）'})
    action = fields.String(load_default=None,
                           metadata={'description': "按动作过滤，如 'auth.login' / 'rbac.role_assigned'"})
    username = fields.String(load_default=None, metadata={'description': '按用户名过滤（精确匹配）'})
    result = fields.String(load_default=None,
                           metadata={'description': '按结果过滤：success / failure / denied / error'})
    start_time = fields.String(load_default=None,
                               metadata={'description': '起始时间（ISO 8601，如 2026-12-01T00:00:00）'})
    end_time = fields.String(load_default=None,
                             metadata={'description': '结束时间（ISO 8601）'})
