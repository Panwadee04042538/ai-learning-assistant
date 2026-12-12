"""
รูปแบบข้อความที่ผู้เรียนเห็น: ไม่มีอีโมจิ/หัวข้อ markdown (ยกเว้น 🟢🟡🔴),
การ์ดโจทย์, ข้อความ !alg, ผลวิเคราะห์ 2-3 บรรทัด และข้อความจบรอบ

    python -m pytest tests/test_message_format.py
"""

import ast
import asyncio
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
from services.problem_service import (  # noqa: E402
    format_problem_message, get_problem,
)

# ⚪ = ข้อความถูกตีกลับเพราะขาด "จบ"/"แสดงผล"
STATUS = "🟢🟡🔴⚪"
EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u23E9-\u23FA]"
)
HEADING = re.compile(r"(?m)^\s*#{1,6} ")
ALL_IDS = [f"P{number:02d}" for number in range(1, 16)]


def assert_plain(case, text):
    left = [c for c in EMOJI.findall(text) if c not in STATUS]
    case.assertEqual(left, [], text)
    case.assertIsNone(HEADING.search(text), text)


class ProblemCardTest(unittest.TestCase):

    def test_every_problem_card_is_plain_and_in_order(self):
        for problem_id in ALL_IDS:
            with self.subTest(problem=problem_id):
                problem = get_problem(problem_id)
                card = format_problem_message(problem)
                lines = card.split("\n")

                assert_plain(self, card)
                self.assertEqual(
                    lines[0], f"โจทย์ {problem_id} {problem['title']}"
                )
                separator = "─" * 13
                self.assertEqual(lines[1], separator)
                self.assertTrue(lines[2].startswith("**สถานการณ์:** "))
                self.assertEqual(lines[3], separator)
                self.assertTrue(lines[4].startswith("**Input:** "))
                self.assertEqual(
                    lines[-3], f"**Output:** {problem['output']}"
                )
                self.assertEqual(lines[-2], separator)
                self.assertEqual(lines[-1], "พิมพ์ !alg เมื่อพร้อม")
                self.assertEqual(lines.count(separator), 3)
                self.assertNotIn("---", card)
                # ตัวหนาครบคู่ และมีเฉพาะป้ายหัวข้อ
                bold = re.findall(r"\*\*([^*\n]+)\*\*", card)
                label = (
                    "อัลกอริทึมที่กำหนด:" if problem.get("buggy_algorithm")
                    else "Process:"
                )
                self.assertEqual(
                    bold, ["สถานการณ์:", "Input:", label, "Output:"]
                )
                self.assertEqual(card.count("**"), 8)
                self.assertNotIn(problem["structure"], card)

                if problem.get("buggy_algorithm"):
                    self.assertEqual(lines[5], "**อัลกอริทึมที่กำหนด:**")
                    self.assertIn(problem["buggy_algorithm"], card)
                    self.assertNotIn("Process", card)
                else:
                    self.assertEqual(
                        lines[5], f"**Process:** {problem['process']}"
                    )
                    self.assertEqual(len(lines), 9)

                self.assertNotIn(problem["model_answer"], card)


class ResultMessageTest(unittest.TestCase):

    def test_two_lines_with_status_icon(self):
        for level, icon in (
            ("PARTIAL", "🟡"), ("NEEDS_IMPROVEMENT", "🔴"), ("GOOD", "🟢")
        ):
            with self.subTest(level=level):
                text = main.format_result_message(
                    level, "ฟีดแบ็ก", "มีขั้นรับค่า\nและจบ", "เพิ่มเงื่อนไข"
                )
                correct, retry = (
                    ("ถูกต้อง", "ลองดูอีกครั้ง") if level == "GOOD"
                    else ("ส่วนที่ถูก", "ส่วนที่ควรดูอีกครั้ง")
                )
                self.assertEqual(
                    text,
                    f"{icon} {correct}: มีขั้นรับค่า และจบ\n"
                    f"{retry}: เพิ่มเงื่อนไข",
                )
                self.assertNotIn("ถูกแล้ว", text)

    def test_feedback_is_never_labelled_correct_when_not_green(self):
        text = main.format_result_message("PARTIAL", "ยังขาดเงื่อนไข", "", "")

        self.assertEqual(text, "🟡 ส่วนที่ควรดูอีกครั้ง: ยังขาดเงื่อนไข")

    def test_green_without_strength_uses_feedback(self):
        self.assertEqual(
            main.format_result_message("GOOD", "ครบทุกขั้น", "-", "-"),
            "🟢 ถูกต้อง: ครบทุกขั้น",
        )

    def test_auto_green_uses_the_verified_text(self):
        self.assertEqual(
            main.format_result_message(
                "GOOD", "ข้อความตัวตรวจ", "ข้อความเดิม", "", auto_green=True
            ),
            "🟢 ถูกต้อง: ข้อความตัวตรวจ",
        )

    def test_nothing_left_still_says_what_to_do(self):
        self.assertIn(
            "ส่วนที่ควรดูอีกครั้ง: ",
            main.format_result_message("PARTIAL", "", "", ""),
        )

    def test_ai_emoji_and_headings_are_removed_from_display(self):
        text = main.format_result_message(
            "PARTIAL", "", "### 💪 รับค่าแล้ว 😊", "ลองดูเงื่อนไข ✅"
        )
        self.assertEqual(
            text,
            "🟡 ส่วนที่ถูก: รับค่าแล้ว\n"
            "ส่วนที่ควรดูอีกครั้ง: ลองดูเงื่อนไข"
        )
        self.assertEqual(main.clean_bot_text("🟢🟡🔴 ok"), "🟢🟡🔴 ok")


