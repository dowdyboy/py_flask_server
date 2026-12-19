"""恢复脚本（scripts/restore.py）：确认门槛、mysql stdin 灌入、Redis 重放与 TTL 续期。

全部用 fake 客户端/假 subprocess.run，不需要真实 MySQL/Redis。
"""

import base64
import gzip
import json

import pytest

from tests._script_loader import load_script


@pytest.fixture(scope='module')
def restore_mod():
    return load_script('restore')


def _make_backup_gz(tmp_path, records, db=0, version=None):
    """构造一个符合 backup.py 格式的 jsonl.gz 备份文件"""
    path = tmp_path / 'redis_db0_20260101-000000.jsonl.gz'
    meta = {'meta': version if version is not None else 1,
            'tool': 'backup.py', 'ts': '2026-01-01T00:00:00', 'db': db}
    with gzip.open(path, 'wt', encoding='utf-8') as fh:
        fh.write(json.dumps(meta) + '\n')
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + '\n')
    return path


def _b64(b):
    return base64.b64encode(b).decode('ascii')


# ---------------------------------------------------------------- 确认门槛

def test_confirm_requires_yes_in_noninteractive(restore_mod, monkeypatch):
    monkeypatch.setattr('sys.stdin.isatty', lambda: False)
    assert restore_mod._confirm('prompt', yes=False) is False
    assert restore_mod._confirm('prompt', yes=True) is True


# ---------------------------------------------------------------- MySQL 恢复

class _FakeRunResult:
    def __init__(self, returncode=0, stderr=b''):
        self.returncode = returncode
        self.stderr = stderr


@pytest.fixture
def fake_mysql_run(monkeypatch):
    """拦截 subprocess.run：记录 cmd/input/env，返回可控的 result"""
    calls = []
    holder = {'result': _FakeRunResult()}

    def fake_run(cmd, input=None, env=None, **kw):
        calls.append({'cmd': cmd, 'input': input, 'env': env})
        return holder['result']

    monkeypatch.setattr('subprocess.run', fake_run)
    monkeypatch.setattr('shutil.which', lambda name: '/usr/bin/mysql')
    return calls, holder


def _make_dump_gz(tmp_path, content=b'CREATE DATABASE IF NOT EXISTS appdb;\nUSE appdb;\n'):
    path = tmp_path / 'mysql_appdb_20260101-000000.sql.gz'
    with gzip.open(path, 'wb') as fh:
        fh.write(content)
    return path


def test_restore_mysql_pipes_decompressed_sql(restore_mod, fake_mysql_run, tmp_path):
    calls, _ = fake_mysql_run
    dump = _make_dump_gz(tmp_path)
    uri = 'mysql+pymysql://app:secretpw@127.0.0.1:3306/appdb'

    assert restore_mod.restore_mysql(dump, uri, yes=True) is True

    call = calls[-1]
    assert call['cmd'][0] == 'mysql'
    assert '--user=app' in call['cmd']
    assert call['env'].get('MYSQL_PWD') == 'secretpw'
    sql = call['input'].decode('utf-8')
    assert 'create database' in sql.lower()
    assert 'use appdb' in sql.lower()


def test_restore_mysql_failure_reports_stderr(restore_mod, fake_mysql_run, tmp_path):
    calls, holder = fake_mysql_run
    holder['result'] = _FakeRunResult(returncode=1, stderr=b'ERROR 1045 (28000): Access denied')
    dump = _make_dump_gz(tmp_path)

    assert restore_mod.restore_mysql(dump, 'mysql+pymysql://u:p@h:3306/db', yes=True) is False


def test_restore_mysql_missing_file(restore_mod, tmp_path):
    assert restore_mod.restore_mysql(tmp_path / 'nope.sql.gz',
                                     'mysql+pymysql://u:p@h:3306/db', yes=True) is False


def test_restore_mysql_no_yes_noninteractive_refuses(restore_mod, fake_mysql_run, tmp_path,
                                                     monkeypatch):
    calls, _ = fake_mysql_run
    dump = _make_dump_gz(tmp_path)
    monkeypatch.setattr('sys.stdin.isatty', lambda: False)

    assert restore_mod.restore_mysql(dump, 'mysql+pymysql://u:p@h:3306/db', yes=False) is False
    assert calls == []          # 拒绝时绝不能碰客户端


def test_restore_mysql_rewrite_db(restore_mod, fake_mysql_run, tmp_path):
    calls, _ = fake_mysql_run
    content = (b'CREATE DATABASE IF NOT EXISTS `appdb`;\nUSE `appdb`;\n'
               b"INSERT INTO t VALUES ('appdb');\n"
               b'CREATE TABLE xappdb_keep(id int);\n')
    path = tmp_path / 'mysql_appdb_20260101-000000.sql.gz'
    with gzip.open(path, 'wb') as fh:
        fh.write(content)

    assert restore_mod.restore_mysql(path, 'mysql+pymysql://u:p@h:3306/appdb',
                                     yes=True, rewrite_db=('appdb', 'appdb_drill')) is True

    sql = calls[-1]['input'].decode('utf-8')
    assert 'CREATE DATABASE IF NOT EXISTS `appdb_drill`;' in sql
    assert 'USE `appdb_drill`;' in sql
    assert "'appdb_drill'" in sql        # 数据值同样被重写（--help 与文档已明示）
    assert 'xappdb_keep' in sql          # 单词边界保护：xappdb 不被误伤


