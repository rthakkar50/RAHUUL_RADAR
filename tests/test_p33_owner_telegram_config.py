import io
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import scripts.p33_owner_telegram_config as p33


DUMMY_TOKEN = "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ12345"
DUMMY_CHAT_ID = "987654321"


class _FakeResp:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self) -> bytes:
        return self._body


def _make_fake_urlopen(me_ok=True, wh_ok=True, webhook_url="", invalid_json=False, me_status=200, wh_status=200):
    def _fake(url, timeout=10):
        if invalid_json:
            return _FakeResp(200, b"{not-json")
        if url.endswith("/getMe"):
            return _FakeResp(me_status, json.dumps({"ok": me_ok, "result": {"id": 111, "username": "secret_bot", "first_name": "Secret"}}).encode())
        if url.endswith("/getWebhookInfo"):
            return _FakeResp(wh_status, json.dumps({"ok": wh_ok, "result": {"url": webhook_url, "pending_update_count": 3}}).encode())
        raise AssertionError(f"Unexpected URL: {url}")
    return _fake


def _setup_isolated_env(tmp_path: Path):
    env_file = tmp_path / ".env"
    cfg_file = tmp_path / "config.json"
    bdir = tmp_path / "backups" / "telegram_pre_deploy"
    bdir.mkdir(parents=True, mode=0o700)
    os.chmod(bdir, 0o700)

    env_file.write_text("# header comment\nOTHER_KEY=keep_me\n\nTELEGRAM_TOKEN=old_placeholder\n", encoding="utf-8")
    os.chmod(env_file, 0o600)
    cfg_file.write_text('{"env": "test"}', encoding="utf-8")
    os.chmod(cfg_file, 0o600)

    b_env = bdir / ".env.bak"
    b_cfg = bdir / "config.json.bak"
    b_env.write_text(env_file.read_text(encoding="utf-8"), encoding="utf-8")
    b_cfg.write_text(cfg_file.read_text(encoding="utf-8"), encoding="utf-8")
    os.chmod(b_env, 0o600)
    os.chmod(b_cfg, 0o600)
    return env_file, cfg_file, bdir, b_env, b_cfg


def _run_step1_bash(env_file: Path, cfg_file: Path, bdir: Path, check_owner: bool = False):
    owner_chk = '[ "$(stat -c \'%U:%G\' "$BACKUP_DIR")" = "opc:opc" ] || exit 1' if check_owner else "true"
    script = f"""
set -euo pipefail
umask 077
ENV_FILE="{env_file}"
CFG_FILE="{cfg_file}"
BACKUP_DIR="{bdir}"
if [ -e "$BACKUP_DIR" ] || [ -L "$BACKUP_DIR" ]; then
  echo "BACKUP_DIR ALREADY EXISTS"
  exit 1
fi
mkdir "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
[ -d "$BACKUP_DIR" ] && [ ! -L "$BACKUP_DIR" ] || exit 1
{owner_chk}
[ -f "$ENV_FILE" ] && [ ! -L "$ENV_FILE" ] || exit 1
[ -f "$CFG_FILE" ] && [ ! -L "$CFG_FILE" ] || exit 1
cp -p "$ENV_FILE" "$BACKUP_DIR/.env.bak"
cp -p "$CFG_FILE" "$BACKUP_DIR/config.json.bak"
chmod 600 "$BACKUP_DIR/.env.bak" "$BACKUP_DIR/config.json.bak"
for bf in "$BACKUP_DIR/.env.bak" "$BACKUP_DIR/config.json.bak"; do
  [ -f "$bf" ] && [ ! -L "$bf" ] && [ -s "$bf" ] || exit 1
done
chmod 600 "$ENV_FILE"
echo "STEP1_OK"
"""
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True)


# 1-5: Format validation & authorization disclaimer
def test_01_valid_token_format():
    assert p33.validate_token_format(DUMMY_TOKEN) is True


def test_02_invalid_token_format():
    assert p33.validate_token_format("") is False
    assert p33.validate_token_format("your_token_here") is False
    assert p33.validate_token_format("bad-format") is False


