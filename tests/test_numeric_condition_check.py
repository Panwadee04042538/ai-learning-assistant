"""
ทดสอบตัวตรวจขอบเงื่อนไขตัวเลขของโจทย์ปกติที่เฉลยมีเงื่อนไขตัวเลขเดียว
(P04, P05, P06, P14) และตัวกรองคำชมของการ์ด 🟡/🔴

เคสที่มาของงาน: P05 เฉลยคือ "ถ้า sets ≥ 5" แต่ผู้เรียนเขียน "ถ้า จำนวนชุดเอกสาร > 5"
บอตให้ 🟢 และชมว่าจัดการเงื่อนไขถูกต้อง

- ไม่แตะ prompt ประเมิน (มีเทสต์เทียบ prompt ทุกตัวอักษร)
- ไม่กระทบโจทย์ debug (P10-P12)
- ทุกอย่างใช้ mock แทน Typhoon

วิธีรัน (จากโฟลเดอร์หลักของโปรเจกต์):
    python -m unittest tests.test_numeric_condition_check -v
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


# ----------------------------------------------------------------------
# ตัวช่วย
# ----------------------------------------------------------------------

PRAISE_FEEDBACK = "คุณจัดการเงื่อนไขการลดราคาได้อย่างถูกต้อง ตรงกับเป้าหมายของโจทย์"
PRAISE_STRENGTH = "มีการจัดการเงื่อนไขการลดราคาอย่างถูกต้อง"

# (ชื่อตัวแปรในเฉลย, ชื่อไทย, ตัวเลข, หน่วย)
SPEC = {
    "P04": ("pages", "จำนวนหน้า", 20, "หน้า"),
    "P05": ("sets", "จำนวนชุดเอกสาร", 5, "ชุด"),
    "P06": ("items", "จำนวนอุปกรณ์", 3, "ชิ้น"),
    "P14": ("score", "คะแนนกิจกรรม", 70, "คะแนน"),
}

NUMERIC_PROBLEM_IDS = ("P04", "P05", "P06", "P14")


class FakeLlm:
    def __init__(self, level="GOOD", **overrides):
        self.payload = {
            "response_type": "ALGORITHM_ANSWER",
            "understanding_level": level,
            "feedback": PRAISE_FEEDBACK,
            "strength": PRAISE_STRENGTH,
            "improvement": "",
            "progress": "",
            "next_action": "CONTINUE" if level == "GOOD" else "HINT",
        }
        self.payload.update(overrides)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return json.dumps(self.payload, ensure_ascii=False)


def numeric_condition_for(problem_id, check=True):
    cond = srs.extract_single_numeric_condition(
        get_problem(problem_id)["model_answer"]
    )

    return {
        "problem_id": problem_id, "op": cond[0], "number": cond[1],
        "check": check,
    }


def with_condition(problem_id, condition_text):
    """เปลี่ยนบรรทัด 'ถ้า ...' ของเฉลยเป็นเงื่อนไขที่กำหนด (ส่วนอื่นเหมือนเฉลย)"""
    out = []

    for line in get_problem(problem_id)["model_answer"].split("\n"):
        if "ถ้า" in line:
            prefix = re.match(r"\s*\d*\.?\s*", line).group(0)
            line = prefix + "ถ้า " + condition_text

        out.append(line)

    return "\n".join(out)


def evaluate(problem_id, answer, level="GOOD", numeric=True, check=True,
             **overrides):
    problem = get_problem(problem_id)
    llm = FakeLlm(level, **overrides)
    kwargs = (
        {"numeric_condition": numeric_condition_for(problem_id, check)}
        if numeric else {}
    )

    result = srs.evaluate_student_response(
        "LG02", problem["situation"], answer, llm,
        [], None, None, problem["output"], problem["model_answer"],
        **kwargs
    )

    return result, llm


# ----------------------------------------------------------------------
# การดึงเงื่อนไขและเทียบเงื่อนไข
# ----------------------------------------------------------------------

class ExtractionTest(unittest.TestCase):

    def test_symbols_and_thai_words(self):
        cases = {
            "ถ้า sets ≥ 5": ("≥", 5),
            "ถ้า sets >= 5": ("≥", 5),
            "ถ้า sets > 4": (">", 4),
            "ถ้า sets <= 4": ("≤", 4),
            "ถ้า sets < 5": ("<", 5),
            "ถ้า จำนวนชุดเอกสาร  > 5 ชุด": (">", 5),
            "ถ้า จำนวนชุดเอกสาร มากกว่าหรือเท่ากับ 5 ชุด": ("≥", 5),
            "ถ้า จำนวนชุดเอกสาร ไม่น้อยกว่า 5": ("≥", 5),
            "ถ้า จำนวนชุดเอกสาร ตั้งแต่ 5 ชุดขึ้นไป": ("≥", 5),
            "ถ้า จำนวนชุดเอกสาร 5 ชุดขึ้นไป": ("≥", 5),
            "ถ้า จำนวนชุดเอกสาร เกิน 5": (">", 5),
            "ถ้า จำนวนชุดเอกสาร มากกว่า 5": (">", 5),
            "ถ้า น้ำหนัก ไม่เกิน 2": ("≤", 2),
            "ถ้า น้ำหนัก น้อยกว่า 2": ("<", 2),
            "ถ้า น้ำหนัก ต่ำกว่า 2": ("<", 2),
            "ถ้า จำนวนชุดเอกสาร≥5": ("≥", 5),
            "3. ถ้า sets ≥ 5 ลดค่าส่ง 15 บาท": ("≥", 5),
        }

        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(
                    srs.extract_single_numeric_condition(text), expected
                )

    def test_unclear_forms_are_not_extracted(self):
        for text in (
            "",
            None,
            "1. เริ่มต้น 2. แสดงค่า 3. จบ",
            "ถ้า sets = 5",
            "ถ้า ลูกค้าเป็นสมาชิก",
            "ถ้า sets ≥ 5 และ sets < 100",
            "ถ้า sets ≥ 5\nถ้า price > 10",
            "ถ้า sets ≥ 5 ลด 15\nถ้า price > 10\nถ้าไม่ใช่ ให้คิดตามจริง",
        ):
            with self.subTest(text=text):
                self.assertIsNone(srs.extract_single_numeric_condition(text))

    def test_else_variant_does_not_count_as_a_second_condition(self):
        text = "ถ้า sets ≥ 5\n  ลด 15\nแต่ถ้าไม่\n  ไม่ลด"

        self.assertEqual(
            srs.extract_single_numeric_condition(text), ("≥", 5)
        )

    def test_condition_on_a_glued_single_line(self):
        text = "1. เริ่มต้น 2. รับค่า sets 3. ถ้า sets > 5 cost = cost - 15 4. แสดงค่า cost 5. จบ"

        self.assertEqual(
            srs.extract_single_numeric_condition(text), (">", 5)
        )

    def test_relations(self):
        model = ("≥", 5)

        for student, expected in (
            (("≥", 5), "equivalent"),
            ((">", 4), "equivalent"),
            (("≥", 5), "equivalent"),
            ((">", 5), "different"),
            (("≥", 6), "different"),
            (("≥", 4), "different"),
            (("<", 5), "negated"),
            (("≤", 4), "negated"),
            (("≤", 5), "different"),
        ):
            with self.subTest(student=student):
                self.assertEqual(
                    srs.numeric_condition_relation(student, model), expected
                )

    def test_all_15_models_extract_as_expected_and_match_themselves(self):
        expected = {
            "P04": ("≥", 20), "P05": ("≥", 5), "P06": ("≥", 3),
            "P10": ("≤", 2), "P14": ("≥", 70),
        }

        for number in range(1, 16):
            problem_id = f"P{number:02d}"
            model = get_problem(problem_id)["model_answer"]
            condition = srs.extract_single_numeric_condition(model)

            with self.subTest(problem=problem_id):
                self.assertEqual(condition, expected.get(problem_id))

                if condition:
                    self.assertEqual(
                        srs.numeric_condition_relation(condition, condition),
                        "equivalent",
                    )


ELSE_THAI = {
    "P04": "จำนวนหน้าที่พิมพ์", "P05": "จำนวนชุดเอกสาร",
    "P06": "จำนวนอุปกรณ์", "P14": "คะแนนกิจกรรม",
}

# ตัวบอกทางเลือกฝั่งตรงข้ามที่ต้องไม่ถูกนับเป็นเงื่อนไขที่สอง
ELSE_MARKERS = (
    "ถ้าไม่ใช่", "ถ้าไม่", "มิฉะนั้น", "ไม่เช่นนั้น", "แต่ถ้าไม่",
    "otherwise", "else",
)


def else_answer(problem_id, condition, marker, layout="own_line"):
    """คำตอบที่มีทั้งฝั่งเงื่อนไขและฝั่งตรงข้าม (3.1 ... <marker> 3.2 ...)
    layout: own_line = marker อยู่บรรทัดเดียว / inline = marker นำหน้า 3.2
            บรรทัดเดียวกัน / glued = เขียนต่อกันบรรทัดเดียวทั้งคำตอบ"""
    thai = ELSE_THAI[problem_id]

    if layout == "glued":
        return (
            f"1. เริ่มต้น 2. รับค่า {thai} และ ราคาต่อหน่วย "
            f"3. ถ้า {thai} {condition} "
            f"3.1 คำนวณ cost = {thai} × ราคาต่อหน่วย แล้วลดราคา "
            f"{marker} 3.2 คำนวณ cost = {thai} × ราคาต่อหน่วย "
            "4. แสดงค่า cost 5. จบ"
        )

    head = (
        "1. เริ่มต้น\n"
        f"2. รับค่า {thai} และ ราคาต่อหน่วย\n"
        f"3. ถ้า {thai} {condition}\n"
        f"   3.1 คำนวณ cost = {thai} × ราคาต่อหน่วย แล้วลดราคา\n"
    )
    tail = "4. แสดงค่า cost\n5. จบ"
    otherwise = f"3.2 คำนวณ cost = {thai} × ราคาต่อหน่วย\n"

    if layout == "inline":
        return head + f"   {marker} {otherwise}" + tail

    return head + f"   {marker}\n   {otherwise}" + tail


ELSE_LAYOUTS = ("own_line", "inline", "glued")


class ElseBranchTest(unittest.TestCase):
    """ทางเลือกฝั่งตรงข้าม (else) ต้องไม่ถูกนับเป็นเงื่อนไขที่สอง"""

    def test_extraction_ignores_the_else_branch(self):
        for marker in ELSE_MARKERS:
            for layout in ELSE_LAYOUTS:
                with self.subTest(marker=marker, layout=layout):
                    answer = else_answer(
                        "P04", "มากกว่า 20 หน้า", marker, layout
                    )

                    self.assertEqual(
                        srs.extract_single_numeric_condition(answer),
                        (">", 20),
                    )

    def test_the_reported_p04_answer_is_extracted(self):
        answer = (
            "1. เริ่มต้น\n2. รับค่าจำนวนหน้าที่พิมพ์ และราคาพิมพ์ต่อหน้า\n"
            "3. ถ้า จำนวนหน้าที่พิมพ์ มากกว่า 20 หน้า\n"
            "   3.1 ค่าบริการ = จำนวนหน้า × ราคา - 10\n"
            "ถ้าไม่ใช่\n"
            "   3.2 ค่าบริการ = จำนวนหน้า × ราคา\n"
            "4. แสดงค่าบริการ\n5. จบ"
        )

        self.assertEqual(
            srs.extract_single_numeric_condition(answer), (">", 20)
        )

    def test_else_markers_with_a_spaced_condition_op_are_not_confused(self):
        # "ถ้า ไม่น้อยกว่า 20" (เว้นวรรค) คือเงื่อนไข ไม่ใช่ตัวบอก else
        self.assertEqual(
            srs.extract_single_numeric_condition(
                "ถ้า pages ไม่น้อยกว่า 20\nลด 10\nมิฉะนั้น\nไม่ลด"
            ),
            ("≥", 20),
        )

    # (1) ผิดขอบ -> ต้องถูกจับ ไม่ใช่ 🟢
    def test_wrong_boundary_with_else_is_not_green(self):
        for problem_id in NUMERIC_PROBLEM_IDS:
            var, thai, n, unit = SPEC[problem_id]

            for layout in ELSE_LAYOUTS:
                with self.subTest(problem=problem_id, layout=layout):
                    result, _ = evaluate(
                        problem_id,
                        else_answer(
                            problem_id, f"มากกว่า {n} {unit}", "ถ้าไม่ใช่",
                            layout
                        ),
                    )

                    self.assertEqual(result["understanding_level"], "PARTIAL")
                    self.assertTrue(result["numeric_edge_mismatch"])
                    self.assertEqual(
                        result["improvement"], srs.NUMERIC_EDGE_IMPROVEMENT
                    )

    # (2) ถูก -> ต้องผ่าน
    def test_correct_boundary_with_else_passes(self):
        for problem_id in NUMERIC_PROBLEM_IDS:
            var, thai, n, unit = SPEC[problem_id]

            for condition in (
                f"ตั้งแต่ {n} {unit}ขึ้นไป",
                f"มากกว่าหรือเท่ากับ {n}",
                f"{n} {unit}ขึ้นไป",
            ):
                for layout in ELSE_LAYOUTS:
                    with self.subTest(
                        problem=problem_id, condition=condition, layout=layout
                    ):
                        result, _ = evaluate(
                            problem_id,
                            else_answer(
                                problem_id, condition, "ถ้าไม่ใช่", layout
                            ),
                        )

                        self.assertEqual(result["understanding_level"], "GOOD")
                        self.assertEqual(result["feedback"], PRAISE_FEEDBACK)
                        self.assertNotIn("numeric_edge_mismatch", result)

    # (3) ตัวบอก else แบบอื่น ๆ
    def test_every_else_marker_behaves_the_same(self):
        for problem_id in NUMERIC_PROBLEM_IDS:
            var, thai, n, unit = SPEC[problem_id]

            for marker in ELSE_MARKERS:
                for layout in ELSE_LAYOUTS:
                    with self.subTest(
                        problem=problem_id, marker=marker, layout=layout
                    ):
                        wrong, _ = evaluate(
                            problem_id,
                            else_answer(
                                problem_id, f"มากกว่า {n} {unit}", marker,
                                layout
                            ),
                        )
                        right, _ = evaluate(
                            problem_id,
                            else_answer(
                                problem_id, f"ตั้งแต่ {n} {unit}ขึ้นไป", marker,
                                layout
                            ),
                        )

                        self.assertEqual(
                            wrong["understanding_level"], "PARTIAL"
                        )
                        self.assertEqual(right["understanding_level"], "GOOD")

    # (4) เงื่อนไขจริง 2 ข้อขึ้นไป -> ข้าม guard เหมือนเดิม
    def _two_condition_answer(self, problem_id, first_op, marker):
        var, thai, n, unit = SPEC[problem_id]

        return (
            "1. เริ่มต้น\n"
            f"2. รับค่า {thai} และ จำนวนสำเนา\n"
            f"3. ถ้า {thai} {first_op} {n}\n"
            "   3.1 ลดราคา 10\n"
            "4. ถ้า จำนวนสำเนา >= 5\n"
            "   4.1 ลดราคาอีก 5\n"
            f"{marker}\n"
            "   4.2 ไม่ลดเพิ่ม\n"
            "5. แสดงค่า cost\n6. จบ"
        )

    def test_two_real_conditions_are_not_extracted(self):
        for problem_id in NUMERIC_PROBLEM_IDS:
            for marker in ("ถ้าไม่ใช่", "มิฉะนั้น"):
                with self.subTest(problem=problem_id, marker=marker):
                    answer = self._two_condition_answer(
                        problem_id, "≥", marker
                    )

                    self.assertIsNone(
                        srs.extract_single_numeric_condition(answer)
                    )

    def test_two_real_conditions_skip_the_guard(self):
        for problem_id in NUMERIC_PROBLEM_IDS:
            # แม้เงื่อนไขแรกผิดขอบ (>) ก็ต้องปล่อยให้ Typhoon ตัดสิน
            for first_op in ("≥", ">"):
                with self.subTest(problem=problem_id, op=first_op):
                    result, _ = evaluate(
                        problem_id,
                        self._two_condition_answer(
                            problem_id, first_op, "ถ้าไม่ใช่"
                        ),
                    )

                    self.assertEqual(result["understanding_level"], "GOOD")
                    self.assertNotIn("numeric_edge_mismatch", result)

    def test_xy_conditions_example(self):
        answer = (
            "ถ้า x >= 20\n   ลด 10\nถ้า y >= 5\n   ลด 5\nถ้าไม่ใช่\n   ไม่ลด"
        )

        self.assertIsNone(srs.extract_single_numeric_condition(answer))

    def test_two_conditions_after_else_are_still_two_conditions(self):
        answer = "ถ้า x >= 20\n  ลด 10\nถ้าไม่ใช่\n  ถ้า x >= 10\n    ลด 5"

        self.assertIsNone(srs.extract_single_numeric_condition(answer))


def glued_answer(problem_id, condition_text, single_line=False):
    """คำตอบจริงของผู้เรียนที่เขียนติดกันไม่มีวรรค: "<เงื่อนไข>ให้คำนวณดังนี้3.1 ...
    ถ้าไม่ใช่3.2 ..." (เหมือนข้อความ (ก) (ข) ที่รายงานของ P04)"""
    thai = ELSE_THAI[problem_id]
    step3 = (
        f"3. ถ้า {thai} {condition_text}"
        f"3.1 ราคาที่ต้องจ่าย = ({thai} x รับค่าราคาต่อหน่วย) - 10 "
        "ถ้าไม่ใช่"
        f"3.2 ราคาที่ต้องจ่าย = ({thai} x รับค่าราคาต่อหน่วย)"
    )
    steps = [
        "1. เริ่มต้น",
        f"2. รับค่า ราคาต่อหน่วย,{thai}",
        step3,
        "4. แสดงผล ราคาที่ต้องจ่าย",
        "5. จบ",
    ]

    return (" " if single_line else "\n").join(steps)


