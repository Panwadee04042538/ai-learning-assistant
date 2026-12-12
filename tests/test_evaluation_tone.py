"""
ฟีดแบ็กขั้น Evaluation ต้องไม่ตัดสินและไม่ถามต่อ: ผลที่ผู้เรียนเห็นไม่มี
คำต้องห้าม คำถาม หรือคำชวนให้ตอบต่อ แม้โมเดลจะไม่ทำตาม prompt (mock AI ทั้งหมด)

    python -m pytest tests/test_evaluation_tone.py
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

# คำที่คำสั่งระบุว่าห้าม
REQUIRED_FORBIDDEN = ("ขาด", "ยังไม่", "ต้อง", "ไม่ได้ระบุ")
INPUTS = ("ไม่รู้", "แก้ได้", "ได้ เพราะแทนค่าอื่นได้")

# ฟีดแบ็กแบบตัดสินที่เคยเจอจาก Typhoon และรูปแบบใกล้เคียง
BAD_REPLIES = (
    "คำตอบยังขาดการประเมินว่าอัลกอริทึมแก้ปัญหาได้ครบถ้วนหรือไม่",
    "คุณยังไม่ได้ระบุเหตุผลประกอบ",
    "ต้องระบุเหตุผลที่รองรับคำว่า \"ได้\" ให้ชัดเจนกว่านี้",
    "คุณตอบว่าได้\nคำตอบยังขาดเหตุผลประกอบการประเมิน",
    "คำตอบของคุณไม่ถูกต้อง ควรระบุสาเหตุ",
    "การทดสอบค่าเดียวไม่เพียงพอ",
    "คุณดูจากบรรทัดไหน?",
    "คิดว่าใช้ได้ไหมครับ",
    "ใช้กับค่าอื่นได้หรือเปล่า",
    "ลองกลับไปไล่ทีละบรรทัดดูนะ",
    "เล่าเพิ่มได้เลยว่าดูจากตรงไหน",
    "คุณบอกว่าแก้ได้ ลองเล่าเพิ่มว่าดูจากบรรทัดไหน",
    "",
)


class EvaluationToneTest(unittest.TestCase):

    def reply(self, answer, ai_reply):
        """ส่งคำตอบขั้น Evaluation ผ่าน handle_qp_response จริง คืนข้อความที่เห็น"""
        sent, saved = [], []

        class Sent:
            async def delete(self):
                pass

        class Channel:
            async def send(self, text=None, **kwargs):
                sent.append(text or "")
                return Sent()

        message = type("M", (), {})()
        message.author = type("A", (), {"id": 9991, "bot": False})()
        message.channel = Channel()
        message.content = answer
        session = {
            "learning_goal": "LG02", "lg_id": "LG02",
            "phase": "EVALUATION_QP", "qp_responses": [],
            "active_qp": {"phase": "Evaluation", "question_id": "Q09",
                          "system_question": "แก้ปัญหาได้หรือไม่ เพราะอะไร"},
            "session_id": "tone",
        }

        def ai(prompt):
            if isinstance(ai_reply, Exception):
                raise ai_reply
            return ai_reply

        with patch.object(main, "ask_ai", ai), \
                patch.object(main, "complete_learning_session",
                             lambda **kw: None), \
                patch.object(main, "add_metacognitive_response",
                             lambda **kw: saved.append(kw)):
            asyncio.run(main.handle_qp_response(message, session))

        shown = [
            t for t in sent
            if t not in (main.ROUND_COMPLETE_MESSAGE,
                         "กำลังสะท้อนคำตอบของคุณ...")
        ]
        self.assertEqual(sent[-1], main.ROUND_COMPLETE_MESSAGE)
        self.assertEqual(saved[0]["student_answer"], answer)
        self.assertEqual(saved[0]["feedback"], "\n".join(shown))

        return "\n".join(shown)

    def assertTone(self, text):
        self.assertTrue(text.strip())

        for word in REQUIRED_FORBIDDEN + main.EVALUATION_FORBIDDEN_WORDS:
            self.assertNotIn(word, text)

        for mark in ("?", "ไหม", "หรือเปล่า", "เล่าเพิ่ม", "ลอง", "บรรทัดไหน"):
            self.assertNotIn(mark, text.replace("ลองแทน", ""))

        for line in text.splitlines():
            self.assertFalse(
                main.is_evaluation_question_or_invitation(line), line
            )

    def test_the_three_required_inputs_never_show_forbidden_words(self):
        for answer in INPUTS:
            for bad in BAD_REPLIES:
                with self.subTest(answer=answer, reply=bad[:30]):
                    self.assertTone(self.reply(answer, bad))

    def test_when_the_ai_fails(self):
        for answer in INPUTS:
            with self.subTest(answer=answer):
                self.assertTone(self.reply(answer, RuntimeError("x")))

    def test_dont_know_starts_gently_without_inviting(self):
        text = self.reply("ไม่รู้", "คุณยังไม่ได้ตอบ")

        self.assertEqual(text, main.EVALUATION_FALLBACKS["dont_know"])
        self.assertTrue(text.startswith("ไม่เป็นไร"))

    def test_when_everything_is_cut_the_fallback_matches_the_answer(self):
        for answer, case in zip(INPUTS, ("dont_know", "no_reason", "reason")):
            with self.subTest(answer=answer):
                self.assertEqual(
                    self.reply(answer, "คุณดูจากอะไร? ลองเล่าเพิ่มดูนะ"),
                    main.EVALUATION_FALLBACKS[case],
                )

    def test_the_reflection_before_an_invitation_is_kept(self):
        for raw in (
            "คุณบอกว่าแก้ได้\nลองเล่าเพิ่มว่าดูจากบรรทัดไหน",
            "คุณบอกว่าแก้ได้ ลองเล่าเพิ่มว่าดูจากบรรทัดไหน",
            "คุณบอกว่าแก้ได้\nดูจากบรรทัดไหน?\nรู้สึกอย่างไร",
            "คุณบอกว่าแก้ได้ อยากให้บอกเพิ่มอีกนิด",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(
                    self.reply("แก้ได้", raw), "คุณบอกว่าแก้ได้"
                )

    def test_a_good_ai_reply_is_shown_unchanged(self):
        for answer, good in (
            ("ไม่รู้", "ไม่เป็นไร คุณบอกว่าตอนนี้ไม่แน่ใจ"),
            ("แก้ได้", "คุณบอกว่าอัลกอริทึมแก้ได้"),
            ("ได้ เพราะแทนค่าอื่นได้",
             "คุณบอกว่าได้ เพราะลองแทนค่าอื่นดูแล้ว"),
            ("ได้ เพราะแทนค่าอื่นได้",
             "คุณบอกว่าได้ โดยลองแทนค่าอื่นดูจากอัลกอริทึม"),
        ):
            with self.subTest(good=good):
                self.assertEqual(self.reply(answer, good), good)

    def test_counter_problems_get_no_guide_question_here(self):
        with patch.object(
            main, "_latest_counter_problem", lambda session, qp: True
        ), patch.object(
            main, "remove_bad_counter_advice",
            lambda text: ("คุณบอกว่าแก้ได้", True)
        ):
            self.assertEqual(
                self.reply("แก้ได้", "x"), "คุณบอกว่าแก้ได้"
            )

    def test_filtering_is_logged_with_the_raw_text(self):
        self.reply("แก้ได้", BAD_REPLIES[0])

        with open(srs.DEBUG_EVAL_LOG_PATH, encoding="utf-8") as file:
            lines = [json.loads(line) for line in file]

        self.assertEqual(lines[-1]["event"], "evaluation_feedback_filtered")
        self.assertEqual(lines[-1]["raw_feedback"], BAD_REPLIES[0])

    def test_fallbacks_themselves_are_clean(self):
        for text in main.EVALUATION_FALLBACKS.values():
            self.assertFalse(main.has_forbidden_evaluation_word(text), text)
            self.assertTone(text)


if __name__ == "__main__":
    unittest.main()
