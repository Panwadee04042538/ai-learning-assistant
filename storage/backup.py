"""
สำรองฐานข้อมูลอัตโนมัติขณะบอทรัน ด้วย SQLite backup API

ได้ไฟล์ .db ไฟล์เดียวที่สมบูรณ์แม้กำลังมีการเขียน ลงโฟลเดอร์ backups/
(มีข้อมูลผู้เรียน ; ไม่เข้า git) เก็บเฉพาะ KEEP ชุดล่าสุด

ทำใน thread ของตัวเอง ไม่ใช้ event loop และไม่ใช้ thread เขียน
"""

import os
import re
import sqlite3
import threading

from datetime import datetime

from storage import db

BACKUP_DIR = os.path.join(db.BASE_DIR, "backups")
INTERVAL_SECONDS = 600
KEEP = 12
PREFIX = "learning_assistant_"
# ลบได้เฉพาะไฟล์ที่ตัวสำรองนี้สร้างเอง ไฟล์อื่นในโฟลเดอร์ไม่แตะ
_BACKUP_NAME = re.compile(
    re.escape(PREFIX) + r"\d{8}_\d{6}_\d{6}\.db\Z"
)


def list_backups(directory=None):
    """พาธของไฟล์สำรอง เรียงจากเก่าไปใหม่"""
    directory = directory or BACKUP_DIR

    if not os.path.isdir(directory):
        return []

    return [
        os.path.join(directory, name)
        for name in sorted(os.listdir(directory))
        if _BACKUP_NAME.match(name)
    ]


def backup_once(source=None, directory=None, keep=None):
    """สำรองหนึ่งชุด คืนพาธ (None = ยังไม่มีฐานข้อมูล)
    ชุดเก่าถูกลบหลังชุดใหม่สำเร็จและผ่านการตรวจแล้วเท่านั้น"""

    source = source or db.get_db_path()
    directory = directory or BACKUP_DIR
    keep = KEEP if keep is None else keep

    if not os.path.exists(source):
        return None

    os.makedirs(directory, exist_ok=True)
    final = os.path.join(
        directory,
        f"{PREFIX}{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.db"
    )
    partial = final + ".tmp"

    try:
        origin = sqlite3.connect(source, timeout=30)

        try:
            target = sqlite3.connect(partial)

            try:
                origin.backup(target)
                # ให้เป็นไฟล์เดียว ไม่ต้องมี -wal/-shm ตอนนำไปใช้
                target.execute("PRAGMA journal_mode=DELETE")
                check = target.execute("PRAGMA quick_check").fetchone()[0]
            finally:
                target.close()
        finally:
            origin.close()

        if check != "ok":
            raise sqlite3.DatabaseError("backup quick_check failed")

        os.replace(partial, final)
    finally:
        if os.path.exists(partial):
            os.remove(partial)

    old = list_backups(directory)

    for path in old[:max(len(old) - keep, 0)]:
        os.remove(path)

    return final


class BackupScheduler:
    """สำรองทุก interval วินาทีจนกว่าจะ stop() (ชุดแรกหลังครบรอบแรก)"""

    def __init__(self, interval=None, directory=None, keep=None):
        self.interval = INTERVAL_SECONDS if interval is None else interval
        self.directory = directory
        self.keep = keep
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="db-backup", daemon=True
        )
        self._thread.start()

    def _run(self):
        while not self._stop.wait(self.interval):
            try:
                backup_once(directory=self.directory, keep=self.keep)
            except Exception as error:
                # สำรองล้มต้องไม่ทำให้บอทหยุด รอบถัดไปลองใหม่
                print(f"⚠️ DB Backup Error: {type(error).__name__}")

    def request_stop(self):
        self._stop.set()

    def stop(self, timeout=30):
        self.request_stop()

        if self._thread is not None:
            self._thread.join(timeout)
