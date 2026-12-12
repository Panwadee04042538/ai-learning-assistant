"""
ตรวจตัวคูณต่อหน่วยก่อนบังคับ 🟢 (P01-P03) — ใช้ mock แทน Typhoon

    python -m unittest tests.test_factor_check -v
"""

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
from tests.test_auto_green import SPEC, evaluate, read_log  # noqa: E402


def answer_with_factors(problem_id, factors, glued=False):
    thai, items = SPEC[problem_id]
    names = [name for name, _ in items]
    lines = ["1. เริ่มต้น", f"2. รับค่า {thai}"]

    for index, (name, factor) in enumerate(zip(names, factors)):
        lines.append(f"{3 + index}. คำนวณ {name} = {thai} x {factor}")

    lines.append("6. แสดงผล " + " ".join(names))
    lines.append("7. จบ")

    if glued:
        # ติดกันหมด ไม่มีเลขข้อ/ขึ้นบรรทัดใหม่
        return "".join(line.split(". ", 1)[1] for line in lines)

    return "\n".join(lines)


CORRECT = {"P01": [1, 2, 1], "P02": [2, 1, 1], "P03": [1, 4, 1]}
WRONG_ONE = {"P01": [1, 1, 1], "P02": [2, 1, 5], "P03": [1, 5, 1]}


