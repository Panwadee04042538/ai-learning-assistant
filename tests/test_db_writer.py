"""
ฐานข้อมูลผ่าน thread เขียนตัวเดียว: event loop ไม่รอ ลำดับถูกต้อง ข้อมูลไม่หาย
เมื่อถูกล็อกหรือปิดบอท การอ่านไม่ขอ write lock ; !cancel/ส่งซ้ำ/!warmup

ใช้ SQLite ชั่วคราวจริง ไม่ต่อเครือข่าย

    python -m pytest tests/test_db_writer.py
"""

import asyncio
import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import threading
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
import services.registry_service as registry_service  # noqa: E402
import typhoon_service  # noqa: E402
from storage import db  # noqa: E402
# import ทั้งโมดูล: ถ้า import คลาสมาตรง ๆ pytest จะรันเทสต์ของคลาสนั้นซ้ำ
from tests import test_cancel_and_fallback_flags as _cancel  # noqa: E402


@contextlib.contextmanager
def external_lock(seconds=None):
    """connection อื่นถือ write lock ; seconds = ปล่อยเองเมื่อครบเวลา"""
    db.init_db()
    connection = sqlite3.connect(
        db.get_db_path(), isolation_level=None, check_same_thread=False
    )
    connection.execute("BEGIN IMMEDIATE")
    guard = threading.Lock()
    released = []

    def release():
        with guard:
            if not released:
                released.append(True)
                connection.execute("COMMIT")

    timer = None

    if seconds is not None:
        timer = threading.Timer(seconds, release)
        timer.start()

    try:
        yield release
    finally:
        if timer:
            timer.join()

        release()
        connection.close()


def new_session(user=1):
    return logger.add_learning_log(
        user_id=user, username=f"u{user}", user_question="q"
    )["session_id"]


def feedbacks(session_id):
    return [
        row["feedback"] for row in
        logger.find_learning_log(session_id).get("metacognitive_responses", [])
    ]


async def heartbeat_lag(work):
    gaps, done = [], False

    async def beat():
        last = time.perf_counter()

        while not done:
            await asyncio.sleep(0.01)
            now = time.perf_counter()
            gaps.append(now - last - 0.01)
            last = now

    task = asyncio.create_task(beat())
    await asyncio.sleep(0.05)
    await work()
    done = True
    await task

    return max(gaps)


class EventLoopNeverWaitsTest(unittest.TestCase):

    def test_writes_return_at_once_while_the_database_is_locked(self):
        sid = new_session()
        measured = {}

        async def work():
            started = time.perf_counter()

            for number in range(40):
                logger.add_metacognitive_response(
                    sid, "Planning", feedback=str(number)
                )

            logger.complete_learning_session(sid, "COMPLETED")
            measured["seconds"] = time.perf_counter() - started
            measured["pending"] = db.pending_writes()
            await asyncio.sleep(0.6)

        with external_lock(1.0):
            lag = asyncio.run(heartbeat_lag(work))

        self.assertLess(measured["seconds"], 0.3)
        self.assertGreater(measured["pending"], 0)
        self.assertLess(lag, 0.2)
        self.assertEqual(feedbacks(sid), [str(n) for n in range(40)])
        self.assertEqual(
            logger.find_learning_log(sid)["final_status"], "COMPLETED"
        )

    def test_the_registry_check_does_not_touch_the_database_on_the_loop(self):
        registry_service.register_student(11, "S-11")

        async def check():
            with patch.object(
                db, "read_connection",
                side_effect=AssertionError("อ่านฐานข้อมูลบน event loop")
            ), patch.object(db.sqlite3, "connect", side_effect=AssertionError):
                return (
                    registry_service.is_registered(11),
                    registry_service.get_student_id(11),
                    registry_service.is_registered(12),
                )

        self.assertEqual(asyncio.run(check()), (True, "S-11", False))

    def test_registering_from_the_bot_updates_the_copy_at_once(self):
        db.prepare()

        async def scenario():
            before = registry_service.is_registered(21)
            ok = await asyncio.to_thread(
                registry_service.register_student, 21, "S-21"
            )
            taken = await asyncio.to_thread(
                registry_service.register_student, 22, "S-21"
            )

            return before, ok, taken, registry_service.get_student_id(21)

        self.assertEqual(
            asyncio.run(scenario()), (False, True, False, "S-21")
        )

    def test_register_refuses_to_wait_on_the_event_loop(self):
        async def scenario():
            registry_service.register_student(31, "S-31")

        with self.assertRaises(RuntimeError):
            asyncio.run(scenario())

    def test_outside_changes_appear_after_the_refresh(self):
        db.prepare()
        connection = sqlite3.connect(db.get_db_path())
        connection.execute(
            "INSERT INTO student_registry VALUES ('41', 'S-41')"
        )
        connection.commit()
        connection.close()

        async def scenario():
            with patch.object(db, "REGISTRY_CACHE_TTL_SECONDS", 0):
                registry_service.is_registered(41)      # เริ่มรีเฟรชเบื้องหลัง

                for _ in range(100):
                    await asyncio.sleep(0.02)

                    if registry_service.is_registered(41):
                        return True

            return False

        self.assertTrue(asyncio.run(scenario()))


