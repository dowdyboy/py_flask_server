#!/usr/bin/env python
"""MySQL / PostgreSQL / Redis 备份工具（数据保护运维脚本）

用法：
    python scripts/backup.py mysql                       # 备份 SQLALCHEMY_URI 指向的库
    python scripts/backup.py postgres                    # 备份 PostgreSQL 库（pg_dump）
    python scripts/backup.py redis                       # 逻辑备份 REDIS_URL 的键值数据
    python scripts/backup.py all                         # 数据库（按 URI 方言自动选）+ Redis

    python scripts/backup.py mysql --output-dir /data/backups --retain 14
    python scripts/backup.py mysql --exec-prefix "docker compose exec -T -e MYSQL_PWD mysql"
    python scripts/backup.py postgres --exec-prefix "docker compose exec -T -e PGPASSWORD postgres"
    python scripts/backup.py redis --all-dbs

说明：
    - 连接串读项目根 .env（SQLALCHEMY_URI / REDIS_URL，环境变量优先），也可用
      --mysql-uri / --postgres-uri / --redis-url 显式覆盖（优先级最高）。
    - MySQL：mysqldump --single-transaction（InnoDB 一致性快照，不锁表）+ gzip。
      宿主机需要 mysqldump（mysql-client 包）；MySQL 跑在容器里时用 --exec-prefix
      在容器内执行（密码经 MYSQL_PWD 环境变量传递，不出现在进程命令行里），
      完整命令示例见 docs/operations-runbook.md「备份与恢复」。
    - PostgreSQL：pg_dump 纯 SQL + gzip（与 mysql 备份同形态，可移植可 grep；
      恢复用 psql，见 restore.py postgres）。宿主机需要 pg_dump（postgresql-client
      包）；容器内执行用 --exec-prefix（密码经 PGPASSWORD 传递，同 mysql 的
      环境变量策略）。`all` 子命令按 SQLALCHEMY_URI 的方言自动选引擎
      （mysql+* → mysqldump；postgresql+* → pg_dump）。
    - Redis：逻辑备份（SCAN + 按类型导出，含剩余 TTL），适合缓存/会话/计数器等
      键值数据；**不是** RDB 文件级快照。需要整实例快照时用 redis-cli --rdb 或
      容器内 BGSAVE（命令见 runbook）。stream 类型的键（任务队列）默认跳过——
      队列是工作数据而非业务数据，且消费者组状态无法有意义地重放。
    - --retain N：自动清理输出目录里 N 天前的旧备份（默认 7；0 = 永不清理）。
    - 退出码：0 = 全部成功；1 = 任一备份失败。
"""

import argparse
import base64
import gzip
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from flask_server import config                                # noqa: E402  （自动加载 .env）

DEFAULT_OUTPUT_DIR = 'backups'
DEFAULT_RETAIN_DAYS = 7
MYSQL_FILE_GLOB = 'mysql_*.sql.gz'
PG_FILE_GLOB = 'postgres_*.sql.gz'
REDIS_FILE_GLOB = 'redis_*.jsonl.gz'
# 逻辑备份格式版本（restore.py 校验；改结构时同步升级）
BACKUP_FORMAT_VERSION = 1
# Redis db 编号范围（--all-dbs 时遍历）
REDIS_DB_COUNT = 16


def _timestamp():
    return datetime.now().strftime('%Y%m%d-%H%M%S')


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode('ascii')


def _key_to_record(key: bytes):
    """键名转可 JSON 序列化的形式；非 UTF-8 键走 base64（k64 标记）"""
    try:
        return {'k': key.decode('utf-8')}
    except UnicodeDecodeError:
        return {'k': _b64(key), 'k64': True}


def cleanup_old_backups(output_dir: Path, retain_days: int):
    """删除输出目录里超过保留期的旧备份（按文件 mtime）；retain_days<=0 不清理"""
    if retain_days <= 0:
        return
    cutoff = time.time() - retain_days * 86400
    removed = []
    for pattern in (MYSQL_FILE_GLOB, PG_FILE_GLOB, REDIS_FILE_GLOB):
        for path in sorted(output_dir.glob(pattern)):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed.append(path.name)
            except OSError as e:
                print(f'[WARN] 清理旧备份失败 {path.name}: {e}')
    for name in removed:
        print(f'[PASS] 清理过期备份: {name}')
    if removed:
        print(f'[PASS] 共清理 {len(removed)} 个过期备份（保留 {retain_days} 天）')