def test_03_valid_chat_id_format():
    assert p33.validate_chat_id_format(DUMMY_CHAT_ID) is True
    assert p33.validate_chat_id_format("-1001234567890") is True
    assert p33.validate_chat_id_format("@my_channel") is True


def test_04_invalid_chat_id_format():
    assert p33.validate_chat_id_format("") is False
    assert p33.validate_chat_id_format("placeholder_chat_id") is False
    assert p33.validate_chat_id_format("abc") is False


def test_05_chat_id_authorization_not_falsely_claimed():
    doc = p33.validate_chat_id_format.__doc__ or ""
    assert "does NOT prove" in doc


# 6-15: Backup directory, backup files, symlink & source checks
def test_06_existing_backup_dir_stops_step1(tmp_path):
    env_file, cfg_file, bdir, _, _ = _setup_isolated_env(tmp_path)
    res = _run_step1_bash(env_file, cfg_file, bdir)
    assert res.returncode == 1
    assert "BACKUP_DIR ALREADY EXISTS" in res.stdout


def test_07_existing_backup_file_not_overwritten(tmp_path):
    env_file, cfg_file, bdir, b_env, _ = _setup_isolated_env(tmp_path)
    b_env.write_text("ORIGINAL_BACKUP=1\n", encoding="utf-8")
    res = _run_step1_bash(env_file, cfg_file, bdir)
    assert res.returncode == 1
    assert b_env.read_text(encoding="utf-8") == "ORIGINAL_BACKUP=1\n"


def test_08_backup_dir_symlink_rejected(tmp_path):
    _, _, _, _, _ = _setup_isolated_env(tmp_path)
    real_dir = tmp_path / "real_bdir"
    real_dir.mkdir(mode=0o700)
    sym_dir = tmp_path / "sym_bdir"
    sym_dir.symlink_to(real_dir)
    assert p33.verify_backup_integrity(str(sym_dir), str(sym_dir / ".env.bak"), str(sym_dir / "config.json.bak"),
                                       uid_name_fn=lambda _: "opc", gid_name_fn=lambda _: "opc") is False


def test_09_backup_file_symlink_rejected(tmp_path):
    env_file, _, bdir, b_env, b_cfg = _setup_isolated_env(tmp_path)
    b_env.unlink()
    b_env.symlink_to(env_file)
    assert p33.verify_backup_integrity(str(bdir), str(b_env), str(b_cfg),
                                       uid_name_fn=lambda _: "opc", gid_name_fn=lambda _: "opc") is False


def test_10_missing_backup_rejected(tmp_path):
    _, _, bdir, b_env, b_cfg = _setup_isolated_env(tmp_path)
    b_env.unlink()
    assert p33.verify_backup_integrity(str(bdir), str(b_env), str(b_cfg),
                                       uid_name_fn=lambda _: "opc", gid_name_fn=lambda _: "opc") is False


def test_11_empty_backup_rejected(tmp_path):
    _, _, bdir, b_env, b_cfg = _setup_isolated_env(tmp_path)
    b_env.write_text("", encoding="utf-8")
    assert p33.verify_backup_integrity(str(bdir), str(b_env), str(b_cfg),
                                       uid_name_fn=lambda _: "opc", gid_name_fn=lambda _: "opc") is False


def test_12_incorrect_backup_ownership_rejected(tmp_path):
    _, _, bdir, b_env, b_cfg = _setup_isolated_env(tmp_path)
    assert p33.verify_backup_integrity(str(bdir), str(b_env), str(b_cfg),
                                       uid_name_fn=lambda _: "wrong_user", gid_name_fn=lambda _: "opc") is False


def test_13_incorrect_backup_permission_rejected(tmp_path):
    _, _, bdir, b_env, b_cfg = _setup_isolated_env(tmp_path)
    os.chmod(b_env, 0o644)
    assert p33.verify_backup_integrity(str(bdir), str(b_env), str(b_cfg),
                                       uid_name_fn=lambda _: "opc", gid_name_fn=lambda _: "opc") is False


