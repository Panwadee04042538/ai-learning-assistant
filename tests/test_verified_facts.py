"""
ทดสอบกลไก "สิ่งที่ตัวตรวจยืนยันแล้ว" (verified facts) ของโจทย์ปกติ

ตัวตรวจด้วยโค้ดยืนยันได้ 6 อย่างต่อคำตอบ: เริ่มต้น / รับค่า / คำนวณ / Output / ขั้นจบ / ค่าขอบ
- แจ้ง Typhoon ท้าย prompt ว่าห้ามวิจารณ์ข้อที่ยืนยันแล้ว
- กรองประโยคที่วิจารณ์ข้อนั้นออกจากฟีดแบ็ก (ไม่ใช่แค่ค่าขอบ)
- log ธง <ข้อ>_verified_but_yellow ต่อข้อ (ไม่ยกระดับ 🟡 เป็น 🟢)
- ตัด "จบ" ออกจริงต้องยังไม่ผ่าน (ขาดจริง) และมี "จบ" ต้องไม่โดนวิจารณ์เรื่องจบ

ทุกอย่างใช้ mock แทน Typhoon

วิธีรัน (จากโฟลเดอร์หลักของโปรเจกต์):
    python -m unittest tests.test_verified_facts -v
"""

import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ.setdefault("TYPHOON_API_KEY", "test")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("DISCORD_TOKEN", "test")

import student_response_service as srs  # noqa: E402
from services.problem_service import get_problem  # noqa: E402


# ----------------------------------------------------------------------
# ตัวช่วย
# ----------------------------------------------------------------------

END_COMPLAINTS = (
    "คุณยังไม่ได้ระบุขั้นตอนสิ้นสุดอย่างชัดเจน "
    "ลองพิจารณาอีกครั้งว่าขั้นตอนสุดท้ายควรเป็นอย่างไร?",
    "คุณยังไม่ได้ระบุการสิ้นสุดอย่างชัดเจนในขั้นตอนสุดท้าย "
    "ลองพิจารณาอีกครั้งว่าขั้นตอนสุดท้ายควรเป็นอย่างไรเพื่อให้ Algorithm สมบูรณ์?",
    "ไม่มีขั้นตอนจบ",
    "ขาดขั้นจบ",
    "ยังไม่ได้ระบุขั้นสิ้นสุดของอัลกอริทึม",
)
START_COMPLAINTS = (
    "คุณยังไม่ได้ระบุขั้นตอนการเริ่มต้นอย่างชัดเจน",
    "ขาดขั้นเริ่มต้น",
    "ไม่มีขั้นตอนเริ่มต้น",
)
INPUT_COMPLAINTS = (
    "ไม่มีขั้นตอนการรับข้อมูลนำเข้า",
    "ยังไม่ได้ระบุขั้นตอนการรับค่า",
)
CALC_COMPLAINTS = (
    "ยังไม่มีขั้นตอนการคำนวณ",
    "ขาดขั้นตอนการประมวลผล",
)


def p01_answer(**drop):
    """P01 ที่ครบ แล้วตัดบางขั้นออกตามชื่อ (start/input/calc/display/end)"""
    lines = {
        "start": "1. เริ่มต้น",
        "input": "2. รับค่า จำนวนชุด",
        "calc1": "3. คำนวณ notebook = จำนวนชุด × 1",
        "calc2": "4. คำนวณ pen = จำนวนชุด × 1",
        "calc3": "5. คำนวณ folder = จำนวนชุด × 1",
        "display": "6. แสดงผล notebook pen folder",
        "end": "7. จบ",
    }

    for key in drop:
        lines.pop(key, None)

    return "\n".join(lines.values())


def p04_answer(end=True):
    lines = [
        "1. เริ่มต้น", "2. รับค่า pages, price",
        "3. คำนวณ cost = pages × price",
        "4. ถ้า pages ตั้งแต่ 20 หน้า", "   cost = cost - 10",
        "5. แสดงค่า cost",
    ]

    if end:
        lines.append("6. จบ")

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