class FactorCheckTest(unittest.TestCase):

    def check(self, problem_id, answer):
        problem = get_problem(problem_id)

        return srs.multiplier_check(
            answer, problem["output"], problem["model_answer"], problem_id
        )

    def test_correct_factors_are_ok_and_upgraded(self):
        for problem_id, factors in CORRECT.items():
            with self.subTest(problem=problem_id):
                answer = answer_with_factors(problem_id, factors)

                self.assertEqual(self.check(problem_id, answer)[0], "ok")
                result, _ = evaluate(problem_id, answer, "PARTIAL")
                self.assertTrue(result["auto_green"])

    def test_one_wrong_factor_is_never_green(self):
        for problem_id, factors in WRONG_ONE.items():
            for level in ("PARTIAL", "NEEDS_IMPROVEMENT", "GOOD"):
                with self.subTest(problem=problem_id, typhoon=level):
                    result, _ = evaluate(
                        problem_id, answer_with_factors(problem_id, factors),
                        level,
                    )

                    self.assertNotEqual(result["understanding_level"], "GOOD")
                    self.assertNotIn("auto_green", result)
                    self.assertTrue(result["factor_mismatch"])

    def test_the_wrong_variable_is_named_without_the_correct_value(self):
        result, _ = evaluate(
            "P02", answer_with_factors("P02", [2, 1, 5]), "GOOD",
            feedback="ตัวคูณของ eraser ควรเป็น 1 ไม่ใช่ 5. ทำได้ดีในส่วนอื่น",
            improvement="ใช้ 1 แทน 5",
        )

        self.assertIn("eraser", result["improvement"])
        self.assertIn("ตัวคูณตรงกับที่โจทย์กำหนดหรือไม่", result["improvement"])
        text = result["feedback"] + result["improvement"]
        self.assertNotRegex(text, r"\d")
        self.assertNotIn("ควรเป็น", text)

    def test_swapped_factors_are_caught_when_names_are_thai(self):
        answer = (
            "1. เริ่มต้น\n2. รับค่า จำนวนนักเรียน\n"
            "3. คำนวณ กระดาษ = จำนวนนักเรียน x 1\n"
            "4. คำนวณ ดินสอ = จำนวนนักเรียน x 2\n"
            "5. คำนวณ ยางลบ = จำนวนนักเรียน x 1\n"
            "6. แสดงผล กระดาษ ดินสอ ยางลบ\n7. จบ"
        )

        status, names = self.check("P02", answer)

        self.assertEqual(status, "mismatch")
        self.assertIn("ดินสอ", names)

    def test_other_operator_forms_are_read(self):
        for form in ("n × {0}", "{0} * n", "n*{0}", "n คูณ {0}"):
            with self.subTest(form=form):
                answer = (
                    "1. เริ่มต้น\n2. รับค่า n\n"
                    f"3. คำนวณ paper = {form.format(2)}\n"
                    f"4. คำนวณ pencil = {form.format(1)}\n"
                    f"5. คำนวณ eraser = {form.format(1)}\n"
                    "6. แสดงผล paper pencil eraser\n7. จบ"
                )

                self.assertEqual(self.check("P02", answer)[0], "ok")

    def test_named_constants_are_resolved(self):
        answer = (
            "1. เริ่มต้น\n2. กำหนด p = 2, q = 1, r = 1\n3. รับค่า n\n"
            "4. คำนวณ paper = n × p\n5. คำนวณ pencil = n × q\n"
            "6. คำนวณ eraser = n × r\n"
            "7. แสดงผล paper pencil eraser\n8. จบ"
        )

        self.assertEqual(self.check("P02", answer)[0], "ok")

    def test_glued_text_never_becomes_a_wrong_green(self):
        for problem_id in ("P02", "P03"):
            for factors in (CORRECT[problem_id], WRONG_ONE[problem_id]):
                with self.subTest(problem=problem_id, factors=factors):
                    result, _ = evaluate(
                        problem_id,
                        answer_with_factors(problem_id, factors, glued=True),
                        "PARTIAL", skip=True, improvement="เหตุผลของ Typhoon",
                    )

                    # ติดกัน -> ดึงไม่ได้/ขาดขั้น -> ไม่บังคับ 🟢 ปล่อย Typhoon ตัดสิน
                    self.assertNotEqual(result["understanding_level"], "GOOD")

    def test_unparseable_factors_fall_back_to_typhoon(self):
        answer = (
            "1. เริ่มต้น\n2. รับค่า n\n"
            "3. คำนวณ a = n + n\n4. คำนวณ b = n x 1\n5. คำนวณ c = n x 1\n"
            "6. แสดงผล a b c\n7. จบ"
        )

        self.assertEqual(self.check("P02", answer)[0], "unknown")

        result, _ = evaluate("P02", answer, "PARTIAL", improvement="เหตุผล")
        self.assertNotIn("auto_green", result)
        self.assertEqual(result["understanding_level"], "PARTIAL")
        self.assertEqual(result["improvement"], "เหตุผล")
        self.assertEqual(read_log()[-1]["event"], "factor_unknown")

        no_sign = (
            "1. เริ่มต้น\n2. รับค่า n\n3. คำนวณ a = n*2 b = n*1 c = n*1\n"
            "4. แสดงผล a b c\n5. จบ"
        )
        self.assertEqual(self.check("P02", no_sign)[0], "unknown")

    def test_p01_old_all_ones_is_no_longer_accepted(self):
        for factors in ([1, 1, 1], [3, 7, 2], [10, 2, 1], [0, 2, 1]):
            with self.subTest(factors=factors):
                answer = answer_with_factors("P01", factors)

                self.assertEqual(self.check("P01", answer)[0], "mismatch")
                result, _ = evaluate("P01", answer, "GOOD")
                self.assertNotEqual(result["understanding_level"], "GOOD")

    def test_the_hint_names_the_variable_that_is_really_wrong(self):
        # ลืมคูณ 2 ที่ปากกา: ค่าอื่นเป็น 1 เหมือนกัน ต้องไม่ชี้ไปที่สมุด
        status, names = self.check(
            "P01", answer_with_factors("P01", [1, 1, 1])
        )
        self.assertEqual((status, names), ("mismatch", ["pen"]))

        result, _ = evaluate(
            "P01", answer_with_factors("P01", [1, 1, 1]), "GOOD"
        )
        self.assertIn("'pen'", result["improvement"])
        self.assertNotIn("notebook", result["improvement"])

    def test_no_variable_is_named_when_it_cannot_be_told_which(self):
        answer = (
            "1. เริ่มต้น\n2. รับค่า n\n3. คำนวณ a = n x 1\n"
            "4. คำนวณ b = n x 1\n5. คำนวณ c = n x 1\n"
            "6. แสดงผล a b c\n7. จบ"
        )

        self.assertEqual(self.check("P01", answer), ("mismatch", []))
        result, _ = evaluate("P01", answer, "GOOD")
        self.assertIn("ขั้นคำนวณ", result["improvement"])
        self.assertNotEqual(result["understanding_level"], "GOOD")

    def test_p01_swapped_pen_factor_is_caught_by_name(self):
        status, names = self.check(
            "P01", answer_with_factors("P01", [2, 1, 1])
        )

        self.assertEqual(status, "mismatch")
        self.assertIn("notebook", names)
        self.assertIn("pen", names)

    def test_p01_named_constants_like_the_model_answer(self):
        model = get_problem("P01")["model_answer"].replace(
            "แสดง ", "แสดงผล "
        )

        for label, answer in (
            ("model", model),
            ("no_space_after_define", model.replace("กำหนด ", "กำหนด")),
        ):
            with self.subTest(case=label):
                self.assertEqual(self.check("P01", answer)[0], "ok")

    def test_p01_unparseable_factors_fall_back_to_typhoon(self):
        weird = answer_with_factors("P01", [1, 2, 1]).replace(
            "จำนวนชุด x 1", "จำนวนชุด + 1", 1
        )

        self.assertEqual(self.check("P01", weird)[0], "unknown")

    def test_mismatch_is_logged_and_does_not_log_an_upgrade(self):
        evaluate("P03", answer_with_factors("P03", [1, 5, 1]), "PARTIAL")

        events = [line["event"] for line in read_log()]
        self.assertIn("factor_mismatch", events)
        self.assertNotIn("auto_green_upgrade", events)


