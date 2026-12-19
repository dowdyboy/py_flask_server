"""MQTT 协议服务器测试：真实 broker（amqtt）端到端。

客户端用原生 socket 手工构造 MQTT 3.1.1 报文（不依赖 amqtt 的 client——
在协议层面验证桥接/分发/认证/retained/QoS 的行为）。
"""

import socket
import struct
import threading
import time

import pytest

pytest.importorskip('amqtt', reason='MQTT 测试需要可选依赖 amqtt：pip install amqtt')

from flask_server import config


# ------------------------- 原生 MQTT 客户端助手 -------------------------


def _enc_str(s):
    data = s.encode('utf-8')
    return struct.pack('!H', len(data)) + data


def _enc_remaining(n):
    """MQTT 可变剩余长度编码（每字节 7 位 + 续位标志）"""
    out = bytearray()
    while True:
        b = n % 128
        n //= 128
        if n > 0:
            b |= 0x80
        out.append(b)
        if n == 0:
            return bytes(out)


def build_connect(client_id, username=None, password=None, keepalive=60):
    flags = 0x02                       # clean session
    if username is not None:
        flags |= 0x80
    if password is not None:
        flags |= 0x40
    # 可变头：协议名 + 协议级别(0x04=MQTT 3.1.1) + 连接标志 + keepalive
    # （协议级别字节极易遗漏——漏掉时 amqtt 解析器会把标志位当级别读，字段错位后
    #   一直等待不存在的字节，表现为连接"已接受"但永远收不到 CONNACK）
    vh = _enc_str('MQTT') + bytes([4]) + bytes([flags]) + struct.pack('!H', keepalive)
    body = vh + _enc_str(client_id)
    if username is not None:
        body += _enc_str(username)
    if password is not None:
        body += _enc_str(password)
    return bytes([0x10]) + _enc_remaining(len(body)) + body


def build_subscribe(packet_id, filters_with_qos):
    body = struct.pack('!H', packet_id)
    for topic, qos in filters_with_qos:
        body += _enc_str(topic) + bytes([qos])
    return bytes([0x82]) + _enc_remaining(len(body)) + body


def build_publish(topic, payload, qos=0, packet_id=None, retain=False):
    # PUBLISH 标志位：bit3=DUP(0x08)、bit2-1=QoS、bit0=RETAIN(0x01)
    # （RETAIN 是 bit 0 不是 bit 4——bit 4 属于 0x30 类型前缀，误用 0x10 是 no-op）
    header = 0x30 | ((qos & 3) << 1) | (0x01 if retain else 0)
    body = _enc_str(topic)
    if qos > 0:
        body += struct.pack('!H', packet_id)
    body += payload
    return bytes([header]) + _enc_remaining(len(body)) + body


def build_disconnect():
    return bytes([0xE0, 0x00])


def _recv_exact(sock, n):
    buf = b''
    while len(buf) < n:
        try:
            chunk = sock.recv(n - len(buf))
        except (socket.timeout, TimeoutError, OSError):
            return None
        if not chunk:
            return None
        buf += chunk
    return buf


def read_packet(sock):
    """读一个 MQTT 报文 → (首字节[含类型+标志], 负载)；超时/断开返回 (None, None)"""
    first = _recv_exact(sock, 1)
    if first is None:
        return None, None
    multiplier = 1
    remaining = 0
    while True:
        b = _recv_exact(sock, 1)
        if b is None:
            return None, None
        remaining += (b[0] & 0x7F) * multiplier
        if not (b[0] & 0x80):
            break
        multiplier *= 128
    payload = _recv_exact(sock, remaining) if remaining else b''
    if payload is None and remaining:
        return None, None
    return first[0], payload


