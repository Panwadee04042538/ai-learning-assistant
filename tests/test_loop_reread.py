"""
P07-P09, P15: การทำซ้ำที่ไม่รับค่าใหม่ได้สูงสุด 🟡 ; คำตอบที่ถูกหลายรูปแบบต้อง
ไม่ถูกลดระดับ (AI จำลองให้ 🟢 เสมอ)

    python -m pytest tests/test_loop_reread.py
"""

import json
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

PROBLEMS = {"P07": "n", "P08": "amount", "P09": "docs", "P15": "books"}
THAI_NAMES = {
    "P07": "จำนวนคน", "P08": "จำนวนอุปกรณ์", "P09": "จำนวนเอกสาร",
    "P15": "จำนวนหนังสือ",
}


def correct_answers(name):
    """คำตอบที่ถูกหลายรูปแบบ name = ชื่อตัวแปรที่ใช้"""
    head = f"1. เริ่มต้น\n2. total = 0, count = 0\n3. รับค่า {name}\n"
    tail = "5. แสดง total, count\n6. จบ"

    def loop(reread, header=f"4. ทำซ้ำขณะ {name} ≠ -1"):
        return (
            f"{head}{header}\n   4.1 total = total + {name}\n"
            f"   4.2 count = count + 1\n   4.3 {reread}\n{tail}"
        )

    return {
        "มีคำว่าใหม่": loop(f"รับค่า {name} ใหม่"),
        "ไม่มีคำว่าใหม่": loop(f"รับค่า {name}"),
        "รับ เฉย ๆ": loop(f"รับ {name}"),
        "อีกครั้ง": loop(f"รับค่า {name} อีกครั้ง"),
        "ถัดไป": loop(f"รับค่าถัดไปเก็บใน {name}"),
        "อ่านค่า": loop(f"อ่านค่า {name}"),
        "ป้อน": loop(f"ให้ผู้ใช้ป้อน {name}"),
        "กรอก": loop(f"กรอก {name} ใหม่"),
        "input": loop(f"input {name}"),
        "= input()": loop(f"{name} = input()"),
        "ค่าใหม่": loop(f"{name} = ค่าใหม่"),
        "OCR รบค่า": loop(f"รบค่า {name} ใหม่"),
        "OCR รับคา": loop(f"รับคา {name}"),
        "OCR ทาซ้ำ": loop(f"รับค่า {name}", f"4. ทาซ้ำขณะ {name} ≠ -1"),
        "OCR ทำซ้า": loop(f"รับค่า {name}", f"4. ทำซ้าขณะ {name} ≠ -1"),
        "จนกว่า": loop(
            f"รับค่า {name}", f"4. ทำซ้ำจนกว่า {name} = -1"
        ),
        "while": loop(f"read {name}", f"4. while {name} != -1"),
        "เลขข้อต่อเนื่อง": (
            f"{head}4. ทำซ้ำขณะ {name} ≠ -1\n5. total = total + {name}\n"
            f"6. count = count + 1\n7. รับค่า {name}\n8. แสดง total, count\n"
            "9. จบ"
        ),
        "ไม่มีเลขข้อ": (
            f"เริ่มต้น\ntotal = 0, count = 0\nรับค่า {name}\n"
            f"ขณะ {name} ≠ -1\ntotal = total + {name}\ncount = count + 1\n"
            f"รับค่า {name}\nแสดง total, count\nจบ"
        ),
        "บรรทัดเดียว": (
            f"1. เริ่มต้น 2. รับค่า {name} 3. ขณะ {name} ≠ -1 "
            f"บวกเข้า total แล้วรับค่า {name} 4. แสดง total 5. จบ"
        ),
        "กลับไปข้อรับค่า": (
            f"1. เริ่มต้น\n2. total = 0, count = 0\n3. รับค่า {name}\n"
            f"4. ถ้า {name} ≠ -1\n   total = total + {name}\n"
            "   count = count + 1\n   กลับไปข้อ 3\n5. แสดง total, count\n6. จบ"
        ),
        "ทำซ้ำข้อ 3-4": (
            f"1. เริ่มต้น\n2. total = 0, count = 0\n3. รับค่า {name}\n"
            f"4. บวกเข้า total และนับ\n5. ทำซ้ำข้อ 3-4 จนกว่า {name} = -1\n"
            "6. แสดง total, count\n7. จบ"
        ),
        "กลับไปรับค่า": (
            f"{head}4. ถ้า {name} ≠ -1 ให้บวกและนับ แล้วกลับไปรับค่าอีก\n{tail}"
        ),
        "รับในหัวลูป": (
            f"1. เริ่มต้น\n2. total = 0, count = 0\n"
            f"3. ทำซ้ำ: รับค่า {name}\n   ถ้า {name} ≠ -1 บวกและนับ\n"
            f"4. จนกว่า {name} = -1\n5. แสดง total, count\n6. จบ"
        ),
        "รับเรื่อย ๆ": (
            f"1. เริ่มต้น\n2. รับค่า {name} ไปเรื่อย ๆ จนกว่าจะเป็น -1\n"
            "3. บวกและนับ\n4. แสดง total, count\n5. จบ"
        ),
    }


