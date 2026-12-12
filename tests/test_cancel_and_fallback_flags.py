"""
- คำยืนยันผลอ่านภาพรับ "ถูกต้อง" และ "ใช่"
- !cancel ระหว่างรอ AI: ใช้ได้เสมอ และผลของคำขอเดิมต้องไม่ถูกแสดง/บันทึก
- extra ของ learning_logs บอกว่า feedback ใดเป็นข้อความสำรอง

ใช้ SQLite ชั่วคราวจริง (conftest) และ SDK จริงกับ transport จำลอง

    python -m pytest tests/test_cancel_and_fallback_flags.py
"""

import asyncio
import json
import os
import sqlite3
import sys
import threading
import time
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ.setdefault("TYPHOON_API_KEY", "test")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("DISCORD_TOKEN", "test")

import httpx2  # noqa: E402
from openai import OpenAI  # noqa: E402

import logger  # noqa: E402
import main  # noqa: E402
import student_response_service as srs  # noqa: E402
import typhoon_call_log  # noqa: E402
import typhoon_resilience as resilience  # noqa: E402
import typhoon_service  # noqa: E402
import services.registry_service as registry_service  # noqa: E402
from services.problem_service import get_problem  # noqa: E402
from storage import db  # noqa: E402
# import ทั้งโมดูล: ถ้า import คลาสมาตรง ๆ pytest จะรันเทสต์ของคลาสนั้นซ้ำ
from tests import test_load_30_sessions as _load  # noqa: E402

P04 = get_problem("P04")
USER = 7301
OLD = "ผลเก่าของคำขอที่ถูกยกเลิก"
NEW = "ผลของโจทย์ใหม่"
# ตัวเลขตายตัว: ตัวประเมินจะเขียน eval log ถ้าได้ผลจาก AI
HARDCODED = "1. เริ่มต้น\n2. คำนวณ cost = 20 × 10\n3. แสดง 200\n4. จบ"


def completion(text):
    return httpx2.Response(200, json={
        "id": "x", "object": "chat.completion", "created": 0, "model": "m",
        "choices": [{
            "index": 0, "finish_reason": "stop",
            "message": {"role": "assistant", "content": text},
        }],
    })


class GatedTyphoon:
    """request ลำดับที่ระบุจะค้างจนกว่าจะปล่อย แล้วตอบข้อความ "ผลเก่า" """

    def __init__(self, hold=1):
        self.hold = hold
        self.gates = [threading.Event() for _ in range(hold)]
        self.count = 0
        self.returned = 0
        self.lock = threading.Lock()

    def __call__(self, request):
        with self.lock:
            number = self.count
            self.count += 1

        held = number < self.hold

        if held:
            self.gates[number].wait(10)

        marker = OLD if number == 0 else NEW

        if "Return ONLY valid JSON" in request.content.decode("utf-8"):
            text = json.dumps({
                "response_type": "ALGORITHM_ANSWER",
                "understanding_level": "PARTIAL", "feedback": marker,
                "strength": marker, "improvement": marker, "progress": "",
                "next_action": "HINT",
            }, ensure_ascii=False)
        else:
            text = marker

        self.returned += 1

        return completion(text)

    def client(self):
        return typhoon_call_log.instrument(OpenAI(
            api_key="test", base_url="http://typhoon.invalid/v1",
            max_retries=0,
            http_client=httpx2.Client(transport=httpx2.MockTransport(self)),
        ))

    def release_all(self):
        for gate in self.gates:
            gate.set()


async def until(condition, seconds=5.0):
    deadline = time.monotonic() + seconds

    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("รอเงื่อนไขนานเกินไป")

        await asyncio.sleep(0.01)


