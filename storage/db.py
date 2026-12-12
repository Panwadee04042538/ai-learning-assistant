# ==========================================
# storage/db.py
# AI Learning Assistant
#
# SQLite storage (แทนไฟล์ JSON เดิม) สำหรับ deploy บน Railway
#
# Tables
#   learning_logs    : Learning Session (เดิม learning_logs.json)
#   problem_logs     : ประวัติการรับโจทย์จาก !problem (เดิม data/problem_logs.json)
#   student_registry : Discord user_id -> student_id (เดิม data/student_registry.json)
#
# ตำแหน่งไฟล์: ตัวแปรแวดล้อม DATABASE_PATH
#   (บน Railway ให้ชี้ไปที่ Volume เช่น /data/learning_assistant.db)
#   ถ้าไม่ตั้ง ใช้ data/learning_assistant.db
#
# หมายเหตุ: ไม่ตั้งชื่อแพ็กเกจ database/ เพราะชนกับ database.py เดิม
# ==========================================

import asyncio
import atexit
import json
import os
import sqlite3
import threading
import time

from collections import deque
from concurrent.futures import Future
from contextlib import contextmanager, suppress
from datetime import datetime


BASE_DIR = os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))
)

DEFAULT_DB_PATH = os.path.join(
    BASE_DIR,
    "data",
    "learning_assistant.db"
)

# path ที่ init_db() แล้ว เพื่อไม่ต้องสร้าง table ซ้ำทุกครั้งที่เชื่อมต่อ
_initialized = set()
_init_lock = threading.Lock()


def get_db_path():
    """ตำแหน่งไฟล์ฐานข้อมูล อ่านทุกครั้งเพื่อให้เทสต์เปลี่ยนได้"""

    return os.environ.get("DATABASE_PATH") or DEFAULT_DB_PATH


# ==========================================
# Schema
# ==========================================

SCHEMA = """
CREATE TABLE IF NOT EXISTS learning_logs (
    id                        INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id                TEXT,
    timestamp                 TEXT,
    last_updated              TEXT,
    user_id                   TEXT,
    username                  TEXT,
    student_id                TEXT,
    user_question             TEXT,
    is_learn_session          INTEGER,
    ku_id                     TEXT,
    ku_title                  TEXT,
    lg_id                     TEXT,
    lg_name                   TEXT,
    qp_id                     TEXT,
    question_id               TEXT,
    system_question           TEXT,
    attempt_count             INTEGER,
    final_status              TEXT,
    final_understanding_level TEXT,
    student_responses         TEXT,
    metacognitive_responses   TEXT,
    hints_used                TEXT,
    extra                     TEXT
);
CREATE INDEX IF NOT EXISTS idx_learning_logs_session
    ON learning_logs(session_id);
CREATE INDEX IF NOT EXISTS idx_learning_logs_user
    ON learning_logs(user_id);
CREATE INDEX IF NOT EXISTS idx_learning_logs_student
    ON learning_logs(student_id);

CREATE TABLE IF NOT EXISTS problem_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp   TEXT,
    user_id     TEXT,
    username    TEXT,
    student_id  TEXT,
    problem_id  TEXT,
    round       INTEGER,
    extra       TEXT
);
CREATE INDEX IF NOT EXISTS idx_problem_logs_user
    ON problem_logs(user_id);

CREATE TABLE IF NOT EXISTS student_registry (
    discord_user_id TEXT PRIMARY KEY,
    student_id      TEXT NOT NULL UNIQUE
);
"""


def init_db(path=None):
    """สร้าง tables ถ้ายังไม่มี (เรียกซ้ำได้)"""

    path = path or get_db_path()

    directory = os.path.dirname(path)

    if directory:
        os.makedirs(directory, exist_ok=True)

    conn = sqlite3.connect(path)

    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        conn.commit()

    finally:
        conn.close()

    with _init_lock:
        _initialized.add(path)


@contextmanager
def connect():
    """
    เปิด connection พร้อม transaction: commit เมื่อสำเร็จ, rollback เมื่อ error
    BEGIN IMMEDIATE เพื่อกัน read-modify-write ชนกัน
    """

    path = get_db_path()

    if path not in _initialized:
        init_db(path)

    conn = sqlite3.connect(
        path,
        timeout=30,
        isolation_level=None
    )
    conn.row_factory = sqlite3.Row

    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")

    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise

    finally:
        conn.close()


