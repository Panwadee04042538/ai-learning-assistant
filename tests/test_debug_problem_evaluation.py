"""
ทดสอบการประเมินคำตอบของโจทย์ตรวจสอบจุดผิด (P10-P12 ที่มี buggy_algorithm)

นักเรียนส่ง "อัลกอริทึมที่แก้แล้ว" ผ่าน !alg ระบบต้องเทียบตรรกะกับ model_answer
(ผ่าน Typhoon) ไม่ใช่ดูแค่ความครบ 5 องค์ประกอบ ทุกเทสต์ใช้ mock แทน Typhoon

วิธีรัน (จากโฟลเดอร์หลักของโปรเจกต์):
    python -m unittest tests.test_debug_problem_evaluation -v
"""

import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ.setdefault("TYPHOON_API_KEY", "test")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("DISCORD_TOKEN", "test")

import main  # noqa: E402
import student_response_service as srs  # noqa: E402
from services.problem_service import get_problem  # noqa: E402


P10 = get_problem("P10")
P05 = get_problem("P05")

P10_BUG_INFO = {
    "bug_type": P10["bug_type"],
    "bug_location": P10["bug_location"],
}

# P10 ที่ยังผิด (< แทน ≤) ครบ 5 องค์ประกอบ
P10_STILL_BUGGY = (
    "1. เริ่มต้น 2. รับค่า weight 3. ถ้า weight < 2 shipping = 40 "
    "มิฉะนั้น shipping = 60 4. แสดงค่า shipping 5. จบ"
)

# P10 ที่แก้แล้ว (≤ ผ่าน <= และต่างแค่ "สิ้นสุด")
P10_FIXED = (
    "1. เริ่มต้น 2. รับค่า weight 3. ถ้า weight <= 2 shipping = 40 "
    "มิฉะนั้น shipping = 60 4. แสดงค่า shipping 5. สิ้นสุด"
)

PRAISE_WORD = "ถูกต้อง"

_LOG_TMPDIR = None
_LOG_PATCH = None


def setUpModule():
    """ทุกเทสต์ในไฟล์นี้เขียน log การประเมินลงโฟลเดอร์ชั่วคราว ไม่แตะ logs/ จริง"""
    global _LOG_TMPDIR, _LOG_PATCH
    _LOG_TMPDIR = tempfile.mkdtemp()
    _LOG_PATCH = patch.object(
        srs, "DEBUG_EVAL_LOG_PATH",
        os.path.join(_LOG_TMPDIR, "logs", "typhoon_eval.jsonl")
    )
    _LOG_PATCH.start()


def tearDownModule():
    _LOG_PATCH.stop()
    shutil.rmtree(_LOG_TMPDIR, ignore_errors=True)


class FakeTyphoon:
    """mock ของ llm_function เก็บ prompt ที่ถูกส่งมา แล้วตอบ JSON ที่กำหนด"""

    def __init__(self, payload):
        self.payload = payload
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return json.dumps(self.payload, ensure_ascii=False)


def evaluate(answer, llm, problem=P10, bug_info=P10_BUG_INFO):
    kwargs = {"bug_info": bug_info} if bug_info else {}
    return srs.evaluate_student_response(
        "LG05", problem["situation"], answer, llm,
        [], None, None,
        problem["output"], problem["model_answer"],
        **kwargs
    )


class BuggyAnswerTest(unittest.TestCase):

    def setUp(self):
        # Typhoon จำลองที่ "เผลอ" ชมว่าถูกต้องทั้งที่ไม่เทียบเท่า
        # (ตัวอย่างจริงที่เจอ) แต่รายงาน matches_model_answer=false
        self.llm = FakeTyphoon({
            "response_type": "ALGORITHM_ANSWER",
            "understanding_level": "GOOD",
            "feedback": "เขียนอัลกอริทึมที่ถูกต้อง ประมวลผลเงื่อนไขอย่างถูกต้อง",
            "strength": "ตรรกะถูกต้อง",
            "improvement": "",
            "progress": "",
            "next_action": "CONTINUE",
            "matches_model_answer": False,
        })
        self.result = evaluate(P10_STILL_BUGGY, self.llm)

    def test_prompt_contains_model_answer_and_bug_info(self):
        prompt = self.llm.prompts[0]
        self.assertIn(P10["model_answer"], prompt)
        self.assertIn(P10["bug_type"], prompt)
        self.assertIn(P10["bug_location"], prompt)
        self.assertIn("matches_model_answer", prompt)

    def test_level_is_not_good(self):
        self.assertNotEqual(self.result["understanding_level"], "GOOD")
        self.assertEqual(self.result["understanding_level"], "PARTIAL")
        self.assertEqual(self.result["next_action"], "HINT")

    def test_no_praise_word_in_any_user_facing_text(self):
        for field in ("feedback", "strength", "improvement", "progress"):
            self.assertNotIn(PRAISE_WORD, self.result[field], field)

    def test_feedback_gives_testing_hint_without_revealing_bug(self):
        text = self.result["feedback"] + self.result["improvement"]
        self.assertIn("ครบองค์ประกอบ", text)
        self.assertIn(srs.DEBUG_MISMATCH_IMPROVEMENT, text)
        self.assertNotIn(P10["bug_type"], text)
        self.assertNotIn(P10["bug_location"], text)

    def test_partial_from_typhoon_still_has_praise_removed(self):
        llm = FakeTyphoon({
            "response_type": "ALGORITHM_ANSWER",
            "understanding_level": "PARTIAL",
            "feedback": "เงื่อนไขถูกต้องแล้ว",
            "strength": "", "improvement": "", "progress": "",
            "next_action": "HINT",
            "matches_model_answer": False,
        })
        result = evaluate(P10_STILL_BUGGY, llm)
        self.assertEqual(result["understanding_level"], "PARTIAL")
        self.assertNotIn(PRAISE_WORD, result["feedback"])


LEAKY_IMPROVEMENT = (
    "ลองตรวจสอบเงื่อนไขในขั้นตอนที่ 3 ... ถ้า weight = 2 "
    "จะได้ค่า shipping เท่าไร"
)


def mismatch_payload(**overrides):
    payload = {
        "response_type": "ALGORITHM_ANSWER",
        "understanding_level": "PARTIAL",
        "feedback": "คุณเขียนครบองค์ประกอบแล้ว",
        "strength": "มีขั้นตอนครบ",
        "improvement": "",
        "progress": "",
        "next_action": "HINT",
        "matches_model_answer": False,
    }
    payload.update(overrides)
    return payload


class LeakGuardTest(unittest.TestCase):
    """guard ต้องกันการเฉลยด้วยโค้ด ไม่พึ่ง prompt อย่างเดียว"""

    def test_leaky_improvement_replaced_with_fallback(self):
        llm = FakeTyphoon(mismatch_payload(improvement=LEAKY_IMPROVEMENT))

        result = evaluate(P10_STILL_BUGGY, llm)

        self.assertEqual(
            result["improvement"], srs.DEBUG_MISMATCH_IMPROVEMENT
        )
        self.assertNotIn("ขั้นตอนที่ 3", result["improvement"])
        self.assertNotIn("weight = 2", result["improvement"])

    def test_non_leaky_typhoon_improvement_is_also_replaced(self):
        llm = FakeTyphoon(mismatch_payload(improvement="ลองทดสอบดูอีกครั้ง"))

        result = evaluate(P10_STILL_BUGGY, llm)

        self.assertEqual(
            result["improvement"], srs.DEBUG_MISMATCH_IMPROVEMENT
        )

    def test_feedback_sentence_with_step_number_replaced(self):
        llm = FakeTyphoon(mismatch_payload(
            feedback=(
                "คุณเขียนครบองค์ประกอบแล้ว\n"
                "แต่ขั้นตอนที่ 3 ยังน่าสงสัย ลองตรวจดูอีกครั้ง"
            )
        ))

        result = evaluate(P10_STILL_BUGGY, llm)

        self.assertNotIn("ขั้นตอนที่ 3", result["feedback"])
        self.assertIn(srs.DEBUG_NEUTRAL_SENTENCE, result["feedback"])
        self.assertIn("ครบองค์ประกอบ", result["feedback"])

    def test_unpunctuated_text_with_leak_is_replaced_whole(self):
        # ไทยไม่มีเครื่องหมายจบประโยค ถ้าแยกไม่ได้ให้แทนทั้งช่อง (ปลอดภัยไว้ก่อน)
        llm = FakeTyphoon(mismatch_payload(
            feedback="คุณเขียนครบองค์ประกอบแล้ว แต่ขั้นตอนที่ 3 ยังน่าสงสัย"
        ))

        result = evaluate(P10_STILL_BUGGY, llm)

        self.assertEqual(result["feedback"], srs.DEBUG_NEUTRAL_SENTENCE)

    def test_leak_patterns_removed_from_all_visible_fields(self):
        cases = [
            "ดูที่บรรทัดที่ 3 อีกครั้ง",
            "ดูที่ข้อ 4 อีกครั้ง",
            "ลองเทียบว่า weight < 2 หรือไม่",
            "ลองเทียบว่า weight <= 2 หรือไม่",
            "ลองเทียบว่า weight ≤ 2 หรือไม่",
            "ลองเทียบว่า weight > 2 หรือไม่",
            "ลองเทียบว่า weight >= 2 หรือไม่",
            "ลองเทียบว่า weight ≥ 2 หรือไม่",
            "ถ้า weight = 2 จะเป็นอย่างไร",
        ]
        for text in cases:
            for field in ("feedback", "strength", "progress"):
                with self.subTest(text=text, field=field):
                    llm = FakeTyphoon(mismatch_payload(**{field: text}))

                    result = evaluate(P10_STILL_BUGGY, llm)

                    self.assertEqual(
                        result[field], srs.DEBUG_NEUTRAL_SENTENCE
                    )

    def test_praise_word_still_enforced(self):
        llm = FakeTyphoon(mismatch_payload(feedback="เงื่อนไขถูกต้องแล้ว"))

        result = evaluate(P10_STILL_BUGGY, llm)

        self.assertNotIn(PRAISE_WORD, result["feedback"])

    def test_student_answer_field_is_not_modified(self):
        llm = FakeTyphoon(mismatch_payload(improvement=LEAKY_IMPROVEMENT))

        result = evaluate(P10_STILL_BUGGY, llm)

        self.assertEqual(result["student_answer"], P10_STILL_BUGGY.strip())


class FixedAnswerTest(unittest.TestCase):

    def test_equivalent_answer_is_evaluated_as_before(self):
        llm = FakeTyphoon({
            "response_type": "ALGORITHM_ANSWER",
            "understanding_level": "GOOD",
            "feedback": "อัลกอริทึมของคุณตรงตามโจทย์ ผลลัพธ์ถูกต้องทุกกรณี",
            "strength": "ตรวจเงื่อนไขครบ",
            "improvement": "",
            "progress": "",
            "next_action": "CONTINUE",
            "matches_model_answer": True,
        })

        result = evaluate(P10_FIXED, llm)

        self.assertEqual(result["understanding_level"], "GOOD")
        self.assertEqual(result["next_action"], "CONTINUE")
        self.assertIn(PRAISE_WORD, result["feedback"])
        self.assertNotIn("debug_mismatch", result)

    def test_equivalent_answer_text_is_not_touched_by_leak_guard(self):
        payload = {
            "response_type": "ALGORITHM_ANSWER",
            "understanding_level": "GOOD",
            "feedback": "ขั้นตอนที่ 3 ใช้ weight <= 2 ได้ตรงตามโจทย์",
            "strength": "ถ้า weight = 2 ได้ค่าส่ง 40",
            "improvement": "ดูข้อ 4 เพิ่มเติม",
            "progress": "",
            "next_action": "CONTINUE",
            "matches_model_answer": True,
        }
        llm = FakeTyphoon(payload)

        result = evaluate(P10_FIXED, llm)

        for field in ("feedback", "strength", "improvement"):
            self.assertEqual(result[field], payload[field])
        self.assertEqual(result["understanding_level"], "GOOD")

    def test_missing_flag_leaves_typhoon_result_untouched(self):
        llm = FakeTyphoon({
            "response_type": "ALGORITHM_ANSWER",
            "understanding_level": "GOOD",
            "feedback": "ครบถ้วน", "strength": "", "improvement": "",
            "progress": "", "next_action": "CONTINUE",
        })

        result = evaluate(P10_FIXED, llm)

        self.assertEqual(result["understanding_level"], "GOOD")


