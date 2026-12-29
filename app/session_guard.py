"""Pre-start check for the Telegram user session (Kubernetes initContainer).

Fails before the worker starts when the session file is missing, corrupt or not
logged in, and otherwise keeps a few consistent backups next to it. It never
connects to Telegram and never prints session contents.
"""
import os
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

KEEP_BACKUPS = 5


class SessionError(Exception):
    pass


def session_path(value: str) -> Path:
    # Telethon appends the suffix itself when it is absent.
    return Path(value if value.endswith(".session") else f"{value}.session")


def check_and_backup(path: Path, keep: int = KEEP_BACKUPS) -> Path:
    if not path.is_file():
        raise SessionError(f"{path} does not exist; restore it before starting the worker")
    if not (os.access(path, os.W_OK) and os.access(path.parent, os.W_OK)):
        raise SessionError(f"{path} and its directory must be writable by uid {os.getuid()}")

    backup_dir = path.parent / "session-backups"
    try:
        # mode=rw never creates a new, empty session.
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=rw", uri=True)) as db:
            if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise SessionError(f"{path} is corrupt")
            row = db.execute("SELECT auth_key FROM sessions").fetchone()
            if not row or not row[0] or len(row[0]) != 256:
                raise SessionError(f"{path} has no Telegram auth key")

            backup_dir.mkdir(mode=0o700, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            target = backup_dir / f"{path.stem}-{stamp}.session"
            target.touch(mode=0o600)
            with closing(sqlite3.connect(target)) as copy:
                db.backup(copy)
    except sqlite3.Error as exc:
        raise SessionError(f"{path} is not a usable Telethon session: {exc}") from exc

    for old in sorted(backup_dir.glob(f"{path.stem}-*.session"))[:-keep]:
        old.unlink()
    return target


def main() -> int:
    path = session_path(os.getenv("TG_SESSION", "/data/tg.session"))
    try:
        backup = check_and_backup(path)
    except SessionError as exc:
        print(f"SESSION_GUARD_FAILED: {exc}", file=sys.stderr)
        return 1
    print(f"SESSION_GUARD_OK: {path} (backup {backup.name})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