class _RealStorage(unittest.TestCase):

    def setUp(self):
        main.pending_learning_sessions.clear()
        main.active_problem_context.clear()
        main.ai_turns_in_progress.clear()
        self.channel = _load.Channel()
        registry_service.register_student(USER, "S-7301")
        commands = {
            "!cancel": main.cancel.callback,
        }

        async def process_commands(message):
            await commands[message.content.strip().lower()](self.ctx())

        patcher = patch.object(main.bot, "process_commands", process_commands)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        main.pending_learning_sessions.clear()
        main.active_problem_context.clear()
        main.ai_turns_in_progress.clear()

    def ctx(self):
        ctx = type("Ctx", (), {})()
        ctx.author = _load.author(USER)
        ctx.channel = self.channel
        ctx.send = self.channel.send
        ctx.guild = None

        return ctx

    def say(self, text, channel=None):
        return main.on_message(
            _load.message(USER, channel or self.channel, text)
        )

    async def start_problem(self, problem_id="P04"):
        await main.problem.callback(self.ctx(), problem_id)
        await main.alg.callback(self.ctx())

        return main.pending_learning_sessions[USER]

    @staticmethod
    def log_of(session):
        return logger.find_learning_log(session["session_id"])

    @staticmethod
    def eval_log():
        try:
            with open(srs.DEBUG_EVAL_LOG_PATH, encoding="utf-8") as file:
                return file.read()
        except FileNotFoundError:
            return ""


class CancelWhileWaitingTest(_RealStorage):

    async def prepare(self, stage):
        session = await self.start_problem()
        answer = "ต้องรู้ข้อมูลที่รับเข้ามา"

        if stage in ("evaluation", "monitoring"):
            session["phase"] = (
                "EVALUATION_QP" if stage == "evaluation"
                else "MONITORING_QP_POST_ALGORITHM"
            )
            session["active_qp"] = main.get_session_qp(
                "LG02", stage.capitalize()
            )
            session["attempt_history"] = [
                {"student_answer": P04["model_answer"]}
            ]
        elif stage == "warmup":
            main.pending_learning_sessions.pop(USER)
            await main.warmup.callback(self.ctx())
            session = main.pending_learning_sessions[USER]
        elif stage.startswith("algorithm"):
            session["phase"] = "ALGORITHM_ANSWER"
            answer = HARDCODED

            if stage == "algorithm_photo":
                session["pending_ocr"] = {"text": HARDCODED, "seconds": 1.0}
                answer = "ถูกต้อง"

        return session, answer

    async def cancel_scenario(self, stage, new_turn_in_flight):
        # new_turn_in_flight: คำตอบของโจทย์ใหม่กำลังรอ AI ตอนที่ผลเก่ากลับมา
        fake = GatedTyphoon(hold=2 if new_turn_in_flight else 1)

        with patch.object(typhoon_service, "client", fake.client()):
            try:
                old, answer = await self.prepare(stage)
                self.channel.sent.clear()
                waiting = asyncio.create_task(self.say(answer))
                await until(lambda: fake.count == 1)

                await self.say("!CANCEL" if stage == "planning" else "!cancel")
                self.assertNotIn(main.AI_BUSY_MESSAGE, self.channel.sent)
                self.assertNotIn(USER, main.pending_learning_sessions)
                await asyncio.wait_for(waiting, 2)   # จบได้โดยไม่รอ API

                new = await self.start_problem("P05")
                self.assertIsNot(new, old)
                # อ่านนอก event loop: รอคิวเขียนของการยกเลิกให้ครบก่อน
                old_snapshot = await asyncio.to_thread(self.log_of, old)
                eval_before = self.eval_log()
                new_channel = _load.Channel()
                second = asyncio.create_task(
                    self.say("ต้องรู้ค่าที่โจทย์ให้", new_channel)
                )
                await until(lambda: fake.count == 2)

                if new_turn_in_flight:
                    new_turn = main.ai_turns_in_progress[USER]
                else:
                    await second

                sent_before = list(self.channel.sent)
                fake.gates[0].set()                  # ผลเก่ากลับมา
                await until(lambda: fake.returned >= (
                    1 if new_turn_in_flight else 2
                ))
                await asyncio.sleep(0.3)

                if new_turn_in_flight:
                    # ผลเก่าต้องไม่ปลดการกันส่งซ้ำของรอบใหม่
                    self.assertIs(
                        main.ai_turns_in_progress.get(USER), new_turn
                    )
                    fake.release_all()
                    await second

                return (old, new, old_snapshot, eval_before, sent_before,
                        new_channel)
            finally:
                fake.release_all()
                await asyncio.sleep(0.2)

    def check(self, stage, new_turn_in_flight=False):
        old, new, snapshot, eval_before, sent_before, new_channel = (
            asyncio.run(self.cancel_scenario(stage, new_turn_in_flight))
        )
        old_log = self.log_of(old)
        new_log = self.log_of(new)

        # ไม่แสดง
        self.assertEqual(self.channel.sent, sent_before)
        self.assertNotIn(OLD, self.channel.text + new_channel.text)

        # ไม่บันทึก: log ของเซสชันเดิมเท่ากับตอนยกเลิกทุกช่อง
        self.assertEqual(old_log, snapshot)
        self.assertEqual(old_log["final_status"], "CANCELLED")
        self.assertEqual(old_log["student_responses"], [])
        self.assertEqual(old_log.get("metacognitive_responses", []), [])
        self.assertEqual(old_log.get("feedback_flags", []), [])
        self.assertNotIn("algorithm_inputs", old_log)
        self.assertNotIn(OLD, json.dumps(
            logger.load_logs(), ensure_ascii=False
        ))
        self.assertEqual(self.eval_log(), eval_before)
        self.assertNotIn(OLD, self.eval_log())

        # โจทย์ใหม่ทำงานปกติ ไม่ปนของเก่า
        self.assertIs(main.pending_learning_sessions[USER], new)
        self.assertEqual(new_log["final_status"], "IN_PROGRESS")
        self.assertEqual(
            [r["feedback"] for r in new_log["metacognitive_responses"]], [NEW]
        )
        self.assertEqual(new.get("attempt_history", []), [])
        self.assertNotIn(main.AI_BUSY_MESSAGE, new_channel.sent)
        self.assertEqual(main.ai_turns_in_progress, {})

        # การยกเลิกไม่ใช่ความล้มเหลวของ API
        with open(typhoon_call_log.CALL_LOG_PATH, encoding="utf-8") as file:
            self.assertNotIn('"fallback"', file.read())

    def test_every_stage_that_waits_for_ai(self):
        for stage in (
            "planning", "monitoring", "evaluation", "warmup",
            "algorithm_text", "algorithm_photo",
        ):
            with self.subTest(stage=stage):
                self.tearDown()

                if os.path.exists(typhoon_call_log.CALL_LOG_PATH):
                    os.remove(typhoon_call_log.CALL_LOG_PATH)

                self.check(stage)

    def test_old_result_arrives_while_the_new_answer_is_waiting(self):
        self.check("algorithm_text", new_turn_in_flight=True)

    def test_other_messages_are_still_held_while_waiting(self):
        async def scenario():
            fake = GatedTyphoon()

            with patch.object(typhoon_service, "client", fake.client()):
                _, answer = await self.prepare("planning")
                waiting = asyncio.create_task(self.say(answer))
                await until(lambda: fake.count == 1)
                await self.say("ส่งซ้ำ")
                fake.release_all()
                await waiting

            return fake.count

        self.assertEqual(asyncio.run(scenario()), 1)
        self.assertEqual(self.channel.sent.count(main.AI_BUSY_MESSAGE), 1)