class NormalProblemUnchangedTest(unittest.TestCase):

    def test_prompt_identical_without_bug_info(self):
        base = srs.build_evaluation_prompt(
            "LG03", P05["situation"], "คำตอบ", [], None, None,
            P05["output"], P05["model_answer"]
        )
        explicit_none = srs.build_evaluation_prompt(
            "LG03", P05["situation"], "คำตอบ", [], None, None,
            P05["output"], P05["model_answer"], bug_info=None
        )
        with_bug = srs.build_evaluation_prompt(
            "LG03", P05["situation"], "คำตอบ", [], None, None,
            P05["output"], P05["model_answer"], bug_info=P10_BUG_INFO
        )

        self.assertEqual(base, explicit_none)
        self.assertNotIn("DEBUG PROBLEM", base)
        self.assertNotIn("matches_model_answer", base)
        # prompt ของโจทย์ตรวจสอบจุดผิด = prompt ปกติ + ส่วนเพิ่มท้าย
        self.assertTrue(with_bug.startswith(base))

    def test_normal_problem_evaluation_sends_unchanged_prompt(self):
        llm = FakeTyphoon({
            "response_type": "ALGORITHM_ANSWER",
            "understanding_level": "GOOD",
            "feedback": "ถูกต้อง", "strength": "", "improvement": "",
            "progress": "", "next_action": "CONTINUE",
        })
        answer = (
            "1. เริ่มต้น 2. รับค่า items, price 3. cost = items × price "
            "4. ถ้า items >= 5 cost = cost - 15 5. แสดงค่า cost 6. จบ"
        )

        result = evaluate(answer, llm, problem=P05, bug_info=None)

        expected = srs.build_evaluation_prompt(
            "LG05", P05["situation"], answer, [], None, None,
            P05["output"], P05["model_answer"]
        )
        self.assertEqual(llm.prompts, [expected])
        # โจทย์ปกติ: ไม่ผ่าน guard จึงยังคงคำว่า "ถูกต้อง" ได้ตามเดิม
        self.assertEqual(result["understanding_level"], "GOOD")
        self.assertEqual(result["feedback"], "ถูกต้อง")


class NormalProblemTextUntouchedTest(unittest.TestCase):

    def test_normal_problem_gets_no_debug_guard_but_no_values_either(self):
        payload = {
            "response_type": "ALGORITHM_ANSWER",
            "understanding_level": "PARTIAL",
            "feedback": "ลองดูขั้นตอนที่ 4 ว่า items >= 5 ครบหรือไม่",
            "strength": "", "improvement": "ถ้า items = 5 จะได้ส่วนลดหรือไม่",
            "progress": "", "next_action": "HINT",
            "matches_model_answer": False,
        }
        llm = FakeTyphoon(payload)

        result = evaluate("1. เริ่มต้น 2. รับค่า items 3. แสดงค่า cost 4. จบ",
                          llm, problem=P05, bug_info=None)

        # ตัวกันของโจทย์ debug ไม่ทำงาน ; ข้อความที่บอกค่าเกณฑ์ถูกตัดโดย
        # ตัวกันเฉลย (กติกาใหม่: ผลที่ยังไม่ผ่านห้ามบอกค่า)
        self.assertNotIn("debug_mismatch", result)
        self.assertTrue(result["answer_leak_filtered"])
        self.assertEqual(result["feedback"], "")
        self.assertEqual(
            result["improvement"], srs.REVIEW_PART_DEFAULT
        )


