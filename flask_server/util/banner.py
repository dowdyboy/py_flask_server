# 启动 banner 与生产配置自检
# 供 server.py / wsgi.py / wsgi_gunicorn.py 入口调用（print 到控制台，不进日志文件）

from ..config import config


def _status(enabled, extra=''):
    return f'ON {extra}'.strip() if enabled else 'OFF'


def build_banner():
    """构建启动摘要（不依赖运行时，纯字符串列表）"""
    lines = [
        '┌───────────────────────────── Flask Server ─────────────────────────────┐',
        f'  APP_ENV    : {config.app_env}',
        f'  LISTEN     : http://{config.host}:{config.port}',
        f'  API DOCS   : http://{config.host}:{config.port}{config.api_docs_url}',
        f'  DATABASE   : {_db_desc()}',
        f'  REDIS      : {_status(config.redis_url is not None)}',
        f'  AUTH       : {_status(config.auth_enabled, f"store={config.auth_store}")}',
        f'  RBAC       : {_status(config.rbac_enabled, f"default={config.rbac_default_role}")}',
        f'  AUDIT      : {_status(config.audit_enabled, f"retention={config.audit_retention_days}d")}',
        f'  METRICS    : {_status(config.metrics_enabled, "/metrics")}',
        f'  RATE LIMIT : {_status(config.rate_limit_enabled, f"{config.rate_limit_per_minute}/min per IP+path store={config.rate_limit_store}")}',
        f'  SOCKETIO   : {_status(config.socketio_enabled, f"async={config.socketio_async_mode}")}',
        f'  TCP        : {_status(config.tcp_enabled, f"{config.tcp_host}:{config.tcp_port}")}',
        f'  UDP        : {_status(config.udp_enabled, f"{config.udp_host}:{config.udp_port}")}',
        f'  MQTT       : {_status(config.mqtt_enabled, f"{config.mqtt_host}:{config.mqtt_port}")}',
        f'  STORAGE    : {config.storage_backend}',
        f'  TASK QUEUE : {_task_queue_desc()}',
        f'  SCHEDULER  : {_scheduler_desc()}',
        '└────────────────────────────────────────────────────────────────────────┘',
    ]
    return lines


def _scheduler_desc():
    """调度器摘要：内嵌模式与执行方式（独立进程由 scripts/scheduler.py 自行打印）"""
    if config.scheduler_embedded:
        return f'ON embedded mode={config.scheduler_execution} grace={config.scheduler_misfire_grace}s'
    return 'OFF (standalone: scripts/scheduler.py)'


def _task_queue_desc():
    """任务队列摘要：后端 + 队列名（+ 是否内嵌 worker）"""
    backend = 'redis' if config.redis_url else 'memory'
    desc = f'stream={config.task_queue_stream} backend={backend}'
    if config.task_worker_embedded:
        desc += ' embedded-worker'
    return desc


def _db_desc():
    if config.sqlalchemy_uri:
        from flask_server.util import CommonUtil
        return f'SQLAlchemy ({CommonUtil.mask_uri(config.sqlalchemy_uri)})'
    if config.db_file_path:
        return f'SQLite ({config.db_file_path})'
    # 注意措辞：未配置数据库时并没有"内存数据库"，只是 SQLAlchemy 未初始化
    return 'not configured (SQLAlchemy disabled)'


