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


# ------------------------- TLS 监听 -------------------------


def _generate_self_signed_cert(tmp_path):
    """生成 127.0.0.1 的自签证书（SAN=IP，cryptography 纯 Python，不依赖 openssl 命令）。

    返回 (cert_path, key_path)；客户端用 load_verify_locations(cert) 即把自签证书
    当信任根，完成单向 TLS 校验。
    """
    import ipaddress
    from datetime import datetime, timedelta, timezone

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, '127.0.0.1')])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder()
            .subject_name(name).issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.IPv4Address('127.0.0.1'))]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_path = tmp_path / 'server-cert.pem'
    key_path = tmp_path / 'server-key.pem'
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption()))
    return str(cert_path), str(key_path)


def test_tls_roundtrip(mqtt_env, tmp_path, monkeypatch):
    """TLS 监听端到端：amqtt 接受 ssl 配置，客户端校验证书后完成 MQTT 握手与消息收发"""
    import ssl as ssl_mod

    server, port = mqtt_env
    cert, key = _generate_self_signed_cert(tmp_path)
    monkeypatch.setattr(config, 'mqtt_tls_enabled', True)
    monkeypatch.setattr(config, 'mqtt_cert_file', cert)
    monkeypatch.setattr(config, 'mqtt_key_file', key)

    received = []
    done = threading.Event()

    @server.on_message
    def _h(client, topic, payload, qos):
        received.append(payload)
        done.set()

    assert server.start() is True
    ctx = ssl_mod.SSLContext(ssl_mod.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cert)      # 自签证书即信任根
    sock = ctx.wrap_socket(socket.create_connection(('127.0.0.1', port), timeout=5),
                           server_hostname='127.0.0.1')
    sock.sendall(build_connect('tls-1'))
    first, payload = read_packet(sock)
    assert first == 0x20 and payload[1] == 0      # CONNACK 接受
    sock.sendall(build_publish('tls/topic', b'tls-payload'))
    assert done.wait(timeout=5)
    assert received == [b'tls-payload']
    sock.close()


def test_tls_missing_cert_fails_fast(mqtt_env, monkeypatch):
    """MQTT_TLS_ENABLED=true 但证书未配置 → 启动期 fail-fast（明确报变量名）"""
    server, _port = mqtt_env
    monkeypatch.setattr(config, 'mqtt_tls_enabled', True)
    monkeypatch.setattr(config, 'mqtt_cert_file', None)
    monkeypatch.setattr(config, 'mqtt_key_file', None)
    with pytest.raises(RuntimeError, match='MQTT_CERT_FILE'):
        server.start()


def test_tls_cert_file_not_exist_fails_fast(mqtt_env, tmp_path, monkeypatch):
    """证书文件不存在 → 启动期 fail-fast（不等 amqtt 抛笼统 BrokerError）"""
    server, _port = mqtt_env
    monkeypatch.setattr(config, 'mqtt_tls_enabled', True)
    monkeypatch.setattr(config, 'mqtt_cert_file', str(tmp_path / 'nope.pem'))
    monkeypatch.setattr(config, 'mqtt_key_file', str(tmp_path / 'nope-key.pem'))
    with pytest.raises(RuntimeError, match='不存在'):
        server.start()


# ------------------------- DoS 防护（限速 + 负载上限） -------------------------


def test_rate_limiter_fixed_window(mqtt_env, monkeypatch):
    """_rate_allow 固定窗口语义：前 N 条放行、超出丢弃；窗口滚动后恢复；客户端间隔离"""
    server, _port = mqtt_env
    monkeypatch.setattr(config, 'mqtt_max_msgs_per_sec', 2)
    assert server._rate_allow('c1') is True
    assert server._rate_allow('c1') is True
    assert server._rate_allow('c1') is False
    assert server._rate_allow('c1') is False
    # 不同客户端互不影响
    assert server._rate_allow('c2') is True
    # 窗口起点回拨（模拟时间流逝）→ 重新放行
    with server._rate_lock:
        server._rate_windows['c1'][0] -= 1.1
    assert server._rate_allow('c1') is True


def test_rate_limit_e2e_drops_but_connection_survives(mqtt_env, monkeypatch):
    """端到端：超限速消息被丢弃，但连接不被断开（窗口滚动后新消息仍投递）"""
    server, port = mqtt_env
    monkeypatch.setattr(config, 'mqtt_max_msgs_per_sec', 2)
    received = []

    @server.on_message
    def _h(client, topic, payload, qos):
        received.append(payload)

    server.start()
    sock, _f, _p = _connect(port, 'rate-e2e')
    for i in range(10):
        sock.sendall(build_publish('rate/t', str(i).encode()))
    time.sleep(1.2)                       # 等分发全部落定
    assert 1 <= len(received) < 10        # 限速生效（有丢弃）但连接存活
    # 窗口滚动后新消息仍投递（限速不断连——避免合法设备被踢后重连风暴）
    sock.sendall(build_publish('rate/t', b'after'))
    deadline = time.time() + 3
    while b'after' not in received and time.time() < deadline:
        time.sleep(0.05)
    assert b'after' in received
    sock.sendall(build_disconnect())
    sock.close()


def test_payload_limit_drops_oversized(mqtt_env, monkeypatch):
    """单条负载超限 → 丢弃并记日志；限内消息正常投递"""
    server, port = mqtt_env
    monkeypatch.setattr(config, 'mqtt_max_payload_bytes', 10)
    received = []
    done = threading.Event()

    @server.on_message
    def _h(client, topic, payload, qos):
        received.append(payload)
        done.set()

    server.start()
    sock, _f, _p = _connect(port, 'payload-1')
    sock.sendall(build_publish('p/t', b'x' * 50))    # 超限 → 丢弃
    sock.sendall(build_publish('p/t', b'small'))     # 限内 → 投递
    assert done.wait(timeout=5)
    assert received == [b'small']
    sock.sendall(build_disconnect())
    sock.close()