class SessionWiringTest(unittest.TestCase):
    """!alg ต้องเก็บ bug_info เฉพาะโจทย์ที่มี buggy_algorithm"""

    def setUp(self):
        main.pending_learning_sessions.clear()
        main.active_problem_context.clear()
        self.sent = []

        class Author:
            id = 9777
            bot = False

            def __str__(self):
                return "tester#9777"

        class Ctx:
            author = Author()

            async def send(inner, text=None, **kwargs):
                self.sent.append(text or "")

        self.ctx = Ctx()
        self.patches = [
            patch.object(main, "is_registered", lambda uid: True),
            patch.object(main, "get_student_id", lambda uid: "S-9777"),
            patch.object(
                main, "add_learning_log", lambda **kw: {"session_id": "t"}
            ),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        main.pending_learning_sessions.clear()

    def _start(self, problem_id):
        asyncio.run(
            main._start_problem_algorithm_session(
                self.ctx, get_problem(problem_id)
            )
        )
        return main.pending_learning_sessions[self.ctx.author.id]

    def test_buggy_problem_session_has_bug_info(self):
        session = self._start("P10")
        self.assertEqual(
            session["bug_info"],
            {
                "problem_id": "P10",
                **P10_BUG_INFO,
                "buggy_algorithm": P10["buggy_algorithm"],
            }
        )

    def test_normal_problem_session_has_no_bug_info(self):
        session = self._start("P05")
        self.assertIsNone(session["bug_info"])


TRY_PROBLEM_DEBUG_NOTE = (
    "ส่งอัลกอริทึม (Algorithm) ที่แก้ไขแล้วของคุณ "
    "พร้อมอธิบายสั้น ๆ ว่าอัลกอริทึมเดิมผิดอย่างไร และคุณแก้ไขอะไรไป\n"
    "ถ่ายภาพกรอบอัลกอริทึมส่งได้ หรือพิมพ์ส่งก็ได้\n"
    "ถ้าพิมพ์ ให้พิมพ์อัลกอริทึมทีละบรรทัด แล้วขึ้นบรรทัดใหม่ "
    "เขียนว่า \"อธิบาย:\" ตามด้วยเหตุผล"
)


class TryProblemMessageTest(unittest.TestCase):
    """ข้อความขั้น "✏️ ลองทำโจทย์" หลังตอบคำถาม Monitoring ขั้นแรก"""

    def setUp(self):
        main.pending_learning_sessions.clear()
        self.sent = []
        test = self

        class Channel:
            async def send(inner, text=None, **kwargs):
                test.sent.append(text or "")
                return Message(None, "")

        class Author:
            id = 9778
            bot = False

            def __str__(self):
                return "tester#9778"

        class Message:
            def __init__(inner, author, content):
                inner.author = author
                inner.content = content
                inner.channel = Channel()

            async def delete(inner):
                pass

        class Ctx:
            author = Author()

            async def send(inner, text=None, **kwargs):
                test.sent.append(text or "")

        self.ctx = Ctx()
        self.message = Message(self.ctx.author, "จำลองแล้วได้ผลตามนี้")
        self.patches = [
            patch.object(main, "is_registered", lambda uid: True),
            patch.object(main, "get_student_id", lambda uid: "S-9778"),
            patch.object(
                main, "add_learning_log", lambda **kw: {"session_id": "t"}
            ),
            patch.object(main, "add_metacognitive_response", lambda **kw: None),
            patch.object(main, "ask_ai", lambda prompt: "feedback จำลอง"),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        main.pending_learning_sessions.clear()

    def _answer_first_question(self, problem):
        asyncio.run(
            main._start_problem_algorithm_session(self.ctx, problem)
        )
        session = main.pending_learning_sessions[self.ctx.author.id]
        self.assertEqual(session["phase"], "MONITORING_QP")
        self.sent.clear()

        asyncio.run(main.handle_qp_response(self.message, session))

        return session, self.sent[-1]

    def test_debug_problem_try_message_tells_what_to_submit(self):
        session, try_message = self._answer_first_question(P10)

        # ไม่พิมพ์ข้อความโจทย์ซ้ำ
        self.assertNotIn(P10["situation"], try_message)
        self.assertEqual(try_message, TRY_PROBLEM_DEBUG_NOTE.strip())
        # ไม่เฉลยจุดผิดและไม่เพิ่มคำถาม
        self.assertNotIn(P10["bug_type"], try_message)
        self.assertNotIn(P10["bug_location"], try_message)
        self.assertNotIn("?", try_message)
        # flow เดิม: ขึ้นขั้นส่งอัลกอริทึมตามปกติ
        self.assertEqual(session["phase"], "ALGORITHM_ANSWER")

    def test_normal_problem_try_message_unchanged(self):
        problem = {
            "id": "P-LG05", "lg": ["LG05"], "situation": "สถานการณ์ทดสอบ",
        }

        session, try_message = self._answer_first_question(problem)

        self.assertEqual(try_message, main.send_algorithm_message())
        self.assertNotIn("ที่แก้ไขแล้ว", try_message)
        self.assertEqual(session["phase"], "ALGORITHM_ANSWER")



class DebugPromptRulesTest(unittest.TestCase):

    def _prompt(self, bug_info):
        return srs.build_evaluation_prompt(
            "LG05", P10["situation"], "คำตอบ", [], None, None,
            P10["output"], P10["model_answer"], bug_info=bug_info
        )

    def test_swap_rule_present_only_for_debug_problems(self):
        debug_prompt = self._prompt(P10_BUG_INFO)
        normal_prompt = self._prompt(None)

        self.assertIn("ไม่ขึ้นต่อกัน", debug_prompt)
        self.assertIn("สลับลำดับกันไม่ได้", debug_prompt)
        self.assertNotIn("ไม่ขึ้นต่อกัน", normal_prompt)

    def test_swap_rule_does_not_name_specific_bugs(self):
        note = srs.build_debug_check_note(
            P10["model_answer"], {"bug_type": "-", "bug_location": "-"}
        )
        rule = note[note.index("ขั้นตอนที่ไม่ขึ้นต่อกัน"):]
        rule = rule[:rule.index("- ถ้าคำตอบยังมีจุดผิดเดิม")]

        for forbidden in ("weight", "shipping", "<", "≤", "ลูป", "total"):
            self.assertNotIn(forbidden, rule)

    def test_example_hint_sentence_removed_from_prompt(self):
        prompt = self._prompt(P10_BUG_INFO)

        self.assertNotIn(srs.DEBUG_MISMATCH_IMPROVEMENT, prompt)
        self.assertNotIn("ลองไล่อัลกอริทึมทีละขั้นด้วยค่าตัวอย่างจริง", prompt)
        self.assertIn('"improvement"', prompt)
        self.assertIn("เว้นว่าง", prompt)


class FlagRobustnessTest(unittest.TestCase):

    def test_string_false_flag_is_interpreted(self):
        llm = FakeTyphoon(mismatch_payload(
            understanding_level="GOOD",
            feedback="อัลกอริทึมถูกต้อง",
            next_action="CONTINUE",
            matches_model_answer="false",
        ))

        result = evaluate(P10_STILL_BUGGY, llm)

        self.assertIs(result["matches_model_answer"], False)
        self.assertEqual(result["understanding_level"], "PARTIAL")
        self.assertNotIn(PRAISE_WORD, result["feedback"])

    def test_string_true_flag_is_interpreted_and_untouched(self):
        payload = mismatch_payload(
            understanding_level="GOOD",
            feedback="อัลกอริทึมถูกต้อง ตามโจทย์",
            next_action="CONTINUE",
            matches_model_answer="True",
        )
        llm = FakeTyphoon(payload)

        result = evaluate(P10_FIXED, llm)

        self.assertIs(result["matches_model_answer"], True)
        self.assertEqual(result["understanding_level"], "GOOD")
        self.assertEqual(result["feedback"], payload["feedback"])

    def test_partial_without_flag_has_no_praise_word(self):
        payload = mismatch_payload(
            feedback="คุณเข้าใจแกนหลักได้ถูกต้อง",
            strength="รับค่าและคำนวณได้อย่างถูกต้องตามตรรกะ",
            improvement="",
        )
        del payload["matches_model_answer"]
        llm = FakeTyphoon(payload)

        result = evaluate(P10_STILL_BUGGY, llm)

        for field in ("feedback", "strength", "improvement", "progress"):
            self.assertNotIn(PRAISE_WORD, result[field], field)
        self.assertEqual(result["understanding_level"], "PARTIAL")
        self.assertNotIn("debug_mismatch", result)

    def test_partial_without_flag_filters_leaks_but_keeps_clean_text(self):
        payload = mismatch_payload(
            feedback="คุณเขียนครบองค์ประกอบแล้ว\nดูที่ขั้นตอนที่ 3 อีกครั้ง",
            strength="มีขั้นตอนเริ่มต้นและสิ้นสุด",
            improvement="ถ้า weight = 2 จะเป็นอย่างไร",
        )
        del payload["matches_model_answer"]
        llm = FakeTyphoon(payload)

        result = evaluate(P10_STILL_BUGGY, llm)

        self.assertNotIn("ขั้นตอนที่ 3", result["feedback"])
        self.assertIn(srs.DEBUG_NEUTRAL_SENTENCE, result["feedback"])
        self.assertEqual(result["strength"], payload["strength"])
        self.assertEqual(
            result["improvement"], srs.DEBUG_MISMATCH_IMPROVEMENT
        )

    def test_partial_without_flag_keeps_clean_improvement(self):
        payload = mismatch_payload(improvement="ลองทบทวนอีกครั้ง")
        del payload["matches_model_answer"]
        llm = FakeTyphoon(payload)

        result = evaluate(P10_STILL_BUGGY, llm)

        self.assertEqual(result["improvement"], "ลองทบทวนอีกครั้ง")

    def test_good_without_flag_is_untouched(self):
        payload = {
            "response_type": "ALGORITHM_ANSWER",
            "understanding_level": "GOOD",
            "feedback": "ถูกต้องตามโจทย์", "strength": "ถ้า x = 2 ได้",
            "improvement": "ดูข้อ 4", "progress": "",
            "next_action": "CONTINUE",
        }
        llm = FakeTyphoon(payload)

        result = evaluate(P10_FIXED, llm)

        for field in ("feedback", "strength", "improvement"):
            self.assertEqual(result[field], payload[field])


class DebugEvalLogTest(unittest.TestCase):

    def setUp(self):
        self.path = srs.DEBUG_EVAL_LOG_PATH
        if os.path.exists(self.path):
            os.remove(self.path)

    def _lines(self):
        with open(self.path, encoding="utf-8") as file:
            return [json.loads(line) for line in file]

    def test_debug_evaluation_appends_one_raw_line(self):
        llm = FakeTyphoon(mismatch_payload(
            understanding_level="GOOD", matches_model_answer="false"
        ))
        bug_info = {"problem_id": "P10", **P10_BUG_INFO}

        evaluate(P10_STILL_BUGGY, llm, bug_info=bug_info)
        evaluate(P10_STILL_BUGGY, llm, bug_info=bug_info)

        lines = self._lines()
        self.assertEqual(len(lines), 2)
        entry = lines[0]
        self.assertEqual(entry["problem_id"], "P10")
        self.assertEqual(entry["level_before_guard"], "GOOD")
        self.assertEqual(entry["level_after_guard"], "PARTIAL")
        self.assertTrue(entry["matches_model_answer_present"])
        self.assertEqual(entry["matches_model_answer_raw"], "false")
        self.assertEqual(entry["raw_response"], llm(""))
        self.assertIn("timestamp", entry)

    def test_missing_flag_is_logged_as_absent(self):
        payload = mismatch_payload()
        del payload["matches_model_answer"]

        evaluate(P10_STILL_BUGGY, FakeTyphoon(payload))

        entry = self._lines()[0]
        self.assertFalse(entry["matches_model_answer_present"])
        self.assertIsNone(entry["matches_model_answer_raw"])

    def test_normal_problem_writes_no_log(self):
        llm = FakeTyphoon(mismatch_payload())

        evaluate(
            "1. เริ่มต้น 2. รับค่า items 3. แสดงค่า cost 4. จบ",
            llm, problem=P05, bug_info=None
        )

        self.assertFalse(os.path.exists(self.path))

    def test_unwritable_log_does_not_break_evaluation(self):
        llm = FakeTyphoon(mismatch_payload(understanding_level="GOOD"))

        # ชี้ path ไปที่ไดเรกทอรี ทำให้เปิดไฟล์เขียนไม่ได้
        with patch.object(srs, "DEBUG_EVAL_LOG_PATH", _LOG_TMPDIR):
            result = evaluate(P10_STILL_BUGGY, llm)

        self.assertTrue(result["success"])
        self.assertEqual(result["understanding_level"], "PARTIAL")


class TemperatureTest(unittest.TestCase):

    def _call(self, func):
        import typhoon_service

        response = MagicMock()
        response.choices = [MagicMock()]
        response.choices[0].message.content = "{}"
        response.choices[0].finish_reason = "stop"

        with patch.object(
            typhoon_service.client.chat.completions, "create",
            return_value=response
        ) as create:
            func("prompt")

        return create.call_args.kwargs["temperature"]

    def test_normal_evaluation_keeps_default_temperature(self):
        import typhoon_service

        self.assertEqual(self._call(typhoon_service.ask_evaluation), 0.2)

    def test_debug_evaluation_uses_temperature_zero(self):
        import typhoon_service

        self.assertEqual(
            self._call(typhoon_service.ask_evaluation_deterministic), 0
        )

    def test_other_typhoon_calls_keep_default_temperature(self):
        import typhoon_service

        self.assertEqual(self._call(typhoon_service.ask_summary), 0.2)


class LlmSelectionWiringTest(TryProblemMessageTest):
    """main.py เลือกฟังก์ชัน LLM ตามชนิดโจทย์ (ใช้ fake เดียวกับขั้นลองทำโจทย์)"""

    def _llm_passed_for(self, problem):
        asyncio.run(
            main._start_problem_algorithm_session(self.ctx, problem)
        )
        session = main.pending_learning_sessions[self.ctx.author.id]
        session["phase"] = "ALGORITHM_ANSWER"
        captured = {}

        def fake_evaluate(*args, **kwargs):
            # main ส่งตัวครอบ (คิว/ลองซ้ำ/เวลารวม) ของฟังก์ชัน LLM ที่เลือก
            captured["llm"] = args[3].wrapped
            return {"success": False, "message": "stop"}

        self.message.content = "1. เริ่มต้น 2. จบ"

        with patch.object(main, "evaluate_student_response", fake_evaluate):
            asyncio.run(main.on_message(self.message))

        return captured["llm"]

    def test_debug_problem_uses_deterministic_llm(self):
        self.assertIs(
            self._llm_passed_for(P10), main.ask_evaluation_deterministic
        )

    def test_normal_problem_keeps_default_llm(self):
        problem = {
            "id": "P-LG05", "lg": ["LG05"], "situation": "สถานการณ์ทดสอบ",
        }

        self.assertIs(self._llm_passed_for(problem), main.ask_evaluation)


P11 = get_problem("P11")
P12 = get_problem("P12")


def full_bug_info(problem):
    return {
        "problem_id": problem["id"],
        "bug_type": problem["bug_type"],
        "bug_location": problem["bug_location"],
        "buggy_algorithm": problem["buggy_algorithm"],
    }


def strip_step_numbers(text):
    """ตัดเลขข้อ/เลขขั้นย่อยต้นบรรทัดออก (คำตอบที่ไม่มีเลขข้อ)"""
    return re.sub(r"(?m)^\s*\d+(?:\.\d+)*\.?\s*", "", text)


# วางข้อความแล้วเลขขั้นย่อยติดกับบรรทัดอื่น (ฉบับที่ผิดของ P12)
P12_BUGGY_GLUED = (
    "1. เริ่มต้น 2. กำหนด total = 0, count = 0 3. รับค่า amount "
    "4. ทำซ้ำ ขณะที่ amount ≠ -14.1 total = total + amount"
    "4.2 count = count + 1 5. แสดงค่า total และ count 6. สิ้นสุด"
)

PRAISING_GOOD = {
    "response_type": "ALGORITHM_ANSWER",
    "understanding_level": "GOOD",
    "feedback": "จัดการลูปและการรับค่าใหม่ภายในลูปอย่างถูกต้อง",
    "strength": "ตรรกะถูกต้อง",
    "improvement": "",
    "progress": "",
    "next_action": "CONTINUE",
    "matches_model_answer": True,
}


def evaluate_with_code_check(problem, answer, payload=None):
    llm = FakeTyphoon(payload or PRAISING_GOOD)

    return srs.evaluate_student_response(
        "LG05", problem["situation"], answer, llm,
        [], None, None,
        problem["output"], problem["model_answer"],
        bug_info=full_bug_info(problem)
    )


class CodeDetectionTest(unittest.TestCase):
    """ตรวจด้วยโค้ดว่ายังเป็นฉบับที่ผิดเดิม แม้ Typhoon ตอบ GOOD + matches=true"""

    def _assert_demoted(self, result):
        self.assertEqual(result["understanding_level"], "PARTIAL")
        self.assertIs(result["matches_model_answer"], False)
        self.assertTrue(result["debug_mismatch"])
        self.assertNotIn(PRAISE_WORD, result["feedback"])
        self.assertNotIn(PRAISE_WORD, result["strength"])
        self.assertEqual(
            result["improvement"], srs.DEBUG_MISMATCH_IMPROVEMENT
        )

    def _assert_untouched(self, result):
        self.assertEqual(result["understanding_level"], "GOOD")
        self.assertIs(result["matches_model_answer"], True)
        self.assertNotIn("debug_mismatch", result)
        self.assertEqual(result["feedback"], PRAISING_GOOD["feedback"])

    # (ก) P12 = buggy_algorithm ตรง ๆ ทุกแบบ
    def test_p12_buggy_with_numbers_is_demoted(self):
        self._assert_demoted(
            evaluate_with_code_check(P12, P12["buggy_algorithm"])
        )

    def test_p12_buggy_without_numbers_is_demoted(self):
        answer = strip_step_numbers(P12["buggy_algorithm"])
        self.assertNotIn("4.1", answer)

        self._assert_demoted(evaluate_with_code_check(P12, answer))

    def test_p12_buggy_with_glued_sub_step_numbers_is_demoted(self):
        self._assert_demoted(
            evaluate_with_code_check(P12, P12_BUGGY_GLUED)
        )

    def test_p12_buggy_with_end_word_and_indent_changes_is_demoted(self):
        answer = P12["buggy_algorithm"].replace("สิ้นสุด", "จบ").replace(
            "      4.", "4."
        ).upper()

        self._assert_demoted(evaluate_with_code_check(P12, answer))

    # (ข) P12 = model_answer ไม่ถูกลดระดับ
    def test_p12_model_answer_is_not_demoted(self):
        self._assert_untouched(
            evaluate_with_code_check(P12, P12["model_answer"])
        )

    def test_p12_model_answer_with_end_word_variant_is_not_demoted(self):
        answer = P12["model_answer"].replace("จบ", "สิ้นสุด")

        self._assert_untouched(evaluate_with_code_check(P12, answer))

    def test_p12_model_answer_without_numbers_is_not_demoted(self):
        answer = strip_step_numbers(P12["model_answer"])

        self._assert_untouched(evaluate_with_code_check(P12, answer))

    # (ค) P10: < ถูกลด, <= / ≤ ไม่ถูกลด
    def test_p10_less_than_is_demoted(self):
        self._assert_demoted(evaluate_with_code_check(P10, P10_STILL_BUGGY))

    def test_p10_buggy_algorithm_text_is_demoted(self):
        self._assert_demoted(
            evaluate_with_code_check(P10, P10["buggy_algorithm"])
        )

    def test_p10_less_or_equal_is_not_demoted(self):
        self._assert_untouched(evaluate_with_code_check(P10, P10_FIXED))

    def test_p10_unicode_less_or_equal_is_not_demoted(self):
        answer = P10["model_answer"]

        self._assert_untouched(evaluate_with_code_check(P10, answer))

    # (ง) P11: คำนวณก่อนรับค่าถูกลด ฉบับที่แก้ไม่ถูกลด
    def test_p11_calculate_before_input_is_demoted(self):
        self._assert_demoted(
            evaluate_with_code_check(P11, P11["buggy_algorithm"])
        )

    def test_p11_calculate_before_input_without_numbers_is_demoted(self):
        answer = strip_step_numbers(P11["buggy_algorithm"])

        self._assert_demoted(evaluate_with_code_check(P11, answer))

    def test_p11_fixed_order_is_not_demoted(self):
        self._assert_untouched(
            evaluate_with_code_check(P11, P11["model_answer"])
        )

    def test_p11_fixed_order_with_end_word_variant_is_not_demoted(self):
        answer = P11["model_answer"].replace("จบ", "สิ้นสุด")

        self._assert_untouched(evaluate_with_code_check(P11, answer))

    # (จ) ไม่เปลี่ยนในกรณีอื่น
    def test_never_flips_false_to_true(self):
        payload = dict(PRAISING_GOOD, matches_model_answer=False)

        result = evaluate_with_code_check(
            P12, P12["model_answer"], payload
        )

        # โค้ดตรวจไม่ได้ตั้งค่านี้ Typhoon ตอบ False ก็ยัง False และถูกลดระดับ
        self.assertIs(result["matches_model_answer"], False)
        self.assertEqual(result["understanding_level"], "PARTIAL")

    def test_bug_info_without_buggy_algorithm_skips_code_check(self):
        llm = FakeTyphoon(PRAISING_GOOD)

        result = evaluate(P12["buggy_algorithm"], llm, problem=P12,
                          bug_info={"bug_type": "x", "bug_location": "y"})

        self.assertEqual(result["understanding_level"], "GOOD")
        self.assertNotIn("debug_mismatch", result)

    def test_normal_problem_is_not_checked(self):
        # โจทย์ปกติไม่มี bug_info จึงไม่ผ่านโค้ดตรวจนี้ แม้ข้อความเหมือน P12 ผิด
        llm = FakeTyphoon(PRAISING_GOOD)

        result = srs.evaluate_student_response(
            "LG02", P12["situation"], P12["buggy_algorithm"], llm,
            [], None, None, P12["output"], P12["model_answer"]
        )

        self.assertEqual(result["understanding_level"], "GOOD")
        self.assertNotIn("matches_model_answer_forced", result)
        self.assertEqual(result["feedback"], PRAISING_GOOD["feedback"])

    def test_detection_function_threshold_and_normalization(self):
        detected, sim_buggy, sim_model = srs.detect_unchanged_buggy_answer(
            P12_BUGGY_GLUED, P12["buggy_algorithm"], P12["model_answer"]
        )

        self.assertTrue(detected)
        self.assertEqual(sim_buggy, 1.0)
        self.assertLess(sim_model, 1.0)
        self.assertEqual(
            srs.normalize_algorithm_text(P12_BUGGY_GLUED),
            srs.normalize_algorithm_text(P12["buggy_algorithm"]),
        )
        self.assertEqual(
            srs.detect_unchanged_buggy_answer("ข้อความอื่นเลย", "", "x"),
            (False, None, None),
        )

    def test_unrelated_answer_is_not_detected(self):
        detected, sim_buggy, _ = srs.detect_unchanged_buggy_answer(
            "เริ่มต้น รับค่า a แสดงค่า a จบ",
            P12["buggy_algorithm"], P12["model_answer"]
        )

        self.assertFalse(detected)
        self.assertLess(sim_buggy, srs.DEBUG_UNCHANGED_MIN_SIMILARITY)

    # log
    def test_log_records_code_check_and_similarities(self):
        path = srs.DEBUG_EVAL_LOG_PATH
        if os.path.exists(path):
            os.remove(path)

        evaluate_with_code_check(P12, P12["buggy_algorithm"])
        evaluate_with_code_check(P12, P12["model_answer"])

        with open(path, encoding="utf-8") as file:
            first, second = [json.loads(line) for line in file]

        self.assertTrue(first["code_detected_unchanged"])
        self.assertEqual(first["similarity_to_buggy"], 1.0)
        self.assertLess(first["similarity_to_model"], 1.0)
        self.assertEqual(first["level_before_guard"], "GOOD")
        self.assertEqual(first["level_after_guard"], "PARTIAL")
        self.assertFalse(second["code_detected_unchanged"])
        self.assertEqual(second["similarity_to_model"], 1.0)
        self.assertLess(second["similarity_to_buggy"], 1.0)
        self.assertEqual(second["level_after_guard"], "GOOD")


OLD_MONITORING_QUESTION = (
    "ลองจำลองการทำงานของ อัลกอริทึม (Algorithm) นี้ทีละขั้นตอนด้วยข้อมูลตัวอย่าง"
)
NEW_MONITORING_QUESTION = (
    "จากอัลกอริทึม (Algorithm) ตัวอย่างในใบงาน คุณสังเกตเห็นจุดที่ผิดปกติหรือไม่ "
    "ถ้าเห็น ลองบอกสั้น ๆ ว่าคือตรงไหน"
)


class MonitoringExampleDataTest(unittest.TestCase):

    def test_debug_problems_no_longer_have_monitoring_example(self):
        for problem_id in ("P10", "P11", "P12"):
            self.assertNotIn(
                "monitoring_example", get_problem(problem_id), problem_id
            )

    def test_no_problem_has_monitoring_example_field(self):
        for number in range(1, 16):
            problem_id = f"P{number:02d}"

            self.assertNotIn(
                "monitoring_example", get_problem(problem_id), problem_id
            )

    def test_new_question_text_is_exact(self):
        self.assertEqual(
            main.DEBUG_MONITORING_QUESTION,
            "จากอัลกอริทึม (Algorithm) ตัวอย่างในใบงาน คุณสังเกตเห็นจุดที่ผิดปกติหรือไม่ "
            "ถ้าเห็น ลองบอกสั้น ๆ ว่าคือตรงไหน"
        )
        self.assertEqual(main.DEBUG_MONITORING_QUESTION, NEW_MONITORING_QUESTION)

    def test_new_question_does_not_reveal_the_bug(self):
        for problem in (P10, P11, P12):
            self.assertNotIn(problem["bug_type"], NEW_MONITORING_QUESTION)
            self.assertNotIn(problem["bug_location"], NEW_MONITORING_QUESTION)

        self.assertNotIn("เงื่อนไข", NEW_MONITORING_QUESTION)
        self.assertNotIn("ลูป", NEW_MONITORING_QUESTION)
        self.assertNotIn("ลำดับ", NEW_MONITORING_QUESTION)


class MonitoringQuestionSourceTest(unittest.TestCase):
    """ข้อความ Q21 ใน QP.xlsx ต้องตรงกับ DEBUG_MONITORING_QUESTION ทุกตัวอักษร
    (สองที่ต้องไม่คลาดเคลื่อนกัน จนกว่าจะลบค่าคงที่ในโค้ด)"""

    def _q21_from_qp_service(self):
        import qp_service

        matches = [
            q for q in qp_service.get_qp_by_lg_phase("LG05", "Monitoring")
            if q.get("question_id") == "Q21"
        ]

        self.assertEqual(len(matches), 1)

        return matches[0]

    def test_qp_xlsx_q21_matches_debug_monitoring_question(self):
        q21 = self._q21_from_qp_service()

        self.assertEqual(
            q21["system_question"], main.DEBUG_MONITORING_QUESTION
        )

    def test_q21_identity_is_what_the_session_relies_on(self):
        q21 = self._q21_from_qp_service()

        self.assertEqual(q21["qp_id"], "QP05")
        self.assertEqual(q21["phase"], "Monitoring")


class MonitoringQuestionWiringTest(TryProblemMessageTest):
    """คำถาม Monitoring ข้อแรกของโจทย์ debug (ข้อความเท่านั้น)"""

    def _start(self, problem):
        asyncio.run(
            main._start_problem_algorithm_session(self.ctx, problem)
        )

        return (
            main.pending_learning_sessions[self.ctx.author.id],
            self.sent[-1],
        )

    def test_debug_problems_message_has_new_question_without_example(self):
        for problem in (P10, P11, P12):
            with self.subTest(problem=problem["id"]):
                main.pending_learning_sessions.clear()

                session, message = self._start(problem)

                self.assertTrue(message.endswith(NEW_MONITORING_QUESTION))
                self.assertNotIn("💡", message)
                self.assertNotIn(OLD_MONITORING_QUESTION, message)

    def test_optional_monitoring_example_field_is_still_appended(self):
        problem = {
            "id": "P-X", "lg": ["LG05"], "situation": "สถานการณ์ทดสอบ",
            "buggy_algorithm": "1. เริ่มต้น",
            "monitoring_example": "💡 ตัวอย่างทดสอบ",
        }

        session, message = self._start(problem)

        self.assertTrue(message.endswith(
            NEW_MONITORING_QUESTION + "\n\n💡 ตัวอย่างทดสอบ"
        ))

    def _q21_text_from_qp_service(self):
        import qp_service

        matches = [
            q for q in qp_service.get_qp_by_lg_phase("LG05", "Monitoring")
            if q.get("question_id") == "Q21"
        ]

        self.assertEqual(len(matches), 1)

        return matches[0]["system_question"]

    def test_normal_lg05_problem_uses_qp_text_as_loaded(self):
        """โจทย์ปกติใช้ข้อความ Q21 ที่ qp_service โหลดจริง ไม่ใช่ค่าคงที่ของ
        โจทย์ debug"""
        problem = {
            "id": "P-LG05", "lg": ["LG05"], "situation": "สถานการณ์ทดสอบ",
        }
        loaded = self._q21_text_from_qp_service()

        session, message = self._start(problem)

        self.assertIn(loaded, message)
        self.assertEqual(session["question"], loaded)
        self.assertEqual(session["active_qp"]["system_question"], loaded)
        self.assertNotIn("💡", message)

    def test_normal_lg05_problem_follows_qp_even_when_qp_text_differs(self):
        """ข้อความจาก QP ต่างจากทั้งข้อความเก่าและ DEBUG_MONITORING_QUESTION
        จึงผ่านได้ก็ต่อเมื่ออ่านจาก QP จริง"""
        distinct = "ข้อความ Q21 สมมติสำหรับทดสอบเท่านั้น"
        self.assertNotIn(distinct, (
            OLD_MONITORING_QUESTION,
            NEW_MONITORING_QUESTION,
            main.DEBUG_MONITORING_QUESTION,
            main.DEBUG_EVALUATION_QUESTION,
        ))
        real = main.get_qp_by_lg_phase

        def fake(lg_id, phase):
            qps = [dict(q) for q in real(lg_id, phase)]

            for q in qps:
                if q.get("question_id") == "Q21":
                    q["system_question"] = distinct

            return qps

        problem = {
            "id": "P-LG05", "lg": ["LG05"], "situation": "สถานการณ์ทดสอบ",
        }

        with patch.object(main, "get_qp_by_lg_phase", fake):
            session, message = self._start(problem)

        self.assertIn(distinct, message)
        self.assertEqual(session["question"], distinct)
        self.assertEqual(session["active_qp"]["system_question"], distinct)
        self.assertNotIn(NEW_MONITORING_QUESTION, message)
        self.assertNotIn(OLD_MONITORING_QUESTION, message)
        self.assertNotIn("💡", message)

    def test_debug_problem_ignores_qp_text_for_monitoring_question(self):
        """คู่เทียบ: โจทย์ debug ไม่ตาม QP แม้ QP คืนข้อความอื่น"""
        distinct = "ข้อความ Q21 สมมติสำหรับทดสอบเท่านั้น"
        real = main.get_qp_by_lg_phase

        def fake(lg_id, phase):
            qps = [dict(q) for q in real(lg_id, phase)]

            for q in qps:
                if q.get("question_id") == "Q21":
                    q["system_question"] = distinct

            return qps

        with patch.object(main, "get_qp_by_lg_phase", fake):
            session, message = self._start(P12)

        self.assertNotIn(distinct, message)
        self.assertIn(NEW_MONITORING_QUESTION, message)
        self.assertEqual(session["question"], main.DEBUG_EVALUATION_QUESTION)

    def test_session_keeps_ids_hint_and_evaluation_question(self):
        session, _ = self._start(P12)

        self.assertEqual(session["question_id"], "Q21")
        self.assertEqual(session["qp_id"], "QP05")
        self.assertEqual(session["hint_question_id"], "Q21")
        self.assertEqual(session["phase"], "MONITORING_QP")
        self.assertEqual(
            session["active_qp"]["system_question"], NEW_MONITORING_QUESTION
        )
        # ข้อความคำถามที่ใช้ประเมิน Algorithm ยังเป็นของ QP เดิม
        self.assertEqual(session["question"], OLD_MONITORING_QUESTION)

    def test_learning_log_records_question_shown_to_student(self):
        captured = {}

        def fake_log(**kwargs):
            captured.update(kwargs)
            return {"session_id": "t"}

        with patch.object(main, "add_learning_log", fake_log):
            self._start(P12)

        self.assertEqual(captured["system_question"], NEW_MONITORING_QUESTION)
        self.assertEqual(captured["question_id"], "Q21")
        self.assertEqual(captured["qp_id"], "QP05")

    def test_metacognitive_response_records_new_question(self):
        session, _ = self._start(P12)
        captured = {}

        with patch.object(
            main, "add_metacognitive_response",
            lambda **kw: captured.update(kw)
        ):
            asyncio.run(main.handle_qp_response(self.message, session))

        self.assertEqual(captured["system_question"], NEW_MONITORING_QUESTION)
        self.assertEqual(captured["question_id"], "Q21")


class EvaluationPromptIndependentOfQp21Test(TryProblemMessageTest):
    """prompt ประเมินของ P10-P12 ต้องไม่เปลี่ยน แม้ข้อความ Q21 ใน QP.xlsx เปลี่ยน"""

    def _qp_service_with_q21_text(self, text):
        real = main.get_qp_by_lg_phase

        def fake(lg_id, phase):
            qps = [dict(q) for q in real(lg_id, phase)]

            for q in qps:
                if q.get("question_id") == "Q21":
                    q["system_question"] = text

            return qps

        return patch.object(main, "get_qp_by_lg_phase", fake)

    def _evaluation_prompt_and_session(self, problem, q21_text):
        """เริ่ม !alg ด้วย Q21 = q21_text แล้วส่งคำตอบ คืน (prompt ที่ส่ง Typhoon, session)"""
        main.pending_learning_sessions.clear()
        llm = FakeTyphoon({
            "response_type": "ALGORITHM_ANSWER",
            "understanding_level": "PARTIAL",
            "feedback": "ครบองค์ประกอบ", "strength": "", "improvement": "",
            "progress": "", "next_action": "HINT",
            "matches_model_answer": True,
        })

        with self._qp_service_with_q21_text(q21_text):
            asyncio.run(
                main._start_problem_algorithm_session(self.ctx, problem)
            )

        session = main.pending_learning_sessions[self.ctx.author.id]
        session["phase"] = "ALGORITHM_ANSWER"
        self.message.content = problem["model_answer"]

        with patch.object(main, "ask_evaluation_deterministic", llm), \
                patch.object(main, "update_learning_log", lambda **kw: None), \
                patch.object(main, "add_hint_usage", lambda **kw: None):
            asyncio.run(main.on_message(self.message))

        self.assertEqual(len(llm.prompts), 1)

        return llm.prompts[0], session

    def _expected_prompt(self, problem, session):
        return srs.build_evaluation_prompt(
            session["learning_goal"],
            main.DEBUG_EVALUATION_QUESTION,
            problem["model_answer"].strip(),
            [],
            None,
            None,
            problem["output"],
            problem["model_answer"],
            bug_info=session["bug_info"],
        ) + srs.build_problem_context_note(
            session["algorithm_question"], session["edge_case"]
        )

    def test_prompt_is_identical_whatever_qp_xlsx_q21_says(self):
        for problem in (P10, P11, P12):
            with self.subTest(problem=problem["id"]):
                prompt_old, session_old = self._evaluation_prompt_and_session(
                    problem, OLD_MONITORING_QUESTION
                )
                prompt_new, session_new = self._evaluation_prompt_and_session(
                    problem, NEW_MONITORING_QUESTION
                )

                self.assertEqual(prompt_old, prompt_new)
                self.assertEqual(
                    prompt_new, self._expected_prompt(problem, session_new)
                )

    def test_prompt_uses_original_question_and_not_the_new_one(self):
        prompt, session = self._evaluation_prompt_and_session(
            P12, NEW_MONITORING_QUESTION
        )

        self.assertEqual(session["question"], OLD_MONITORING_QUESTION)
        self.assertEqual(
            main.DEBUG_EVALUATION_QUESTION, OLD_MONITORING_QUESTION
        )
        self.assertIn(OLD_MONITORING_QUESTION, prompt)
        self.assertNotIn(NEW_MONITORING_QUESTION, prompt)

    def test_student_still_sees_and_log_records_qp_text_override(self):
        """ข้อความที่ผู้เรียนเห็นและที่ log ยังเป็นของคำถาม Monitoring ข้อแรก
        (ไม่เกี่ยวกับข้อความที่ใช้ประเมิน)"""
        captured = {}

        def fake_log(**kwargs):
            captured.update(kwargs)
            return {"session_id": "t"}

        with patch.object(main, "add_learning_log", fake_log):
            asyncio.run(main._start_problem_algorithm_session(self.ctx, P11))

        self.assertIn(NEW_MONITORING_QUESTION, self.sent[-1])
        self.assertEqual(captured["system_question"], NEW_MONITORING_QUESTION)

    def test_normal_lg05_problem_still_follows_qp_text(self):
        problem = {
            "id": "P-LG05", "lg": ["LG05"], "situation": "สถานการณ์ทดสอบ",
        }

        with self._qp_service_with_q21_text("ข้อความ Q21 ทดสอบ"):
            asyncio.run(
                main._start_problem_algorithm_session(self.ctx, problem)
            )

        session = main.pending_learning_sessions[self.ctx.author.id]

        self.assertEqual(session["question"], "ข้อความ Q21 ทดสอบ")


class DebugAnswerSplitTest(unittest.TestCase):

    ALGORITHM = "1. เริ่มต้น\n2. รับค่า weight\n3. แสดงค่า shipping\n4. จบ"

    def test_all_markers_split_answer_and_explanation(self):
        for marker in (
            "อธิบาย:", "อธิบาย :", "เหตุผล:", "เหตุผล :", "คำอธิบาย:",
            "อธิบาย：",
        ):
            with self.subTest(marker=marker):
                text = self.ALGORITHM + "\n" + marker + " ผิดที่ขั้นหนึ่ง"

                answer, explanation, found = srs.split_debug_answer(text)

                self.assertEqual(answer, self.ALGORITHM)
                self.assertEqual(explanation, "ผิดที่ขั้นหนึ่ง")
                self.assertEqual(found, marker)

    def test_marker_on_the_same_line(self):
        answer, explanation, found = srs.split_debug_answer(
            "1. เริ่มต้น 2. แสดงค่า x 3. จบ อธิบาย: เหตุผลสั้น ๆ"
        )

        self.assertEqual(answer, "1. เริ่มต้น 2. แสดงค่า x 3. จบ")
        self.assertEqual(explanation, "เหตุผลสั้น ๆ")

    def test_no_marker_returns_whole_text(self):
        text = "  " + self.ALGORITHM + "  "

        self.assertEqual(
            srs.split_debug_answer(text),
            (self.ALGORITHM, None, None),
        )

    def test_first_marker_wins(self):
        answer, explanation, found = srs.split_debug_answer(
            self.ALGORITHM + "\nอธิบาย: ข้อแรก\nเหตุผล: ข้อสอง"
        )

        self.assertEqual(answer, self.ALGORITHM)
        self.assertEqual(explanation, "ข้อแรก\nเหตุผล: ข้อสอง")
        self.assertEqual(found, "อธิบาย:")

    def test_marker_without_algorithm_gives_empty_answer(self):
        answer, explanation, _ = srs.split_debug_answer("อธิบาย: อย่างเดียว")

        self.assertEqual(answer, "")
        self.assertEqual(explanation, "อย่างเดียว")

    def test_empty_and_none(self):
        self.assertEqual(srs.split_debug_answer(None), ("", None, None))
        self.assertEqual(srs.split_debug_answer(""), ("", None, None))


def run_debug_evaluation(problem, text, payload=None, bug_info="full"):
    llm = FakeTyphoon(payload or PRAISING_GOOD)

    result = srs.evaluate_student_response(
        "LG05", problem["situation"], text, llm,
        [], None, None,
        problem["output"], problem["model_answer"],
        **({"bug_info": full_bug_info(problem)} if bug_info == "full" else {})
    )

    return result, llm


class DebugExplanationEvaluationTest(unittest.TestCase):

    EXPLANATION = "ข้อความอธิบายพิเศษ XYZ ลูปไม่รับค่าใหม่ แสดง สิ้นสุด"

    def test_explanation_never_reaches_the_evaluator_prompt(self):
        text = P12["model_answer"] + "\nอธิบาย: " + self.EXPLANATION

        result, llm = run_debug_evaluation(P12, text)

        self.assertEqual(len(llm.prompts), 1)
        self.assertNotIn("XYZ", llm.prompts[0])
        self.assertNotIn(self.EXPLANATION, llm.prompts[0])
        self.assertEqual(
            result["student_answer"], P12["model_answer"].strip()
        )

    def test_every_marker_gives_the_same_prompt_as_algorithm_only(self):
        _, baseline = run_debug_evaluation(P12, P12["model_answer"])

        for marker in ("อธิบาย:", "อธิบาย :", "เหตุผล:"):
            with self.subTest(marker=marker):
                text = P12["model_answer"] + "\n" + marker + " เหตุผลทดสอบ"

                _, llm = run_debug_evaluation(P12, text)

                self.assertEqual(llm.prompts, baseline.prompts)

    def test_without_marker_the_whole_text_is_evaluated_as_before(self):
        text = P12["model_answer"] + "\nผมคิดว่าลูปต้องรับค่าใหม่"

        result, llm = run_debug_evaluation(P12, text)

        expected = srs.build_evaluation_prompt(
            "LG05", P12["situation"], text.strip(), [], None, None,
            P12["output"], P12["model_answer"], bug_info=full_bug_info(P12)
        )
        self.assertEqual(llm.prompts, [expected])
        self.assertTrue(result["success"])
        self.assertNotIn("debug_mismatch", result)

    def test_explanation_words_do_not_complete_an_incomplete_algorithm(self):
        # ส่วนอัลกอริทึมไม่มีขั้น "แสดง" และ "จบ" แต่คำอธิบายพูดถึงทั้งสองคำ
        incomplete = (
            "1. เริ่มต้น\n2. รับค่า amount\n3. total = total + amount"
        )
        text = incomplete + "\nอธิบาย: ลืมแสดง total และขั้นสิ้นสุด"

        result, llm = run_debug_evaluation(P12, text)

        self.assertEqual(llm.prompts, [])
        self.assertIs(result["counts_attempt"], False)
        self.assertTrue(result["rule_based"])
        self.assertEqual(
            sorted(result["missing_components"]), ["output", "จบ"]
        )

    def test_same_words_without_marker_do_pass_the_rule_check(self):
        text = (
            "1. เริ่มต้น\n2. รับค่า amount\n3. total = total + amount\n"
            "ลืมแสดง total และขั้นสิ้นสุด"
        )

        result, llm = run_debug_evaluation(P12, text)

        self.assertEqual(len(llm.prompts), 1)
        self.assertNotIn("rule_based", result)

    def test_p12_buggy_with_explanation_is_still_demoted(self):
        text = (
            P12["buggy_algorithm"]
            + "\nอธิบาย: ลูปไม่สิ้นสุดเพราะไม่ได้รับค่า amount ใหม่"
        )

        result, _ = run_debug_evaluation(P12, text)

        self.assertEqual(result["understanding_level"], "PARTIAL")
        self.assertIs(result["matches_model_answer"], False)
        self.assertTrue(result["debug_mismatch"])
        self.assertNotIn(PRAISE_WORD, result["feedback"])

    def test_p12_buggy_with_explanation_marked_reason_is_demoted(self):
        text = P12["buggy_algorithm"] + "\nเหตุผล: แก้เสร็จแล้ว"

        result, _ = run_debug_evaluation(P12, text)

        self.assertEqual(result["understanding_level"], "PARTIAL")

    def test_p12_fixed_with_explanation_passes(self):
        text = (
            P12["model_answer"]
            + "\nอธิบาย: ของเดิมลูปไม่สิ้นสุดเพราะไม่ได้รับค่า amount ใหม่ "
            "จึงเพิ่มขั้นรับค่าใหม่ในลูป"
        )

        result, _ = run_debug_evaluation(P12, text)

        self.assertEqual(result["understanding_level"], "GOOD")
        self.assertIs(result["matches_model_answer"], True)
        self.assertNotIn("debug_mismatch", result)
        self.assertEqual(result["feedback"], PRAISING_GOOD["feedback"])

    def test_explanation_does_not_affect_code_similarity(self):
        path = srs.DEBUG_EVAL_LOG_PATH
        if os.path.exists(path):
            os.remove(path)

        run_debug_evaluation(P12, P12["model_answer"])
        run_debug_evaluation(
            P12, P12["model_answer"] + "\nอธิบาย: " + self.EXPLANATION
        )

        with open(path, encoding="utf-8") as file:
            plain, explained = [json.loads(line) for line in file]

        self.assertEqual(
            plain["similarity_to_buggy"], explained["similarity_to_buggy"]
        )
        self.assertEqual(
            plain["similarity_to_model"], explained["similarity_to_model"]
        )
        self.assertFalse(explained["code_detected_unchanged"])

    def test_explanation_and_marker_are_logged(self):
        path = srs.DEBUG_EVAL_LOG_PATH
        if os.path.exists(path):
            os.remove(path)

        run_debug_evaluation(
            P12, P12["model_answer"] + "\nเหตุผล: " + self.EXPLANATION
        )
        run_debug_evaluation(P12, P12["model_answer"])

        with open(path, encoding="utf-8") as file:
            with_marker, without_marker = [json.loads(l) for l in file]

        self.assertEqual(with_marker["explanation"], self.EXPLANATION)
        self.assertEqual(with_marker["explanation_marker"], "เหตุผล:")
        self.assertIsNone(without_marker["explanation"])
        self.assertIsNone(without_marker["explanation_marker"])

    def test_marker_without_algorithm_is_rejected_without_calling_typhoon(self):
        result, llm = run_debug_evaluation(P12, "อธิบาย: อย่างเดียว")

        self.assertFalse(result["success"])
        self.assertEqual(result["error"], "EMPTY_ANSWER")
        self.assertEqual(llm.prompts, [])

    def test_normal_problem_is_not_split(self):
        text = P05["model_answer"] + "\nอธิบาย: ข้อความนี้ต้องอยู่ใน prompt"

        result, llm = run_debug_evaluation(P05, text, bug_info=None)

        self.assertIn("ข้อความนี้ต้องอยู่ใน prompt", llm.prompts[0])
        self.assertEqual(result["student_answer"], text.strip())


class DebugAnswerRoutingTest(TryProblemMessageTest):
    """on_message: คำอธิบายไม่ทำให้ถูกตีเป็นคำขอความช่วยเหลือ และไม่เข้า
    PREVIOUS ATTEMPTS"""

    PARTIAL_RESULT = {
        "success": True, "understanding_level": "PARTIAL",
        "response_type": "ALGORITHM_ANSWER", "feedback": "f",
        "strength": "", "improvement": "", "progress": "",
        "next_action": "HINT",
    }

    def _submit(self, text):
        asyncio.run(
            main._start_problem_algorithm_session(self.ctx, P12)
        )
        session = main.pending_learning_sessions[self.ctx.author.id]
        session["phase"] = "ALGORITHM_ANSWER"
        self.message.content = text
        calls = []
        log_calls = []

        def fake_evaluate(*args, **kwargs):
            calls.append(args)
            return dict(self.PARTIAL_RESULT)

        with patch.object(main, "evaluate_student_response", fake_evaluate), \
                patch.object(
                    main, "update_learning_log",
                    lambda **kw: log_calls.append(kw)
                ), \
                patch.object(main, "add_hint_usage", lambda **kw: None):
            asyncio.run(main.on_message(self.message))

        return session, calls, log_calls

    def test_explanation_with_help_words_is_still_evaluated(self):
        text = (
            P12["buggy_algorithm"] + "\nอธิบาย: ไม่รู้ว่าผิดตรงไหน พอแล้ว"
        )

        session, calls, _ = self._submit(text)

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][2], text)

    def test_help_words_in_the_algorithm_part_still_trigger_help(self):
        session, calls, _ = self._submit("ไม่รู้")

        self.assertEqual(calls, [])

    def test_attempt_history_keeps_only_the_algorithm_part(self):
        text = P12["model_answer"] + "\nอธิบาย: ข้อความอธิบายสำหรับทดสอบ"

        session, calls, _ = self._submit(text)

        history = session["attempt_history"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["student_answer"], P12["model_answer"])
        self.assertNotIn("ข้อความอธิบายสำหรับทดสอบ", history[0]["student_answer"])

    def test_learning_log_keeps_the_raw_full_text(self):
        text = P12["model_answer"] + "\nอธิบาย: ข้อความอธิบายสำหรับทดสอบ"

        session, calls, log_calls = self._submit(text)

        self.assertEqual(log_calls[0]["student_answer"], text)


