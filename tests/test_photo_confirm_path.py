"""
เส้นทาง P12 ทางภาพ: พิมพ์คำอธิบายก่อน/หลังส่งภาพ ขั้นยืนยันต้องไม่ถูกข้าม
(OCR และ AI ถูก mock ทั้งหมด)

    python -m pytest tests/test_photo_confirm_path.py
"""

import asyncio
import json
import os
import sys
import time
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ.setdefault("TYPHOON_API_KEY", "test")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("DISCORD_TOKEN", "test")

import main  # noqa: E402
import student_response_service as srs  # noqa: E402
from services.problem_service import get_problem  # noqa: E402
from tests.test_photo_input import (  # noqa: E402
    FakeAttachment, _Base, p04_algorithm, worksheet,
)

P12 = get_problem("P12")
Q21_EXPLANATION = "อธิบาย วนไม่จบเพราะไม่ได้รับค่าใหม่"
# ข้อความอธิบายที่มีคำ เริ่ม / จบ / แสดง (พบได้ปกติเมื่ออธิบายบั๊กเรื่องวนไม่จบ)
LATE_EXPLANATION = (
    "อธิบาย เดิมเริ่มวนแล้วไม่จบ จึงไม่ได้แสดงผล เลยเพิ่มรับค่าใหม่ในลูป"
)


class P12PhotoPathTest(_Base):

    def setUp(self):
        super().setUp()
        self.typhoon = []

        def llm(prompt):
            self.typhoon.append(prompt)
            return json.dumps({
                "response_type": "ALGORITHM_ANSWER",
                "understanding_level": "GOOD", "feedback": "f",
                "strength": "s", "improvement": "", "progress": "",
                "next_action": "CONTINUE", "matches_model_answer": True,
            })

        self.extra = [
            patch.object(
                main, "evaluate_student_response",
                srs.evaluate_student_response
            ),
            patch.object(main, "ask_evaluation_deterministic", llm),
            patch.object(main, "get_student_id", lambda uid: "S"),
            patch.object(
                main, "add_learning_log",
                lambda **kw: {"session_id": self.log_id}
            ),
        ]
        for patcher in self.extra:
            patcher.start()

        self.ocr_result = P12["model_answer"]
        main.pending_learning_sessions.clear()
        ctx = type("C", (), {})()
        ctx.author = self.author

        async def send(text=None, **kwargs):
            self.sent.append(text or "")

        ctx.send = send
        asyncio.run(main._start_problem_algorithm_session(ctx, P12))
        self.session = main.pending_learning_sessions[self.USER_ID]

    def tearDown(self):
        # ปลด mock ของคลาสนี้ก่อนของคลาสแม่ (ลำดับย้อนกลับ) ไม่ให้ค้างไปเทสต์อื่น
        for patcher in reversed(self.extra):
            patcher.stop()
        super().tearDown()

    def _answer_q21(self, text=Q21_EXPLANATION):
        self._say(text)
        self.assertEqual(self.session["phase"], "ALGORITHM_ANSWER")

    def assertWaitingForConfirmation(self):
        self.assertEqual(self.typhoon, [])
        self.assertIn("pending_ocr", self.session)
        self.assertEqual(self.session["attempt"], 1)
        self.assertEqual(self.session["phase"], "ALGORITHM_ANSWER")
        self.assertEqual(self._inputs(), [])

    # ---- เส้นทางตามที่รายงาน: ทำงานถูกต้อง ----

    def test_q21_explanation_then_photo_waits_for_confirmation(self):
        self._answer_q21()

        shown = self._photo()

        self.assertIn("อ่านได้ดังนี้", shown)
        self.assertWaitingForConfirmation()

    def test_only_a_confirmation_message_starts_the_evaluation(self):
        self._answer_q21()
        self._photo()

        self._say("ถูกต้อง")

        self.assertEqual(len(self.typhoon), 1)
        (record,) = self._inputs()
        self.assertEqual(
            (record["input_mode"], record["edited"], record["counted"]),
            ("photo", False, True),
        )
        self.assertNotIn(Q21_EXPLANATION, record["confirmed_text"])

    def test_the_bots_own_confirmation_message_does_not_confirm(self):
        self._answer_q21()
        shown = self._photo()

        bot_message = self._message(shown)
        bot_message.author = type("B", (), {"id": 1, "bot": True})()
        asyncio.run(main.on_message(bot_message))

        self.assertWaitingForConfirmation()

    def test_yes_typed_while_still_reading_does_not_pre_confirm(self):
        self._answer_q21()

        def slow(data, timeout=None):
            time.sleep(0.2)
            return P12["model_answer"]

        async def scenario():
            photo = asyncio.create_task(main.on_message(
                self._message(attachments=[FakeAttachment()])
            ))
            await asyncio.sleep(0.05)
            await main.on_message(self._message("ถูกต้อง"))
            await photo

        with patch.object(main, "run_typhoon_ocr", slow):
            asyncio.run(scenario())

        self.assertWaitingForConfirmation()

    # ---- ข้อความที่พิมพ์ช่วงยืนยันต้องไม่ถูกส่งตรวจ ----

    def test_bug_explanation_while_waiting_must_not_replace_the_photo(self):
        self._answer_q21()
        self._photo()

        self._say(LATE_EXPLANATION)

        self.assertWaitingForConfirmation()

    def test_bug_marked_explanation_while_waiting_must_keep_the_photo(self):
        self._answer_q21()
        self._photo()

        self._say("อธิบาย: เดิมเริ่มวนแล้วไม่จบ")

        self.assertWaitingForConfirmation()

    def test_bug_explanation_during_reading_must_not_drop_the_photo(self):
        self._answer_q21()

        def slow(data, timeout=None):
            time.sleep(0.2)
            return P12["model_answer"]

        async def scenario():
            photo = asyncio.create_task(main.on_message(
                self._message(attachments=[FakeAttachment()])
            ))
            await asyncio.sleep(0.05)
            await main.on_message(self._message(
                "อธิบาย เพราะเดิมวนซ้ำตลอด จึงเพิ่มรับค่าใหม่"
            ))
            await photo

        with patch.object(main, "run_typhoon_ocr", slow):
            asyncio.run(scenario())

        self.assertIn("pending_ocr", self.session)
        self.assertWaitingForConfirmation()
        self.assertIn("pending_explanation", self.session)

    # ---- คำอธิบายถูกเก็บแยก แล้วยังรอยืนยันอัลกอริทึมจากภาพ ----

    def test_explain_after_a_p12_photo_is_kept_and_sent_with_yes(self):
        self._answer_q21()
        self._photo()

        for text in (
            "อธิบาย เดิมเริ่มวนแล้วไม่จบ",
            "อธิบาย: " + LATE_EXPLANATION.split(" ", 1)[1],
        ):
            with self.subTest(text=text[:12]):
                shown = self._say(text)

                self.assertIn(main.DEBUG_EXPLANATION_RECORDED_MESSAGE, shown)
                self.assertIn(main.OCR_CONFIRM_FOOTER, shown)
                self.assertWaitingForConfirmation()

        stored = self.session["pending_explanation"]
        original = self.session["pending_ocr"]["text"]
        self.assertEqual(stored, LATE_EXPLANATION.split(" ", 1)[1])

        shown = self._say("ถูกต้อง")

        (record,) = self._inputs()
        self.assertEqual(record["confirmed_text"], original)
        self.assertEqual(record["explanation"], stored)
        self.assertIs(record["edited"], False)
        self.assertEqual(len(self.typhoon), 1)
        self.assertNotIn("pending_explanation", self.session)
        # มีคำอธิบายแล้ว จึงไม่ถามคำถามอธิบายซ้ำ
        self.assertNotEqual(self.session["phase"], "DEBUG_EXPLANATION")

    def test_the_explanation_survives_a_new_photo(self):
        self._answer_q21()
        self._photo()
        self._say("อธิบาย: เพิ่มรับค่าใหม่")

        self._photo()
        self._say("ถูกต้อง")

        self.assertEqual(self._inputs()[0]["explanation"], "เพิ่มรับค่าใหม่")

    def test_a_failed_evaluation_keeps_the_explanation(self):
        self._answer_q21()
        self._photo()
        self._say("อธิบาย: เพิ่มรับค่าใหม่")

        with patch.object(
            main, "evaluate_student_response",
            lambda *a, **k: {"success": False, "message": "x"}
        ):
            self._say("ถูกต้อง")

        self.assertIn("pending_ocr", self.session)
        self.assertEqual(
            self.session["pending_explanation"], "เพิ่มรับค่าใหม่"
        )


