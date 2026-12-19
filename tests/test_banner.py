"""启动 banner 与生产自检测试"""

from flask_server import config
from flask_server.util.banner import (
    _db_desc, build_banner, check_production_config, print_startup_banner,
)


def test_build_banner_contains_key_info():
    banner = '\n'.join(build_banner())
    assert 'APP_ENV' in banner
    assert 'LISTEN' in banner
    assert '/docs' in banner
    assert 'DATABASE' in banner


def test_build_banner_reflects_config(monkeypatch):
    monkeypatch.setattr(config, 'auth_enabled', True)
    monkeypatch.setattr(config, 'rate_limit_enabled', True)
    banner = '\n'.join(build_banner())
    assert 'AUTH' in banner
    assert 'ON' in banner
    assert 'RATE LIMIT' in banner


def test_db_desc_sqlalchemy(monkeypatch):
    """_db_desc：配置 SQLALCHEMY_URI 时显示脱敏 URI"""
    monkeypatch.setattr(config, 'sqlalchemy_uri', 'mysql+pymysql://user:pass@host/db')
    monkeypatch.setattr(config, 'db_file_path', None)
    desc = _db_desc()
    assert 'SQLAlchemy' in desc
    assert 'pass' not in desc      # 密码必须脱敏


def test_db_desc_sqlite(monkeypatch):
    monkeypatch.setattr(config, 'sqlalchemy_uri', None)
    monkeypatch.setattr(config, 'db_file_path', 'storage/app.db')
    assert 'SQLite' in _db_desc()


def test_db_desc_not_configured(monkeypatch):
    monkeypatch.setattr(config, 'sqlalchemy_uri', None)
    monkeypatch.setattr(config, 'db_file_path', None)
    assert 'not configured' in _db_desc()


def test_check_production_config_dev_no_warnings():
    """development 环境不产生生产检查警告"""
    assert check_production_config() == []


def test_check_production_config_warns_on_defaults(monkeypatch):
    monkeypatch.setattr(config, 'app_env', 'production')
    monkeypatch.setattr(config, 'secret_key_is_default', True)
    monkeypatch.setattr(config, 'cors_origins', '*')
    monkeypatch.setattr(config, 'debug', False)
    monkeypatch.setattr(config, 'host', '0.0.0.0')
    warnings = check_production_config()
    assert any('SECRET_KEY' in w for w in warnings)
    assert any('CORS' in w for w in warnings)


def test_check_production_config_warns_debug_and_host(monkeypatch):
    """DEBUG=true 与 host=127.0.0.1 均产生生产告警"""
    monkeypatch.setattr(config, 'app_env', 'production')
    monkeypatch.setattr(config, 'secret_key_is_default', False)
    monkeypatch.setattr(config, 'cors_origins', ['https://app.example.com'])
    monkeypatch.setattr(config, 'debug', True)
    monkeypatch.setattr(config, 'host', '127.0.0.1')
    monkeypatch.delenv('WORKER_NUM', raising=False)
    warnings = check_production_config()
    assert any('DEBUG' in w for w in warnings)
    assert any('SERVER_HOST' in w for w in warnings)


def test_check_production_config_clean(monkeypatch):
    monkeypatch.setattr(config, 'app_env', 'production')
    monkeypatch.setattr(config, 'secret_key_is_default', False)
    monkeypatch.setattr(config, 'cors_origins', ['https://app.example.com'])
    monkeypatch.setattr(config, 'debug', False)
    monkeypatch.setattr(config, 'host', '0.0.0.0')
    monkeypatch.delenv('WORKER_NUM', raising=False)
    assert check_production_config() == []


def test_check_production_config_warns_multi_worker_without_redis(monkeypatch):
    """多 worker 未配 Redis 时告警（memory_cache 进程内不一致）"""
    monkeypatch.setattr(config, 'app_env', 'production')
    monkeypatch.setattr(config, 'secret_key_is_default', False)
    monkeypatch.setattr(config, 'cors_origins', ['https://app.example.com'])
    monkeypatch.setattr(config, 'debug', False)
    monkeypatch.setattr(config, 'host', '0.0.0.0')
    monkeypatch.setattr(config, 'redis_url', None)
    monkeypatch.setenv('WORKER_NUM', '4')
    warnings = check_production_config()
    assert any('REDIS_URL' in w for w in warnings)