def backup_mysql(uri: str, output_dir: Path, exec_prefix: str = None,
                 with_routines: bool = False) -> bool:
    """mysqldump 逻辑备份单个库 → output_dir/mysql_<db>_<ts>.sql.gz"""
    from sqlalchemy.engine import make_url
    url = make_url(uri)
    db = url.database
    if not db:
        print('[FAIL] SQLALCHEMY_URI 未指定数据库名，无法备份')
        return False

    prefix_args = shlex.split(exec_prefix) if exec_prefix else []
    if not exec_prefix and shutil.which('mysqldump') is None:
        print('[FAIL] 找不到 mysqldump：请安装 mysql-client，或用 --exec-prefix 在容器内执行，例如：')
        print('       python scripts/backup.py mysql --exec-prefix "docker compose exec -T -e MYSQL_PWD mysql"')
        return False
    # 容器内执行时也必须带用户名（容器内客户端默认 root，与 URI 用户不一致）；
    # host/port 在容器内无意义（走本地 socket），不传。
    conn_args = []
    if url.username:
        conn_args.append(f'--user={url.username}')
    if not exec_prefix:
        conn_args.insert(0, f'--host={url.host}')
        conn_args.insert(1, f'--port={url.port or 3306}')

    output_dir.mkdir(parents=True, exist_ok=True)
    out_path = output_dir / f'mysql_{db}_{_timestamp()}.sql.gz'
    # --no-tablespaces：MySQL 8.0 的 mysqldump 默认连带导出表空间信息，这需要**全局**
    # PROCESS 权限——普通业务账号（如 compose 的 app 用户）没有，会直接报
    # "Access denied ... PROCESS privilege ... when trying to dump tablespaces"。
    # InnoDB 数据恢复不依赖表空间信息，跳过是安全的（官方推荐的受限账号做法）。
    cmd = (prefix_args + ['mysqldump', '--single-transaction', '--no-tablespaces',
                          '--triggers', '--default-character-set=utf8mb4']
           + (['--routines'] if with_routines else [])
           + conn_args + ['--databases', db])
    env = dict(os.environ)
    # 密码经 MYSQL_PWD 传递：不出现在 argv（ps 可见）里；
    # exec-prefix 场景由前缀里的 `-e MYSQL_PWD` 把宿主变量转发进容器。
    if url.password:
        env['MYSQL_PWD'] = url.password

    # stdin=DEVNULL：dump 命令不读 stdin，但子进程（尤其 docker exec -i 形态的
    # exec-prefix）会继承并消费父进程的 stdin——脚本在管道/cron/嵌套调用上下文里
    # 运行时，被消费的可能是调用方脚本自身的剩余字节（实测：e2e 脚本经管道执行时
    # 在备份成功后静默终止）。显式断开 stdin 根除该隐患。
    dump = subprocess.Popen(cmd, stdout=subprocess.PIPE, env=env,
                            stdin=subprocess.DEVNULL)
    try:
        with gzip.open(out_path, 'wb') as fh:
            shutil.copyfileobj(dump.stdout, fh)
        rc = dump.wait()
    finally:
        if dump.stdout:
            dump.stdout.close()
    if rc != 0:
        out_path.unlink(missing_ok=True)
        print(f'[FAIL] mysqldump 退出码 {rc}，已删除不完整文件 {out_path.name}')
        return False
    size_kb = out_path.stat().st_size / 1024
    print(f'[PASS] MySQL `{db}` → {out_path}（{size_kb:.1f} KB）')
    return True


