#!/usr/bin/env python3
"""
P3.3 Owner-Only Telegram Credential Configuration & Pre-Verification Script.

- Validates TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID format in memory.
  Note: Chat ID format validation checks syntax only and does NOT prove
  that the chat ID belongs to the authorized owner.
- Verifies Telegram getMe and getWebhookInfo (HTTP 200, ok=true, empty webhook URL)
  BEFORE touching .env.
- Re-verifies backup directory (opc:opc, 0700) and backup files (regular,
  non-symlink, non-empty, opc:opc, 0600) via os.lstat.
- Verifies .env is a regular, non-symlink, readable file.
- Deduplicates only TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID while preserving all
  unrelated lines, comments, blank lines, RADAR_API_KEY, and ws.env.
- Atomically replaces .env via tempfile.mkstemp in the same directory with
  file flush/fsync, os.replace, and parent directory fsync.
- Never prints tokens, chat IDs, URLs, response bodies, or raw exceptions.
"""
import getpass
import grp
import json
import os
import pwd
import re
import stat
import sys
import tempfile
import urllib.request
from typing import Callable, List, Optional, Tuple


DEFAULT_ENV_PATH = "/var/www/RAHUUL_RADAR/.env"
DEFAULT_BACKUP_DIR = "/var/www/RAHUUL_RADAR/backups/telegram_pre_deploy"
TARGET_KEYS = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")


def validate_token_format(token: str) -> bool:
    """Validate Telegram Bot Token syntax (rejects empty and placeholder values)."""
    if not token or not isinstance(token, str):
        return False
    val = token.strip()
    if re.search(r"(your_|dummy|placeholder|example|test_token|mock_|<.*>)", val, re.I):
        return False
    return bool(re.match(r"^\d{6,14}:[A-Za-z0-9_-]{20,}$", val))


def validate_chat_id_format(chat_id: str) -> bool:
    """Validate Chat ID syntax only; does NOT prove owner authorization."""
    if not chat_id or not isinstance(chat_id, str):
        return False
    val = chat_id.strip()
    if re.search(r"(your_|dummy|placeholder|example|test_chat|mock_|<.*>)", val, re.I):
        return False
    return bool(re.match(r"^-?\d{5,20}$", val) or re.match(r"^@[A-Za-z0-9_]{4,32}$", val))


