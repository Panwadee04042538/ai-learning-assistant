"""
ข้อความตรวจหลังส่ง: ชี้ส่วนที่ควรตรวจ ไม่บอกค่าที่ถูก ; คำใบ้: บอกวิธีตรวจ
ตามชนิดโจทย์ (AI จำลองทั้งหมด)

    python -m pytest tests/test_hint_levels.py
"""

import asyncio
import json
import os
import re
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

P01_WRONG = (
    "1. เริ่มต้น\n2. กำหนด สมุด = 2\n3. กำหนด ปากกา = 1\n4. กำหนด แฟ้ม = 3\n"
    "5. รับค่าจำนวนชุด\n6. คำนวณ รวมสมุด = จำนวนชุด × สมุด\n"
    "7. คำนวณ รวมปากกา = จำนวนชุด × ปากกา\n"
    "8. คำนวณ รวมแฟ้ม = จำนวนชุด × แฟ้ม\n"
    "9. แสดงผล รวมสมุด, รวมปากกา, รวมแฟ้ม\n10. จบ"
)
# ขาดเริ่มต้น: ตัวตรวจตัวคูณไม่ทำงาน ข้อความ AI จะแสดงตรง ๆ
P01_NO_START = "\n".join(P01_WRONG.split("\n")[1:])
P04_WRONG = (
    "1. เริ่มต้น\n2. รับค่า pages, price\n3. คำนวณ cost = pages × price\n"
    "4. ถ้า pages > 20\n      cost = cost - 10\n5. แสดงค่า cost\n6. จบ"
)
P07_WRONG = (
    "1. เริ่มต้น\n2. total = 0, count = 0\n3. รับค่า n\n"
    "4. ทำซ้ำขณะ n ≠ -1\n   4.1 total = total + n\n"
    "   4.2 count = count + 1\n5. แสดง total, count\n6. จบ"
)

LEAKS = {
    "P01": (
        "แต่โจทย์ระบุว่าแต่ละชุดมีสมุด 1 เล่ม",
        "สมุดควรเป็นหนึ่งเล่มต่อชุด",
        "ปากกาต้องใช้ 2 ด้าม",
        "ลองใช้ total_notebook = sets × สมุดต่อชุด",
    ),
    "P04": (
        "ควรใช้ ≥ แทน >", "ส่วนลดเริ่มตั้งแต่ 20 หน้าขึ้นไป",
        "เงื่อนไขต้องเป็น pages >= 20", "ค่าที่ถูกต้องคือลด 10 บาท",
    ),
    "P07": (
        "ในการทำซ้ำต้องรับค่าใหม่อีกครั้ง", "ลืมรับข้อมูลถัดไปก่อนวนรอบ",
        "ต้องหยุดเมื่อเจอ -1",
    ),
}
SAFE = "ค่าที่กำหนดไว้ในบรรทัด 2–4 ลองเทียบกับโจทย์อีกครั้ง"


def evaluate(problem_id, answer, level="PARTIAL", **payload):
    problem = get_problem(problem_id)
    body = {
        "response_type": "ALGORITHM_ANSWER", "understanding_level": level,
        "feedback": "มีการรับค่า", "strength": "มีการเริ่มต้น",
        "improvement": SAFE, "progress": "", "next_action": "HINT",
    }
    body.update(payload)
    prompts = []

    def llm(prompt):
        prompts.append(prompt)

        return json.dumps(body, ensure_ascii=False)

    condition = main._numeric_condition_for(problem, problem_id)
    result = srs.evaluate_student_response(
        "LG02", problem["situation"], answer, llm, [], None,
        problem["situation"], problem["output"], problem["model_answer"],
        **({"numeric_condition": condition} if condition else {}),
        situation=problem["situation"], input_spec=problem["input"],
        verify_facts=True, problem_id=problem_id,
    )
    shown = main.format_result_message(
        result.get("understanding_level"), result.get("feedback"),
        result.get("strength"), result.get("improvement"),
        auto_green=bool(result.get("auto_green")),
    )

    return result, shown, prompts[0]


