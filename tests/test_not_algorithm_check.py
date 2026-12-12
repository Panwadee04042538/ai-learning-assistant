"""
ทดสอบขั้นรับอัลกอริทึม (phase ALGORITHM_ANSWER): ข้อความที่ไม่ดูเป็นอัลกอริทึมเลย
(ไม่มีขั้นตอนเป็นข้อ ๆ และไม่มีคำเกี่ยวกับรับค่า/คำนวณ/แสดงผล/เริ่ม/จบ)
ตอบข้อความสั้น ไม่นับครั้งที่ตอบ ไม่เรียก Typhoon ไม่ใช้กฎขาดแสดงผล/จบ

วิธีรัน (จากโฟลเดอร์หลักของโปรเจกต์):
    python -m unittest tests.test_not_algorithm_check -v
"""

import asyncio
import os
import sys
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


EXPECTED_MESSAGE = (
    "ข้อความนี้ยังไม่ใช่อัลกอริทึม ลองเขียนขั้นตอนเป็นข้อ ๆ "
    "หรือพิมพ์ 'ไม่รู้' เพื่อขอคำใบ้ ถ้าอยากเริ่มใหม่พิมพ์ !cancel"
)

NON_ALGORITHM_TEXTS = (
    "วันนี้อากาศเป็นไง", "555", "5555555", "สวัสดี", "ok", "งง", "👍",
    "เบื่อจังเลย", "", "   ", "3.14 5.5", "1. 2. 3.",
)

ALGORITHM_TEXTS = {
    "สั้นแต่ถูก": "รับค่า a บวก b แสดงผล",
    "ไม่มีเลขข้อ": (
        "เริ่มต้น\nรับค่า a\nรับค่า b\nคำนวณ total = a + b\nแสดงผล total\nจบ"
    ),
    "เลขข้อไม่มีคำสำคัญ": "1. อ่าน a\n2. ทำ b\n3. ได้ c",
    "หัวข้อด้วยขีด": "- รับค่า\n- แสดง",
    "เลขข้อติดกัน": "1. เริ่มต้น 2. รับค่า 3. จบ",
    "ภาษาอังกฤษ": "start input a print a end",
    "สูตรอย่างเดียว": "total = a + b",
    "เงื่อนไข": "ถ้า sets มากกว่า 5 ลดราคา",
    "วนซ้ำ": "ทำซ้ำจนกว่าจะพบ -1",
}


class FakeChannel:
    def __init__(self, sent):
        self.sent = sent

    async def send(self, text=None, **kwargs):
        self.sent.append(text or "")
        return FakeMessage(None, self, "")


class FakeAuthor:
    id = 9799
    bot = False

    def __str__(self):
        return "tester#9799"


class FakeMessage:
    def __init__(self, author, channel, content):
        self.author = author
        self.channel = channel
        self.content = content

    async def delete(self):
        pass


class FakeCtx:
    def __init__(self, sent):
        self.author = FakeAuthor()
        self.sent = sent

    async def send(self, text=None, **kwargs):
        self.sent.append(text or "")


class DetectionTest(unittest.TestCase):

    def test_message_text_is_exact(self):
        self.assertEqual(srs.NOT_ALGORITHM_MESSAGE, EXPECTED_MESSAGE)
        self.assertEqual(main.NOT_ALGORITHM_MESSAGE, EXPECTED_MESSAGE)

    def test_chatter_is_not_an_algorithm(self):
        for text in NON_ALGORITHM_TEXTS:
            with self.subTest(text=text):
                self.assertFalse(srs.looks_like_algorithm_answer(text))
                self.assertTrue(srs.is_non_algorithm_text(text))

    def test_real_algorithms_are_never_blocked(self):
        for label, text in ALGORITHM_TEXTS.items():
            with self.subTest(case=label):
                self.assertTrue(srs.looks_like_algorithm_answer(text))
                self.assertFalse(srs.is_non_algorithm_text(text))

    def test_every_model_answer_and_buggy_algorithm_is_an_algorithm(self):
        for number in range(1, 16):
            problem = get_problem(f"P{number:02d}")

            for key in ("model_answer", "buggy_algorithm"):
                if problem.get(key):
                    with self.subTest(problem=problem["id"], key=key):
                        self.assertFalse(
                            srs.is_non_algorithm_text(problem[key])
                        )

    def test_conceptual_questions_keep_their_existing_route(self):
        for text in ("ทำไมต้องใช้ loop", "แค่ if ไม่พอหรอ", "ใช้ยังไงอะ"):
            with self.subTest(text=text):
                self.assertFalse(srs.is_non_algorithm_text(text))

    def test_help_requests_are_not_algorithms_but_route_before(self):
        # "ขอเฉลย" / "ไม่รู้" ไม่ดูเป็นอัลกอริทึม แต่ถูก Help Trigger ดักก่อนเสมอ
        for text in ("ขอเฉลย", "ไม่รู้"):
            self.assertTrue(srs.is_non_algorithm_text(text))
            self.assertIsNotNone(main.detect_help_trigger(text))


