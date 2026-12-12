"""
prompt ประเมินอัลกอริทึมได้รับข้อความโจทย์ / Edge case / model_answer และกฎ
"ตั้งแต่ N" = >= N ส่วน prompt ฟีดแบ็ก Monitoring ได้แค่ข้อความโจทย์กับกฎ

    python -m pytest tests/test_problem_context_prompt.py
"""

import asyncio
import json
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

P04 = get_problem("P04")


def p04_answer(threshold):
    return (
        "1. เริ่มต้น\n2. รับค่า pages, price\n"
        "3. คำนวณ cost = pages × price\n"
        f"4. ถ้า pages >= {threshold}\n   cost = cost - 10\n"
        "5. แสดงค่า cost\n6. จบ"
    )


THRESHOLD_SPEC = {
    "P05": ("sets, rate", "cost = sets × rate", "sets", 15),
    "P06": ("items, rate", "cost = items × rate", "items", 20),
}


def threshold_answer(problem_id, threshold):
    inputs, formula, name, discount = THRESHOLD_SPEC[problem_id]

    return (
        f"1. เริ่มต้น\n2. รับค่า {inputs}\n3. คำนวณ {formula}\n"
        f"4. ถ้า {name} >= {threshold}\n   cost = cost - {discount}\n"
        "5. แสดงค่า cost\n6. จบ"
    )


class ContextNoteTest(unittest.TestCase):

    def test_note_has_situation_edge_case_and_threshold_rule(self):
        note = srs.build_problem_context_note(
            P04["situation"], P04["edge_case"]
        )

        self.assertIn(P04["situation"], note)
        self.assertIn("20 หน้าพอดี", note)
        self.assertIn('"ตั้งแต่ N" หมายถึง >= N', note)
        self.assertIn("ไม่ใช่ > N", note)
        self.assertIn('ห้ามอธิบายว่า "มากกว่า N"', note)

    def test_missing_edge_case_and_missing_situation(self):
        self.assertIn(
            "Edge case (กรณีค่าขอบ): ไม่ได้ระบุ",
            srs.build_problem_context_note("โจทย์", None),
        )
        self.assertEqual(srs.build_problem_context_note(None, "x"), "")
        self.assertEqual(srs.build_monitoring_context_note(None), "")

    def test_monitoring_note_is_only_the_situation_and_the_rule(self):
        note = srs.build_monitoring_context_note(P04["situation"])

        self.assertEqual(
            [line for line in note.split("\n") if line],
            [
                "ข้อความโจทย์:", P04["situation"],
                f"กฎ: {srs.THRESHOLD_RULE}",
            ],
        )


class EvaluationPromptTest(unittest.TestCase):

    def evaluate(self, answer, level="GOOD"):
        prompts = []

        def fake(prompt):
            prompts.append(prompt)
            return json.dumps({
                "response_type": "ALGORITHM_ANSWER",
                "understanding_level": level, "feedback": "f",
                "strength": "s", "improvement": "", "progress": "",
                "next_action": "CONTINUE",
            }, ensure_ascii=False)

        result = srs.evaluate_student_response(
            "LG02", "คำถาม QP", answer, fake, [], None, None,
            P04["output"], P04["model_answer"],
            numeric_condition=main._numeric_condition_for(P04, "P04"),
            verify_facts=True, problem_id="P04",
            situation=P04["situation"], edge_case=P04["edge_case"],
        )

        return result, prompts[0]

    def test_prompt_receives_situation_edge_case_model_answer_and_rule(self):
        _, prompt = self.evaluate(p04_answer(20))

        self.assertIn(P04["situation"], prompt)
        self.assertIn("20 หน้าพอดี", prompt)
        self.assertEqual(prompt.count(P04["model_answer"].strip()), 1)
        self.assertIn(srs.THRESHOLD_RULE, prompt)

    def test_threshold_20_and_10_differ_even_if_the_ai_says_good_to_both(self):
        right, _ = self.evaluate(p04_answer(20))
        wrong, _ = self.evaluate(p04_answer(10))

        self.assertEqual(right["understanding_level"], "GOOD")
        self.assertNotEqual(wrong["understanding_level"], "GOOD")