class OrderAndContentTest(unittest.TestCase):

    def test_thirty_sessions_keep_their_order(self):
        sids = [new_session(user) for user in range(30)]

        async def student(index, sid):
            for number in range(12):
                logger.add_metacognitive_response(
                    sid, "Planning", feedback=f"{index}-{number}",
                    is_fallback=number % 3 == 0,
                    fallback_reason="deadline" if number % 3 == 0 else None
                )
                logger.update_learning_log(
                    sid, student_answer=f"a{number}", attempt=number + 1
                )
                await asyncio.sleep(0)

            logger.complete_learning_session(sid, "COMPLETED", "GOOD")

        async def scenario():
            await asyncio.gather(
                *(student(i, sid) for i, sid in enumerate(sids))
            )

        asyncio.run(scenario())
        logs = {row["session_id"]: row for row in logger.load_logs()}

        for index, sid in enumerate(sids):
            with self.subTest(session=index):
                log = logs[sid]
                self.assertEqual(
                    [r["feedback"] for r in log["metacognitive_responses"]],
                    [f"{index}-{n}" for n in range(12)]
                )
                self.assertEqual(
                    [r["answer"] for r in log["student_responses"]],
                    [f"a{n}" for n in range(12)]
                )
                self.assertEqual(log["attempt_count"], 12)
                self.assertEqual(
                    [(f["response_index"], f["is_fallback"])
                     for f in log["feedback_flags"]],
                    [(n, n % 3 == 0) for n in range(12)]
                )
                self.assertEqual(log["final_status"], "COMPLETED")

    def test_changing_the_data_after_the_call_changes_nothing(self):
        sid = new_session()
        entry = {"items": ["เดิม"]}

        async def scenario():
            logger._append_session_event(sid, "algorithm_inputs", entry)
            entry["items"].append("แก้ภายหลัง")

        with external_lock(0.5):
            asyncio.run(scenario())

        self.assertEqual(
            logger.find_learning_log(sid)["algorithm_inputs"][0]["items"],
            ["เดิม"]
        )

    def test_the_time_is_when_it_happened_not_when_it_was_written(self):
        sid = new_session()

        async def scenario():
            logger.add_metacognitive_response(sid, "Planning", feedback="x")

        before = time.time()

        with external_lock(2.2):
            asyncio.run(scenario())

        stamp = logger.find_learning_log(sid)["metacognitive_responses"][0][
            "timestamp"
        ]
        written = time.mktime(time.strptime(stamp, "%Y-%m-%d %H:%M:%S"))
        self.assertLess(written - before, 1.0)