# ==========================================
# thread เขียนตัวเดียว
# ==========================================
#
# การเขียนทุกอย่างเข้าคิวเดียว (FIFO) และมี thread เดียวเขียนด้วย connection
# ที่เปิดค้างไว้ 1 ตัว
#   - เรียกจาก event loop : ใส่คิวแล้วกลับทันที (ไม่รอฐานข้อมูล)
#   - เรียกจาก thread อื่น/สคริปต์ : รอจนเขียนเสร็จ (ได้ค่าคืนและ error ตามเดิม)
# ข้อมูลถูกคัดลอกตั้งแต่ตอนใส่คิว ผู้เรียกแก้ dict ภายหลังจึงไม่กระทบ
# ฐานข้อมูลถูกล็อก : ลองใหม่จนสำเร็จ ไม่ข้ามไปรายการถัดไป
# ปิดโปรแกรม : shutdown() ล้างคิวให้หมด ถ้าเขียนไม่ได้ทันเวลา เก็บรายการที่เหลือ
# ลง logs/db_unwritten_*.jsonl (มีข้อมูลผู้เรียน ; logs/ ไม่เข้า git)

# เวลาที่ SQLite รอ lock ต่อการลองหนึ่งครั้ง (ตัวเขียนลองซ้ำเองไม่จำกัดครั้ง จึง
# สั้นกว่าของการอ่านได้ และทำให้ปิดโปรแกรมได้ไม่ค้างนาน)
WRITER_BUSY_TIMEOUT_SECONDS = 5.0
RETRY_DELAY_SECONDS = 0.2
ERROR_RETRIES = 3                # error ของ SQLite ที่ไม่ใช่การถูกล็อก
SHUTDOWN_TIMEOUT_SECONDS = 25.0
READ_FLUSH_TIMEOUT_SECONDS = 60.0
UNWRITTEN_DIR = os.path.join(BASE_DIR, "logs")


class WriteNotSaved(Exception):
    """ปิดโปรแกรมก่อนเขียนได้ รายการถูกเก็บลงไฟล์ db_unwritten แล้ว"""


class _Job:
    def __init__(self, path, work, record, after_commit=None):
        self.path = path
        self.work = work
        self.record = record
        self.after_commit = after_commit
        self.future = Future()


def _is_locked(error):
    text = str(error).lower()

    return isinstance(error, sqlite3.OperationalError) and (
        "locked" in text or "busy" in text
    )


def _save_unwritten(jobs, why):
    """เก็บรายการที่เขียนลงฐานข้อมูลไม่ได้ ไม่ให้ข้อมูลหาย คืนพาธไฟล์"""
    try:
        os.makedirs(UNWRITTEN_DIR, exist_ok=True)
        path = os.path.join(
            UNWRITTEN_DIR,
            "db_unwritten_{}.jsonl".format(
                datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            )
        )

        with open(path, "w", encoding="utf-8") as file:
            for job in jobs:
                file.write(json.dumps(
                    {"why": why, "database": job.path, **job.record},
                    ensure_ascii=False, default=str
                ) + "\n")

            file.flush()
            os.fsync(file.fileno())

        print(f"⚠️ DB: เก็บรายการที่ยังไม่ได้เขียน {len(jobs)} รายการไว้ที่ {path}")

        return path
    except Exception as error:
        print(
            f"⚠️ DB: เก็บรายการที่ยังไม่ได้เขียนไม่สำเร็จ "
            f"({type(error).__name__}) จำนวน {len(jobs)}"
        )

        return None