def evaluate(problem_id, answer, level="GOOD", numeric=None, **overrides):
    skip = overrides.pop("skip_required_check", False)
    problem = get_problem(problem_id)
    llm = FakeLlm(level, **overrides)
    kwargs = {"verify_facts": True, "skip_required_check": skip}

    if numeric:
        kwargs["numeric_condition"] = numeric

    result = srs.evaluate_student_response(
        "LG02", problem["situation"], answer, llm,
        [], None, None, problem["output"], problem["model_answer"],
        **kwargs
    )

    return result, llm


def read_log():
    path = srs.DEBUG_EVAL_LOG_PATH

    if not os.path.exists(path):
        return []

    with open(path, encoding="utf-8") as file:
        return [json.loads(line) for line in file]


def facts(problem_id, answer, numeric=None):
    return srs.detect_verified_facts(
        answer, get_problem(problem_id)["output"], numeric, True
    )


# ----------------------------------------------------------------------
# 1) ตรวจยืนยันทีละข้อ
# ----------------------------------------------------------------------

class DetectionTest(unittest.TestCase):

    def test_a_complete_answer_verifies_five_steps(self):
        self.assertEqual(
            facts("P01", p01_answer()),
            ["start", "input", "calculation", "output", "end"],
        )

    def test_each_missing_step_is_not_verified(self):
        cases = {
            "start": dict(start=True),
            "input": dict(input=True),
            "end": dict(end=True),
            "output": dict(display=True),
        }

        for key, drop in cases.items():
            with self.subTest(missing=key):
                self.assertNotIn(key, facts("P01", p01_answer(**drop)))

        no_calc = p01_answer(calc1=True, calc2=True, calc3=True)
        self.assertNotIn("calculation", facts("P01", no_calc))

    def test_only_the_missing_step_drops_out(self):
        self.assertEqual(
            facts("P01", p01_answer(end=True)),
            ["start", "input", "calculation", "output"],
        )
        self.assertEqual(
            facts("P01", p01_answer(start=True)),
            ["input", "calculation", "output", "end"],
        )

    def test_boundary_is_verified_alongside_the_steps(self):
        numeric = {"problem_id": "P04", "op": "≥", "number": 20, "check": True}

        self.assertEqual(
            facts("P04", p04_answer(), numeric),
            ["start", "input", "calculation", "output", "end", "boundary"],
        )

    def test_wrong_boundary_is_not_verified(self):
        numeric = {"problem_id": "P04", "op": "≥", "number": 20, "check": True}
        answer = p04_answer().replace("ตั้งแต่ 20 หน้า", "มากกว่า 20 หน้า")

        self.assertNotIn("boundary", facts("P04", answer, numeric))

    def test_end_step_must_be_the_last_step_and_start_with_the_word(self):
        mid = p01_answer(end=True) + "\n8. ตรวจสอบอีกครั้ง"
        glued = p01_answer(end=True) + " จบ"

        self.assertNotIn("end", facts("P01", mid))
        self.assertIn("end", facts("P01", p01_answer() + "\n"))
        self.assertNotIn("end", facts("P01", glued))

    def test_end_synonyms_and_explanation_line(self):
        for last in ("7. สิ้นสุด", "7. End", "7. stop", "7. จบการทำงาน"):
            with self.subTest(last=last):
                answer = p01_answer(end=True) + "\n" + last

                self.assertIn("end", facts("P01", answer))

        with_explanation = p01_answer() + "\nอธิบาย: ตรวจแล้ว"

        self.assertIn("end", facts("P01", with_explanation))

    def test_single_line_answer(self):
        answer = (
            "1. เริ่มต้น 2. รับค่า n 3. คำนวณ a = n × 1 4. คำนวณ b = n × 1 "
            "5. คำนวณ c = n × 1 6. แสดงผล a b c 7. จบ"
        )

        self.assertEqual(
            facts("P01", answer),
            ["start", "input", "calculation", "output", "end"],
        )

    def test_without_verify_facts_only_the_boundary_is_checked(self):
        numeric = {"problem_id": "P04", "op": "≥", "number": 20, "check": True}

        self.assertEqual(
            srs.detect_verified_facts(
                p04_answer(), get_problem("P04")["output"], numeric
            ),
            ["boundary"],
        )
        self.assertEqual(
            srs.detect_verified_facts(
                p04_answer(), get_problem("P04")["output"], None
            ),
            [],
        )

    def test_every_model_answer_of_the_normal_problems(self):
        for number in (1, 2, 3, 4, 5, 6, 7, 8, 9, 13, 15):
            problem_id = f"P{number:02d}"
            problem = get_problem(problem_id)

            with self.subTest(problem=problem_id):
                verified = srs.detect_verified_facts(
                    problem["model_answer"], problem["output"], None, True
                )

                for key in ("start", "input", "output", "end"):
                    self.assertIn(key, verified)