def test_check_production_config_multi_worker_with_redis_ok(monkeypatch):
    """多 worker 已配 Redis 时不告警（显式雪花 worker_id：本用例只关心 Redis 一项）"""
    monkeypatch.setattr(config, 'app_env', 'production')
    monkeypatch.setattr(config, 'secret_key_is_default', False)
    monkeypatch.setattr(config, 'cors_origins', ['https://app.example.com'])
    monkeypatch.setattr(config, 'debug', False)
    monkeypatch.setattr(config, 'host', '0.0.0.0')
    monkeypatch.setattr(config, 'redis_url', 'redis://localhost:6379/0')
    monkeypatch.setattr(config, 'snowflake_worker_id', 1)
    monkeypatch.setenv('WORKER_NUM', '4')
    assert check_production_config() == []


def test_check_production_config_warns_multi_worker_log_file(monkeypatch):
    """多 worker 写同一日志文件存在轮转竞态：生产自检应告警"""
    monkeypatch.setattr(config, 'app_env', 'production')
    monkeypatch.setattr(config, 'secret_key_is_default', False)
    monkeypatch.setattr(config, 'cors_origins', ['https://app.example.com'])
    monkeypatch.setattr(config, 'debug', False)
    monkeypatch.setattr(config, 'host', '0.0.0.0')
    monkeypatch.setattr(config, 'redis_url', 'redis://localhost:6379/0')
    monkeypatch.setattr(config, 'log_to_file', True)
    monkeypatch.setenv('WORKER_NUM', '4')
    warnings = check_production_config()
    assert any('日志' in w for w in warnings)


def test_check_production_config_no_log_warning_when_file_log_disabled(monkeypatch):
    """文件日志禁用（LOG_FILE_PATH=）时多 worker 不产生日志竞态告警"""
    monkeypatch.setattr(config, 'app_env', 'production')
    monkeypatch.setattr(config, 'secret_key_is_default', False)
    monkeypatch.setattr(config, 'cors_origins', ['https://app.example.com'])
    monkeypatch.setattr(config, 'debug', False)
    monkeypatch.setattr(config, 'host', '0.0.0.0')
    monkeypatch.setattr(config, 'redis_url', 'redis://localhost:6379/0')
    monkeypatch.setattr(config, 'log_to_file', False)
    monkeypatch.setattr(config, 'snowflake_worker_id', 1)
    monkeypatch.setenv('WORKER_NUM', '4')
    assert check_production_config() == []


def test_check_production_config_warns_multi_worker_memory_auth(monkeypatch):
    """多 worker + AUTH_STORE=memory 时告警（用户表进程内，注册/登录跨 worker 不一致）"""
    monkeypatch.setattr(config, 'app_env', 'production')
    monkeypatch.setattr(config, 'secret_key_is_default', False)
    monkeypatch.setattr(config, 'cors_origins', ['https://app.example.com'])
    monkeypatch.setattr(config, 'debug', False)
    monkeypatch.setattr(config, 'host', '0.0.0.0')
    monkeypatch.setattr(config, 'redis_url', 'redis://localhost:6379/0')
    monkeypatch.setattr(config, 'log_to_file', False)
    monkeypatch.setattr(config, 'auth_enabled', True)
    monkeypatch.setattr(config, 'auth_store', 'memory')
    monkeypatch.setenv('WORKER_NUM', '4')
    warnings = check_production_config()
    assert any('AUTH_STORE=memory' in w for w in warnings)


def test_check_production_config_no_memory_auth_warning_when_disabled(monkeypatch):
    """AUTH_ENABLED=false 时不产生内存用户表告警"""
    monkeypatch.setattr(config, 'app_env', 'production')
    monkeypatch.setattr(config, 'secret_key_is_default', False)
    monkeypatch.setattr(config, 'cors_origins', ['https://app.example.com'])
    monkeypatch.setattr(config, 'debug', False)
    monkeypatch.setattr(config, 'host', '0.0.0.0')
    monkeypatch.setattr(config, 'redis_url', 'redis://localhost:6379/0')
    monkeypatch.setattr(config, 'log_to_file', False)
    monkeypatch.setattr(config, 'auth_enabled', False)
    monkeypatch.setattr(config, 'auth_store', 'memory')
    monkeypatch.setattr(config, 'snowflake_worker_id', 1)
    monkeypatch.setenv('WORKER_NUM', '4')
    assert check_production_config() == []