def backup_postgres(uri: str, output_dir: Path, exec_prefix: str = None) -> bool:
    """pg_dump 逻辑备份单个库 → output_dir/postgres_<db>_<ts>.sql.gz

    纯 SQL + gzip（与 mysql 备份同形态：可移植、可 grep、恢复走 psql——
    不用 custom 格式是因为它依赖 pg_restore 且不可读）。密码经 PGPASSWORD
    环境变量传递（与 MYSQL_PWD 同策略，不出现在 argv/ps 里）。
    """
    from sqlalchemy.engine import make_url
    url = make_url(uri)
    db = url.database
    if not db:
        print('[FAIL] SQLALCHEMY_URI 未指定数据库名，无法备份')
        return False

    prefix_args = shlex.split(exec_prefix) if exec_prefix else []
    if not exec_prefix and shutil.which('pg_dump') is None:
        print('[FAIL] 找不到 pg_dump：请安装 postgresql-client，或用 --exec-prefix 在容器内执行，例如：')
        print('       python scripts/backup.py postgres --exec-prefix "docker compose exec -T -e PGPASSWORD postgres"')
        return False
    # 容器内执行时 host/port 无意义（走本地 socket），不传；
    # 用户名必须传（容器内客户端默认用户与 URI 用户不一定一致）
    conn_args = []
    if url.username:
        conn_args.append(f'--username={url.username}')
    if not exec_prefix:
        conn_args.insert(0, f'--host={url.host}')
        conn_args.insert(1, f'--port={url.port or 5432}')

    output_dir.mkdir(parents=True, exist_ok=True)
    out_path = output_dir / f'postgres_{db}_{_timestamp()}.sql.gz'
    cmd = prefix_args + ['pg_dump'] + conn_args + [f'--dbname={db}']
    env = dict(os.environ)
    if url.password:
        env['PGPASSWORD'] = url.password

    # stdin=DEVNULL：dump 命令不读 stdin，但子进程（尤其 docker exec -i 形态的
    # exec-prefix）会继承并消费父进程的 stdin——脚本在管道/cron/嵌套调用上下文里
    # 运行时，被消费的可能是调用方脚本自身的剩余字节（实测：e2e 脚本经管道执行时
    # 在备份成功后静默终止）。显式断开 stdin 根除该隐患。
    dump = subprocess.Popen(cmd, stdout=subprocess.PIPE, env=env,
                            stdin=subprocess.DEVNULL)
    try:
        with gzip.open(out_path, 'wb') as fh:
            shutil.copyfileobj(dump.stdout, fh)
        rc = dump.wait()
    finally:
        if dump.stdout:
            dump.stdout.close()
    if rc != 0:
        out_path.unlink(missing_ok=True)
        print(f'[FAIL] pg_dump 退出码 {rc}，已删除不完整文件 {out_path.name}')
        return False
    size_kb = out_path.stat().st_size / 1024
    print(f'[PASS] PostgreSQL `{db}` → {out_path}（{size_kb:.1f} KB）')
    return True


def _serialize_redis_key(client, key: bytes):
    """按类型导出单个键 → 记录 dict；不支持的类型返回 None（调用方跳过并告警）"""
    key_type = client.type(key)
    if key_type == b'string':
        value = client.get(key)
        if value is None:
            return None                      # 扫描与读取之间过期了
        return {'t': 'str', 'v': _b64(value)}
    if key_type == b'hash':
        fields = client.hgetall(key)
        return {'t': 'hash', 'v': [[_b64(f), _b64(v)] for f, v in fields.items()]}
    if key_type == b'list':
        return {'t': 'list', 'v': [_b64(x) for x in client.lrange(key, 0, -1)]}
    if key_type == b'set':
        return {'t': 'set', 'v': [_b64(x) for x in client.smembers(key)]}
    if key_type == b'zset':
        pairs = client.zrange(key, 0, -1, withscores=True)
        return {'t': 'zset', 'v': [[_b64(m), float(s)] for m, s in pairs]}
    return None                              # stream / 其它类型：跳过