class NoteTest(unittest.TestCase):

    def test_note_lists_only_the_verified_items_in_order(self):
        note = srs.build_verified_note(["end", "start", "output"])

        positions = [
            note.index(srs.FACT_NOTE_LINES[key])
            for key in ("start", "output", "end")
        ]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn(srs.FACT_NOTE_LINES["input"], note)
        self.assertNotIn(srs.FACT_NOTE_LINES["boundary"], note)
        self.assertIn("ห้ามวิจารณ์", note)

    def test_every_fact_has_a_note_line(self):
        self.assertEqual(set(srs.FACT_ORDER), set(srs.FACT_NOTE_LINES))

    def test_prompt_has_exactly_the_verified_items(self):
        _, llm = evaluate(
            "P01", p01_answer(end=True), skip_required_check=True
        )

        prompt = llm.prompts[0]
        self.assertIn(srs.FACT_NOTE_LINES["start"], prompt)
        self.assertIn(srs.FACT_NOTE_LINES["output"], prompt)
        self.assertNotIn(srs.FACT_NOTE_LINES["end"], prompt)

    def test_no_verified_item_means_the_prompt_is_the_base_prompt(self):
        problem = get_problem("P14")
        answer = "ถ้า คะแนน ≥ 70 แสดง อนุญาต มิฉะนั้น แสดง ไม่อนุญาต จบ"
        llm = FakeLlm("GOOD")

        srs.evaluate_student_response(
            "LG02", problem["situation"], answer, llm, [], None, None,
            problem["output"], problem["model_answer"], verify_facts=True,
        )

        self.assertEqual(
            llm.prompts,
            [srs.build_evaluation_prompt(
                "LG02", problem["situation"], answer, [], None, None,
                problem["output"], problem["model_answer"],
            )],
        )


# ----------------------------------------------------------------------
# 4) ตัด "จบ" ออกจริงต้องยังไม่ผ่าน / มี "จบ" ต้องไม่โดนวิจารณ์เรื่องจบ
# ----------------------------------------------------------------------