class CancellationPlumbingTest(unittest.TestCase):

    def test_a_reply_that_arrives_after_cancel_never_reaches_the_evaluator(self):
        async def scenario():
            turn = resilience.AiTurn()
            gate = threading.Event()

            def slow(prompt):
                gate.wait(5)

                return "สาย"

            call = resilience.threaded_llm(
                slow, resilience.EVALUATION_POLICY, "k",
                asyncio.get_running_loop(), turn
            )
            worker = asyncio.create_task(asyncio.to_thread(call, "p"))
            await asyncio.sleep(0.1)
            turn.cancel()

            try:
                with self.assertRaises(resilience.TurnCancelled):
                    await worker

                with self.assertRaises(resilience.TurnCancelled):
                    await asyncio.to_thread(call, "p")    # ไม่ส่ง request ใหม่
            finally:
                gate.set()

        asyncio.run(scenario())

    def test_the_wait_notice_does_not_swallow_a_cancel(self):
        class SlowChannel:
            async def send(self, text):
                await asyncio.sleep(0.3)

        async def scenario():
            reached = []

            async def work():
                async with resilience.wait_notice(
                    SlowChannel(), "รอ", after=0.01
                ):
                    await asyncio.sleep(0.05)

                reached.append("หลังบล็อก")

            task = asyncio.create_task(work())
            await asyncio.sleep(0.15)         # กำลังรอปิดข้อความรอ
            task.cancel()

            with self.assertRaises(asyncio.CancelledError):
                await task

            return reached

        self.assertEqual(asyncio.run(scenario()), [])


