"""
ทดสอบการตรวจขั้น Output ด้วยโค้ด (โจทย์ปกติ)

เคสที่มาของงาน: P01 ผู้เรียนเขียน รับค่า, คำนวณ notebook/pen/folder, "แสดงผล notebook pen
folder", จบ ได้ 🟡 ว่า "ยังไม่ได้แสดงผลลัพธ์อย่างชัดเจน" ทั้งที่ถูก และฟีดแบ็กขัดกันเอง

ขั้นแสดงผล (แสดง/แสดงผล/แสดงค่า/พิมพ์/print) ที่ระบุตัวแปรผลลัพธ์ครบทุกตัวที่คำนวณไว้ ถือว่า
Output ผ่าน -> แจ้ง Typhoon ท้าย prompt + กรองฟีดแบ็ก "ยังไม่ได้แสดงผล" + log
output_verified_but_yellow (ทุกอย่างใช้ mock แทน Typhoon)

วิธีรัน (จากโฟลเดอร์หลักของโปรเจกต์):
    python -m unittest tests.test_output_verified_check -v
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


# ----------------------------------------------------------------------
# ตัวช่วย
# ----------------------------------------------------------------------

# P01-P03: (ชื่อไทยของ input, [(ตัวแปรผลลัพธ์ที่ผู้เรียนตั้งเอง, ตัวคูณ)])
SPEC = {
    "P01": ("จำนวนชุด", [("notebook", "1"), ("pen", "2"), ("folder", "1")]),
    "P02": ("จำนวนนักเรียน", [("paper", "2"), ("pencil", "1"), ("eraser", "1")]),
    "P03": ("จำนวนกลุ่ม", [("table", "1"), ("chair", "4"), ("cloth", "1")]),
}

# รูปแบบบรรทัดแสดงผลที่ต้องผ่าน ({0} {1} {2} = ตัวแปรผลลัพธ์ทั้งสาม)
DISPLAY_FORMS = (
    "แสดงผล {0} {1} {2}",
    "แสดง {0}, {1}, {2}",
    "แสดงค่า {0} {1} {2}",
    "พิมพ์ {0} {1} {2}",
    "print {0}, {1}, {2}",
    "ให้แสดงผล {0} และ {1} และ {2}",
    "แสดงผลลัพธ์ {0}, {1}, {2}",
)

COMPLAINT = "ยังไม่ได้แสดงผลลัพธ์อย่างชัดเจน"


def build_answer(problem_id, display_line, names=None, skip_calc=None):
    thai, items = SPEC[problem_id]
    names = names or [name for name, _ in items]
    lines = ["1. เริ่มต้น", f"2. รับค่า {thai}"]
    number = 3

    for index, (_, factor) in enumerate(items):
        if skip_calc is not None and index == skip_calc:
            continue

        lines.append(f"{number}. คำนวณ {names[index]} = {thai} × {factor}")
        number += 1

    lines.append(f"{number}. {display_line.format(*names)}")
    lines.append(f"{number + 1}. จบ")

    return "\n".join(lines)


class FakeLlm:
    def __init__(self, level="GOOD", **overrides):
        self.payload = {
            "response_type": "ALGORITHM_ANSWER",
            "understanding_level": level,
            "feedback": "คุณเข้าใจโจทย์ได้ดี",
            "strength": "มีขั้นตอนครบ",
            "improvement": "",
            "progress": "",
            "next_action": "CONTINUE" if level == "GOOD" else "HINT",
        }
        self.payload.update(overrides)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return json.dumps(self.payload, ensure_ascii=False)


def evaluate(problem_id, answer, level="GOOD", verify=True, **overrides):
    problem = get_problem(problem_id)
    llm = FakeLlm(level, **overrides)
    kwargs = {"verify_facts": True} if verify else {}

    result = srs.evaluate_student_response(
        "LG02", problem["situation"], answer, llm,
        [], None, None, problem["output"], problem["model_answer"],
        **kwargs
    )

    return result, llm


def base_prompt(problem_id, answer):
    problem = get_problem(problem_id)

    return srs.build_evaluation_prompt(
        "LG02", problem["situation"], answer.strip(), [], None, None,
        problem["output"], problem["model_answer"]
    )


def read_log():
    path = srs.DEBUG_EVAL_LOG_PATH

    if not os.path.exists(path):
        return []

    with open(path, encoding="utf-8") as file:
        return [json.loads(line) for line in file]


# ----------------------------------------------------------------------
# ตัวตรวจขั้น Output
# ----------------------------------------------------------------------

class OutputStatusTest(unittest.TestCase):

    def test_every_display_form_passes_for_p01_p02_p03(self):
        for problem_id in SPEC:
            expected = get_problem(problem_id)["output"]

            for form in DISPLAY_FORMS:
                with self.subTest(problem=problem_id, form=form):
                    answer = build_answer(problem_id, form)

                    self.assertTrue(srs.output_step_status(answer, expected))

    def test_the_reported_p01_answer(self):
        answer = (
            "1. เริ่มต้น\n2. รับค่า จำนวนชุด\n"
            "3. คำนวณ notebook = จำนวนชุด x 1\n"
            "4. คำนวณ pen = จำนวนชุด x 1\n"
            "5. คำนวณ folder = จำนวนชุด x 1\n"
            "6. แสดงผล notebook pen folder\n7. จบ"
        )

        self.assertTrue(
            srs.output_step_status(answer, get_problem("P01")["output"])
        )

    def test_names_do_not_need_to_match_the_problem_wording(self):
        # Output ของโจทย์คือ "จำนวนสมุดทั้งหมด..." แต่ผู้เรียนใช้ a/b/c ก็ผ่าน
        answer = build_answer(
            "P01", "แสดงผล {0} {1} {2}", names=["a", "b", "c"]
        )

        self.assertTrue(
            srs.output_step_status(answer, get_problem("P01")["output"])
        )

    def test_thai_result_names_pass(self):
        answer = (
            "1. เริ่มต้น\n2. รับค่า จำนวนชุด\n"
            "3. คำนวณ สมุดทั้งหมด = จำนวนชุด × 1\n"
            "4. คำนวณ ปากกาทั้งหมด = จำนวนชุด × 1\n"
            "5. คำนวณ แฟ้มทั้งหมด = จำนวนชุด × 1\n"
            "6. แสดงผล สมุดทั้งหมด ปากกาทั้งหมด แฟ้มทั้งหมด\n7. จบ"
        )

        self.assertTrue(
            srs.output_step_status(answer, get_problem("P01")["output"])
        )

    def test_glued_steps_on_one_line_pass(self):
        answer = (
            "1. เริ่มต้น 2. รับค่า n 3. คำนวณ a = n × 1 4. คำนวณ b = n × 2 "
            "5. คำนวณ c = n × 3 6. แสดงผล a b c 7. จบ"
        )

        self.assertTrue(
            srs.output_step_status(answer, get_problem("P01")["output"])
        )

    def test_a_result_variable_missing_from_the_display_does_not_pass(self):
        for problem_id in SPEC:
            expected = get_problem(problem_id)["output"]

            for form in ("แสดงผล {0} {1}", "แสดง {0}", "แสดงค่า {0} {2}"):
                with self.subTest(problem=problem_id, form=form):
                    answer = build_answer(problem_id, form)

                    self.assertFalse(
                        srs.output_step_status(answer, expected)
                    )

    def test_fewer_computed_values_than_the_expected_output_do_not_pass(self):
        # คำนวณและแสดงแค่ 2 ค่า แต่ Output ของโจทย์มี 3 รายการ
        answer = build_answer(
            "P01", "แสดงผล {0} {1}", skip_calc=2
        )

        self.assertFalse(
            srs.output_step_status(answer, get_problem("P01")["output"])
        )

    def test_intermediate_value_not_displayed_does_not_pass(self):
        answer = (
            "1. เริ่มต้น\n2. รับค่า pages, price\n"
            "3. คำนวณ subtotal = pages × price\n"
            "4. คำนวณ cost = subtotal - 10\n5. แสดงค่า cost\n6. จบ"
        )

        self.assertFalse(
            srs.output_step_status(answer, get_problem("P04")["output"])
        )

    def test_no_display_step_or_display_not_at_step_start_does_not_pass(self):
        expected = get_problem("P01")["output"]
        no_display = build_answer("P01", "บันทึก {0} {1} {2}")
        mid_step = build_answer("P01", "ทำงานแล้วแสดงผล {0} {1} {2}")

        self.assertFalse(srs.output_step_status(no_display, expected))
        self.assertFalse(srs.output_step_status(mid_step, expected))

    def test_no_computed_variable_does_not_pass(self):
        answer = (
            "1. เริ่มต้น\n2. รับค่า คะแนน\n3. ถ้า คะแนน ≥ 70 แสดง อนุญาต "
            "มิฉะนั้น แสดง ไม่อนุญาต\n4. จบ"
        )

        self.assertFalse(
            srs.output_step_status(answer, get_problem("P14")["output"])
        )

    def test_constants_are_not_computed_variables(self):
        answer = (
            "1. เริ่มต้น\n2. กำหนด total = 0, count = 0\n3. รับค่า n\n"
            "4. แสดง n\n5. จบ"
        )

        self.assertFalse(
            srs.output_step_status(answer, get_problem("P07")["output"])
        )

    def test_loop_answer_must_display_every_computed_variable(self):
        loop = (
            "1. เริ่มต้น\n2. total = 0, count = 0\n3. รับค่า n\n"
            "4. ทำซ้ำขณะ n ≠ -1\n   4.1 total = total + n\n"
            "   4.2 count = count + 1\n   4.3 รับค่า n ใหม่\n"
            "5. {display}\n6. จบ"
        )
        expected = get_problem("P07")["output"]

        self.assertTrue(srs.output_step_status(
            loop.format(display="แสดง total, count"), expected
        ))
        self.assertFalse(srs.output_step_status(
            loop.format(display="แสดง total"), expected
        ))

    def test_all_models_of_the_bank(self):
        expected = {
            "P01": True, "P02": True, "P03": True, "P04": True, "P05": True,
            "P06": True, "P07": True, "P08": True, "P09": True,
            "P10": False, "P11": True, "P12": True, "P13": True,
            "P14": False, "P15": True,
        }

        for number in range(1, 16):
            problem_id = f"P{number:02d}"
            problem = get_problem(problem_id)

            with self.subTest(problem=problem_id):
                self.assertEqual(
                    srs.output_step_status(
                        problem["model_answer"], problem["output"]
                    ),
                    expected[problem_id],
                )


class RuleCheckPrintStepTest(unittest.TestCase):
    """"พิมพ์" ที่ขึ้นต้นขั้น นับเป็นขั้นแสดงผลในกฎขาดแสดงผล/จบ"""

    def test_print_step_counts_as_the_output_step(self):
        for line in ("4. พิมพ์ a b c", "4. ให้พิมพ์ a", "พิมพ์ a"):
            with self.subTest(line=line):
                answer = f"1. เริ่มต้น\n2. รับค่า n\n3. คำนวณ a = n × 1\n{line}\n5. จบ"

                self.assertNotIn(
                    "output", srs.find_missing_required_components(answer)
                )

    def test_print_inside_a_name_does_not_count(self):
        answer = (
            "1. เริ่มต้น\n2. รับค่า จำนวนหน้าที่พิมพ์\n"
            "3. คำนวณ cost = จำนวนหน้าที่พิมพ์ × 2\n4. จบ"
        )

        self.assertIn("output", srs.find_missing_required_components(answer))

    def test_existing_keywords_still_work(self):
        self.assertEqual(
            srs.find_missing_required_components("1. เริ่มต้น 2. แสดง a 3. จบ"),
            [],
        )
        self.assertEqual(
            srs.find_missing_required_components("1. เริ่มต้น 2. รับค่า a"),
            ["จบ", "output"],
        )


# ----------------------------------------------------------------------
# แจ้ง Typhoon ท้าย prompt
# ----------------------------------------------------------------------

def facts_of(problem_id, answer, numeric_condition=None):
    problem = get_problem(problem_id)

    return srs.detect_verified_facts(
        answer, problem["output"], numeric_condition, True
    )


class OutputPromptTest(unittest.TestCase):

    def test_note_text(self):
        self.assertIn(
            "ขั้น Output ตรวจแล้วว่าครบ ห้ามวิจารณ์เรื่องการแสดงผล",
            srs.FACT_NOTE_LINES["output"],
        )

    def test_verified_answers_get_the_verified_note_appended_only(self):
        for problem_id in SPEC:
            for form in DISPLAY_FORMS:
                with self.subTest(problem=problem_id, form=form):
                    answer = build_answer(problem_id, form)

                    _, llm = evaluate(problem_id, answer)

                    facts = facts_of(problem_id, answer)
                    self.assertIn("output", facts)
                    self.assertEqual(
                        llm.prompts,
                        [base_prompt(problem_id, answer)
                         + srs.build_verified_note(facts)],
                    )

    def test_note_does_not_claim_output_when_it_is_not_verified(self):
        for form in ("แสดงผล {0} {1}", "แสดง {0}"):
            answer = build_answer("P01", form)

            _, llm = evaluate("P01", answer)

            facts = facts_of("P01", answer)
            self.assertNotIn("output", facts)
            self.assertNotIn(srs.FACT_NOTE_LINES["output"], llm.prompts[0])
            self.assertEqual(
                llm.prompts,
                [base_prompt("P01", answer) + srs.build_verified_note(facts)],
            )

    def test_default_call_without_verify_facts_is_unchanged(self):
        answer = build_answer("P01", "แสดงผล {0} {1} {2}")

        result, llm = evaluate("P01", answer, verify=False)

        self.assertEqual(llm.prompts, [base_prompt("P01", answer)])
        self.assertNotIn("verified_facts", result)

    def test_debug_problems_never_get_the_note(self):
        problem = get_problem("P12")
        llm = FakeLlm("GOOD", matches_model_answer=True)
        bug_info = {
            "problem_id": "P12", "bug_type": problem["bug_type"],
            "bug_location": problem["bug_location"],
            "buggy_algorithm": problem["buggy_algorithm"],
        }

        result = srs.evaluate_student_response(
            "LG05", problem["situation"], problem["model_answer"], llm,
            [], None, None, problem["output"], problem["model_answer"],
            bug_info=bug_info, verify_facts=True,
        )

        self.assertNotIn("หมายเหตุจากการตรวจด้วยโค้ด", llm.prompts[0])
        self.assertNotIn("verified_facts", result)

    def test_one_note_lists_every_verified_fact_in_order(self):
        answer = (
            "1. เริ่มต้น\n2. รับค่า sets, price\n3. คำนวณ cost = sets × price\n"
            "4. ถ้า sets ตั้งแต่ 5 ชุด\n   cost = cost - 15\n"
            "5. แสดงค่า cost\n6. จบ"
        )
        problem = get_problem("P05")
        llm = FakeLlm("GOOD")
        numeric = {
            "problem_id": "P05", "op": "≥", "number": 5, "check": True,
        }

        srs.evaluate_student_response(
            "LG02", problem["situation"], answer, llm,
            [], None, None, problem["output"], problem["model_answer"],
            numeric_condition=numeric, verify_facts=True,
        )

        facts = srs.detect_verified_facts(
            answer, problem["output"], numeric, True
        )
        self.assertEqual(
            facts,
            ["start", "input", "calculation", "output", "end", "boundary"],
        )
        self.assertEqual(
            llm.prompts,
            [base_prompt("P05", answer) + srs.build_verified_note(facts)],
        )
        note = llm.prompts[0]
        positions = [
            note.index(srs.FACT_NOTE_LINES[key]) for key in facts
        ]
        self.assertEqual(positions, sorted(positions))


# ----------------------------------------------------------------------
# กรองฟีดแบ็ก "ยังไม่ได้แสดงผล"
# ----------------------------------------------------------------------

class OutputFilterTest(unittest.TestCase):

    ANSWER = build_answer("P01", "แสดงผล {0} {1} {2}")

    def test_the_reported_contradiction_is_resolved(self):
        result, _ = evaluate(
            "P01", self.ANSWER, level="PARTIAL",
            feedback="คุณเข้าใจว่าต้องรับค่าและคำนวณ",
            strength="มีการแสดงผลลัพธ์ครบทุกตัว",
            improvement=COMPLAINT,
        )

        self.assertEqual(result["improvement"], "")
        self.assertEqual(result["strength"], "มีการแสดงผลลัพธ์ครบทุกตัว")
        self.assertEqual(result["understanding_level"], "PARTIAL")
        self.assertTrue(result["output_verified"])
        self.assertTrue(result["output_text_removed"])

    def test_each_complaint_phrase_is_dropped_in_every_field(self):
        for phrase in (
            COMPLAINT, "ไม่ได้แสดงผลลัพธ์", "ไม่มีการแสดงผล",
            "ขาดขั้นแสดงผล", "ยังไม่ได้แสดงค่า", "ไม่ได้ระบุขั้นตอนแสดงผล",
            "การแสดงผลยังไม่ชัดเจน", "Output ไม่ครบ", "ผลลัพธ์ไม่ชัดเจน",
            "ยังขาดการแสดงผลลัพธ์", "ไม่พบขั้นตอนแสดงผล",
        ):
            for field in ("feedback", "strength", "improvement"):
                with self.subTest(phrase=phrase, field=field):
                    result, _ = evaluate(
                        "P01", self.ANSWER, level="GOOD",
                        **{field: f"ทำได้ดี\n{phrase}"}
                    )

                    self.assertEqual(result[field], "ทำได้ดี")

    def test_positive_or_unrelated_text_is_kept_exactly(self):
        text = (
            "แสดงผลได้ชัดเจน\nคำนวณถูกขั้นตอน\n"
            "การแสดงผลครบถ้วน ไม่ได้ใช้ตัวแปรซ้ำ"
        )

        result, _ = evaluate("P01", self.ANSWER, level="GOOD", feedback=text)

        self.assertEqual(result["feedback"], text)
        self.assertFalse(result["output_text_removed"])

    def test_real_typhoon_criticisms_of_a_print_step_are_dropped(self):
        improvement = (
            "คุณยังไม่ได้ระบุอย่างชัดเจนว่าข้อมูลที่แสดงผลนั้นคืออะไร "
            "โดยเฉพาะอย่างยิ่ง คุณพิมพ์แค่ 'notebook pen folder' "
            "ซึ่งไม่ชัดเจนว่าเป็นค่าที่คำนวณได้"
        )
        answer = build_answer("P01", "พิมพ์ {0} {1} {2}")

        result, _ = evaluate(
            "P01", answer, level="PARTIAL", improvement=improvement,
        )

        self.assertEqual(result["improvement"], "")
        self.assertTrue(result["output_verified_but_yellow"])

    def test_format_complaints_in_the_improvement_field_are_dropped(self):
        for text in (
            "คุณได้แสดงผลลัพธ์ด้วยคำว่า 'พิมพ์ notebook pen folder' "
            "แต่โจทย์ต้องการให้แสดงผลลัพธ์ในรูปแบบที่ชัดเจน",
            "คุณยังไม่ได้ระบุชัดเจนว่าขั้นตอนการแสดงผล (Output) "
            "นั้นตรงกับที่โจทย์ต้องการหรือไม่",
            "ลองพิจารณาใหม่ว่าข้อความที่พิมพ์ออกมาควรระบุชื่ออย่างไร",
        ):
            with self.subTest(text=text):
                result, _ = evaluate(
                    "P01", self.ANSWER, level="PARTIAL", improvement=text
                )

                self.assertEqual(result["improvement"], "")

    def test_critical_output_sentences_in_feedback_are_dropped(self):
        result, _ = evaluate(
            "P01", self.ANSWER, level="PARTIAL",
            feedback=(
                "คุณเข้าใจว่าต้องรับจำนวนชุดและคำนวณ\n"
                "อย่างไรก็ตาม ยังมีองค์ประกอบที่ยังไม่ชัดเจนในขั้นตอน Output"
            ),
        )

        self.assertEqual(result["feedback"], "คุณเข้าใจว่าต้องรับจำนวนชุดและคำนวณ")

    def test_improvement_about_other_things_is_kept(self):
        for text in (
            "คุณยังไม่ได้ใช้ค่าต่อชุดของสมุดในการคำนวณ",
            "ลองตรวจว่าผลลัพธ์ที่ได้ถูกไหมเมื่อจำนวนชุดเป็น 0",
        ):
            with self.subTest(text=text):
                result, _ = evaluate(
                    "P01", self.ANSWER, level="PARTIAL", improvement=text
                )

                self.assertEqual(result["improvement"], text)
                self.assertNotIn("output_verified_but_yellow", result)

    def test_yellow_feedback_emptied_gets_a_neutral_sentence(self):
        result, _ = evaluate(
            "P01", self.ANSWER, level="PARTIAL", feedback=COMPLAINT,
        )

        self.assertEqual(
            result["feedback"], srs.NORMAL_PRAISE_NEUTRAL_FEEDBACK
        )

    def test_not_applied_when_the_output_is_not_verified(self):
        answer = build_answer("P01", "แสดงผล {0} {1}")

        result, _ = evaluate(
            "P01", answer, level="PARTIAL", improvement=COMPLAINT
        )

        self.assertEqual(result["improvement"], COMPLAINT)
        self.assertFalse(result["output_verified"])

    def test_not_applied_without_verify_facts(self):
        result, _ = evaluate(
            "P01", self.ANSWER, level="PARTIAL", improvement=COMPLAINT,
            verify=False,
        )

        self.assertEqual(result["improvement"], COMPLAINT)

    def test_level_is_never_changed_by_the_filter(self):
        for level in ("GOOD", "PARTIAL", "NEEDS_IMPROVEMENT"):
            result, _ = evaluate(
                "P01", self.ANSWER, level=level, improvement=COMPLAINT
            )

            self.assertEqual(result["understanding_level"], level)


# ----------------------------------------------------------------------
# log output_verified_but_yellow
# ----------------------------------------------------------------------

class OutputYellowLogTest(unittest.TestCase):

    ANSWER = build_answer("P01", "แสดงผล {0} {1} {2}")

    def test_reported_case_is_flagged_logged_and_not_upgraded(self):
        result, llm = evaluate(
            "P01", self.ANSWER, level="PARTIAL",
            feedback=COMPLAINT, strength="", improvement=COMPLAINT,
        )

        self.assertTrue(result["output_verified_but_yellow"])
        self.assertTrue(result["verified_but_yellow"])
        self.assertEqual(result["understanding_level"], "PARTIAL")
        self.assertEqual(result["next_action"], "HINT")
        lines = read_log()
        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertEqual(line["event"], "verified_but_yellow")
        self.assertIs(line["output_verified_but_yellow"], True)
        self.assertIn("output", line["verified_facts"])
        self.assertEqual(line["level"], "PARTIAL")
        self.assertTrue(line["text_removed"]["output"])
        self.assertEqual(line["student_answer"], self.ANSWER.strip())
        self.assertEqual(line["improvement"], "")
        self.assertEqual(line["raw_response"], llm(""))
        self.assertIn("timestamp", line)

    def test_generic_yellow_is_logged_even_without_output_text(self):
        result, _ = evaluate(
            "P01", self.ANSWER, level="PARTIAL", improvement=""
        )

        self.assertTrue(result["output_verified_but_yellow"])
        self.assertFalse(read_log()[0]["text_removed"]["output"])

    def test_a_specific_other_reason_is_not_flagged(self):
        result, _ = evaluate(
            "P01", self.ANSWER, level="PARTIAL",
            improvement="คุณยังไม่ได้ใช้ค่าต่อชุดของสมุดในการคำนวณ",
        )

        self.assertNotIn("verified_but_yellow", result)
        self.assertEqual(read_log(), [])

    def test_good_red_and_unrequested_cases_are_not_logged(self):
        cases = {
            "good": evaluate("P01", self.ANSWER)[0],
            "red": evaluate(
                "P01", self.ANSWER, level="NEEDS_IMPROVEMENT"
            )[0],
            "no_verify_flag": evaluate(
                "P01", self.ANSWER, level="PARTIAL", verify=False
            )[0],
        }

        for label, result in cases.items():
            with self.subTest(case=label):
                self.assertNotIn("verified_but_yellow", result)

        self.assertEqual(read_log(), [])

    def test_unverified_output_does_not_set_the_output_flag(self):
        # แสดงไม่ครบ: Output ยืนยันไม่ได้ แต่ข้ออื่น (เริ่มต้น/รับค่า/คำนวณ/จบ) ยังยืนยัน
        result, _ = evaluate(
            "P01", build_answer("P01", "แสดงผล {0} {1}"),
            level="PARTIAL", improvement="",
        )

        self.assertNotIn("output_verified_but_yellow", result)
        self.assertNotIn("output", result["verified_facts"])
        line = read_log()[0]
        self.assertNotIn("output_verified_but_yellow", line)
        self.assertIs(line["end_verified_but_yellow"], True)

    def test_p02_and_p03_are_logged_too(self):
        for problem_id in ("P02", "P03"):
            evaluate(
                problem_id, build_answer(problem_id, "แสดง {0}, {1}, {2}"),
                level="PARTIAL", improvement="",
            )

        lines = read_log()
        self.assertEqual(
            [line["event"] for line in lines], ["verified_but_yellow"] * 2
        )
        self.assertTrue(all("output" in line["verified_facts"] for line in lines))

    def test_unwritable_log_does_not_break_the_evaluation(self):
        with patch.object(srs, "DEBUG_EVAL_LOG_PATH", ROOT):
            result, _ = evaluate(
                "P01", self.ANSWER, level="PARTIAL", improvement=""
            )

        self.assertTrue(result["output_verified_but_yellow"])


# ----------------------------------------------------------------------
# main.py: ส่ง verify_facts เฉพาะโจทย์ปกติ + การ์ดที่ผู้เรียนเห็น
# ----------------------------------------------------------------------

class _Channel:
    def __init__(self, sent):
        self.sent = sent

    async def send(self, text=None, **kwargs):
        self.sent.append(text or "")
        return _Message(None, self, "")


class _Author:
    id = 9801
    bot = False

    def __str__(self):
        return "tester#9801"


class _Message:
    def __init__(self, author, channel, content):
        self.author = author
        self.channel = channel
        self.content = content

    async def delete(self):
        pass


class _Ctx:
    def __init__(self, sent):
        self.author = _Author()
        self.sent = sent

    async def send(self, text=None, **kwargs):
        self.sent.append(text or "")


class MainWiringTest(unittest.TestCase):

    def setUp(self):
        main.pending_learning_sessions.clear()
        self.sent = []
        self.ctx = _Ctx(self.sent)
        self.message = _Message(self.ctx.author, _Channel(self.sent), "")
        self.patches = [
            patch.object(main, "is_registered", lambda uid: True),
            patch.object(main, "get_student_id", lambda uid: "S-9801"),
            patch.object(
                main, "add_learning_log", lambda **kw: {"session_id": "t"}
            ),
            patch.object(main, "update_learning_log", lambda **kw: None),
            patch.object(main, "add_hint_usage", lambda **kw: None),
            patch.object(main, "add_metacognitive_response", lambda **kw: None),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in self.patches:
            patcher.stop()
        main.pending_learning_sessions.clear()

    def _submit(self, problem_id, answer, fake=None, **fake_overrides):
        asyncio.run(
            main._start_problem_algorithm_session(
                self.ctx, get_problem(problem_id)
            )
        )
        session = main.pending_learning_sessions[self.ctx.author.id]
        session["phase"] = "ALGORITHM_ANSWER"
        self.sent.clear()
        self.message.content = answer
        calls = []

        def fake_evaluate(*args, **kwargs):
            calls.append(kwargs)
            return {
                "success": True, "understanding_level": "PARTIAL",
                "response_type": "ALGORITHM_ANSWER", "feedback": "f",
                "strength": "", "improvement": "", "progress": "",
                "next_action": "HINT",
            }

        if fake is None:
            with patch.object(main, "evaluate_student_response", fake_evaluate):
                asyncio.run(main.on_message(self.message))
        else:
            with patch.object(main, "ask_evaluation", fake):
                asyncio.run(main.on_message(self.message))

        return calls, "\n".join(self.sent)

    def test_normal_problems_ask_for_output_verification(self):
        for problem_id in ("P01", "P05", "P14"):
            with self.subTest(problem=problem_id):
                main.pending_learning_sessions.clear()

                calls, _ = self._submit(
                    problem_id, "1. เริ่มต้น 2. แสดง x 3. จบ"
                )

                self.assertIs(calls[0].get("verify_facts"), True)

    def test_debug_problems_do_not(self):
        for problem_id in ("P10", "P11", "P12"):
            with self.subTest(problem=problem_id):
                main.pending_learning_sessions.clear()

                calls, _ = self._submit(
                    problem_id, "1. เริ่มต้น 2. แสดง x 3. จบ"
                )

                self.assertNotIn("verify_facts", calls[0])

    def test_the_reported_p01_card_has_no_missing_output_complaint(self):
        answer = build_answer("P01", "แสดงผล {0} {1} {2}")

        calls, card = self._submit(
            "P01", answer,
            fake=FakeLlm(
                "PARTIAL", feedback=COMPLAINT,
                strength="มีการแสดงผลลัพธ์ครบทุกตัว", improvement=COMPLAINT,
            ),
        )

        # P01-P03: ตัวตรวจยืนยันครบทุกข้อ -> ยกระดับเป็น 🟢 (ดู test_auto_green.py)
        self.assertIn("🟢", card)
        self.assertNotIn("🟡", card)
        self.assertNotIn("ยังไม่ได้แสดงผล", card)
        self.assertIn(srs.AUTO_GREEN_FEEDBACK, card)


if __name__ == "__main__":
    unittest.main()