def trailing_marker_answers(name):
    """คำสั่งวนซ้ำอยู่ท้ายลูป หรือไม่มีคำนำหัวลูป (ถูกต้องทั้งหมด)"""
    body = (
        f"1. เริ่มต้น\n2. total = 0, count = 0\n3. รับค่า {name}\n"
        f"4. ถ้า {name} ≠ -1\n   4.1 total = total + {name}\n"
        f"   4.2 count = count + 1\n   4.3 รับค่า {name}\n"
    )
    tail = "6. แสดง total, count\n7. จบ"

    return {
        text: f"{body}{text}\n{tail}"
        for text in (
            f"5. วนซ้ำจนกว่า {name} = -1", "5. วนซ้ำ", "5. ทำซ้ำ",
            "5. จบการทำซ้ำ", "5. กลับไปทำข้อ 4 ใหม่",
            "5. วนกลับไปที่ขั้นตอนที่ 4", "5. ย้อนกลับไปข้อ 4",
            "5. กลับไปตรวจเงื่อนไขอีก",
        )
    }


def without_reread(name):
    base = (
        f"1. เริ่มต้น\n2. total = 0, count = 0\n3. รับค่า {name}\n"
        f"4. ทำซ้ำขณะ {name} ≠ -1\n   4.1 total = total + {name}\n"
        "   4.2 count = count + 1\n5. แสดง total, count\n6. จบ"
    )

    return {
        "เลขข้อย่อย": base,
        "ไม่มีเลขข้อ": re.sub(r"(?m)^\s*\d+(?:\.\d+)?\.?\s*", "", base),
        "ตัวเลขไทย": base.replace("4.1", "๔.๑").replace("4.2", "๔.๒"),
        "OCR ทาซ้ำ": base.replace("ทำซ้ำ", "ทาซ้ำ"),
        "จนกว่า": base.replace(f"ขณะ {name} ≠ -1", f"จนกว่า {name} = -1"),
        "while": base.replace("ทำซ้ำขณะ", "while"),
        "กลับไปหัวลูป": (
            f"1. เริ่มต้น\n2. total = 0, count = 0\n3. รับค่า {name}\n"
            f"4. ถ้า {name} ≠ -1\n   total = total + {name}\n"
            "   count = count + 1\n   กลับไปข้อ 4\n5. แสดง total, count\n6. จบ"
        ),
        "ได้รับ ไม่ใช่การรับค่า": base.replace(
            "count = count + 1", "count = count + 1 เมื่อได้รับข้อมูล"
        ),
        "บรรทัดเดียว": (
            f"1. เริ่มต้น 2. รับค่า {name} 3. ขณะ {name} ≠ -1 "
            "บวกเข้า total และนับ 4. แสดง total 5. จบ"
        ),
    }


def evaluate(problem_id, answer):
    problem = get_problem(problem_id)
    reply = json.dumps({
        "response_type": "ALGORITHM_ANSWER", "understanding_level": "GOOD",
        "feedback": "มีการวนซ้ำตามเงื่อนไขที่ถูกต้อง",
        "strength": "การวนซ้ำถูกต้องครบถ้วน", "improvement": "",
        "progress": "", "next_action": "CONTINUE",
    }, ensure_ascii=False)

    return srs.evaluate_student_response(
        "LG02", problem["situation"], answer, lambda prompt: reply, [], None,
        problem["situation"], problem["output"], problem["model_answer"],
        situation=problem["situation"], input_spec=problem["input"],
        verify_facts=True, problem_id=problem_id,
    )


