"""
ทดสอบลำดับ Phase ใหม่ใน handle_qp_response (main.py):

เดิม: PLANNING_QP ตอบแล้ว -> Monitoring QP ทันที -> ค่อยส่ง Algorithm
ใหม่: PLANNING_QP ตอบแล้ว -> ส่ง Algorithm ทันที -> ประเมิน Algorithm
      -> Monitoring หลังส่งครั้งแรกทุกระดับ -> (คำใบ้, ครั้งที่ 2) -> Evaluation QP

เทสต์นี้เน้นกรณีที่ tests/test_practice_flow.py และ
tests/test_session_pacing.py ยังไม่ครอบคลุม:

1. ถาม Monitoring หลังส่งครั้งแรกเท่านั้น และครั้งที่ 2 ไป Evaluation ทันที
2. LG ที่ไม่มีขั้น Planning (เช่น LG05) ตอบ Monitoring ไปแล้วตอนเริ่ม
   session (ก่อนส่ง Algorithm) ต้องไม่ถูกถาม Monitoring ซ้ำอีกรอบหลัง
   ประเมิน Algorithm

วิธีรัน (จากโฟลเดอร์หลักของโปรเจกต์):
    python -m unittest tests.test_monitoring_after_algorithm -v
"""

import asyncio
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ.setdefault("TYPHOON_API_KEY", "test")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("DISCORD_TOKEN", "test")

import logger  # noqa: E402
import main    # noqa: E402
import services.registry_service as registry_service  # noqa: E402


class FakeMessage:
    def __init__(self, author, channel, content=""):
        self.author = author
        self.channel = channel
        self.content = content

    async def delete(self):
        pass


class FakeChannel:
    def __init__(self):
        self.sent = []

    async def send(self, text=None, **kwargs):
        self.sent.append(text or "")
        return FakeMessage(None, self, text)


class FakeAuthor:
    def __init__(self, user_id):
        self.id = user_id
        self.bot = False

    def __str__(self):
        return f"tester#{self.id}"


class FakeCtx:
    def __init__(self, channel, author):
        self.channel = channel
        self.author = author

    async def send(self, text=None, **kwargs):
        return await self.channel.send(text, **kwargs)


class BaseSessionTest(unittest.TestCase):

    NEXT_ID = 9501

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        main.pending_learning_sessions.clear()
        main.active_problem_context.clear()

        self.channel = FakeChannel()
        self.author = FakeAuthor(BaseSessionTest.NEXT_ID)
        BaseSessionTest.NEXT_ID += 1
        self.ctx = FakeCtx(self.channel, self.author)
        registry_service.register_student(self.author.id, "S-9501")

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _answer(self, text):
        msg = FakeMessage(self.author, self.channel, text)
        asyncio.run(main.on_message(msg))

    def _session(self):
        return main.pending_learning_sessions.get(self.author.id)