class ConnectionTest(unittest.TestCase):

    def test_one_thread_with_one_connection_does_all_writes(self):
        db.shutdown()
        opened = []
        real = sqlite3.connect

        def counting(*args, **kwargs):
            opened.append(threading.current_thread().name)

            return real(*args, **kwargs)

        db.init_db()

        with patch.object(db.sqlite3, "connect", counting):
            sid = new_session()

            for number in range(50):
                logger.add_metacognitive_response(
                    sid, "Planning", feedback=str(number)
                )

            registry_service.register_student(1, "S-1")

        self.assertEqual(opened.count("db-writer"), 1, opened)

    def test_the_writer_uses_wal_and_synchronous_full(self):
        values = db._submit(
            lambda conn: (
                conn.execute("PRAGMA journal_mode").fetchone()[0],
                conn.execute("PRAGMA synchronous").fetchone()[0],
                threading.current_thread().name,
            ),
            {"op": "test"}
        )

        self.assertEqual(values, ("wal", 2, "db-writer"))

    def test_reads_work_while_another_connection_holds_the_write_lock(self):
        new_session()
        registry_service.register_student(1, "S-1")

        with external_lock():
            started = time.perf_counter()
            self.assertEqual(len(logger.load_logs()), 1)
            self.assertEqual(len(logger.load_problem_logs()), 0)
            self.assertEqual(registry_service.get_all_students(), {"1": "S-1"})
            self.assertLess(time.perf_counter() - started, 1.0)

    def test_an_open_reader_does_not_block_the_writer(self):
        sid = new_session()

        with db.read_connection() as reader:
            reader.execute("BEGIN")
            reader.execute("SELECT * FROM learning_logs").fetchall()
            started = time.perf_counter()
            logger.complete_learning_session(sid, "COMPLETED")
            self.assertLess(time.perf_counter() - started, 1.0)
            reader.execute("COMMIT")


class NothingIsLostTest(unittest.TestCase):

    def queue_on_loop(self, sid, count):
        async def scenario():
            for number in range(count):
                logger.add_metacognitive_response(
                    sid, "Planning", feedback=str(number)
                )

        asyncio.run(scenario())

    @staticmethod
    def unwritten():
        rows = []

        if os.path.isdir(db.UNWRITTEN_DIR):
            for name in sorted(os.listdir(db.UNWRITTEN_DIR)):
                if name.startswith("db_unwritten_"):
                    path = os.path.join(db.UNWRITTEN_DIR, name)

                    with open(path, encoding="utf-8") as file:
                        rows += [json.loads(line) for line in file]

        return rows

    def test_a_lock_longer_than_the_busy_timeout_is_waited_out(self):
        sid = new_session()
        db.shutdown()

        with patch.object(db, "WRITER_BUSY_TIMEOUT_SECONDS", 0.1):
            with external_lock(1.0):
                self.queue_on_loop(sid, 20)

            self.assertTrue(db.flush(10))

        self.assertEqual(feedbacks(sid), [str(n) for n in range(20)])
        self.assertEqual(self.unwritten(), [])

    def test_shutdown_in_the_middle_of_the_queue_writes_everything(self):
        sid = new_session()

        with external_lock(1.0):
            self.queue_on_loop(sid, 100)
            self.assertGreater(db.pending_writes(), 90)
            self.assertTrue(db.shutdown(timeout=20))

        self.assertEqual(feedbacks(sid), [str(n) for n in range(100)])
        self.assertEqual(self.unwritten(), [])

    def test_if_it_stays_locked_the_rest_is_saved_to_a_file_in_order(self):
        sid = new_session()
        db.shutdown()

        with patch.object(db, "WRITER_BUSY_TIMEOUT_SECONDS", 0.1):
            with external_lock():
                self.queue_on_loop(sid, 10)
                self.assertFalse(db.shutdown(timeout=0.5))

        rows = self.unwritten()
        self.assertEqual(
            [r["entry"]["feedback"] for r in rows],
            [str(n) for n in range(10)]
        )
        self.assertEqual({r["session_id"] for r in rows}, {sid})
        self.assertEqual(feedbacks(sid), [])      # ไม่ถูกเขียนซ้ำภายหลัง

    def test_writes_after_shutdown_still_work(self):
        sid = new_session()
        db.shutdown()
        logger.add_metacognitive_response(sid, "Planning", feedback="หลังปิด")

        self.assertEqual(feedbacks(sid), ["หลังปิด"])

    def test_a_broken_write_is_saved_and_the_queue_continues(self):
        sid = new_session()

        def broken(log):
            raise KeyError("x")

        with self.assertRaises(KeyError):
            db.modify_learning_log(sid, broken, record={"call": "broken"})

        logger.add_metacognitive_response(sid, "Planning", feedback="ต่อได้")
        self.assertEqual(feedbacks(sid), ["ต่อได้"])
        self.assertEqual([r["call"] for r in self.unwritten()], ["broken"])