def glued_conditions(n, unit):
    """(ข้อความเงื่อนไขติดกับคำถัดไป, ควรถูกหรือไม่)"""
    return [
        (f"ตั้งแต่ {n} {unit}ขึ้นไปให้คำนวณดังนี้", True),     # (ก)
        (f"ตั้งแต่ {n} {unit}ให้คำนวณดังนี้", True),            # (ข)
        (f"ตั้งแต่{n}{unit}ขึ้นไปให้คำนวณดังนี้", True),
        (f"ตั้งแต่ {n} ขึ้นไปให้คำนวณดังนี้", True),
        (f"{n} {unit}ขึ้นไปให้คำนวณดังนี้", True),
        (f"มากกว่าหรือเท่ากับ {n}ให้คำนวณดังนี้", True),
        (f"มากกว่าหรือเท่ากับ{n}{unit}ให้คำนวณ", True),
        (f"ไม่น้อยกว่า {n} {unit}ให้คำนวณดังนี้", True),
        (f"≥ {n}ให้คำนวณดังนี้", True),
        (f">= {n}ให้คำนวณดังนี้", True),
        (f"> {n - 1}ให้คำนวณดังนี้", True),
        (f"มากกว่า {n} {unit}ให้คำนวณดังนี้", False),
        (f"มากกว่า{n}{unit}ให้คำนวณ", False),
        (f"เกิน {n} {unit}ให้คำนวณดังนี้", False),
        (f"> {n}ให้คำนวณดังนี้", False),
        (f"ตั้งแต่ {n + 1} {unit}ขึ้นไปให้คำนวณดังนี้", False),
    ]


