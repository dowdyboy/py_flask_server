#!/usr/bin/env python
"""MySQL / PostgreSQL / Redis 恢复工具（数据保护运维脚本，backup.py 的逆操作）

用法：
    # MySQL：把备份文件恢复到 SQLALCHEMY_URI 指向的库（交互确认）
    python scripts/restore.py mysql backups/mysql_appdb_20261218-0330.sql.gz
    python scripts/restore.py mysql FILE --target-uri "mysql+pymysql://u:p@127.0.0.1:3306/appdb_drill"
    python scripts/restore.py mysql FILE --yes                 # 非交互（脚本/演练环境）
    python scripts/restore.py mysql FILE --exec-prefix "docker compose exec -T -e MYSQL_PWD mysql"
    python scripts/restore.py mysql FILE --rewrite-db appdb:appdb_drill --yes   # 同服务器演练

    # PostgreSQL：把备份文件恢复到 SQLALCHEMY_URI 指向的库（交互确认）
    python scripts/restore.py postgres backups/postgres_appdb_20261218-0330.sql.gz
    python scripts/restore.py postgres FILE --target-uri "postgresql+psycopg://u:p@127.0.0.1:5432/appdb_drill" --yes
    python scripts/restore.py postgres FILE --exec-prefix "docker compose exec -T -e PGPASSWORD postgres"

    # Redis：把逻辑备份重放到目标 db（交互确认）
    python scripts/restore.py redis backups/redis_db0_20261218-0330.jsonl.gz
    python scripts/restore.py redis FILE --db 3 --yes          # 恢复到指定 db
    python scripts/restore.py redis FILE --flush-db --yes      # 先 FLUSHDB 再重放（危险）

安全：
    - 恢复是**破坏性**操作（写数据、覆盖同名键）：交互模式必须输入 yes 才执行；
      --yes 跳过确认，只用于自动化脚本与演练环境。
    - MySQL dump 自带 CREATE DATABASE / USE 语句：--target-uri 只换**连接目标**
      （恢复出的库名仍是备份文件里的库名，适合恢复到另一台服务器）；同服务器
      演练请用 --rewrite-db old:new 重写库名（数据里的同名字符串也会被重写，
      演练场景可接受，生产覆盖前务必核对）。
    - PostgreSQL dump 是纯 SQL（pg_dump 默认不带 CREATE DATABASE/USE）：对象
      恢复到 --target-uri 指向的库里——演练直接指向演练库即可，**无需
      --rewrite-db**。恢复是"追加式"执行：同名对象已存在时对应语句报错
      （psql 默认继续执行其余语句，结束时按错误情况返回非零）；覆盖式演练
      请先 drop 目标库或换空库。
    - Redis 只重放备份里记录的键类型；TTL 按"备份时刻的剩余时间"续期
      （即恢复后 1 小时才过期的键，恢复后仍约 1 小时过期，不会复活成永久键）。
    - 退出码：0 = 成功；1 = 失败或用户取消。
"""

import argparse
import base64
import gzip
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from flask_server import config                                # noqa: E402  （自动加载 .env）

BACKUP_FORMAT_VERSION = 1


def _mask_uri(uri: str) -> str:
    import re
    return re.sub(r'(://[^:/@]*:)[^/?#]*(@)', r'\1***\2', uri)


def _confirm(prompt: str, yes: bool) -> bool:
    """交互确认：非 tty 且没有 --yes 时直接拒绝（防误操作进自动化）"""
    if yes:
        return True
    if not sys.stdin.isatty():
        print('[FAIL] 非交互环境必须加 --yes 确认（恢复是破坏性操作）')
        return False
    answer = input(f'{prompt}输入 yes 继续：')
    if answer.strip().lower() != 'yes':
        print('[PASS] 用户取消，未执行任何写操作')
        return False
    return True


def _decode_key(record: dict) -> bytes:
    if record.get('k64'):
        return base64.b64decode(record['k'])
    return record['k'].encode('utf-8')


