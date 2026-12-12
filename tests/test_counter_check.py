"""
ตัวนับของ P07-P09, P12 ต้องเพิ่มทีละ 1 และคำแนะนำต้องไม่พาให้เอาค่าข้อมูลมาบวก
ตัวนับ (mock AI ทั้งหมด)

    python -m pytest tests/test_counter_check.py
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
# import ทั้งโมดูล: ถ้า import คลาสมาตรง ๆ pytest จะรันเทสต์ของคลาสนั้นซ้ำ
from tests import test_hardcoded_values as _hardcoded  # noqa: E402

COUNTER_IDS = ("P07", "P08", "P09", "P12")


def loop_answer(counter_line, total_line="total = total + n"):
    return (
        "1. เริ่มต้น\n2. กำหนด total = 0, count = 0\n3. รับค่า n\n"
        f"4. ทำซ้ำขณะ n != -1\n   {total_line}\n   {counter_line}\n"
        "   รับค่า n ใหม่\n5. แสดง total, count\n6. จบ"
    )


BAD_LINES = (
    "count = แผนก + count",
    "count = จำนวนเอกสาร + count",
    "count = count + n",
    "count = count + amount",
    "count += count + 1",
    "count += n",
    "count = count + 2",
    "count = n",
    "จำนวนแผนก = จำนวนแผนก + จำนวนเอกสาร",
)
GOOD_LINES = (
    "count = count + 1",
    "count = 1 + count",
    "count=count+1",
    "count += 1",
    "คำนวณ count = count + 1",
    "จำนวนแผนก = จำนวนแผนก + 1",
    "counter = counter + 1",
    "เพิ่ม count ขึ้น 1",
    "count++",
)


class DetectorTest(unittest.TestCase):

    def test_wrong_counter_updates_are_flagged(self):
        for line in BAD_LINES:
            with self.subTest(line=line):
                self.assertTrue(
                    srs.bad_counter_updates(loop_answer(line), "P09")
                )

    def test_the_two_required_examples_in_every_counter_problem(self):
        for problem_id in COUNTER_IDS:
            for line in BAD_LINES[:2]:
                with self.subTest(problem=problem_id, line=line):
                    self.assertTrue(
                        srs.bad_counter_updates(loop_answer(line), problem_id)
                    )

    def test_correct_updates_are_not_flagged(self):
        for line in GOOD_LINES:
            with self.subTest(line=line):
                self.assertEqual(
                    srs.bad_counter_updates(loop_answer(line), "P09"), []
                )

    def test_model_answers_and_the_total_line_are_not_flagged(self):
        for problem_id in COUNTER_IDS:
            with self.subTest(problem=problem_id):
                self.assertEqual(srs.bad_counter_updates(
                    get_problem(problem_id)["model_answer"], problem_id
                ), [])

        self.assertEqual(srs.bad_counter_updates(
            loop_answer("count = count + 1", "total = total + total"), "P09"
        ), [])

    def test_conditions_and_other_problems_are_ignored(self):
        self.assertEqual(srs.bad_counter_updates(
            "ถ้า count == 0 แสดง ไม่มีข้อมูล\nขณะ count <= 5", "P09"
        ), [])
        self.assertEqual(srs.bad_counter_updates(
            loop_answer("count = แผนก + count"), "P04"
        ), [])


ADVICE = (
    "ตัวแปร count ควรใช้ จำนวนเอกสาร มาบวก",
    "ลองคิดว่าตัวนับควรบวกด้วยค่าที่รับเข้ามาจริง หรือค่าที่เพิ่มขึ้นจากตัวแปรเดิม",
    "count ควรเป็น count + n",
)


class EvaluationTest(unittest.TestCase):

    def evaluate(self, line, level="PARTIAL", problem_id="P09", **payload):
        problem = get_problem(problem_id)
        prompts = []
        body = {
            "response_type": "ALGORITHM_ANSWER", "understanding_level": level,
            "feedback": "มีการวนซ้ำ", "strength": "มีการรับค่า",
            "improvement": ADVICE[0], "progress": "", "next_action": "HINT",
        }
        body.update(payload)

        def llm(prompt):
            prompts.append(prompt)
            return json.dumps(body, ensure_ascii=False)

        result = srs.evaluate_student_response(
            "LG02", "q", loop_answer(line), llm, [], None, None,
            problem["output"], problem["model_answer"],
            verify_facts=True, problem_id=problem_id,
            situation=problem["situation"], input_spec=problem["input"],
        )

        return result, prompts[0]

    def test_flag_goes_into_the_prompt_and_bad_advice_is_replaced(self):
        for advice in ADVICE:
            with self.subTest(advice=advice):
                result, prompt = self.evaluate(
                    "count = แผนก + count",
                    improvement=advice, feedback=f"มีการวนซ้ำ\n{advice}",
                )

                self.assertIn("ตัวนับไม่ได้เพิ่มทีละ 1", prompt)
                self.assertIn("ห้ามแนะนำให้นำ \"ค่าที่รับเข้ามา\"", prompt)
                self.assertTrue(result["counter_not_incremented_by_one"])
                self.assertEqual(
                    result["improvement"],
                    "ทุกครั้งที่นับ 1 แผนก ตัวนับควรเพิ่มขึ้นเท่าไร",
                )
                self.assertEqual(result["feedback"], "มีการวนซ้ำ")

    def test_the_guide_question_does_not_give_the_answer(self):
        for problem_id in COUNTER_IDS:
            with self.subTest(problem=problem_id):
                question = srs.counter_guide_question(problem_id)

                self.assertNotIn("+", question)
                self.assertNotIn("=", question)
                self.assertNotRegex(question, r"เพิ่ม\S*\s*1")
                self.assertTrue(question.endswith("เท่าไร"))

    def test_a_wrong_counter_is_never_green(self):
        for problem_id in COUNTER_IDS:
            for line in BAD_LINES[:2]:
                with self.subTest(problem=problem_id, line=line):
                    result, _ = self.evaluate(
                        line, "GOOD", problem_id, strength="ทำได้ถูกต้องครบถ้วน"
                    )

                    self.assertEqual(result["understanding_level"], "PARTIAL")
                    self.assertEqual(result["next_action"], "HINT")
                    self.assertTrue(result["level_capped"])
                    self.assertNotIn("ถูกต้องครบถ้วน", result["strength"])
                    self.assertEqual(
                        result["improvement"],
                        srs.counter_guide_question(problem_id),
                    )

    def test_yellow_and_red_keep_their_level(self):
        for level in ("PARTIAL", "NEEDS_IMPROVEMENT"):
            with self.subTest(level=level):
                result, _ = self.evaluate("count = แผนก + count", level)

                self.assertEqual(result["understanding_level"], level)

    def test_a_correct_counter_keeps_green(self):
        for line in ("count = count + 1", "count = count + 1 (นับรายการ)"):
            with self.subTest(line=line):
                result, _ = self.evaluate(line, "GOOD")

                self.assertEqual(result["understanding_level"], "GOOD")
                self.assertNotIn("level_capped", result)

    def test_the_demotion_log_line_carries_the_flag(self):
        self.evaluate("count = แผนก + count", "GOOD")

        with open(srs.DEBUG_EVAL_LOG_PATH, encoding="utf-8") as file:
            entry = [
                row for row in map(json.loads, file)
                if row["event"] == "counter_not_incremented_by_one"
            ][-1]

        self.assertEqual(entry["flag"], "ตัวนับไม่ได้เพิ่มทีละ 1")
        self.assertEqual(entry["level_before"], "GOOD")
        self.assertEqual(entry["level"], "PARTIAL")

    def test_correct_counter_changes_nothing(self):
        result, prompt = self.evaluate(
            "count = count + 1", improvement="ลองดูเงื่อนไขวนซ้ำ"
        )

        self.assertNotIn("ตัวนับไม่ได้เพิ่มทีละ 1", prompt)
        self.assertNotIn("counter_not_incremented_by_one", result)
        self.assertEqual(result["improvement"], "ลองดูเงื่อนไขวนซ้ำ")

    def test_the_flag_is_logged(self):
        self.evaluate("count = แผนก + count")

        with open(srs.DEBUG_EVAL_LOG_PATH, encoding="utf-8") as file:
            events = [json.loads(line)["event"] for line in file]

        self.assertIn("counter_not_incremented_by_one", events)


class FalseDemotionTest(unittest.TestCase):
    """บรรทัดที่ถูกต้องในรูปที่นักเรียนเขียนจริงต้องไม่ถูกจับ"""

    def test_correct_lines_with_formatting_or_notes(self):
        for line in (
            "count = count + 1.",
            "count = count + 1 (นับรายการ)",
            "count = count + 1 ครั้ง",
            "count = count + 1 ทุกครั้งที่รับค่า",
            "count = count + 1 # นับ",
            "count = count + 1 // นับ",
            "count = count + 1 - นับแผนก",
            "count = count + 1 เมื่อรับค่าได้",
            "count = count+1 และ total = total + n",
            "**count = count + 1**",
            "`count = count + 1`",
            "count = count ＋ 1",
            "count = (count + 1)",
            "count = 1 + count.",
            "count = count บวก 1",
            "count += 1 ครั้ง",
            "กำหนด count = 0 และ total = 0",
            "กำหนด count = 0 (เริ่มต้น)",
            "count = 0.",
            "ถ้า count = n",
        ):
            with self.subTest(line=line):
                self.assertEqual(
                    srs.bad_counter_updates(loop_answer(line), "P09"), []
                )

    def test_wrong_lines_in_the_same_forms_are_still_caught(self):
        for line in (
            "count = count + 10",
            "count = count + 1.5",
            "count = count + 1 + n",
            "count = count + 1 * 2",
            "count = (count + 1) * 2",
            "count = 1 + count + n",
            "count = count + 1 บวก n",
            "count = count บวก n",
            "count = count + 1 และ count = count + n",
            "count += 1 + n",
            "count = 0 + n",
            "count = count - 1",
            "ถ้า n != -1 ให้ count = count + n",
            "count = count + n.",
            "count = count + n (นับรายการ)",
        ):
            with self.subTest(line=line):
                self.assertTrue(
                    srs.bad_counter_updates(loop_answer(line), "P09")
                )


class QuestionAfterSubmissionTest(unittest.TestCase):
    """flow จริง: ตัวประเมินจริง mock เฉพาะ AI (ให้ 🟢 เสมอ)"""

    USER_ID = _hardcoded.SubstituteQuestionFlowTest.USER_ID
    _say = _hardcoded.SubstituteQuestionFlowTest._say

    def tearDown(self):
        # patch ฟังก์ชันเดียวกันซ้อนสองชั้น ต้องถอดย้อนลำดับ ไม่งั้นตัวปลอมค้าง
        for patcher in reversed(self.patches):
            patcher.stop()

        main.pending_learning_sessions.clear()
        main.active_problem_context.clear()

    def setUp(self):
        _hardcoded.SubstituteQuestionFlowTest.setUp(self)
        self.patches.pop().stop()          # คืนตัวประเมินจริง
        reply = json.dumps({
            "response_type": "ALGORITHM_ANSWER", "understanding_level": "GOOD",
            "feedback": "มีการวนซ้ำ", "strength": "มีการรับค่า",
            "improvement": "", "progress": "", "next_action": "COMPLETE",
        }, ensure_ascii=False)

        for name in ("ask_ai", "ask_evaluation", "ask_evaluation_deterministic"):
            patcher = patch.object(
                main, name, lambda prompt: self.ai.append(prompt) or reply
            )
            patcher.start()
            self.patches.append(patcher)

    def submit(self, answer, problem_id="P09"):
        main.active_problem_context[self.USER_ID] = get_problem(problem_id)
        asyncio.run(main.start_algorithm_flow(self.ctx, None))
        self._say("ต้องรู้ข้อมูลที่รับเข้ามา")
        shown = self._say(answer)

        return shown, main.pending_learning_sessions[self.USER_ID]

    def counter_answer(self, line):
        model = get_problem("P09")["model_answer"]
        self.assertRegex(model, r"count\s*=\s*count\s*\+\s*1")

        return re.sub(r"count\s*=\s*count\s*\+\s*1", line, model)

    def qp_text(self, session):
        return main.get_session_qp(session["lg_id"], "Monitoring")[
            "system_question"
        ]

    def check_old_question(self, answer):
        shown, session = self.submit(answer)

        self.assertEqual(session["last_understanding_level"], "PARTIAL")
        self.assertNotIn("🟢", shown)
        self.assertIn(self.qp_text(session), shown)
        self.assertNotIn("ถ้าข้อมูลเปลี่ยนเป็น", shown)
        self.assertFalse(session["substitute_monitoring"])

    def test_department_plus_count(self):
        self.check_old_question(self.counter_answer("count = แผนก + count"))

    def test_document_total_plus_count(self):
        self.check_old_question(
            self.counter_answer("count = จำนวนเอกสาร + count")
        )

    def test_old_question_even_when_values_are_also_hardcoded(self):
        answer = self.counter_answer("count = แผนก + count") + "\nแสดง 500"

        self.check_old_question(answer)
        self.assertTrue(
            main.pending_learning_sessions[self.USER_ID]["hardcoded_values"]
        )

    def test_correct_counter_stays_green_with_the_substitute_question(self):
        shown, session = self.submit(self.counter_answer("count = count + 1"))

        self.assertEqual(session["last_understanding_level"], "GOOD")
        self.assertIn("ถ้าข้อมูลเปลี่ยนเป็น", shown)
        self.assertTrue(session["substitute_monitoring"])


class MonitoringTest(unittest.TestCase):

    def run_monitoring(self, line, reply):
        import asyncio
        from unittest.mock import patch

        prompts, sent = [], []

        class Sent:
            async def delete(self):
                pass

        class Channel:
            async def send(self, text=None, **kwargs):
                sent.append(text or "")
                return Sent()

        message = type("M", (), {})()
        message.author = type("A", (), {"id": 9981, "bot": False})()
        message.channel = Channel()
        message.content = "ตรวจแล้ว"
        session = {
            "learning_goal": "LG02", "lg_id": "LG02", "problem_id": "P09",
            "phase": "MONITORING_QP_POST_ALGORITHM",
            "algorithm_question": get_problem("P09")["situation"],
            "attempt": 2, "max_attempts": 2, "question_id": "Q07",
            "pending_final_status": None, "qp_responses": [],
            "attempt_history": [{"student_answer": loop_answer(line)}],
            "active_qp": {"phase": "Monitoring", "question_id": "Q07",
                          "system_question": "q"},
            "session_id": "counter",
        }

        with patch.object(
            main, "ask_ai",
            lambda p: prompts.append(p) or reply
        ), patch.object(main, "add_metacognitive_response", lambda **kw: None), \
                patch.object(main, "add_hint_usage", lambda **kw: None):
            asyncio.run(main.handle_qp_response(message, session))

        return prompts[0], "\n".join(sent)

    def test_monitoring_gets_the_flag_and_wrong_advice_never_shows(self):
        for advice in ADVICE:
            with self.subTest(advice=advice):
                prompt, shown = self.run_monitoring(
                    "count = จำนวนเอกสาร + count", advice
                )

                self.assertIn("ตัวนับไม่ได้เพิ่มทีละ 1", prompt)
                self.assertNotIn(advice, shown)
                self.assertIn("ทุกครั้งที่นับ 1 แผนก", shown)

    def test_monitoring_without_the_flag_is_unchanged(self):
        prompt, shown = self.run_monitoring(
            "count = count + 1", "ตรวจขั้นแสดงผลอีกครั้ง"
        )

        self.assertNotIn("ตัวนับไม่ได้เพิ่มทีละ 1", prompt)
        self.assertNotIn("ทุกครั้งที่นับ", shown)


if __name__ == "__main__":
    unittest.main()