class GluedAnswersTest(unittest.TestCase):
    """เงื่อนไขที่เขียนติดกับคำถัดไป/เลขข้อ ต้องดึงได้และตัดสินถูกต้อง"""

    def test_the_two_reported_p04_answers(self):
        for label, condition in (
            ("ก", "ตั้งแต่ 20 หน้าขึ้นไปให้คำนวณดังนี้"),
            ("ข", "ตั้งแต่ 20 หน้าให้คำนวณดังนี้"),
        ):
            for single_line in (False, True):
                with self.subTest(case=label, single_line=single_line):
                    answer = glued_answer("P04", condition, single_line)
                    student = srs.extract_single_numeric_condition(answer)

                    self.assertEqual(student, ("≥", 20))
                    self.assertEqual(
                        srs.numeric_condition_relation(student, ("≥", 20)),
                        "equivalent",
                    )

    def test_since_n_means_greater_or_equal_with_or_without_unit_or_up(self):
        for text in (
            "ถ้า จำนวนหน้า ตั้งแต่ 20",
            "ถ้า จำนวนหน้า ตั้งแต่ 20 หน้า",
            "ถ้า จำนวนหน้า ตั้งแต่ 20 หน้าขึ้นไป",
            "ถ้า จำนวนหน้า ตั้งแต่ 20ขึ้นไป",
            "ถ้า จำนวนหน้า ตั้งแต่20หน้าให้คำนวณ",
            "ถ้าจำนวนหน้าตั้งแต่20หน้าขึ้นไปให้คำนวณดังนี้3.1 ลด 10",
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    srs.extract_single_numeric_condition(text), ("≥", 20)
                )

    def test_glued_correct_and_wrong_forms_for_every_numeric_problem(self):
        for problem_id in NUMERIC_PROBLEM_IDS:
            var, thai, n, unit = SPEC[problem_id]

            for condition, correct in glued_conditions(n, unit):
                for single_line in (False, True):
                    with self.subTest(
                        problem=problem_id, condition=condition,
                        single_line=single_line,
                    ):
                        result, _ = evaluate(
                            problem_id,
                            glued_answer(problem_id, condition, single_line),
                        )

                        if correct:
                            self.assertEqual(
                                result["understanding_level"], "GOOD"
                            )
                            self.assertNotIn("numeric_edge_mismatch", result)
                            self.assertTrue(
                                result["numeric_boundary_verified"]
                            )
                        else:
                            self.assertEqual(
                                result["understanding_level"], "PARTIAL"
                            )
                            self.assertTrue(result["numeric_edge_mismatch"])

    def test_wrong_boundary_glued_to_the_next_word_is_still_caught(self):
        result, _ = evaluate(
            "P04", glued_answer("P04", "มากกว่า 20 หน้าให้คำนวณดังนี้")
        )

        self.assertEqual(result["understanding_level"], "PARTIAL")
        self.assertEqual(result["improvement"], srs.NUMERIC_EDGE_IMPROVEMENT)

    def test_glued_marker_after_the_number_does_not_hide_a_second_if(self):
        answer = glued_answer(
            "P04", "ตั้งแต่ 20 หน้าขึ้นไปให้คำนวณดังนี้"
        ).replace("4. แสดงผล", "3.3 ถ้า จำนวนสำเนา >= 5 ลดอีก 5\n4. แสดงผล")

        self.assertIsNone(srs.extract_single_numeric_condition(answer))


