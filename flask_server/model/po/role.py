from flask_server.module.sqlalchemy import sqlalchemy

# RBAC 角色与用户-角色关联持久化对象（component/rbac.py 的 sqlalchemy 存储模式使用）
# 启用方式：配置 SQLALCHEMY_URI + AUTH_STORE=sqlalchemy + RBAC_ENABLED=true，然后：
#   flask db migrate -m "create rbac tables" && flask db upgrade
# 未配置数据库时导入本文件不会报错（占位实现），配置后自动切换为真实 ORM 模型
# （惰性重绑机制见 flask_server.module.sqlalchemy.load_po）

db = sqlalchemy()

# 与 model/po/user.py 相同的"二选一"运行期切换模式：db 未就绪时定义占位类。
if db is not None:
    class RolePO(db.Model):   # type: ignore[name-defined]
        """角色：name → 权限列表（permissions 为 JSON 数组字符串，如 ["user:read", "*"]）"""
        __tablename__ = 'rbac_role'

        name = db.Column(db.String(64), primary_key=True)
        permissions = db.Column(db.Text, nullable=False)
        # 内置角色（admin / RBAC_DEFAULT_ROLE）由框架在启动时确保存在；自定义角色可经管理接口增删
        is_builtin = db.Column(db.Boolean, nullable=False, default=False)
        create_time = db.Column(db.DateTime, nullable=False)

    class UserRolePO(db.Model):   # type: ignore[name-defined]
        """用户-角色关联（多对多）；uid 对应 user 表的 uid"""
        __tablename__ = 'rbac_user_role'

        id = db.Column(db.Integer, primary_key=True, autoincrement=True)
        uid = db.Column(db.String(64), nullable=False, index=True)
        role_name = db.Column(db.String(64), nullable=False, index=True)
        create_time = db.Column(db.DateTime, nullable=False)

        __table_args__ = (
            db.UniqueConstraint('uid', 'role_name', name='uq_rbac_user_role'),
        )
else:
    class RolePO:   # type: ignore[no-redef]
        """未配置数据库时的占位模型；配置 SQLALCHEMY_URI 后自动切换为真实 ORM 模型"""

    class UserRolePO:   # type: ignore[no-redef]
        """未配置数据库时的占位模型；配置 SQLALCHEMY_URI 后自动切换为真实 ORM 模型"""