class NoEmojiInLiveStringsTest(unittest.TestCase):
    """สแกนข้อความในโค้ดที่ยังใช้งาน (ข้ามฟังก์ชันของ !learn ที่ปิดไปแล้ว)"""

    DEAD = ("learn", "start_learn_flow")

    def test_no_emoji_or_markdown_heading_in_runtime_strings(self):
        for name in (
            "main.py", "services/problem_service.py",
            "student_response_service.py",
        ):
            with open(os.path.join(ROOT, name), encoding="utf-8") as file:
                tree = ast.parse(file.read())

            skip = set()

            for node in ast.walk(tree):
                dead = isinstance(
                    node, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and "learn_" in node.name + "_" and (
                    "learning" not in node.name
                )
                is_print = (
                    isinstance(node, ast.Call)
                    and getattr(node.func, "id", "") == "print"
                )
                status = isinstance(node, ast.Assign) and any(
                    getattr(t, "id", "") == "_EMOJI_PATTERN"
                    for t in node.targets
                )

                if dead or is_print or status:
                    skip.update(id(child) for child in ast.walk(node))

            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Constant)
                    and isinstance(node.value, str)
                    and id(node) not in skip
                ):
                    with self.subTest(file=name, line=node.lineno):
                        assert_plain(self, node.value)


class SessionMessagesTest(unittest.TestCase):

    USER_ID = 9931

    def setUp(self):
        main.pending_learning_sessions.clear()
        main.active_problem_context.clear()
        self.sent = []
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
                return "fmt#9931"

        class Ctx:
            author = Author()
            channel = Channel()

            async def send(self, text=None, **kwargs):
                return await self.channel.send(text)

        self.ctx = Ctx()
        result = {
            "success": True, "understanding_level": "PARTIAL",
            "feedback": "ยังไม่ครบ", "strength": "มีขั้นรับค่า",
            "improvement": "ดูเงื่อนไข", "next_action": "HINT",
            "response_type": "ALGORITHM_ANSWER",
        }
        self.patches = [
            patch.object(main, "is_registered", lambda uid: True),
            patch.object(main, "get_student_id", lambda uid: "S-9931"),
            patch.object(
                main, "add_learning_log", lambda **kw: {"session_id": "f"}
            ),
            patch.object(main, "update_learning_log", lambda **kw: None),
            patch.object(main, "add_hint_usage", lambda **kw: None),
            patch.object(main, "add_metacognitive_response", lambda **kw: None),
            patch.object(main, "complete_learning_session", lambda **kw: None),
            patch.object(main, "ask_ai", lambda prompt: "✅ ยังขาดเหตุผล"),
            patch.object(
                main, "evaluate_student_response", lambda *a, **k: dict(result)
            ),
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
        for item in self.sent:
            assert_plain(self, item)
        return list(self.sent)

    def test_whole_round(self):
        problem = get_problem("P04")
        main.active_problem_context[self.USER_ID] = problem
        asyncio.run(main.start_algorithm_flow(self.ctx, None))
        question = main.pending_learning_sessions[self.USER_ID]["active_qp"][
            "system_question"
        ]
        self.assertEqual(self.sent, [f"โจทย์ P04\n\n{question}"])

        sent = self._say("ต้องรู้จำนวนหน้า")
        self.assertEqual(
            sent[-2:], ["ยังขาดเหตุผล", main.send_algorithm_message()]
        )
        joined = "\n".join(sent)
        self.assertNotIn(problem["situation"], joined)
        self.assertNotIn("รับค่า...", joined)

        sent = self._say("1. เริ่มต้น 2. แสดงค่า 3. จบ")
        self.assertEqual(
            sent[1],
            "🟡 ส่วนที่ถูก: มีขั้นรับค่า\n"
            "ส่วนที่ควรดูอีกครั้ง: ดูเงื่อนไข"
        )

        sent = self._say("ตรวจแล้ว")
        self.assertIn("ยังขาดเหตุผล", sent)
        self.assertTrue(sent[-1].startswith("คำใบ้: "))

        self._say("1. เริ่มต้น 2. แสดงค่า 3. จบ")
        sent = self._say("ยังไม่ครบ")
        # ขั้น Evaluation กรองคำตัดสิน ("ขาด") แล้วใช้ข้อความกลาง
        self.assertEqual(
            sent[-2:],
            [main.EVALUATION_FALLBACKS["no_reason"], "จบรอบนี้แล้ว"],
        )


if __name__ == "__main__":
    unittest.main()
