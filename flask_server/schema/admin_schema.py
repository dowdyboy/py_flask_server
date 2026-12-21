from marshmallow import Schema, fields

# 管理控制台数据接口的入参 Schema（controller/admin_controller.py 使用）


class DeadLetterQuerySchema(Schema):
    """死信列表查询参数"""
    limit = fields.Integer(load_default=20, validate=lambda v: 1 <= v <= 200,
                           metadata={'description': '返回条数上限（1-200，最新在前）'})