def parse_publish(first_byte, payload):
    """解析 PUBLISH 负载 → (topic, data, qos, retain)"""
    qos = (first_byte >> 1) & 3
    retain = bool(first_byte & 0x01)
    tlen = struct.unpack('!H', payload[:2])[0]
    topic = payload[2:2 + tlen].decode('utf-8')
    rest = payload[2 + tlen:]
    if qos > 0:
        rest = rest[2:]          # 跳过 packet id
    return topic, rest, qos, retain


def _wait_for(predicate, timeout=5.0, interval=0.05):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _connect(port, client_id='dev-1', username=None, password=None, timeout=5):
    sock = socket.create_connection(('127.0.0.1', port), timeout=timeout)
    sock.settimeout(timeout)
    sock.sendall(build_connect(client_id, username, password))
    first, payload = read_packet(sock)
    return sock, first, payload


@pytest.fixture
def mqtt_env(monkeypatch):
    """重置 mqtt_server 单例的处理器，分配空闲端口；用例结束停服并还原"""
    from flask_server.module import mqtt_server

    saved = dict(mqtt_server._handlers)
    mqtt_server._handlers.clear()
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    monkeypatch.setattr(config, 'mqtt_host', '127.0.0.1')
    monkeypatch.setattr(config, 'mqtt_port', port)
    try:
        yield mqtt_server, port
    finally:
        mqtt_server.stop()
        mqtt_server._handlers.clear()
        mqtt_server._handlers.update(saved)


# ------------------------- 连接与分发 -------------------------


def test_connect_accepts_connack(mqtt_env):
    server, port = mqtt_env

    @server.on_message
    def _h(client, topic, payload, qos):
        pass

    assert server.start() is True
    sock, first, payload = _connect(port, 'c1')
    assert first == 0x20              # CONNACK
    assert payload[1] == 0            # return code 0 = 接受
    sock.sendall(build_disconnect())
    sock.close()


def test_message_dispatched_to_handler(mqtt_env):
    server, port = mqtt_env
    received = []
    done = threading.Event()

    @server.on_message
    def _h(client, topic, payload, qos):
        received.append((client.client_id, topic, payload, qos))
        done.set()

    server.start()
    sock, _first, _payload = _connect(port, 'dev-9')
    sock.sendall(build_publish('sensors/temp', b'25.5'))
    assert done.wait(timeout=5)
    assert received == [('dev-9', 'sensors/temp', b'25.5', 0)]
    sock.sendall(build_disconnect())
    sock.close()


def test_messages_per_client_serialized(mqtt_env):
    """同一 client 的多条消息按发布顺序到达处理器（每连接串行分发）"""
    server, port = mqtt_env
    order = []
    done = threading.Event()

    @server.on_message
    def _h(client, topic, payload, qos):
        order.append(int(payload))
        if len(order) == 5:
            done.set()

    server.start()
    sock, _f, _p = _connect(port, 'seq-1')
    for i in range(5):
        sock.sendall(build_publish('seq/topic', str(i).encode()))
    assert done.wait(timeout=5)
    assert order == [0, 1, 2, 3, 4]
    sock.sendall(build_disconnect())
    sock.close()


def test_qos1_publish_acked_and_dispatched(mqtt_env):
    server, port = mqtt_env
    received = []
    done = threading.Event()

    @server.on_message
    def _h(client, topic, payload, qos):
        received.append((payload, qos))
        done.set()

    server.start()
    sock, _f, _p = _connect(port, 'q1')
    sock.sendall(build_publish('q/topic', b'x', qos=1, packet_id=7))
    first, payload = read_packet(sock)
    assert first == 0x40                                   # PUBACK
    assert struct.unpack('!H', payload[:2])[0] == 7        # packet id 回显
    assert done.wait(timeout=5)
    assert received == [(b'x', 1)]
    sock.sendall(build_disconnect())
    sock.close()