class _Writer:
    def __init__(self):
        self._changed = threading.Condition()
        self._jobs = deque()          # รายการแรกคือรายการที่กำลังเขียน
        self._thread = None
        self._stopping = False

    def submit(self, job):
        with self._changed:
            if self._thread is None or not self._thread.is_alive():
                self._stopping = False
                self._thread = threading.Thread(
                    target=self._run, name="db-writer", daemon=True
                )
                self._thread.start()

            self._jobs.append(job)
            self._changed.notify_all()

    def pending(self):
        with self._changed:
            return len(self._jobs)

    def flush(self, timeout=None):
        """รอจนคิวว่าง คืน False ถ้าหมดเวลาก่อน"""
        if threading.current_thread() is self._thread:
            return True

        with self._changed:
            return self._changed.wait_for(lambda: not self._jobs, timeout)

    def stop(self, timeout):
        """ล้างคิวแล้วปิด connection ; คืน True ถ้าเขียนครบทุกรายการ"""
        complete = self.flush(timeout)

        with self._changed:
            left = list(self._jobs)
            self._jobs.clear()
            self._stopping = True
            self._changed.notify_all()
            thread = self._thread

        if left:
            _save_unwritten(left, "shutdown_timeout")

            for job in left:
                if not job.future.done():
                    job.future.set_exception(WriteNotSaved())

        if thread is not None and thread is not threading.current_thread():
            thread.join(WRITER_BUSY_TIMEOUT_SECONDS + 1)

        return complete and not left

    # ---------------- ทำงานใน thread เขียนเท่านั้น ----------------

    def _run(self):
        me = threading.current_thread()
        state = {"connection": None, "path": None}

        try:
            while True:
                with self._changed:
                    self._changed.wait_for(
                        lambda: self._jobs or self._stopping
                        or self._thread is not me
                    )

                    if self._thread is not me or (
                        self._stopping and not self._jobs
                    ):
                        return

                    job = self._jobs[0]

                self._write(job, state)

                with self._changed:
                    if self._jobs and self._jobs[0] is job:
                        self._jobs.popleft()

                    self._changed.notify_all()
        finally:
            self._close(state)

    @staticmethod
    def _close(state):
        if state["connection"] is not None:
            with suppress(Exception):
                state["connection"].close()

        state["connection"] = state["path"] = None

    def _connection(self, path, state):
        if state["path"] != path or state["connection"] is None:
            self._close(state)

            if path not in _initialized:
                init_db(path)

            connection = sqlite3.connect(
                path,
                timeout=WRITER_BUSY_TIMEOUT_SECONDS,
                isolation_level=None
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA synchronous=FULL")
            state["connection"], state["path"] = connection, path

        return state["connection"]

    def _write(self, job, state):
        errors = 0
        announced = False

        while True:
            connection = None

            try:
                connection = self._connection(job.path, state)
                connection.execute("BEGIN IMMEDIATE")
                result = job.work(connection)
                connection.execute("COMMIT")
                break
            except BaseException as error:
                if connection is not None and connection.in_transaction:
                    with suppress(Exception):
                        connection.execute("ROLLBACK")

                if self._stopping:
                    return                      # stop() เก็บรายการนี้ไว้แล้ว

                if _is_locked(error):
                    if not announced:
                        print("⚠️ DB: ฐานข้อมูลถูกล็อก กำลังรอเพื่อเขียนต่อ")
                        announced = True

                    time.sleep(RETRY_DELAY_SECONDS)
                    continue

                if isinstance(error, sqlite3.Error) and errors < ERROR_RETRIES:
                    errors += 1
                    self._close(state)
                    time.sleep(RETRY_DELAY_SECONDS * errors)
                    continue

                # พิมพ์เฉพาะชนิด error ไม่พิมพ์ข้อมูล
                print(f"⚠️ DB Write Error: {type(error).__name__}")
                _save_unwritten([job], type(error).__name__)

                if not job.future.done():
                    job.future.set_exception(error)

                return

        if job.after_commit is not None:
            try:
                job.after_commit(connection)
            except Exception as error:
                print(f"⚠️ DB After Commit Error: {type(error).__name__}")

        if not job.future.done():
            job.future.set_result(result)


_writer = _Writer()


def _on_event_loop():
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False

    return True


def _submit(work, record, after_commit=None):
    """ใส่คิวเขียน ; บน event loop คืน None ทันที ที่อื่นรอและคืนผลของ work"""
    job = _Job(get_db_path(), work, record, after_commit)
    _writer.submit(job)

    if _on_event_loop():
        return None

    return job.future.result()


def pending_writes():
    return _writer.pending()


def flush(timeout=None):
    """รอจนรายการในคิวเขียนลงดิสก์ครบ (ห้ามเรียกบน event loop)"""
    return _writer.flush(timeout)


def shutdown(timeout=None):
    """ล้างคิวเขียนและปิด connection (เรียกซ้ำได้ เขียนใหม่หลังจากนี้ได้อีก)"""
    complete = _writer.stop(
        SHUTDOWN_TIMEOUT_SECONDS if timeout is None else timeout
    )
    _forget_registry_cache()

    return complete


atexit.register(shutdown)


@contextmanager
def read_connection():
    """connection อ่านแยกจากตัวเขียน อ่านแบบปกติ ไม่ขอ write lock
    (WAL: ไม่บล็อกตัวเขียน และตัวเขียนไม่บล็อกการอ่าน)"""

    path = get_db_path()

    if path not in _initialized:
        init_db(path)

    # ผู้อ่านที่ไม่ได้อยู่บน event loop ต้องเห็นสิ่งที่โปรเซสนี้ใส่คิวไว้แล้ว
    if not _on_event_loop():
        _writer.flush(READ_FLUSH_TIMEOUT_SECONDS)

    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row

    try:
        yield conn

    finally:
        conn.close()


def prepare():
    """เรียกตอนบอทเริ่ม (นอก event loop): สร้างตารางและโหลดทะเบียนไว้ล่วงหน้า"""
    init_db()
    load_registry()


# ==========================================
# JSON helpers
# ==========================================

def _dumps(value):
    return json.dumps(value, ensure_ascii=False)


def _loads(text, default):
    if text is None:
        return default

    return json.loads(text)


# ==========================================
# learning_logs  (dict <-> row)
# ==========================================

# key ของ log ที่แยกเป็นคอลัมน์ / คอลัมน์ JSON  ที่เหลือเก็บใน extra
_KNOWN_KEYS = {
    "session_id", "timestamp", "last_updated", "user_id", "username",
    "student_id", "user_question", "is_learn_session",
    "knowledge_unit", "learning_goal", "questioning_process",
    "selected_question", "student_responses", "attempt_count",
    "final_status", "final_understanding_level",
    "metacognitive_responses", "hints_used",
}


def _log_to_params(log):
    ku = log.get("knowledge_unit") or {}
    lg = log.get("learning_goal") or {}
    qp = log.get("questioning_process") or {}
    sq = log.get("selected_question") or {}

    is_learn = log.get("is_learn_session")

    extra = {
        k: v for k, v in log.items() if k not in _KNOWN_KEYS
    }

    return {
        "session_id": log.get("session_id"),
        "timestamp": log.get("timestamp"),
        "last_updated": log.get("last_updated"),
        "user_id": log.get("user_id"),
        "username": log.get("username"),
        "student_id": log.get("student_id"),
        "user_question": log.get("user_question"),
        "is_learn_session": None if is_learn is None else int(bool(is_learn)),
        "ku_id": ku.get("ku_id"),
        "ku_title": ku.get("title"),
        "lg_id": lg.get("lg_id"),
        "lg_name": lg.get("name"),
        "qp_id": qp.get("qp_id"),
        "question_id": sq.get("question_id"),
        "system_question": sq.get("system_question"),
        "attempt_count": log.get("attempt_count"),
        "final_status": log.get("final_status"),
        "final_understanding_level": log.get("final_understanding_level"),
        "student_responses": _dumps(log.get("student_responses", [])),
        "metacognitive_responses": (
            _dumps(log["metacognitive_responses"])
            if "metacognitive_responses" in log else None
        ),
        "hints_used": (
            _dumps(log["hints_used"]) if "hints_used" in log else None
        ),
        "extra": _dumps(extra) if extra else None,
    }


def _row_to_log(row):
    log = {
        "session_id": row["session_id"],
        "timestamp": row["timestamp"],
        "last_updated": row["last_updated"],
        "user_id": row["user_id"],
        "username": row["username"],
        "student_id": row["student_id"],
        "user_question": row["user_question"],
        "is_learn_session": (
            None if row["is_learn_session"] is None
            else bool(row["is_learn_session"])
        ),
        "knowledge_unit": {
            "ku_id": row["ku_id"],
            "title": row["ku_title"],
        },
        "learning_goal": {
            "lg_id": row["lg_id"],
            "name": row["lg_name"],
        },
        "questioning_process": {
            "qp_id": row["qp_id"],
        },
        "selected_question": {
            "question_id": row["question_id"],
            "system_question": row["system_question"],
        },
        "student_responses": _loads(row["student_responses"], []),
        "attempt_count": row["attempt_count"] or 0,
        "final_status": row["final_status"],
        "final_understanding_level": row["final_understanding_level"],
    }

    # ฟิลด์ที่มีเฉพาะบาง session
    if row["metacognitive_responses"] is not None:
        log["metacognitive_responses"] = _loads(
            row["metacognitive_responses"], []
        )

    if row["hints_used"] is not None:
        log["hints_used"] = _loads(row["hints_used"], [])

    log.update(_loads(row["extra"], {}))

    return log


_LOG_COLUMNS = [
    "session_id", "timestamp", "last_updated", "user_id", "username",
    "student_id", "user_question", "is_learn_session", "ku_id", "ku_title",
    "lg_id", "lg_name", "qp_id", "question_id", "system_question",
    "attempt_count", "final_status", "final_understanding_level",
    "student_responses", "metacognitive_responses", "hints_used", "extra",
]

_INSERT_LOG = (
    "INSERT INTO learning_logs ({}) VALUES ({})".format(
        ", ".join(_LOG_COLUMNS),
        ", ".join(":" + c for c in _LOG_COLUMNS),
    )
)

_UPDATE_LOG = (
    "UPDATE learning_logs SET {} WHERE id = :_id".format(
        ", ".join("{0} = :{0}".format(c) for c in _LOG_COLUMNS)
    )
)


def list_learning_logs():
    with read_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM learning_logs ORDER BY id"
        ).fetchall()

    return [_row_to_log(r) for r in rows]