def english_answer(problem_id, names, factors):
    """ชื่อตัวแปรภาษาอังกฤษตามที่กำหนด + ตัวคูณตามที่กำหนด"""
    thai = SPEC[problem_id][0]
    lines = ["1. เริ่มต้น", f"2. รับค่า {thai}"]

    for index, (name, factor) in enumerate(zip(names, factors)):
        lines.append(f"{3 + index}. คำนวณ {name} = {thai} x {factor}")

    lines.append("6. แสดงผล " + " ".join(names))
    lines.append("7. จบ")

    return "\n".join(lines)


class FactorNameMappingTest(unittest.TestCase):

    def check(self, problem_id, answer):
        problem = get_problem(problem_id)

        return srs.multiplier_check(
            answer, problem["output"], problem["model_answer"], problem_id
        )

    def test_the_bank_has_aliases_for_p01_p03_items(self):
        for problem_id in ("P01", "P02", "P03"):
            aliases = get_problem(problem_id)["item_aliases"]

            self.assertEqual(len(aliases), 3)
            self.assertTrue(all(len(group) >= 3 for group in aliases))

    def test_mappable_english_names_with_swapped_factors_are_never_green(self):
        cases = {
            "P02": [
                (["paper", "pencil", "eraser"], [1, 2, 1]),
                (["total_paper", "total_pencil", "total_eraser"], [1, 1, 2]),
                (["sheets", "pencils", "rubber"], [1, 2, 1]),
                (["paperCount", "pencilCount", "eraserCount"], [1, 1, 2]),
            ],
            "P03": [
                (["table", "chair", "cloth"], [4, 1, 1]),
                (["tables", "chairs", "tablecloth"], [1, 1, 4]),
                (["total_table", "total_chair", "total_table_cloth"], [1, 1, 4]),
            ],
        }

        for problem_id, variants in cases.items():
            for names, factors in variants:
                for level in ("PARTIAL", "GOOD"):
                    with self.subTest(problem=problem_id, names=names,
                                      level=level):
                        answer = english_answer(problem_id, names, factors)

                        self.assertEqual(
                            self.check(problem_id, answer)[0], "mismatch"
                        )
                        result, _ = evaluate(problem_id, answer, level)
                        self.assertNotEqual(
                            result["understanding_level"], "GOOD"
                        )
                        self.assertNotIn("auto_green", result)

    def test_mappable_english_names_with_right_factors_are_green(self):
        cases = {
            "P02": [
                (["paper", "pencil", "eraser"], [2, 1, 1]),
                (["total_paper", "total_pencil", "total_eraser"], [2, 1, 1]),
                (["sheets", "pen", "rubber"], [2, 1, 1]),
                (["PaperTotal", "PencilTotal", "EraserTotal"], [2, 1, 1]),
            ],
            "P03": [
                (["table", "chair", "cloth"], [1, 4, 1]),
                (["total_table", "total_chair", "total_table_cloth"], [1, 4, 1]),
                (["desk", "seats", "cover"], [1, 4, 1]),
            ],
        }

        for problem_id, variants in cases.items():
            for names, factors in variants:
                with self.subTest(problem=problem_id, names=names):
                    result, _ = evaluate(
                        problem_id, english_answer(problem_id, names, factors),
                        "PARTIAL",
                    )

                    self.assertTrue(result["auto_green"])

    def test_unmappable_english_names_are_not_forced_even_with_right_factors(
        self
    ):
        for problem_id, factors in (("P02", [2, 1, 1]), ("P03", [1, 4, 1])):
            with self.subTest(problem=problem_id):
                answer = english_answer(problem_id, ["a", "b", "c"], factors)

                self.assertEqual(self.check(problem_id, answer)[0], "unmapped")

                result, _ = evaluate(
                    problem_id, answer, "PARTIAL", improvement="เหตุผล"
                )

                self.assertNotIn("auto_green", result)
                self.assertEqual(result["understanding_level"], "PARTIAL")
                self.assertEqual(result["improvement"], "เหตุผล")
                last = read_log()[-1]
                self.assertEqual(last["event"], "factor_name_unmapped")
                self.assertEqual(last["unmapped_names"], ["a", "b", "c"])

    def test_one_unmappable_name_among_mappable_ones_is_not_forced(self):
        answer = english_answer("P02", ["paper", "x1", "eraser"], [2, 1, 1])

        self.assertEqual(self.check("P02", answer)[0], "unmapped")

    def test_two_names_mapping_to_the_same_item_are_unmapped(self):
        answer = english_answer("P02", ["paper", "paper2", "eraser"], [2, 1, 1])

        self.assertEqual(self.check("P02", answer)[0], "unmapped")

    def test_a_name_hitting_two_items_is_unmapped(self):
        answer = english_answer(
            "P02", ["paper_pencil", "pencil", "eraser"], [2, 1, 1]
        )

        self.assertEqual(self.check("P02", answer)[0], "unmapped")

    def test_unrelated_wrong_value_is_still_caught_without_names(self):
        # ตัวเลขผิดชัดเจน ไม่ต้องรู้ชื่อก็จับได้
        answer = english_answer("P02", ["a", "b", "c"], [2, 1, 5])

        self.assertEqual(self.check("P02", answer)[0], "mismatch")

    def test_equal_factors_do_not_need_name_mapping(self):
        # ไม่มีโจทย์จริงที่ตัวคูณเท่ากันหมดแล้ว จึงใช้เฉลยสมมติ
        model = english_answer("P02", ["paper", "pencil", "eraser"], [1, 1, 1])
        answer = english_answer("P02", ["a", "b", "c"], [1, 1, 1])

        status, _ = srs.multiplier_check(
            answer, get_problem("P02")["output"], model, "P02"
        )

        self.assertEqual(status, "ok")

    def test_unmapped_event_is_not_logged_when_mapping_succeeds(self):
        evaluate("P02", english_answer(
            "P02", ["paper", "pencil", "eraser"], [2, 1, 1]), "PARTIAL")

        self.assertNotIn(
            "factor_name_unmapped", [line["event"] for line in read_log()]
        )


if __name__ == "__main__":
    unittest.main()