def test_wildcard_routing_between_clients(mqtt_env):
    """客户端间订阅路由：+ 通配只匹配对应层（amqtt 路由，桥接不破坏）"""
    server, port = mqtt_env

    @server.on_message
    def _h(client, topic, payload, qos):
        pass

    server.start()
    sub, _f, _p = _connect(port, 'sub-1')
    sub.sendall(build_subscribe(1, [('sensors/+/temp', 0)]))
    first, _payload = read_packet(sub)
    assert first == 0x90                                   # SUBACK

    pub, _f, _p = _connect(port, 'pub-1')
    pub.sendall(build_publish('sensors/1/temp', b'match-1'))
    pub.sendall(build_publish('sensors/1/humid', b'nomatch'))
    pub.sendall(build_publish('sensors/2/temp', b'match-2'))

    # 收集 sub 收到的 PUBLISH（1 秒无新数据即结束）
    sub.settimeout(1)
    topics = []
    while True:
        first, payload = read_packet(sub)
        if first is None:
            break
        assert first >> 4 == 3, f'unexpected packet type: {first:#x}'
        topic, data, _q, _r = parse_publish(first, payload)
        topics.append((topic, data))
    assert topics == [('sensors/1/temp', b'match-1'), ('sensors/2/temp', b'match-2')]
    sub.sendall(build_disconnect())
    pub.sendall(build_disconnect())
    sub.close()
    pub.close()


def test_retained_message_delivered_to_new_subscriber(mqtt_env):
    server, port = mqtt_env

    @server.on_message
    def _h(client, topic, payload, qos):
        pass

    server.start()
    pub, _f, _p = _connect(port, 'pub-r')
    pub.sendall(build_publish('ret/topic', b'retained-val', retain=True))
    time.sleep(0.3)          # 等 broker 处理 retained 写入

    sub, _f, _p = _connect(port, 'sub-r')
    sub.sendall(build_subscribe(1, [('ret/#', 0)]))
    first, _payload = read_packet(sub)
    assert first == 0x90                                   # SUBACK
    first, payload = read_packet(sub)
    # retained PUBLISH：MQTT 规定转发 retained 消息时置 RETAIN 标志（客户端据此
    # 区分 retained 投递与实时消息），所以首字节是 0x31 而非 0x30
    assert first >> 4 == 3                                 # PUBLISH
    topic, data, _q, retain = parse_publish(first, payload)
    assert topic == 'ret/topic' and data == b'retained-val'
    assert retain is True
    sub.sendall(build_disconnect())
    pub.sendall(build_disconnect())
    sub.close()
    pub.close()


# ------------------------- 认证 -------------------------


def test_authenticate_rejects_wrong_password(mqtt_env):
    server, port = mqtt_env

    @server.on_message
    def _h(client, topic, payload, qos):
        pass

    @server.on_authenticate
    def _auth(client_id, username, password):
        return password == 'secret'

    server.start()
    sock, first, payload = _connect(port, 'a1', username='u', password='wrong')
    assert first == 0x20
    assert payload[1] != 0            # CONNACK 拒绝码
    sock.close()
    # 正确密码 → 接受
    sock, first, payload = _connect(port, 'a2', username='u', password='secret')
    assert payload[1] == 0
    sock.sendall(build_disconnect())
    sock.close()


def test_authenticate_handler_exception_rejects(mqtt_env):
    """认证处理器异常 → fail-closed 拒绝（宁拒连不裸奔）"""
    server, port = mqtt_env

    @server.on_message
    def _h(client, topic, payload, qos):
        pass

    @server.on_authenticate
    def _auth(client_id, username, password):
        raise RuntimeError('auth backend down')

    server.start()
    sock, first, payload = _connect(port, 'a3', username='u', password='x')
    assert first == 0x20 and payload[1] != 0
    sock.close()


def test_authenticate_none_allows(mqtt_env):
    server, port = mqtt_env

    @server.on_message
    def _h(client, topic, payload, qos):
        pass

    @server.on_authenticate
    def _auth(client_id, username, password):
        return None          # None = 不表态 → 放行

    server.start()
    sock, first, payload = _connect(port, 'a4', username='u', password='x')
    assert payload[1] == 0
    sock.sendall(build_disconnect())
    sock.close()