class FeedbackFlagsTest(_RealStorage):

    def answer_planning(self, handler):
        client = typhoon_call_log.instrument(OpenAI(
            api_key="test", base_url="http://typhoon.invalid/v1",
            max_retries=0,
            http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
        ))

        async def scenario():
            session = await self.start_problem()
            await self.say("ต้องรู้ข้อมูลที่รับเข้ามา")

            return session

        with patch.object(typhoon_service, "client", client):
            return asyncio.run(scenario())

    @staticmethod
    def extra_column(session):
        connection = sqlite3.connect(db.get_db_path())

        try:
            row = connection.execute(
                "SELECT extra FROM learning_logs WHERE session_id = ?",
                (session["session_id"],)
            ).fetchone()
        finally:
            connection.close()

        return json.loads(row[0])

    def test_ai_feedback_is_marked_false(self):
        session = self.answer_planning(lambda request: completion(NEW))

        self.assertEqual(self.extra_column(session)["feedback_flags"], [{
            "response_index": 0, "is_fallback": False,
            "fallback_reason": None,
        }])

    def test_fallback_feedback_is_marked_with_its_reason(self):
        session = self.answer_planning(lambda request: httpx2.Response(
            429, headers={"retry-after": "60"}, json={}
        ))
        flags = self.extra_column(session)["feedback_flags"]

        self.assertEqual(flags, [{
            "response_index": 0, "is_fallback": True,
            "fallback_reason": "rate_limit_429",
        }])
        stored = self.log_of(session)["metacognitive_responses"]
        self.assertEqual(
            stored[flags[0]["response_index"]]["feedback"],
            main.QP_FALLBACK_MESSAGE,
        )
        self.assertNotIn("is_fallback", stored[0])

    def test_flags_keep_the_order_of_mixed_responses_and_add_no_ids(self):
        entry = logger.add_learning_log(
            user_id=USER, username="u", user_question="q"
        )
        sid = entry["session_id"]
        logger.add_metacognitive_response(sid, "Planning", feedback="ai")
        logger.add_hint_usage(sid, "H1", 1, "hint")
        logger.add_metacognitive_response(
            sid, "Evaluation", feedback="สำรอง",
            is_fallback=True, fallback_reason="deadline"
        )
        logger.add_metacognitive_response(
            sid, "Monitoring", feedback=None, fallback_reason="ไม่ควรเก็บ"
        )
        flags = logger.find_learning_log(sid)["feedback_flags"]

        self.assertEqual(
            [(f["response_index"], f["is_fallback"], f["fallback_reason"])
             for f in flags],
            [(0, False, None), (1, True, "deadline"), (2, False, None)],
        )

        for flag in flags:
            self.assertEqual(
                set(flag),
                {"response_index", "is_fallback", "fallback_reason"},
            )


class ConfirmWordTest(unittest.TestCase):

    def test_both_words_are_accepted(self):
        for text in (
            "ถูกต้อง", "ถูกต้องครับ", "ถูกต้อง ค่ะ", "ถูกต้อง!", "ใช่",
            "ใช่ครับ",
        ):
            with self.subTest(text=text):
                self.assertTrue(main._OCR_CONFIRM_WORD.fullmatch(text))

    def test_other_sentences_are_not_confirmations(self):
        for text in ("ถูกต้องไหม", "ไม่ถูกต้อง", "ไม่ใช่", "ถูก"):
            with self.subTest(text=text):
                self.assertIsNone(main._OCR_CONFIRM_WORD.fullmatch(text))

    def test_the_message_after_ocr_is_the_given_text(self):
        self.assertEqual(
            main.format_ocr_confirmation("x").split("```\n")[-1],
            "ระบบอาจอ่านผิด อ่านให้ครบทุกบรรทัด โดยเฉพาะตัวเลข\n"
            "ถ้าตรงกับที่เขียน พิมพ์ ถูกต้อง เพื่อส่งตรวจ\n"
            "ถ้าไม่ตรง พิมพ์ฉบับแก้ไขทั้งก้อน หรือส่งภาพใหม่",
        )

    def test_no_message_asks_for_the_old_word_at_the_photo_step(self):
        for text in (
            main.OCR_CHECK_WARNING, main.OCR_CONFIRM_FOOTER,
            main.OCR_NOT_ALGORITHM_MESSAGE,
            main.EVALUATION_UNAVAILABLE_PHOTO_MESSAGE,
        ):
            with self.subTest(text=text):
                self.assertNotRegex(text, r"(?<!ไม่)ใช่")


if __name__ == "__main__":
    unittest.main()