class BoundaryVerifiedPromptTest(unittest.TestCase):
    """ยืนยันค่าขอบแล้ว -> แจ้ง Typhoon ท้าย prompt (กรณีอื่น prompt เหมือนเดิม)"""

    def _base_prompt(self, problem_id, answer):
        problem = get_problem(problem_id)

        return srs.build_evaluation_prompt(
            "LG02", problem["situation"], answer.strip(), [], None, None,
            problem["output"], problem["model_answer"]
        )

    BOUNDARY_NOTE = srs.build_verified_note(["boundary"])

    def test_note_text(self):
        self.assertIn(
            "เงื่อนไขของผู้เรียนตรงกับค่าขอบแล้ว ห้ามขอให้ตรวจเงื่อนไข/ค่าขอบนี้อีก "
            "ห้ามอธิบายความหมาย >= หรือ >",
            self.BOUNDARY_NOTE,
        )
        self.assertNotIn("ขั้นเริ่มต้น", self.BOUNDARY_NOTE)

    def test_verified_answers_get_the_note_appended_only(self):
        for problem_id in NUMERIC_PROBLEM_IDS:
            var, thai, n, unit = SPEC[problem_id]

            for condition in (
                f"ตั้งแต่ {n} {unit}ขึ้นไปให้คำนวณดังนี้",
                f"ตั้งแต่ {n} {unit}ให้คำนวณดังนี้",
                f"> {n - 1}ให้คำนวณดังนี้",
            ):
                with self.subTest(problem=problem_id, condition=condition):
                    answer = glued_answer(problem_id, condition)

                    _, llm = evaluate(problem_id, answer)

                    self.assertEqual(
                        llm.prompts,
                        [
                            self._base_prompt(problem_id, answer)
                            + self.BOUNDARY_NOTE
                        ],
                    )

    def test_note_never_states_the_number_or_the_operator(self):
        for number in ("20", "5", "3", "70"):
            self.assertNotRegex(
                self.BOUNDARY_NOTE,
                rf"(?<!\d){number}(?!\d)",
            )

    def test_other_cases_leave_the_prompt_untouched(self):
        cases = {
            "ผิดขอบ": glued_answer("P05", "มากกว่า 5 ชุดให้คำนวณดังนี้"),
            "สลับกิ่ง": glued_answer("P05", "< 5 ชุดให้คำนวณดังนี้"),
            "ไม่ชัด": glued_answer("P05", "เป็นสมาชิกให้คำนวณดังนี้"),
            "สองเงื่อนไข": (
                glued_answer("P05", "ตั้งแต่ 5 ชุดขึ้นไปให้คำนวณดังนี้")
                + "\nถ้า สำเนา >= 5 ลดอีก"
            ),
        }

        for label, answer in cases.items():
            with self.subTest(case=label):
                _, llm = evaluate("P05", answer)

                self.assertEqual(
                    llm.prompts, [self._base_prompt("P05", answer)]
                )

    def test_check_disabled_or_no_condition_leaves_the_prompt_untouched(self):
        answer = glued_answer("P05", "ตั้งแต่ 5 ชุดขึ้นไปให้คำนวณดังนี้")

        _, disabled = evaluate("P05", answer, check=False)
        _, none = evaluate("P05", answer, numeric=False)

        self.assertEqual(disabled.prompts, [self._base_prompt("P05", answer)])
        self.assertEqual(none.prompts, [self._base_prompt("P05", answer)])

    def test_debug_problems_never_get_the_note(self):
        problem = get_problem("P10")
        llm = FakeLlm("GOOD", matches_model_answer=True)
        bug_info = {
            "problem_id": "P10", "bug_type": problem["bug_type"],
            "bug_location": problem["bug_location"],
            "buggy_algorithm": problem["buggy_algorithm"],
        }

        with patch.object(srs, "_append_debug_eval_log", lambda entry: None):
            srs.evaluate_student_response(
                "LG05", problem["situation"], problem["model_answer"], llm,
                [], None, None, problem["output"], problem["model_answer"],
                bug_info=bug_info,
                numeric_condition={"op": "≤", "number": 2, "check": True},
            )

        self.assertNotIn(
            "หมายเหตุจากการตรวจด้วยโค้ด", llm.prompts[0]
        )


class BoundaryTalkFilterTest(unittest.TestCase):
    """ยืนยันค่าขอบแล้ว: ข้อความที่ยังพูดถึงค่าขอบ/ความหมาย >= > ถูกตัดทิ้ง"""

    REAL_IMPROVEMENT = (
        "ลองตรวจสอบว่าเงื่อนไข 'ตั้งแต่ 20 หน้า' หมายถึงมากกว่าหรือเท่ากับ "
        "20 หน้า หรือไม่ และดูว่าผลลัพธ์ที่ได้ตรงกับโจทย์หรือไม่"
    )

    def _verified(self, level="PARTIAL", **overrides):
        return evaluate(
            "P04",
            glued_answer("P04", "ตั้งแต่ 20 หน้าขึ้นไปให้คำนวณดังนี้"),
            level=level, **overrides
        )[0]

    def test_the_reported_typhoon_improvement_is_removed(self):
        result = self._verified(improvement=self.REAL_IMPROVEMENT)

        self.assertEqual(result["improvement"], "")
        self.assertTrue(result["numeric_boundary_verified"])
        self.assertEqual(result["understanding_level"], "PARTIAL")

    def test_yellow_card_keeps_a_neutral_feedback(self):
        result = self._verified(
            feedback="คุณใช้เงื่อนไข ตั้งแต่ 20 หน้า ได้ถูกต้อง",
            improvement=self.REAL_IMPROVEMENT,
        )

        self.assertEqual(
            result["feedback"], srs.NORMAL_PRAISE_NEUTRAL_FEEDBACK
        )

    def test_only_boundary_sentences_are_dropped(self):
        result = self._verified(
            "GOOD",
            feedback=(
                "คุณรับค่าได้ครบ\nพิมพ์เกิน 20 หน้าลดราคา\nแสดงผลชัดเจน"
            ),
            strength="มีขั้นตอนเริ่มต้นและจบ\nใช้ >= 20 ตรวจจำนวนหน้า",
            improvement="",
        )

        self.assertEqual(result["feedback"], "คุณรับค่าได้ครบ\nแสดงผลชัดเจน")
        self.assertEqual(result["strength"], "มีขั้นตอนเริ่มต้นและจบ")
        self.assertEqual(result["understanding_level"], "GOOD")

    def test_good_feedback_that_is_all_about_the_boundary_is_emptied(self):
        result = self._verified(
            "GOOD", feedback="คุณใช้เงื่อนไขพิมพ์เกิน 20 หน้า"
        )

        self.assertEqual(result["feedback"], "")
        self.assertEqual(result["understanding_level"], "GOOD")

    def test_each_boundary_phrase_is_dropped(self):
        for phrase in (
            "เงื่อนไข ≥ 20 หน้า", "เงื่อนไข >= 20 หน้า", "เงื่อนไข > 19",
            "มากกว่าหรือเท่ากับ", "น้อยกว่า 20", "เท่ากับ 20 พอดี",
            "ตั้งแต่ 20 หน้า", "20 หน้าขึ้นไป", "ไม่เกิน 19 หน้า",
            "ลองดูค่าขอบ", "ลองดูกรณีขอบ", "ตรวจตัวเลขในเงื่อนไข",
            "ลองไล่ค่าที่ติดกับตัวเลข", "ตรวจที่ 20 หน้า",
        ):
            with self.subTest(phrase=phrase):
                result = self._verified("GOOD", improvement=phrase)

                self.assertEqual(result["improvement"], "")

    def test_unrelated_text_is_kept_exactly(self):
        text = "คุณเขียนขั้นตอนครบแล้ว\nตั้งแต่เริ่มต้นจนจบทำได้ชัดเจน\nส่วนลด 200 บาท"

        result = self._verified("GOOD", feedback=text)

        self.assertEqual(result["feedback"], text)

    def test_not_applied_when_the_boundary_is_not_verified(self):
        talk = "ลองตรวจว่ามากกว่าหรือเท่ากับ 5 หรือไม่"
        unclear = glued_answer("P05", "เป็นสมาชิกให้คำนวณดังนี้")

        result, _ = evaluate(
            "P05", unclear, level="PARTIAL", improvement=talk
        )

        # ตัวกรองค่าขอบไม่ทำงาน ; ประโยคที่บอกเกณฑ์ถูกตัดโดยตัวกันเฉลยแทน
        self.assertNotIn("numeric_boundary_verified", result)
        self.assertEqual(result["improvement"], srs.REVIEW_PART_DEFAULT)

    def test_filter_runs_for_every_numeric_problem(self):
        for problem_id in NUMERIC_PROBLEM_IDS:
            var, thai, n, unit = SPEC[problem_id]
            result, _ = evaluate(
                problem_id,
                glued_answer(problem_id, f"ตั้งแต่ {n} {unit}ให้คำนวณดังนี้"),
                level="PARTIAL",
                improvement=f"ลองตรวจว่า ตั้งแต่ {n} หมายถึงมากกว่าหรือเท่ากับ {n}",
            )

            with self.subTest(problem=problem_id):
                self.assertEqual(result["improvement"], "")