class NoAnswerInTheCardTest(unittest.TestCase):

    def check(self, problem_id, answer):
        for leak in LEAKS[problem_id]:
            for level in ("PARTIAL", "NEEDS_IMPROVEMENT"):
                with self.subTest(
                    problem=problem_id, leak=leak, level=level
                ):
                    result, shown, _ = evaluate(
                        problem_id, answer, level,
                        feedback=f"มีการรับค่า\n{leak}",
                        strength=leak, improvement=leak,
                    )

                    self.assertNotIn(leak, shown)
                    self.assertIn("ส่วนที่ควรดูอีกครั้ง", shown)
                    self.assertTrue(result["improvement"].strip())

    def test_p01_three_wrong_values(self):
        self.check("P01", P01_WRONG)

    def test_p01_when_the_multiplier_check_does_not_run(self):
        self.check("P01", P01_NO_START)

    def test_p04_wrong_comparison(self):
        self.check("P04", P04_WRONG)

    def test_p07_missing_reread(self):
        self.check("P07", P07_WRONG)

    def test_text_that_only_points_at_a_part_is_kept(self):
        result, shown, _ = evaluate("P01", P01_NO_START)

        self.assertIn("บรรทัด 2–4", result["improvement"])
        self.assertNotIn("answer_leak_filtered", result)

    def test_green_results_are_not_filtered(self):
        sentence = "คำนวณตามเกณฑ์ 20 หน้าได้ถูกต้อง"
        result, _, _ = evaluate(
            "P04", P04_WRONG.replace("> 20", "≥ 20"), "GOOD",
            feedback=sentence, strength=sentence, improvement="",
        )

        if result["understanding_level"] == "GOOD":
            self.assertNotIn("answer_leak_filtered", result)

    def test_the_students_own_words_are_not_treated_as_secrets(self):
        written = "ลองตรวจว่าตัวแปร total ถูกใช้ครบในทุกขั้น"

        self.assertFalse(srs.reveals_answer(
            written, P07_WRONG, get_problem("P07")["model_answer"],
            get_problem("P07")["situation"],
        ))

    def test_removed_text_is_logged(self):
        evaluate("P01", P01_NO_START, improvement=LEAKS["P01"][0])

        with open(srs.DEBUG_EVAL_LOG_PATH, encoding="utf-8") as file:
            events = [
                row for row in map(json.loads, file)
                if row.get("event") == "answer_leak_filtered"
            ]

        self.assertIn(LEAKS["P01"][0], events[-1]["removed"])

    def test_the_prompt_forbids_revealing(self):
        _, _, prompt = evaluate("P01", P01_WRONG)

        self.assertIn("ห้ามเฉลยค่าที่ถูกต้อง", prompt)
        self.assertIn(
            "แต่โจทย์ระบุว่าแต่ละชุดมีสมุด 1 เล่ม", prompt
        )