def test_check_production_config_warns_auth_without_rate_limit(monkeypatch):
    """AUTH_ENABLED=true 但未开限流：登录没有全局限流（锁定按用户名+IP 隔离，可轮换试探）"""
    monkeypatch.setattr(config, 'app_env', 'production')
    monkeypatch.setattr(config, 'secret_key_is_default', False)
    monkeypatch.setattr(config, 'cors_origins', ['https://app.example.com'])
    monkeypatch.setattr(config, 'debug', False)
    monkeypatch.setattr(config, 'host', '0.0.0.0')
    monkeypatch.setattr(config, 'redis_url', 'redis://localhost:6379/0')
    monkeypatch.setattr(config, 'log_to_file', False)
    monkeypatch.setattr(config, 'auth_enabled', True)
    monkeypatch.setattr(config, 'auth_store', 'sqlalchemy')
    monkeypatch.setattr(config, 'rate_limit_enabled', False)
    warnings = check_production_config()
    assert any('RATE_LIMIT_ENABLED' in w for w in warnings)

    # 开启限流后不再告警
    monkeypatch.setattr(config, 'rate_limit_enabled', True)
    assert not any('RATE_LIMIT_ENABLED' in w for w in check_production_config())


def test_check_production_config_no_rate_limit_warning_when_auth_disabled(monkeypatch):
    """AUTH_ENABLED=false（默认）时不产生限流告警"""
    monkeypatch.setattr(config, 'app_env', 'production')
    monkeypatch.setattr(config, 'secret_key_is_default', False)
    monkeypatch.setattr(config, 'cors_origins', ['https://app.example.com'])
    monkeypatch.setattr(config, 'debug', False)
    monkeypatch.setattr(config, 'host', '0.0.0.0')
    monkeypatch.setattr(config, 'redis_url', 'redis://localhost:6379/0')
    monkeypatch.setattr(config, 'log_to_file', False)
    monkeypatch.setattr(config, 'auth_enabled', False)
    monkeypatch.setattr(config, 'rate_limit_enabled', False)
    monkeypatch.setattr(config, 'snowflake_worker_id', 1)
    monkeypatch.setenv('WORKER_NUM', '4')
    assert check_production_config() == []


def test_check_production_config_warns_multi_worker_without_snowflake_id(monkeypatch):
    """多 worker 未显式配置 SNOWFLAKE_WORKER_ID：32 槽派生存在撞号风险，必须告警"""
    monkeypatch.setattr(config, 'app_env', 'production')
    monkeypatch.setattr(config, 'secret_key_is_default', False)
    monkeypatch.setattr(config, 'cors_origins', ['https://app.example.com'])
    monkeypatch.setattr(config, 'debug', False)
    monkeypatch.setattr(config, 'host', '0.0.0.0')
    monkeypatch.setattr(config, 'redis_url', 'redis://localhost:6379/0')
    monkeypatch.setattr(config, 'log_to_file', False)
    monkeypatch.setattr(config, 'auth_enabled', False)
    monkeypatch.setattr(config, 'snowflake_worker_id', None)
    monkeypatch.setenv('WORKER_NUM', '4')

    warnings = check_production_config()
    assert any('SNOWFLAKE_WORKER_ID' in w for w in warnings), warnings

    # 显式配置后该告警消失（其它配置保持干净，整体无告警）
    monkeypatch.setattr(config, 'snowflake_worker_id', 1)
    assert not any('SNOWFLAKE_WORKER_ID' in w for w in check_production_config())
    assert check_production_config() == []


def test_check_production_config_worker_num_param(monkeypatch):
    """显式传入 worker_num 时以其为准：worker_num=4 + 无 Redis → 多 worker 告警"""
    monkeypatch.setattr(config, 'app_env', 'production')
    monkeypatch.setattr(config, 'secret_key_is_default', False)
    monkeypatch.setattr(config, 'cors_origins', ['https://app.example.com'])
    monkeypatch.setattr(config, 'debug', False)
    monkeypatch.setattr(config, 'host', '0.0.0.0')
    monkeypatch.setattr(config, 'redis_url', None)
    monkeypatch.setattr(config, 'log_to_file', False)
    monkeypatch.setattr(config, 'auth_enabled', False)
    monkeypatch.delenv('WORKER_NUM', raising=False)
    warnings = check_production_config(worker_num=4)
    assert any('REDIS_URL' in w for w in warnings)


def test_check_production_config_worker_num_single_no_warnings(monkeypatch):
    """显式传入 worker_num=1（waitress 单进程）时不触发多 worker 告警"""
    monkeypatch.setattr(config, 'app_env', 'production')
    monkeypatch.setattr(config, 'secret_key_is_default', False)
    monkeypatch.setattr(config, 'cors_origins', ['https://app.example.com'])
    monkeypatch.setattr(config, 'debug', False)
    monkeypatch.setattr(config, 'host', '0.0.0.0')
    monkeypatch.setattr(config, 'redis_url', 'redis://localhost:6379/0')
    monkeypatch.setattr(config, 'log_to_file', True)
    monkeypatch.setattr(config, 'auth_enabled', False)
    monkeypatch.delenv('WORKER_NUM', raising=False)
    assert check_production_config(worker_num=1) == []