class SinceFormsTest(unittest.TestCase):
    """"ตั้งแต่ N [หน่วย] [ขึ้นไป]" เท่ากับ >= N เสมอ ไม่ว่ามี "ขึ้นไป" หรือไม่"""

    def test_since_forms_are_greater_or_equal_20(self):
        for text in (
            "ถ้า จำนวนหน้า ตั้งแต่ 20 หน้า",
            "ถ้า จำนวนหน้า ตั้งแต่ 20 หน้าขึ้นไป",
            "ถ้า จำนวนหน้า ตั้งแต่ 20 ชิ้น",
            "ถ้า จำนวนอุปกรณ์ ตั้งแต่ 20 ชิ้นขึ้นไป",
            "ถ้า จำนวนหน้า ตั้งแต่ 20",
            "ถ้า จำนวนหน้า ตั้งแต่ 20 ขึ้นไป",
            "ถ้าจำนวนหน้า ตั้งแต่ 20 หน้า",
            "ถ้าจำนวนหน้าตั้งแต่20หน้า",
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    srs.extract_single_numeric_condition(text), ("≥", 20)
                )

    def test_p04_since_20_forms_all_pass_the_guard(self):
        for condition in (
            "ตั้งแต่ 20 หน้า", "ตั้งแต่ 20 หน้าขึ้นไป", "ตั้งแต่ 20 ชิ้น",
            "ตั้งแต่ 20", "ตั้งแต่ 20 ขึ้นไป",
        ):
            with self.subTest(condition=condition):
                answer = with_condition("P04", f"จำนวนหน้าที่พิมพ์ {condition}")

                student = srs.extract_single_numeric_condition(answer)
                result, _ = evaluate("P04", answer)

                self.assertEqual(student, ("≥", 20))
                self.assertEqual(result["understanding_level"], "GOOD")
                self.assertTrue(result["numeric_boundary_verified"])
                self.assertNotIn("numeric_edge_mismatch", result)

    def test_since_n_forms_pass_the_guard_for_p04_p05_p06(self):
        for problem_id in ("P04", "P05", "P06"):
            var, thai, n, unit = SPEC[problem_id]

            for condition in (
                f"ตั้งแต่ {n} {unit}",
                f"ตั้งแต่ {n} {unit}ขึ้นไป",
                f"ตั้งแต่ {n}",
                f"ตั้งแต่ {n} ชิ้น",
            ):
                with self.subTest(problem=problem_id, condition=condition):
                    answer = with_condition(problem_id, f"{thai} {condition}")

                    result, _ = evaluate(problem_id, answer)

                    self.assertEqual(
                        srs.extract_single_numeric_condition(answer),
                        ("≥", n),
                    )
                    self.assertEqual(result["understanding_level"], "GOOD")
                    self.assertTrue(result["numeric_boundary_verified"])

    def test_p06_since_20_items_is_an_unit_agnostic_ge_20_but_wrong_for_p06(self):
        # หน่วย (ชิ้น) ไม่มีผลต่อตัวดำเนินการ: ตั้งแต่ 20 ชิ้น = >= 20
        # แต่เกณฑ์ของ P06 คือ 3 จึงผิดขอบ (ถูกจับ) ไม่ใช่เพราะหน่วย
        answer = with_condition("P06", "จำนวนอุปกรณ์ ตั้งแต่ 20 ชิ้น")

        self.assertEqual(
            srs.extract_single_numeric_condition(answer), ("≥", 20)
        )

        result, _ = evaluate("P06", answer)

        self.assertEqual(result["understanding_level"], "PARTIAL")
        self.assertTrue(result["numeric_edge_mismatch"])