def backup_redis_db(client, db_index: int, output_dir: Path) -> bool:
    """备份单个 Redis db → output_dir/redis_db<idx>_<ts>.jsonl.gz"""
    output_dir.mkdir(parents=True, exist_ok=True)
    out_path = output_dir / f'redis_db{db_index}_{_timestamp()}.jsonl.gz'
    count = 0
    skipped = 0
    meta = {'meta': BACKUP_FORMAT_VERSION, 'tool': 'backup.py',
            'ts': datetime.now().isoformat(timespec='seconds'), 'db': db_index}
    try:
        with gzip.open(out_path, 'wt', encoding='utf-8') as fh:
            fh.write(_dumps_line(meta) + '\n')
            for key in client.scan_iter(count=500):
                record = _serialize_redis_key(client, key)
                if record is None:
                    key_type = client.type(key)
                    if key_type not in (b'stream', b'none'):
                        print(f'[WARN] 跳过不支持的类型 {key_type!r}: {_key_to_record(key)}')
                    skipped += 1
                    continue
                ttl = client.pttl(key)
                record.update(_key_to_record(key))
                if ttl is not None and ttl > 0:
                    record['ttl'] = ttl       # 备份时刻的剩余 TTL（恢复时按剩余时间续期）
                fh.write(_dumps_line(record) + '\n')
                count += 1
    except OSError as e:
        out_path.unlink(missing_ok=True)
        print(f'[FAIL] 写备份文件失败 {out_path.name}: {e}')
        return False
    if count == 0:
        print(f'[WARN] Redis db{db_index} 无键值数据（空库或全是 stream），仍生成空备份 {out_path.name}'
              f'（跳过 {skipped} 个键）')
    else:
        print(f'[PASS] Redis db{db_index} → {out_path}（{count} 个键'
              f'{f"，跳过 {skipped} 个" if skipped else ""}）')
    return True


def _dumps_line(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':'))


def _redis_client(redis_url: str, db: int):
    """构建指定 db 的 Redis 客户端。

    不用 Redis.from_url(url, db=N)：URL 里已带 /<db> 时 from_url 的 db 关键字参数
    会被 URL 值覆盖（实测 5.3.1 行为），导致 --db/--all-dbs 实际全落在 URL 的 db 上。
    显式 parse 后覆盖 db 才可靠。
    """
    import redis as redis_lib
    from redis.connection import parse_url
    opts = parse_url(redis_url)
    opts['db'] = db
    return redis_lib.Redis(connection_pool=redis_lib.ConnectionPool(**opts))


def backup_redis(redis_url: str, output_dir: Path, all_dbs: bool = False) -> bool:
    """逻辑备份 Redis（默认只备 REDIS_URL 里的 db；--all-dbs 备 0-15）"""
    from redis.connection import parse_url
    ok = True
    url_db = parse_url(redis_url).get('db', 0)
    db_list = list(range(REDIS_DB_COUNT)) if all_dbs else [url_db]
    for db_index in db_list:
        client = _redis_client(redis_url, db_index)
        try:
            client.ping()
        except Exception as e:
            print(f'[FAIL] Redis db{db_index} 连接失败: {e}')
            ok = False
            continue
        if not backup_redis_db(client, db_index, output_dir):
            ok = False
        client.close()
    return ok