class MonitoringFeedbackFilterTest(unittest.TestCase):

    LEAKY = (
        "ควรกลับไปทบทวนลำดับการประมวลผล โดยเฉพาะการรับค่า sets ก่อนคำนวณ total"
    )

    def _sanitize(self, text, problem=P11):
        return srs.sanitize_debug_monitoring_feedback(
            text, full_bug_info(problem), problem["model_answer"]
        )

    def test_reported_leak_is_replaced(self):
        self.assertEqual(
            self._sanitize(self.LEAKY),
            srs.DEBUG_MONITORING_NEUTRAL_SENTENCE,
        )

    def test_confirm_and_deny_sentences_are_replaced(self):
        for text in (
            "สิ่งที่คุณบอกถูกต้องแล้ว",
            "คุณสังเกตผิดจุด",
            "ใช่ ตรงนั้นเลย",
            "ตรงจุดที่ควรดูพอดี",
            "ยังไม่พบจุดที่ต้องดู",
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    self._sanitize(text),
                    srs.DEBUG_MONITORING_NEUTRAL_SENTENCE,
                )

    def test_bug_kind_and_fix_words_are_replaced(self):
        for text in (
            "ลองดูเงื่อนไขอีกครั้ง",
            "ลองตรวจลูปอีกครั้ง",
            "ควรเพิ่มขั้นรับค่าใหม่",
            "ลองสลับสองขั้นตอน",
            "ควรเปลี่ยนเป็นอย่างอื่น",
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    self._sanitize(text),
                    srs.DEBUG_MONITORING_NEUTRAL_SENTENCE,
                )

    def test_variable_names_numbers_and_operators_are_replaced(self):
        cases = [
            (P10, "ลองดูค่า weight อีกครั้ง"),
            (P10, "คุณพูดถึง weight < 2"),
            (P12, "ลองดูค่า amount ทีละรอบ"),
            (P11, "ดูที่ขั้นตอนที่ 3 อีกครั้ง"),
            (P11, "ถ้า sets = 3 จะเป็นอย่างไร"),
        ]

        for problem, text in cases:
            with self.subTest(text=text):
                self.assertEqual(
                    self._sanitize(text, problem),
                    srs.DEBUG_MONITORING_NEUTRAL_SENTENCE,
                )

    def test_clean_sentences_are_kept_and_leaky_ones_replaced(self):
        text = (
            "ขอบคุณที่แบ่งปันสิ่งที่คุณสังเกต\n"
            + self.LEAKY + "\n"
            "ลองไล่ดูทีละบรรทัดต่อไปนะ"
        )

        self.assertEqual(
            self._sanitize(text),
            "ขอบคุณที่แบ่งปันสิ่งที่คุณสังเกต\n"
            + srs.DEBUG_MONITORING_NEUTRAL_SENTENCE + "\n"
            "ลองไล่ดูทีละบรรทัดต่อไปนะ"
        )

    def test_consecutive_leaks_collapse_to_one_neutral_sentence(self):
        text = self.LEAKY + "\nสิ่งที่คุณบอกถูกต้องแล้ว"

        self.assertEqual(
            self._sanitize(text), srs.DEBUG_MONITORING_NEUTRAL_SENTENCE
        )

    def test_empty_feedback_becomes_neutral(self):
        self.assertEqual(
            self._sanitize(""), srs.DEBUG_MONITORING_NEUTRAL_SENTENCE
        )
        self.assertEqual(
            self._sanitize(None), srs.DEBUG_MONITORING_NEUTRAL_SENTENCE
        )

    def test_neutral_sentence_itself_passes_the_filter(self):
        self.assertEqual(
            self._sanitize(srs.DEBUG_MONITORING_NEUTRAL_SENTENCE),
            srs.DEBUG_MONITORING_NEUTRAL_SENTENCE,
        )