class EndStepTest(unittest.TestCase):

    def test_really_missing_end_is_still_rejected_by_the_rule_check(self):
        answers = {
            "P01": p01_answer(end=True),
            "P04": p04_answer(end=False),
        }

        for problem_id, answer in answers.items():
            with self.subTest(problem=problem_id):
                result, llm = evaluate(problem_id, answer)

                self.assertTrue(result["rule_based"])
                self.assertEqual(result["understanding_level"], "PARTIAL")
                self.assertIs(result["counts_attempt"], False)
                self.assertIn("จบ", result["missing_components"])
                self.assertEqual(llm.prompts, [])

    def test_missing_end_with_the_rule_check_bypassed_stays_yellow(self):
        for problem_id, answer in (
            ("P01", p01_answer(end=True)),
            ("P04", p04_answer(end=False)),
        ):
            for complaint in END_COMPLAINTS:
                with self.subTest(problem=problem_id, complaint=complaint):
                    result, llm = evaluate(
                        problem_id, answer, level="GOOD",
                        improvement=complaint, skip_required_check=True,
                    )

                    self.assertEqual(result["understanding_level"], "PARTIAL")
                    self.assertTrue(result["rule_check_bypassed"])
                    # ขาดจริง: ไม่ยืนยัน ไม่แจ้ง Typhoon และไม่ตัดข้อความวิจารณ์
                    self.assertNotIn("end", result["verified_facts"])
                    self.assertNotIn(
                        srs.FACT_NOTE_LINES["end"], llm.prompts[0]
                    )
                    # ข้อความวิจารณ์ของ Typhoon ยังอยู่ (ระบบต่อข้อความ "ขาดขั้นจบ"
                    # ของกฎบังคับต่อท้ายตามเดิม)
                    self.assertIn(complaint.strip(), result["improvement"])
                    self.assertIn("ขาดขั้นจบ", result["improvement"])

    def test_present_end_is_never_criticised(self):
        for problem_id, answer in (
            ("P01", p01_answer()), ("P04", p04_answer()),
        ):
            for complaint in END_COMPLAINTS:
                with self.subTest(problem=problem_id, complaint=complaint):
                    result, llm = evaluate(
                        problem_id, answer, level="PARTIAL",
                        improvement=complaint,
                    )

                    self.assertIn("end", result["verified_facts"])
                    self.assertIn(srs.FACT_NOTE_LINES["end"], llm.prompts[0])
                    self.assertEqual(result["improvement"], "")
                    self.assertTrue(result["end_text_removed"])
                    self.assertEqual(result["understanding_level"], "PARTIAL")

    def test_the_reported_hallucination_on_p03_style_answers(self):
        # Typhoon อ้างว่า "ยังไม่ได้ระบุขั้นตอนสิ้นสุด" ทั้งที่มี "7. จบ"
        answer = "\n".join([
            "1. เริ่มต้น", "2. รับค่า จำนวนกลุ่ม",
            "3. คำนวณ table = จำนวนกลุ่ม x 1",
            "4. คำนวณ chair = จำนวนกลุ่ม x 4",
            "5. คำนวณ cloth = จำนวนกลุ่ม x 1",
            "6. แสดงผล table chair cloth", "7. จบ",
        ])

        result, _ = evaluate(
            "P03", answer, level="PARTIAL",
            feedback="คุณเข้าใจว่าต้องรับจำนวนกลุ่มและคำนวณได้ถูกต้อง",
            strength="มีการรับข้อมูลนำเข้าและการคำนวณ",
            improvement=END_COMPLAINTS[0],
        )

        self.assertEqual(result["improvement"], "")
        self.assertTrue(result["end_verified_but_yellow"])
        self.assertEqual(result["understanding_level"], "PARTIAL")

    def test_end_that_is_not_a_last_step_is_left_to_typhoon(self):
        answer = p01_answer(end=True) + " จบ"      # "จบ" ต่อท้ายขั้นแสดงผล

        result, _ = evaluate(
            "P01", answer, level="PARTIAL", improvement=END_COMPLAINTS[2]
        )

        self.assertNotIn("end", result["verified_facts"])
        self.assertEqual(result["improvement"], END_COMPLAINTS[2])


# ----------------------------------------------------------------------
# 2) กรองประโยคที่วิจารณ์ข้อที่ยืนยันแล้ว (ทุกข้อ ไม่ใช่เฉพาะค่าขอบ)
# ----------------------------------------------------------------------