def test_14_env_symlink_rejected(tmp_path):
    target = tmp_path / "real.env"
    target.write_text("X=1\n", encoding="utf-8")
    sym_env = tmp_path / ".env"
    sym_env.symlink_to(target)
    assert p33.verify_source_env(str(sym_env)) is None


def test_15_config_json_symlink_rejected_in_step1(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("X=1\n", encoding="utf-8")
    real_cfg = tmp_path / "real_cfg.json"
    real_cfg.write_text("{}", encoding="utf-8")
    sym_cfg = tmp_path / "config.json"
    sym_cfg.symlink_to(real_cfg)
    bdir = tmp_path / "new_backups"
    res = _run_step1_bash(env_file, sym_cfg, bdir)
    assert res.returncode == 1


# 16-20: Telegram API & Webhook checks
def test_16_get_me_failure_stops_without_modifying_env(tmp_path):
    env_file, _, bdir, _, _ = _setup_isolated_env(tmp_path)
    before = env_file.read_text(encoding="utf-8")
    buf = io.StringIO()
    rc = p33.run_p33_configuration(
        env_path=str(env_file), backup_dir=str(bdir),
        getpass_fn=lambda p: DUMMY_TOKEN if "TOKEN" in p else DUMMY_CHAT_ID,
        urlopen_fn=_make_fake_urlopen(me_ok=False),
        uid_name_fn=lambda _: "opc", gid_name_fn=lambda _: "opc", chown_fn=lambda *a: None, out=buf,
    )
    assert rc == 1
    assert "getMe: FAIL" in buf.getvalue()
    assert DUMMY_TOKEN not in buf.getvalue()
    assert env_file.read_text(encoding="utf-8") == before


def test_17_get_webhook_info_failure_stops(tmp_path):
    env_file, _, bdir, _, _ = _setup_isolated_env(tmp_path)
    buf = io.StringIO()
    rc = p33.run_p33_configuration(
        env_path=str(env_file), backup_dir=str(bdir),
        getpass_fn=lambda p: DUMMY_TOKEN if "TOKEN" in p else DUMMY_CHAT_ID,
        urlopen_fn=_make_fake_urlopen(wh_ok=False),
        uid_name_fn=lambda _: "opc", gid_name_fn=lambda _: "opc", chown_fn=lambda *a: None, out=buf,
    )
    assert rc == 1
    assert "getWebhookInfo: FAIL" in buf.getvalue()
    assert "Webhook configured: UNKNOWN" in buf.getvalue()


def test_18_invalid_json_response_fails_safely(tmp_path):
    env_file, _, bdir, _, _ = _setup_isolated_env(tmp_path)
    buf = io.StringIO()
    rc = p33.run_p33_configuration(
        env_path=str(env_file), backup_dir=str(bdir),
        getpass_fn=lambda p: DUMMY_TOKEN if "TOKEN" in p else DUMMY_CHAT_ID,
        urlopen_fn=_make_fake_urlopen(invalid_json=True),
        uid_name_fn=lambda _: "opc", gid_name_fn=lambda _: "opc", chown_fn=lambda *a: None, out=buf,
    )
    assert rc == 1
    assert "getMe: FAIL" in buf.getvalue()


def test_19_webhook_configured_stops_without_modifying_env(tmp_path):
    env_file, _, bdir, _, _ = _setup_isolated_env(tmp_path)
    before = env_file.read_text(encoding="utf-8")
    buf = io.StringIO()
    rc = p33.run_p33_configuration(
        env_path=str(env_file), backup_dir=str(bdir),
        getpass_fn=lambda p: DUMMY_TOKEN if "TOKEN" in p else DUMMY_CHAT_ID,
        urlopen_fn=_make_fake_urlopen(webhook_url="https://example.com/hook"),
        uid_name_fn=lambda _: "opc", gid_name_fn=lambda _: "opc", chown_fn=lambda *a: None, out=buf,
    )
    assert rc == 1
    assert "Webhook configured: YES" in buf.getvalue()
    assert env_file.read_text(encoding="utf-8") == before


def test_20_webhook_empty_succeeds_and_no_secret_leaked(tmp_path):
    env_file, _, bdir, _, _ = _setup_isolated_env(tmp_path)
    buf = io.StringIO()
    rc = p33.run_p33_configuration(
        env_path=str(env_file), backup_dir=str(bdir),
        getpass_fn=lambda p: DUMMY_TOKEN if "TOKEN" in p else DUMMY_CHAT_ID,
        urlopen_fn=_make_fake_urlopen(webhook_url=""),
        uid_name_fn=lambda _: "opc", gid_name_fn=lambda _: "opc", chown_fn=lambda *a: None, out=buf,
    )
    out = buf.getvalue()
    assert rc == 0
    assert "Webhook configured: NO" in out
    assert ".env update: PASS" in out
    for forbidden in (DUMMY_TOKEN, DUMMY_CHAT_ID, "secret_bot", "api.telegram.org"):
        assert forbidden not in out


# 21-22: Duplicate target keys & unrelated .env preservation
def test_21_duplicate_target_keys_deduplicated():
    lines = [
        "# comment",
        "TELEGRAM_BOT_TOKEN=old1",
        "OTHER=val",
        "TELEGRAM_BOT_TOKEN=old2",
        "TELEGRAM_CHAT_ID=111",
        "TELEGRAM_CHAT_ID=222",
    ]
    out = p33.update_env_lines(lines, DUMMY_TOKEN, DUMMY_CHAT_ID)
    assert out.count(f"TELEGRAM_BOT_TOKEN={DUMMY_TOKEN}") == 1
    assert out.count(f"TELEGRAM_CHAT_ID={DUMMY_CHAT_ID}") == 1
    assert not any("old1" in l or "old2" in l or "111" in l or "222" in l for l in out)


def test_22_preserves_unrelated_values_and_comments():
    lines = ["# Keep comment", "", "RADAR_WS_URL=ws://127.0.0.1:8000/api/v1/ws", "PAYTM_ENV=prod"]
    out = p33.update_env_lines(lines, DUMMY_TOKEN, DUMMY_CHAT_ID)
    assert out[:4] == lines


# 23-31: Atomic write failures, cleanup, post-checks & manual recovery
def test_23_mkstemp_failure(tmp_path):
    env_file, _, bdir, _, _ = _setup_isolated_env(tmp_path)
    buf = io.StringIO()
    rc = p33.run_p33_configuration(
        env_path=str(env_file), backup_dir=str(bdir),
        getpass_fn=lambda p: DUMMY_TOKEN if "TOKEN" in p else DUMMY_CHAT_ID,
        urlopen_fn=_make_fake_urlopen(),
        uid_name_fn=lambda _: "opc", gid_name_fn=lambda _: "opc", chown_fn=lambda *a: None,
        mkstemp_fn=lambda **kw: (_ for _ in ()).throw(OSError("disk full")),
        out=buf,
    )
    assert rc == 1
    assert ".env update: FAIL" in buf.getvalue()


def test_24_file_write_failure_cleans_temp_file(tmp_path):
    env_file, _, _, _, _ = _setup_isolated_env(tmp_path)
    with patch("scripts.p33_owner_telegram_config.os.fdopen", side_effect=OSError("write err")):
        ok, _, _ = p33.atomic_write_env(str(env_file), "A=1\n", 1000, 1000, chown_fn=lambda *a: None)
    assert ok is False
    assert [p for p in tmp_path.iterdir() if p.name.startswith(".env.")] == []


def test_25_file_fsync_failure_cleans_temp_file(tmp_path):
    env_file, _, _, _, _ = _setup_isolated_env(tmp_path)
    ok, _, _ = p33.atomic_write_env(
        str(env_file), "A=1\n", 1000, 1000,
        uid_name_fn=lambda _: "opc", gid_name_fn=lambda _: "opc", chown_fn=lambda *a: None,
        fsync_fn=lambda fd: (_ for _ in ()).throw(OSError("fsync err")),
    )
    assert ok is False
    assert [p for p in tmp_path.iterdir() if p.name.startswith(".env.")] == []


def test_26_atomic_replace_failure_cleans_temp_file(tmp_path):
    env_file, _, _, _, _ = _setup_isolated_env(tmp_path)
    ok, _, _ = p33.atomic_write_env(
        str(env_file), "A=1\n", 1000, 1000,
        uid_name_fn=lambda _: "opc", gid_name_fn=lambda _: "opc", chown_fn=lambda *a: None,
        replace_fn=lambda s, d: (_ for _ in ()).throw(OSError("replace err")),
    )
    assert ok is False
    assert [p for p in tmp_path.iterdir() if p.name.startswith(".env.")] == []


def test_27_directory_fsync_failure(tmp_path):
    env_file, _, _, _, _ = _setup_isolated_env(tmp_path)
    calls = [0]

    def fail_second_fsync(fd):
        calls[0] += 1
        if calls[0] == 2:
            raise OSError("dir fsync failed")

    ok, _, _ = p33.atomic_write_env(
        str(env_file), "A=1\n", 1000, 1000,
        uid_name_fn=lambda _: "opc", gid_name_fn=lambda _: "opc", chown_fn=lambda *a: None,
        fsync_fn=fail_second_fsync,
    )
    assert ok is False


def test_28_post_replacement_owner_verification_failure(tmp_path):
    env_file, _, bdir, _, _ = _setup_isolated_env(tmp_path)
    calls = [0]

    def uid_fn(_uid):
        calls[0] += 1
        return "opc" if calls[0] <= 3 else "wrong_user"

    buf = io.StringIO()
    rc = p33.run_p33_configuration(
        env_path=str(env_file), backup_dir=str(bdir),
        getpass_fn=lambda p: DUMMY_TOKEN if "TOKEN" in p else DUMMY_CHAT_ID,
        urlopen_fn=_make_fake_urlopen(),
        uid_name_fn=uid_fn, gid_name_fn=lambda _: "opc", chown_fn=lambda *a: None, out=buf,
    )
    assert rc == 1
    assert ".env update: FAIL" in buf.getvalue()
    assert ".env owner: wrong_user:opc" in buf.getvalue()


def test_29_post_replacement_permission_verification_failure(tmp_path):
    env_file, _, _, _, _ = _setup_isolated_env(tmp_path)
    orig_lstat = os.lstat

    def fake_lstat(p):
        st = orig_lstat(p)
        if str(p) == str(env_file):
            # Force mode 0644 on post-check by chmodding right before lstat
            os.chmod(env_file, 0o644)
            return orig_lstat(p)
        return st

    with patch("scripts.p33_owner_telegram_config.os.lstat", side_effect=fake_lstat):
        ok, _, mode_oct = p33.atomic_write_env(
            str(env_file), "A=1\n", 1000, 1000,
            uid_name_fn=lambda _: "opc", gid_name_fn=lambda _: "opc", chown_fn=lambda *a: None,
        )
    assert ok is False
    assert mode_oct == "0644"


def test_30_temp_file_cleanup_verified_after_success(tmp_path):
    env_file, _, bdir, _, _ = _setup_isolated_env(tmp_path)
    buf = io.StringIO()
    rc = p33.run_p33_configuration(
        env_path=str(env_file), backup_dir=str(bdir),
        getpass_fn=lambda p: DUMMY_TOKEN if "TOKEN" in p else DUMMY_CHAT_ID,
        urlopen_fn=_make_fake_urlopen(),
        uid_name_fn=lambda _: "opc", gid_name_fn=lambda _: "opc", chown_fn=lambda *a: None, out=buf,
    )
    assert rc == 0
    assert [p for p in tmp_path.iterdir() if p.name.startswith(".env.")] == []


def test_31_manual_recovery_instructions_present_in_runbook():
    runbook = Path(__file__).resolve().parent.parent / "docs" / "TELEGRAM_DEPLOYMENT_RUNBOOK.md"
    text = runbook.read_text(encoding="utf-8")
    assert "Manual Owner-Approved Recovery" in text
    assert ".env.bak" in text
    assert "does not authorize P4 deployment automatically" in text