class MonitoringFeedbackFlowTest(TryProblemMessageTest):
    """handle_qp_response: ฟีดแบ็ก Monitoring ของโจทย์ debug ถูกกรองก่อนแสดง/บันทึก"""

    LEAKY = MonitoringFeedbackFilterTest.LEAKY

    def _answer_monitoring(self, problem, qp_feedback, phase=None):
        asyncio.run(
            main._start_problem_algorithm_session(self.ctx, problem)
        )
        session = main.pending_learning_sessions[self.ctx.author.id]

        if phase:
            session["phase"] = phase

        self.sent.clear()
        prompts = []
        recorded = []

        def fake_ask(prompt):
            prompts.append(prompt)
            return qp_feedback

        with patch.object(main, "ask_ai", fake_ask), patch.object(
            main, "add_metacognitive_response",
            lambda **kw: recorded.append(kw)
        ):
            asyncio.run(main.handle_qp_response(self.message, session))

        return session, prompts[0], recorded[0], "\n".join(self.sent)

    def test_debug_flow_filters_feedback_everywhere_it_is_stored_or_shown(self):
        session, prompt, recorded, shown = self._answer_monitoring(
            P11, self.LEAKY, phase="MONITORING_QP_POST_ALGORITHM"
        )

        self.assertIn(srs.DEBUG_MONITORING_FEEDBACK_RULES, prompt)
        self.assertEqual(
            recorded["feedback"], srs.DEBUG_MONITORING_NEUTRAL_SENTENCE
        )
        self.assertEqual(
            session["qp_responses"][0]["feedback"],
            srs.DEBUG_MONITORING_NEUTRAL_SENTENCE,
        )
        self.assertEqual(
            session["qp_responses"][0]["phase"], "MONITORING_QP_POST_ALGORITHM"
        )
        self.assertIn(srs.DEBUG_MONITORING_NEUTRAL_SENTENCE, shown)
        self.assertNotIn("sets", shown)
        self.assertNotIn("ก่อนคำนวณ", shown)
        # คำตอบของผู้เรียนยังถูกบันทึกครบ ไม่ถูกกรอง
        self.assertEqual(recorded["student_answer"], self.message.content.strip())

    def test_debug_flow_keeps_clean_feedback(self):
        clean = "ขอบคุณที่แบ่งปันสิ่งที่คุณสังเกต"

        session, prompt, recorded, shown = self._answer_monitoring(
            P12, clean, phase="MONITORING_QP_POST_ALGORITHM"
        )

        self.assertEqual(recorded["feedback"], clean)
        self.assertIn(clean, shown)

    def test_normal_problem_feedback_and_prompt_are_untouched(self):
        problem = {
            "id": "P-LG05", "lg": ["LG05"], "situation": "สถานการณ์ทดสอบ",
        }

        session, prompt, recorded, shown = self._answer_monitoring(
            problem, self.LEAKY
        )

        self.assertNotIn(srs.DEBUG_MONITORING_FEEDBACK_RULES, prompt)
        self.assertEqual(recorded["feedback"], self.LEAKY)
        self.assertIn(self.LEAKY, shown)


