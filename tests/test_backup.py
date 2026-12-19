"""备份脚本（scripts/backup.py）：命令构造、密码不落 argv、过期清理、Redis 逻辑导出。

全部用 fake 客户端/假 Popen，不需要真实 MySQL/Redis（真实链路由 _e2e 与 runbook 演练覆盖）。
"""

import base64
import gzip
import io
import json
import os
import time

import pytest

from tests._script_loader import load_script


@pytest.fixture(scope='module')
def backup_mod():
    return load_script('backup')


def _age(path, days):
    ts = time.time() - days * 86400
    os.utime(path, (ts, ts))


# ---------------------------------------------------------------- 过期清理

def test_cleanup_removes_only_expired(backup_mod, tmp_path):
    old = tmp_path / 'mysql_appdb_20200101-000000.sql.gz'
    new = tmp_path / 'mysql_appdb_29990101-000000.sql.gz'
    old.write_bytes(b'x')
    new.write_bytes(b'x')
    _age(old, 10)
    _age(new, 1)

    backup_mod.cleanup_old_backups(tmp_path, retain_days=7)

    assert not old.exists()
    assert new.exists()


def test_cleanup_zero_retain_keeps_everything(backup_mod, tmp_path):
    old = tmp_path / 'redis_db0_20200101-000000.jsonl.gz'
    old.write_bytes(b'x')
    _age(old, 365)

    backup_mod.cleanup_old_backups(tmp_path, retain_days=0)

    assert old.exists()


# ---------------------------------------------------------------- MySQL 备份

class _FakePopen:
    """记录 argv/env 并按脚本返回退出码；stdout 是可读流"""

    instances = []

    def __init__(self, cmd, stdout=None, env=None):
        self.cmd = cmd
        self.env = env
        self.stdout = io.BytesIO(b'CREATE TABLE t(id int);\n')
        self.returncode = 0
        _FakePopen.instances.append(self)

    def wait(self):
        return self.returncode


@pytest.fixture
def fake_popen(monkeypatch):
    _FakePopen.instances.clear()
    monkeypatch.setattr('subprocess.Popen', _FakePopen)
    return _FakePopen


def test_backup_mysql_password_not_in_argv(backup_mod, fake_popen, tmp_path, monkeypatch):
    monkeypatch.setattr(backup_mod.shutil, 'which', lambda name: '/usr/bin/mysqldump')
    uri = 'mysql+pymysql://app:secretpw@127.0.0.1:3306/appdb?charset=utf8mb4'

    assert backup_mod.backup_mysql(uri, tmp_path) is True

    proc = _FakePopen.instances[-1]
    joined_argv = ' '.join(proc.cmd)
    assert 'secretpw' not in joined_argv            # 密码不得出现在命令行（ps 可见）
    assert proc.env.get('MYSQL_PWD') == 'secretpw'  # 但必须经环境传递
    assert '--single-transaction' in proc.cmd
    assert '--databases' in proc.cmd and 'appdb' in proc.cmd
    assert '--host=127.0.0.1' in proc.cmd

    out_files = list(tmp_path.glob('mysql_appdb_*.sql.gz'))
    assert len(out_files) == 1
    with gzip.open(out_files[0], 'rb') as fh:
        assert b'CREATE TABLE' in fh.read()


def test_backup_mysql_failure_removes_partial_file(backup_mod, fake_popen, tmp_path, monkeypatch):
    monkeypatch.setattr(backup_mod.shutil, 'which', lambda name: '/usr/bin/mysqldump')

    class _FailingPopen(_FakePopen):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.returncode = 2

    monkeypatch.setattr('subprocess.Popen', _FailingPopen)
    uri = 'mysql+pymysql://app:pw@127.0.0.1:3306/appdb'

    assert backup_mod.backup_mysql(uri, tmp_path) is False
    assert list(tmp_path.glob('mysql_*.sql.gz')) == []   # 不完整文件必须被删除