class TypedWhileConfirmingTest(_Base):
    """P04: ข้อความที่พิมพ์ระหว่างรอยืนยันต้องไม่ถูกส่งตรวจทันที"""

    SENTENCES = (
        "ผมเขียนแสดงผลไว้แล้วนะ",
        "ภาพนี้ถ้าอ่านไม่ครบทำไงดี",
        "เริ่มต้นแล้วทำไมไม่จบ",
        "แสดงผลถูกไหม",
        "อธิบาย เดิมเริ่มวนแล้วไม่จบ จึงไม่ได้แสดงผล",
    )

    def test_general_sentences_after_a_p04_photo_do_nothing(self):
        self._photo()
        pending = dict(self.session["pending_ocr"])

        for text in self.SENTENCES:
            with self.subTest(text=text):
                shown = self._say(text)

                self.assertEqual(shown, main.OCR_NOT_ALGORITHM_MESSAGE)
                self.assertEqual(self.session["pending_ocr"], pending)
                self.assertEqual(self.session["phase"], "ALGORITHM_ANSWER")
                self.assertNotCounted()

        # ไม่ใช่โจทย์ debug: ไม่เก็บคำอธิบาย
        self.assertNotIn("pending_explanation", self.session)

    def test_a_well_formed_correction_asks_to_confirm_again(self):
        self._photo(worksheet(p04_algorithm(10)))

        shown = self._say(p04_algorithm(20))

        self.assertIn(main.OCR_CORRECTION_HEADER, shown)
        self.assertIn("pages >= 20", shown)
        self.assertIn(main.OCR_CONFIRM_FOOTER, shown)
        self.assertNotCounted()
        self.assertEqual(
            self.session["pending_ocr"]["text"], p04_algorithm(20)
        )

        self._say("ถูกต้อง")

        self.assertEqual(len(self.evaluations), 1)
        self.assertEqual(self.evaluations[0][0][2], p04_algorithm(20))
        (record,) = self._inputs()
        self.assertIs(record["edited"], True)
        self.assertIn("pages >= 10", record["ocr_raw_text"])


if __name__ == "__main__":
    unittest.main()