class DebugFirstMonitoringTest(TryProblemMessageTest):
    """คำตอบ Monitoring ข้อแรกของโจทย์ debug: ไม่เรียก Typhoon ไม่มีฟีดแบ็ก
    แสดงแค่ข้อความบันทึกแล้วขึ้นขั้นลองทำโจทย์"""

    STUDENT_STATEMENT = "ผมว่าขั้นสามดูแปลก ๆ"

    def _answer(self, problem):
        asyncio.run(
            main._start_problem_algorithm_session(self.ctx, problem)
        )
        session = main.pending_learning_sessions[self.ctx.author.id]
        self.sent.clear()
        self.message.content = self.STUDENT_STATEMENT
        ask_calls = []
        recorded = []

        def fake_ask(prompt):
            ask_calls.append(prompt)
            return "ฟีดแบ็กจำลองจาก Typhoon"

        with patch.object(main, "ask_ai", fake_ask), patch.object(
            main, "add_metacognitive_response",
            lambda **kw: recorded.append(kw)
        ):
            asyncio.run(main.handle_qp_response(self.message, session))

        return session, ask_calls, recorded

    def test_debug_problem_does_not_call_typhoon(self):
        for problem in (P10, P11, P12):
            with self.subTest(problem=problem["id"]):
                main.pending_learning_sessions.clear()

                session, ask_calls, recorded = self._answer(problem)

                self.assertEqual(ask_calls, [])

    def test_debug_problem_shows_only_recorded_line_then_try_message(self):
        session, ask_calls, recorded = self._answer(P12)

        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.sent[0], "บันทึกคำตอบของคุณแล้ว")
        self.assertEqual(self.sent[0], main.DEBUG_MONITORING_RECORDED_MESSAGE)
        self.assertEqual(self.sent[1], TRY_PROBLEM_DEBUG_NOTE)

        shown = "\n".join(self.sent)
        self.assertNotIn("🔎 ก่อนลงมือ", shown)
        self.assertNotIn("🧠 กำลังสะท้อน", shown)
        self.assertNotIn("ฟีดแบ็กจำลองจาก Typhoon", shown)

    def test_answer_is_still_recorded_with_no_feedback(self):
        session, ask_calls, recorded = self._answer(P12)

        self.assertEqual(len(recorded), 1)
        record = recorded[0]
        self.assertEqual(record["student_answer"], self.STUDENT_STATEMENT)
        self.assertEqual(record["question_id"], "Q21")
        self.assertEqual(record["qp_id"], "QP05")
        self.assertEqual(
            record["system_question"], NEW_MONITORING_QUESTION
        )
        self.assertIsNone(record["feedback"])

    def test_session_logic_is_unchanged(self):
        session, ask_calls, recorded = self._answer(P11)

        self.assertEqual(session["phase"], "ALGORITHM_ANSWER")
        self.assertEqual(session["attempt"], 1)
        self.assertEqual(session["main_question_count"], 1)
        self.assertEqual(session["hint_question_id"], "Q21")
        entry = session["qp_responses"][0]
        self.assertEqual(entry["phase"], "MONITORING_QP")
        self.assertEqual(entry["question_id"], "Q21")
        self.assertEqual(entry["student_answer"], self.STUDENT_STATEMENT)
        self.assertIsNone(entry["feedback"])
        # Monitoring ถือว่าตอบแล้ว ไม่ถูกถามซ้ำหลังประเมิน Algorithm
        next_phase, _ = main._get_next_qp_after_algorithm(session)
        self.assertEqual(next_phase, "EVALUATION_QP")

    def test_normal_problem_keeps_typhoon_feedback_step(self):
        problem = {
            "id": "P-LG05", "lg": ["LG05"], "situation": "สถานการณ์ทดสอบ",
        }

        session, ask_calls, recorded = self._answer(problem)

        self.assertEqual(len(ask_calls), 1)
        shown = "\n".join(self.sent)
        self.assertNotIn("ก่อนลงมือ", shown)
        self.assertIn("ฟีดแบ็กจำลองจาก Typhoon", shown)
        self.assertNotIn("บันทึกคำตอบของคุณแล้ว", shown)
        self.assertEqual(recorded[0]["feedback"], "ฟีดแบ็กจำลองจาก Typhoon")


