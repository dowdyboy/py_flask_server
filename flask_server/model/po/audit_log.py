from flask_server.module.sqlalchemy import sqlalchemy

# 审计日志持久化对象（component/audit.py 的数据库存储模式使用）
# 启用方式：配置 SQLALCHEMY_URI（审计落库；未配置时降级为结构化日志行，见 component/audit.py），然后：
#   flask db migrate -m "create audit_log table" && flask db upgrade
# 未配置数据库时导入本文件不会报错（占位实现），配置后自动切换为真实 ORM 模型

db = sqlalchemy()

if db is not None:
    class AuditPO(db.Model):   # type: ignore[name-defined]
        """安全审计事件：登录/登出/注册/改密/RBAC 变更/越权拒绝等"""
        __tablename__ = 'audit_log'

        id = db.Column(db.Integer, primary_key=True, autoincrement=True)
        uid = db.Column(db.String(64), nullable=True, index=True)
        username = db.Column(db.String(128), nullable=True, index=True)
        # 动作标识，如 auth.login / authz.check / rbac.role_assigned
        #（完整枚举见 docs/audit.md；结果由 result 字段区分，不编码进 action）
        action = db.Column(db.String(64), nullable=False, index=True)
        # 动作对象，如 user:123 / topic/sensor/1 / 权限串（rbac:manage）
        resource = db.Column(db.String(256), nullable=True)
        # 附加信息（JSON 字符串或自由文本，勿放敏感数据——审计记录可能进入日志采集链路）
        detail = db.Column(db.Text, nullable=True)
        ip = db.Column(db.String(64), nullable=True)
        request_id = db.Column(db.String(64), nullable=True)
        # success / failure / denied / error
        result = db.Column(db.String(16), nullable=False, default='success', index=True)
        create_time = db.Column(db.DateTime, nullable=False, index=True)
else:
    class AuditPO:   # type: ignore[no-redef]
        """未配置数据库时的占位模型；配置 SQLALCHEMY_URI 后自动切换为真实 ORM 模型"""