# ---------------------------------------------------------------- Redis 恢复

class _FakeRedisClient:
    def __init__(self):
        self.calls = []          # [(method, args...)]
        self.flushed = False

    def ping(self):
        return True

    def close(self):
        pass

    def flushdb(self):
        self.flushed = True

    def set(self, key, value):
        self.calls.append(('set', key, value))

    def hset(self, key, mapping=None):
        self.calls.append(('hset', key, mapping))

    def rpush(self, key, *values):
        self.calls.append(('rpush', key, values))

    def sadd(self, key, *members):
        self.calls.append(('sadd', key, members))

    def zadd(self, key, pairs):
        self.calls.append(('zadd', key, pairs))

    def pexpire(self, key, ms):
        self.calls.append(('pexpire', key, ms))


@pytest.fixture
def fake_redis(monkeypatch):
    """拦截 redis.Redis 类：返回 fake 客户端并记录连接池里的 db 编号"""
    client = _FakeRedisClient()
    captured = {}

    def fake_redis_cls(connection_pool=None, **kw):
        captured['db'] = connection_pool.connection_kwargs.get('db')
        return client

    import redis as redis_lib
    monkeypatch.setattr(redis_lib, 'Redis', fake_redis_cls)
    return client, captured


def test_restore_redis_replays_all_types_with_ttl(restore_mod, fake_redis, tmp_path):
    client, _ = fake_redis
    records = [
        {'t': 'str', 'k': 's1', 'v': _b64(b'v1'), 'ttl': 3600},
        {'t': 'hash', 'k': 'h1', 'v': [[_b64(b'f'), _b64(b'v')]]},
        {'t': 'list', 'k': 'l1', 'v': [_b64(b'a'), _b64(b'b')]},
        {'t': 'set', 'k': 'st1', 'v': [_b64(b'x')]},
        {'t': 'zset', 'k': 'z1', 'v': [[_b64(b'm'), 2.5]]},
        {'t': 'str', 'k64': True, 'k': _b64(b'\xff\xfe'), 'v': _b64(b'bin')},
    ]
    path = _make_backup_gz(tmp_path, records, db=0)

    assert restore_mod.restore_redis(path, 'redis://127.0.0.1:6379/0', yes=True) is True

    assert ('set', b's1', b'v1') in client.calls
    assert ('hset', b'h1', {b'f': b'v'}) in client.calls
    assert ('rpush', b'l1', (b'a', b'b')) in client.calls
    assert ('sadd', b'st1', (b'x',)) in client.calls
    assert ('zadd', b'z1', {b'm': 2.5}) in client.calls
    assert ('set', b'\xff\xfe', b'bin') in client.calls      # 非 UTF-8 键还原
    assert ('pexpire', b's1', 3600) in client.calls          # TTL 续期
    # 只有带 ttl 的记录才续期
    assert [c for c in client.calls if c[0] == 'pexpire'] == [('pexpire', b's1', 3600)]


def test_restore_redis_db_override_and_flush(restore_mod, fake_redis, tmp_path):
    client, captured = fake_redis
    path = _make_backup_gz(tmp_path, [{'t': 'str', 'k': 'k', 'v': _b64(b'v')}], db=0)

    assert restore_mod.restore_redis(path, 'redis://127.0.0.1:6379/0',
                                     db=5, flush=True, yes=True) is True
    assert client.flushed is True
    # 回归：--db 覆盖必须真正生效（from_url 的 db 关键字参数会被 URL 里的 /0 吃掉）
    assert captured['db'] == 5


def test_restore_redis_defaults_to_meta_db(restore_mod, fake_redis, tmp_path):
    _, captured = fake_redis
    path = _make_backup_gz(tmp_path, [{'t': 'str', 'k': 'k', 'v': _b64(b'v')}], db=7)

    assert restore_mod.restore_redis(path, 'redis://127.0.0.1:6379/0', yes=True) is True
    assert captured['db'] == 7


def test_restore_redis_rejects_bad_version(restore_mod, fake_redis, tmp_path):
    path = _make_backup_gz(tmp_path, [], version=999)
    assert restore_mod.restore_redis(path, 'redis://127.0.0.1:6379/0', yes=True) is False


def test_restore_redis_no_yes_noninteractive_refuses(restore_mod, fake_redis, tmp_path, monkeypatch):
    client, _ = fake_redis
    path = _make_backup_gz(tmp_path, [{'t': 'str', 'k': 'k', 'v': _b64(b'v')}])
    monkeypatch.setattr('sys.stdin.isatty', lambda: False)

    assert restore_mod.restore_redis(path, 'redis://127.0.0.1:6379/0', yes=False) is False
    assert client.calls == []            # 拒绝时不得写任何键


def test_restore_redis_missing_file(restore_mod, fake_redis, tmp_path):
    assert restore_mod.restore_redis(tmp_path / 'nope.jsonl.gz',
                                     'redis://127.0.0.1:6379/0', yes=True) is False
