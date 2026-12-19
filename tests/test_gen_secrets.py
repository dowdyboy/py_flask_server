"""密钥生成脚本（scripts/gen_secrets.py）：强度、字符集安全、落盘权限。"""

import re
import stat
import sys

import pytest

from tests._script_loader import load_script


@pytest.fixture(scope='module')
def secrets_mod():
    return load_script('gen_secrets')


_URLSAFE_RE = re.compile(r'^[A-Za-z0-9_-]+$')


def test_secret_key_strength_and_charset(secrets_mod):
    key = secrets_mod.gen_secret_key()
    assert len(key) >= 48                       # token_urlsafe(48) → 64 字符
    assert _URLSAFE_RE.match(key)               # 无 shell/compose 特殊字符
    assert key != secrets_mod.gen_secret_key()  # 两次生成不同


def test_password_charset_safe_for_compose(secrets_mod):
    pw = secrets_mod.gen_password()
    assert len(pw) >= 18
    assert _URLSAFE_RE.match(pw)
    # 明确排除会破坏 .env / docker compose ${VAR} 插值的字符
    assert not re.search(r"""[$`"'\\\s]""", pw)


def test_build_snippet_contains_all_secrets(secrets_mod):
    snippet = secrets_mod.build_snippet()
    for var in ('SECRET_KEY=', 'MYSQL_PASSWORD=', 'MYSQL_ROOT_PASSWORD=', 'REDIS_PASSWORD='):
        assert var in snippet
    # 值不能是模板默认密钥
    assert 'flask-server-scaffold-default-key' not in snippet


def test_build_snippet_secret_key_only(secrets_mod):
    snippet = secrets_mod.build_snippet(secret_key_only=True)
    assert 'SECRET_KEY=' in snippet
    assert 'MYSQL_PASSWORD=' not in snippet


def test_main_stdout(secrets_mod, capsys):
    rc = secrets_mod.main([])
    assert rc == 0
    out = capsys.readouterr().out
    assert out.startswith('#')                  # 首行是生成时间注释
    assert 'SECRET_KEY=' in out


def test_main_write_file_permissions(secrets_mod, tmp_path):
    out_file = tmp_path / '.env.production'
    rc = secrets_mod.main(['--out', str(out_file)])
    assert rc == 0
    assert out_file.exists()
    content = out_file.read_text(encoding='utf-8')
    assert 'SECRET_KEY=' in content
    if sys.platform != 'win32':                 # Windows 的 chmod 只模拟只读位
        mode = stat.S_IMODE(out_file.stat().st_mode)
        assert mode == 0o600


def test_main_refuses_overwrite_without_force(secrets_mod, tmp_path):
    out_file = tmp_path / 'existing.env'
    out_file.write_text('SECRET_KEY=old', encoding='utf-8')

    rc = secrets_mod.main(['--out', str(out_file)])
    assert rc == 1
    assert out_file.read_text(encoding='utf-8') == 'SECRET_KEY=old'   # 未被覆盖

    rc = secrets_mod.main(['--out', str(out_file), '--force'])
    assert rc == 0
    assert 'SECRET_KEY=old' not in out_file.read_text(encoding='utf-8')
