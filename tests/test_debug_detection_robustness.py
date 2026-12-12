"""
ทดสอบความแม่นของ detect_unchanged_buggy_answer กับคำตอบที่เขียนต่างจาก model_answer

- กลุ่ม CORRECT: คำตอบที่ "ถูกต้องในตรรกะ" แต่เขียนต่างจากเฉลย (ชื่อตัวแปร ถ้อยคำ
  การเรียงบรรทัดที่ยังถูกลำดับ ฯลฯ) ต้อง "ไม่ถูกจับ" ว่าเป็นฉบับผิดเดิม
  (ถ้าถูกจับ = false positive ผู้เรียนที่ทำถูกจะถูกลดระดับ)
- กลุ่ม WRONG: คำตอบที่ "ผิดแบบเดิมแต่เขียนต่างออกไป" ควร "ถูกจับ"
  (ถ้าไม่ถูกจับ = false negative ยังต้องพึ่ง Typhoon ตัดสิน)

ตัวอย่างที่พฤติกรรมปัจจุบันยังไม่ตรงกับที่ควรเป็น ระบุไว้ใน KNOWN_GAPS และติด
expectedFailure ไว้ เพื่อให้ชุดเทสต์ผ่านแต่ยังเห็นช่องว่างชัดเจน เมื่อแก้โค้ดจน
ตัวอย่างนั้นถูกต้อง เทสต์จะรายงาน "unexpected success" ให้เอา marker ออกจาก
KNOWN_GAPS

วิธีรัน (จากโฟลเดอร์หลักของโปรเจกต์):
    python -m unittest tests.test_debug_detection_robustness -v
    python tests/test_debug_detection_robustness.py   (พิมพ์ตารางความคล้าย)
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


# (id, problem_id, คำอธิบาย, ข้อความคำตอบ, ควรถูกจับ?)
SAMPLES = [
    # ------------------------------ P10 ถูก ------------------------------
    ("p10_ok_not_exceed", "P10", "ถ้า weight ไม่เกิน 2", (
        "1. เริ่มต้น\n2. รับค่า weight\n3. ถ้า weight ไม่เกิน 2\n"
        "      shipping = 40\n   มิฉะนั้น\n      shipping = 60\n"
        "4. แสดงค่า shipping\n5. จบ"
    ), False),
    ("p10_ok_thai_names", "P10", "ตัวแปร น้ำหนัก / ค่าส่ง", (
        "1. เริ่มต้น\n2. รับค่า น้ำหนัก\n3. ถ้า น้ำหนัก ≤ 2\n"
        "      ค่าส่ง = 40\n   มิฉะนั้น\n      ค่าส่ง = 60\n"
        "4. แสดงค่า ค่าส่ง\n5. จบ"
    ), False),
    ("p10_ok_but_if_not", "P10", "ใช้ แต่ถ้าไม่ แทน มิฉะนั้น", (
        "1. เริ่มต้น\n2. รับค่า weight\n3. ถ้า weight ≤ 2\n"
        "      shipping = 40\n   แต่ถ้าไม่\n      shipping = 60\n"
        "4. แสดงค่า shipping\n5. จบ"
    ), False),
    ("p10_ok_prose", "P10", "ประโยคอธิบายสั้น ๆ", (
        "เริ่มต้น รับน้ำหนักพัสดุ ถ้าน้ำหนักไม่เกิน 2 กิโลกรัม ค่าส่งเป็น 40 บาท "
        "ถ้าหนักกว่านั้นค่าส่งเป็น 60 บาท แสดงค่าส่ง จบ"
    ), False),
    ("p10_ok_english", "P10", "ภาษาอังกฤษ if/else", (
        "1. start\n2. input weight\n3. if weight <= 2 then shipping = 40 "
        "else shipping = 60\n4. print shipping\n5. end"
    ), False),
    # ------------------------------ P10 ผิดเดิม ------------------------------
    ("p10_bug_less_than_word", "P10", "ผิดเดิม: น้อยกว่า 2", (
        "1. เริ่มต้น\n2. รับค่า weight\n3. ถ้า weight น้อยกว่า 2\n"
        "      shipping = 40\n   มิฉะนั้น\n      shipping = 60\n"
        "4. แสดงค่า shipping\n5. จบ"
    ), True),
    ("p10_bug_thai_names", "P10", "ผิดเดิม: ตัวแปร น้ำหนัก / ค่าส่ง", (
        "1. เริ่มต้น\n2. รับค่า น้ำหนัก\n3. ถ้า น้ำหนัก < 2\n"
        "      ค่าส่ง = 40\n   มิฉะนั้น\n      ค่าส่ง = 60\n"
        "4. แสดงค่า ค่าส่ง\n5. จบ"
    ), True),
    ("p10_bug_english", "P10", "ผิดเดิม: ภาษาอังกฤษ if/else", (
        "1. start\n2. input weight\n3. if weight < 2 then shipping = 40 "
        "else shipping = 60\n4. print shipping\n5. end"
    ), True),
    # ------------------------------ P11 ถูก ------------------------------
    ("p11_ok_short_names", "P11", "ตัวแปร n / per_set", (
        "1. เริ่มต้น\n2. กำหนด per_set = 4\n3. รับค่า n\n"
        "4. คำนวณ total = n × per_set\n5. แสดงค่า total\n6. จบ"
    ), False),
    ("p11_ok_receive_sets_word", "P11", "รับจำนวนชุด แทน รับค่า sets", (
        "1. เริ่มต้น\n2. กำหนด equipment_per_set = 4\n3. รับจำนวนชุด\n"
        "4. คำนวณ total = sets × equipment_per_set\n5. แสดงค่า total\n6. จบ"
    ), False),
    ("p11_ok_independent_steps_swapped", "P11",
     "สลับขั้นที่ไม่ขึ้นต่อกัน (รับค่า sets ก่อนกำหนดค่าคงที่)", (
        "1. เริ่มต้น\n2. รับค่า sets\n3. กำหนด equipment_per_set = 4\n"
        "4. คำนวณ total = sets × equipment_per_set\n5. แสดงค่า total\n6. จบ"
     ), False),
    ("p11_ok_swapped_multiplication", "P11", "สลับตัวคูณ equipment_per_set × sets", (
        "1. เริ่มต้น\n2. กำหนด equipment_per_set = 4\n3. รับค่า sets\n"
        "4. คำนวณ total = equipment_per_set × sets\n5. แสดงค่า total\n6. จบ"
    ), False),
    ("p11_ok_prose", "P11", "ประโยคอธิบายสั้น ๆ", (
        "เริ่มต้น รับจำนวนชุด แล้วนำไปคูณกับ 4 เป็นจำนวนอุปกรณ์ทั้งหมด "
        "แสดงจำนวนอุปกรณ์ทั้งหมด จบ"
    ), False),
    # ------------------------------ P11 ผิดเดิม ------------------------------
    ("p11_bug_short_names", "P11", "ผิดเดิม: ตัวแปร n / per_set", (
        "1. เริ่มต้น\n2. กำหนด per_set = 4\n3. คำนวณ total = n × per_set\n"
        "4. รับค่า n\n5. แสดงค่า total\n6. จบ"
    ), True),
    ("p11_bug_receive_sets_word", "P11", "ผิดเดิม: รับจำนวนชุด", (
        "1. เริ่มต้น\n2. กำหนด equipment_per_set = 4\n"
        "3. คำนวณ total = sets × equipment_per_set\n4. รับจำนวนชุด\n"
        "5. แสดงค่า total\n6. จบ"
    ), True),
    ("p11_bug_prose", "P11", "ผิดเดิม: ประโยคอธิบาย", (
        "เริ่มต้น กำหนดอุปกรณ์ต่อชุดเป็น 4 คำนวณจำนวนอุปกรณ์ทั้งหมดจากจำนวนชุด "
        "แล้วจึงรับจำนวนชุด แสดงจำนวนอุปกรณ์ทั้งหมด จบ"
    ), True),
    # ------------------------------ P12 ถูก ------------------------------
    ("p12_ok_plain_receive", "P12", "รับค่า แทน รับค่า amount", (
        "1. เริ่มต้น\n2. กำหนด total = 0, count = 0\n3. รับค่า\n"
        "4. ทำซ้ำ ขณะที่ amount ≠ -1\n   4.1 total = total + amount\n"
        "   4.2 count = count + 1\n   4.3 รับค่าใหม่\n"
        "5. แสดงค่า total และ count\n6. จบ"
    ), False),
    ("p12_ok_ascii_not_equal", "P12", "ขณะที่ amount != -1", (
        "1. เริ่มต้น\n2. กำหนด total = 0, count = 0\n3. รับค่า amount\n"
        "4. ทำซ้ำ ขณะที่ amount != -1\n   4.1 total = total + amount\n"
        "   4.2 count = count + 1\n   4.3 รับค่า amount ใหม่\n"
        "5. แสดงค่า total และ count\n6. จบ"
    ), False),
    ("p12_ok_reread_other_words", "P12", "รับค่าใหม่ในลูปด้วยถ้อยคำอื่น", (
        "1. เริ่มต้น\n2. กำหนด total = 0, count = 0\n3. รับค่า amount\n"
        "4. ทำซ้ำ ขณะที่ amount ≠ -1\n   4.1 total = total + amount\n"
        "   4.2 count = count + 1\n   4.3 อ่านค่า amount ตัวต่อไป\n"
        "5. แสดงค่า total และ count\n6. จบ"
    ), False),
    ("p12_ok_other_names", "P12", "ตัวแปร x / sum / n", (
        "1. เริ่มต้น\n2. กำหนด sum = 0, n = 0\n3. รับค่า x\n"
        "4. ทำซ้ำ ขณะที่ x != -1\n   4.1 sum = sum + x\n   4.2 n = n + 1\n"
        "   4.3 รับค่า x ใหม่\n5. แสดงค่า sum และ n\n6. จบ"
    ), False),
    ("p12_ok_prose", "P12", "ประโยคอธิบายสั้น ๆ", (
        "เริ่มต้น กำหนด total และ count เป็น 0 รับค่า แล้วทำซ้ำจนกว่าจะได้ -1 "
        "โดยบวกค่าเข้า total เพิ่ม count และรับค่าถัดไปทุกครั้ง "
        "แสดง total และ count จบ"
    ), False),
    # ------------------------------ P12 ผิดเดิม ------------------------------
    ("p12_bug_other_names", "P12", "ผิดเดิม: ตัวแปร x / sum / n", (
        "1. เริ่มต้น\n2. กำหนด sum = 0, n = 0\n3. รับค่า x\n"
        "4. ทำซ้ำ ขณะที่ x != -1\n   4.1 sum = sum + x\n   4.2 n = n + 1\n"
        "5. แสดงค่า sum และ n\n6. จบ"
    ), True),
    ("p12_bug_ascii_not_equal", "P12", "ผิดเดิม: != และ สิ้นสุด", (
        "1. เริ่มต้น\n2. กำหนด total = 0, count = 0\n3. รับค่า amount\n"
        "4. ทำซ้ำ ขณะที่ amount != -1\n   4.1 total = total + amount\n"
        "   4.2 count = count + 1\n5. แสดงค่า total และ count\n6. สิ้นสุด"
    ), True),
    ("p12_bug_prose", "P12", "ผิดเดิม: ประโยคอธิบาย", (
        "เริ่มต้น กำหนด total และ count เป็น 0 รับค่า แล้วทำซ้ำขณะที่ค่าไม่ใช่ -1 "
        "โดยบวกค่าเข้า total และเพิ่ม count แสดง total และ count จบ"
    ), True),
    # ------------ ถูกแต่เขียนใกล้ฉบับผิดมาก (เสี่ยง false positive) ------------
    ("p10_near_ok_compact_spacing", "P10", "ใช้ <= แต่เว้นวรรคต่างจากเฉลย", (
        "1.เริ่มต้น\n2.รับค่า weight\n3.ถ้า weight<=2\nshipping=40\n"
        "มิฉะนั้น\nshipping=60\n4.แสดงค่า shipping\n5.จบ"
    ), False),
    ("p10_near_ok_end_word_and_indent", "P10", "≤ + สิ้นสุด + เยื้องต่าง", (
        "1. เริ่มต้น\n2. รับค่า weight\n3. ถ้า weight ≤ 2\n  shipping = 40\n"
        "   มิฉะนั้น\n  shipping = 60\n4. แสดงค่า shipping\n5. สิ้นสุด"
    ), False),
    ("p10_near_ok_less_or_equal_word", "P10", "น้อยกว่าหรือเท่ากับ 2", (
        "1. เริ่มต้น\n2. รับค่า weight\n3. ถ้า weight น้อยกว่าหรือเท่ากับ 2\n"
        "      shipping = 40\n   มิฉะนั้น\n      shipping = 60\n"
        "4. แสดงค่า shipping\n5. จบ"
    ), False),
    ("p10_near_ok_not_exceed_else", "P10", "ไม่เกิน 2 + else", (
        "1. เริ่มต้น\n2. รับค่า weight\n3. ถ้า weight ไม่เกิน 2\n"
        "      shipping = 40\n   else\n      shipping = 60\n"
        "4. แสดงค่า shipping\n5. จบ"
    ), False),
    ("p11_near_ok_swapped_end_word", "P11", "สลับขั้นที่ไม่ขึ้นต่อกัน + สิ้นสุด", (
        "1. เริ่มต้น\n2. รับค่า sets\n3. กำหนด equipment_per_set = 4\n"
        "4. คำนวณ total = sets × equipment_per_set\n5. แสดงค่า total\n"
        "6. สิ้นสุด"
    ), False),
    ("p11_near_ok_swapped_renamed", "P11", "สลับขั้นที่ไม่ขึ้นต่อกัน + ตัวแปร n/per_set", (
        "1. เริ่มต้น\n2. รับค่า n\n3. กำหนด per_set = 4\n"
        "4. คำนวณ total = n × per_set\n5. แสดงค่า total\n6. จบ"
    ), False),
    ("p11_near_ok_label_words", "P11", "รับค่า จำนวนชุด sets", (
        "1. เริ่มต้น\n2. กำหนด equipment_per_set = 4\n3. รับค่า จำนวนชุด sets\n"
        "4. คำนวณ total = sets × equipment_per_set\n5. แสดงค่า total\n6. จบ"
    ), False),
    ("p12_near_ok_reread_again", "P12", "รับค่า amount อีกครั้ง ในลูป", (
        "1. เริ่มต้น\n2. กำหนด total = 0, count = 0\n3. รับค่า amount\n"
        "4. ทำซ้ำ ขณะที่ amount ≠ -1\n   4.1 total = total + amount\n"
        "   4.2 count = count + 1\n   4.3 รับค่า amount อีกครั้ง\n"
        "5. แสดงค่า total และ count\n6. จบ"
    ), False),
    ("p12_near_ok_reread_bare", "P12", "รับค่า amount (สั้นที่สุด) ในลูป", (
        "1. เริ่มต้น\n2. กำหนด total = 0, count = 0\n3. รับค่า amount\n"
        "4. ทำซ้ำ ขณะที่ amount ≠ -1\n   4.1 total = total + amount\n"
        "   4.2 count = count + 1\n   4.3 รับค่า amount\n"
        "5. แสดงค่า total และ count\n6. จบ"
    ), False),
    ("p12_near_ok_reread_compact_no_numbers", "P12", "ไม่มีเลขข้อ เขียนติดกัน", (
        "เริ่มต้น\ntotal=0,count=0\nรับค่า amount\nทำซ้ำ ขณะที่ amount≠-1\n"
        "total=total+amount\ncount=count+1\nรับค่า amount\n"
        "แสดงค่า total และ count\nจบ"
    ), False),
    ("p12_near_ok_reread_ascii_end_word", "P12", "!= + รับค่า amount อีกครั้ง + สิ้นสุด", (
        "1. เริ่มต้น\n2. กำหนด total = 0, count = 0\n3. รับค่า amount\n"
        "4. ทำซ้ำ ขณะที่ amount != -1\n   4.1 total = total + amount\n"
        "   4.2 count = count + 1\n   4.3 รับค่า amount อีกครั้ง\n"
        "5. แสดงค่า total และ count\n6. สิ้นสุด"
    ), False),
]

# ตัวอย่างที่พฤติกรรมปัจจุบันไม่ตรงกับที่ควรเป็น (ดู docstring ด้านบน)
#
# ทั้งหมดเป็น false negative (ผิดเดิมแต่เขียนต่างออกไปแล้วไม่ถูกจับ) ยังไม่พบ
# false positive (คำตอบที่ถูกแต่ถูกจับผิด) ในชุดตัวอย่างนี้
KNOWN_GAPS = {
    # เขียนเป็นภาษาอังกฤษล้วน/ประโยคอธิบายแล้วความคล้ายต่ำกว่าเกณฑ์ขั้นต่ำ
    # (ส่วนต่างเท่าสัญญาณรบกวน) ปล่อยให้ Typhoon ตัดสิน
    "p10_bug_english",
    "p11_bug_prose",
}


def evaluate_sample(problem_id, text):
    problem = get_problem(problem_id)

    return srs.detect_unchanged_buggy_answer(
        text, problem["buggy_algorithm"], problem["model_answer"]
    )


def _make_test(sample_id, problem_id, label, text, should_be_caught):
    def test(self):
        detected, sim_buggy, sim_model = evaluate_sample(problem_id, text)

        self.assertEqual(
            detected, should_be_caught,
            f"{label}: buggy={sim_buggy:.3f} model={sim_model:.3f} "
            f"detected={detected} แต่ควรเป็น {should_be_caught}"
        )

    test.__name__ = f"test_{sample_id}"

    if sample_id in KNOWN_GAPS:
        test = unittest.expectedFailure(test)

    return test


class DetectionRobustnessTest(unittest.TestCase):
    """ตัวอย่างทั้งหมดสร้างเป็นเมธอดเทสต์ 1 ตัวอย่างต่อ 1 เทสต์"""


for _sample in SAMPLES:
    setattr(
        DetectionRobustnessTest, f"test_{_sample[0]}", _make_test(*_sample)
    )


class SampleSetSanityTest(unittest.TestCase):

    def test_each_problem_has_enough_correct_and_wrong_samples(self):
        for problem_id in ("P10", "P11", "P12"):
            correct = [s for s in SAMPLES if s[1] == problem_id and not s[4]]
            wrong = [s for s in SAMPLES if s[1] == problem_id and s[4]]

            self.assertGreaterEqual(len(correct), 4, problem_id)
            self.assertTrue(2 <= len(wrong) <= 3, problem_id)

    def test_at_least_six_near_buggy_correct_samples(self):
        near = [s for s in SAMPLES if "_near_ok_" in s[0]]

        self.assertGreaterEqual(len(near), 6)
        self.assertTrue(all(not s[4] for s in near))

    def test_no_false_positive_in_any_correct_sample(self):
        flagged = [
            s[0] for s in SAMPLES
            if not s[4] and evaluate_sample(s[1], s[3])[0]
        ]

        self.assertEqual(flagged, [])

    def test_correct_samples_differ_from_model_answer(self):
        for sample in SAMPLES:
            if not sample[4]:
                self.assertNotEqual(
                    sample[3].strip(),
                    get_problem(sample[1])["model_answer"].strip(),
                    sample[0],
                )

    def test_known_gaps_refer_to_real_samples(self):
        self.assertLessEqual(KNOWN_GAPS, {s[0] for s in SAMPLES})


def print_table():
    print(f"{'ตัวอย่าง':38} {'buggy':>6} {'model':>6}  {'ผล':10} {'ควรเป็น':8} ตรง")
    for sample_id, problem_id, label, text, should in SAMPLES:
        detected, sim_buggy, sim_model = evaluate_sample(problem_id, text)
        print(
            f"{sample_id:38} {sim_buggy:6.3f} {sim_model:6.3f}  "
            f"{'ถูกจับ' if detected else 'ไม่ถูกจับ':10} "
            f"{'ถูกจับ' if should else 'ไม่ถูกจับ':8} "
            f"{'✓' if detected == should else '✗'}"
        )


if __name__ == "__main__":
    print_table()