REPORTED_PRAISE = (
    "คุณเข้าใจแกนหลักของอัลกอริทึมได้ดี ทั้งขั้นตอนเริ่มต้น การรับข้อมูล "
    "การประมวลผล และการแสดงผล ซึ่งตรงกับเป้าหมายของโจทย์"
)


def evaluate_with_payload(problem, text, **overrides):
    payload = dict(PRAISING_GOOD)
    payload.update(overrides)

    # ใส่ None เพื่อลบ key (เช่น ไม่มี matches_model_answer)
    payload = {k: v for k, v in payload.items() if v is not None}

    llm = FakeTyphoon(payload)

    return srs.evaluate_student_response(
        "LG05", problem["situation"], text, llm,
        [], None, None,
        problem["output"], problem["model_answer"],
        bug_info=full_bug_info(problem)
    )


class DebugPraiseFilterTest(unittest.TestCase):
    """การ์ด 🟡/🔴 ของโจทย์ debug ห้ามชมว่าอัลกอริทึมถูกต้อง"""

    def test_reported_example_is_replaced_for_partial(self):
        for flag in (True, None):
            with self.subTest(flag=flag):
                result = evaluate_with_payload(
                    P12, P12["model_answer"],
                    understanding_level="PARTIAL", next_action="HINT",
                    feedback=REPORTED_PRAISE,
                    matches_model_answer=flag,
                )

                self.assertEqual(result["understanding_level"], "PARTIAL")
                self.assertEqual(
                    result["feedback"], srs.DEBUG_PRAISE_NEUTRAL_FEEDBACK
                )
                self.assertEqual(
                    result["feedback"],
                    "คุณเขียนอัลกอริทึมได้ครบองค์ประกอบ "
                    "ลองเทียบผลลัพธ์กับสิ่งที่โจทย์ต้องการอีกครั้ง",
                )

    def test_needs_improvement_is_filtered_too(self):
        result = evaluate_with_payload(
            P12, P12["model_answer"],
            understanding_level="NEEDS_IMPROVEMENT", next_action="EXPLAIN",
            feedback=REPORTED_PRAISE, matches_model_answer=True,
        )

        self.assertEqual(result["understanding_level"], "NEEDS_IMPROVEMENT")
        self.assertEqual(
            result["feedback"], srs.DEBUG_PRAISE_NEUTRAL_FEEDBACK
        )

    def test_good_level_is_untouched(self):
        for flag in (True, None):
            with self.subTest(flag=flag):
                result = evaluate_with_payload(
                    P12, P12["model_answer"],
                    feedback=REPORTED_PRAISE,
                    strength="ตรรกะถูกต้องตามโจทย์",
                    matches_model_answer=flag,
                )

                self.assertEqual(result["understanding_level"], "GOOD")
                self.assertEqual(result["feedback"], REPORTED_PRAISE)
                self.assertEqual(result["strength"], "ตรรกะถูกต้องตามโจทย์")

    def test_each_praise_phrase_is_replaced_in_feedback(self):
        for phrase in (
            "อัลกอริทึมของคุณถูกต้อง",
            "ซึ่งตรงกับเป้าหมายของโจทย์",
            "ตรงตามโจทย์ที่กำหนด",
            "คุณเข้าใจแกนหลักของอัลกอริทึม",
            "คุณเข้าใจเนื้อหาได้ดี",
            "ตรรกะสมเหตุสมผล",
            "แก้ปัญหาได้ตามที่ต้องการ",
            "ตอบโจทย์แล้ว",
            "อัลกอริทึมสมบูรณ์",
            "สอดคล้องกับโจทย์",
        ):
            with self.subTest(phrase=phrase):
                result = evaluate_with_payload(
                    P12, P12["model_answer"],
                    understanding_level="PARTIAL", next_action="HINT",
                    feedback=phrase, matches_model_answer=True,
                )

                self.assertEqual(
                    result["feedback"], srs.DEBUG_PRAISE_NEUTRAL_FEEDBACK
                )

    def test_clean_feedback_is_kept_exactly(self):
        clean = "คุณเขียนขั้นตอนครบแล้ว\nลองทบทวนผลลัพธ์อีกครั้งนะ"

        result = evaluate_with_payload(
            P12, P12["model_answer"],
            understanding_level="PARTIAL", next_action="HINT",
            feedback=clean, matches_model_answer=True,
        )

        self.assertEqual(result["feedback"], clean)

    def test_mixed_lines_replace_only_the_praising_one(self):
        result = evaluate_with_payload(
            P12, P12["model_answer"],
            understanding_level="PARTIAL", next_action="HINT",
            feedback="คุณเขียนขั้นตอนครบแล้ว\nตรรกะถูกต้องดี\nลองทบทวนอีกครั้ง",
            matches_model_answer=True,
        )

        self.assertEqual(
            result["feedback"],
            "คุณเขียนขั้นตอนครบแล้ว\n"
            + srs.DEBUG_PRAISE_NEUTRAL_FEEDBACK + "\n"
            "ลองทบทวนอีกครั้ง"
        )

    def test_strength_may_praise_structure_only(self):
        structure = "มีขั้นตอนเริ่มต้น รับค่า แสดงผล และจบครบถ้วน"

        result = evaluate_with_payload(
            P12, P12["model_answer"],
            understanding_level="PARTIAL", next_action="HINT",
            strength=structure, matches_model_answer=True,
        )

        self.assertEqual(result["strength"], structure)

    def test_strength_praising_logic_is_replaced(self):
        for text in (
            "มีการจัดลำดับขั้นตอนที่ถูกต้อง ตรงตามโจทย์",
            "ตรรกะสอดคล้องกับเป้าหมายของโจทย์",
            "คุณเข้าใจแกนหลักของอัลกอริทึมได้ดี",
        ):
            with self.subTest(text=text):
                result = evaluate_with_payload(
                    P12, P12["model_answer"],
                    understanding_level="PARTIAL", next_action="HINT",
                    strength=text, matches_model_answer=True,
                )

                self.assertEqual(
                    result["strength"], srs.DEBUG_MISMATCH_STRENGTH
                )

    P10_APPROPRIATE_PRAISE = "ใช้เงื่อนไข if-else ที่เหมาะสมกับโจทย์"

    def test_reported_p10_condition_praise_is_replaced_in_feedback(self):
        for flag in (True, None):
            with self.subTest(flag=flag):
                result = evaluate_with_payload(
                    P10, P10_FIXED,
                    understanding_level="PARTIAL", next_action="HINT",
                    feedback=self.P10_APPROPRIATE_PRAISE,
                    matches_model_answer=flag,
                )

                self.assertEqual(
                    result["feedback"], srs.DEBUG_PRAISE_NEUTRAL_FEEDBACK
                )

    def test_reported_p10_condition_praise_is_replaced_in_strength(self):
        for flag in (True, None):
            with self.subTest(flag=flag):
                result = evaluate_with_payload(
                    P10, P10_FIXED,
                    understanding_level="PARTIAL", next_action="HINT",
                    feedback="ลองทบทวนอีกครั้ง",
                    strength=self.P10_APPROPRIATE_PRAISE,
                    matches_model_answer=flag,
                )

                self.assertEqual(
                    result["strength"], "เขียนอัลกอริทึมได้ครบองค์ประกอบหลัก"
                )

    def test_praise_of_condition_loop_or_calculation_is_replaced(self):
        for text in (
            "ใช้เงื่อนไข if-else ที่เหมาะสมกับโจทย์",
            "ใช้ if else ได้เหมาะสม",
            "เงื่อนไขดีแล้ว",
            "จัดการเงื่อนไขได้ดี",
            "ลูปทำงานได้ดี",
            "การวนซ้ำเหมาะกับโจทย์นี้",
            "การคำนวณทำได้ดี",
            "คำนวณได้ถูกตามที่ต้องการ",
            "เลือกใช้โครงสร้างที่เหมาะสม",
        ):
            for field in ("feedback", "strength"):
                with self.subTest(text=text, field=field):
                    result = evaluate_with_payload(
                        P10, P10_FIXED,
                        understanding_level="PARTIAL", next_action="HINT",
                        matches_model_answer=True,
                        **{field: text}
                    )

                    self.assertEqual(
                        result[field],
                        srs.DEBUG_PRAISE_NEUTRAL_FEEDBACK
                        if field == "feedback"
                        else srs.DEBUG_MISMATCH_STRENGTH,
                    )

    def test_structure_praise_is_still_allowed(self):
        for text in (
            "มีขั้นตอนเริ่มต้น รับค่า คำนวณ แสดงผล และจบครบถ้วน",
            "มีการเริ่มต้นและรับค่า weight",
            "เขียนครบทั้งเริ่มต้น รับค่า แสดงผล และจบ",
            "มีเงื่อนไขและมีการแสดงผลลัพธ์",
        ):
            for field in ("feedback", "strength"):
                with self.subTest(text=text, field=field):
                    result = evaluate_with_payload(
                        P10, P10_FIXED,
                        understanding_level="PARTIAL", next_action="HINT",
                        matches_model_answer=True,
                        **{field: text}
                    )

                    self.assertEqual(result[field], text)

    def test_good_level_condition_praise_is_untouched(self):
        result = evaluate_with_payload(
            P10, P10_FIXED,
            strength=self.P10_APPROPRIATE_PRAISE, matches_model_answer=True,
        )

        self.assertEqual(result["understanding_level"], "GOOD")
        self.assertEqual(result["strength"], self.P10_APPROPRIATE_PRAISE)

    def test_neutral_sentences_pass_the_filter_unchanged(self):
        for text in (
            srs.DEBUG_PRAISE_NEUTRAL_FEEDBACK,
            srs.DEBUG_MISMATCH_STRENGTH,
            srs.DEBUG_MISMATCH_FEEDBACK,
        ):
            self.assertIsNone(srs._DEBUG_PRAISE_PATTERN.search(text), text)

    def test_praise_after_guard_cap_is_filtered(self):
        # Typhoon ตอบ GOOD + ไม่เทียบเท่า + ชมแบบไม่มีคำว่า "ถูกต้อง"
        result = evaluate_with_payload(
            P12, P12["model_answer"],
            feedback="คุณเข้าใจแกนหลักของอัลกอริทึมได้ดี",
            matches_model_answer=False,
        )

        self.assertEqual(result["understanding_level"], "PARTIAL")
        self.assertEqual(
            result["feedback"], srs.DEBUG_PRAISE_NEUTRAL_FEEDBACK
        )

    def test_marker_does_not_change_the_behavior(self):
        kwargs = dict(
            understanding_level="PARTIAL", next_action="HINT",
            feedback=REPORTED_PRAISE, matches_model_answer=True,
        )

        plain = evaluate_with_payload(P12, P12["model_answer"], **kwargs)
        with_marker = evaluate_with_payload(
            P12, P12["model_answer"] + "\nอธิบาย: เพิ่มขั้นรับค่าใหม่", **kwargs
        )

        for field in ("feedback", "strength", "improvement",
                      "understanding_level"):
            self.assertEqual(plain[field], with_marker[field], field)

    def test_normal_problem_is_untouched(self):
        llm = FakeTyphoon(dict(
            PRAISING_GOOD, understanding_level="PARTIAL",
            feedback=REPORTED_PRAISE, next_action="HINT",
        ))

        result = srs.evaluate_student_response(
            "LG02", P05["situation"], P05["model_answer"], llm,
            [], None, None, P05["output"], P05["model_answer"]
        )

        self.assertEqual(result["understanding_level"], "PARTIAL")
        self.assertEqual(result["feedback"], REPORTED_PRAISE)