class CorrectAnswersAreNotDemotedTest(unittest.TestCase):

    def test_every_style_in_every_problem(self):
        for problem_id, english in PROBLEMS.items():
            for name in (english, THAI_NAMES[problem_id]):
                for style, answer in correct_answers(name).items():
                    with self.subTest(
                        problem=problem_id, name=name, style=style
                    ):
                        self.assertFalse(
                            srs.loop_without_reread(answer, problem_id),
                            answer
                        )

    def test_loop_words_at_the_end_of_the_loop(self):
        for problem_id, english in PROBLEMS.items():
            for name in (english, THAI_NAMES[problem_id]):
                for style, answer in trailing_marker_answers(name).items():
                    with self.subTest(
                        problem=problem_id, name=name, style=style
                    ):
                        self.assertFalse(
                            srs.loop_without_reread(answer, problem_id),
                            answer
                        )

    def test_model_answers(self):
        for problem_id in PROBLEMS:
            with self.subTest(problem=problem_id):
                self.assertFalse(srs.loop_without_reread(
                    get_problem(problem_id)["model_answer"], problem_id
                ))

    def test_the_level_stays_green(self):
        for problem_id, name in PROBLEMS.items():
            for style, answer in correct_answers(name).items():
                result = evaluate(problem_id, answer)

                with self.subTest(problem=problem_id, style=style):
                    self.assertNotIn("loop_without_reread", result)

    def test_correct_answer_read_from_an_ocr_table(self):
        steps = (
            "เริ่มต้น", "total = 0, count = 0", "รับค่า n",
            "ทำซ้ำขณะ n ≠ -1", "total = total + n", "count = count + 1",
            "รับค่า n", "แสดง total, count", "จบ",
        )
        table = "<table>" + "".join(
            f"<tr><td>{i}.</td><td>{step}</td></tr>"
            for i, step in enumerate(steps, 1)
        ) + "</table>"
        cleaned = srs.extract_algorithm_from_ocr(table)

        self.assertFalse(srs.loop_without_reread(cleaned, "P07"))


class MissingRereadTest(unittest.TestCase):

    def test_every_style_in_every_problem(self):
        for problem_id, english in PROBLEMS.items():
            for name in (english, THAI_NAMES[problem_id]):
                for style, answer in without_reread(name).items():
                    with self.subTest(
                        problem=problem_id, name=name, style=style
                    ):
                        self.assertTrue(
                            srs.loop_without_reread(answer, problem_id),
                            answer
                        )

    def test_green_becomes_yellow_with_a_guiding_question(self):
        for problem_id, name in PROBLEMS.items():
            with self.subTest(problem=problem_id):
                result = evaluate(
                    problem_id, without_reread(name)["เลขข้อย่อย"]
                )
                shown = main.format_result_message(
                    result["understanding_level"], result.get("feedback"),
                    result.get("strength"), result.get("improvement"),
                )

                self.assertEqual(result["understanding_level"], "PARTIAL")
                self.assertEqual(result["next_action"], "HINT")
                self.assertIn(srs.REREAD_GUIDE_QUESTION, shown)
                self.assertNotIn("ถูกต้องครบถ้วน", shown)

    def test_the_question_does_not_give_the_answer(self):
        self.assertIsNone(re.search(
            r"รับ|อ่าน|ป้อน|ค่าใหม่|-1|\d", srs.REREAD_GUIDE_QUESTION
        ))

    def test_the_demotion_is_logged(self):
        evaluate("P07", without_reread("n")["เลขข้อย่อย"])

        with open(srs.DEBUG_EVAL_LOG_PATH, encoding="utf-8") as file:
            entry = [
                row for row in map(json.loads, file)
                if row.get("event") == "loop_without_reread"
            ][-1]

        self.assertEqual(
            (entry["level_before"], entry["level"]), ("GOOD", "PARTIAL")
        )

    def test_other_problems_are_not_touched(self):
        answer = without_reread("amount")["เลขข้อย่อย"]

        for problem_id in ("P01", "P04", "P10", "P11", "P12", None):
            with self.subTest(problem=problem_id):
                self.assertFalse(
                    srs.loop_without_reread(answer, problem_id)
                )

    def test_no_loop_at_all_is_left_to_the_other_checks(self):
        self.assertFalse(srs.loop_without_reread(
            "1. เริ่มต้น\n2. รับค่า n\n3. แสดง n\n4. จบ", "P07"
        ))


if __name__ == "__main__":
    unittest.main()
