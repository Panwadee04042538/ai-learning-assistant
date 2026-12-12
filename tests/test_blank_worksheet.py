"""
ใบงานเปล่าต้องไม่ถูกตรวจ (ขั้นรับภาพ) ผล OCR เป็นข้อความจำลองทั้งหมด

    python -m pytest tests/test_blank_worksheet.py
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
from tests.test_photo_input import _Base  # noqa: E402

BLANK = "_________"


def table(rows):
    return "<table>" + "".join(
        f"<tr><td>{number}.</td><td>{text}</td></tr>"
        for number, text in enumerate(rows, start=1)
    ) + "</table>"


def sheet(rows, round_title="อัลกอริทึม"):
    """โครงใบงานตามผล OCR จริง: หัวใบ + ข้อ 2 + ข้อ 3 ท้ายใบ"""
    return (
        f"ใบงานรายบุคคล {round_title}\n"
        "1. ทำข้อ 1-2 บนกระดาษก่อน\n2. พิมพ์ !alg ในบอท\n\n"
        "2) เขียนอัลกอริทึม\nต้องระบุเริ่มต้น / แสดงผล / จบ\n\n"
        f"{table(rows)}\n\n"
        "3) จากอัลกอริทึมต้มบะหมี่ด้านล่าง\n"
        + table(["เริ่มต้น", "ต้มน้ำ", "สิ้นสุด"])
    )


BLANK_SHEETS = {
    "รอบ 1 (ลำดับ)": [
        "เริ่มต้น", f"กำหนด {BLANK} = {BLANK}", f"รับค่า {BLANK}",
        f"คำนวณ {BLANK} = {BLANK} × {BLANK}", f"แสดงผล {BLANK}", "จบ",
    ],
    "รอบ 2 (ทางเลือก)": [
        "เริ่มต้น", f"รับค่า {BLANK}, {BLANK}", f"คำนวณ {BLANK} = {BLANK}",
        f"ถ้า {BLANK}", f"{BLANK} = {BLANK}", "มิฉะนั้น",
        f"แสดงค่า {BLANK}", "จบ",
    ],
    "รอบ 3 (วนซ้ำ)": [
        "เริ่มต้น", f"กำหนด {BLANK} = {BLANK}, {BLANK} = {BLANK}",
        f"รับค่า {BLANK}", f"ทำซ้ำขณะที่ {BLANK}", f"{BLANK} = {BLANK}",
        f"รับค่า {BLANK}", f"แสดงผล {BLANK}", "สิ้นสุด",
    ],
}

# เติมครึ่งเดียว
HALF_FILLED = {
    "รอบ 1": [
        "เริ่มต้น", f"กำหนด {BLANK} = {BLANK}", "รับค่า จำนวนชุด",
        "คำนวณ pen = จำนวนชุด × 2", f"แสดงผล {BLANK}", "จบ",
    ],
    "รอบ 2": [
        "เริ่มต้น", "รับค่า pages, price", f"คำนวณ {BLANK} = {BLANK}",
        f"ถ้า {BLANK}", f"{BLANK} = {BLANK}", "จบ",
    ],
    "รอบ 3": [
        "เริ่มต้น", "กำหนด total = 0", f"รับค่า {BLANK}",
        f"ทำซ้ำขณะที่ {BLANK}", f"แสดงผล {BLANK}", "สิ้นสุด",
    ],
    "เติมช่องเดียว": [
        "เริ่มต้น", f"กำหนด {BLANK} = {BLANK}", f"รับค่า {BLANK}",
        "แสดงผล total", "จบ",
    ],
}


class DetectionTest(unittest.TestCase):

    def test_blank_sheets_of_all_three_rounds(self):
        for name, rows in BLANK_SHEETS.items():
            with self.subTest(sheet=name):
                self.assertTrue(srs.is_blank_worksheet(sheet(rows, name)))

    def test_blank_variants(self):
        bare = "\n".join(
            f"{n}. {t}" for n, t in enumerate(BLANK_SHEETS["รอบ 1 (ลำดับ)"], 1)
        )
        cases = {
            "plain_text": bare,
            "escaped_underscores": bare.replace(
                BLANK, "\\_\\_\\_\\_\\_"
            ),
            "verbs_only": sheet(
                ["เริ่มต้น", "กำหนด", "รับค่า", "คำนวณ", "แสดงผล", "จบ"]
            ),
            "empty_table": sheet([""] * 9),
            "no_start_or_end": sheet(
                [f"กำหนด {BLANK} = {BLANK}", f"รับค่า {BLANK}"]
            ),
        }

        for name, raw in cases.items():
            with self.subTest(case=name):
                self.assertTrue(srs.is_blank_worksheet(raw))

    def test_half_filled_sheets_are_not_blank(self):
        for name, rows in HALF_FILLED.items():
            with self.subTest(sheet=name):
                raw = sheet(rows)
                self.assertFalse(srs.is_blank_worksheet(raw))
                self.assertIsNotNone(srs.extract_algorithm_from_ocr(raw))

    def test_real_answers_and_unrelated_photos_are_not_blank(self):
        for raw in (
            "1. เริ่มต้น\n2. รับค่า n\n3. แสดง n\n4. จบ",
            sheet(["", "รับจากผู้ใช้งาน", "ดำเนินการ", "แสดงผล"]),
            "ภาพแมวนั่งบนโต๊ะ",
            "1. ต้มน้ำ\n2. ใส่เส้น",
        ):
            with self.subTest(raw=raw[:25]):
                self.assertFalse(srs.is_blank_worksheet(raw))


# ผลหลังทำความสะอาดของใบงานเปล่า P01 จากดีบักจริง (OCR ไม่คืนเส้นช่องว่าง)
P01_BLANK_FROM_DEBUG = [
    "เริ่มต้น", "กำหนด =", "กำหนด =", "กำหนด =", "รับค่า",
    "คำนวณ = x", "คำนวณ = x", "คำนวณ = x", "แสดงผล , ,", "จบ",
]
PROBLEM_IDS = [f"P{number:02d}" for number in range(1, 13)]
# สิ่งที่แม่แบบพิมพ์ไว้: คำสั่ง/คำโครง เครื่องหมาย และเครื่องหมายคูณ
_PRINTED = re.compile(
    "|".join(map(re.escape, srs._OCR_SKELETON_WORDS))
    + r"|[=←+\-×÷≠≤≥<>,()]"
)


def plain(rows):
    return "\n".join(f"{n}. {text}" for n, text in enumerate(rows, 1))


def shapes(lines):
    """ข้อความธรรมดา และตารางเดียวบรรทัดเดียว (เลขข้ออยู่ช่องแยก)"""
    rows = []

    for line in lines:
        match = re.match(r"^(\d+\.)\s+(.*)$", line)
        number, text = match.groups() if match else ("", line.strip())
        rows.append(f"<tr><td>{number}</td><td>{text}</td><td></td></tr>")

    return {
        "ข้อความ": "\n".join(lines),
        "ตาราง": "<table>" + "".join(rows) + "</table>",
    }


def blank_line(line, times="x"):
    """บรรทัดของแม่แบบเปล่าที่สร้างจากเฉลย: คงเลขข้อ การย่อหน้า คำโครง และ
    เครื่องหมาย ; ชื่อตัวแปร คำ และตัวเลขทั้งหมดกลายเป็นช่องว่าง"""
    prefix = re.match(r"^\s*(?:\d+(?:\.\d+)?\.?\s+)?", line).group(0)
    printed = " ".join(_PRINTED.findall(line[len(prefix):]))

    return prefix + printed.replace("×", times)


class BlankTemplatePerProblemTest(unittest.TestCase):

    def answer_lines(self, problem_id):
        return get_problem(problem_id)["model_answer"].split("\n")

    def test_the_ten_lines_from_the_debug_output_are_blank(self):
        lines = plain(P01_BLANK_FROM_DEBUG).split("\n")

        for shape, raw in shapes(lines).items():
            with self.subTest(shape=shape):
                self.assertEqual(
                    srs.extract_algorithm_from_ocr(raw),
                    plain(P01_BLANK_FROM_DEBUG)
                )
                self.assertTrue(srs.is_blank_worksheet(raw))

    def test_blank_templates_of_every_problem(self):
        for problem_id in PROBLEM_IDS:
            for times in ("x", "X", "×", "*"):
                lines = [
                    blank_line(line, times)
                    for line in self.answer_lines(problem_id)
                ]

                for shape, raw in shapes(lines).items():
                    with self.subTest(
                        problem=problem_id, times=times, shape=shape
                    ):
                        self.assertTrue(srs.is_blank_worksheet(raw), raw)

    def test_blank_templates_with_ruled_blanks(self):
        for problem_id in PROBLEM_IDS:
            lines = [
                re.sub(r"(=|←)", r"___ \1 ___", blank_line(line))
                for line in self.answer_lines(problem_id)
            ]

            with self.subTest(problem=problem_id):
                self.assertTrue(srs.is_blank_worksheet("\n".join(lines)))

    def test_filled_sheets_of_every_problem_are_not_blank(self):
        for problem_id in PROBLEM_IDS:
            for times in ("×", "x"):
                lines = [
                    line.replace("×", times)
                    for line in self.answer_lines(problem_id)
                ]

                for shape, raw in shapes(lines).items():
                    with self.subTest(
                        problem=problem_id, times=times, shape=shape
                    ):
                        self.assertFalse(srs.is_blank_worksheet(raw), raw)

    def test_filling_any_single_line_makes_it_not_blank(self):
        for problem_id in PROBLEM_IDS:
            answer = self.answer_lines(problem_id)
            template = [blank_line(line) for line in answer]

            for index, line in enumerate(answer):
                if "".join(line.split()) == "".join(template[index].split()):
                    continue                # บรรทัดที่ไม่มีช่องให้เติม

                filled = list(template)
                filled[index] = line.replace("×", "x")

                for shape, raw in shapes(filled).items():
                    with self.subTest(
                        problem=problem_id, line=line.strip(), shape=shape
                    ):
                        self.assertFalse(srs.is_blank_worksheet(raw), raw)

    def test_answers_that_use_x_or_the_printed_words_still_count(self):
        for line in (
            "รับค่า จำนวนหน้า และ ราคาต่อหน้า", "คำนวณ รวม = a x b",
            "คำนวณ = a x b", "คำนวณ รวม = x", "คำนวณ x = a", "คำนวณ = x x 2",
            "คำนวณ = xx", "คำนวณ = x1 x", "รับค่า x", "แสดงผล x",
            "ถ้า x ≥ 20 แล้ว", "กำหนด x = 0", "คำนวณ = รวม x",
        ):
            rows = list(P01_BLANK_FROM_DEBUG)
            rows[4] = line

            for shape, raw in shapes(plain(rows).split("\n")).items():
                with self.subTest(line=line, shape=shape):
                    self.assertFalse(srs.is_blank_worksheet(raw))

    def test_printed_pieces_alone_are_never_an_answer(self):
        for line in (
            "คำนวณ = x", "คำนวณ = x x", "= x -", "คำนวณ x", "= X",
            "แสดงผล , ,", "แสดง และ", "รับค่า ใหม่", "กำหนด =",
            "ถ้า ≥ แล้ว", "มิฉะนั้น", "คำนวณ ___ = ___ x ___",
        ):
            with self.subTest(line=line):
                self.assertEqual(srs._line_content(line), "")


class BlankSheetFlowTest(_Base):

    def test_the_debug_sheet_is_refused_without_ai_or_counting(self):
        ai = []

        with unittest.mock.patch.object(
            main, "ask_ai", lambda p: ai.append(p) or "x"
        ):
            shown = self._photo(sheet(P01_BLANK_FROM_DEBUG))

        self.assertIn("ในภาพยังไม่มีคำตอบที่เขียน", shown)
        self.assertNotIn("อ่านได้ดังนี้", shown)
        self.assertNotIn("pending_ocr", self.session)
        self.assertEqual((ai, self.evaluations), ([], []))
        self.assertNotCounted()

    def test_blank_sheet_is_refused_and_nothing_happens(self):
        for name, rows in BLANK_SHEETS.items():
            with self.subTest(sheet=name):
                self.session = self._new_session()
                ai = []

                with unittest.mock.patch.object(
                    main, "ask_ai", lambda p: ai.append(p) or "x"
                ):
                    shown = self._photo(sheet(rows, name))

                self.assertIn(
                    "ในภาพยังไม่มีคำตอบที่เขียน ลองเติมข้อ 2 ก่อนแล้วถ่ายใหม่ "
                    "หรือพิมพ์ส่งก็ได้", shown,
                )
                self.assertNotIn("อ่านได้ดังนี้", shown)
                self.assertNotIn("pending_ocr", self.session)
                self.assertEqual(ai, [])
                self.assertNotCounted()

                self._say("ใช่")
                self.assertEqual(self.evaluations, [])

    def test_half_filled_sheet_goes_to_confirmation(self):
        for name, rows in HALF_FILLED.items():
            with self.subTest(sheet=name):
                self.session = self._new_session()

                shown = self._photo(sheet(rows))

                self.assertIn("อ่านได้ดังนี้", shown)
                self.assertIn("pending_ocr", self.session)
                self.assertNotCounted()

    def test_photo_mode_does_not_invite_typing(self):
        with unittest.mock.patch.object(main, "ALGORITHM_INPUT_MODE", "photo"):
            shown = self._photo(sheet(BLANK_SHEETS["รอบ 1 (ลำดับ)"]))

        self.assertIn("ในภาพยังไม่มีคำตอบที่เขียน", shown)
        self.assertNotIn("พิมพ์ส่ง", shown)


if __name__ == "__main__":
    unittest.main()