class BoundaryVerifiedButYellowTest(unittest.TestCase):
    """ยืนยันค่าขอบถูก แต่ Typhoon ตอบ 🟡 โดยไม่เหลือเหตุผลเฉพาะเจาะจง -> log ไว้
    (ไม่ยกระดับเป็น 🟢)"""

    REAL_IMPROVEMENT = BoundaryTalkFilterTest.REAL_IMPROVEMENT

    def _answer_b(self):
        return glued_answer("P04", "ตั้งแต่ 20 หน้าให้คำนวณดังนี้")

    def _lines(self):
        path = srs.DEBUG_EVAL_LOG_PATH

        if not os.path.exists(path):
            return []

        with open(path, encoding="utf-8") as file:
            return [json.loads(line) for line in file]

    def test_reported_case_is_flagged_and_logged_but_not_upgraded(self):
        result, llm = evaluate(
            "P04", self._answer_b(), level="PARTIAL",
            feedback="คุณเข้าใจว่าต้องมีการรับข้อมูลนำเข้าและการประมวลผล",
            strength="",
            improvement=self.REAL_IMPROVEMENT,
        )

        self.assertTrue(result["boundary_verified_but_yellow"])
        self.assertEqual(result["understanding_level"], "PARTIAL")
        self.assertEqual(result["next_action"], "HINT")
        lines = self._lines()
        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertEqual(line["event"], "verified_but_yellow")
        self.assertEqual(line["verified_facts"], ["boundary"])
        self.assertIs(line["boundary_verified_but_yellow"], True)
        self.assertEqual(line["problem_id"], "P04")
        self.assertEqual(line["level"], "PARTIAL")
        self.assertTrue(line["text_removed"]["boundary"])
        self.assertEqual(line["student_answer"], self._answer_b().strip())
        self.assertEqual(line["improvement"], "")
        self.assertEqual(line["raw_response"], llm(""))
        self.assertIn("timestamp", line)

    def test_generic_yellow_without_boundary_talk_is_logged_too(self):
        result, _ = evaluate(
            "P04", self._answer_b(), level="PARTIAL", improvement="",
        )

        self.assertTrue(result["boundary_verified_but_yellow"])
        self.assertFalse(self._lines()[0]["text_removed"]["boundary"])

    def test_a_specific_other_reason_is_not_flagged(self):
        result, _ = evaluate(
            "P04", self._answer_b(), level="PARTIAL",
            improvement="คุณยังไม่ได้แสดงผลลัพธ์สุดท้ายอย่างชัดเจน",
        )

        self.assertNotIn("boundary_verified_but_yellow", result)
        self.assertEqual(self._lines(), [])
        self.assertEqual(
            result["improvement"],
            "คุณยังไม่ได้แสดงผลลัพธ์สุดท้ายอย่างชัดเจน",
        )

    def test_good_results_are_not_logged(self):
        result, _ = evaluate("P04", self._answer_b())

        self.assertEqual(result["understanding_level"], "GOOD")
        self.assertNotIn("boundary_verified_but_yellow", result)
        self.assertEqual(self._lines(), [])

    def test_red_results_are_not_logged(self):
        result, _ = evaluate(
            "P04", self._answer_b(), level="NEEDS_IMPROVEMENT",
            improvement="",
        )

        self.assertNotIn("boundary_verified_but_yellow", result)
        self.assertEqual(self._lines(), [])

    def test_unverified_boundaries_are_not_logged(self):
        cases = {
            "ผิดขอบ": glued_answer("P04", "มากกว่า 20 หน้าให้คำนวณดังนี้"),
            "สลับกิ่ง": glued_answer("P04", "< 20 หน้าให้คำนวณดังนี้"),
            "ไม่ชัด": glued_answer("P04", "เป็นสมาชิกให้คำนวณดังนี้"),
        }

        for label, answer in cases.items():
            with self.subTest(case=label):
                result, _ = evaluate(
                    "P04", answer, level="PARTIAL", improvement=""
                )

                self.assertNotIn("boundary_verified_but_yellow", result)
                self.assertEqual(self._lines(), [])

    def test_disabled_check_is_not_logged(self):
        result, _ = evaluate(
            "P04", self._answer_b(), level="PARTIAL", improvement="",
            check=False,
        )

        self.assertNotIn("boundary_verified_but_yellow", result)
        self.assertEqual(self._lines(), [])

    def test_every_numeric_problem_is_logged_with_its_own_id(self):
        for problem_id in NUMERIC_PROBLEM_IDS:
            var, thai, n, unit = SPEC[problem_id]
            evaluate(
                problem_id,
                with_condition(problem_id, f"{thai} ตั้งแต่ {n} {unit}"),
                level="PARTIAL", improvement="",
            )

        self.assertEqual(
            [line["problem_id"] for line in self._lines()],
            list(NUMERIC_PROBLEM_IDS),
        )

    def test_debug_problems_are_never_logged_this_way(self):
        problem = get_problem("P10")
        llm = FakeLlm("PARTIAL", matches_model_answer=True, improvement="")
        bug_info = {
            "problem_id": "P10", "bug_type": problem["bug_type"],
            "bug_location": problem["bug_location"],
            "buggy_algorithm": problem["buggy_algorithm"],
        }

        result = srs.evaluate_student_response(
            "LG05", problem["situation"], problem["model_answer"], llm,
            [], None, None, problem["output"], problem["model_answer"],
            bug_info=bug_info,
            numeric_condition={
                "problem_id": "P10", "op": "≤", "number": 2, "check": True,
            },
        )

        self.assertNotIn("boundary_verified_but_yellow", result)
        events = [line.get("event") for line in self._lines()]
        self.assertNotIn("boundary_verified_but_yellow", events)

    def test_unwritable_log_does_not_break_the_evaluation(self):
        with patch.object(srs, "DEBUG_EVAL_LOG_PATH", ROOT):
            result, _ = evaluate(
                "P04", self._answer_b(), level="PARTIAL", improvement=""
            )

        self.assertTrue(result["boundary_verified_but_yellow"])
        self.assertEqual(result["understanding_level"], "PARTIAL")

    def test_the_reported_answer_a_with_typhoon_green_is_untouched(self):
        result, _ = evaluate(
            "P04", glued_answer("P04", "ตั้งแต่ 20 หน้าขึ้นไปให้คำนวณดังนี้")
        )

        self.assertEqual(result["understanding_level"], "GOOD")
        self.assertEqual(self._lines(), [])


# ----------------------------------------------------------------------
# P05 ตามที่ระบุ
# ----------------------------------------------------------------------

class P05Test(unittest.TestCase):

    def _answer(self, condition_text):
        return with_condition("P05", condition_text)

    def test_greater_than_5_is_demoted(self):
        result, _ = evaluate("P05", self._answer("จำนวนชุดเอกสาร > 5"))

        self.assertEqual(result["understanding_level"], "PARTIAL")
        self.assertEqual(result["next_action"], "HINT")
        self.assertTrue(result["numeric_edge_mismatch"])

    def test_correct_versions_pass_untouched(self):
        for condition in (
            "sets ≥ 5",
            "sets > 4",
            "จำนวนชุดเอกสาร >= 5",
            "จำนวนชุดเอกสาร 5 ชุดขึ้นไป",
            "จำนวนชุดเอกสาร ตั้งแต่ 5 ชุดขึ้นไป",
            "จำนวนชุดเอกสาร มากกว่าหรือเท่ากับ 5 ชุด",
            "จำนวนชุดเอกสาร ไม่น้อยกว่า 5",
        ):
            with self.subTest(condition=condition):
                result, _ = evaluate("P05", self._answer(condition))

                self.assertEqual(result["understanding_level"], "GOOD")
                self.assertEqual(result["feedback"], PRAISE_FEEDBACK)
                self.assertEqual(result["strength"], PRAISE_STRENGTH)
                self.assertNotIn("numeric_edge_mismatch", result)

    def test_other_wrong_boundaries_are_demoted(self):
        for condition in (
            "sets > 5", "จำนวนชุดเอกสาร เกิน 5", "sets ≥ 6", "sets ≥ 4",
            "จำนวนชุดเอกสาร มากกว่า 5 ชุด",
        ):
            with self.subTest(condition=condition):
                result, _ = evaluate("P05", self._answer(condition))

                self.assertEqual(result["understanding_level"], "PARTIAL")

    def test_branch_swapped_version_is_left_to_typhoon(self):
        for condition in ("sets < 5", "sets ≤ 4", "จำนวนชุดเอกสาร น้อยกว่า 5"):
            with self.subTest(condition=condition):
                result, _ = evaluate("P05", self._answer(condition))

                self.assertEqual(result["understanding_level"], "GOOD")
                self.assertNotIn("numeric_edge_mismatch", result)

    def test_real_student_answer_from_the_report_is_demoted(self):
        answer = (
            "1.เริ่มต้น\n2.รับค่าจำนวนชุดเอกสาร,ราคาส่ง\n"
            "3.ถ้า จำนวนชุดเอกสาร  > 5 ชุด\n"
            "   3.1 ให้คำนวณ  ค่าจัดส่งสุทธิ = จำนวนชุดเอกสาร x ราคาส่ง\n"
            "   3.2 ค่าจัดส่งสุทธิ - 15\nมิฉะนั้น\n"
            "   3.3 ค่าจัดส่งสุทธิ  = จำนวนชุดเอกสาร x ราคาส่ง\n"
            "4.แสดงค่าจัดส่งสุทธิ\n5.จบ"
        )

        result, _ = evaluate("P05", answer)

        self.assertEqual(result["understanding_level"], "PARTIAL")
        self.assertNotIn("ถูกต้อง", result["feedback"] + result["strength"])


class FlaggedCardTest(unittest.TestCase):

    def test_flagged_good_result_uses_neutral_text_and_hint(self):
        result, _ = evaluate("P05", with_condition("P05", "sets > 5"))

        self.assertEqual(result["feedback"], srs.DEBUG_MISMATCH_FEEDBACK)
        self.assertEqual(result["strength"], srs.DEBUG_MISMATCH_STRENGTH)
        self.assertEqual(result["improvement"], srs.NUMERIC_EDGE_IMPROVEMENT)
        self.assertEqual(
            result["improvement"],
            "ลองไล่ค่าที่ติดกับตัวเลขในเงื่อนไข "
            "แล้วดูว่าผลตรงกับที่โจทย์ต้องการหรือไม่",
        )

    def test_hint_never_reveals_the_edge_number_or_condition_shape(self):
        for problem_id in NUMERIC_PROBLEM_IDS:
            var, thai, number, unit = SPEC[problem_id]
            result, _ = evaluate(
                problem_id, with_condition(problem_id, f"{var} > {number}")
            )
            shown = (
                result["feedback"] + result["strength"] + result["improvement"]
            )

            with self.subTest(problem=problem_id):
                self.assertNotRegex(shown, r"\d")
                for symbol in ("≥", "≤", "<", ">", "="):
                    self.assertNotIn(symbol, shown)
                self.assertNotIn("เท่ากับ", shown)

    def test_typhoon_text_never_reaches_the_flagged_good_card(self):
        result, _ = evaluate(
            "P05", with_condition("P05", "sets > 5"),
            feedback="ควรใช้ ≥ 5 แทน > 5", improvement="เปลี่ยนเป็น ≥ 5",
        )

        shown = result["feedback"] + result["strength"] + result["improvement"]
        self.assertNotIn("≥", shown)
        self.assertNotIn("5", shown)

    def test_flagged_partial_result_keeps_level_and_gets_hint(self):
        result, _ = evaluate(
            "P05", with_condition("P05", "sets > 5"), level="PARTIAL",
            feedback=PRAISE_FEEDBACK, strength=PRAISE_STRENGTH,
        )

        self.assertEqual(result["understanding_level"], "PARTIAL")
        self.assertEqual(result["improvement"], srs.NUMERIC_EDGE_IMPROVEMENT)
        self.assertNotIn("ถูกต้อง", result["feedback"] + result["strength"])

    def test_flagged_needs_improvement_is_not_raised(self):
        result, _ = evaluate(
            "P05", with_condition("P05", "sets > 5"),
            level="NEEDS_IMPROVEMENT",
        )

        self.assertEqual(result["understanding_level"], "NEEDS_IMPROVEMENT")