class NoAnswerInTheReflectionTest(unittest.TestCase):
    """ข้อความที่ AI สะท้อนคำตอบผู้เรียน ผ่าน handle_qp_response จริง"""

    def reflect(self, phase, reply, problem_id="P01", level="PARTIAL",
                answer="ตรวจแล้ว"):
        problem = get_problem(problem_id)
        sent, saved = [], []

        class Sent:
            async def delete(self):
                pass

        class Channel:
            async def send(self, text=None, **kwargs):
                sent.append(text or "")
                return Sent()

        message = type("M", (), {})()
        message.author = type("A", (), {"id": 9931, "bot": False})()
        message.channel = Channel()
        message.content = answer
        session = {
            "learning_goal": "LG02", "lg_id": "LG02", "phase": phase,
            "problem_id": problem_id, "model_answer": problem["model_answer"],
            "algorithm_question": problem["situation"],
            "practice_prompt": problem["situation"],
            "question": problem["situation"], "attempt": 2,
            "max_attempts": 2, "qp_responses": [], "session_id": "r",
            "attempt_history": [{"student_answer": P01_WRONG}],
            "last_understanding_level": level,
            "active_qp": {
                "phase": "Monitoring", "question_id": "Q07",
                "system_question": "q",
            },
        }

        if phase == "PLANNING_QP":
            if level != "GOOD":                 # ขั้นนี้ปกติยังไม่มีระดับ
                session.pop("last_understanding_level")
            session["attempt_history"] = []
            session["active_qp"]["phase"] = "Planning"

        main.pending_learning_sessions[9931] = session

        with patch.object(main, "ask_ai", lambda prompt: reply), \
                patch.object(main, "add_metacognitive_response",
                             lambda **kw: saved.append(kw)), \
                patch.object(main, "add_hint_usage", lambda **kw: None), \
                patch.object(main, "complete_learning_session",
                             lambda **kw: None):
            asyncio.run(main.handle_qp_response(message, session))

        main.pending_learning_sessions.clear()

        return "\n".join(sent), saved[-1]["feedback"]

    def test_leaks_are_removed_in_planning_and_monitoring(self):
        for phase in ("PLANNING_QP", "MONITORING_QP_POST_ALGORITHM"):
            for leak in LEAKS["P01"]:
                with self.subTest(phase=phase, leak=leak):
                    shown, stored = self.reflect(
                        phase, f"คุณตรวจดูแล้ว\n{leak}"
                    )

                    self.assertNotIn(leak, shown)
                    self.assertNotIn(leak, stored)

    def test_nothing_left_uses_an_existing_neutral_sentence(self):
        shown, stored = self.reflect(
            "MONITORING_QP_POST_ALGORITHM", LEAKS["P01"][0]
        )

        self.assertEqual(stored, main.MONITORING_NEUTRAL_SENTENCE)
        self.assertIn(main.MONITORING_NEUTRAL_SENTENCE, shown)

    def test_safe_text_is_unchanged(self):
        text = "คุณตรวจขั้นคำนวณแล้ว"

        self.assertEqual(self.reflect("PLANNING_QP", text)[1], text)

    def test_green_students_are_not_filtered(self):
        text = "คุณบอกว่าแต่ละชุดมีสมุด 1 เล่ม"

        self.assertEqual(
            self.reflect("PLANNING_QP", text, level="GOOD")[1], text
        )
        # ขั้นเดียวกัน ถ้ายังไม่ได้ 🟢 ต้องถูกตัด
        self.assertNotIn("1 เล่ม", self.reflect("PLANNING_QP", text)[1])

    def test_the_counter_question_written_by_code_is_kept(self):
        guide = srs.counter_guide_question("P09")
        self.assertRegex(guide, r"\d")

        self.assertEqual(
            srs.guard_reflection_leaks(
                guide, {guide}, "", get_problem("P09")["model_answer"],
                get_problem("P09")["situation"], "P09", "x"
            ), guide
        )


class HintByProblemTest(unittest.TestCase):

    def hint(self, problem_id, question_id="Q07"):
        session = {
            "problem_id": problem_id, "hint_question_id": question_id,
            "session_id": "h", "attempt": 2,
        }

        with patch.object(main, "add_hint_usage", lambda **kw: None):
            return main.build_submission_hint(session)

    def test_multiplier_problems_use_their_own_unit(self):
        for problem_id, per in (
            ("P01", "ต่อ 1 ชุด"), ("P02", "ต่อนักเรียน 1 คน"),
            ("P03", "ต่อ 1 กลุ่ม"), ("P13", "ต่อผู้เข้าร่วม 1 คน"),
        ):
            with self.subTest(problem=problem_id):
                self.assertIn(
                    "คำใบ้: ลองเทียบตัวเลขจำนวนที่เขียนกับโจทย์ทีละบรรทัด "
                    f"ว่าของแต่ละอย่างมีกี่หน่วย{per}ที่โจทย์ระบุ",
                    self.hint(problem_id)
                )

    def test_other_groups_get_a_way_to_check_without_values(self):
        for problem_id in (
            "P04", "P05", "P06", "P07", "P08", "P09", "P14", "P15"
        ):
            with self.subTest(problem=problem_id):
                first = self.hint(problem_id).split("\n")[0]

                self.assertNotIn("กี่หน่วย", first)
                self.assertNotRegex(first, r"\d|≥|≤|>=|<=|ตั้งแต่|ขึ้นไป")
                self.assertNotIn("ครอบคลุมสิ่งที่โจทย์ต้องการ", first)

    def test_debug_problems_keep_the_bank_hint(self):
        self.assertIn(
            main.get_hint("Q21", 1)["Hint Text"], self.hint("P10", "Q21")
        )

    def test_attempt_limits_are_unchanged(self):
        self.assertEqual((main.MAX_ATTEMPTS, main.MAX_HINT_LEVEL), (2, 1))


if __name__ == "__main__":
    unittest.main()