CHILD = """
    import asyncio, os, signal, sqlite3, sys, threading
    sys.path.insert(0, {root!r})
    import main, logger
    from storage import db
    db.UNWRITTEN_DIR = {unwritten!r}
    sid = logger.add_learning_log(
        user_id=1, username="u", user_question="q"
    )["session_id"]
    print(sid, flush=True)

    lock = sqlite3.connect(
        db.get_db_path(), isolation_level=None, check_same_thread=False
    )

    async def fake_start(token, *, reconnect=True):
        lock.execute("BEGIN IMMEDIATE")          # คิวค้างแน่นอนตอนสั่งหยุด
        threading.Timer(1.5, lambda: lock.execute("COMMIT")).start()

        for number in range(150):
            logger.add_metacognitive_response(
                sid, "Planning", feedback=str(number)
            )

        print("PENDING", db.pending_writes(), flush=True)

        if {how!r} == "close":
            return
        if {how!r} == "external":
            while True:
                await asyncio.sleep(0.05)

        signal.raise_signal(getattr(signal, {how!r}))
        await asyncio.sleep(30)
        print("สัญญาณไม่หยุดบอท", flush=True)

    main.bot.start = fake_start                  # bot.run และการปิดเป็นของจริง
    main.run_bot("test")
    print("EXIT", flush=True)
"""


class BotShutdownProcessTest(unittest.TestCase):
    """บอทจริงคนละโปรเซส: สั่งหยุดตอนคิวเขียนยังค้าง แล้วนับข้อมูลในไฟล์"""

    def run_child(self, how):
        folder = tempfile.mkdtemp()
        database = os.path.join(folder, "bot.db")
        script = textwrap.dedent(CHILD.format(
            root=ROOT, how=how,
            unwritten=os.path.join(folder, "unwritten")
        ))
        env = dict(
            os.environ, DATABASE_PATH=database, PYTHONIOENCODING="utf-8",
            TYPHOON_API_KEY="test", DISCORD_TOKEN="test",
        )
        flags = (
            subprocess.CREATE_NEW_PROCESS_GROUP
            if how == "external" and os.name == "nt" else 0
        )
        process = subprocess.Popen(
            [sys.executable, "-c", script], env=env, cwd=ROOT,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", creationflags=flags
        )
        head = []

        try:
            if how == "external":
                while not head or not head[-1].startswith("PENDING"):
                    line = process.stdout.readline()
                    self.assertTrue(line, "โปรเซสจบก่อนส่งสัญญาณ")
                    head.append(line.strip())

                time.sleep(0.2)
                process.send_signal(
                    __import__("signal").CTRL_BREAK_EVENT
                    if os.name == "nt"
                    else __import__("signal").SIGTERM
                )

            output, errors = process.communicate(timeout=90)
        finally:
            process.kill()

        lines = head + output.splitlines()
        self.assertEqual(process.returncode, 0, errors[-2000:])
        self.assertIn("EXIT", lines)
        self.assertNotIn("สัญญาณไม่หยุดบอท", lines)
        pending = next(
            int(line.split()[1]) for line in lines
            if line.startswith("PENDING")
        )
        self.assertGreater(pending, 100)

        connection = sqlite3.connect(database)
        stored = json.loads(connection.execute(
            "SELECT metacognitive_responses FROM learning_logs"
        ).fetchone()[0])
        connection.close()

        self.assertEqual(
            [r["feedback"] for r in stored], [str(n) for n in range(150)]
        )
        self.assertFalse(os.path.exists(os.path.join(folder, "unwritten")))

    def test_normal_close(self):
        self.run_child("close")

    def test_ctrl_c(self):
        self.run_child("SIGINT")

    def test_sigterm(self):
        self.run_child("SIGTERM")

    @unittest.skipUnless(os.name == "nt", "มีเฉพาะ Windows")
    def test_sigbreak(self):
        self.run_child("SIGBREAK")

    def test_a_signal_sent_by_another_process(self):
        self.run_child("external")