def check_production_config(worker_num=None):
    """生产环境配置自检：返回警告列表。

    仅 `APP_ENV=development` 视为非生产并返回空列表。`staging` 与未知取值
    （未知值会回退 development 预设，但 `app_env` 仍保留原字符串）都会输出生产告警。
    `production` / `staging` 的差异只在预设档，自检项对两者同样适用。

    Args:
        worker_num (int, optional): 实际部署的 worker 数（由入口显式传入）。
            为 None 时按 WORKER_NUM 显式配置判定（未配置视为单 worker），
            避免 waitress 等单进程入口产生多 worker 误报。
    """
    if config.app_env == 'development':
        return []
    warnings = []
    if config.secret_key_is_default:
        warnings.append('SECRET_KEY 仍为模板默认值，生产环境必须设置强密钥')
    if config.cors_origins == '*':
        warnings.append('CORS_ORIGINS=* 允许任意来源跨域，建议收紧为具体域名')
    if config.debug:
        warnings.append('DEBUG=true 已开启（生产环境建议关闭）')
    if config.host == '127.0.0.1':
        warnings.append('SERVER_HOST=127.0.0.1 仅本机可访问，请确认是否置于反向代理之后')
    if _multi_worker(worker_num) and config.redis_url is None:
        warnings.append('多 worker 部署未配置 REDIS_URL：memory_cache/限流计数/认证 token 为进程内，'
                        '多实例间数据不一致（如登录后 token 在另一 worker 失效），建议配置 REDIS_URL')
    if _multi_worker(worker_num) and config.auth_enabled and config.auth_store == 'memory':
        warnings.append('AUTH_ENABLED=true 且 AUTH_STORE=memory：用户表为进程内，多 worker 下'
                        '注册/登录数据不一致（A worker 注册的用户在 B worker 登录失败），'
                        '建议 AUTH_STORE=sqlalchemy 持久化用户数据')
    if config.auth_enabled and not config.rate_limit_enabled:
        # 防爆破锁定是按 (用户名, IP) 隔离的（避免他人故意打错密码锁死账号），
        # 代价是单个 IP 可以换着用户名试探、每个用户名白试 N 次——没有全局限流时
        # 撞库只受 PBKDF2 的 CPU 成本约束。此处提示补上限流或前置 WAF。
        warnings.append('AUTH_ENABLED=true 但 RATE_LIMIT_ENABLED=false：登录接口没有全局限流'
                        '（防爆破锁定按 用户名+IP 隔离，单个 IP 仍可轮换用户名试探），'
                        '建议开启 RATE_LIMIT_ENABLED 或在前置网关做限流')
    if config.auth_enabled and config.auth_store == 'sqlalchemy' and not config.sqlalchemy_uri:
        warnings.append('AUTH_STORE=sqlalchemy 但未配置 SQLALCHEMY_URI：应用启动会直接失败'
                        '（这是有意的 fail-fast；请配置数据库或改用 AUTH_STORE=memory）')
    if config.rate_limit_enabled and config.rate_limit_store == 'redis' and not config.redis_url:
        warnings.append('RATE_LIMIT_STORE=redis 但未配置 REDIS_URL：限流计数会退化为进程内内存，'
                        '多实例/多 worker 下实际配额是单实例的 N 倍')
    if _multi_worker(worker_num) and (config.tcp_enabled or config.udp_enabled
                                       or config.mqtt_enabled):
        warnings.append('TCP/UDP/MQTT 协议服务器每进程绑定同一端口：多 worker 部署会端口冲突，'
                        '请设置 WORKER_NUM=1 或将协议服务器独立进程部署')
    if _multi_worker(worker_num) and config.log_to_file:
        warnings.append('多 worker 写同一日志文件存在轮转竞态（可能丢行/损坏），'
                        '建议 LOG_FILE_PATH= 禁用文件日志改用容器日志采集')
    if config.task_worker_embedded and not config.redis_url and _multi_worker(worker_num):
        warnings.append('TASK_WORKER_EMBEDDED=true 且未配置 REDIS_URL：进程内内存队列只在'
                        '"入队的那个进程"可见，多 worker 下任务不会被消费；'
                        '请配置 REDIS_URL 并独立运行 scripts/worker.py')
    if config.scheduler_embedded and not config.redis_url and _multi_worker(worker_num):
        warnings.append('SCHEDULER_EMBEDDED=true 且未配置 REDIS_URL：触发锁依赖 Redis 去重，'
                        '无锁时每个 worker 都会独立触发全部定时任务（重复执行）；'
                        '请配置 REDIS_URL，或改为独立进程运行 scripts/scheduler.py')
    if config.scheduler_embedded and config.scheduler_execution == 'queue' and not config.redis_url:
        warnings.append('SCHEDULER_EMBEDDED=true 且 SCHEDULER_EXECUTION=queue 但未配置 REDIS_URL：'
                        'queue 模式依赖 Redis 入队，内嵌调度器会启动失败并降级为不启动')
    if config.rbac_enabled and config.auth_store == 'memory' and _multi_worker(worker_num):
        warnings.append('RBAC_ENABLED=true 且 AUTH_STORE=memory：角色分配为进程内，多 worker 下'
                        'A worker 授予的角色在 B worker 不存在（权限判定不一致），'
                        '建议 AUTH_STORE=sqlalchemy 持久化用户与角色数据')
    if config.storage_backend == 's3' and not config.s3_bucket:
        warnings.append('STORAGE_BACKEND=s3 但未配置 S3_BUCKET：首次对象存储操作将失败'
                        '（fail-fast）；请配置 S3_BUCKET 及端点/凭据')
    if config.mqtt_enabled:
        # amqtt 缺失时协议服务器启动即失败（fail-fast）；gunicorn 单 worker 下该异常
        # 已被 post_worker_init 兜住（不崩溃循环），但 broker 不会监听——提前告警
        from flask_server.module.mqtt_server import _AMQTT_AVAILABLE
        if not _AMQTT_AVAILABLE:
            warnings.append('MQTT_ENABLED=true 但可选依赖 amqtt 未安装：协议服务器启动将失败'
                            '（pip install amqtt 或 pip install ".[mqtt]"）')
    if _multi_worker(worker_num) and config.snowflake_worker_id is None:
        # worker_id 派生只有 32 个槽，撞号概率按生日问题上升：2 副本≈3%、4 副本≈18%、
        # 8 副本≈61%。撞号且同毫秒发号 → 完全相同的 ID → 主键冲突/覆盖。
        warnings.append('多 worker/多副本部署未显式配置 SNOWFLAKE_WORKER_ID：默认按 '
                        '(crc32(hostname)+pid) % 32 派生，只有 32 个槽位（4 副本撞号概率≈18%，'
                        '8 副本≈61%），同毫秒发号可能生成重复 ID。请为每个副本配置不同的 '
                        'SNOWFLAKE_WORKER_ID（0-31），或改用 KeyGenerator.generate_uuid7()')
    return warnings


def _multi_worker(worker_num=None):
    """是否多 worker 部署（gunicorn 场景；worker_num 由入口显式传入时以其为准）。

    未显式传入时按 WORKER_NUM 判定（默认 1）——waitress（wsgi.py）为单进程
    多线程，不应触发多 worker 告警；gunicorn 入口会传入实际 worker 数。
    """
    if worker_num is not None:
        return worker_num > 1
    from flask_server.config import _parse_worker_num
    return _parse_worker_num(default=1) > 1


def print_startup_banner(worker_num=None):
    """打印启动 banner + 生产自检警告。

    Args:
        worker_num (int, optional): 实际部署的 worker 数（gunicorn 等入口传入）。
    """
    for line in build_banner():
        print(line)
    for warning in check_production_config(worker_num=worker_num):
        print(f'  [WARN] {warning}')