# ----------------------------------------------------------------------
# P04 / P06 / P14
# ----------------------------------------------------------------------

class OtherNumericProblemsTest(unittest.TestCase):

    def test_correct_wrong_and_swapped_versions(self):
        for problem_id in ("P04", "P06", "P14"):
            var, thai, n, unit = SPEC[problem_id]
            correct = [
                f"{var} ≥ {n}", f"{var} >= {n}", f"{var} > {n - 1}",
                f"{thai} มากกว่าหรือเท่ากับ {n} {unit}",
                f"{thai} {n} {unit}ขึ้นไป",
            ]
            swapped = [f"{var} < {n}", f"{var} ≤ {n - 1}"]
            wrong = [
                f"{var} > {n}", f"{thai} เกิน {n}", f"{var} ≥ {n + 1}",
                f"{var} ≥ {n - 1}",
            ]

            for group, items, expected in (
                ("correct", correct, "GOOD"),
                ("swapped", swapped, "GOOD"),
                ("wrong", wrong, "PARTIAL"),
            ):
                for condition in items:
                    with self.subTest(
                        problem=problem_id, group=group, condition=condition
                    ):
                        result, _ = evaluate(
                            problem_id, with_condition(problem_id, condition)
                        )

                        self.assertEqual(
                            result["understanding_level"], expected
                        )

    def test_one_sample_per_problem_from_the_brief(self):
        # P04: พิมพ์ครบ 20 หน้าพอดีต้องได้ส่วนลด / P06: 3 ชิ้นพอดี / P14: 70 พอดี
        for problem_id, wrong in (
            ("P04", "pages > 20"), ("P06", "items > 3"), ("P14", "score > 70"),
        ):
            with self.subTest(problem=problem_id):
                result, _ = evaluate(
                    problem_id, with_condition(problem_id, wrong)
                )

                self.assertEqual(result["understanding_level"], "PARTIAL")


# ----------------------------------------------------------------------
# เมื่อดึงไม่ชัด -> ปล่อยให้ Typhoon
# ----------------------------------------------------------------------

class UnclearCasesTest(unittest.TestCase):

    def test_unclear_answers_are_left_untouched_at_good(self):
        model = get_problem("P05")["model_answer"]
        unclear = {
            "ไม่มีเงื่อนไขตัวเลข": with_condition("P05", "ลูกค้าเป็นสมาชิก"),
            "เท่ากับ": with_condition("P05", "sets = 5"),
            "หลายเงื่อนไขในบรรทัด": with_condition(
                "P05", "sets ≥ 5 และ sets < 100"
            ),
            "หลาย ถ้า": model + "\nถ้า sets > 100 ลดเพิ่ม",
        }

        for label, answer in unclear.items():
            with self.subTest(case=label):
                result, _ = evaluate("P05", answer)

                self.assertEqual(result["understanding_level"], "GOOD")
                self.assertEqual(result["feedback"], PRAISE_FEEDBACK)
                self.assertNotIn("numeric_edge_mismatch", result)


# ----------------------------------------------------------------------
# ตัวกรองคำชมของ 🟡/🔴
# ----------------------------------------------------------------------

class PraiseFilterTest(unittest.TestCase):

    def test_praise_is_removed_from_yellow_and_red_cards(self):
        for level in ("PARTIAL", "NEEDS_IMPROVEMENT"):
            with self.subTest(level=level):
                result, _ = evaluate(
                    "P05", with_condition("P05", "sets ≥ 5"), level=level
                )

                self.assertEqual(
                    result["feedback"], srs.NORMAL_PRAISE_NEUTRAL_FEEDBACK
                )
                # ช่องจุดแข็งที่มีแต่คำชมความถูกต้อง ถูกตัดทิ้งทั้งช่อง
                self.assertEqual(result["strength"], "")

    def test_neutral_feedback_does_not_claim_completeness(self):
        self.assertNotIn("ครบ", srs.NORMAL_PRAISE_NEUTRAL_FEEDBACK)
        self.assertIsNone(
            srs._DEBUG_PRAISE_PATTERN.search(
                srs.NORMAL_PRAISE_NEUTRAL_FEEDBACK
            )
        )

    def test_structure_praise_is_kept_in_strength(self):
        result, _ = evaluate(
            "P05", with_condition("P05", "sets ≥ 5"), level="PARTIAL",
            strength=(
                "มีขั้นตอนเริ่มต้นและรับค่า\n"
                "มีการจัดการเงื่อนไขการลดราคาอย่างถูกต้อง\n"
                "มีขั้นตอนแสดงผลและจบ"
            ),
        )

        self.assertEqual(
            result["strength"],
            "มีขั้นตอนเริ่มต้นและรับค่า\nมีขั้นตอนแสดงผลและจบ",
        )

    def test_clean_text_is_kept_exactly(self):
        result, _ = evaluate(
            "P05", with_condition("P05", "sets ≥ 5"), level="PARTIAL",
            feedback="ลองทบทวนอีกครั้งนะ", strength="มีขั้นตอนเริ่มต้นครบ",
        )

        self.assertEqual(result["feedback"], "ลองทบทวนอีกครั้งนะ")
        self.assertEqual(result["strength"], "มีขั้นตอนเริ่มต้นครบ")

    def test_good_level_is_untouched(self):
        result, _ = evaluate("P05", with_condition("P05", "sets ≥ 5"))

        self.assertEqual(result["feedback"], PRAISE_FEEDBACK)
        self.assertEqual(result["strength"], PRAISE_STRENGTH)

    def test_problem_without_numeric_condition_is_untouched(self):
        problem = get_problem("P01")
        llm = FakeLlm("PARTIAL")

        result = srs.evaluate_student_response(
            "LG02", problem["situation"], problem["model_answer"], llm,
            [], None, None, problem["output"], problem["model_answer"]
        )

        self.assertEqual(result["feedback"], PRAISE_FEEDBACK)
        self.assertEqual(result["strength"], PRAISE_STRENGTH)


# ----------------------------------------------------------------------
# ปิดตัวตรวจรายโจทย์
# ----------------------------------------------------------------------

