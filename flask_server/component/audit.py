import json
import threading
import time
from datetime import datetime, timedelta

from flask import g, has_request_context

from ..config import config
from ..util import Logger

# 持久化审计日志组件
#
# 记录安全相关事件：登录成功/失败/锁定、登出、注册、改密、令牌刷新与重用检测、
# RBAC 角色变更、越权拒绝（authz.denied）等。由 auth/rbac 组件在对应动作处调用
# AuditService.record(...)，也可被业务代码直接使用。
#
# 存储后端（自动选择，无需配置）：
#   - 配置了 SQLALCHEMY_URI（init_SQLAlchemy 已执行）→ 写入 audit_log 表
#     （model/po/audit_log.py，迁移建表：flask db migrate + upgrade）；
#   - 否则 → 降级为结构化日志行（[AUDIT] 前缀，可被日志采集链路收集）。
#
# 可靠性原则：审计写入失败绝不破坏业务主流程——DB 异常记 ERROR 日志后吞掉，
# 业务请求照常返回。审计是"尽力记录"，不是事务的一部分。
#
# 保留策略：AUDIT_RETENTION_DAYS（默认 90 天，0=永不过期）。过期记录在写入时
# 惰性清理（节流：最多每小时执行一次 DELETE），不需要调度器也无需运维干预。

# 惰性清理的节流间隔（秒）：高频写入下避免每条记录都触发 DELETE
_PURGE_INTERVAL_SECONDS = 3600

# 审计结果枚举（写入 result 字段的约定值）
RESULT_SUCCESS = 'success'
RESULT_FAILURE = 'failure'
RESULT_DENIED = 'denied'
RESULT_ERROR = 'error'


def _db_available():
    """SQLAlchemy 是否已就绪（就绪则审计落库，否则走日志降级）"""
    from ..module.container import get_db
    from ..module.sqlalchemy import sqlalchemy
    return get_db(default=sqlalchemy()) is not None


def _request_context_info():
    """从当前请求上下文提取审计所需的 ip / request_id（无上下文时均为 None）。

    ip 的解析与限流/认证一致：只在请求来自可信代理时才信任 X-Forwarded-For。
    """
    ip = None
    request_id = None
    if has_request_context():
        request_id = getattr(g, 'request_id', None)
        try:
            from flask import request
            from ..util import CommonUtil
            ip = CommonUtil.get_real_ip(request, config.trusted_proxies)
        except Exception:      # 审计上下文提取失败不影响主流程
            pass
    return ip, request_id


