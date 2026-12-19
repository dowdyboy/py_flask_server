from flask.views import MethodView
from flask_smorest import Blueprint
from ..factory import json_response
from ..util import GraceResult, Logger
from ..schema import GraceResultSchema, EchoSchema

Logger.info("example_controller.py loaded")

# 示例接口控制器（/hello、/api/v1/echo）——演示统一响应/参数校验/文档生成，
# 接入真实业务前建议 EXAMPLES_ENABLED=false 裁剪（controller/__init__.py 门控）。
# 探针类路由（healthz/readyz）在 health_controller.py，属部署基础设施、始终注册。


# === @app.route 风格（最简示例，无校验无文档） ===
# 这类直接挂在 app 上的路由通过模块级 register(app) 钩子装配（由 create_app 调用），
# 保证同一份代码可以为不同的 app 实例注册路由。

@json_response
def hello():
    """最简示例（统一 JSON 响应格式）"""
    return GraceResult.ok({'message': 'Hello, World!'})


def register(app):
    """把 @app.route 风格的路由挂到指定 app（endpoint 名保持 'hello' 不变）"""
    app.add_url_rule('/hello', 'hello', hello, methods=['GET'])


# === flask-smorest Blueprint 风格（推荐：参数校验 + 自动 API 文档） ===

blp = Blueprint('example', 'example', url_prefix='/api/v1', description='示例接口')


@blp.route('/echo')
class EchoView(MethodView):
    @blp.arguments(EchoSchema)
    @blp.response(200, GraceResultSchema)
    @blp.alt_response(400, schema=GraceResultSchema,
                      description='请求体不是合法 JSON（data 中给出字段级 messages）')
    @blp.alt_response(422, schema=GraceResultSchema,
                      description='参数校验失败（data 中给出字段级 messages）')
    def post(self, data):
        """回显消息（演示参数校验）"""
        return GraceResult.ok({'echo': data['message']})