class MonitoringAfterFirstSubmissionTest(BaseSessionTest):
    """ส่งครั้งที่ 1 (ทุกระดับ) -> Monitoring -> (คำใบ้, ครั้งที่ 2) -> Evaluation"""

    def _make_algorithm_answer_session(self):
        """จำลอง session ที่ตอบ Planning ไปแล้ว (main_question_count=1)
        กำลังรอคำตอบ Algorithm ครั้งแรก ยังไม่เคยถาม Monitoring"""
        main.pending_learning_sessions[self.author.id] = {
            "learning_goal": "LG02",
            "question": "โจทย์ทดสอบ",
            "algorithm_question": "โจทย์ทดสอบ",
            "ku_id": "KU01",
            "lg_id": "LG02",
            "question_id": "Q04",
            "qp_id": "QP02",
            "hint_question_id": "Q07",
            "attempt": 1,
            "max_attempts": 2,
            "hint_level": 0,
            "attempt_history": [],
            "qp_responses": [
                {"question_id": "Q04", "qp_id": "QP02", "phase": "PLANNING_QP"},
            ],
            "active_qp": None,
            "phase": "ALGORITHM_ANSWER",
            "main_question_count": 1,
            "reflection_shown": False,
            "expected_evidence": "",
            "session_id": "test-max-attempts-session",
        }
        logger.add_learning_log(
            user_id=self.author.id, username=str(self.author), user_question="q"
        )
        logs = logger.load_logs()
        logs[0]["session_id"] = "test-max-attempts-session"
        logger.save_logs(logs)

    def _submit(self, level, number=1):
        result = {
            "success": True, "understanding_level": level,
            "feedback": f"ฟีดแบ็ก {level}", "strength": "-",
            "improvement": "-", "next_action": "HINT",
            "response_type": "ALGORITHM_ANSWER",
        }
        self.channel.sent.clear()

        with patch.object(main, "evaluate_student_response",
                          lambda *a, **k: dict(result)):
            self._answer(f"1. เริ่มต้น 2. แสดงค่า 3. จบ ครั้งที่ {number}")

        return "\n".join(self.channel.sent)

    def _reply(self, text):
        self.channel.sent.clear()

        with patch.object(main, "ask_ai", lambda prompt: "สะท้อนสั้น ๆ"):
            self._answer(text)

        return "\n".join(self.channel.sent)

    def test_first_partial_or_red_asks_monitoring_then_gives_the_hint(self):
        for level in ("PARTIAL", "NEEDS_IMPROVEMENT"):
            with self.subTest(level=level):
                self._make_algorithm_answer_session()

                shown = self._submit(level)
                self.assertIn("ส่วนที่ควรดูอีกครั้ง: ฟีดแบ็ก", shown)
                self.assertIn("ลองตรวจสอบอัลกอริทึม", shown)
                self.assertNotIn("คำใบ้", shown)
                self.assertNotIn("ลองทบทวนเพิ่มเติม", shown)
                self.assertEqual(
                    self._session()["phase"], "MONITORING_QP_POST_ALGORITHM"
                )

                shown = self._reply("ตรวจสอบแล้ว")
                self.assertEqual(shown.count("คำใบ้:"), 1)
                self.assertNotIn("ระดับที่", shown)
                self.assertNotIn("สะท้อนก่อนจบ", shown)
                self.assertEqual(self._session()["phase"], "ALGORITHM_ANSWER")
                self.assertEqual(self._session()["hint_level"], 1)
                self.assertEqual(self._session()["attempt"], 2)

    def test_second_non_good_goes_to_evaluation_without_hint_or_monitoring(self):
        for level in ("PARTIAL", "NEEDS_IMPROVEMENT"):
            with self.subTest(level=level):
                self._make_algorithm_answer_session()
                self._submit(level, 1)
                self._reply("ตรวจสอบแล้ว")

                shown = self._submit(level, 2)

                self.assertNotIn("คำใบ้", shown)
                self.assertNotIn("ลองตรวจสอบอัลกอริทึม", shown)
                self.assertIn("สะท้อนก่อนจบ", shown)
                s = self._session()
                self.assertEqual(s["phase"], "EVALUATION_QP")
                self.assertEqual(
                    s["pending_final_status"], "MAX_ATTEMPTS_REACHED"
                )

                self._reply("แก้ปัญหาได้บางส่วน")
                self.assertIsNone(self._session())
                self.assertEqual(
                    logger.load_logs()[0]["final_status"],
                    "MAX_ATTEMPTS_REACHED",
                )

    def test_first_good_asks_monitoring_then_evaluation(self):
        self._make_algorithm_answer_session()

        shown = self._submit("GOOD")
        self.assertEqual(
            self._session()["phase"], "MONITORING_QP_POST_ALGORITHM"
        )
        self.assertNotIn("สะท้อนก่อนจบ", shown)

        shown = self._reply("ตรวจสอบแล้ว")
        self.assertNotIn("คำใบ้", shown)
        self.assertIn("สะท้อนก่อนจบ", shown)
        self.assertEqual(self._session()["phase"], "EVALUATION_QP")

        self._reply("ได้แล้ว เพราะทดสอบแล้ว")
        self.assertIsNone(self._session())
        log = logger.load_logs()[0]
        self.assertEqual(log["final_status"], "COMPLETED")
        self.assertEqual(
            [r["phase"] for r in log["metacognitive_responses"]],
            ["Monitoring", "Evaluation"],
        )

    def test_second_good_goes_to_evaluation_and_completes(self):
        self._make_algorithm_answer_session()
        self._submit("PARTIAL", 1)
        self._reply("ตรวจสอบแล้ว")

        shown = self._submit("GOOD", 2)

        self.assertNotIn("ลองตรวจสอบอัลกอริทึม", shown)
        self.assertEqual(self._session()["phase"], "EVALUATION_QP")
        self._reply("ได้แล้ว เพราะทดสอบแล้ว")
        self.assertEqual(logger.load_logs()[0]["final_status"], "COMPLETED")


class NoPlanningLgDoesNotAskMonitoringTwiceTest(BaseSessionTest):
    """LG05/LG07 ตอบ Monitoring ไปแล้วก่อนส่ง Algorithm ต้องไม่ถูกถามซ้ำ"""

    def test_lg05_good_after_initial_monitoring_skips_straight_to_evaluation(self):
        main.active_problem_context[self.author.id] = {
            "id": "P-LG05", "lg": ["LG05"], "situation": "สถานการณ์ทดสอบ",
        }
        asyncio.run(main.start_algorithm_flow(self.ctx, None))

        s = self._session()
        self.assertEqual(s["lg_id"], "LG05")
        self.assertEqual(s["phase"], "MONITORING_QP")

        # ตอบ Monitoring ข้อแรก (ก่อนส่ง Algorithm) -> ไปเขียน Algorithm
        self._answer("ตรวจสอบทีละขั้นตอนก่อนสรุปผล")
        s = self._session()
        self.assertEqual(s["phase"], "ALGORITHM_ANSWER")

        good_result = {
            "success": True, "understanding_level": "GOOD",
            "feedback": "ถูกต้อง", "strength": "ครบถ้วน",
            "improvement": "-", "next_action": "COMPLETE",
            "response_type": "ALGORITHM_ANSWER",
        }
        with patch.object(main, "evaluate_student_response",
                           lambda *a, **k: good_result):
            self._answer("1. รับค่า 2. ตรวจสอบ 3. แสดงผล")

        s = self._session()
        self.assertEqual(
            s["phase"], "EVALUATION_QP",
            "Monitoring ตอบไปแล้วตอนเริ่ม session จึงไม่ควรถูกถามซ้ำ "
            "หลังประเมิน Algorithm อีกรอบ",
        )

        metacog_phases = [r["phase"] for r in s["qp_responses"]]
        self.assertEqual(
            metacog_phases.count("MONITORING_QP")
            + metacog_phases.count("MONITORING_QP_POST_ALGORITHM"),
            1,
            "ต้องมี Monitoring แค่ครั้งเดียวตลอด session",
        )


if __name__ == "__main__":
    unittest.main()
