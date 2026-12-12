"""
- ขั้น Evaluation ไม่มีทางย้อนกลับไปส่งอัลกอริทึมอีก (ส่งได้สูงสุด 2 ครั้ง)
- ขั้น Monitoring/Evaluation บันทึกทุกคำตอบ รวมถึงคำตอบที่มีคำว่า "ไม่รู้"
- การขอคำใบ้ด้วย "ไม่รู้" ใช้เฉพาะขั้นส่งอัลกอริทึม

    python -m pytest tests/test_answers_always_recorded.py
"""

import asyncio
import os
import sys
import unittest
from unittest.mock import AsyncMock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ.setdefault("TYPHOON_API_KEY", "test")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("DISCORD_TOKEN", "test")

import main  # noqa: E402

TRIGGER_TEXTS = (
    "ไม่รู้", "ไม่รู้ว่าถูกไหม", "ยังไม่รู้", "คิดไม่ออก", "ไม่เข้าใจ",
    "ช่วยหน่อย", "ขอเฉลย", "พอแล้ว", "เลิก",
)
REVISE_TEXTS = ("ขอแก้ไข", "ย้อนกลับ", "แก้คำตอบ")
ANSWER_PHASES = (
    "MONITORING_QP", "MONITORING_QP_POST_ALGORITHM", "EVALUATION_QP",
)


