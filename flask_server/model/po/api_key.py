from flask_server.module.sqlalchemy import sqlalchemy

# API Key 持久化对象（component/api_key.py 的 sqlalchemy 存储模式使用）
# 启用方式：配置 SQLALCHEMY_URI + AUTH_STORE=sqlalchemy + API_KEYS_ENABLED=true，然后：
#   flask db migrate -m "create api_key table" && flask db upgrade
# 未配置数据库时导入本文件不会报错（占位实现），配置后自动切换为真实 ORM 模型

db = sqlalchemy()

if db is not None:
    class ApiKeyPO(db.Model):   # type: ignore[name-defined]
        """API Key：name → SHA-256 哈希（明文只在创建响应出现一次，不入库）"""
        __tablename__ = 'api_key'

        id = db.Column(db.Integer, primary_key=True, autoincrement=True)
        name = db.Column(db.String(64), nullable=False, unique=True, index=True)
        key_hash = db.Column(db.String(64), nullable=False, unique=True, index=True)
        # 权限列表（JSON 数组字符串，如 ["report:read", "user:*"]；语法同 RBAC 权限）
        scopes = db.Column(db.Text, nullable=False, default='[]')
        created_by = db.Column(db.String(128), nullable=True)
        expires_at = db.Column(db.DateTime, nullable=True)
        revoked = db.Column(db.Boolean, nullable=False, default=False)
        create_time = db.Column(db.DateTime, nullable=False)
else:
    class ApiKeyPO:   # type: ignore[no-redef]
        """未配置数据库时的占位模型；配置 SQLALCHEMY_URI 后自动切换为真实 ORM 模型"""