def insert_learning_log(log):
    params = _log_to_params(log)

    _submit(
        lambda conn: conn.execute(_INSERT_LOG, params) and None,
        {"op": "insert_learning_log", "log": json.loads(_dumps(log))}
    )


def get_learning_log(session_id):
    with read_connection() as conn:
        row = conn.execute(
            "SELECT * FROM learning_logs WHERE session_id = ? "
            "ORDER BY id LIMIT 1",
            (session_id,)
        ).fetchone()

    return _row_to_log(row) if row else None


def modify_learning_log(session_id, mutate, record=None):
    """
    โหลด log ของ session_id → mutate(log) แก้ dict ในที่ → บันทึกกลับ
    ทั้งหมดอยู่ใน transaction เดียว (ทำใน thread เขียน)

    mutate ต้องใช้เฉพาะค่าที่คัดลอกไว้แล้ว เพราะอาจถูกเรียกภายหลังหรือเรียกซ้ำ
    record คือข้อมูลของการแก้ครั้งนี้ ใช้เก็บลงไฟล์ถ้าเขียนไม่ได้

    Returns
    -------
    dict หรือ None ถ้าไม่พบ session (บน event loop คืน None เสมอ)
    """

    def work(conn):
        row = conn.execute(
            "SELECT * FROM learning_logs WHERE session_id = ? "
            "ORDER BY id LIMIT 1",
            (session_id,)
        ).fetchone()

        if row is None:
            return None

        log = _row_to_log(row)
        mutate(log)

        params = _log_to_params(log)
        params["_id"] = row["id"]
        conn.execute(_UPDATE_LOG, params)

        return log

    return _submit(work, {
        "op": "modify_learning_log", "session_id": session_id,
        **(record or {}),
    })


