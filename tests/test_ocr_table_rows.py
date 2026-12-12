"""
อ่านตาราง OCR ตามแถว และข้อความเมื่ออ่านภาพไม่พบอัลกอริทึม
ใช้ข้อความจำลองตามโครงใบงานจริง ไม่มีข้อมูลนักเรียน ไม่เรียก API

    python -m pytest tests/test_ocr_table_rows.py
"""

import asyncio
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
# import ทั้งโมดูล: ถ้า import คลาสมาตรง ๆ pytest จะรันเทสต์ของคลาสนั้นซ้ำ
from tests import test_load_30_sessions as _load  # noqa: E402

STEPS = (
    "เริ่มต้น", "รับค่า จำนวนหน้า และ ราคาต่อหน้า",
    "คำนวณ ยอดรวม = จำนวนหน้า x ราคาต่อหน้า", "ถ้า จำนวนหน้า ≥ 20 แล้ว",
    "ค่าบริการสุทธิ = ยอดรวม - 10", "มิฉะนั้น", "ค่าบริการสุทธิ = ยอดรวม",
    "แสดงผล ค่าบริการสุทธิ", "จบ",
)
EXPECTED = "\n".join(f"{n}. {step}" for n, step in enumerate(STEPS, 1))


def tr(*cells):
    return "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"


def heading(text, span=4):
    return f'<tr><td colspan="{span}">{text}</td></tr>'


def table(rows, one_line=True):
    glue = "" if one_line else "\n"

    return "<table>" + glue + glue.join(rows) + glue + "</table>"


def algorithm_rows(steps=STEPS):
    return [tr(f"{n}.", step, "", "") for n, step in enumerate(steps, 1)]


TOP = [
    tr("☑ ทำเอง", "☐ ถามเพื่อน", "", ""),
    heading("**1) เติมคำให้ครบ**"),
    tr("ข้อมูลนำเข้า", "จำนวนหน้า", "", ""),
]
PART2 = [
    heading("**2) เติมอัลกอริทึม**"),
    heading("เขียนใหม่ทั้งอัลกอริทึม ต้องมีเริ่มต้น / แสดงผล / จบ"),
]
REFLECTION = [
    heading("**สะท้อนหลังคุยกับบอท**"),
    tr("บอทบอกว่าอัลกอริทึมของฉัน", "☐ ถูกครบแล้ว", "☐ ถูกบางส่วน",
       "☐ ยังไม่ถูก"),
    tr("ที่ฉันเขียนผิดหรือยังขาด (บรรทัดที่ __ )", "", "", ""),
    tr("ครั้งหน้าฉันจะทำอย่างไร", "", "", ""),
]
PART3 = [
    heading("**3) ลองคิดเอง (ไม่ต้องเปิดบอท)**"),
    tr("หากมี... องศา", "☐ มีไข้", "☑ ไม่มีไข้", "เพราะ ___"),
]
REAL_SHEET = TOP + PART2 + algorithm_rows() + REFLECTION + PART3


