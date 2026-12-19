from marshmallow import Schema, fields

# RBAC 管理接口的入参 Schema（controller/rbac_controller.py 使用）


class RoleCreateSchema(Schema):
    """创建/更新角色入参"""
    name = fields.String(required=True, metadata={'description': '角色名（1-64 字符，不含空白）'})
    permissions = fields.List(fields.String(), required=True,
                              metadata={'description': "权限列表，元素形如 'resource:action'；通配仅支持 '*' 或 '前缀:*'"})


class RoleAssignSchema(Schema):
    """整体替换用户角色入参（语义：替换而非追加）"""
    roles = fields.List(fields.String(), required=True,
                        metadata={'description': '目标角色名列表（全部必须已存在；空列表=清空角色）'})