def replace_all_learning_logs(logs):
    """แทนที่ learning_logs ทั้งตาราง (ใช้ตอน migrate / เทสต์)"""

    rows = [_log_to_params(log) for log in logs]

    def work(conn):
        conn.execute("DELETE FROM learning_logs")
        conn.executemany(_INSERT_LOG, rows)

    _submit(work, {"op": "replace_all_learning_logs", "rows": rows})


# ==========================================
# problem_logs
# ==========================================

_PROBLEM_KEYS = {
    "timestamp", "user_id", "username", "student_id", "problem_id", "round"
}


def _problem_params(entry):
    extra = {
        k: v for k, v in entry.items() if k not in _PROBLEM_KEYS
    }

    return (
        entry.get("timestamp"),
        entry.get("user_id"),
        entry.get("username"),
        entry.get("student_id"),
        entry.get("problem_id"),
        entry.get("round"),
        _dumps(extra) if extra else None,
    )


_INSERT_PROBLEM = (
    "INSERT INTO problem_logs "
    "(timestamp, user_id, username, student_id, problem_id, round, extra) "
    "VALUES (?, ?, ?, ?, ?, ?, ?)"
)


def list_problem_logs():
    with read_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM problem_logs ORDER BY id"
        ).fetchall()

    result = []

    for row in rows:
        entry = {
            "timestamp": row["timestamp"],
            "user_id": row["user_id"],
            "username": row["username"],
            "student_id": row["student_id"],
            "problem_id": row["problem_id"],
            "round": row["round"],
        }
        entry.update(_loads(row["extra"], {}))
        result.append(entry)

    return result


def insert_problem_log(entry):
    params = _problem_params(entry)

    _submit(
        lambda conn: conn.execute(_INSERT_PROBLEM, params) and None,
        {"op": "insert_problem_log", "entry": json.loads(_dumps(entry))}
    )


def replace_all_problem_logs(entries):
    rows = [_problem_params(entry) for entry in entries]

    def work(conn):
        conn.execute("DELETE FROM problem_logs")
        conn.executemany(_INSERT_PROBLEM, rows)

    _submit(work, {"op": "replace_all_problem_logs", "rows": rows})