def _apply_rewrite(sql: str, old: str, new: str) -> str:
    """重写库名引用：`old`（反引号形式）与独立单词 old 都替换为 new。

    数据值里的同名字符串也会被重写——演练场景可接受（与 pt-find-and-replace
    同类工具行为一致），文档与 --help 已明示。
    """
    pattern = re.compile(r'`' + re.escape(old) + r'`|\b' + re.escape(old) + r'\b')
    return pattern.sub(lambda m: f'`{new}`' if m.group(0).startswith('`') else new, sql)


def restore_mysql(path: Path, uri: str, exec_prefix: str = None, yes: bool = False,
                  rewrite_db: tuple = None) -> bool:
    """mysql 客户端执行 dump SQL（gzip 解压后经 stdin 灌入）"""
    if not path.is_file():
        print(f'[FAIL] 备份文件不存在: {path}')
        return False
    if not _confirm(f'即将把 {path.name} 恢复到 {_mask_uri(uri)}，目标库数据将被改写。', yes):
        return False

    from sqlalchemy.engine import make_url
    url = make_url(uri)
    prefix_args = shlex.split(exec_prefix) if exec_prefix else []
    if not exec_prefix and shutil.which('mysql') is None:
        print('[FAIL] 找不到 mysql 客户端：请安装 mysql-client，或用 --exec-prefix 在容器内执行，例如：')
        print('       python scripts/restore.py mysql FILE --exec-prefix "docker compose exec -T -e MYSQL_PWD mysql"')
        return False
    conn_args = []
    if url.username:
        conn_args.append(f'--user={url.username}')
    if not exec_prefix:
        conn_args.insert(0, f'--host={url.host}')
        conn_args.insert(1, f'--port={url.port or 3306}')

    cmd = prefix_args + ['mysql'] + conn_args
    env = dict(os.environ)
    if url.password:
        env['MYSQL_PWD'] = url.password

    # 整文件载入内存：rewrite 需要完整文本（避免库名跨块断裂漏替），且
    # subprocess.run(input=...) 由内部线程正确管理管道——子进程提前退出时
    # communicate 会吞掉 BrokenPipe 并返回其退出码，不会在调用方炸 ValueError。
    # 大库演练注意内存占用（约等于解压后大小）。
    with gzip.open(path, 'rb') as fh:
        payload = fh.read()
    if rewrite_db:
        payload = _apply_rewrite(payload.decode('utf-8'), *rewrite_db).encode('utf-8')

    result = subprocess.run(cmd, input=payload, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode != 0:
        err = result.stderr.decode('utf-8', 'replace')[-500:]
        print(f'[FAIL] mysql 退出码 {result.returncode}: {err}')
        return False
    print(f'[PASS] MySQL 恢复完成: {path.name} → {_mask_uri(uri)}')
    return True


def restore_postgres(path: Path, uri: str, exec_prefix: str = None, yes: bool = False) -> bool:
    """psql 客户端执行 dump SQL（gzip 解压后经 stdin 灌入）

    pg_dump 纯 SQL 不带 CREATE DATABASE/USE：对象恢复到 --target-uri 指向的
    库里（演练直接指向演练库，无需 rewrite）。密码经 PGPASSWORD 传递
    （与 mysql 的 MYSQL_PWD 同策略，不出现在 argv/ps 里）。
    """
    if not path.is_file():
        print(f'[FAIL] 备份文件不存在: {path}')
        return False
    if not _confirm(f'即将把 {path.name} 恢复到 {_mask_uri(uri)}，目标库数据将被改写。', yes):
        return False

    from sqlalchemy.engine import make_url
    url = make_url(uri)
    if not url.database:
        print('[FAIL] 目标 URI 未指定数据库名，无法恢复')
        return False
    prefix_args = shlex.split(exec_prefix) if exec_prefix else []
    if not exec_prefix and shutil.which('psql') is None:
        print('[FAIL] 找不到 psql：请安装 postgresql-client，或用 --exec-prefix 在容器内执行，例如：')
        print('       python scripts/restore.py postgres FILE --exec-prefix "docker compose exec -T -e PGPASSWORD postgres"')
        return False
    # 容器内执行时 host/port 无意义（走本地 socket），不传；用户名必须传
    conn_args = []
    if url.username:
        conn_args.append(f'--username={url.username}')
    if not exec_prefix:
        conn_args.insert(0, f'--host={url.host}')
        conn_args.insert(1, f'--port={url.port or 5432}')

    cmd = prefix_args + ['psql'] + conn_args + [f'--dbname={url.database}']
    env = dict(os.environ)
    if url.password:
        env['PGPASSWORD'] = url.password

    with gzip.open(path, 'rb') as fh:
        payload = fh.read()
    result = subprocess.run(cmd, input=payload, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode != 0:
        err = result.stderr.decode('utf-8', 'replace')[-500:]
        print(f'[FAIL] psql 退出码 {result.returncode}: {err}')
        return False
    print(f'[PASS] PostgreSQL 恢复完成: {path.name} → {_mask_uri(uri)}')
    return True


def _read_backup_records(path: Path):
    """读取 jsonl.gz 备份 → (meta, records)；格式不符时抛 ValueError"""
    meta = None
    records = []
    with gzip.open(path, 'rt', encoding='utf-8') as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if meta is None:
                if obj.get('meta') != BACKUP_FORMAT_VERSION:
                    raise ValueError(f'第 {lineno} 行不是有效的备份 meta（格式版本不符）')
                meta = obj
            else:
                records.append(obj)
    return meta, records


def _redis_client(redis_url: str, db: int):
    """构建指定 db 的客户端（与 backup.py 同一理由：from_url 的 db 关键字参数
    会被 URL 里的 /<db> 覆盖，必须显式 parse 后覆盖）"""
    import redis as redis_lib
    from redis.connection import parse_url
    opts = parse_url(redis_url)
    opts['db'] = db
    return redis_lib.Redis(connection_pool=redis_lib.ConnectionPool(**opts))


def restore_redis(path: Path, redis_url: str, db: int = None,
                  flush: bool = False, yes: bool = False) -> bool:
    """重放逻辑备份到 Redis（默认目标 db 取 REDIS_URL 里的编号，--db 可覆盖）"""
    if not path.is_file():
        print(f'[FAIL] 备份文件不存在: {path}')
        return False
    try:
        meta, records = _read_backup_records(path)
    except (ValueError, json.JSONDecodeError, OSError) as e:
        print(f'[FAIL] 备份文件无法解析: {e}')
        return False
    target_db = db if db is not None else meta.get('db', 0)

    client = _redis_client(redis_url, target_db)
    try:
        client.ping()
    except Exception as e:
        print(f'[FAIL] Redis 连接失败: {e}')
        return False

    if not _confirm(f'即将把 {path.name}（{len(records)} 个键，备份于 {meta.get("ts")}）'
                    f'重放到 db{target_db}{"，并先 FLUSHDB" if flush else ""}。', yes):
        client.close()
        return False

    if flush:
        client.flushdb()
        print('[WARN] 已 FLUSHDB：目标 db 原有键值全部清除')

    restored = 0
    for record in records:
        try:
            _replay_record(client, record)
            restored += 1
        except Exception as e:  # noqa: BLE001  单键失败不中断整体恢复
            print(f'[WARN] 键恢复失败（跳过）: {record.get("k")!r}: {e}')
    client.close()
    print(f'[PASS] Redis 恢复完成: {path.name} → db{target_db}（{restored}/{len(records)} 个键）')
    return restored == len(records)


def _replay_record(client, record: dict):
    key = _decode_key(record)
    t = record['t']
    if t == 'str':
        client.set(key, base64.b64decode(record['v']))
    elif t == 'hash':
        mapping = {base64.b64decode(f): base64.b64decode(v) for f, v in record['v']}
        if mapping:
            client.hset(key, mapping=mapping)
    elif t == 'list':
        values = [base64.b64decode(x) for x in record['v']]
        if values:
            client.rpush(key, *values)
    elif t == 'set':
        members = [base64.b64decode(x) for x in record['v']]
        if members:
            client.sadd(key, *members)
    elif t == 'zset':
        pairs = {base64.b64decode(m): float(s) for m, s in record['v']}
        if pairs:
            client.zadd(key, pairs)
    else:
        raise ValueError(f'未知类型 {t!r}')
    ttl = record.get('ttl')
    if ttl:
        client.pexpire(key, ttl)


def main(argv=None):
    parser = argparse.ArgumentParser(description='MySQL / Redis 恢复（破坏性操作，需确认或 --yes）')
    sub = parser.add_subparsers(dest='command', required=True)

    p_mysql = sub.add_parser('mysql', help='用 mysql 客户端恢复 dump 文件')
    p_mysql.add_argument('path', help='备份文件（backup.py mysql 的产物）')
    p_mysql.add_argument('--target-uri', default=None, help='覆盖 .env 的 SQLALCHEMY_URI')
    p_mysql.add_argument('--exec-prefix', default=None,
                         help='在容器内执行 mysql 客户端的前缀命令')
    p_mysql.add_argument('--rewrite-db', default=None, metavar='OLD:NEW',
                         help='同服务器演练：把 dump 里的库名 old 重写为 new'
                              '（CREATE/USE/数据中的同名串都会被重写）')
    p_mysql.add_argument('--yes', action='store_true', help='跳过交互确认（自动化/演练）')

    p_pg = sub.add_parser('postgres', help='用 psql 客户端恢复 PostgreSQL dump 文件')
    p_pg.add_argument('path', help='备份文件（backup.py postgres 的产物）')
    p_pg.add_argument('--target-uri', default=None,
                      help='覆盖 .env 的 SQLALCHEMY_URI（演练直接指向演练库，无需 rewrite）')
    p_pg.add_argument('--exec-prefix', default=None,
                      help='在容器内执行 psql 的前缀命令')
    p_pg.add_argument('--yes', action='store_true', help='跳过交互确认（自动化/演练）')

    p_redis = sub.add_parser('redis', help='重放逻辑备份到 Redis')
    p_redis.add_argument('path', help='备份文件（backup.py redis 的产物）')
    p_redis.add_argument('--redis-url', default=None, help='覆盖 .env 的 REDIS_URL')
    p_redis.add_argument('--db', type=int, default=None, help='目标 db 编号（默认取备份里的 db）')
    p_redis.add_argument('--flush-db', action='store_true', help='重放前先 FLUSHDB（危险）')
    p_redis.add_argument('--yes', action='store_true', help='跳过交互确认（自动化/演练）')

    args = parser.parse_args(argv)

    if args.command == 'mysql':
        uri = args.target_uri or config.sqlalchemy_uri
        if not uri:
            print('[FAIL] 未配置 SQLALCHEMY_URI（.env 或 --target-uri）')
            return 1
        if uri.lower().startswith('postgres'):
            # 方言守卫：拿错引擎的报错要可操作
            print('[FAIL] 目标是 PostgreSQL URI——请用 "restore.py postgres" 子命令'
                  '（mysql dump 与 postgres dump 格式不同，不可混用）')
            return 1
        rewrite = None
        if args.rewrite_db:
            if ':' not in args.rewrite_db:
                print('[FAIL] --rewrite-db 格式应为 OLD:NEW，例如 appdb:appdb_drill')
                return 1
            old, new = args.rewrite_db.split(':', 1)
            ident = re.compile(r'^[A-Za-z0-9_]+$')
            if not ident.match(old) or not ident.match(new):
                print('[FAIL] --rewrite-db 的库名只能是字母/数字/下划线')
                return 1
            rewrite = (old, new)
        return 0 if restore_mysql(Path(args.path), uri, exec_prefix=args.exec_prefix,
                                  yes=args.yes, rewrite_db=rewrite) else 1

    if args.command == 'postgres':
        uri = args.target_uri or config.sqlalchemy_uri
        if not uri:
            print('[FAIL] 未配置 SQLALCHEMY_URI（.env 或 --target-uri）')
            return 1
        if not uri.lower().startswith('postgres'):
            print('[FAIL] 目标 URI 不是 PostgreSQL——postgres 子命令只接受 postgresql+* 方言'
                  '（mysql 请用 "restore.py mysql"）')
            return 1
        return 0 if restore_postgres(Path(args.path), uri,
                                     exec_prefix=args.exec_prefix, yes=args.yes) else 1

    redis_url = args.redis_url or config.redis_url
    if not redis_url:
        print('[FAIL] 未配置 REDIS_URL（.env 或 --redis-url）')
        return 1
    return 0 if restore_redis(Path(args.path), redis_url, db=args.db,
                              flush=args.flush_db, yes=args.yes) else 1


if __name__ == '__main__':
    sys.exit(main())
