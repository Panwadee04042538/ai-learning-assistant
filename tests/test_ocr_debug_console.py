"""
สวิตช์ดีบักผลอ่านภาพ: ปิดเป็นค่าเริ่มต้น พิมพ์เฉพาะหน้าจอเทอร์มินัล ไม่แสดง
ข้อมูลส่วนบุคคล และไม่เขียนไฟล์

    python -m pytest tests/test_ocr_debug_console.py
"""

import io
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

RAW = (
    "2) เขียนอัลกอริทึม\n<figure>\nคำบรรยายภาพเฉพาะดีบัก\n</figure>\n"
    "1. เริ่มต้น\n2. แสดงค่า cost\n3. จบ"
)


class Screen(io.StringIO):
    def __init__(self, terminal):
        super().__init__()
        self.terminal = terminal

    def isatty(self):
        return self.terminal


class OcrDebugTest(unittest.TestCase):

    def printed(self, raw, switch="1", terminal=True):
        screen = Screen(terminal)
        environment = {} if switch is None else {main.OCR_DEBUG_ENV: switch}

        with patch.dict(os.environ, environment), \
                patch.object(sys, "stdout", screen):
            if switch is None:
                os.environ.pop(main.OCR_DEBUG_ENV, None)

            with patch("builtins.open", side_effect=AssertionError("ห้ามเปิดไฟล์")):
                main.print_ocr_debug(raw)

        return screen.getvalue()

    def test_off_by_default_and_for_other_values(self):
        for switch in (None, "", "0", "true"):
            with self.subTest(switch=switch):
                self.assertEqual(self.printed(RAW, switch), "")

    def test_nothing_when_output_is_not_a_terminal(self):
        self.assertEqual(self.printed(RAW, terminal=False), "")

    def test_shows_raw_cleaned_and_figure_counts(self):
        shown = self.printed(RAW)
        raw_part, cleaned_part = shown.split("หลังทำความสะอาด")

        self.assertIn("คำบรรยายภาพเฉพาะดีบัก", raw_part)
        self.assertIn("<figure> เปิด 1 ปิด 1", raw_part)
        self.assertNotIn("คำบรรยายภาพเฉพาะดีบัก", cleaned_part)
        self.assertIn("1. เริ่มต้น", cleaned_part)

    def test_empty_and_missing_results(self):
        for raw in (None, ""):
            with self.subTest(raw=raw):
                self.assertIn("(ว่าง)", self.printed(raw))

    def test_personal_data_is_never_shown(self):
        shown = self.printed(RAW + "\nติดต่อ student@example.com")

        self.assertIn("จึงไม่แสดงเนื้อหา", shown)
        self.assertNotIn("example.com", shown)
        self.assertNotIn("เริ่มต้น", shown)


if __name__ == "__main__":
    unittest.main()