class FilterTest(unittest.TestCase):

    def test_each_verified_item_has_its_criticism_removed(self):
        cases = {
            "start": START_COMPLAINTS, "input": INPUT_COMPLAINTS,
            "calculation": CALC_COMPLAINTS, "end": END_COMPLAINTS,
        }

        for key, complaints in cases.items():
            for complaint in complaints:
                for field in ("feedback", "strength", "improvement"):
                    with self.subTest(key=key, complaint=complaint, field=field):
                        result, _ = evaluate(
                            "P01", p01_answer(), level="PARTIAL",
                            **{field: f"ทำได้ดี\n{complaint}"}
                        )

                        self.assertIn(key, result["verified_facts"])
                        self.assertEqual(result[field], "ทำได้ดี")
                        self.assertTrue(result[f"{key}_text_removed"])

    def test_a_criticism_of_an_unverified_item_is_kept(self):
        cases = (
            ("start", p01_answer(start=True), START_COMPLAINTS[0]),
            ("input", p01_answer(input=True), INPUT_COMPLAINTS[0]),
            (
                "calculation",
                p01_answer(calc1=True, calc2=True, calc3=True),
                CALC_COMPLAINTS[0],
            ),
        )

        for key, answer, complaint in cases:
            with self.subTest(item=key):
                result, _ = evaluate(
                    "P01", answer, level="PARTIAL", improvement=complaint
                )

                self.assertNotIn(key, result["verified_facts"])
                self.assertEqual(result["improvement"], complaint)

    def test_substantive_criticism_is_kept_even_for_verified_items(self):
        for text in (
            "คุณยังไม่ได้รับค่าราคาต่อชุดด้วย",
            "การคำนวณใช้ตัวคูณไม่ถูกต้อง",
            "ผลลัพธ์สุดท้ายยังไม่ถูกต้อง",
            "ลองตรวจว่าค่า notebook ตรงกับที่โจทย์ต้องการไหม",
            "ลองแยกคำนวณทีละชนิดให้ชัดเจนขึ้น",
        ):
            with self.subTest(text=text):
                result, _ = evaluate(
                    "P01", p01_answer(), level="PARTIAL", improvement=text
                )

                self.assertEqual(result["improvement"], text)
                self.assertNotIn("verified_but_yellow", result)

    def test_positive_mentions_are_kept(self):
        text = (
            "มีขั้นตอนเริ่มต้นและจบอย่างชัดเจน\n"
            "มีขั้นตอนการรับค่าและการคำนวณครบ"
        )

        result, _ = evaluate(
            "P01", p01_answer(), level="PARTIAL", strength=text,
            improvement="ลองทบทวนสูตรอีกครั้ง",
        )

        self.assertEqual(result["strength"], text)

    def test_criticism_of_start_in_the_improvement_field_is_dropped_wholesale(self):
        result, _ = evaluate(
            "P01", p01_answer(), level="PARTIAL",
            improvement="ลองเขียนขั้นเริ่มต้นให้ชัดเจนขึ้นเพื่อให้สมบูรณ์",
        )

        self.assertEqual(result["improvement"], "")

    def test_level_is_never_changed_by_the_filter(self):
        for level in ("GOOD", "PARTIAL", "NEEDS_IMPROVEMENT"):
            result, _ = evaluate(
                "P01", p01_answer(), level=level, improvement=END_COMPLAINTS[0]
            )

            self.assertEqual(result["understanding_level"], level)

    def test_emptied_feedback_of_a_yellow_card_gets_a_neutral_sentence(self):
        result, _ = evaluate(
            "P01", p01_answer(), level="PARTIAL", feedback=START_COMPLAINTS[0]
        )

        self.assertEqual(
            result["feedback"], srs.NORMAL_PRAISE_NEUTRAL_FEEDBACK
        )

    def test_boundary_and_steps_filter_together(self):
        numeric = {"problem_id": "P04", "op": "≥", "number": 20, "check": True}

        result, _ = evaluate(
            "P04", p04_answer(), level="PARTIAL", numeric=numeric,
            improvement=(
                "ลองตรวจว่า 'ตั้งแต่ 20 หน้า' หมายถึงมากกว่าหรือเท่ากับ 20 "
                "หรือไม่ " + END_COMPLAINTS[2]
            ),
        )

        # ประโยคเดียวพูดทั้งค่าขอบและขั้นจบ: ตัดทิ้งทั้งประโยค
        self.assertEqual(result["improvement"], "")
        self.assertEqual(
            result["verified_facts"],
            ["start", "input", "calculation", "output", "end", "boundary"],
        )
        self.assertTrue(
            result["end_text_removed"] or result["boundary_text_removed"]
        )


