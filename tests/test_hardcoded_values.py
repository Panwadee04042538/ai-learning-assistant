"""
ตัวตรวจตัวเลขตายตัว, คำถามแทนค่าใน Monitoring, ข้ออ้างว่าไม่มีเงื่อนไข
และคำชมใต้หัวข้อ "ส่วนที่ควรดูอีกครั้ง" (mock AI ทั้งหมด)

    python -m pytest tests/test_hardcoded_values.py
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

P04 = get_problem("P04")
ALL_IDS = [f"P{number:02d}" for number in range(1, 16)]

HARDCODED = (
    "1. เริ่มต้น\n2. รับค่า 20 หน้า\n3. คำนวณ 20×10\n4. แสดง 200\n5. จบ"
)
CORRECT = (
    "1. เริ่มต้น\n2. รับค่า pages, price\n3. คำนวณ cost = pages × price\n"
    "4. ถ้า pages >= 20\n   cost = cost - 10\n5. แสดงค่า cost\n6. จบ"
)


def reasons(text, problem=P04):
    return srs.hardcoded_value_reasons(
        text, problem["input"], problem["situation"]
    )


def evaluate(answer, level="GOOD", problem_id="P04", **payload):
    problem = get_problem(problem_id)
    body = {
        "response_type": "ALGORITHM_ANSWER", "understanding_level": level,
        "feedback": "ครบถ้วน", "strength": "คำนวณได้ถูกต้อง",
        "improvement": "", "progress": "", "next_action": "CONTINUE",
    }
    body.update(payload)

    return srs.evaluate_student_response(
        "LG02", "q", answer,
        lambda prompt: json.dumps(body, ensure_ascii=False),
        [], None, None, problem["output"], problem["model_answer"],
        numeric_condition=main._numeric_condition_for(problem, problem_id),
        verify_facts=True, problem_id=problem_id,
        situation=problem["situation"], edge_case=problem["edge_case"],
        input_spec=problem["input"],
    )


class DetectorTest(unittest.TestCase):

    def test_the_required_p04_hardcoded_answer(self):
        self.assertEqual(
            reasons(HARDCODED),
            ["missing_input", "literal_calc", "literal_output"],
        )

    def test_the_required_two_input_correct_answer(self):
        self.assertEqual(reasons(CORRECT), [])

    def test_every_model_answer_is_clean(self):
        for problem_id in ALL_IDS:
            with self.subTest(problem=problem_id):
                problem = get_problem(problem_id)
                self.assertEqual(
                    reasons(problem["model_answer"], problem), []
                )

    def test_input_count_comes_from_the_problem(self):
        expected = {"P01": 1, "P04": 2, "P05": 2, "P06": 2, "P07": 1, "P14": 1}

        for problem_id, count in expected.items():
            with self.subTest(problem=problem_id):
                self.assertEqual(
                    srs.required_input_count(get_problem(problem_id)["input"]),
                    count,
                )

    def test_ways_of_receiving_two_values(self):
        for line in (
            "รับค่า pages, price",
            "รับค่าจำนวนหน้าและราคาต่อหน้า",
            "รับค่าจำนวนหน้าที่พิมพ์ ราคาต่อหน้า",
            "รับจำนวนหน้า\nรับราคาต่อหน้า",
            "ป้อนจำนวนหน้า\nอ่านค่าราคา",
            "input pages price",
            "Input: pages, price",
            "รับค่าจำนวนหน้า (pages) กับ ราคา (price)",
        ):
            with self.subTest(line=line):
                self.assertEqual(
                    len(srs.received_input_names(line)), 2,
                    srs.received_input_names(line),
                )

    def test_one_value_or_a_literal_is_not_enough_for_p04(self):
        for line in (
            "รับค่า pages", "รับค่า 20 หน้า", "รับค่า pages\nรับค่า pages ใหม่",
            "ถ้า pages >= 20 จะได้รับส่วนลด 10 บาท", "กำหนด price = 2",
        ):
            with self.subTest(line=line):
                self.assertLess(len(srs.received_input_names(line)), 2)

    def test_literal_calculations(self):
        base = "รับค่า pages, price\n{}\nแสดง cost"

        for line in (
            "คำนวณ 20×10", "คำนวณ 20 x 10", "cost = 20 * 10",
            "คำนวณ cost = 35 คูณ 3", "cost = 200 - 10", "คำนวณ ๒๐ × ๑๐",
        ):
            with self.subTest(line=line):
                self.assertIn("literal_calc", reasons(base.format(line)))

        for line in (
            "cost = pages × price", "cost = cost - 10", "count = count + 1",
            "total = 0", "ทำซ้ำขณะ n != -1", "4.1 total = total + n",
            "ข้อ 1-2 ทำบนกระดาษ", "c = a x 2", "cost = pages x price - 10",
        ):
            with self.subTest(line=line):
                self.assertNotIn("literal_calc", reasons(base.format(line)))

    def test_literal_outputs_except_numbers_the_problem_states(self):
        base = "รับค่า pages, price\ncost = pages × price\n{}"

        for line in ("แสดง 200", "แสดงผล 20 หน้า รวม 200 บาท", "print 150"):
            with self.subTest(line=line):
                self.assertIn("literal_output", reasons(base.format(line)))

        for line in (
            "แสดง cost", "แสดง cost บาท", "แสดงส่วนลด 10 บาท",
            "แสดง total_1 และ x2",
        ):
            with self.subTest(line=line):
                self.assertEqual(reasons(base.format(line)), [])

        p10 = get_problem("P10")
        self.assertEqual(reasons(
            "รับค่า weight\nถ้า weight <= 2\n  แสดง 40\nมิฉะนั้น\n  แสดง 60", p10
        ), [])

    def test_no_input_field_means_no_check(self):
        self.assertEqual(srs.hardcoded_value_reasons(HARDCODED, None), [])


class EvaluationGuardTest(unittest.TestCase):

    def test_hardcoded_answer_is_yellow_even_if_the_ai_says_green(self):
        for level in ("GOOD", "PARTIAL"):
            with self.subTest(ai=level):
                result = evaluate(HARDCODED, level)

                self.assertEqual(result["understanding_level"], "PARTIAL")
                self.assertTrue(result["hardcoded_values"])
                self.assertIn("literal_output", result["hardcoded_reasons"])
                self.assertNotIn("ถูกต้อง", result["strength"])

    def test_the_added_hint_gives_no_number_or_formula(self):
        result = evaluate(HARDCODED)

        self.assertEqual(result["improvement"], srs.HARDCODED_IMPROVEMENT)
        self.assertNotRegex(result["improvement"], r"\d|×|=")

    def test_correct_two_input_answer_stays_green_without_flag(self):
        result = evaluate(CORRECT)

        self.assertEqual(result["understanding_level"], "GOOD")
        self.assertNotIn("hardcoded_values", result)

    def test_p01_auto_green_cannot_override_the_flag(self):
        answer = (
            "1. เริ่มต้น\n2. รับค่า sets\n3. คำนวณ notebook = sets x 1\n"
            "4. คำนวณ pen = sets x 1\n5. คำนวณ folder = sets x 1\n"
            "6. แสดงผล notebook pen folder 111\n7. จบ"
        )

        result = evaluate(answer, "PARTIAL", "P01")

        self.assertEqual(result["understanding_level"], "PARTIAL")
        self.assertNotIn("auto_green", result)
        self.assertTrue(result["hardcoded_values"])

    def test_the_flag_is_logged(self):
        evaluate(HARDCODED)

        with open(srs.DEBUG_EVAL_LOG_PATH, encoding="utf-8") as file:
            events = [json.loads(line) for line in file]

        self.assertIn("hardcoded_values", [e["event"] for e in events])


class MissingConditionClaimTest(unittest.TestCase):

    CLAIMS = (
        "ยังไม่ได้ระบุเงื่อนไขส่วนลด",
        "คุณยังไม่ได้ระบุเงื่อนไขการตรวจสอบจำนวนหน้า",
        "อัลกอริทึมยังขาดเงื่อนไข",
        "ไม่มีการตรวจสอบเงื่อนไขในอัลกอริทึม",
        "เงื่อนไขส่วนลดยังไม่ได้ระบุ",
    )

    def test_removed_when_the_algorithm_has_a_condition(self):
        for claim in self.CLAIMS:
            with self.subTest(claim=claim):
                shown, removed = srs.remove_false_condition_claims(
                    f"{claim}\nลองดูการแสดงผล", CORRECT
                )

                self.assertTrue(removed)
                self.assertEqual(shown, "ลองดูการแสดงผล")

    def test_kept_when_there_really_is_no_condition(self):
        without = "1. เริ่มต้น 2. รับค่า pages, price 3. แสดง cost 4. จบ"

        for claim in self.CLAIMS:
            with self.subTest(claim=claim):
                self.assertEqual(
                    srs.remove_false_condition_claims(claim, without),
                    (claim, False),
                )

    def test_a_missing_else_case_may_still_be_mentioned(self):
        claim = "ยังไม่ได้ระบุเงื่อนไขกรณีที่ไม่ได้รับส่วนลด"

        self.assertEqual(
            srs.remove_false_condition_claims(claim, CORRECT), (claim, False)
        )

    def test_comments_about_a_wrong_condition_are_kept(self):
        text = "ลองตรวจว่าเงื่อนไขตรงกับโจทย์หรือไม่"

        self.assertEqual(
            srs.remove_false_condition_claims(text, CORRECT), (text, False)
        )

    def test_evaluation_result_is_cleaned(self):
        result = evaluate(
            CORRECT, "PARTIAL", improvement="ยังไม่ได้ระบุเงื่อนไขส่วนลด"
        )

        self.assertNotIn("ยังไม่ได้ระบุเงื่อนไข", result["improvement"])


class RetryLineHasNoPraiseTest(unittest.TestCase):

    def retry(self, improvement, feedback=""):
        text = main.format_result_message(
            "PARTIAL", feedback, "", improvement
        )

        return text.split("ส่วนที่ควรดูอีกครั้ง: ", 1)[1]

    def test_praise_is_removed(self):
        for praise in (
            "คุณทำได้ดีในการรับค่า",
            "มีการตรวจสอบเงื่อนไขส่วนลดอย่างถูกต้อง",
            "ขั้นตอนครบถ้วนและชัดเจน",
            "คุณเข้าใจโครงสร้างพื้นฐานของ Algorithm",
            "การเขียนแบบนี้ทำให้อ่านง่ายและชัดเจน",
            "แก้ปัญหาได้ครบถ้วนตามที่โจทย์ต้องการ",
        ):
            with self.subTest(praise=praise):
                self.assertEqual(
                    self.retry(f"{praise}\nลองดูขั้นแสดงผล"), "ลองดูขั้นแสดงผล"
                )

    def test_only_the_critique_after_but_is_kept(self):
        self.assertEqual(
            self.retry("คุณทำได้ดีในการรับค่า แต่ยังไม่ได้แสดงผล"),
            "ยังไม่ได้แสดงผล",
        )

    def test_critiques_are_untouched(self):
        for text in (
            "ลองตรวจว่าเงื่อนไขถูกต้องหรือไม่",
            "ผลลัพธ์ยังไม่ครบถ้วน",
            "ควรเขียนขั้นแสดงผลให้ชัดเจน",
            "ตัวเลขในเงื่อนไขต้องถูกต้องตามโจทย์",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.retry(text), text)

    def test_praise_only_feedback_is_never_used_as_the_retry_text(self):
        self.assertEqual(
            self.retry("", "คุณทำได้ดีมาก ขั้นตอนครบถ้วน"),
            main.NORMAL_RETRY_MESSAGE,
        )

    def test_green_messages_keep_their_praise(self):
        self.assertEqual(
            main.format_result_message("GOOD", "", "คำนวณได้ถูกต้อง", ""),
            "🟢 ถูกต้อง: คำนวณได้ถูกต้อง",
        )


class BankValuesTest(unittest.TestCase):

    def test_every_problem_has_other_values_away_from_its_thresholds(self):
        for problem_id in ALL_IDS:
            with self.subTest(problem=problem_id):
                problem = get_problem(problem_id)
                values = problem["alt_values"]
                own = set(re.findall(r"(?<!-)\b\d+\b", problem["situation"]))
                new = set(re.findall(r"(?<!-)\b\d+\b", values))

                self.assertTrue(new)
                self.assertEqual(new & own, set())
                self.assertNotRegex(values, r"×|=|ส่วนลด|สูตร")


class SubstituteQuestionFlowTest(unittest.TestCase):

    USER_ID = 9971

    def setUp(self):
        main.pending_learning_sessions.clear()
        main.active_problem_context.clear()
        self.sent, self.saved, self.ai = [], [], []
        self.level = "PARTIAL"
        self.flag = True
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
                return "hard#9971"

        class Ctx:
            author = Author()
            channel = Channel()

            async def send(self, text=None, **kwargs):
                return await self.channel.send(text)

        self.ctx = Ctx()

        def fake_evaluate(*args, **kwargs):
            self.kwargs = kwargs
            result = {
                "success": True, "understanding_level": self.level,
                "feedback": "f", "strength": "s", "improvement": "i",
                "next_action": "HINT", "response_type": "ALGORITHM_ANSWER",
            }

            if self.flag:
                result["hardcoded_values"] = True

            return result

        self.patches = [
            patch.object(main, "is_registered", lambda uid: True),
            patch.object(main, "get_student_id", lambda uid: "S-9971"),
            patch.object(
                main, "add_learning_log", lambda **kw: {"session_id": "h"}
            ),
            patch.object(main, "update_learning_log", lambda **kw: None),
            patch.object(main, "add_hint_usage", lambda **kw: None),
            patch.object(
                main, "add_metacognitive_response",
                lambda **kw: self.saved.append(kw)
            ),
            patch.object(main, "complete_learning_session", lambda **kw: None),
            patch.object(
                main, "ask_ai",
                lambda prompt: self.ai.append(prompt) or "ฟีดแบ็กจาก AI"
            ),
            patch.object(main, "evaluate_student_response", fake_evaluate),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in self.patches:
            patcher.stop()
        main.pending_learning_sessions.clear()
        main.active_problem_context.clear()

    def _say(self, text):
        self.sent.clear()
        message = type("M", (), {})()
        message.author = self.ctx.author
        message.channel = self.ctx.channel
        message.content = text
        asyncio.run(main.on_message(message))

        return "\n".join(self.sent)

    def _submit_first(self, problem_id="P04"):
        main.active_problem_context[self.USER_ID] = get_problem(problem_id)
        asyncio.run(main.start_algorithm_flow(self.ctx, None))
        self._say("ต้องรู้ข้อมูลที่รับเข้ามา")
        self.ai.clear()
        self.saved.clear()

        return self._say(HARDCODED)

    def test_flagged_submission_gets_the_substitute_question(self):
        shown = self._submit_first()
        expected = (
            "ถ้าข้อมูลเปลี่ยนเป็น พิมพ์ 35 หน้า ราคาหน้าละ 3 บาท "
            "อัลกอริทึมของเธอจะแสดงผลเท่าไร"
        )
        session = main.pending_learning_sessions[self.USER_ID]

        self.assertIn(f"{main.MONITORING_LEAD_LINE}\n{expected}", shown)
        self.assertEqual(session["active_qp"]["system_question"], expected)
        self.assertEqual(session["active_qp"]["question_id"], "Q07")
        self.assertEqual(self.kwargs["input_spec"], P04["input"])
        question = shown.split(main.MONITORING_LEAD_LINE)[1]

        for forbidden in ("ผิด", "×", "=", "สูตร", "20", "10", "ส่วนลด"):
            self.assertNotIn(forbidden, question)

    def test_the_answer_is_recorded_with_no_ai_comment_then_the_hint(self):
        self._submit_first()

        shown = self._say("น่าจะแสดง 200")

        self.assertEqual(self.ai, [])
        self.assertIn(main.DEBUG_MONITORING_RECORDED_MESSAGE, shown)
        self.assertNotIn("AI ไม่ได้ตอบกลับ", shown)
        self.assertIn("คำใบ้: ", shown)
        (record,) = self.saved
        self.assertEqual(record["student_answer"], "น่าจะแสดง 200")
        self.assertIn("ถ้าข้อมูลเปลี่ยนเป็น", record["system_question"])
        self.assertIsNone(record["feedback"])
        self.assertEqual(
            main.pending_learning_sessions[self.USER_ID]["phase"],
            "ALGORITHM_ANSWER",
        )

    def test_without_the_flag_the_qp_question_and_ai_feedback_are_used(self):
        self.flag = False

        shown = self._submit_first()

        self.assertNotIn("ถ้าข้อมูลเปลี่ยนเป็น", shown)
        self._say("ตรวจแล้ว")
        self.assertEqual(len(self.ai), 1)

    def test_p14_asks_what_it_shows(self):
        shown = self._submit_first("P14")

        self.assertIn("คะแนนกิจกรรม 83 คะแนน อัลกอริทึมของเธอจะแสดงผลอะไร", shown)

    def test_monitoring_feedback_never_denies_an_existing_condition(self):
        self.flag = False
        main.active_problem_context[self.USER_ID] = P04
        asyncio.run(main.start_algorithm_flow(self.ctx, None))
        self._say("ต้องรู้ข้อมูล")
        self._say(CORRECT)

        with patch.object(
            main, "ask_ai", lambda prompt: "คุณยังไม่ได้ระบุเงื่อนไขส่วนลด"
        ):
            shown = self._say("ตรวจแล้ว")

        self.assertNotIn("ยังไม่ได้ระบุเงื่อนไข", shown)
        self.assertIn(srs.MONITORING_NEUTRAL_SENTENCE, shown)


if __name__ == "__main__":
    unittest.main()