# ==========================================
# student_registry
# ==========================================
#
# บอทตรวจการลงทะเบียนทุกข้อความบน event loop จึงอ่านจากสำเนาในหน่วยความจำ
# สำเนาอัปเดตทันทีเมื่อโปรเซสนี้เขียน และรีเฟรชเบื้องหลังเมื่อเก่าเกิน TTL
# (เผื่อมีการแก้จากภายนอก) ; นอก event loop อ่านจากฐานข้อมูลเสมอ

REGISTRY_CACHE_TTL_SECONDS = 60.0
_registry_lock = threading.Lock()
_registry_cache = {}      # path -> {"data", "at", "version", "refreshing"}


def _read_registry(conn):
    rows = conn.execute(
        "SELECT discord_user_id, student_id FROM student_registry"
    ).fetchall()

    return {r["discord_user_id"]: r["student_id"] for r in rows}


def _store_registry(path, data, expected_version=None):
    with _registry_lock:
        entry = _registry_cache.get(path)
        version = entry["version"] if entry else 0

        # ผลอ่านที่เริ่มก่อนการเขียนล่าสุดเป็นข้อมูลเก่า ทิ้ง
        if expected_version is not None and version != expected_version:
            if entry:
                entry["refreshing"] = False

            return

        _registry_cache[path] = {
            "data": dict(data), "at": time.monotonic(),
            "version": version + (1 if expected_version is None else 0),
            "refreshing": False,
        }


def _forget_registry_cache():
    with _registry_lock:
        _registry_cache.clear()


def _refresh_registry(path, version):
    try:
        conn = sqlite3.connect(path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row

        try:
            _store_registry(path, _read_registry(conn), version)
        finally:
            conn.close()
    except Exception as error:
        print(f"⚠️ DB Registry Refresh Error: {type(error).__name__}")


def load_registry():
    """คืน {discord_user_id: student_id}"""

    path = get_db_path()

    if _on_event_loop():
        with _registry_lock:
            entry = _registry_cache.get(path)

            if entry:
                stale = (
                    time.monotonic() - entry["at"]
                    >= REGISTRY_CACHE_TTL_SECONDS
                )

                if stale and not entry["refreshing"]:
                    entry["refreshing"] = True
                    threading.Thread(
                        target=_refresh_registry,
                        args=(path, entry["version"]), daemon=True
                    ).start()

                return dict(entry["data"])

    # ครั้งแรกของ path นี้ (บอทเรียก prepare() ไว้ก่อนแล้ว) หรืออยู่นอก event loop
    with _registry_lock:
        entry = _registry_cache.get(path)
        version = entry["version"] if entry else 0

    with read_connection() as conn:
        data = _read_registry(conn)

    _store_registry(path, data, version)

    return data


def register(discord_user_id, student_id):
    """
    บันทึกการลงทะเบียน (ผู้ใช้เดิมเปลี่ยนรหัสได้)
    ต้องรู้ผลทันที: บน event loop ให้เรียกผ่าน asyncio.to_thread

    Returns
    -------
    False ถ้า student_id นี้ถูก Discord user_id อื่นใช้แล้ว
    """

    if _on_event_loop():
        raise RuntimeError("register() ต้องเรียกผ่าน asyncio.to_thread")

    path = get_db_path()

    def work(conn):
        taken = conn.execute(
            "SELECT 1 FROM student_registry "
            "WHERE student_id = ? AND discord_user_id != ?",
            (student_id, discord_user_id)
        ).fetchone()

        if taken:
            return False

        conn.execute(
            "INSERT INTO student_registry (discord_user_id, student_id) "
            "VALUES (?, ?) "
            "ON CONFLICT(discord_user_id) "
            "DO UPDATE SET student_id = excluded.student_id",
            (discord_user_id, student_id)
        )

        return True

    return _submit(
        work,
        {"op": "register", "discord_user_id": discord_user_id,
         "student_id": student_id},
        lambda conn: _store_registry(path, _read_registry(conn))
    )


def replace_registry(mapping):
    rows = [(str(k), str(v)) for k, v in mapping.items()]
    path = get_db_path()

    def work(conn):
        conn.execute("DELETE FROM student_registry")

        conn.executemany(
            "INSERT INTO student_registry (discord_user_id, student_id) "
            "VALUES (?, ?)",
            rows
        )

    _submit(
        work, {"op": "replace_registry", "rows": rows},
        lambda conn: _store_registry(path, _read_registry(conn))
    )
