from marshmallow import Schema, fields

# API Key 管理接口的入参 Schema（controller/api_key_controller.py 使用）


class ApiKeyCreateSchema(Schema):
    """创建 API Key 入参"""
    name = fields.String(required=True,
                         metadata={'description': 'Key 名称（1-64 字符，不含空白，唯一）'})
    scopes = fields.List(fields.String(), load_default=list,
                         metadata={'description': "权限列表，元素形如 'resource:action'；"
                                                  "通配仅支持 '*' 或 '前缀:*'（同 RBAC 权限语法）"})
    expires_days = fields.Integer(load_default=None,
                                  metadata={'description': '有效天数（1-3650；不传 = 永不过期）'})