class RealSheetTest(unittest.TestCase):

    def extract(self, raw):
        return srs.extract_algorithm_from_ocr(raw)

    def test_one_table_on_one_line_gives_exactly_nine_lines(self):
        raw = table(REAL_SHEET)
        self.assertNotIn("\n", raw)

        self.assertEqual(self.extract(raw), EXPECTED)
        self.assertFalse(srs.is_blank_worksheet(raw))

    def test_the_same_table_with_one_row_per_line(self):
        self.assertEqual(
            self.extract(table(REAL_SHEET, one_line=False)), EXPECTED
        )

    def test_several_tables_with_a_two_column_algorithm(self):
        raw = "\n".join([
            table(TOP),
            "**2) เติมอัลกอริทึม**",
            table([tr(f"{n}.", s) for n, s in enumerate(STEPS, 1)]),
            "สะท้อนหลังคุยกับบอท",
            table(REFLECTION[1:]),
            "**3) ลองคิดเอง (ไม่ต้องเปิดบอท)**",
            table(PART3[1:]),
        ])

        self.assertEqual(self.extract(raw), EXPECTED)

    def test_each_cut_works_from_its_heading_alone(self):
        # แถวใต้หัวข้อเป็นเลขข้อต่อจาก 9 และไม่มีคำของข้อ 3: ต้องตัดด้วยหัวข้อเอง
        extra = [tr("10.", "ข้อความส่วนอื่น", "", "")]

        for title in (
            "**สะท้อนหลังคุยกับบอท**", "**3) ลองคิดเอง (ไม่ต้องเปิดบอท)**",
            "ลองคิดเอง", "**3) ตอบคำถามต่อไปนี้**",
        ):
            for as_row in (True, False):
                with self.subTest(title=title, as_row=as_row):
                    tail = (
                        table(algorithm_rows() + [heading(title)] + extra)
                        if as_row else
                        f"{table(algorithm_rows())}\n{title}\n{table(extra)}"
                    )

                    self.assertEqual(self.extract(tail), EXPECTED)

    def test_numbered_rows_of_other_parts_never_join_the_algorithm(self):
        other = [
            tr("2.", "รอ 3 นาที", "", ""), tr("3.", "ต้มน้ำให้เดือด", "", "")
        ]
        layouts = {
            "ก่อน มีหัวข้อคั่น": TOP + other + PART2 + algorithm_rows(),
            "ก่อน ติดกัน": TOP + other + algorithm_rows(),
            "แถวเดียวติดกัน": other[:1] + algorithm_rows(),
            "หลัง ติดกัน": algorithm_rows() + other + REFLECTION + PART3,
            "หลัง มีหัวข้อคั่น": (
                algorithm_rows() + [heading("**4) เขียนเพิ่ม**")] + other
            ),
        }

        for label, rows in layouts.items():
            with self.subTest(layout=label):
                self.assertEqual(self.extract(table(rows)), EXPECTED)

    def test_a_heading_stops_the_block_even_if_numbers_continue(self):
        rows = (
            algorithm_rows(STEPS[:3]) + [heading("**หัวข้อถัดไป**")]
            + [tr("4.", "ข้อความส่วนอื่น", "", "")]
        )
        rows[0] = tr("1.", "เริ่มต้น", "", "")

        self.assertEqual(
            self.extract(table(rows)), "\n".join(EXPECTED.split("\n")[:3])
        )

    def test_a_full_width_algorithm_line_is_not_a_heading(self):
        rows = algorithm_rows()
        rows.insert(6, heading("**มิฉะนั้น**"))

        self.assertIn("9. จบ", self.extract(table(rows)))

    def test_step_three_written_with_a_bracket_is_not_part_three(self):
        raw = "1) เริ่มต้น\n2) รับค่า n\n**3) คำนวณ a = n**\n4) จบ"

        self.assertEqual(len(self.extract(raw).split("\n")), 4)

    def test_headings_are_never_read_as_numbered_rows(self):
        for title in (
            "**1) เติมคำให้ครบ**", "**2) เติมอัลกอริทึม**",
            "**3) ลองคิดเอง**",
        ):
            with self.subTest(title=title):
                self.assertIsNone(srs._row_number(title))

        for cell in ("1.", "2", "3)", "**4.**", "๕."):
            with self.subTest(cell=cell):
                self.assertIsNotNone(srs._row_number(cell))


class TableShapeTest(unittest.TestCase):

    SHORT = "1. เริ่มต้น\n2. แสดง x\n3. จบ"

    def check(self, raw, expected=None):
        self.assertEqual(
            srs.extract_algorithm_from_ocr(raw), expected or self.SHORT
        )

    def test_the_text_comes_from_the_second_filled_cell_only(self):
        self.check(table([
            tr("1.", "เริ่มต้น", "หมายเหตุครู"),
            tr("2.", "", "แสดง x", "อื่น"),
            tr("3.", "", "", "จบ"),
        ]))

    def test_unclosed_table_and_tags_still_give_the_readable_lines(self):
        full = table(algorithm_rows())

        for label, raw in {
            "ไม่ปิด table": full.replace("</table>", ""),
            "ไม่ปิด tr": full.replace("</tr>", ""),
            "ไม่ปิด td": full.replace("</td>", ""),
            "ไม่ปิดเลย": full.replace("</td>", "").replace("</tr>", "")
                             .replace("</table>", ""),
        }.items():
            with self.subTest(case=label):
                self.check(raw, EXPECTED)

    def test_cut_off_in_the_middle_of_a_tag(self):
        raw = table(algorithm_rows())
        cut = raw[:raw.rindex("</table>")] + "<tr><td"

        self.check(cut, EXPECTED)

    def test_text_after_an_unclosed_table_is_kept(self):
        self.check(
            "<table><tr><td>1.</td><td>เริ่มต้น</td></tr>"
            "<tr><td>2.</td><td>แสดง x</td></tr>\n3. จบ"
        )

    def test_nested_tables_and_header_cells(self):
        inner = table([
            tr("1.", "เริ่มต้น"), "<tr><th>2.</th><th>แสดง x</th></tr>",
            tr("3.", "จบ"),
        ])

        self.check(f"<table><tr><td>{inner}</td></tr></table>")

    def test_any_number_of_columns_and_attributes(self):
        for columns in (1, 2, 6):
            with self.subTest(columns=columns):
                rows = [
                    tr(*([f"{n}. {s}"] if columns == 1
                         else [f"{n}.", s] + [""] * (columns - 2)))
                    for n, s in enumerate(("เริ่มต้น", "แสดง x", "จบ"), 1)
                ]
                self.check(table(rows).replace(
                    "<td>", '<td class="c" style="x">'
                ))

    def test_breaks_and_entities_inside_cells(self):
        self.check(
            table([
                tr("1.", "เริ่มต้น"), tr("2.", "ถ้า a &gt;= 2<br>แสดง"),
                tr("3.", "จบ"),
            ]),
            "1. เริ่มต้น\n2. ถ้า a >= 2 แสดง\n3. จบ",
        )

    def test_plain_text_without_a_table_is_unchanged(self):
        self.check(self.SHORT)
        self.check(EXPECTED, EXPECTED)

    def test_images_links_and_figures_are_still_removed(self):
        self.check(
            "<figure>คำบรรยาย 1. เริ่มต้น</figure>\n" + table([
                tr("1.", "เริ่มต้น ![x](a.png)"), tr("2.", "แสดง x"),
                tr("3.", "จบ"),
            ]) + "\n<img src='a.png'>"
        )