class CancelAndDuplicatesWithQueuedWritesTest(_cancel._RealStorage):
    """ฐานข้อมูลถูกล็อกตลอดช่วงยกเลิกและส่งซ้ำ: บอทต้องตอบได้ทันที และเมื่อ
    ปลดล็อกแล้วข้อมูลต้องถูกต้องตามลำดับ"""

    def test_cancel_and_resend_while_the_database_is_locked(self):
        fake = _cancel.GatedTyphoon()
        seen = {}

        async def scenario(release):
            old = await self.start_problem()
            waiting = asyncio.create_task(self.say("ต้องรู้ข้อมูลที่รับเข้ามา"))
            await _cancel.until(lambda: fake.count == 1)
            started = time.perf_counter()
            await self.say("ส่งซ้ำ 1")
            await self.say("ส่งซ้ำ 2")
            await self.say("!cancel")
            await asyncio.wait_for(waiting, 2)
            new = await self.start_problem("P05")
            second = asyncio.create_task(self.say("ต้องรู้ค่าที่โจทย์ให้"))
            await _cancel.until(lambda: fake.count == 2)
            await second
            await self.say("พิมพ์ต่อในขั้นส่งอัลกอริทึม")
            fake.release_all()
            await asyncio.sleep(0.4)             # ผลเก่ากลับมาตอนยังล็อก
            seen["seconds"] = time.perf_counter() - started
            seen["pending"] = db.pending_writes()
            release()

            return old, new

        db.prepare()

        with patch.object(typhoon_service, "client", fake.client()):
            with external_lock() as release:
                old, new = asyncio.run(scenario(release))

        self.assertLess(seen["seconds"], 4.0)
        self.assertGreater(seen["pending"], 0)       # ยังไม่ได้เขียนระหว่างล็อก
        self.assertEqual(self.channel.sent.count(main.AI_BUSY_MESSAGE), 1)
        old_log, new_log = self.log_of(old), self.log_of(new)
        self.assertEqual(old_log["final_status"], "CANCELLED")
        self.assertEqual(old_log.get("metacognitive_responses", []), [])
        self.assertNotIn(
            _cancel.OLD, json.dumps(logger.load_logs(), ensure_ascii=False)
        )
        self.assertEqual(new_log["final_status"], "IN_PROGRESS")
        self.assertEqual(
            [(r["student_answer"], r["feedback"])
             for r in new_log["metacognitive_responses"]],
            [("ต้องรู้ค่าที่โจทย์ให้", _cancel.NEW)]
        )
        self.assertEqual(
            [r["session_id"] for r in logger.load_logs()],
            [old["session_id"], new["session_id"]]
        )


class WarmupDoesNotOverwriteTest(_cancel._RealStorage):

    def warmup(self):
        return main.warmup.callback(self.ctx())

    def test_while_ai_is_waiting(self):
        fake = _cancel.GatedTyphoon()

        async def scenario():
            session = await self.start_problem()
            waiting = asyncio.create_task(self.say("ต้องรู้ข้อมูลที่รับเข้ามา"))
            await _cancel.until(lambda: fake.count == 1)
            self.channel.sent.clear()
            await self.warmup()
            sent = list(self.channel.sent)
            same = main.pending_learning_sessions[_cancel.USER] is session
            fake.release_all()
            await waiting

            return session, sent, same

        with patch.object(typhoon_service, "client", fake.client()):
            session, sent, same = asyncio.run(scenario())

        self.assertEqual(sent, ["ยังประมวลผลอยู่ รอผลก่อน หรือพิมพ์ !cancel"])
        self.assertTrue(same)
        self.assertEqual(len(logger.load_logs()), 1)     # ไม่สร้างเซสชันใหม่
        self.assertEqual(
            len(self.log_of(session)["metacognitive_responses"]), 1
        )

    def test_with_a_pending_session_and_no_ai_call(self):
        async def scenario():
            session = await self.start_problem()
            self.channel.sent.clear()
            await self.warmup()

            return session

        session = asyncio.run(scenario())

        self.assertIs(main.pending_learning_sessions[_cancel.USER], session)
        self.assertEqual(self.channel.sent, [main.WARMUP_PENDING_MESSAGE])
        self.assertEqual(len(logger.load_logs()), 1)

    def test_starts_normally_without_a_session_and_after_cancel(self):
        async def scenario():
            await self.warmup()
            first = main.pending_learning_sessions[_cancel.USER]
            await self.say("!cancel")
            await self.warmup()

            return first

        first = asyncio.run(scenario())
        second = main.pending_learning_sessions[_cancel.USER]

        self.assertIsNot(first, second)
        self.assertEqual(second["phase"], "LG01_WARMUP_QP")
        self.assertEqual(
            [r["final_status"] for r in logger.load_logs()],
            ["CANCELLED", "IN_PROGRESS"]
        )


if __name__ == "__main__":
    unittest.main()
