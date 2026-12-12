"""
ครั้งแรกได้ 🟢 -> Monitoring ใช้คำถามแทนค่า ; 🟡/🔴 ใช้คำถาม QP เดิม ;
P10-P12 ไม่กระทบ ; ลำดับ P-M-E ครบ (mock AI ทั้งหมด)

    python -m pytest tests/test_green_monitoring.py
"""

import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ.setdefault("TYPHOON_API_KEY", "test")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("DISCORD_TOKEN", "test")

import main  # noqa: E402
import student_response_service as srs  # noqa: E402
from services.problem_service import get_problem  # noqa: E402
# import ทั้งโมดูล: ถ้า import คลาสมาตรง ๆ pytest จะรันเทสต์ของคลาสนั้นซ้ำ
from tests import test_hardcoded_values as _hardcoded  # noqa: E402

P01_TO_P09 = [f"P{number:02d}" for number in range(1, 10)]
DEBUG_IDS = ("P10", "P11", "P12")


class GreenMonitoringTest(unittest.TestCase):
    """ใช้ตัวช่วยจำลอง flow จริงของ SubstituteQuestionFlowTest"""

    USER_ID = _hardcoded.SubstituteQuestionFlowTest.USER_ID
    setUp = _hardcoded.SubstituteQuestionFlowTest.setUp
    tearDown = _hardcoded.SubstituteQuestionFlowTest.tearDown
    _say = _hardcoded.SubstituteQuestionFlowTest._say
    _submit_first = _hardcoded.SubstituteQuestionFlowTest._submit_first

    def first(self, level, problem_id="P04", flag=False):
        main.pending_learning_sessions.clear()
        self.level, self.flag = level, flag
        shown = self._submit_first(problem_id)

        return shown, main.pending_learning_sessions[self.USER_ID]

    def qp_text(self, session):
        return main.get_session_qp(session["lg_id"], "Monitoring")[
            "system_question"
        ]

    def test_green_gets_the_substitution_question_for_p01_to_p09(self):
        for problem_id in P01_TO_P09:
            with self.subTest(problem=problem_id):
                shown, session = self.first("GOOD", problem_id)
                expected = (
                    "ถ้าข้อมูลเปลี่ยนเป็น "
                    f"{get_problem(problem_id)['alt_values']} "
                    "อัลกอริทึมของเธอจะแสดงผลเท่าไร"
                )

                self.assertEqual(
                    session["phase"], "MONITORING_QP_POST_ALGORITHM"
                )
                self.assertIn(
                    f"{main.MONITORING_LEAD_LINE}\n{expected}", shown
                )
                self.assertEqual(
                    session["active_qp"]["system_question"], expected
                )
                self.assertEqual(session["active_qp"]["question_id"], "Q07")
                self.assertNotIn("ครอบคลุมสิ่งที่โจทย์ต้องการ", shown)

    def test_yellow_and_red_keep_the_qp_question(self):
        for level in ("PARTIAL", "NEEDS_IMPROVEMENT"):
            with self.subTest(level=level):
                shown, session = self.first(level)

                self.assertIn(self.qp_text(session), shown)
                self.assertNotIn("ถ้าข้อมูลเปลี่ยนเป็น", shown)
                self.assertFalse(session["substitute_monitoring"])

    def test_green_still_goes_through_monitoring_then_evaluation(self):
        self.first("GOOD")

        shown = self._say("น่าจะแสดง 95 บาท")
        session = main.pending_learning_sessions[self.USER_ID]

        self.assertEqual(self.ai, [])
        self.assertIn(main.DEBUG_MONITORING_RECORDED_MESSAGE, shown)
        self.assertNotIn("คำใบ้", shown)
        self.assertIn("สะท้อนก่อนจบ", shown)
        self.assertEqual(session["phase"], "EVALUATION_QP")

        self._say("ได้ เพราะแทนค่าอื่นได้")

        self.assertIsNone(main.pending_learning_sessions.get(self.USER_ID))
        self.assertEqual(
            [r["phase"] for r in self.saved], ["Monitoring", "Evaluation"]
        )
        self.assertIn("ถ้าข้อมูลเปลี่ยนเป็น", self.saved[0]["system_question"])

    def test_p10_to_p12_are_not_affected(self):
        for problem_id in DEBUG_IDS:
            with self.subTest(problem=problem_id):
                main.pending_learning_sessions.clear()
                main.active_problem_context[self.USER_ID] = get_problem(
                    problem_id
                )
                self.level, self.flag = "GOOD", False
                self.saved.clear()
                import asyncio

                self.sent.clear()
                asyncio.run(main.start_algorithm_flow(self.ctx, None))
                started = "\n".join(self.sent)
                session = main.pending_learning_sessions[self.USER_ID]

                self.assertEqual(session["phase"], "MONITORING_QP")
                self.assertIn(main.DEBUG_MONITORING_QUESTION, started)
                self.assertNotIn("ถ้าข้อมูลเปลี่ยนเป็น", started)

                self._say("น่าจะตรงเงื่อนไข")
                shown = self._say("1. เริ่มต้น 2. แสดงค่า 3. จบ")

                self.assertNotIn("ถ้าข้อมูลเปลี่ยนเป็น", shown)
                self.assertNotEqual(
                    session["phase"], "MONITORING_QP_POST_ALGORITHM"
                )


class SubstitutionValuesTest(unittest.TestCase):
    """ค่าตัวอย่างต้องไม่ชนกับตัวตรวจตัวเลข"""

    def test_values_are_not_the_thresholds_of_the_problem(self):
        for problem_id in P01_TO_P09:
            with self.subTest(problem=problem_id):
                problem = get_problem(problem_id)
                numbers = {
                    int(n) for n in re.findall(
                        r"(?<![-\d])\d+", problem["alt_values"]
                    )
                } - {1}
                own = {
                    int(n) for n in re.findall(
                        r"(?<![-\d])\d+", problem["situation"]
                    )
                }

                self.assertEqual(numbers & own, set())
                condition = main._numeric_condition_for(problem, problem_id)

                if condition:
                    self.assertNotIn(condition["number"], numbers)

    def test_a_correct_algorithm_fed_these_words_is_never_flagged(self):
        for problem_id in P01_TO_P09:
            with self.subTest(problem=problem_id):
                problem = get_problem(problem_id)

                self.assertEqual(srs.hardcoded_value_reasons(
                    problem["model_answer"], problem["input"],
                    problem["situation"]
                ), [])

    def test_the_question_has_no_boundary_wording_or_formula(self):
        for problem_id in P01_TO_P09:
            with self.subTest(problem=problem_id):
                question = main.build_substitute_question({
                    "alt_values": get_problem(problem_id)["alt_values"],
                    "expected_output": get_problem(problem_id)["output"],
                })

                self.assertIsNone(
                    srs._MONITORING_BOUNDARY_PATTERN.search(question)
                )
                for forbidden in ("×", "=", "สูตร", "ผิด", "ส่วนลด"):
                    self.assertNotIn(forbidden, question)


if __name__ == "__main__":
    unittest.main()