def test_backup_mysql_missing_mysqldump_guides_exec_prefix(backup_mod, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(backup_mod.shutil, 'which', lambda name: None)

    rc = backup_mod.backup_mysql('mysql+pymysql://u:p@h:3306/db', tmp_path)
    assert rc is False
    # 提示里必须给出容器内执行的替代方案
    assert '--exec-prefix' in capsys.readouterr().out


def test_backup_mysql_exec_prefix_omits_host(backup_mod, fake_popen, tmp_path):
    uri = 'mysql+pymysql://app:pw@mysql:3306/appdb'

    assert backup_mod.backup_mysql(uri, tmp_path,
                                   exec_prefix='docker compose exec -T -e MYSQL_PWD mysql') is True

    proc = _FakePopen.instances[-1]
    assert proc.cmd[:6] == ['docker', 'compose', 'exec', '-T', '-e', 'MYSQL_PWD']
    assert 'mysqldump' in proc.cmd
    assert '--user=app' in proc.cmd
    assert not any(a.startswith('--host') for a in proc.cmd)   # 容器内走 socket


# ---------------------------------------------------------------- Redis 逻辑备份

class _FakeRedis:
    """最小键值替身：支持 backup_redis_db 用到的命令"""

    def __init__(self, data):
        # data: {key: (type, payload)}；type ∈ b'string'/b'hash'/b'list'/b'set'/b'zset'/b'stream'
        self.data = data
        self.ttls = {}

    def scan_iter(self, count=500):
        return iter(list(self.data.keys()))

    def type(self, key):
        return self.data[key][0]

    def get(self, key):
        return self.data[key][1]

    def hgetall(self, key):
        return self.data[key][1]

    def lrange(self, key, start, stop):
        return self.data[key][1]

    def smembers(self, key):
        return set(self.data[key][1])

    def zrange(self, key, start, stop, withscores=False):
        pairs = self.data[key][1]
        return pairs if withscores else [m for m, _ in pairs]

    def pttl(self, key):
        return self.ttls.get(key, -1)

    def close(self):
        pass


def _b64(b):
    return base64.b64encode(b).decode('ascii')


def test_backup_redis_exports_all_supported_types(backup_mod, tmp_path):
    data = {
        b'str:key': (b'string', b'value1'),
        b'hash:key': (b'hash', {b'f1': b'v1'}),
        b'list:key': (b'list', [b'a', b'b']),
        b'set:key': (b'set', [b'x']),
        b'zset:key': (b'zset', [(b'm1', 1.5)]),
        b'stream:key': (b'stream', None),          # 任务队列类：跳过
    }
    client = _FakeRedis(data)
    client.ttls[b'str:key'] = 3600

    assert backup_mod.backup_redis_db(client, 0, tmp_path) is True

    files = list(tmp_path.glob('redis_db0_*.jsonl.gz'))
    assert len(files) == 1
    lines = []
    with gzip.open(files[0], 'rt', encoding='utf-8') as fh:
        for line in fh:
            lines.append(json.loads(line))

    meta = lines[0]
    assert meta['meta'] == backup_mod.BACKUP_FORMAT_VERSION
    assert meta['db'] == 0

    records = {r['k']: r for r in lines[1:]}
    assert records['str:key'] == {'t': 'str', 'k': 'str:key', 'v': _b64(b'value1'), 'ttl': 3600}
    assert records['hash:key']['t'] == 'hash'
    assert records['hash:key']['v'] == [[_b64(b'f1'), _b64(b'v1')]]
    assert records['list:key']['v'] == [_b64(b'a'), _b64(b'b')]
    assert records['set:key']['v'] == [_b64(b'x')]
    assert records['zset:key']['v'] == [[_b64(b'm1'), 1.5]]
    assert 'stream:key' not in records              # stream 不进备份


def test_backup_redis_non_utf8_key_uses_b64(backup_mod, tmp_path):
    raw_key = b'\xff\xfekey'
    client = _FakeRedis({raw_key: (b'string', b'v')})

    assert backup_mod.backup_redis_db(client, 2, tmp_path) is True

    files = list(tmp_path.glob('redis_db2_*.jsonl.gz'))
    with gzip.open(files[0], 'rt', encoding='utf-8') as fh:
        lines = [json.loads(x) for x in fh]
    record = lines[1]
    assert record['k64'] is True
    assert base64.b64decode(record['k']) == raw_key


def test_key_to_record_roundtrip(backup_mod):
    rec = backup_mod._key_to_record('普通键'.encode('utf-8'))
    assert rec == {'k': '普通键'}
    # 0xFF 永远不是合法 UTF-8 起始字节 → 必须走 base64 分支
    # （注意 \x00\x01 是合法 UTF-8 码点，不会触发该分支）
    rec64 = backup_mod._key_to_record(b'\xff\xfe')
    assert rec64['k64'] is True
    assert base64.b64decode(rec64['k']) == b'\xff\xfe'


def test_backup_redis_targets_url_db(backup_mod, monkeypatch, tmp_path):
    # 回归：Redis.from_url(url, db=N) 的 db 关键字参数会被 URL 里的 /<db> 覆盖，
    # 客户端构建必须显式 parse 后覆盖 db（否则 --db/--all-dbs 全部落在 URL 的 db 上）
    seen = []

    class _NoopClient:
        def ping(self):
            return True

        def close(self):
            pass

        def scan_iter(self, count=500):
            return iter([])

    def fake_client(url, db):
        seen.append(db)
        return _NoopClient()

    monkeypatch.setattr(backup_mod, '_redis_client', fake_client)
    assert backup_mod.backup_redis('redis://127.0.0.1:6379/3', tmp_path) is True
    assert seen == [3]

    seen.clear()
    assert backup_mod.backup_redis('redis://127.0.0.1:6379/3', tmp_path, all_dbs=True) is True
    assert seen == list(range(16))


def test_backup_redis_unconfigured_url_exits(backup_mod, monkeypatch, capsys):
    # main() 路径：未配置 REDIS_URL 时应报 FAIL 并返回 1（不抛 traceback）
    monkeypatch.setattr(backup_mod.config, 'redis_url', None)
    monkeypatch.setattr(backup_mod.config, 'sqlalchemy_uri', None)
    rc = backup_mod.main(['all', '--output-dir', 'backups'])
    assert rc == 1
    out = capsys.readouterr().out
    assert '未配置 SQLALCHEMY_URI' in out
    assert '未配置 REDIS_URL' in out
