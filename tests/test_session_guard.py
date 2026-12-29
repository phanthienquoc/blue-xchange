import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.session_guard import SessionError, check_and_backup, session_path


class SessionGuardTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "tg.session"

    def write_session(self, auth_key):
        db = sqlite3.connect(self.path)
        db.execute("CREATE TABLE sessions (dc_id INTEGER PRIMARY KEY, auth_key BLOB)")
        db.execute("INSERT INTO sessions VALUES (5, ?)", (auth_key,))
        db.commit()
        db.close()

    def test_suffix_matches_telethon(self):
        self.assertEqual(session_path("/data/tg"), Path("/data/tg.session"))
        self.assertEqual(session_path("/data/tg.session"), Path("/data/tg.session"))

    def test_missing_session_fails_and_is_not_created(self):
        with self.assertRaises(SessionError):
            check_and_backup(self.path)
        self.assertFalse(self.path.exists())

    def test_logged_out_and_corrupt_sessions_fail(self):
        self.write_session(b"")
        with self.assertRaises(SessionError):
            check_and_backup(self.path)
        self.path.write_bytes(b"not a database" * 100)
        with self.assertRaises(SessionError):
            check_and_backup(self.path)

    def test_valid_session_is_backed_up_and_pruned(self):
        self.write_session(b"k" * 256)
        for _ in range(4):
            backup = check_and_backup(self.path, keep=2)
        self.assertEqual(len(list(backup.parent.iterdir())), 2)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        db = sqlite3.connect(backup)
        self.assertEqual(db.execute("SELECT auth_key FROM sessions").fetchone(), (b"k" * 256,))
        db.close()


if __name__ == "__main__":
    unittest.main()