class AuditService:
    """审计记录服务（类方法接口，与 AuthService 风格一致）。

    所有方法都是"尽力而为"：内部异常只记日志，绝不向调用方抛出——
    审计故障不能把登录/业务请求拖成 500。
    """

    # 惰性清理的节流状态（多线程写入下用锁保护）
    _last_purge_ts = 0.0
    _purge_lock = threading.Lock()

    @classmethod
    def record(cls, action, *, uid=None, username=None, resource=None,
               detail=None, result=RESULT_SUCCESS):
        """记录一条审计事件。

        Args:
            action (str): 动作标识，如 'auth.login' / 'rbac.role_assigned'
                （完整枚举见 docs/audit.md）
            uid (str, optional): 关联用户 uid（匿名事件可为 None）
            username (str, optional): 用户名（uid 不可得时用，如登录失败）
            resource (str, optional): 动作对象，如 user:123 / 权限串 / topic
            detail: 附加信息——dict 会被序列化为 JSON，str 原样记录
            result (str): success / failure / denied / error（本模块常量）
        """
        if not config.audit_enabled:
            return
        try:
            cls._record_impl(action, uid=uid, username=username, resource=resource,
                             detail=detail, result=result)
        except Exception as e:
            # 审计故障绝不影响业务：记 ERROR（含 traceback）后吞掉
            Logger.error(f'AuditService.record failed for action={action}: {e}', exc_info=True)

    @classmethod
    def _record_impl(cls, action, *, uid, username, resource, detail, result):
        ip, request_id = _request_context_info()
        if isinstance(detail, (dict, list)):
            detail = json.dumps(detail, ensure_ascii=False, default=str)
        elif detail is not None and not isinstance(detail, str):
            detail = str(detail)
        if _db_available():
            cls._write_db(action, uid=uid, username=username, resource=resource,
                          detail=detail, ip=ip, request_id=request_id, result=result)
        else:
            cls._write_log(action, uid=uid, username=username, resource=resource,
                           detail=detail, ip=ip, request_id=request_id, result=result)
        cls._maybe_purge()

    # ---------------- 存储后端 ----------------

    @classmethod
    def _write_db(cls, action, *, uid, username, resource, detail, ip, request_id, result):
        """写入 audit_log 表（事务内；失败由 record() 捕获并记日志）"""
        from ..module.sqlalchemy import load_po, sqlalchemy, sqlalchemy_trans

        @sqlalchemy_trans
        def _do():
            AuditPO = load_po('flask_server.model.po.audit_log', 'AuditPO')
            row = AuditPO(
                uid=uid, username=username, action=action, resource=resource,
                detail=detail, ip=ip, request_id=request_id, result=result,
                create_time=datetime.now(),
            )
            sqlalchemy().session.add(row)
            return None

        _do()

    @classmethod
    def _write_log(cls, action, *, uid, username, resource, detail, ip, request_id, result):
        """无数据库时的降级后端：结构化日志行（[AUDIT] 前缀便于采集/告警过滤）。

        success 记 INFO，其余（failure/denied/error）记 WARN——审计告警通常
        只关心非成功事件，级别区分让日志侧不用解析字段也能过滤。
        """
        parts = [f'action={action}', f'result={result}']
        for key, value in (('uid', uid), ('username', username), ('resource', resource),
                           ('ip', ip), ('request_id', request_id), ('detail', detail)):
            if value is not None:
                parts.append(f'{key}={value}')
        line = '[AUDIT] ' + ' '.join(parts)
        if result == RESULT_SUCCESS:
            Logger.info(line)
        else:
            Logger.warn(line)

    # ---------------- 保留策略 ----------------

    @classmethod
    def _maybe_purge(cls):
        """惰性清理过期审计记录（节流：最多 _PURGE_INTERVAL_SECONDS 一次）。

        只在数据库后端生效；AUDIT_RETENTION_DAYS<=0 表示永不过期。
        清理失败同样只记日志（不影响本次记录与业务）。
        """
        retention_days = config.audit_retention_days
        if retention_days <= 0 or not _db_available():
            return
        now = time.time()
        with cls._purge_lock:
            if now - cls._last_purge_ts < _PURGE_INTERVAL_SECONDS:
                return
            cls._last_purge_ts = now
        try:
            cls._purge(datetime.now() - timedelta(days=retention_days))
        except Exception as e:
            Logger.error(f'AuditService retention purge failed: {e}', exc_info=True)

    @classmethod
    def _purge(cls, cutoff):
        from ..module.sqlalchemy import load_po, sqlalchemy_trans

        @sqlalchemy_trans
        def _do():
            AuditPO = load_po('flask_server.model.po.audit_log', 'AuditPO')
            deleted = AuditPO.query.filter(AuditPO.create_time < cutoff).delete()
            return deleted

        deleted = _do()
        if deleted:
            Logger.info(f'AuditService retention: purged {deleted} expired audit rows')

    # ---------------- 查询（供 audit_controller 使用） ----------------

    @classmethod
    def query(cls, *, action=None, uid=None, username=None, result=None,
              start_time=None, end_time=None, page=1, per_page=20):
        """分页查询审计记录（仅数据库后端可用；返回 (items, total)）。

        items 元素为 dict（与 AuditPO 字段同名，时间转 ISO 字符串）；
        未配置数据库时抛 RuntimeError（调用方应返回明确的错误响应）。
        """
        if not _db_available():
            raise RuntimeError('审计查询需要数据库（配置 SQLALCHEMY_URI 并迁移建表 audit_log）')
        from ..module.sqlalchemy import in_app_context, load_po

        def _do():
            AuditPO = load_po('flask_server.model.po.audit_log', 'AuditPO')
            q = AuditPO.query
            if action:
                q = q.filter(AuditPO.action == action)
            if uid:
                q = q.filter(AuditPO.uid == uid)
            if username:
                q = q.filter(AuditPO.username == username)
            if result:
                q = q.filter(AuditPO.result == result)
            if start_time:
                q = q.filter(AuditPO.create_time >= start_time)
            if end_time:
                q = q.filter(AuditPO.create_time <= end_time)
            q = q.order_by(AuditPO.create_time.desc(), AuditPO.id.desc())
            page_obj = q.paginate(page=page, per_page=per_page, error_out=False)
            items = [{
                'id': row.id, 'uid': row.uid, 'username': row.username,
                'action': row.action, 'resource': row.resource, 'detail': row.detail,
                'ip': row.ip, 'request_id': row.request_id, 'result': row.result,
                'create_time': row.create_time.isoformat() if row.create_time else None,
            } for row in page_obj.items]
            return items, page_obj.total

        return in_app_context(_do)


# 供测试/初始化重置节流状态（跨用例隔离）
def _reset_purge_state():
    AuditService._last_purge_ts = 0.0