class MonitoringNoteWithAlgorithmTest(unittest.TestCase):

    def test_note_adds_the_latest_algorithm_and_its_level(self):
        for level, icon in (
            ("GOOD", "🟢"), ("PARTIAL", "🟡"), ("NEEDS_IMPROVEMENT", "🔴")
        ):
            with self.subTest(level=level):
                note = srs.build_monitoring_context_note(
                    P04["situation"], p04_answer(10), level
                )

                self.assertIn(p04_answer(10), note)
                self.assertIn(f"ผลประเมินอัลกอริทึมนี้: {icon}", note)
                self.assertIn(srs.THRESHOLD_RULE, note)
                self.assertNotIn(P04["edge_case"], note)
                self.assertNotIn("Model Answer", note)

    def test_without_an_algorithm_there_is_no_level_line(self):
        note = srs.build_monitoring_context_note(P04["situation"], None, "GOOD")

        self.assertNotIn("ผลประเมินอัลกอริทึมนี้", note)
        self.assertNotIn("อัลกอริทึมล่าสุด", note)


class WrongThresholdIsNeverGreenTest(unittest.TestCase):
    """แม้ AI จะให้ GOOD ค่าขอบผิดต้องไม่ได้ 🟢 (ตัวตรวจด้วยโค้ด)"""

    CASES = {"P05": (5, 4), "P06": (3, 2)}

    def evaluate(self, problem_id, threshold):
        problem = get_problem(problem_id)

        def good(prompt):
            return json.dumps({
                "response_type": "ALGORITHM_ANSWER",
                "understanding_level": "GOOD", "feedback": "ครบถ้วน",
                "strength": "ดี", "improvement": "", "progress": "",
                "next_action": "CONTINUE",
            }, ensure_ascii=False)

        return srs.evaluate_student_response(
            "LG02", "คำถาม QP", threshold_answer(problem_id, threshold), good,
            [], None, None, problem["output"], problem["model_answer"],
            numeric_condition=main._numeric_condition_for(problem, problem_id),
            verify_facts=True, problem_id=problem_id,
            situation=problem["situation"], edge_case=problem["edge_case"],
        )

    def test_wrong_value_is_demoted_and_right_value_stays_green(self):
        for problem_id, (right, wrong) in self.CASES.items():
            with self.subTest(problem=problem_id):
                self.assertEqual(
                    self.evaluate(problem_id, right)["understanding_level"],
                    "GOOD",
                )
                self.assertNotEqual(
                    self.evaluate(problem_id, wrong)["understanding_level"],
                    "GOOD",
                )