def main(argv=None):
    parser = argparse.ArgumentParser(description='MySQL / Redis 备份（详见各子命令 -h）')
    sub = parser.add_subparsers(dest='command', required=True)

    p_mysql = sub.add_parser('mysql', help='mysqldump 备份 SQLALCHEMY_URI 指向的库')
    p_mysql.add_argument('--mysql-uri', default=None, help='覆盖 .env 的 SQLALCHEMY_URI')
    p_mysql.add_argument('--output-dir', default=DEFAULT_OUTPUT_DIR, help=f'输出目录（默认 {DEFAULT_OUTPUT_DIR}/）')
    p_mysql.add_argument('--retain', type=int, default=DEFAULT_RETAIN_DAYS,
                         help=f'旧备份保留天数（默认 {DEFAULT_RETAIN_DAYS}；0=不清理）')
    p_mysql.add_argument('--exec-prefix', default=None,
                         help='在容器内执行 mysqldump 的前缀命令，如 "docker compose exec -T -e MYSQL_PWD mysql"')
    p_mysql.add_argument('--routines', action='store_true',
                         help='同时导出存储过程/函数（需要账号有相应权限）')

    p_pg = sub.add_parser('postgres', help='pg_dump 备份 PostgreSQL 库')
    p_pg.add_argument('--postgres-uri', '--database-uri', dest='postgres_uri', default=None,
                      help='覆盖 .env 的 SQLALCHEMY_URI（postgresql+* 方言）')
    p_pg.add_argument('--output-dir', default=DEFAULT_OUTPUT_DIR, help=f'输出目录（默认 {DEFAULT_OUTPUT_DIR}/）')
    p_pg.add_argument('--retain', type=int, default=DEFAULT_RETAIN_DAYS,
                     help=f'旧备份保留天数（默认 {DEFAULT_RETAIN_DAYS}；0=不清理）')
    p_pg.add_argument('--exec-prefix', default=None,
                     help='在容器内执行 pg_dump 的前缀命令，如 "docker compose exec -T -e PGPASSWORD postgres"')

    p_redis = sub.add_parser('redis', help='逻辑备份 REDIS_URL 的键值数据（含 TTL）')
    p_redis.add_argument('--redis-url', default=None, help='覆盖 .env 的 REDIS_URL')
    p_redis.add_argument('--output-dir', default=DEFAULT_OUTPUT_DIR, help=f'输出目录（默认 {DEFAULT_OUTPUT_DIR}/）')
    p_redis.add_argument('--retain', type=int, default=DEFAULT_RETAIN_DAYS,
                         help=f'旧备份保留天数（默认 {DEFAULT_RETAIN_DAYS}；0=不清理）')
    p_redis.add_argument('--all-dbs', action='store_true',
                         help='备份全部 16 个 db（默认只备 REDIS_URL 里的 db）')

    p_all = sub.add_parser('all', help='数据库（按 URI 方言自动选 mysql/postgres）+ redis')
    p_all.add_argument('--mysql-uri', '--database-uri', dest='mysql_uri', default=None,
                       help='覆盖 .env 的 SQLALCHEMY_URI（方言自动分发）')
    p_all.add_argument('--redis-url', default=None)
    p_all.add_argument('--output-dir', default=DEFAULT_OUTPUT_DIR)
    p_all.add_argument('--retain', type=int, default=DEFAULT_RETAIN_DAYS)
    p_all.add_argument('--exec-prefix', default=None)
    p_all.add_argument('--routines', action='store_true')
    p_all.add_argument('--all-dbs', action='store_true')

    args = parser.parse_args(argv)
    output_dir = Path(args.output_dir)

    results = []
    if args.command in ('mysql', 'all'):
        uri = args.mysql_uri or config.sqlalchemy_uri
        if not uri:
            print('[FAIL] 未配置 SQLALCHEMY_URI（.env 或 --mysql-uri），跳过 MySQL 备份')
            results.append(False)
        elif args.command == 'mysql' and uri.lower().startswith('postgres'):
            # 方言守卫：拿错引擎的报错要可操作，而不是让 mysqldump 吐一堆协议错误
            print(f'[FAIL] {uri.split("://", 1)[0]} 不是 MySQL URI——postgres 方言请用 '
                  f'"backup.py postgres"（all 子命令会自动分发）')
            results.append(False)
        elif uri.lower().startswith('postgres'):
            results.append(backup_postgres(uri, output_dir,
                                           exec_prefix=args.exec_prefix))
        else:
            results.append(backup_mysql(uri, output_dir,
                                        exec_prefix=args.exec_prefix,
                                        with_routines=args.routines))
    if args.command == 'postgres':
        uri = args.postgres_uri or config.sqlalchemy_uri
        if not uri:
            print('[FAIL] 未配置 SQLALCHEMY_URI（.env 或 --postgres-uri），无法备份')
            results.append(False)
        elif not uri.lower().startswith('postgres'):
            print(f'[FAIL] {uri.split("://", 1)[0]} 不是 PostgreSQL URI——postgres 子命令'
                  f'只接受 postgresql+* 方言（mysql 请用 "backup.py mysql"）')
            results.append(False)
        else:
            results.append(backup_postgres(uri, output_dir,
                                           exec_prefix=args.exec_prefix))
    if args.command in ('redis', 'all'):
        redis_url = args.redis_url or config.redis_url
        if not redis_url:
            print('[FAIL] 未配置 REDIS_URL（.env 或 --redis-url），跳过 Redis 备份')
            results.append(False)
        else:
            results.append(backup_redis(redis_url, output_dir, all_dbs=args.all_dbs))

    cleanup_old_backups(output_dir, args.retain)
    if all(results):
        print(f'[PASS] 备份完成（输出目录 {output_dir}/）')
        return 0
    print('[FAIL] 备份存在失败项，请检查上方输出')
    return 1


if __name__ == '__main__':
    sys.exit(main())
