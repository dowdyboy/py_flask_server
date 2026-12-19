"""运维状态端点（ops_controller）测试：队列统计 / 调度器快照 / 鉴权跟随 / OpenAPI"""

import pytest

from flask_server import config
from flask_server.module import schedule_registry
from flask_server.module.scheduler import IntervalSchedule
from flask_server.module.task_queue import TaskQueueUnavailable, reset_task_queue


@pytest.fixture(autouse=True)
def _restore_schedule_registry():
    """conftest 没有快照调度注册表，本文件自己负责隔离"""
    saved = dict(schedule_registry._items)
    yield
    schedule_registry._items.clear()
    schedule_registry._items.update(saved)


@pytest.fixture
def mqtt_client():
    """MQTT_ENABLED=true 的隔离 app（/ops/mqtt 路由随模块开关注册）"""
    from flask_server.config import Config
    from flask_server.factory import create_app

    app = create_app(framework_config=Config({'mqtt_enabled': True}))
    return app.test_client()


class TestQueueEndpoint:
    def test_returns_memory_queue_stats(self, client):
        resp = client.get('/api/v1/ops/queue')
        assert resp.status_code == 200
        body = resp.get_json()
        assert body['code'] == 0
        data = body['data']
        assert data['backend'] == 'memory'      # conftest 无 REDIS_URL
        assert data['stream'] == config.task_queue_stream
        assert data['available'] is True
        for key in ('ready', 'pending', 'delayed', 'dead'):
            assert key in data['stats']

    def test_reports_unavailable_backend(self, client):
        # 队列后端故障：端点本身正常（200），如实报告 available=False + 原因
        class BrokenQueue:
            def stats(self):
                raise TaskQueueUnavailable('redis down')

            def close(self):
                pass

        reset_task_queue(BrokenQueue())
        try:
            resp = client.get('/api/v1/ops/queue')
            assert resp.status_code == 200
            data = resp.get_json()['data']
            assert data['available'] is False
            assert 'redis down' in data['error']
        finally:
            reset_task_queue()   # 清掉单例，下次访问自动重建


class TestSchedulerEndpoint:
    def test_no_instance_reports_note(self, client):
        # 测试进程没有运行调度器（独立部署场景）：running=False + note + 注册清单
        resp = client.get('/api/v1/ops/scheduler')
        assert resp.status_code == 200
        data = resp.get_json()['data']
        assert data['running'] is False
        assert 'note' in data
        assert data['registered'] == schedule_registry.names

    def test_lists_registered_schedules(self, client):
        schedule_registry.register('demo_job', lambda: None, IntervalSchedule(60))
        resp = client.get('/api/v1/ops/scheduler')
        data = resp.get_json()['data']
        assert data['registered'] == ['demo_job']


class TestMqttStatusEndpoint:
    def test_route_absent_when_mqtt_disabled(self, client):
        # MQTT_ENABLED=false（默认）：/ops/mqtt 随模块整体不注册（裁剪门控）
        resp = client.get('/api/v1/ops/mqtt')
        assert resp.status_code == 404

    def test_reports_not_running_when_enabled(self, mqtt_client):
        # 已启用但本进程没有运行 broker：running=False + 说明（端点本身正常）
        resp = mqtt_client.get('/api/v1/ops/mqtt')
        assert resp.status_code == 200
        data = resp.get_json()['data']
        assert data['running'] is False
        assert data['enabled'] is True
        assert 'note' in data

    def test_running_snapshot(self, mqtt_client, monkeypatch):
        from flask_server.module import mqtt_server

        class _FakeBroker:
            sessions = {'c1': (object(), object())}
            subscriptions = {'t/+': [(object(), 0)]}
            retained_messages = {'t/retained': object()}

        monkeypatch.setattr(mqtt_server, '_broker', _FakeBroker())
        monkeypatch.setattr(mqtt_server, '_loop', None)
        resp = mqtt_client.get('/api/v1/ops/mqtt')
        data = resp.get_json()['data']
        assert data['running'] is True
        assert data['connections'] == 1
        assert data['subscriptions'] == 1
        assert data['retained'] == 1


class TestOpsAuthAndSpec:
    def test_openapi_declares_ops_paths(self, client):
        spec = client.get('/openapi.json').get_json()
        assert '/api/v1/ops/queue' in spec['paths']
        assert '/api/v1/ops/scheduler' in spec['paths']
        # MQTT 默认关闭：/ops/mqtt 不注册（随模块裁剪）
        assert '/api/v1/ops/mqtt' not in spec['paths']

    def test_openapi_declares_ops_mqtt_when_enabled(self, mqtt_client):
        spec = mqtt_client.get('/openapi.json').get_json()
        assert '/api/v1/ops/mqtt' in spec['paths']

    def test_requires_token_when_auth_enabled(self):
        # AUTH_ENABLED=true 时 ops 不在豁免列表：无 token 一律 401（统一错误格式）
        from flask_server.config import Config
        from flask_server.factory import create_app

        app = create_app(framework_config=Config({'auth_enabled': True}))
        c = app.test_client()
        for path in ('/api/v1/ops/queue', '/api/v1/ops/scheduler'):
            resp = c.get(path)
            assert resp.status_code == 401, path
            assert resp.get_json()['code'] != 0
