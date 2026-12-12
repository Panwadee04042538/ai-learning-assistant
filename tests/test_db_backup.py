"""
การสำรองฐานข้อมูลอัตโนมัติ (SQLite backup API) บนไฟล์ชั่วคราว

    python -m pytest tests/test_db_backup.py
"""

import asyncio
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ.setdefault("TYPHOON_API_KEY", "test")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("DISCORD_TOKEN", "test")

import logger  # noqa: E402
import main  # noqa: E402
from storage import backup, db  # noqa: E402


def feedback_count(path):
    connection = sqlite3.connect(path)

    try:
        assert connection.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        row = connection.execute(
            "SELECT metacognitive_responses FROM learning_logs"
        ).fetchone()
    finally:
        connection.close()

    return len(__import__("json").loads(row[0] or "[]"))


class BackupTest(unittest.TestCase):

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.sid = logger.add_learning_log(
            user_id=1, username="u", user_question="q"
        )["session_id"]

    def add(self, count):
        for number in range(count):
            logger.add_metacognitive_response(
                self.sid, "Planning", feedback=str(number)
            )

    def test_the_settings_asked_for(self):
        self.assertEqual((backup.INTERVAL_SECONDS, backup.KEEP), (600, 12))
        source = open(
            os.path.join(ROOT, "storage", "backup.py"), encoding="utf-8"
        ).read()
        self.assertIn('os.path.join(db.BASE_DIR, "backups")', source)

    def test_the_folder_is_ignored_by_git(self):
        for name in ("backups/a.db", "backups/a.db.tmp", "backups/note.txt"):
            with self.subTest(name=name):
                self.assertEqual(subprocess.run(
                    ["git", "check-ignore", "-q", name], cwd=ROOT
                ).returncode, 0)

    def test_a_backup_is_one_complete_file(self):
        self.add(5)
        path = backup.backup_once(directory=self.folder)

        self.assertEqual(os.listdir(self.folder), [os.path.basename(path)])
        self.assertEqual(feedback_count(path), 5)
        # การนับเปิดไฟล์แล้วต้องไม่เกิด -wal/-shm ค้าง
        self.assertEqual(os.listdir(self.folder), [os.path.basename(path)])

    def test_only_the_twelve_newest_are_kept_and_other_files_stay(self):
        other = ["note.txt", "learning_assistant.db", "สำเนาของครู.db"]

        for name in other:
            open(os.path.join(self.folder, name), "w").close()

        made = [
            backup.backup_once(directory=self.folder) for _ in range(15)
        ]

        self.assertEqual(backup.list_backups(self.folder), made[-12:])

        for name in other:
            self.assertTrue(os.path.exists(os.path.join(self.folder, name)))

    def test_a_failed_backup_keeps_the_old_ones_and_leaves_no_partial(self):
        made = [
            backup.backup_once(directory=self.folder, keep=2)
            for _ in range(2)
        ]
        broken = os.path.join(self.folder, "broken.bin")

        with open(broken, "wb") as file:
            file.write(b"not a database" * 100)

        with self.assertRaises(sqlite3.DatabaseError):
            backup.backup_once(source=broken, directory=self.folder, keep=2)

        self.assertEqual(backup.list_backups(self.folder), made)
        self.assertFalse(
            [n for n in os.listdir(self.folder) if n.endswith(".tmp")]
        )

    def test_no_database_means_no_backup_and_no_new_file(self):
        missing = os.path.join(self.folder, "none.db")

        self.assertIsNone(
            backup.backup_once(source=missing, directory=self.folder)
        )
        self.assertEqual(os.listdir(self.folder), [])

    def test_backing_up_while_writing_is_consistent_and_does_not_stall(self):
        async def scenario():
            for number in range(150):
                logger.add_metacognitive_response(
                    self.sid, "Planning", feedback=str(number)
                )

        asyncio.run(scenario())
        taken = [
            backup.backup_once(directory=self.folder) for _ in range(5)
        ]
        self.assertTrue(db.flush(30))
        counts = [feedback_count(path) for path in taken]

        self.assertEqual(counts, sorted(counts))
        self.assertTrue(all(0 <= n <= 150 for n in counts))
        self.assertEqual(
            feedback_count(backup.backup_once(directory=self.folder)), 150
        )

    def test_the_scheduler_repeats_survives_errors_and_stops(self):
        calls = []

        def flaky(**kwargs):
            calls.append(1)

            if len(calls) == 1:
                raise OSError("x")

        with patch.object(backup, "backup_once", flaky):
            scheduler = backup.BackupScheduler(interval=0.05)
            scheduler.start()
            time.sleep(0.5)
            scheduler.stop()
            stopped_at = len(calls)
            time.sleep(0.2)

        self.assertGreaterEqual(stopped_at, 3)
        self.assertEqual(len(calls), stopped_at)

    def test_nothing_is_backed_up_before_the_first_interval(self):
        scheduler = backup.BackupScheduler(directory=self.folder)
        scheduler.start()
        time.sleep(0.3)
        scheduler.stop(timeout=2)

        self.assertEqual(backup.list_backups(self.folder), [])

    def test_the_bot_runs_the_scheduler_only_while_running(self):
        events = []

        class Fake:
            def start(self):
                events.append("start")

            def request_stop(self):
                events.append("request_stop")

            def stop(self):
                events.append("stop")

        with patch.object(main, "BackupScheduler", Fake), \
                patch.object(
                    main.bot, "run", lambda token: events.append("run")
                ), \
                patch.object(main, "install_stop_signals", lambda: None), \
                patch.object(
                    main, "flush_database_before_exit",
                    lambda: events.append("flush")
                ):
            main.run_bot("x")

        self.assertEqual(
            events, ["start", "run", "request_stop", "flush", "stop"]
        )


if __name__ == "__main__":
    unittest.main()