# ----------------------------------------------------------------------
# 3) log ธง <ข้อ>_verified_but_yellow ต่อข้อ
# ----------------------------------------------------------------------

class YellowLogTest(unittest.TestCase):

    def test_flags_and_log_line_for_every_verified_item(self):
        result, llm = evaluate(
            "P01", p01_answer(), level="PARTIAL",
            feedback=START_COMPLAINTS[0], improvement=END_COMPLAINTS[0],
        )

        for key in ("start", "input", "calculation", "output", "end"):
            self.assertIs(result[f"{key}_verified_but_yellow"], True, key)

        self.assertTrue(result["verified_but_yellow"])
        self.assertEqual(result["understanding_level"], "PARTIAL")
        lines = read_log()
        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertEqual(line["event"], "verified_but_yellow")
        self.assertEqual(
            line["verified_facts"],
            ["start", "input", "calculation", "output", "end"],
        )

        for key in line["verified_facts"]:
            self.assertIs(line[f"{key}_verified_but_yellow"], True, key)

        self.assertTrue(line["text_removed"]["start"])
        self.assertTrue(line["text_removed"]["end"])
        self.assertFalse(line["text_removed"]["output"])
        self.assertEqual(line["improvement"], "")
        self.assertEqual(line["raw_response"], llm(""))

    def test_feedback_empty_is_recorded(self):
        # feedback เหลือแต่ข้อความกลางหลังกรอง -> ไม่ว่าง / ถ้ายังว่างจะบันทึกว่าง
        result, _ = evaluate(
            "P01", p01_answer(), level="PARTIAL", improvement=""
        )

        line = read_log()[0]
        self.assertFalse(line["feedback_empty"])
        self.assertTrue(result["verified_but_yellow"])

    def test_only_the_verified_items_get_flags(self):
        result, _ = evaluate(
            "P01", p01_answer(end=True), level="PARTIAL", improvement="",
            skip_required_check=True,
        )

        self.assertTrue(result["start_verified_but_yellow"])
        self.assertNotIn("end_verified_but_yellow", result)
        line = read_log()[0]
        self.assertNotIn("end_verified_but_yellow", line)
        self.assertNotIn("end", line["verified_facts"])

    def test_a_specific_reason_left_means_no_flag_and_no_log(self):
        result, _ = evaluate(
            "P01", p01_answer(), level="PARTIAL",
            improvement="คุณยังไม่ได้ใช้ค่าต่อชุดของสมุดในการคำนวณ",
        )

        self.assertNotIn("verified_but_yellow", result)
        self.assertEqual(read_log(), [])

    def test_good_and_red_are_not_flagged(self):
        for level in ("GOOD", "NEEDS_IMPROVEMENT"):
            result, _ = evaluate("P01", p01_answer(), level=level)

            self.assertNotIn("verified_but_yellow", result)

        self.assertEqual(read_log(), [])

    def test_yellow_is_never_upgraded(self):
        result, _ = evaluate("P01", p01_answer(), level="PARTIAL")

        self.assertEqual(result["understanding_level"], "PARTIAL")
        self.assertEqual(result["next_action"], "HINT")

    def test_debug_problems_are_not_part_of_the_mechanism(self):
        problem = get_problem("P12")
        llm = FakeLlm("PARTIAL", matches_model_answer=True, improvement="")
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

        self.assertNotIn("verified_facts", result)
        self.assertNotIn("verified_but_yellow", result)
        events = [line.get("event") for line in read_log()]
        self.assertNotIn("verified_but_yellow", events)

    def test_problem_id_is_logged_when_given(self):
        problem = get_problem("P04")
        llm = FakeLlm("PARTIAL", improvement="")

        srs.evaluate_student_response(
            "LG02", problem["situation"], p04_answer(), llm, [], None, None,
            problem["output"], problem["model_answer"],
            verify_facts=True, problem_id="P04",
        )

        line = read_log()[0]
        self.assertEqual(line["event"], "verified_but_yellow")
        self.assertEqual(line["problem_id"], "P04")


if __name__ == "__main__":
    unittest.main()