class BlankSheetInOneTableTest(unittest.TestCase):

    def sheet(self, algorithm):
        return table(TOP + PART2 + algorithm + REFLECTION + PART3)

    def test_blank_answers_are_still_rejected(self):
        for label, rows in {
            "เลขข้ออย่างเดียว": [
                tr(f"{n}.", "", "", "") for n in range(1, 10)
            ],
            "มีโครงพิมพ์": [
                tr(f"{n}.", text, "", "") for n, text in enumerate(
                    ("เริ่มต้น", "รับค่า ___ , ___", "คำนวณ ___ = ___ x ___",
                     "ถ้า ___ ≥ ___ แล้ว", "___ = ___ - ___", "มิฉะนั้น",
                     "___ = ___", "แสดงผล ___", "จบ"), 1
                )
            ],
        }.items():
            with self.subTest(case=label):
                raw = self.sheet(rows)

                self.assertTrue(srs.is_blank_worksheet(raw))
                self.assertFalse(srs.contains_personal_data(raw))

    def test_one_filled_row_is_not_blank(self):
        rows = [tr(f"{n}.", "", "", "") for n in range(1, 10)]
        rows[1] = tr("2.", "รับค่า จำนวนหน้า", "", "")

        self.assertFalse(srs.is_blank_worksheet(self.sheet(rows)))


class NotFoundMessageTest(_load.LoadHarness):
    """ผ่าน flow รับภาพจริง mock เฉพาะ OCR"""

    USER = 6101
    FIRST = (
        "ไม่พบอัลกอริทึมในภาพ\n"
        "ถ่ายเฉพาะกรอบอัลกอริทึมข้อ 2 ให้เห็นทุกบรรทัด ภาพตรง "
        "แสงสว่าง ไม่ให้เห็นนิ้วหรือเงา หรือพิมพ์ส่งก็ได้\n"
        "ครั้งนี้ยังไม่นับเป็นครั้งที่ตอบ"
    )
    HINT = "ลองพิมพ์อัลกอริทึมส่งแทนได้เลย (ใส่หมายเลขข้อทีละบรรทัด)"
    BAD = "ภาพกระดาษ"
    GOOD = table(REAL_SHEET)

    def setUp(self):
        super().setUp()
        self.channel = _load.Channel()
        self.raw = self.BAD
        patcher = patch.object(
            main, "run_typhoon_ocr", lambda data, timeout=None: self.raw
        )
        patcher.start()
        self.patches.append(patcher)

    def photo(self, raw):
        self.raw = raw

        class Image:
            filename, content_type, size = "a.png", "image/png", 10

            async def read(self):
                return b"png"

        self.channel.sent.clear()
        asyncio.run(main.on_message(
            _load.message(self.USER, self.channel, "", [Image()])
        ))

        return self.channel.sent[-1]

    def start(self):
        asyncio.run(self.make_session(self.USER, "alg_text"))

        return main.pending_learning_sessions[self.USER]

    def test_hint_from_the_second_failure_and_reset_after_success(self):
        session = self.start()
        attempt = session.get("attempt", 1)

        self.assertEqual(self.photo(self.BAD), self.FIRST)
        self.assertEqual(self.photo(self.BAD), f"{self.FIRST}\n{self.HINT}")
        self.assertEqual(self.photo(self.BAD), f"{self.FIRST}\n{self.HINT}")

        self.assertIn("อ่านได้ดังนี้", self.photo(self.GOOD))
        self.assertNotIn("ocr_not_found_streak", session)
        self.assertEqual(self.photo(self.BAD), self.FIRST)

        self.assertEqual(session.get("attempt", 1), attempt)
        self.assertEqual(session.get("attempt_history", []), [])
        self.assertEqual(main.MAX_ATTEMPTS, 2)

    def test_cancel_and_a_new_problem_start_from_zero(self):
        self.start()
        self.photo(self.BAD)
        ctx = type("Ctx", (), {})()
        ctx.author, ctx.channel = _load.author(self.USER), self.channel
        ctx.send = self.channel.send
        asyncio.run(main.cancel.callback(ctx))
        self.start()

        self.assertEqual(self.photo(self.BAD), self.FIRST)

    def test_other_rejections_neither_count_nor_reset(self):
        self.start()
        self.photo(self.BAD)
        self.assertIn("อ่านภาพไม่ได้", self.photo("  "))

        self.assertEqual(self.photo(self.BAD), f"{self.FIRST}\n{self.HINT}")

    def test_photo_only_mode_never_asks_to_type(self):
        self.start()

        with patch.object(main, "ALGORITHM_INPUT_MODE", "photo"):
            self.photo(self.BAD)
            shown = self.photo(self.BAD)

        self.assertIn("ไม่พบอัลกอริทึมในภาพ", shown)
        self.assertNotIn("พิมพ์", shown)


if __name__ == "__main__":
    unittest.main()