def verify_telegram_api(
    token: str,
    urlopen_fn: Callable = urllib.request.urlopen,
) -> Tuple[bool, bool, str]:
    """
    Call Telegram getMe and getWebhookInfo without leaking token, URL, body, or exception.
    Returns (get_me_ok, get_wh_ok, webhook_status) where webhook_status is YES/NO/UNKNOWN.
    """
    get_me_ok = False
    get_wh_ok = False
    webhook_status = "UNKNOWN"

    try:
        with urlopen_fn(f"https://api.telegram.org/bot{token}/getMe", timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            get_me_ok = bool(getattr(resp, "status", None) == 200 and isinstance(payload, dict) and payload.get("ok") is True)
    except Exception:
        get_me_ok = False

    try:
        with urlopen_fn(f"https://api.telegram.org/bot{token}/getWebhookInfo", timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            if getattr(resp, "status", None) == 200 and isinstance(payload, dict) and payload.get("ok") is True:
                get_wh_ok = True
                result = payload.get("result")
                url = result.get("url") if isinstance(result, dict) else ""
                webhook_status = "YES" if isinstance(url, str) and url.strip() else "NO"
    except Exception:
        get_wh_ok = False
        webhook_status = "UNKNOWN"

    return get_me_ok, get_wh_ok, webhook_status


def _default_uid_name(uid: int) -> str:
    return pwd.getpwuid(uid).pw_name


def _default_gid_name(gid: int) -> str:
    return grp.getgrgid(gid).gr_name


def verify_backup_integrity(
    backup_dir: str,
    backup_env: str,
    backup_cfg: str,
    expected_owner: str = "opc",
    expected_group: str = "opc",
    uid_name_fn: Callable[[int], str] = _default_uid_name,
    gid_name_fn: Callable[[int], str] = _default_gid_name,
) -> bool:
    """Verify backup directory (0700) and both backup files (regular, non-symlink, non-empty, 0600)."""
    def _check_entry(st_obj, expected_mode: int, is_dir: bool) -> bool:
        type_ok = stat.S_ISDIR(st_obj.st_mode) if is_dir else stat.S_ISREG(st_obj.st_mode)
        if not type_ok:
            return False
        owner = uid_name_fn(st_obj.st_uid)
        group = gid_name_fn(st_obj.st_gid)
        return owner == expected_owner and group == expected_group and stat.S_IMODE(st_obj.st_mode) == expected_mode

    try:
        bdir_st = os.lstat(backup_dir)
        benv_st = os.lstat(backup_env)
        bcfg_st = os.lstat(backup_cfg)
        return (
            _check_entry(bdir_st, 0o700, is_dir=True)
            and _check_entry(benv_st, 0o600, is_dir=False)
            and benv_st.st_size > 0
            and _check_entry(bcfg_st, 0o600, is_dir=False)
            and bcfg_st.st_size > 0
        )
    except Exception:
        return False


def verify_source_env(env_path: str) -> Optional[os.stat_result]:
    """Verify .env is a regular non-symlink readable file; returns lstat result or None."""
    try:
        st_obj = os.lstat(env_path)
        if not stat.S_ISREG(st_obj.st_mode):
            return None
        if not os.access(env_path, os.R_OK):
            return None
        return st_obj
    except Exception:
        return None


def update_env_lines(lines: List[str], token: str, chat_id: str) -> List[str]:
    """Preserve unrelated lines/comments/blank lines; retain one active entry per target key."""
    updates = {"TELEGRAM_BOT_TOKEN": token, "TELEGRAM_CHAT_ID": chat_id}
    seen = set()
    new_lines: List[str] = []

    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in line:
            key = line.split("=", 1)[0].strip()
            if key in TARGET_KEYS:
                if key not in seen:
                    new_lines.append(f"{key}={updates[key]}")
                    seen.add(key)
                continue
        new_lines.append(line)

    for key in TARGET_KEYS:
        if key not in seen:
            new_lines.append(f"{key}={updates[key]}")

    return new_lines


def atomic_write_env(
    env_path: str,
    content: str,
    orig_uid: int,
    orig_gid: int,
    expected_owner: str = "opc",
    expected_group: str = "opc",
    uid_name_fn: Callable[[int], str] = _default_uid_name,
    gid_name_fn: Callable[[int], str] = _default_gid_name,
    chown_fn: Callable[[str, int, int], None] = os.chown,
    mkstemp_fn: Callable = tempfile.mkstemp,
    replace_fn: Callable[[str, str], None] = os.replace,
    fsync_fn: Callable[[int], None] = os.fsync,
) -> Tuple[bool, str, str]:
    """
    Atomically write .env in the same directory with file + directory fsync and post-checks.
    Returns (success, owner_group_str, mode_oct_str).
    """
    env_dir = os.path.dirname(os.path.abspath(env_path))
    tmp_path = ""
    try:
        fd, tmp_path = mkstemp_fn(prefix=".env.", dir=env_dir)
    except Exception:
        return False, "unknown:unknown", "0000"

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            fsync_fn(f.fileno())
        os.chmod(tmp_path, 0o600)
        chown_fn(tmp_path, orig_uid, orig_gid)
        replace_fn(tmp_path, env_path)

        dir_fd = os.open(env_dir, os.O_RDONLY)
        try:
            fsync_fn(dir_fd)
        finally:
            os.close(dir_fd)
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        return False, "unknown:unknown", "0000"

    try:
        post_st = os.lstat(env_path)
        owner_name = uid_name_fn(post_st.st_uid)
        group_name = gid_name_fn(post_st.st_gid)
        mode_oct = f"{stat.S_IMODE(post_st.st_mode):04o}"
        ok = (
            stat.S_ISREG(post_st.st_mode)
            and owner_name == expected_owner
            and group_name == expected_group
            and mode_oct == "0600"
        )
        return ok, f"{owner_name}:{group_name}", mode_oct
    except Exception:
        return False, "unknown:unknown", "0000"


def run_p33_configuration(
    env_path: str = DEFAULT_ENV_PATH,
    backup_dir: str = DEFAULT_BACKUP_DIR,
    getpass_fn: Callable[[str], str] = getpass.getpass,
    urlopen_fn: Callable = urllib.request.urlopen,
    expected_owner: str = "opc",
    expected_group: str = "opc",
    uid_name_fn: Callable[[int], str] = _default_uid_name,
    gid_name_fn: Callable[[int], str] = _default_gid_name,
    chown_fn: Callable[[str, int, int], None] = os.chown,
    mkstemp_fn: Callable = tempfile.mkstemp,
    replace_fn: Callable[[str, str], None] = os.replace,
    fsync_fn: Callable[[int], None] = os.fsync,
    out=sys.stdout,
) -> int:
    """Execute the full sanitized P3.3 owner configuration workflow."""
    tok = getpass_fn("Enter existing TELEGRAM_BOT_TOKEN (hidden): ").strip()
    cid = getpass_fn("Enter authorized TELEGRAM_CHAT_ID (hidden): ").strip()

    tok_ok = validate_token_format(tok)
    cid_ok = validate_chat_id_format(cid)
    print("TELEGRAM_BOT_TOKEN:", "VALID FORMAT" if tok_ok else "INVALID FORMAT", file=out)
    print("TELEGRAM_CHAT_ID:", "VALID FORMAT" if cid_ok else "INVALID FORMAT", file=out)
    if not (tok_ok and cid_ok):
        return 1

    get_me_ok, get_wh_ok, webhook_status = verify_telegram_api(tok, urlopen_fn=urlopen_fn)
    print("getMe:", "PASS" if get_me_ok else "FAIL", file=out)
    print("getWebhookInfo:", "PASS" if get_wh_ok else "FAIL", file=out)
    print("Webhook configured:", webhook_status, file=out)
    if not (get_me_ok and get_wh_ok and webhook_status == "NO"):
        return 1

    backup_env = os.path.join(backup_dir, ".env.bak")
    backup_cfg = os.path.join(backup_dir, "config.json.bak")
    backups_ok = verify_backup_integrity(
        backup_dir,
        backup_env,
        backup_cfg,
        expected_owner=expected_owner,
        expected_group=expected_group,
        uid_name_fn=uid_name_fn,
        gid_name_fn=gid_name_fn,
    )
    print(".env backup:", "VERIFIED" if backups_ok else "FAIL", file=out)
    if not backups_ok:
        return 1

    orig_st = verify_source_env(env_path)
    if orig_st is None:
        print(".env update: FAIL", file=out)
        print("Manual owner-approved recovery may be required using .env.bak.", file=out)
        return 1

    with open(env_path, "r", encoding="utf-8") as f:
        lines = f.read().splitlines()

    new_lines = update_env_lines(lines, tok, cid)
    ok, owner_group, mode_oct = atomic_write_env(
        env_path=env_path,
        content="\n".join(new_lines) + "\n",
        orig_uid=orig_st.st_uid,
        orig_gid=orig_st.st_gid,
        expected_owner=expected_owner,
        expected_group=expected_group,
        uid_name_fn=uid_name_fn,
        gid_name_fn=gid_name_fn,
        chown_fn=chown_fn,
        mkstemp_fn=mkstemp_fn,
        replace_fn=replace_fn,
        fsync_fn=fsync_fn,
    )
    if not ok:
        print(".env update: FAIL", file=out)
        print(f".env owner: {owner_group}", file=out)
        print(f".env permission: {mode_oct}", file=out)
        print("Manual owner-approved recovery required using .env.bak.", file=out)
        return 1

    print(".env update: PASS", file=out)
    print(f".env owner: {owner_group}", file=out)
    print(f".env permission: {mode_oct}", file=out)
    return 0


if __name__ == "__main__":
    raise SystemExit(run_p33_configuration())
