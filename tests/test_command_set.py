"""
ชุดคำสั่งที่เปิดใช้, !start, case_insensitive และส่งอัลกอริทึมได้สูงสุด 2 ครั้ง

    python -m pytest tests/test_command_set.py
"""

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

KEPT = ("register", "problem", "alg", "warmup", "cancel", "start")
REMOVED = (
    "learn", "wrapup", "ask", "evaluation",
    "hello", "planning", "monitoring", "help",
)


class CommandSetTest(unittest.TestCase):

    def test_kept_commands_exist(self):
        for name in KEPT:
            with self.subTest(name=name):
                self.assertIsNotNone(main.bot.get_command(name))

    def test_removed_commands_do_not_exist(self):
        for name in REMOVED:
            with self.subTest(name=name):
                self.assertIsNone(main.bot.get_command(name))

    def test_only_the_listed_commands_are_registered(self):
        self.assertEqual(sorted(c.name for c in main.bot.commands), sorted(KEPT))
        self.assertIsNone(main.bot.help_command)

    def test_commands_are_case_insensitive(self):
        self.assertTrue(main.bot.case_insensitive)

        for name in ("PROBLEM", "Alg", "WarmUp", "CANCEL", "Register"):
            with self.subTest(name=name):
                self.assertIsNotNone(main.bot.get_command(name))

    def test_start_is_five_plain_lines_naming_the_remaining_commands(self):
        calls = []

        class Ctx:
            async def send(self, text=None, **kwargs):
                calls.append((text, kwargs))

        asyncio.run(main.start.callback(Ctx()))

        self.assertEqual(len(calls), 1)
        text, kwargs = calls[0]
        self.assertEqual(kwargs, {})
        lines = text.split("\n")
        self.assertEqual(len(lines), 5)

        for line, name in zip(
            lines, ("register", "problem", "alg", "warmup", "cancel")
        ):
            self.assertTrue(line.startswith(f"!{name} "), line)

        self.assertNotIn("##", text)
        # ไม่มีอีโมจิ: มีแค่ ASCII และอักษรไทย
        self.assertIsNone(re.search(r"[^\x00-\x7f\u0e00-\u0e7f]", text))

        for name in REMOVED:
            self.assertNotIn(f"!{name}", text)


class TwoAttemptsDemoTest(unittest.TestCase):
    """DEMO: !problem P04 -> !alg -> Planning -> ผิด 1 -> Monitoring -> คำใบ้
    -> ผิด 2 -> สะท้อน"""

    USER_ID = 9911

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
                return "demo#9911"

        class Ctx:
            author = Author()
            channel = Channel()

            async def send(self, text=None, **kwargs):
                return await self.channel.send(text)

        self.ctx = Ctx()
        self.hints = []
        self.patches = [
            patch.object(main, "is_registered", lambda uid: True),
            patch.object(main, "get_student_id", lambda uid: "S-9911"),
            patch.object(main, "add_problem_log", lambda **kw: None),
            patch.object(
                main, "add_learning_log", lambda **kw: {"session_id": "demo"}
            ),
            patch.object(main, "update_learning_log", lambda **kw: None),
            patch.object(
                main, "add_hint_usage", lambda **kw: self.hints.append(kw)
            ),
            patch.object(main, "add_metacognitive_response", lambda **kw: None),
            patch.object(main, "complete_learning_session", lambda **kw: None),
            patch.object(main, "ask_ai", lambda prompt: "สะท้อนสั้น ๆ"),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in self.patches:
            patcher.stop()
        main.pending_learning_sessions.clear()
        main.active_problem_context.clear()

    def _say(self, text):
        message = type("M", (), {})()
        message.author = self.ctx.author
        message.channel = self.ctx.channel
        message.content = text
        asyncio.run(main.on_message(message))

    def _session(self):
        return main.pending_learning_sessions.get(self.USER_ID)

    def test_max_attempts_is_two(self):
        self.assertEqual(main.MAX_ATTEMPTS, 2)

    def test_two_wrong_answers_give_one_hint_then_the_evaluation_question(self):
        asyncio.run(main.problem.callback(self.ctx, "P04"))
        asyncio.run(main.alg.callback(self.ctx))
        self.assertEqual(self._session()["max_attempts"], 2)

        if self._session()["phase"] != "ALGORITHM_ANSWER":
            with patch.object(main, "ask_ai", lambda prompt: "รับทราบ"), \
                    patch.object(main, "ask_evaluation", lambda p: "รับทราบ"):
                self._say("ต้องรู้จำนวนหน้าและราคา")

        self.assertEqual(self._session()["phase"], "ALGORITHM_ANSWER")
        partial = {
            "success": True, "understanding_level": "PARTIAL",
            "feedback": "ยังไม่ครบ", "strength": "-",
            "improvement": "ลองอีกครั้ง", "next_action": "HINT",
            "response_type": "ALGORITHM_ANSWER",
        }
        wrong = "1. เริ่มต้น 2. แสดงค่า 3. จบ"

        with patch.object(
            main, "evaluate_student_response", lambda *a, **k: dict(partial)
        ):
            self.sent.clear()
            self._say(wrong)
            first = "\n".join(self.sent)

            self.assertNotIn("คำใบ้", first)
            self.assertNotIn("สะท้อนก่อนจบ", first)
            self.assertEqual(
                self._session()["phase"], "MONITORING_QP_POST_ALGORITHM"
            )

            self.sent.clear()
            self._say("ตรวจทีละขั้นแล้ว")
            after = "\n".join(self.sent)

            self.assertEqual(after.count("คำใบ้:"), 1)
            self.assertNotIn("ระดับที่", after)
            self.assertEqual(self._session()["phase"], "ALGORITHM_ANSWER")

            self.sent.clear()
            self._say(wrong)
            second = "\n".join(self.sent)

        self.assertNotIn("คำใบ้", second)
        self.assertIn("สะท้อนก่อนจบ", second)
        self.assertEqual(self._session()["phase"], "EVALUATION_QP")
        self.assertEqual(
            self._session()["pending_final_status"], "MAX_ATTEMPTS_REACHED"
        )
        self.assertEqual([h["hint_level"] for h in self.hints], [1])


if __name__ == "__main__":
    unittest.main()
