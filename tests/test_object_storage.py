"""对象存储测试：key 校验 / 本地后端 / 门面解析 / S3 后端（假 S3 服务 + boto3 端到端）"""

import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import pytest

from flask_server import config
from flask_server.module import local_file_storage
from flask_server.module.object_storage import (
    LocalObjectStorageBackend, S3ObjectStorageBackend,
    StorageError, _validate_key, object_storage,
)


@pytest.fixture
def local_storage(tmp_path, monkeypatch):
    """本地后端：存储根指向临时目录"""
    monkeypatch.setattr(local_file_storage, 'root_path', str(tmp_path / 'store'))
    return LocalObjectStorageBackend()


# ------------------------- key 校验 -------------------------


def test_validate_key_normalizes():
    assert _validate_key('a/b.png') == 'a/b.png'
    assert _validate_key('\\windows\\path') == 'windows/path'   # 反斜杠归一
    assert _validate_key('/lead.png') == 'lead.png'              # 前导斜杠去除


def test_validate_key_rejects():
    with pytest.raises(StorageError):
        _validate_key('')
    with pytest.raises(StorageError):
        _validate_key('   ')
    with pytest.raises(StorageError):
        _validate_key(None)
    with pytest.raises(StorageError):
        _validate_key('../escape.png')      # 路径段穿越
    with pytest.raises(StorageError):
        _validate_key('a/../../b.png')


# ------------------------- 本地后端 -------------------------


def test_local_put_get_exists_delete(local_storage):
    local_storage.put('avatars/1.png', b'png-data', content_type='image/png')
    assert local_storage.exists('avatars/1.png') is True
    assert local_storage.get('avatars/1.png') == b'png-data'
    local_storage.delete('avatars/1.png')
    assert local_storage.exists('avatars/1.png') is False


def test_local_get_missing_raises(local_storage):
    with pytest.raises(StorageError, match='对象不存在'):
        local_storage.get('nope.png')


def test_local_traversal_rejected(local_storage):
    with pytest.raises(StorageError):
        local_storage.put('../escape.txt', b'x')
    with pytest.raises(StorageError):
        local_storage.get('../escape.txt')


def test_local_list_with_prefix(local_storage):
    local_storage.put('a/1.txt', b'1')
    local_storage.put('a/2.txt', b'2')
    local_storage.put('b/3.txt', b'3')
    assert local_storage.list('a/') == ['a/1.txt', 'a/2.txt']
    assert local_storage.list() == ['a/1.txt', 'a/2.txt', 'b/3.txt']


def test_local_presigned_unsupported(local_storage):
    with pytest.raises(StorageError, match='不支持'):
        local_storage.presigned_url('x')


def test_local_presigned_put_unsupported(local_storage):
    with pytest.raises(StorageError, match='不支持'):
        local_storage.presigned_put_url('x')


# ------------------------- 门面（配置解析与缓存） -------------------------


@pytest.fixture
def facade_env(tmp_path, monkeypatch):
    monkeypatch.setattr(local_file_storage, 'root_path', str(tmp_path / 'store'))
    object_storage._backend = None
    object_storage._fingerprint = None
    yield object_storage
    object_storage._backend = None
    object_storage._fingerprint = None


def test_facade_local_roundtrip(facade_env, monkeypatch):
    monkeypatch.setattr(config, 'storage_backend', 'local')
    facade_env.put('k.txt', b'hello')
    assert facade_env.get('k.txt') == b'hello'
    assert facade_env.exists('k.txt')
    assert facade_env.list('k.') == ['k.txt']
    facade_env.delete('k.txt')
    assert not facade_env.exists('k.txt')


def test_facade_rebuilds_on_backend_switch(facade_env, monkeypatch):
    monkeypatch.setattr(config, 'storage_backend', 'local')
    facade_env.put('k.txt', b'hello')
    assert facade_env.backend_name == 'local'
    # 切到 s3（缺 bucket 配置 → 构建后端时报错，验证"配置变化触发重建"）
    monkeypatch.setattr(config, 'storage_backend', 's3')
    monkeypatch.setattr(config, 's3_bucket', None)
    with pytest.raises(StorageError, match='S3_BUCKET'):
        facade_env.put('k.txt', b'x')