class DisableSwitchTest(unittest.TestCase):

    def test_disabled_problem_is_not_checked_but_praise_filter_stays(self):
        good, _ = evaluate(
            "P05", with_condition("P05", "sets > 5"), check=False
        )
        yellow, _ = evaluate(
            "P05", with_condition("P05", "sets > 5"), level="PARTIAL",
            check=False
        )

        self.assertEqual(good["understanding_level"], "GOOD")
        self.assertNotIn("numeric_edge_mismatch", good)
        self.assertEqual(
            yellow["feedback"], srs.NORMAL_PRAISE_NEUTRAL_FEEDBACK
        )

    def test_nothing_is_disabled_at_the_moment(self):
        self.assertEqual(srs.NUMERIC_CHECK_DISABLED_PROBLEMS, frozenset())

    def test_session_honours_the_disabled_set(self):
        with patch.object(
            main, "NUMERIC_CHECK_DISABLED_PROBLEMS", frozenset({"P05"})
        ):
            self.assertFalse(
                main._numeric_condition_for(get_problem("P05"), "P05")["check"]
            )
            self.assertTrue(
                main._numeric_condition_for(get_problem("P04"), "P04")["check"]
            )


# ----------------------------------------------------------------------
# prompt ต้องเหมือนเดิม และไม่กระทบโจทย์ debug
# ----------------------------------------------------------------------

class PromptAndDebugUnchangedTest(unittest.TestCase):

    def test_prompt_is_identical_with_and_without_the_check(self):
        problem = get_problem("P05")
        answer = with_condition("P05", "sets > 5")

        _, with_check = evaluate("P05", answer, numeric=True)
        _, without_check = evaluate("P05", answer, numeric=False)
        expected = srs.build_evaluation_prompt(
            "LG02", problem["situation"], answer.strip(), [], None, None,
            problem["output"], problem["model_answer"]
        )

        self.assertEqual(with_check.prompts, without_check.prompts)
        self.assertEqual(with_check.prompts, [expected])

    def test_prompt_never_mentions_the_edge_case_or_the_check(self):
        _, llm = evaluate("P05", with_condition("P05", "sets > 5"))

        self.assertNotIn("5 ชุดพอดี", llm.prompts[0])
        self.assertNotIn(srs.NUMERIC_EDGE_IMPROVEMENT, llm.prompts[0])
        self.assertNotIn("numeric", llm.prompts[0].lower())

    def test_debug_evaluation_ignores_numeric_condition(self):
        problem = get_problem("P10")
        llm = FakeLlm(
            "GOOD", matches_model_answer=True,
            feedback=PRAISE_FEEDBACK, strength=PRAISE_STRENGTH,
        )
        bug_info = {
            "problem_id": "P10", "bug_type": problem["bug_type"],
            "bug_location": problem["bug_location"],
            "buggy_algorithm": problem["buggy_algorithm"],
        }

        with patch.object(
            srs, "DEBUG_EVAL_LOG_PATH",
            os.path.join(ROOT, "tests", "__pycache__", "unused.jsonl")
        ), patch.object(srs, "_append_debug_eval_log", lambda entry: None):
            result = srs.evaluate_student_response(
                "LG05", problem["situation"], problem["model_answer"], llm,
                [], None, None, problem["output"], problem["model_answer"],
                bug_info=bug_info,
                numeric_condition={"op": "<", "number": 99, "check": True},
            )

        self.assertNotIn("numeric_edge_mismatch", result)
        self.assertEqual(result["understanding_level"], "GOOD")
        self.assertEqual(result["feedback"], PRAISE_FEEDBACK)

    def test_debug_and_unconditioned_sessions_have_no_numeric_condition(self):
        for number in range(1, 16):
            problem_id = f"P{number:02d}"
            problem = get_problem(problem_id)

            with self.subTest(problem=problem_id):
                condition = main._numeric_condition_for(problem, problem_id)

                if problem_id in NUMERIC_PROBLEM_IDS:
                    var, thai, n, unit = SPEC[problem_id]
                    self.assertEqual(
                        condition,
                        {
                            "problem_id": problem_id, "op": "≥",
                            "number": n, "check": True,
                        },
                    )
                else:
                    self.assertIsNone(condition)


# ----------------------------------------------------------------------
# on_message: การ์ดที่ผู้เรียนเห็นจริง
# ----------------------------------------------------------------------

class _Channel:
    def __init__(self, sent):
        self.sent = sent

    async def send(self, text=None, **kwargs):
        self.sent.append(text or "")
        return _Message(None, self, "")


class _Author:
    id = 9788
    bot = False

    def __str__(self):
        return "tester#9788"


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


class CardTest(unittest.TestCase):

    def setUp(self):
        main.pending_learning_sessions.clear()
        self.sent = []
        self.ctx = _Ctx(self.sent)
        self.message = _Message(
            self.ctx.author, _Channel(self.sent), ""
        )
        self.patches = [
            patch.object(main, "is_registered", lambda uid: True),
            patch.object(main, "get_student_id", lambda uid: "S-9788"),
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

    def _submit(self, problem_id, answer, level="GOOD", **overrides):
        problem = get_problem(problem_id)
        asyncio.run(
            main._start_problem_algorithm_session(self.ctx, problem)
        )
        session = main.pending_learning_sessions[self.ctx.author.id]
        session["phase"] = "ALGORITHM_ANSWER"
        self.sent.clear()
        self.message.content = answer

        with patch.object(main, "ask_evaluation", FakeLlm(level, **overrides)):
            asyncio.run(main.on_message(self.message))

        return session, "\n".join(self.sent)

    def test_session_carries_the_numeric_condition(self):
        asyncio.run(
            main._start_problem_algorithm_session(self.ctx, get_problem("P05"))
        )
        session = main.pending_learning_sessions[self.ctx.author.id]

        self.assertEqual(
            session["numeric_condition"],
            {"problem_id": "P05", "op": "≥", "number": 5, "check": True},
        )

    def test_greater_than_5_shows_a_yellow_card_without_praise(self):
        session, card = self._submit(
            "P05", with_condition("P05", "จำนวนชุดเอกสาร > 5")
        )

        self.assertIn("🟡", card)
        self.assertNotIn("🟢", card)
        self.assertNotIn("ถูกต้อง", card)
        self.assertIn(
            f"ส่วนที่ควรดูอีกครั้ง: {srs.NUMERIC_EDGE_IMPROVEMENT}", card
        )
        self.assertEqual(session["attempt"], 2)

    def test_p04_wrong_boundary_with_else_shows_a_yellow_card(self):
        session, card = self._submit(
            "P04",
            else_answer("P04", "มากกว่า 20 หน้า", "ถ้าไม่ใช่", "own_line"),
        )

        self.assertIn("🟡", card)
        self.assertNotIn("🟢", card)
        self.assertNotIn("ถูกต้อง", card)
        self.assertIn(srs.NUMERIC_EDGE_IMPROVEMENT, card)

    def test_card_for_answer_b_has_no_boundary_talk(self):
        session, card = self._submit(
            "P04",
            glued_answer("P04", "ตั้งแต่ 20 หน้าให้คำนวณดังนี้"),
            level="PARTIAL",
            improvement=BoundaryTalkFilterTest.REAL_IMPROVEMENT,
        )

        self.assertNotIn("หมายถึง", card)
        self.assertNotIn("มากกว่าหรือเท่ากับ", card)
        self.assertNotIn("ตรวจสอบว่าเงื่อนไข", card)

    def test_card_for_answer_a_is_green_when_typhoon_agrees(self):
        session, card = self._submit(
            "P04", glued_answer("P04", "ตั้งแต่ 20 หน้าขึ้นไปให้คำนวณดังนี้")
        )

        self.assertIn("🟢", card)

    def test_correct_5_or_more_still_shows_a_green_card(self):
        session, card = self._submit(
            "P05", with_condition("P05", "จำนวนชุดเอกสาร 5 ชุดขึ้นไป")
        )

        self.assertIn("🟢 ถูกต้อง:", card)

    def test_debug_problem_card_is_not_affected(self):
        problem = get_problem("P10")
        asyncio.run(
            main._start_problem_algorithm_session(self.ctx, problem)
        )
        session = main.pending_learning_sessions[self.ctx.author.id]

        self.assertIsNone(session["numeric_condition"])


if __name__ == "__main__":
    unittest.main()