class MonitoringPromptWiringTest(unittest.TestCase):

    USER_ID = 9941

    def setUp(self):
        main.pending_learning_sessions.clear()
        self.prompts = []
        test = self

        class Sent:
            async def delete(self):
                pass

        class Channel:
            async def send(self, text=None, **kwargs):
                return Sent()

        class Author:
            id = test.USER_ID
            bot = False

            def __str__(self):
                return "ctx#9941"

        self.author = Author()
        self.channel = Channel()
        self.patches = [
            patch.object(main, "is_registered", lambda uid: True),
            patch.object(main, "add_metacognitive_response", lambda **kw: None),
            patch.object(main, "complete_learning_session", lambda **kw: None),
            patch.object(main, "add_hint_usage", lambda **kw: None),
            patch.object(
                main, "ask_ai",
                lambda prompt: self.prompts.append(prompt) or "ฟีดแบ็ก"
            ),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in self.patches:
            patcher.stop()
        main.pending_learning_sessions.clear()

    def prompt_for(self, phase, qp_phase, history=None):
        self.prompts.clear()
        self.prompt_for_without_capture(phase, qp_phase, history)

        return self.prompts[0]

    def prompt_for_without_capture(self, phase, qp_phase, history=None):
        main.pending_learning_sessions[self.USER_ID] = {
            "learning_goal": "LG02", "lg_id": "LG02", "phase": phase,
            "algorithm_question": P04["situation"],
            "edge_case": P04["edge_case"],
            "model_answer": P04["model_answer"],
            "question_id": "Q07", "attempt": 2, "max_attempts": 2,
            "qp_responses": [], "session_id": "ctx",
            "attempt_history": list(history or []),
            "pending_final_status": None,
            "active_qp": {
                "phase": qp_phase, "question_id": "Q07",
                "system_question": "คำถาม",
            },
        }
        message = type("M", (), {})()
        message.author = self.author
        message.channel = self.channel
        message.content = "ตรวจแล้ว"
        asyncio.run(main.on_message(message))

    def test_monitoring_gets_only_the_latest_algorithm_and_its_level(self):
        history = [
            {"student_answer": "อัลกอริทึมเก่า",
             "understanding_level": "NEEDS_IMPROVEMENT"},
            {"student_answer": p04_answer(10),
             "understanding_level": "PARTIAL"},
        ]
        prompt = self.prompt_for(
            "MONITORING_QP_POST_ALGORITHM", "Monitoring", history
        )

        self.assertIn(p04_answer(10), prompt)
        self.assertIn("ผลประเมินอัลกอริทึมนี้: 🟡", prompt)
        self.assertNotIn("อัลกอริทึมเก่า", prompt)
        self.assertNotIn(P04["edge_case"], prompt)
        self.assertNotIn("Model Answer", prompt)

        for qp_phase, phase in (
            ("Planning", "PLANNING_QP"), ("Evaluation", "EVALUATION_QP")
        ):
            with self.subTest(phase=phase):
                other = self.prompt_for(phase, qp_phase, history)
                self.assertNotIn(p04_answer(10), other)

    def test_the_shown_monitoring_feedback_never_names_the_boundary(self):
        shown = []
        saved = []
        original_send = self.channel.send

        async def record(text=None, **kwargs):
            shown.append(text or "")
            return await original_send(text)

        self.channel.send = record

        with patch.object(
            main, "ask_ai",
            lambda prompt: "คำตอบยังขาดการตรวจกรณี 20 หน้าพอดี"
        ), patch.object(
            main, "add_metacognitive_response",
            lambda **kw: saved.append(kw)
        ):
            self.prompt_for_without_capture(
                "MONITORING_QP_POST_ALGORITHM", "Monitoring"
            )

        self.assertIn(srs.MONITORING_NEUTRAL_SENTENCE, shown)
        self.assertNotIn("พอดี", "\n".join(
            text for text in shown if not text.startswith("คำใบ้")
        ))
        self.assertEqual(
            saved[0]["feedback"], srs.MONITORING_NEUTRAL_SENTENCE
        )

    def test_monitoring_gets_the_situation_and_rule_but_no_answer_key(self):
        prompt = self.prompt_for("MONITORING_QP_POST_ALGORITHM", "Monitoring")

        self.assertIn(P04["situation"], prompt)
        self.assertIn(srs.THRESHOLD_RULE, prompt)
        self.assertNotIn(P04["edge_case"], prompt)
        self.assertNotIn("Edge case", prompt)
        self.assertNotIn("Model Answer", prompt)

        for line in P04["model_answer"].split("\n"):
            if len(line) > 12:
                self.assertNotIn(line.strip(), prompt)

        for phase, qp_phase in (
            ("PLANNING_QP", "Planning"), ("EVALUATION_QP", "Evaluation")
        ):
            with self.subTest(phase=phase):
                other = self.prompt_for(phase, qp_phase)
                self.assertNotIn(P04["model_answer"].strip(), other)
                self.assertNotIn(P04["situation"], other)


class MonitoringBoundaryFilterTest(unittest.TestCase):

    LEAKS = (
        "ควรทบทวนว่าการเปรียบเทียบเงื่อนไข >= 20 ครอบคลุมกรณีนี้หรือไม่",
        "คำตอบยังขาดการตรวจสอบกรณี 20 หน้าพอดี",
        "หากพิมพ์น้อยกว่า 20 หน้า จะไม่มีส่วนลด",
        "ยังไม่ได้ตรวจกรณี ๒๐ หน้า",
        "ควรดูค่าขอบของเงื่อนไข",
        "ลองตรวจ edge case อีกครั้ง",
        "จำนวนหน้าตั้งแต่ค่าที่กำหนดต้องได้ส่วนลด",
        "กรณีที่เท่ากับค่าที่โจทย์บอกยังไม่ได้ตรวจ",
    )

    def test_boundary_sentences_are_removed(self):
        for leak in self.LEAKS:
            with self.subTest(leak=leak):
                shown, removed = srs.sanitize_monitoring_feedback(
                    f"คำตอบยังขาดเหตุผลประกอบ\n{leak}", P04["situation"]
                )

                self.assertTrue(removed)
                self.assertEqual(shown, "คำตอบยังขาดเหตุผลประกอบ")

    def test_all_removed_gives_a_neutral_sentence(self):
        shown, removed = srs.sanitize_monitoring_feedback(
            self.LEAKS[0], P04["situation"]
        )

        self.assertTrue(removed)
        self.assertEqual(shown, srs.MONITORING_NEUTRAL_SENTENCE)
        self.assertEqual(
            srs.sanitize_monitoring_feedback(shown, P04["situation"]),
            (shown, False),
        )

    def test_clean_feedback_is_unchanged(self):
        text = "คำตอบยังขาดเหตุผลประกอบ\nควรอธิบายสิ่งที่ตรวจให้ชัดขึ้น"

        self.assertEqual(
            srs.sanitize_monitoring_feedback(text, P04["situation"]),
            (text, False),
        )


class OneMonitoringCaseTest(unittest.TestCase):

    def test_contradicting_lines_follow_the_first_one(self):
        nothing = "คำตอบยังไม่ได้ระบุสิ่งที่ตรวจเห็น"
        ack = "จุดที่ระบุคือจุดที่ควรกลับไปตรวจแก้"

        self.assertEqual(
            main.keep_one_monitoring_case(f"{nothing}\n{ack}"), nothing
        )
        self.assertEqual(
            main.keep_one_monitoring_case(f"{ack}\n{nothing}"), ack
        )

    def test_consistent_feedback_is_unchanged(self):
        for text in (
            "คุณระบุว่าตัวเลขน่าจะผิด\nจุดที่ระบุคือจุดที่ควรกลับไปตรวจแก้",
            "คำตอบยังไม่ได้ระบุสิ่งที่ตรวจเห็น",
        ):
            with self.subTest(text=text):
                self.assertEqual(main.keep_one_monitoring_case(text), text)


class ProcessTextTest(unittest.TestCase):

    def test_p04_to_p09_use_the_supplied_process_text(self):
        starts = {
            "P04": "คำนวณ จำนวนหน้า × ราคาต่อหน้า",
            "P05": "คำนวณ จำนวนชุด × ค่าจัดส่งต่อชุด",
            "P06": "คำนวณ จำนวนอุปกรณ์ × ค่าเช่าต่อชิ้น",
            "P07": "กำหนด total=0, count=0 / รับค่าทีละห้อง",
            "P08": "กำหนด total=0, count=0 / รับค่าทีละรายการ",
            "P09": "กำหนด total=0, count=0 / รับค่าทีละแผนก",
        }

        for problem_id, start in starts.items():
            with self.subTest(problem=problem_id):
                self.assertTrue(
                    get_problem(problem_id)["process"].startswith(start)
                )


if __name__ == "__main__":
    unittest.main()