class DebugResultCardTest(TryProblemMessageTest):
    """การ์ดผลประเมินที่ผู้เรียนเห็นจริง (on_message)"""

    def _card(self, level, feedback, strength=""):
        asyncio.run(
            main._start_problem_algorithm_session(self.ctx, P12)
        )
        session = main.pending_learning_sessions[self.ctx.author.id]
        session["phase"] = "ALGORITHM_ANSWER"
        self.message.content = P12["model_answer"]
        self.sent.clear()
        llm = FakeTyphoon(dict(
            PRAISING_GOOD, understanding_level=level, feedback=feedback,
            strength=strength, next_action="HINT",
            matches_model_answer=True,
        ))

        with patch.object(main, "ask_evaluation_deterministic", llm), \
                patch.object(main, "update_learning_log", lambda **kw: None), \
                patch.object(main, "add_hint_usage", lambda **kw: None):
            asyncio.run(main.on_message(self.message))

        return "\n".join(self.sent)

    def test_yellow_card_has_no_praise_in_feedback(self):
        card = self._card("PARTIAL", REPORTED_PRAISE)

        self.assertIn("🟡", card)
        self.assertIn("ส่วนที่ควรดูอีกครั้ง:", card)
        self.assertIn(srs.DEBUG_PRAISE_NEUTRAL_FEEDBACK, card)
        self.assertNotIn("ตรงกับเป้าหมายของโจทย์", card)
        self.assertNotIn("แกนหลัก", card)

    def test_yellow_card_strength_keeps_structure_praise_only(self):
        card = self._card(
            "PARTIAL", "ลองทบทวนอีกครั้ง",
            strength="ตรรกะถูกต้อง\nมีขั้นตอนเริ่มต้นและจบครบ",
        )

        self.assertIn("ส่วนที่ถูก:", card)
        self.assertIn(srs.DEBUG_MISMATCH_STRENGTH, card)
        self.assertIn("มีขั้นตอนเริ่มต้นและจบครบ", card)
        self.assertNotIn("ตรรกะถูกต้อง", card)


EXPLANATION_QUESTION = (
    "อธิบายสั้น ๆ ว่าอัลกอริทึมเดิมในใบงานผิดอย่างไร และคุณแก้ไขอะไรไป"
)
RECORDED = "บันทึกคำอธิบายแล้ว"

GOOD_RESULT = {
    "success": True, "understanding_level": "GOOD",
    "response_type": "ALGORITHM_ANSWER", "feedback": "f",
    "strength": "", "improvement": "", "progress": "",
    "next_action": "CONTINUE",
}


class DebugExplanationFollowupTest(TryProblemMessageTest):
    """GOOD โดยไม่มีคำอธิบาย -> ถามต่อ 1 ข้อก่อนขั้นสะท้อน"""

    def setUp(self):
        super().setUp()
        self.completed = []
        self.saved = []
        self.typhoon_calls = []
        self.extra_patches = [
            patch.object(main, "update_learning_log", lambda **kw: None),
            patch.object(
                main, "complete_learning_session",
                lambda **kw: self.completed.append(kw)
            ),
            patch.object(
                main, "add_debug_explanation",
                lambda **kw: self.saved.append(kw)
            ),
            patch.object(
                main, "ask_ai",
                lambda prompt: self.typhoon_calls.append(prompt) or "x"
            ),
            patch.object(
                main, "ask_evaluation_deterministic",
                lambda prompt: self.typhoon_calls.append(prompt) or "{}"
            ),
            patch.object(
                main, "ask_evaluation",
                lambda prompt: self.typhoon_calls.append(prompt) or "{}"
            ),
        ]
        for extra in self.extra_patches:
            extra.start()

        path = srs.DEBUG_EVAL_LOG_PATH
        if os.path.exists(path):
            os.remove(path)

    def tearDown(self):
        for extra in self.extra_patches:
            extra.stop()
        super().tearDown()

    def _start(self, problem):
        asyncio.run(
            main._start_problem_algorithm_session(self.ctx, problem)
        )
        session = main.pending_learning_sessions[self.ctx.author.id]
        session["phase"] = "ALGORITHM_ANSWER"
        # สถานะจริงของขั้นส่งอัลกอริทึมหลังตอบ Monitoring แล้ว
        session["qp_responses"] = [
            {"question_id": session["question_id"], "phase": "MONITORING_QP"}
        ]

        return session

    def _say(self, text):
        self.sent.clear()
        self.message.content = text
        calls = []

        def fake_evaluate(*args, **kwargs):
            calls.append(args)
            return dict(GOOD_RESULT)

        with patch.object(main, "evaluate_student_response", fake_evaluate):
            asyncio.run(main.on_message(self.message))

        return "\n".join(self.sent), calls

    def _good_without_explanation(self, problem=P12):
        session = self._start(problem)
        shown, _ = self._say(problem["model_answer"])

        return session, shown

    def _log_lines(self):
        path = srs.DEBUG_EVAL_LOG_PATH

        if not os.path.exists(path):
            return []

        with open(path, encoding="utf-8") as file:
            return [json.loads(line) for line in file]

    # ---- ถามต่อเมื่อไม่มีคำอธิบาย ----
    def test_good_without_explanation_asks_the_followup_question(self):
        for problem in (P10, P11, P12):
            with self.subTest(problem=problem["id"]):
                main.pending_learning_sessions.clear()
                self.completed.clear()

                session, shown = self._good_without_explanation(problem)

                self.assertIn(EXPLANATION_QUESTION, shown)
                self.assertEqual(session["phase"], "DEBUG_EXPLANATION")
                self.assertNotIn("สะท้อนก่อนจบ", shown)
                self.assertEqual(self.completed, [])
                self.assertIn(
                    self.ctx.author.id, main.pending_learning_sessions
                )

    def test_marker_with_empty_explanation_still_asks(self):
        for marker in ("อธิบาย:", "เหตุผล:", "คำอธิบาย:"):
            with self.subTest(marker=marker):
                main.pending_learning_sessions.clear()
                session = self._start(P12)

                shown, _ = self._say(P12["model_answer"] + "\n" + marker + "  ")

                self.assertIn(EXPLANATION_QUESTION, shown)
                self.assertEqual(session["phase"], "DEBUG_EXPLANATION")

    def test_good_with_explanation_skips_the_followup(self):
        for marker in ("อธิบาย:", "อธิบาย :", "เหตุผล:", "คำอธิบาย:"):
            with self.subTest(marker=marker):
                main.pending_learning_sessions.clear()
                session = self._start(P12)

                shown, _ = self._say(
                    P12["model_answer"] + "\n" + marker + " เพิ่มขั้นรับค่าใหม่"
                )

                self.assertNotIn(EXPLANATION_QUESTION, shown)
                self.assertIn("สะท้อนก่อนจบ", shown)
                self.assertEqual(session["phase"], "EVALUATION_QP")

    # ---- รับคำอธิบาย ----
    def test_next_message_is_recorded_without_evaluation_or_typhoon(self):
        session, _ = self._good_without_explanation()

        shown, evaluate_calls = self._say("ลูปไม่รับค่าใหม่ จึงวนไม่จบ")

        self.assertEqual(evaluate_calls, [])
        self.assertEqual(self.typhoon_calls, [])
        self.assertTrue(shown.startswith(RECORDED))
        self.assertIn("สะท้อนก่อนจบ", shown)
        self.assertNotIn("🟢", shown)
        self.assertNotIn("🟡", shown)
        self.assertEqual(session["phase"], "EVALUATION_QP")
        self.assertEqual(session["pending_final_status"], "COMPLETED")
        self.assertEqual(session["main_question_count"], 2)

    def test_explanation_is_saved_to_learning_log_and_jsonl(self):
        session, _ = self._good_without_explanation()

        self._say("ลูปไม่รับค่าใหม่ จึงวนไม่จบ")

        self.assertEqual(len(self.saved), 1)
        saved = self.saved[0]
        self.assertEqual(saved["session_id"], session["session_id"])
        self.assertEqual(saved["question"], EXPLANATION_QUESTION)
        self.assertEqual(saved["explanation"], "ลูปไม่รับค่าใหม่ จึงวนไม่จบ")
        self.assertFalse(saved["skipped"])
        lines = self._log_lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["event"], "followup_explanation")
        self.assertEqual(lines[0]["problem_id"], "P12")
        self.assertEqual(
            lines[0]["explanation"], "ลูปไม่รับค่าใหม่ จึงวนไม่จบ"
        )
        self.assertFalse(lines[0]["skipped"])

    def test_marker_in_the_followup_is_stripped(self):
        self._good_without_explanation()

        self._say("อธิบาย: ลืมรับค่าใหม่")

        self.assertEqual(self.saved[0]["explanation"], "ลืมรับค่าใหม่")

    def test_help_or_dont_know_skips_to_reflection_without_getting_stuck(self):
        for text in ("ไม่รู้", "ขอเฉลย", "พอแล้ว", "ยังไม่รู้", "ช่วยหน่อย"):
            with self.subTest(text=text):
                main.pending_learning_sessions.clear()
                self.saved.clear()
                session, _ = self._good_without_explanation()

                shown, evaluate_calls = self._say(text)

                self.assertEqual(evaluate_calls, [])
                self.assertNotIn(RECORDED, shown)
                self.assertNotIn("คำใบ้", shown)
                self.assertIn("สะท้อนก่อนจบ", shown)
                self.assertEqual(session["phase"], "EVALUATION_QP")
                self.assertTrue(self.saved[0]["skipped"])
                self.assertIsNone(self.saved[0]["explanation"])
                self.assertEqual(self.saved[0]["raw_text"], text)

    def test_skip_is_logged_in_jsonl(self):
        self._good_without_explanation()

        self._say("ไม่รู้")

        line = self._log_lines()[0]
        self.assertTrue(line["skipped"])
        self.assertIsNone(line["explanation"])
        self.assertEqual(line["raw_text"], "ไม่รู้")

    def test_session_completes_after_reflection_as_before(self):
        session, _ = self._good_without_explanation()
        self._say("ลืมรับค่าใหม่")

        self._say("ทำได้ เพราะเข้าใจแล้ว")

        self.assertEqual(len(self.completed), 1)
        self.assertEqual(self.completed[0]["final_status"], "COMPLETED")
        self.assertEqual(self.completed[0]["final_understanding_level"], "GOOD")

    def test_session_completes_right_after_explanation_without_reflection(self):
        session, _ = self._good_without_explanation()

        with patch.object(main, "get_session_qp", lambda *a, **k: None):
            shown, _ = self._say("ลืมรับค่าใหม่")

        self.assertIn(RECORDED, shown)
        self.assertEqual(len(self.completed), 1)
        self.assertNotIn(
            self.ctx.author.id, main.pending_learning_sessions
        )

    # ---- โจทย์ปกติไม่เปลี่ยน ----
    def test_normal_problem_good_goes_straight_to_reflection(self):
        problem = {
            "id": "P-LG05", "lg": ["LG05"], "situation": "สถานการณ์ทดสอบ",
            "model_answer": "1. เริ่มต้น 2. แสดง 3. จบ",
        }
        session = self._start(problem)

        shown, _ = self._say("1. เริ่มต้น 2. แสดงค่า x 3. จบ")

        self.assertNotIn(EXPLANATION_QUESTION, shown)
        self.assertIn("สะท้อนก่อนจบ", shown)
        self.assertEqual(session["phase"], "EVALUATION_QP")
        self.assertEqual(self.saved, [])

    def test_non_good_debug_result_does_not_ask(self):
        session = self._start(P12)
        self.message.content = P12["model_answer"]
        self.sent.clear()
        partial = dict(GOOD_RESULT, understanding_level="PARTIAL",
                       next_action="HINT")

        with patch.object(
            main, "evaluate_student_response", lambda *a, **k: dict(partial)
        ), patch.object(main, "add_hint_usage", lambda **kw: None):
            asyncio.run(main.on_message(self.message))

        self.assertNotIn(EXPLANATION_QUESTION, "\n".join(self.sent))
        self.assertEqual(session["phase"], "ALGORITHM_ANSWER")


class DebugExplanationStorageTest(unittest.TestCase):
    """ที่เก็บ: รายการ debug_explanations ใน extra ไม่ต้องแก้สคีมา SQLite"""

    def test_explanation_is_persisted_in_extra_column(self):
        import logger
        from storage import db

        log = logger.add_learning_log(
            user_id=1, username="t", user_question="!alg P12",
            ku_id=None, ku_title=None, lg_id="LG05", lg_name="x",
            qp_id="QP05", question_id="Q21", system_question="q",
            student_id="S-1"
        )

        logger.add_debug_explanation(
            log["session_id"], EXPLANATION_QUESTION,
            "ลืมรับค่าใหม่", skipped=False, raw_text="ลืมรับค่าใหม่"
        )
        logger.add_debug_explanation(
            log["session_id"], EXPLANATION_QUESTION,
            None, skipped=True, raw_text="ไม่รู้"
        )

        stored = db.get_learning_log(log["session_id"])
        entries = stored["debug_explanations"]
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["explanation"], "ลืมรับค่าใหม่")
        self.assertFalse(entries[0]["skipped"])
        self.assertTrue(entries[1]["skipped"])
        self.assertIsNone(entries[1]["explanation"])

        with db.connect() as connection:
            row = connection.execute(
                "SELECT extra FROM learning_logs WHERE session_id = ?",
                (log["session_id"],)
            ).fetchone()

        self.assertIn("debug_explanations", json.loads(row[0]))


if __name__ == "__main__":
    unittest.main()