class _Base(unittest.TestCase):

    USER_ID = 9921

    def setUp(self):
        main.pending_learning_sessions.clear()
        self.sent = []
        self.saved = []
        self.hints = []
        self.completed = []
        self.evaluations = []
        test = self

        class Sent:
            async def delete(self):
                pass

        class Channel:
            async def send(self, text=None, **kwargs):
                test.sent.append(text or "")
                return Sent()

        class Author:
            id = test.USER_ID
            bot = False

            def __str__(self):
                return "rec#9921"

        self.channel = Channel()
        self.author = Author()

        def fake_evaluate(*args, **kwargs):
            self.evaluations.append(args)
            return {
                "success": True, "understanding_level": "PARTIAL",
                "feedback": "ฟีดแบ็ก", "strength": "-", "improvement": "-",
                "next_action": "HINT", "response_type": "ALGORITHM_ANSWER",
            }

        self.patches = [
            patch.object(main, "is_registered", lambda uid: True),
            patch.object(main, "update_learning_log", lambda **kw: None),
            patch.object(
                main, "add_hint_usage", lambda **kw: self.hints.append(kw)
            ),
            patch.object(
                main, "add_metacognitive_response",
                lambda **kw: self.saved.append(kw)
            ),
            patch.object(
                main, "complete_learning_session",
                lambda **kw: self.completed.append(kw)
            ),
            patch.object(main, "ask_ai", lambda prompt: "สะท้อนสั้น ๆ"),
            patch.object(main, "evaluate_student_response", fake_evaluate),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in self.patches:
            patcher.stop()
        main.pending_learning_sessions.clear()

    def _make(self, phase, **extra):
        session = {
            "learning_goal": "LG02", "question": "โจทย์ทดสอบ",
            "algorithm_question": "โจทย์ทดสอบ", "lg_id": "LG02",
            "question_id": "Q04", "hint_question_id": "Q07",
            "attempt": 2, "max_attempts": 2, "hint_level": 0,
            "attempt_history": [], "qp_responses": [],
            "active_qp": {
                "question_id": "Q07", "qp_id": "QP02", "phase": "Monitoring",
                "system_question": "คำถามทดสอบ",
            },
            "phase": phase, "main_question_count": 1, "session_id": "rec",
        }
        session.update(extra)
        main.pending_learning_sessions[self.USER_ID] = session
        self.sent.clear()
        self.saved.clear()
        self.hints.clear()

        return session

    def _say(self, text):
        message = type("M", (), {})()
        message.author = self.author
        message.channel = self.channel
        message.content = text
        asyncio.run(main.on_message(message))

        return "\n".join(self.sent)


class RevisionWordsInMonitoringTest(_Base):
    """คำย้อนกลับในขั้น Monitoring ต้องมีผลเหมือนคำตอบธรรมดาทุกอย่าง
    ไม่เปิดทางย้อนกลับพิเศษ"""

    def outcome(self, phase, text, final_status):
        session = self._make(phase, pending_final_status=final_status)
        self.completed.clear()
        self.evaluations.clear()
        shown = self._say(text)

        return {
            "phase": session["phase"],
            "attempt": session["attempt"],
            "attempt_history": list(session["attempt_history"]),
            "main_question_count": session["main_question_count"],
            "has_returned": session.get("has_returned"),
            "session_open": self.USER_ID in main.pending_learning_sessions,
            "saved_phases": [r["phase"] for r in self.saved],
            "hints": len(self.hints),
            "completed": len(self.completed),
            "evaluations": len(self.evaluations),
            "shown": shown,
        }

    def test_same_result_as_an_ordinary_answer(self):
        for phase in ("MONITORING_QP", "MONITORING_QP_POST_ALGORITHM"):
            for final_status in (None, "MAX_ATTEMPTS_REACHED"):
                ordinary = self.outcome(phase, "ตรวจแล้วครบ", final_status)

                for text in REVISE_TEXTS:
                    with self.subTest(
                        phase=phase, final_status=final_status, text=text
                    ):
                        result = self.outcome(phase, text, final_status)

                        self.assertEqual(result, ordinary)
                        self.assertEqual(result["evaluations"], 0)
                        self.assertIsNone(result["has_returned"])
                        self.assertNotIn("กลับไปแก้", result["shown"])


class MonitoringAndEvaluationRecordEverythingTest(_Base):

    def test_every_trigger_word_is_recorded_as_the_answer(self):
        for phase in ANSWER_PHASES:
            for text in TRIGGER_TEXTS + REVISE_TEXTS:
                with self.subTest(phase=phase, text=text):
                    session = self._make(phase, pending_final_status=None)

                    shown = self._say(text)

                    self.assertEqual(
                        [r["student_answer"] for r in self.saved], [text]
                    )
                    self.assertEqual(
                        session["qp_responses"][-1]["student_answer"], text
                    )
                    self.assertNotIn("ลองอ่านคำถามเดิม", shown)
                    self.assertNotIn("เฉลยให้ไม่ได้", shown)
                    self.assertNotIn("ยืนยันการจบบทเรียน", shown)
                    self.assertFalse(session.get("awaiting_quit_confirmation"))
                    # คำใบ้ที่เห็นได้หลัง Monitoring มาจากลำดับปกติเท่านั้น
                    expected_hints = (
                        1 if phase == "MONITORING_QP_POST_ALGORITHM" else 0
                    )
                    self.assertEqual(len(self.hints), expected_hints)

    def test_dont_know_in_post_monitoring_shows_exactly_one_hint(self):
        self._make("MONITORING_QP_POST_ALGORITHM", pending_final_status=None)

        shown = self._say("ไม่รู้")

        self.assertEqual(shown.count("คำใบ้:"), 1)
        self.assertEqual(
            main.pending_learning_sessions[self.USER_ID]["phase"],
            "ALGORITHM_ANSWER",
        )


class NoWayBackFromEvaluationTest(_Base):

    def test_revise_words_never_reopen_algorithm_submission(self):
        for text in REVISE_TEXTS:
            with self.subTest(text=text):
                self._make(
                    "EVALUATION_QP",
                    pending_final_status="MAX_ATTEMPTS_REACHED",
                )

                shown = self._say(text)

                self.assertNotIn("กลับไปแก้", shown)
                self.assertIsNone(
                    main.pending_learning_sessions.get(self.USER_ID)
                )
                # session จบแล้ว ข้อความอัลกอริทึมที่ตามมาไม่ถูกประเมิน
                with patch.object(
                    main.bot, "process_commands", new=AsyncMock()
                ):
                    self._say("1. เริ่มต้น 2. แสดงค่า 3. จบ")

                self.assertEqual(self.evaluations, [])

    def test_the_revise_functions_are_gone(self):
        self.assertFalse(hasattr(main, "handle_revise_request"))
        self.assertFalse(hasattr(main, "detect_revise_trigger"))


class HintRequestOnlyWhileSubmittingTest(_Base):

    def test_dont_know_in_planning_is_the_planning_answer(self):
        for text in ("ไม่รู้", "ยังคิดไม่ออก", "ช่วยหน่อย"):
            with self.subTest(text=text):
                session = self._make("PLANNING_QP", hint_question_id=None)

                self._say(text)

                self.assertEqual(
                    [r["student_answer"] for r in self.saved], [text]
                )
                self.assertEqual(self.hints, [])
                self.assertEqual(session["hint_level"], 0)
                self.assertEqual(session["phase"], "ALGORITHM_ANSWER")

    def test_dont_know_while_submitting_still_gives_one_hint(self):
        session = self._make("ALGORITHM_ANSWER", attempt=1)

        shown = self._say("ไม่รู้")

        self.assertIn("คำใบ้:", shown)
        self.assertEqual(len(self.hints), 1)
        self.assertEqual(self.saved, [])
        self.assertEqual(session["attempt"], 1)
        self.assertEqual(self.evaluations, [])
        self.assertIn("ลองอ่านคำถามเดิม", self._say("ไม่รู้"))
        self.assertEqual(len(self.hints), 1)

    def test_other_triggers_still_work_while_planning_or_submitting(self):
        for phase in ("PLANNING_QP", "ALGORITHM_ANSWER"):
            with self.subTest(phase=phase):
                self.assertEqual(
                    main.help_category_for_phase("ขอเฉลย", phase),
                    "ANSWER_REQUEST",
                )
                self.assertEqual(
                    main.help_category_for_phase("พอแล้ว", phase),
                    "QUIT_REQUEST",
                )


if __name__ == "__main__":
    unittest.main()