class RoutingTest(unittest.TestCase):

    def setUp(self):
        main.pending_learning_sessions.clear()
        self.sent = []
        self.ctx = FakeCtx(self.sent)
        self.message = FakeMessage(
            self.ctx.author, FakeChannel(self.sent), ""
        )
        self.evaluate_calls = []
        self.log_calls = []
        self.help_calls = []
        self.qp_calls = []
        self.typhoon_calls = []

        def fake_evaluate(*args, **kwargs):
            self.evaluate_calls.append(args)
            return {
                "success": True, "understanding_level": "PARTIAL",
                "response_type": "ALGORITHM_ANSWER", "feedback": "f",
                "strength": "", "improvement": "", "progress": "",
                "next_action": "HINT",
            }

        async def fake_help(message, session, category):
            self.help_calls.append(category)

        async def fake_qp(message, session):
            self.qp_calls.append(message.content)

        self.patches = [
            patch.object(main, "is_registered", lambda uid: True),
            patch.object(main, "get_student_id", lambda uid: "S-9799"),
            patch.object(
                main, "add_learning_log", lambda **kw: {"session_id": "t"}
            ),
            patch.object(
                main, "update_learning_log",
                lambda **kw: self.log_calls.append(kw)
            ),
            patch.object(main, "add_hint_usage", lambda **kw: None),
            patch.object(main, "evaluate_student_response", fake_evaluate),
            patch.object(main, "handle_help_trigger", fake_help),
            patch.object(main, "handle_qp_response", fake_qp),
            patch.object(
                main, "ask_evaluation",
                lambda prompt: self.typhoon_calls.append(prompt) or "{}"
            ),
            patch.object(
                main, "ask_evaluation_deterministic",
                lambda prompt: self.typhoon_calls.append(prompt) or "{}"
            ),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in self.patches:
            patcher.stop()
        main.pending_learning_sessions.clear()

    def _session(self, problem_id="P05", phase="ALGORITHM_ANSWER"):
        asyncio.run(
            main._start_problem_algorithm_session(
                self.ctx, get_problem(problem_id)
            )
        )
        session = main.pending_learning_sessions[self.ctx.author.id]
        session["phase"] = phase

        return session

    def _say(self, text):
        self.sent.clear()
        self.message.content = text
        asyncio.run(main.on_message(self.message))

        return list(self.sent)

    # ---- ข้อความที่ไม่ใช่อัลกอริทึม ----
    def test_chatter_gets_only_the_short_message(self):
        for text in ("วันนี้อากาศเป็นไง", "555"):
            with self.subTest(text=text):
                main.pending_learning_sessions.clear()
                self.evaluate_calls.clear()
                session = self._session()

                sent = self._say(text)

                self.assertEqual(sent, [EXPECTED_MESSAGE])
                self.assertEqual(self.evaluate_calls, [])
                self.assertEqual(self.typhoon_calls, [])

    def test_it_does_not_count_as_an_attempt_or_touch_the_session(self):
        session = self._session()

        for text in ("555", "วันนี้อากาศเป็นไง", "555"):
            self._say(text)

        self.assertEqual(session["attempt"], 1)
        self.assertEqual(session.get("rule_rejection_count", 0), 0)
        self.assertEqual(session["attempt_history"], [])
        self.assertEqual(session["phase"], "ALGORITHM_ANSWER")
        self.assertEqual(self.log_calls, [])
        self.assertIn(self.ctx.author.id, main.pending_learning_sessions)

    def test_no_processing_message_and_no_missing_component_rule(self):
        self._session()

        sent = "\n".join(self._say("555"))

        self.assertNotIn("กำลังวิเคราะห์", sent)
        self.assertNotIn("ขาดขั้น", sent)
        self.assertNotIn("องค์ประกอบ", sent)

    # ---- ต้องไปทางเดิม ----
    def test_help_requests_still_go_the_original_way(self):
        for text, category in (
            ("ขอเฉลย", "ANSWER_REQUEST"), ("ไม่รู้", "STUCK"),
            ("ยังไม่รู้", "STILL_STUCK"), ("พอแล้ว", "QUIT_REQUEST"),
        ):
            with self.subTest(text=text):
                main.pending_learning_sessions.clear()
                self.help_calls.clear()
                self._session()

                sent = self._say(text)

                self.assertEqual(self.help_calls, [category])
                self.assertNotIn(EXPECTED_MESSAGE, sent)
                self.assertEqual(self.evaluate_calls, [])

    def test_real_algorithms_reach_the_evaluator(self):
        for label, text in ALGORITHM_TEXTS.items():
            with self.subTest(case=label):
                main.pending_learning_sessions.clear()
                self.evaluate_calls.clear()
                self._session()

                sent = self._say(text)

                self.assertEqual(len(self.evaluate_calls), 1)
                self.assertNotIn(EXPECTED_MESSAGE, sent)

    def test_conceptual_question_still_reaches_the_evaluator(self):
        self._session()

        sent = self._say("ทำไมต้องใช้ loop")

        self.assertEqual(len(self.evaluate_calls), 1)
        self.assertNotIn(EXPECTED_MESSAGE, sent)

    def test_a_real_answer_after_chatter_is_counted_normally(self):
        session = self._session()
        self._say("555")

        self._say("1. เริ่มต้น 2. แสดงค่า 3. จบ")

        self.assertEqual(len(self.evaluate_calls), 1)
        self.assertEqual(session["attempt"], 2)

    # ---- ขอบเขต phase ----
    def test_other_phases_are_not_intercepted(self):
        session = self._session(phase="MONITORING_QP")

        sent = self._say("555")

        self.assertEqual(self.qp_calls, ["555"])
        self.assertNotIn(EXPECTED_MESSAGE, sent)
        self.assertEqual(self.evaluate_calls, [])

    # ---- โจทย์ debug ----
    def test_debug_explanation_only_is_not_an_algorithm(self):
        session = self._session("P10")

        sent = self._say("อธิบาย: ผมแก้เครื่องหมายแล้ว")

        self.assertEqual(sent, [EXPECTED_MESSAGE])
        self.assertEqual(self.evaluate_calls, [])
        self.assertEqual(session["attempt"], 1)

    def test_debug_chatter_is_intercepted(self):
        self._session("P10")

        self.assertEqual(self._say("555"), [EXPECTED_MESSAGE])

    def test_debug_algorithm_with_explanation_reaches_the_evaluator(self):
        self._session("P10")
        problem = get_problem("P10")

        sent = self._say(problem["model_answer"] + "\nอธิบาย: เปลี่ยน < เป็น <=")

        self.assertEqual(len(self.evaluate_calls), 1)
        self.assertNotIn(EXPECTED_MESSAGE, sent)

    def test_debug_algorithm_without_numbers_reaches_the_evaluator(self):
        self._session("P10")

        self._say(
            "เริ่มต้น\nรับค่า weight\nถ้า weight <= 2 shipping = 40\n"
            "มิฉะนั้น shipping = 60\nแสดงค่า shipping\nจบ"
        )

        self.assertEqual(len(self.evaluate_calls), 1)


if __name__ == "__main__":
    unittest.main()
