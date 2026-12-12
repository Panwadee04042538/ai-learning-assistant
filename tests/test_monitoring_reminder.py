"""
ขั้น Monitoring:
- มีบรรทัดนำก่อนคำถามจาก QP
- ส่งอัลกอริทึมมาแทนคำตอบ ครั้งแรก: เตือน + ถามซ้ำ ไม่บันทึก ไม่ให้คำใบ้
  ไม่นับครั้งที่ส่ง ; ครั้งที่สอง: บันทึกเป็นคำตอบแล้วไปต่อตามปกติ
และ 🟢 ที่ไม่มีข้อความจุดแข็งแสดง "🟢 ถูกต้องแล้ว"

    python -m pytest tests/test_monitoring_reminder.py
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
from services.problem_service import get_problem  # noqa: E402

REMINDER = (
    "ตอนนี้ขอให้ตอบคำถามก่อนว่าตรวจแล้วเห็นอะไร (ยังไม่ต้องส่งอัลกอริทึมใหม่)"
)
LEAD = "ตอบสั้น ๆ ตามที่ตรวจเห็น (ยังไม่ต้องส่งอัลกอริทึมใหม่)"
ALGORITHM = "1. เริ่มต้น\n2. รับค่า pages\n3. แสดงผล cost\n4. จบ"
QUESTION = "คำถาม Monitoring จาก QP"
# อัลกอริทึม 7 บรรทัด ไม่มีเลขข้อ
SEVEN_LINES = (
    "เริ่มต้น\nรับค่า pages, price\nคำนวณ cost = pages × price\n"
    "ถ้า pages >= 20\n   cost = cost - 10\nแสดงค่า cost\nจบ"
)
NORMAL_ANSWERS_WITH_THE_WORDS = (
    "ตรวจตั้งแต่เริ่มต้นจนจบแล้ว คิดว่าครบ",
    "เริ่มต้นดีแล้ว แต่ยังไม่ได้แสดงผล",
)


class _Base(unittest.TestCase):

    USER_ID = 9951

    def setUp(self):
        main.pending_learning_sessions.clear()
        self.sent = []
        self.saved = []
        self.hints = []
        self.ai_calls = []
        self.evaluations = []
        self.log_updates = []
        self.completed = []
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
                return "mon#9951"

        class Ctx:
            author = Author()
            channel = Channel()

            async def send(self, text=None, **kwargs):
                return await self.channel.send(text)

        self.ctx = Ctx()
        result = {
            "success": True, "understanding_level": "PARTIAL",
            "feedback": "f", "strength": "s", "improvement": "i",
            "next_action": "HINT", "response_type": "ALGORITHM_ANSWER",
        }
        self.patches = [
            patch.object(main, "is_registered", lambda uid: True),
            patch.object(main, "get_student_id", lambda uid: "S-9951"),
            patch.object(
                main, "add_learning_log", lambda **kw: {"session_id": "m"}
            ),
            patch.object(
                main, "update_learning_log",
                lambda **kw: self.log_updates.append(kw)
            ),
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
            patch.object(
                main, "ask_ai",
                lambda prompt: self.ai_calls.append(prompt) or "ฟีดแบ็ก"
            ),
            patch.object(
                main, "evaluate_student_response",
                lambda *a, **k: self.evaluations.append(a) or dict(result)
            ),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in self.patches:
            patcher.stop()
        main.pending_learning_sessions.clear()

    def _post_algorithm_session(self, level="PARTIAL"):
        good = level == "GOOD"
        session = {
            "learning_goal": "LG02", "lg_id": "LG02",
            "question": "q", "algorithm_question": "โจทย์ทดสอบ",
            "question_id": "Q04", "hint_question_id": "Q07",
            "attempt": 1 if good else 2, "max_attempts": 2, "hint_level": 0,
            "attempt_history": [], "qp_responses": [],
            "active_qp": {
                "question_id": "Q07", "qp_id": "QP02",
                "phase": "Monitoring", "system_question": QUESTION,
            },
            "phase": "MONITORING_QP_POST_ALGORITHM",
            "pending_final_status": "COMPLETED" if good else None,
            "last_understanding_level": level,
            "main_question_count": 2, "session_id": "m",
        }
        main.pending_learning_sessions[self.USER_ID] = session

        return session

    def _say(self, text):
        self.sent.clear()
        message = type("M", (), {})()
        message.author = self.ctx.author
        message.channel = self.ctx.channel
        message.content = text
        asyncio.run(main.on_message(message))

        return list(self.sent)

    def _assert_only_reminded(self, session, before, sent, question):
        self.assertEqual(sent, [f"{REMINDER}\n\n{question}"])
        self.assertEqual(self.saved, [])
        self.assertEqual(self.hints, [])
        self.assertEqual(self.ai_calls, [])
        self.assertEqual(self.evaluations, [])
        self.assertEqual(self.log_updates, [])
        self.assertEqual(self.completed, [])

        for key in ("phase", "attempt", "hint_level", "qp_responses",
                    "attempt_history", "main_question_count"):
            self.assertEqual(session[key], before[key], key)


class FirstAlgorithmInMonitoringTest(_Base):

    def test_first_time_is_not_recorded_no_hint_no_attempt(self):
        for text in (
            ALGORITHM, SEVEN_LINES,
            "1. เริ่มต้น 2. รับค่า 3. จบ",
            "เริ่มต้น\nรับค่า pages\nแสดงผล cost",
        ):
            with self.subTest(text=text):
                session = self._post_algorithm_session()
                before = {
                    k: (list(v) if isinstance(v, list) else v)
                    for k, v in session.items()
                }

                sent = self._say(text)

                self._assert_only_reminded(session, before, sent, QUESTION)

    def test_second_time_is_recorded_and_continues_with_the_hint(self):
        session = self._post_algorithm_session()
        self._say(ALGORITHM)

        sent = self._say(ALGORITHM)

        self.assertNotIn(REMINDER, "\n".join(sent))
        self.assertEqual(
            [r["student_answer"] for r in self.saved], [ALGORITHM]
        )
        self.assertEqual(
            session["qp_responses"][-1]["student_answer"], ALGORITHM
        )
        self.assertEqual(len(self.hints), 1)
        self.assertTrue(sent[-1].startswith("คำใบ้: "))
        self.assertEqual(session["phase"], "ALGORITHM_ANSWER")
        self.assertEqual(session["attempt"], 2)
        self.assertEqual(self.evaluations, [])

    def test_second_time_after_green_goes_to_evaluation(self):
        session = self._post_algorithm_session("GOOD")
        self._say(ALGORITHM)

        self._say(ALGORITHM)

        self.assertEqual(len(self.saved), 1)
        self.assertEqual(self.hints, [])
        self.assertEqual(session["phase"], "EVALUATION_QP")

    def test_a_normal_answer_after_the_reminder_is_recorded(self):
        self._post_algorithm_session()
        self._say(ALGORITHM)

        self._say("เงื่อนไขยังไม่ครบ")

        self.assertEqual(
            [r["student_answer"] for r in self.saved], ["เงื่อนไขยังไม่ครบ"]
        )

    def test_answers_that_do_not_look_like_an_algorithm_are_recorded_at_once(
        self
    ):
        for text in (
            "ตรวจแล้ว คิดว่าครบ", "ขั้นเริ่มต้นถูกแล้ว", "ยังไม่ได้แสดงผล",
            "คิดว่าจบครบ", "ไม่รู้",
        ) + NORMAL_ANSWERS_WITH_THE_WORDS:
            with self.subTest(text=text):
                self.saved.clear()
                self._post_algorithm_session()

                self._say(text)

                self.assertEqual(
                    [r["student_answer"] for r in self.saved], [text]
                )

    def test_evaluation_phase_records_algorithm_text_at_once(self):
        session = self._post_algorithm_session()
        session["phase"] = "EVALUATION_QP"
        session["active_qp"] = dict(session["active_qp"], phase="Evaluation")

        sent = self._say(ALGORITHM)

        self.assertNotIn(REMINDER, "\n".join(sent))
        self.assertEqual(len(self.saved), 1)

    def test_debug_problem_first_monitoring_uses_the_same_rule(self):
        asyncio.run(main._start_problem_algorithm_session(
            self.ctx, get_problem("P12")
        ))
        session = main.pending_learning_sessions[self.USER_ID]
        question = session["active_qp"]["system_question"]

        sent = self._say(ALGORITHM)

        self.assertEqual(sent, [f"{REMINDER}\n\n{question}"])
        self.assertEqual(self.saved, [])
        self.assertEqual(session["phase"], "MONITORING_QP")

        sent = self._say(ALGORITHM)

        self.assertEqual(len(self.saved), 1)
        self.assertEqual(sent[0], main.DEBUG_MONITORING_RECORDED_MESSAGE)
        self.assertEqual(session["phase"], "ALGORITHM_ANSWER")


class AlgorithmRuleTest(unittest.TestCase):

    def check(self, text):
        return main.looks_like_algorithm_in_monitoring(text)

    def test_the_two_normal_sentences_are_answers(self):
        for text in NORMAL_ANSWERS_WITH_THE_WORDS:
            with self.subTest(text=text):
                self.assertFalse(self.check(text))

    def test_seven_lines_without_numbers_is_an_algorithm(self):
        self.assertEqual(len(SEVEN_LINES.split("\n")), 7)
        self.assertNotRegex(SEVEN_LINES, r"\d[.)]")
        self.assertTrue(self.check(SEVEN_LINES))

    def test_three_non_empty_lines_or_two_numbered_items(self):
        for text, expected in (
            ("เริ่มต้น\nรับค่า\nจบ", True),
            ("เริ่มต้น\n\nรับค่า\n\nจบ", True),
            ("เริ่มต้น\nจบ", False),
            ("เริ่มต้น\n\n\n   \nจบ", False),
            ("1. เริ่มต้น 2. จบ", True),
            ("1) เริ่มต้น 2) แสดงผล", True),
            ("1.เริ่มต้น2.จบ", True),
            ("๑. เริ่มต้น ๒. จบ", True),
            ("1. ตรวจตั้งแต่เริ่มต้นจนจบแล้ว", False),
            ("เริ่มต้นจนจบ ลองแทน 2.5 กับ 3.5 แล้วได้ผลตรง", False),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.check(text), expected)

    def test_the_words_are_still_required(self):
        for text in (
            "1. รับค่า 2. คำนวณ 3. จบ",
            "1. เริ่มต้น 2. รับค่า 3. คำนวณ",
            "1. เริ่ม 2. รับค่า 3. แสดงค่า 4. สิ้นสุด",
        ):
            with self.subTest(text=text):
                self.assertFalse(self.check(text))


class LeadLineTest(_Base):

    def test_lead_line_comes_right_before_the_qp_question_after_submitting(
        self
    ):
        session = self._post_algorithm_session()
        session["phase"] = "ALGORITHM_ANSWER"
        session["attempt"] = 1

        sent = self._say(ALGORITHM)

        question = session["active_qp"]["system_question"]
        self.assertEqual(session["phase"], "MONITORING_QP_POST_ALGORITHM")
        self.assertTrue(sent[-1].endswith(f"{LEAD}\n{question}"))

    def test_lead_line_is_shown_when_monitoring_is_the_first_step(self):
        asyncio.run(main._start_problem_algorithm_session(
            self.ctx, get_problem("P12")
        ))
        session = main.pending_learning_sessions[self.USER_ID]

        self.assertIn(
            f"{LEAD}\n{session['active_qp']['system_question']}",
            self.sent[-1],
        )

    def test_planning_has_no_lead_line(self):
        asyncio.run(main._start_problem_algorithm_session(
            self.ctx, get_problem("P04")
        ))

        self.assertNotIn(LEAD, self.sent[-1])


class GreenWithoutStrengthTest(unittest.TestCase):

    def test_never_a_lone_icon(self):
        for empty in ("", "-", None, "😊"):
            with self.subTest(empty=empty):
                self.assertEqual(
                    main.format_result_message("GOOD", empty, empty, empty),
                    "🟢 ถูกต้องแล้ว",
                )

    def test_improvement_stays_on_the_second_line(self):
        self.assertEqual(
            main.format_result_message("GOOD", "", "", "ดูชื่อตัวแปร"),
            "🟢 ถูกต้องแล้ว\nลองดูอีกครั้ง: ดูชื่อตัวแปร",
        )

    def test_other_levels_do_not_claim_it_is_correct(self):
        for level in ("PARTIAL", "NEEDS_IMPROVEMENT"):
            self.assertNotIn(
                "ถูกต้องแล้ว",
                main.format_result_message(level, "", "", ""),
            )


if __name__ == "__main__":
    unittest.main()
