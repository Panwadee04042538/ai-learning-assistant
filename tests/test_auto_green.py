"""
ทดสอบ P01–P03: ตัวตรวจยืนยันครบทุกข้อ (เริ่ม, รับค่า, คำนวณ, แสดงตัวแปรที่คำนวณครบ, จบ)
-> ยกระดับเป็น 🟢 เอง และไม่ให้ Typhoon ลดระดับ + ไม่วิจารณ์การตั้งชื่อตัวแปร
โจทย์อื่นและกรณียืนยันไม่ครบ ไม่ถูกแตะ (ทุกอย่างใช้ mock แทน Typhoon)

วิธีรัน (จากโฟลเดอร์หลักของโปรเจกต์):
    python -m unittest tests.test_auto_green -v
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
from services.problem_service import get_problem  # noqa: E402


SPEC = {
    "P01": ("จำนวนชุด", [("notebook", 1), ("pen", 2), ("folder", 1)]),
    "P02": ("จำนวนนักเรียน", [("paper", 2), ("pencil", 1), ("eraser", 1)]),
    "P03": ("จำนวนกลุ่ม", [("table", 1), ("chair", 4), ("cloth", 1)]),
}

DISPLAY_FORMS = (
    "แสดงผล {0} {1} {2}", "แสดง {0}, {1}, {2}", "แสดงค่า {0} {1} {2}",
    "พิมพ์ {0} {1} {2}", "print {0}, {1}, {2}",
)

# ข้อความจริงที่ Typhoon เขียนวิจารณ์ P02/P03 (จาก live eval)
TYPHOON_NAMING_IM = (
    "คุณได้คำนวณจำนวนกระดาษ ดินสอ และยางลบแล้ว แต่ยังไม่ได้แสดงผลลัพธ์ที่ชัดเจนว่าเป็น "
    "'จำนวนกระดาษทั้งหมด, จำนวนดินสอทั้งหมด, จำนวนยางลบทั้งหมด' ตามที่โจทย์ต้องการ "
    "คุณช่วยตรวจสอบอีกครั้งว่าขั้นตอนการแสดงผลนั้นสื่อความหมายตรงกับโจทย์หรือไม่?"
)


def build_answer(problem_id, display_line="แสดงผล {0} {1} {2}", drop=None,
                 trailer=""):
    thai, items = SPEC[problem_id]
    names = [name for name, _ in items]
    lines = {"start": "1. เริ่มต้น", "input": f"2. รับค่า {thai}"}

    for index, (name, factor) in enumerate(items):
        lines[f"calc{index}"] = f"{3 + index}. คำนวณ {name} = {thai} x {factor}"

    lines["display"] = f"6. {display_line.format(*names)}"
    lines["end"] = "7. จบ"

    for key in drop or ():
        lines.pop(key, None)

    return "\n".join(lines.values()) + trailer


class FakeLlm:
    def __init__(self, level="PARTIAL", **overrides):
        self.payload = {
            "response_type": "ALGORITHM_ANSWER",
            "understanding_level": level,
            "feedback": "คุณเข้าใจว่าต้องรับค่าและคำนวณ ซึ่งเป็นขั้นตอนสำคัญ",
            "strength": "มีการรับค่าและคำนวณ",
            "improvement": "",
            "progress": "",
            "next_action": "CONTINUE" if level == "GOOD" else "HINT",
        }
        self.payload.update(overrides)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return json.dumps(self.payload, ensure_ascii=False)


def evaluate(problem_id, answer, level="PARTIAL", problem_ref=None,
             verify=True, skip=False, **overrides):
    problem = get_problem(problem_id)
    llm = FakeLlm(level, **overrides)
    kwargs = {"skip_required_check": skip}

    if verify:
        kwargs["verify_facts"] = True
        kwargs["problem_id"] = problem_ref or problem_id

    result = srs.evaluate_student_response(
        "LG02", problem["situation"], answer, llm,
        [], None, None, problem["output"], problem["model_answer"], **kwargs
    )

    return result, llm


def read_log():
    path = srs.DEBUG_EVAL_LOG_PATH

    if not os.path.exists(path):
        return []

    with open(path, encoding="utf-8") as file:
        return [json.loads(line) for line in file]


# ----------------------------------------------------------------------
# ยกระดับเป็น 🟢
# ----------------------------------------------------------------------

class UpgradeTest(unittest.TestCase):

    def test_yellow_and_red_become_green_when_every_fact_is_verified(self):
        for problem_id in SPEC:
            for form in DISPLAY_FORMS:
                for level in ("PARTIAL", "NEEDS_IMPROVEMENT"):
                    with self.subTest(
                        problem=problem_id, form=form, level=level
                    ):
                        result, _ = evaluate(
                            problem_id, build_answer(problem_id, form), level
                        )

                        self.assertEqual(result["understanding_level"], "GOOD")
                        self.assertEqual(result["next_action"], "CONTINUE")
                        self.assertEqual(
                            result["feedback"], srs.AUTO_GREEN_FEEDBACK
                        )
                        self.assertEqual(result["improvement"], "")
                        self.assertTrue(result["auto_green"])
                        self.assertEqual(result["auto_green_from"], level)

    def test_typhoon_criticism_cannot_pull_it_down(self):
        result, _ = evaluate(
            "P02", build_answer("P02"), "PARTIAL",
            improvement=TYPHOON_NAMING_IM,
            feedback="แต่ยังมีจุดที่ต้องตรวจสอบเกี่ยวกับการแสดงผลลัพธ์",
        )

        self.assertEqual(result["understanding_level"], "GOOD")

    def test_the_reported_p02_print_with_explanation_line(self):
        answer = build_answer(
            "P02", "พิมพ์ {0} {1} {2}",
            trailer="\nอธิบาย: ตรวจจำนวนก่อนแล้วค่อยคิดส่วนลด",
        )

        result, _ = evaluate(
            "P02", answer, "PARTIAL", improvement=TYPHOON_NAMING_IM
        )

        self.assertEqual(result["understanding_level"], "GOOD")
        self.assertTrue(result["auto_green"])

    def test_a_result_that_is_already_green_is_left_untouched(self):
        result, _ = evaluate(
            "P01", build_answer("P01"), "GOOD",
            feedback="คุณเข้าใจโจทย์ได้ดี", strength="มีขั้นตอนครบ",
        )

        self.assertEqual(result["understanding_level"], "GOOD")
        self.assertEqual(result["feedback"], "คุณเข้าใจโจทย์ได้ดี")
        self.assertNotIn("auto_green", result)
        self.assertEqual(read_log(), [])

    def test_upgrade_is_logged_with_the_original_typhoon_text(self):
        evaluate(
            "P03", build_answer("P03"), "PARTIAL",
            feedback="ข้อความเดิมของ Typhoon", improvement="คำวิจารณ์เดิม",
        )

        lines = read_log()
        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertEqual(line["event"], "auto_green_upgrade")
        self.assertEqual(line["problem_id"], "P03")
        self.assertEqual(line["from_level"], "PARTIAL")
        self.assertEqual(line["original_feedback"], "ข้อความเดิมของ Typhoon")
        self.assertEqual(line["original_improvement"], "คำวิจารณ์เดิม")
        self.assertEqual(
            line["verified_facts"],
            ["start", "input", "calculation", "output", "naming", "end"],
        )
        self.assertIn("raw_response", line)

    def test_missing_any_required_step_is_not_upgraded(self):
        cases = {
            "start": ["start"], "input": ["input"], "end": ["end"],
            "display": ["display"],
            "calc": ["calc0", "calc1", "calc2"],
        }

        for label, drop in cases.items():
            with self.subTest(missing=label):
                result, _ = evaluate(
                    "P01", build_answer("P01", drop=drop), "PARTIAL",
                    improvement="เหตุผลของ Typhoon", skip=True,
                )

                self.assertNotIn("auto_green", result)
                self.assertNotEqual(result["understanding_level"], "GOOD")

    def test_a_display_that_misses_a_computed_variable_is_not_upgraded(self):
        result, _ = evaluate(
            "P03", build_answer("P03", "แสดงผล {0} {1}"), "PARTIAL",
            improvement="เหตุผลของ Typhoon",
        )

        self.assertNotIn("auto_green", result)
        self.assertEqual(result["understanding_level"], "PARTIAL")

    def test_fewer_computed_values_than_the_expected_output_is_not_upgraded(self):
        answer = build_answer("P01", "แสดงผล {0} {1}", drop=["calc2"])

        result, _ = evaluate("P01", answer, "PARTIAL", improvement="x")

        self.assertNotIn("auto_green", result)

    def test_rule_rejection_still_comes_first_without_end(self):
        result, llm = evaluate("P01", build_answer("P01", drop=["end"]))

        self.assertTrue(result["rule_based"])
        self.assertIs(result["counts_attempt"], False)
        self.assertEqual(llm.prompts, [])

    def test_other_problems_are_never_auto_upgraded(self):
        answer = (
            "1. เริ่มต้น\n2. รับค่า pages, price\n"
            "3. คำนวณ cost = pages × price\n4. ถ้า pages ≥ 20\n"
            "   cost = cost - 10\n5. แสดงค่า cost\n6. จบ"
        )

        for problem_id in ("P04", "P05", "P06", "P07", "P13"):
            with self.subTest(problem=problem_id):
                result, _ = evaluate(
                    problem_id, answer, "PARTIAL", improvement="เหตุผล"
                )

                self.assertNotIn("auto_green", result)
                self.assertEqual(result["understanding_level"], "PARTIAL")

    def test_p01_answer_labelled_with_another_problem_id_is_not_upgraded(self):
        result, _ = evaluate(
            "P01", build_answer("P01"), "PARTIAL", problem_ref="P04",
            improvement="เหตุผล",
        )

        self.assertNotIn("auto_green", result)

    def test_without_verify_facts_or_problem_id_nothing_changes(self):
        answer = build_answer("P01")

        no_verify, _ = evaluate("P01", answer, "PARTIAL", verify=False)
        no_id = srs.evaluate_student_response(
            "LG02", get_problem("P01")["situation"], answer,
            FakeLlm("PARTIAL"), [], None, None,
            get_problem("P01")["output"], get_problem("P01")["model_answer"],
            verify_facts=True,
        )

        self.assertEqual(no_verify["understanding_level"], "PARTIAL")
        self.assertEqual(no_id["understanding_level"], "PARTIAL")

    def test_debug_problems_are_never_upgraded(self):
        problem = get_problem("P12")
        llm = FakeLlm("PARTIAL", matches_model_answer=True)
        bug_info = {
            "problem_id": "P12", "bug_type": problem["bug_type"],
            "bug_location": problem["bug_location"],
            "buggy_algorithm": problem["buggy_algorithm"],
        }

        result = srs.evaluate_student_response(
            "LG05", problem["situation"], problem["model_answer"], llm,
            [], None, None, problem["output"], problem["model_answer"],
            bug_info=bug_info, verify_facts=True, problem_id="P01",
        )

        self.assertNotIn("auto_green", result)

    def test_no_yellow_flag_is_logged_for_an_upgraded_result(self):
        result, _ = evaluate("P01", build_answer("P01"), "PARTIAL")

        self.assertNotIn("verified_but_yellow", result)
        self.assertEqual(
            [line["event"] for line in read_log()], ["auto_green_upgrade"]
        )


# ----------------------------------------------------------------------
# ไม่วิจารณ์การตั้งชื่อตัวแปร (P01-P03)
# ----------------------------------------------------------------------

class NamingTest(unittest.TestCase):

    def test_naming_is_a_fact_only_for_p01_p03_with_verified_output(self):
        for problem_id in SPEC:
            facts = srs.detect_verified_facts(
                build_answer(problem_id), get_problem(problem_id)["output"],
                None, True, problem_id,
            )

            self.assertIn("naming", facts)

        for other in ("P04", "P07"):
            facts = srs.detect_verified_facts(
                get_problem(other)["model_answer"], get_problem(other)["output"],
                None, True, other,
            )

            self.assertNotIn("naming", facts)

        unverified = srs.detect_verified_facts(
            build_answer("P01", "แสดงผล {0} {1}"),
            get_problem("P01")["output"], None, True, "P01",
        )
        self.assertNotIn("naming", unverified)

    def test_prompt_tells_typhoon_not_to_judge_the_names(self):
        _, llm = evaluate("P03", build_answer("P03"))

        self.assertIn(srs.FACT_NOTE_LINES["naming"], llm.prompts[0])
        self.assertIn("ไม่ต้องวิจารณ์", llm.prompts[0])

    def test_naming_criticism_is_filtered_out(self):
        for text in (
            "ชื่อตัวแปรไม่สื่อความหมายตรงกับโจทย์",
            "ลองตั้งชื่อตัวแปรให้สื่อถึงจำนวนสมุดมากกว่านี้",
            "ข้อความที่แสดงสื่อความหมายตรงกับ 'จำนวนโต๊ะทั้งหมด' หรือยัง?",
            "ลองตรวจว่าตรงกับ Expected Output หรือไม่",
        ):
            for field in ("feedback", "strength", "improvement"):
                with self.subTest(text=text, field=field):
                    # GOOD: ไม่ถูกยกระดับ จึงเห็นผลของตัวกรองล้วน ๆ
                    result, _ = evaluate(
                        "P03", build_answer("P03"), "GOOD",
                        **{field: f"ทำได้ดี\n{text}"}
                    )

                    self.assertEqual(result[field], "ทำได้ดี")

    def test_naming_filter_is_not_used_for_other_problems(self):
        problem = get_problem("P04")
        answer = (
            "1. เริ่มต้น\n2. รับค่า pages, price\n"
            "3. คำนวณ cost = pages × price\n4. แสดงค่า cost\n5. จบ"
        )
        llm = FakeLlm(
            "PARTIAL", improvement="ชื่อตัวแปรไม่สื่อความหมายตรงกับโจทย์"
        )

        result = srs.evaluate_student_response(
            "LG02", problem["situation"], answer, llm, [], None, None,
            problem["output"], problem["model_answer"],
            verify_facts=True, problem_id="P04",
        )

        self.assertEqual(
            result["improvement"], "ชื่อตัวแปรไม่สื่อความหมายตรงกับโจทย์"
        )


# ----------------------------------------------------------------------
# ข้อความที่นักเรียนเห็น
# ----------------------------------------------------------------------

class _Channel:
    def __init__(self, sent):
        self.sent = sent

    async def send(self, text=None, **kwargs):
        self.sent.append(text or "")
        return _Message(None, self, "")


class _Author:
    id = 9802
    bot = False

    def __str__(self):
        return "tester#9802"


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


class StudentViewTest(unittest.TestCase):

    def setUp(self):
        main.pending_learning_sessions.clear()
        self.sent = []
        self.ctx = _Ctx(self.sent)
        self.message = _Message(self.ctx.author, _Channel(self.sent), "")
        self.patches = [
            patch.object(main, "is_registered", lambda uid: True),
            patch.object(main, "get_student_id", lambda uid: "S-9802"),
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

    def _submit(self, problem_id, answer, fake=None):
        asyncio.run(
            main._start_problem_algorithm_session(
                self.ctx, get_problem(problem_id)
            )
        )
        session = main.pending_learning_sessions[self.ctx.author.id]
        session["phase"] = "ALGORITHM_ANSWER"
        self.sent.clear()
        self.message.content = answer

        with patch.object(main, "ask_evaluation", fake or FakeLlm("PARTIAL")):
            asyncio.run(main.on_message(self.message))

        return session, "\n".join(self.sent)

    def test_p01_p03_yellow_from_typhoon_is_shown_as_green(self):
        for problem_id in SPEC:
            with self.subTest(problem=problem_id):
                main.pending_learning_sessions.clear()

                _, card = self._submit(
                    problem_id, build_answer(problem_id),
                    FakeLlm("PARTIAL", improvement=TYPHOON_NAMING_IM),
                )

                self.assertIn("🟢", card)
                self.assertNotIn("🟡", card)
                self.assertIn(srs.AUTO_GREEN_FEEDBACK, card)
                self.assertNotIn("สื่อความหมาย", card)

    def test_other_problems_keep_the_typhoon_level(self):
        answer = (
            "1. เริ่มต้น\n2. รับค่า pages, price\n"
            "3. คำนวณ cost = pages × price\n4. แสดงค่า cost\n5. จบ"
        )

        _, card = self._submit("P04", answer)

        self.assertIn("🟡", card)
        self.assertNotIn("🟢", card)

    def test_missing_end_message_says_exactly_what_is_missing(self):
        session, card = self._submit(
            "P01", build_answer("P01", drop=["end"])
        )

        self.assertIn("⚪ อัลกอริทึม", card)
        self.assertNotIn("🟡", card)
        self.assertIn("ยังไม่ครบองค์ประกอบที่จำเป็น", card)
        self.assertIn("อัลกอริทึมยังขาดขั้นจบ", card)
        self.assertIn("ลองเพิ่ม 'จบ' เป็นขั้นสุดท้าย", card)
        self.assertIn("ครั้งนี้ยังไม่นับเป็นครั้งที่ตอบ", card)
        self.assertEqual(session["attempt"], 1)
        self.assertNotIn("🟢", card)

    def test_missing_display_message_says_exactly_what_is_missing(self):
        _, card = self._submit("P01", build_answer("P01", drop=["display"]))

        self.assertIn("อัลกอริทึมยังขาดขั้นแสดงผล", card)
        self.assertIn("'แสดง [ผลลัพธ์]'", card)


if __name__ == "__main__":
    unittest.main()