def test_facade_s3_without_boto3(monkeypatch):
    """boto3 未安装：给出明确的安装指引（fail-fast，不静默写本地）"""
    monkeypatch.setitem(sys.modules, 'boto3', None)
    from flask_server.config import Config
    cfg = Config({'storage_backend': 's3', 's3_bucket': 'b'})
    with pytest.raises(StorageError, match='boto3'):
        S3ObjectStorageBackend(cfg)


# ------------------------- S3 后端（假 S3 服务） -------------------------


class _FakeS3Server:
    """最小 S3 兼容 HTTP 服务（内存存储；不校验 SigV4 签名——签名正确性由 boto3 保证，
    这里验证的是后端封装的正确性：请求构造/响应解析/错误映射）"""

    def __init__(self, bucket):
        self.store = {}
        self.bucket = bucket
        self._httpd = None
        self.port = None

    def start(self):
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _key(self):
                # path-style：/bucket/key...（第一段是 bucket 名）
                path = unquote(self.path.split('?', 1)[0]).lstrip('/')
                idx = path.find('/')
                return path[idx + 1:] if idx >= 0 else ''

            def _xml_list(self, prefix):
                keys = sorted(k for k in outer.store if k.startswith(prefix))
                contents = ''.join(
                    f'<Contents><Key>{k}</Key><LastModified>2026-01-01T00:00:00.000Z</LastModified>'
                    f'<ETag>&quot;fake&quot;</ETag><Size>{len(outer.store[k])}</Size>'
                    '<StorageClass>STANDARD</StorageClass></Contents>'
                    for k in keys)
                body = (f'<?xml version="1.0" encoding="UTF-8"?>'
                        '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                        f'<Name>{outer.bucket}</Name><Prefix>{prefix}</Prefix>'
                        f'<KeyCount>{len(keys)}</KeyCount><MaxKeys>1000</MaxKeys>'
                        f'<IsTruncated>false</IsTruncated>{contents}</ListBucketResult>').encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/xml')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_PUT(self):
                length = int(self.headers.get('Content-Length', 0))
                outer.store[self._key()] = self.rfile.read(length)
                self.send_response(200)
                self.send_header('ETag', '"fake"')
                self.send_header('Content-Length', '0')
                self.end_headers()

            def do_GET(self):
                parsed = urlparse(self.path)
                if 'list-type=2' in parsed.query:
                    prefix = parse_qs(parsed.query).get('prefix', [''])[0]
                    self._xml_list(prefix)
                    return
                key = self._key()
                if key in outer.store:
                    data = outer.store[key]
                    self.send_response(200)
                    self.send_header('Content-Length', str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    self.send_response(404)
                    self.send_header('Content-Length', '0')
                    self.end_headers()

            def do_HEAD(self):
                key = self._key()
                if key in outer.store:
                    self.send_response(200)
                    self.send_header('Content-Length', str(len(outer.store[key])))
                    self.end_headers()
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_DELETE(self):
                outer.store.pop(self._key(), None)
                self.send_response(204)
                self.send_header('Content-Length', '0')
                self.end_headers()

        self._httpd = HTTPServer(('127.0.0.1', 0), _Handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def stop(self):
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


@pytest.fixture
def s3_env(tmp_path):
    pytest.importorskip('boto3', reason='S3 后端测试需要可选依赖 boto3：pip install boto3')
    server = _FakeS3Server('test-bucket')
    server.start()
    try:
        yield server
    finally:
        server.stop()


def _s3_backend(server):
    from flask_server.config import Config
    return S3ObjectStorageBackend(Config({
        'storage_backend': 's3',
        's3_endpoint_url': f'http://127.0.0.1:{server.port}',
        's3_bucket': server.bucket,
        's3_access_key_id': 'testing',
        's3_secret_access_key': 'testing',
        's3_region': 'us-east-1',
        's3_addressing_style': 'auto',      # 自定义端点 → 自动 path-style
    }))


def test_s3_put_get_exists_delete(s3_env):
    backend = _s3_backend(s3_env)
    backend.put('dir/a.txt', b'hello', content_type='text/plain')
    assert backend.exists('dir/a.txt') is True
    assert backend.get('dir/a.txt') == b'hello'
    assert s3_env.store['dir/a.txt'] == b'hello'
    backend.delete('dir/a.txt')
    assert backend.exists('dir/a.txt') is False
    # S3 语义：删除不存在的 key 幂等成功
    backend.delete('dir/a.txt')


def test_s3_get_missing_raises(s3_env):
    backend = _s3_backend(s3_env)
    with pytest.raises(StorageError, match='get'):
        backend.get('nope.txt')


def test_s3_list_with_prefix(s3_env):
    backend = _s3_backend(s3_env)
    backend.put('a/1.txt', b'1')
    backend.put('a/2.txt', b'2')
    backend.put('b/3.txt', b'3')
    assert backend.list('a/') == ['a/1.txt', 'a/2.txt']
    assert sorted(backend.list()) == ['a/1.txt', 'a/2.txt', 'b/3.txt']


def test_s3_presigned_url(s3_env):
    backend = _s3_backend(s3_env)
    url = backend.presigned_url('dir/a.txt', expires=600)
    # 预签名 URL 为 SigV4 产物（签名本身由 boto3 计算，这里验证接口产物形态）
    assert 'X-Amz-Signature' in url
    assert 'X-Amz-Expires=600' in url
    assert 'X-Amz-Algorithm=AWS4-HMAC-SHA256' in url
    assert 'dir/a.txt' in url


def test_s3_presigned_put_url_structure(s3_env):
    """预签名 PUT URL 产物形态：SigV4 参数 + path-style 路径（签名正确性由 boto3 保证）"""
    backend = _s3_backend(s3_env)
    url = backend.presigned_put_url('uploads/a.bin', expires=600,
                                    content_type='application/octet-stream')
    assert 'X-Amz-Signature' in url
    assert 'X-Amz-Expires=600' in url
    assert 'X-Amz-Algorithm=AWS4-HMAC-SHA256' in url
    assert unquote(urlparse(url).path) == '/test-bucket/uploads/a.bin'


def test_s3_presigned_put_roundtrip(s3_env):
    """预签名 PUT URL 实际可用：直接对假 S3 服务发 PUT，对象落库并可读回"""
    import urllib.request

    backend = _s3_backend(s3_env)
    url = backend.presigned_put_url('uploads/rt.bin', expires=600)
    req = urllib.request.Request(url, data=b'payload-bytes', method='PUT')
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200
    assert s3_env.store['uploads/rt.bin'] == b'payload-bytes'
    assert backend.get('uploads/rt.bin') == b'payload-bytes'


def test_s3_missing_bucket_raises():
    # bucket 校验先于 boto3 导入（配置错误比依赖缺失更可操作）——无 boto3 环境也能跑
    from flask_server.config import Config
    with pytest.raises(StorageError, match='S3_BUCKET'):
        S3ObjectStorageBackend(Config({'storage_backend': 's3', 's3_bucket': None}))


def test_facade_s3_end_to_end(facade_env, monkeypatch, s3_env):
    """门面 → S3 后端全链路（配置注入 endpoint/bucket/凭据）"""
    monkeypatch.setattr(config, 'storage_backend', 's3')
    monkeypatch.setattr(config, 's3_endpoint_url', f'http://127.0.0.1:{s3_env.port}')
    monkeypatch.setattr(config, 's3_bucket', s3_env.bucket)
    monkeypatch.setattr(config, 's3_access_key_id', 'testing')
    monkeypatch.setattr(config, 's3_secret_access_key', 'testing')
    monkeypatch.setattr(config, 's3_region', 'us-east-1')
    monkeypatch.setattr(config, 's3_addressing_style', 'auto')
    facade_env.put('facade/x.bin', b'\x00\x01\x02')
    assert facade_env.get('facade/x.bin') == b'\x00\x01\x02'
    assert facade_env.list('facade/') == ['facade/x.bin']
    assert facade_env.backend_name == 's3'
    # 门面委托预签名 PUT（S3 后端）
    put_url = facade_env.presigned_put_url('facade/put.bin', expires=300)
    assert 'X-Amz-Signature' in put_url
    assert 'X-Amz-Expires=300' in put_url