# ------------------------- 生命周期钩子与服务端发布 -------------------------


def test_connect_disconnect_hooks(mqtt_env):
    server, port = mqtt_env
    events = []

    @server.on_connect
    def _c(client):
        events.append(('connect', client.client_id))

    @server.on_disconnect
    def _d(client):
        events.append(('disconnect', client.client_id))

    @server.on_message
    def _h(client, topic, payload, qos):
        pass

    server.start()
    sock, _f, _p = _connect(port, 'h-1')
    assert _wait_for(lambda: ('connect', 'h-1') in events)
    sock.sendall(build_disconnect())
    assert _wait_for(lambda: ('disconnect', 'h-1') in events)
    sock.close()


def test_server_publish_from_handler(mqtt_env):
    """handler 内调用 mqtt_server.publish()（分发线程 → broker 循环，线程安全）"""
    server, port = mqtt_env

    @server.on_message
    def _h(client, topic, payload, qos):
        server.publish('responses/x', b'ok')

    server.start()
    sub, _f, _p = _connect(port, 'sub-p')
    sub.sendall(build_subscribe(1, [('responses/#', 0)]))
    first, _payload = read_packet(sub)
    assert first == 0x90                                   # SUBACK 后再等响应

    pub, _f, _p = _connect(port, 'pub-p')
    pub.sendall(build_publish('req/x', b'go'))

    sub.settimeout(3)
    got = None
    while True:
        first, payload = read_packet(sub)
        if first is None:
            break
        topic, data, _q, _r = parse_publish(first, payload)
        got = (topic, data)
        break
    assert got == ('responses/x', b'ok')
    sub.sendall(build_disconnect())
    pub.sendall(build_disconnect())
    sub.close()
    pub.close()


# ------------------------- 边界与状态 -------------------------


def test_start_without_message_handler(mqtt_env):
    server, _port = mqtt_env
    # 未注册 on_message：告警不启动（与 TCP/UDP 同语义），返回 False
    assert server.start() is False
    assert server.is_running is False


def test_publish_before_start_raises(mqtt_env):
    server, _port = mqtt_env
    with pytest.raises(RuntimeError, match='not started'):
        server.publish('x', b'y')


def test_status_and_restart(mqtt_env):
    server, port = mqtt_env

    @server.on_message
    def _h(client, topic, payload, qos):
        pass

    assert server.status() == {'running': False}
    assert server.start() is True
    sock, _f, _p = _connect(port, 'st-1')
    status = server.status()
    assert status['running'] is True
    assert status['connections'] >= 1
    assert status['host'] == '127.0.0.1' and status['port'] == port
    sock.sendall(build_disconnect())
    sock.close()
    # 停止：幂等；停止后状态复位
    server.stop()
    server.stop()
    assert server.status()['running'] is False
    # 重启
    assert server.start() is True
    assert server.status()['running'] is True


def test_handler_exception_does_not_kill_broker(mqtt_env):
    """处理器异常 → on_error 钩子 + broker 继续服务后续消息"""
    server, port = mqtt_env
    errors = []
    received = []
    done = threading.Event()

    @server.on_error
    def _err(e, *args):
        errors.append(str(e))

    @server.on_message
    def _h(client, topic, payload, qos):
        if payload == b'bad':
            raise ValueError('boom')
        received.append(payload)
        if len(received) == 2:
            done.set()

    server.start()
    sock, _f, _p = _connect(port, 'err-1')
    sock.sendall(build_publish('t', b'bad'))
    sock.sendall(build_publish('t', b'good-1'))
    sock.sendall(build_publish('t', b'good-2'))
    assert done.wait(timeout=5)
    assert received == [b'good-1', b'good-2']
    assert errors and 'boom' in errors[0]
    sock.sendall(build_disconnect())
    sock.close()