def test_banner_shows_task_queue_backend(monkeypatch):
    """banner 显示任务队列后端/stream（内存 vs redis）"""
    monkeypatch.setattr(config, 'redis_url', None)
    monkeypatch.setattr(config, 'task_queue_stream', 'tasks:default')
    monkeypatch.setattr(config, 'task_worker_embedded', False)
    banner = '\n'.join(build_banner())
    assert 'TASK QUEUE' in banner
    assert 'backend=memory' in banner

    monkeypatch.setattr(config, 'redis_url', 'redis://localhost:6379/0')
    monkeypatch.setattr(config, 'task_worker_embedded', True)
    banner = '\n'.join(build_banner())
    assert 'backend=redis' in banner
    assert 'embedded-worker' in banner


def test_check_production_config_warns_embedded_worker_without_redis(monkeypatch):
    """内嵌 worker + 内存队列 + 多 worker：任务不会被消费，必须告警"""
    monkeypatch.setattr(config, 'app_env', 'production')
    monkeypatch.setattr(config, 'secret_key_is_default', False)
    monkeypatch.setattr(config, 'cors_origins', ['https://app.example.com'])
    monkeypatch.setattr(config, 'debug', False)
    monkeypatch.setattr(config, 'host', '0.0.0.0')
    monkeypatch.setattr(config, 'redis_url', 'redis://localhost:6379/0')
    monkeypatch.setattr(config, 'log_to_file', False)
    monkeypatch.setattr(config, 'auth_enabled', False)
    monkeypatch.setattr(config, 'task_worker_embedded', True)
    monkeypatch.setenv('WORKER_NUM', '4')

    assert not any('TASK_WORKER_EMBEDDED' in w for w in check_production_config())

    # 去掉 Redis → 告警
    monkeypatch.setattr(config, 'redis_url', None)
    monkeypatch.setattr(config, 'rate_limit_enabled', False)
    warnings = check_production_config()
    assert any('TASK_WORKER_EMBEDDED' in w for w in warnings)


def test_check_production_config_warns_mqtt_without_amqtt(monkeypatch):
    """MQTT_ENABLED=true 但 amqtt 未安装 → 生产告警（协议服务器启动即失败）"""
    monkeypatch.setattr(config, 'app_env', 'production')
    monkeypatch.setattr(config, 'secret_key_is_default', False)
    monkeypatch.setattr(config, 'cors_origins', ['https://app.example.com'])
    monkeypatch.setattr(config, 'debug', False)
    monkeypatch.setattr(config, 'host', '0.0.0.0')
    monkeypatch.delenv('WORKER_NUM', raising=False)
    monkeypatch.setattr(config, 'mqtt_enabled', True)
    # 注意：flask_server.module.mqtt_server 属性被 __init__ 导出的同名单例遮蔽，
    # 必须用 importlib 拿模块对象（banner 的 from-import 走 sys.modules 不受影响）
    import importlib
    mqtt_mod = importlib.import_module('flask_server.module.mqtt_server')
    monkeypatch.setattr(mqtt_mod, '_AMQTT_AVAILABLE', False)
    warnings = check_production_config()
    assert any('amqtt' in w for w in warnings)

    # 依赖已安装 → 不再告警
    monkeypatch.setattr(mqtt_mod, '_AMQTT_AVAILABLE', True)
    assert not any('amqtt' in w for w in check_production_config())


def test_check_production_config_no_mqtt_warning_when_disabled(monkeypatch):
    """MQTT_ENABLED=false（默认）：即使 amqtt 未安装也不告警"""
    monkeypatch.setattr(config, 'app_env', 'production')
    monkeypatch.setattr(config, 'secret_key_is_default', False)
    monkeypatch.setattr(config, 'cors_origins', ['https://app.example.com'])
    monkeypatch.setattr(config, 'debug', False)
    monkeypatch.setattr(config, 'host', '0.0.0.0')
    monkeypatch.delenv('WORKER_NUM', raising=False)
    monkeypatch.setattr(config, 'mqtt_enabled', False)
    import importlib
    mqtt_mod = importlib.import_module('flask_server.module.mqtt_server')
    monkeypatch.setattr(mqtt_mod, '_AMQTT_AVAILABLE', False)
    assert not any('amqtt' in w for w in check_production_config())


def test_print_startup_banner_outputs(capsys, monkeypatch):
    """print_startup_banner 打印 banner 行"""
    monkeypatch.setattr(config, 'app_env', 'development')
    print_startup_banner()
    out = capsys.readouterr().out
    assert 'Flask Server' in out
    assert 'APP_ENV' in out
