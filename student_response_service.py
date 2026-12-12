# ==============================================
# student_response_service.py
# AI Learning Assistant — Adaptive Evaluation V2
#
# รองรับ:
# - Current Question driven evaluation
# - Expected Learning Evidence
# - Previous Attempt / Learning Progression
# - Conceptual Question detection
# - GOOD / PARTIAL / NEEDS_IMPROVEMENT
# ==============================================

import difflib
import json
import os
import re
from datetime import datetime


VALID_LEVELS = [
    "GOOD",
    "PARTIAL",
    "NEEDS_IMPROVEMENT"
]

VALID_ACTIONS = [
    "CONTINUE",
    "HINT",
    "EXPLAIN"
]

VALID_RESPONSE_TYPES = [
    "ALGORITHM_ANSWER",
    "CONCEPTUAL_QUESTION"
]


# ==============================================
# HELPERS
# ==============================================

def _clean_json_response(response_text):
    response_text = (response_text or "").strip()

    if response_text.startswith("```json"):
        response_text = response_text[7:]

    elif response_text.startswith("```"):
        response_text = response_text[3:]

    if response_text.endswith("```"):
        response_text = response_text[:-3]

    return response_text.strip()


def _looks_like_conceptual_question(text):
    """
    ตรวจคำตอบที่มีลักษณะเป็นคำถามเพื่อขอความเข้าใจ
    เช่น "แค่ if ไม่พอหรอ", "ทำไมต้องใช้ loop"
    ไม่ถือเป็น Algorithm Answer ที่ต้องตัด attempt
    """
    text = (text or "").strip().lower()

    if not text:
        return False

    question_patterns = [
        r"\?$",
        r"หรอ",
        r"เหรอ",
        r"ไหม",
        r"ทำไม",
        r"เพราะอะไร",
        r"ต้องใช้",
        r"จำเป็น",
        r"ไม่พอ",
        r"พอไหม",
        r"ยังไง",
        r"อย่างไร",
        r"คืออะไร",
    ]

    return any(re.search(pattern, text) for pattern in question_patterns)


# ==============================================
# NOT-AN-ALGORITHM CHECK (ขั้นรับอัลกอริทึม)
# ==============================================

# ข้อความที่ไม่มีขั้นตอนเป็นข้อ ๆ และไม่มีคำเกี่ยวกับอัลกอริทึมเลย (เช่น "555",
# "วันนี้อากาศเป็นไง") ไม่ใช่อัลกอริทึม: ตอบข้อความสั้น ไม่นับครั้งที่ตอบ ไม่เรียก
# Typhoon ไม่ใช้กฎขาดแสดงผล/จบ รายการคำตั้งใจให้กว้างไว้ก่อน เพื่อไม่กระทบ
# อัลกอริทึมจริงที่เขียนสั้นหรือไม่มีเลขข้อ (ข้อความกำกวมไปทางเดิม)
NOT_ALGORITHM_MESSAGE = (
    "ข้อความนี้ยังไม่ใช่อัลกอริทึม ลองเขียนขั้นตอนเป็นข้อ ๆ "
    "หรือพิมพ์ 'ไม่รู้' เพื่อขอคำใบ้ ถ้าอยากเริ่มใหม่พิมพ์ !cancel"
)

_ALGORITHM_THAI_WORDS = (
    "รับค่า", "รับข้อมูล", "รับจำนวน", "ป้อน", "อ่านค่า", "กำหนด", "คำนวณ",
    "แสดง", "เริ่ม", "จบ", "สิ้นสุด", "ถ้า", "มิฉะนั้น", "ทำซ้ำ", "วนซ้ำ",
    "ขณะ", "บวก", "ลบ", "คูณ", "หาร", "เก็บค่า", "ตรวจสอบ", "เปรียบเทียบ",
)
_ALGORITHM_LATIN_WORDS = re.compile(
    r"\b(?:start|end|input|output|print|read|display|if|else|while|stop)\b"
)
_ALGORITHM_SYMBOLS = ("=", "←", "×", "÷")
# เลขข้อ "1." / "2)" ที่ตามด้วยตัวอักษร (ไม่ใช่ทศนิยมอย่าง 3.14) หรือเครื่องหมายหัวข้อ
_STEP_MARKER = re.compile(r"(?:^|\s)(?:\d{1,2}\s*[.)](?!\d)\s*\S|[-•*]\s+\S)")


def looks_like_algorithm_answer(text):
    """ข้อความดูเป็นอัลกอริทึมหรือไม่: มีขั้นตอนเป็นข้อ ๆ (อย่างน้อย 2 ข้อ) หรือมีคำ
    เกี่ยวกับรับค่า/คำนวณ/แสดงผล/เริ่ม/จบ/เงื่อนไข/วนซ้ำ ฯลฯ อย่างน้อยหนึ่งคำ"""
    text = (text or "").strip().lower()

    if not text:
        return False

    if len(_STEP_MARKER.findall(text)) >= 2:
        return True

    if any(word in text for word in _ALGORITHM_THAI_WORDS):
        return True

    if _ALGORITHM_LATIN_WORDS.search(text):
        return True

    return any(symbol in text for symbol in _ALGORITHM_SYMBOLS)


def is_non_algorithm_text(text):
    """True = ไม่ใช่อัลกอริทึมเลย (ตอบ NOT_ALGORITHM_MESSAGE) คำถามเชิงแนวคิด
    (เช่น "ทำไมต้องใช้ loop") ไม่นับ เพราะมีทางเดิมตอบอยู่แล้ว"""
    return not looks_like_algorithm_answer(text) and not (
        _looks_like_conceptual_question(text)
    )


# ==============================================
# RULE-BASED REQUIRED COMPONENT CHECK
# ==============================================

REQUIRED_KEYWORDS = {
    "จบ": ["จบ", "สิ้นสุด", "end", "End", "stop", "Stop"],
    "output": [
        "แสดง", "print", "output", "แสดงผล", "แสดงค่า", "แสดงผลลัพธ์"
    ],
}

MISSING_COMPONENT_NAMES = {
    "จบ": "จบ",
    "output": "แสดงผล",
}

# ตัวอย่างที่แนะนำให้เด็กเพิ่ม (ขาดข้อเดียว)
MISSING_COMPONENT_HINTS = {
    "จบ": "'จบ' เป็นขั้นสุดท้าย",
    "output": "เช่น 'แสดง [ผลลัพธ์]'",
}

# ลำดับแสดงเมื่อขาดทั้งสองข้อ: แสดงผลก่อน แล้วค่อยจบ
MISSING_COMPONENT_DISPLAY_ORDER = ["output", "จบ"]

THRESHOLD_RULE = (
    '"ตั้งแต่ N" หมายถึง >= N (รวมค่า N ด้วย) ไม่ใช่ > N '
    'ห้ามอธิบายว่า "มากกว่า N" หรือ "เกิน N" '
    '(ใช้ได้เฉพาะ "ตั้งแต่ N ขึ้นไป" หรือ "มากกว่าหรือเท่ากับ N")'
)


_LEVEL_ICON_FOR_PROMPT = {
    "GOOD": "🟢", "PARTIAL": "🟡", "NEEDS_IMPROVEMENT": "🔴",
}


def build_monitoring_context_note(situation, algorithm=None, level=None):
    """
    ข้อมูลต่อท้าย prompt ฟีดแบ็ก Monitoring: ข้อความโจทย์ อัลกอริทึมล่าสุดของ
    ผู้เรียนกับผลประเมิน (ถ้ามี) และกฎ "ตั้งแต่ N"
    ไม่ส่ง model_answer / Edge case เพราะนักเรียนยังต้องส่งอัลกอริทึมอีกครั้ง
    คืน "" ถ้าไม่มีข้อความโจทย์
    """
    if not (situation or "").strip():
        return ""

    parts = ["", "ข้อความโจทย์:", situation.strip(), ""]

    if (algorithm or "").strip():
        parts += [
            "อัลกอริทึมล่าสุดที่ผู้เรียนส่ง:",
            algorithm.strip(),
            "",
        ]
        icon = _LEVEL_ICON_FOR_PROMPT.get(level)

        if icon:
            parts += [
                f"ผลประเมินอัลกอริทึมนี้: {icon} "
                "(🟢 ถูกต้อง, 🟡 ถูกบางส่วน, 🔴 ควรทบทวน) "
                "ห้ามพูดถึงผลประเมินนี้ในฟีดแบ็ก",
                "",
            ]

    parts += [f"กฎ: {THRESHOLD_RULE}", ""]

    return "\n" + "\n".join(parts)


# คำที่บอกค่าขอบ/กรณีพอดีในฟีดแบ็ก Monitoring (ข้อความโจทย์ที่ส่งให้ AI มีค่าขอบอยู่
# แม้ไม่ส่งเฉลย การสั่งใน prompt อย่างเดียวจึงกันไม่ได้)
_MONITORING_BOUNDARY_PATTERN = re.compile(
    r">=|<=|≥|≤|[<>]|พอดี|ค่าขอบ|กรณีขอบ|ขอบเขต|edge|ตั้งแต่|ขึ้นไป|ลงไป"
    r"|มากกว่า|น้อยกว่า|สูงกว่า|ต่ำกว่า|เกิน|ไม่ถึง|ไม่ครบ\s*[0-9๐-๙]|เท่ากับ|อย่างน้อย",
    re.IGNORECASE,
)
MONITORING_NEUTRAL_SENTENCE = "ลองเทียบสิ่งที่คุณตรวจสอบกับข้อความโจทย์อีกครั้ง"
_THAI_DIGITS = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")


def sanitize_monitoring_feedback(text, situation):
    """ตัดประโยค (บรรทัด) ของฟีดแบ็ก Monitoring ที่เอ่ยตัวเลขจากข้อความโจทย์ หรือ
    คำบอกค่าขอบ/กรณีพอดี ถ้าไม่เหลือเลยใช้ MONITORING_NEUTRAL_SENTENCE
    คืน (ข้อความที่แสดง, มีการตัดหรือไม่)"""
    numbers = set(re.findall(r"\d+", (situation or "").translate(_THAI_DIGITS)))
    kept = []
    removed = False

    for sentence in _SENTENCE_SPLIT_PATTERN.split(text or ""):
        if not sentence.strip():
            continue

        found = set(re.findall(r"\d+", sentence.translate(_THAI_DIGITS)))

        if found & numbers or _MONITORING_BOUNDARY_PATTERN.search(sentence):
            removed = True
        else:
            kept.append(sentence.strip())

    return "\n".join(kept) or MONITORING_NEUTRAL_SENTENCE, removed


def log_monitoring_feedback_filtered(raw_text, shown_text, student_answer):
    _append_debug_eval_log({
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "event": "monitoring_feedback_filtered",
        "student_answer": student_answer,
        "raw_feedback": raw_text,
        "shown_feedback": shown_text,
    })


def log_evaluation_feedback_filtered(raw_text, shown_text, student_answer):
    _append_debug_eval_log({
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "event": "evaluation_feedback_filtered",
        "student_answer": student_answer,
        "raw_feedback": raw_text,
        "shown_feedback": shown_text,
    })


def build_problem_context_note(situation, edge_case=None):
    """
    ข้อมูลโจทย์ต่อท้าย prompt ประเมินอัลกอริทึม (เฉลยอยู่ในหัวข้อ MODEL ANSWER
    ของ prompt อยู่แล้ว) คืน "" ถ้าไม่มีข้อความโจทย์
    """
    if not (situation or "").strip():
        return ""

    parts = [
        "",
        "==================================================",
        "ข้อมูลโจทย์สำหรับใช้ตรวจ",
        "==================================================",
        "ข้อความโจทย์:",
        situation.strip(),
        "",
        f"Edge case (กรณีค่าขอบ): {(edge_case or '').strip() or 'ไม่ได้ระบุ'}",
    ]

    parts += [
        "",
        "กฎ:",
        f"- {THRESHOLD_RULE}",
        "- ยึดตัวเลขและเงื่อนไขตามข้อความโจทย์เท่านั้น ห้ามแต่งหรือเปลี่ยนเอง",
        "- ใช้ข้อมูลส่วนนี้เพื่อตรวจคำตอบเท่านั้น ห้ามคัดลอกหรือบอกเฉลย "
        "เงื่อนไข ตัวเลข หรือขั้นตอนที่ผู้เรียนยังขาดให้ผู้เรียน",
        "",
    ]

    return "\n" + "\n".join(parts)


BYPASS_PROMPT_NOTE = """

หมายเหตุ: อัลกอริทึมนี้ขาดขั้นบังคับบางอย่าง
ให้ประเมิน Process และ Logic เท่านั้น
ผลต้องเป็น PARTIAL เสมอ ไม่ใช่ GOOD
"""


def build_missing_components_feedback(missing):
    """
    สร้างข้อความบอกเด็กว่าขาดขั้นบังคับอะไร (missing = รายชื่อ component
    ที่ขาด เช่น ["จบ"], ["output"], ["จบ", "output"])
    """
    if len(missing) == 1:
        name = missing[0]
        return (
            f"อัลกอริทึมยังขาดขั้น{MISSING_COMPONENT_NAMES[name]}\n"
            f"ลองเพิ่ม {MISSING_COMPONENT_HINTS[name]} ก่อนส่งมาใหม่"
        )

    lines = ["อัลกอริทึมยังขาด 2 ขั้นตอนสำคัญ"]

    for name in MISSING_COMPONENT_DISPLAY_ORDER:
        if name in missing:
            lines.append(
                f"• ขาดขั้น{MISSING_COMPONENT_NAMES[name]} — "
                f"ลองเพิ่ม {MISSING_COMPONENT_HINTS[name]}"
            )

    return "\n".join(lines)


def _contains_keyword(text, keyword):
    """
    คำภาษาอังกฤษต้องเป็นคำเดี่ยว ๆ (ไม่ใช่ส่วนหนึ่งของคำอื่น เช่น "send",
    "append" ไม่ถือว่ามี "end") และไม่สนตัวพิมพ์เล็ก/ใหญ่ ส่วนคำไทยเช็คแบบ
    substring เพราะภาษาไทยไม่มีช่องว่างคั่นระหว่างคำ
    """
    if keyword.isascii():
        pattern = rf"(?<![A-Za-z]){re.escape(keyword)}(?![A-Za-z])"
        return re.search(pattern, text, flags=re.IGNORECASE) is not None

    return keyword in text


# "พิมพ์" นับเป็นขั้นแสดงผลเฉพาะเมื่อขึ้นต้นขั้น (เช่น "4. พิมพ์ a b c") ไม่นับเมื่อ
# เป็นส่วนของชื่ออย่าง "จำนวนหน้าที่พิมพ์"
_PRINT_STEP_PATTERN = re.compile(
    r"(?:^|\n)\s*(?:\d+(?:\.\d+)*\s*[.)]?\s*)?(?:ให้\s*)?พิมพ์"
    r"|(?:^|\s)\d+(?:\.\d+)*\s*[.)]\s*(?:ให้\s*)?พิมพ์"
)


def find_missing_required_components(student_answer):
    """คืนรายชื่อ component ที่ขาด (จบ / output) เรียงตามลำดับ [] ถ้าครบ"""
    text = student_answer or ""
    missing = []

    for component, keywords in REQUIRED_KEYWORDS.items():
        present = any(_contains_keyword(text, kw) for kw in keywords)

        if not present and component == "output":
            present = bool(_PRINT_STEP_PATTERN.search(text))

        if not present:
            missing.append(component)

    return missing


def check_required_components(student_answer):
    """
    Rule-based check ก่อนส่งให้ Typhoon: Algorithm ต้องมีขั้น "จบ" และขั้น
    แสดงผล (output) เสมอ

    Returns
    -------
    dict หรือ None
        ถ้าขาดอย่างใดอย่างหนึ่ง คืนผลประเมิน PARTIAL ทันทีพร้อม feedback
        ที่ระบุว่าขาดอะไร (ไม่ต้องส่งให้ Typhoon) ถ้าครบทั้งสอง คืน None
        เพื่อให้ไปประเมิน Process ต่อตามปกติ

        ผลที่ถูกตีกลับนี้ "ไม่นับ attempt" (counts_attempt=False) เพราะ
        เด็กยังไม่ได้ถูกประเมิน Logic จริง ๆ แค่แจ้งให้เพิ่มขั้นที่ขาดก่อน
        main.py ต้องไม่เพิ่ม attempt / ไม่ให้ hint / ไม่ใส่ attempt_history
    """
    missing = find_missing_required_components(student_answer)

    if not missing:
        return None

    return {
        "success": True,
        "response_type": "ALGORITHM_ANSWER",
        "understanding_level": "PARTIAL",
        "feedback": build_missing_components_feedback(missing),
        "strength": "",
        "improvement": "",
        "progress": "",
        "next_action": "HINT",
        "missing_components": missing,
        "rule_based": True,
        "counts_attempt": False,
    }


# ==============================================
# DEBUG PROBLEM CHECK (โจทย์ที่มี buggy_algorithm)
# ==============================================

DEBUG_MISMATCH_FEEDBACK = (
    "คุณเขียนอัลกอริทึมครบองค์ประกอบแล้ว "
    "แต่ยังมีบางกรณีที่ควรทดสอบอีกครั้ง"
)

DEBUG_MISMATCH_STRENGTH = "เขียนอัลกอริทึมได้ครบองค์ประกอบหลัก"

DEBUG_MISMATCH_IMPROVEMENT = (
    "ลองไล่อัลกอริทึมทีละขั้นด้วยค่าตัวอย่างจริง "
    "แล้วดูว่าผลลัพธ์ตรงกับที่โจทย์ต้องการทุกกรณีหรือไม่"
)


def build_debug_check_note(model_answer, bug_info):
    """
    ส่วนเพิ่มท้าย prompt สำหรับโจทย์ตรวจสอบจุดผิด (มี buggy_algorithm)

    นักเรียนส่ง "อัลกอริทึมที่แก้แล้ว" ไม่ได้ส่งคำตอบว่าจุดผิดคืออะไร
    จึงให้ Typhoon เทียบตรรกะกับ Model Answer + ข้อมูลจุดผิด แล้วรายงาน
    matches_model_answer กลับมา (ใช้โดย apply_debug_check_guard)
    """
    bug_info = bug_info or {}
    model_answer_text = (model_answer or "").strip() or "-"

    return f"""

==================================================
โจทย์ตรวจสอบจุดผิด (DEBUG PROBLEM) — กฎเพิ่มเติม ใช้แทนกฎที่ขัดกันด้านบน
==================================================

โจทย์นี้ให้อัลกอริทึมที่มีจุดผิดแก่นักเรียน นักเรียนวิเคราะห์จุดผิดบนใบงานแล้ว
ส่ง "อัลกอริทึมที่แก้ไขแล้ว" มาให้ตรวจสอบและยืนยัน คำตอบด้านบนจึงเป็น
อัลกอริทึมที่แก้แล้ว ไม่ใช่คำอธิบายจุดผิด

ข้อมูลอ้างอิงสำหรับระบบเท่านั้น (ห้ามเปิดเผยตรง ๆ ให้ผู้เรียน):

MODEL ANSWER (อัลกอริทึมที่ถูกต้อง):
{model_answer_text}

BUG TYPE (ประเภทข้อผิดพลาดเดิม): {bug_info.get("bug_type") or "-"}
BUG LOCATION (ตำแหน่งที่ผิดเดิม): {bug_info.get("bug_location") or "-"}

วิธีตรวจ:
- เทียบ "ตรรกะ" ของคำตอบนักเรียนกับ MODEL ANSWER ว่าเทียบเท่ากันหรือไม่
  โดยดูจากความหมายและผลลัพธ์ของการทำงานจริงในทุกกรณีที่เป็นไปได้
- ไม่ถือว่าต่างกันถ้าต่างแค่คำว่า "จบ"/"สิ้นสุด" ชื่อตัวแปร หรือการเยื้อง
- ขั้นตอนที่ไม่ขึ้นต่อกัน (เช่น การกำหนดค่าคงที่กับการรับค่า input) สลับ
  ลำดับกันได้และถือว่าเทียบเท่า ส่วนขั้นตอนที่ขึ้นต่อกัน (ต้องมีค่าก่อน
  จึงนำไปคำนวณหรือตรวจสอบได้) สลับลำดับกันไม่ได้
- ถ้าคำตอบยังมีจุดผิดเดิม (ตรงกับ BUG TYPE/BUG LOCATION) หรือตรรกะไม่
  เทียบเท่า MODEL ANSWER ให้ถือว่า "ไม่เทียบเท่า"

ถ้า "ไม่เทียบเท่า":
- ห้ามใช้คำว่า "ถูกต้อง" และห้ามชมว่าตรรกะ/เงื่อนไข/ลำดับ/การวนซ้ำถูกต้อง
- ห้ามเฉลยตำแหน่งที่ผิด ประเภทข้อผิดพลาด หรือคำตอบตรง ๆ และห้ามระบุ
  ตัวเลขหรือเลขขั้นตอนที่เกี่ยวกับจุดผิด
- ให้ feedback ว่าครบองค์ประกอบแล้ว แต่ยังมีบางกรณีที่ควรทดสอบ ส่วนช่อง
  "improvement" ให้เว้นว่าง "" (ระบบจะใส่คำใบ้เชิงวิธีตรวจให้เอง)
- ห้ามชี้นำว่าจุดผิดเป็นชนิดใดชนิดหนึ่ง (เช่น เงื่อนไข ลำดับ หรือลูป)
- understanding_level ต้องไม่เป็น GOOD (ให้เป็น PARTIAL, next_action = HINT)
  กฎ "ห้ามหาเหตุผลอื่นมาลดระดับ" ด้านบนไม่ใช้กับกรณีนี้

ถ้า "เทียบเท่า": ประเมินตามเกณฑ์ปกติด้านบนทุกประการ แต่ช่อง "improvement"
ให้เว้นว่าง "" และห้ามระบุตัวเลขค่าทดสอบหรือเลขขั้นตอนในทุกช่อง

ไม่ต้องให้นักเรียนระบุจุดผิดหรือประเภทข้อผิดพลาด และห้ามเพิ่มคำถามหรือ
ขั้นตอนใหม่ ประเมินเฉพาะอัลกอริทึมที่ส่งมา

ให้เพิ่มฟิลด์ "matches_model_answer" ใน JSON เดียวกับด้านบน
(true = เทียบเท่า MODEL ANSWER, false = ไม่เทียบเท่า) ยังคงตอบ JSON เท่านั้น
"""


DEBUG_NEUTRAL_SENTENCE = "ยังมีบางกรณีที่ควรทดสอบอีกครั้ง"

# รูปแบบข้อความที่ชี้จุดผิด: เลขขั้นตอน/บรรทัด/ข้อ, เครื่องหมายเปรียบเทียบ,
# "ถ้า <ตัวแปร> = <ตัวเลข>"
_DEBUG_LEAK_PATTERN = re.compile(
    r"(?:ขั้นตอน|ขั้น|บรรทัด|ข้อ)(?:ที่)?\s*\d+"
    r"|<=|>=|≤|≥|<|>"
    r"|ถ้า\s*\S+\s*={1,2}\s*-?\d+"
)

_SENTENCE_SPLIT_PATTERN = re.compile(r"(?<=[.!?…])\s+|\n+")


def _neutralize_leaking_sentences(text):
    """แทนประโยคที่ชี้จุดผิดด้วย DEBUG_NEUTRAL_SENTENCE (ประโยคติดกันรวมเป็นหนึ่ง)"""
    if not text:
        return text

    sentences = [
        sentence for sentence in _SENTENCE_SPLIT_PATTERN.split(text)
        if sentence.strip()
    ]
    cleaned = []

    for sentence in sentences:
        if _DEBUG_LEAK_PATTERN.search(sentence):
            sentence = DEBUG_NEUTRAL_SENTENCE

            if cleaned and cleaned[-1] == sentence:
                continue

        cleaned.append(sentence)

    return " ".join(cleaned)


# เกณฑ์ตรวจด้วยโค้ดว่า "ยังเป็นฉบับผิดเดิม" (ปรับได้ที่นี่ที่เดียว):
# ความคล้ายกับ buggy_algorithm ต้อง >= MIN_SIMILARITY และมากกว่าความคล้ายกับ
# model_answer อย่างน้อย MARGIN แต่ MARGIN ที่ใช้จริงไม่เกิน GAP_RATIO ของ
# "ความต่างระหว่าง buggy กับ model ของโจทย์นั้น" (1 - ความคล้ายของสองฉบับ):
# โจทย์ที่ฉบับผิดต่างจากเฉลยนิดเดียว (เช่น P10 ต่างกันตัวอักษรเดียว ความต่างสูงสุด
# เพียง ~0.02) ถ้าใช้ MARGIN คงที่ 0.03 จะไม่มีทางจับแม้คำตอบที่ลอกฉบับผิดมาตรง ๆ
DEBUG_UNCHANGED_MIN_SIMILARITY = 0.6
DEBUG_UNCHANGED_MARGIN = 0.03
DEBUG_UNCHANGED_MARGIN_GAP_RATIO = 0.5

_NORMALIZE_STRIP_PATTERN = re.compile(r"[\d\s.,;:()\[\]{}]+")

# คำเปรียบเทียบ -> เครื่องหมาย (เรียงจากคำยาวไปสั้น)
_NORMALIZE_WORD_REPLACEMENTS = [
    (re.compile(r"น้อยกว่าหรือเท่ากับ|ไม่เกิน"), "≤"),
    (re.compile(r"มากกว่าหรือเท่ากับ|ไม่ต่ำกว่า"), "≥"),
    (re.compile(r"น้อยกว่า|ต่ำกว่า"), "<"),
    (re.compile(r"มากกว่า|สูงกว่า"), ">"),
    (re.compile(r"ไม่เท่ากับ|!="), "≠"),
    (re.compile(r"แต่ถ้าไม่|\b(?:otherwise|else)\b"), "มิฉะนั้น"),
]

_IDENTIFIER_PATTERN = re.compile(r"[a-z_]+")
_ALGORITHM_KEYWORDS = {
    "if", "else", "then", "start", "end", "input", "print", "while",
    "otherwise",
}


def _identifier_code(index):
    """รหัสตัวแปรลำดับที่ index เป็นตัวอักษร (§a§, §b§, ...) เพราะขั้นตอนตัด
    เลขทีหลังจะลบรหัสที่เป็นตัวเลขทิ้ง"""
    letters = ""
    index += 1

    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(ord("a") + remainder) + letters

    return f"§{letters}§"


def _canonicalize_identifiers(text):
    """เปลี่ยนชื่อตัวแปรภาษาอังกฤษเป็นรหัสตามลำดับที่ปรากฏ (§a§, §b§, ...)
    ข้อความเดียวกันได้รหัสเดียวกัน แม้ตั้งชื่อต่างกัน"""
    mapping = {}

    def replace(match):
        word = match.group(0)

        if word in _ALGORITHM_KEYWORDS:
            return word

        if word not in mapping:
            mapping[word] = _identifier_code(len(mapping))

        return mapping[word]

    return _IDENTIFIER_PATTERN.sub(replace, text)


def normalize_algorithm_text(text):
    """
    ทำให้อัลกอริทึมเทียบกันได้โดยไม่สนรูปแบบการเขียน: ตัวพิมพ์เล็ก,
    "สิ้นสุด" เป็น "จบ", <= / >= เป็น ≤ / ≥, คำเปรียบเทียบเป็นเครื่องหมาย
    ("น้อยกว่า" เป็น <, "ไม่เกิน" เป็น ≤, "ไม่เท่ากับ"/!= เป็น ≠,
    "แต่ถ้าไม่"/else เป็น "มิฉะนั้น"), ชื่อตัวแปรภาษาอังกฤษเป็นรหัสตามลำดับ
    ที่ปรากฏ, ตัดเลขทุกตัว (เลขข้อ เลขขั้นย่อย เช่น 4.1 ทนกรณีเลขติดกับ
    บรรทัดอื่น), จุด ช่องว่าง บรรทัดว่าง การเยื้อง และเครื่องหมายคั่น
    ใช้กับ buggy_algorithm / model_answer / คำตอบเหมือนกัน
    """
    text = (text or "").lower()
    text = text.replace("สิ้นสุด", "จบ")
    text = text.replace("<=", "≤").replace(">=", "≥")

    for pattern, replacement in _NORMALIZE_WORD_REPLACEMENTS:
        text = pattern.sub(replacement, text)

    text = _canonicalize_identifiers(text)

    return _NORMALIZE_STRIP_PATTERN.sub("", text)


def _similarity(a, b):
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def detect_unchanged_buggy_answer(student_answer, buggy_algorithm, model_answer):
    """
    คำตอบยังเป็นฉบับที่ผิดเดิมหรือไม่ (ตรวจด้วยโค้ด ไม่พึ่ง Typhoon)

    Returns
    -------
    (detected, similarity_to_buggy, similarity_to_model)
    detected = True เมื่อคล้าย buggy_algorithm >= DEBUG_UNCHANGED_MIN_SIMILARITY
    และคล้ายมากกว่า model_answer อย่างน้อย margin (ดูค่าคงที่ด้านบน)
    ไม่มี buggy_algorithm -> (False, None, None)
    """
    if not (buggy_algorithm or "").strip():
        return False, None, None

    answer = normalize_algorithm_text(student_answer)
    normalized_buggy = normalize_algorithm_text(buggy_algorithm)
    normalized_model = normalize_algorithm_text(model_answer)

    similarity_buggy = _similarity(answer, normalized_buggy)
    similarity_model = _similarity(answer, normalized_model)

    required_margin = min(
        DEBUG_UNCHANGED_MARGIN,
        DEBUG_UNCHANGED_MARGIN_GAP_RATIO
        * (1 - _similarity(normalized_buggy, normalized_model))
    )

    detected = (
        similarity_buggy >= DEBUG_UNCHANGED_MIN_SIMILARITY
        and (similarity_buggy - similarity_model) >= required_margin
    )

    return detected, similarity_buggy, similarity_model


# ==============================================
# DEBUG ANSWER = อัลกอริทึม + คำอธิบาย (marker "อธิบาย:" / "เหตุผล:")
# ==============================================

# ผู้เรียนส่ง "อัลกอริทึมที่แก้แล้ว" แล้วขึ้นบรรทัดใหม่เขียน "อธิบาย: ..."
# ส่วนก่อน marker = อัลกอริทึม (เข้ากฎตรวจ/ตรวจด้วยโค้ด/Typhoon)
# ส่วนหลัง marker = คำอธิบาย (ไม่ส่งเข้าตัวประเมิน เก็บใน logs/typhoon_eval.jsonl)
_DEBUG_EXPLANATION_MARKER = re.compile(r"(?:คำ)?(?:อธิบาย|เหตุผล)\s*[:：]")


def split_debug_answer(text):
    """
    แยกคำตอบของโจทย์ตรวจสอบจุดผิดเป็น (อัลกอริทึม, คำอธิบาย, marker)
    ใช้ marker ตัวแรกที่เจอ ("อธิบาย:", "อธิบาย :", "เหตุผล:", รวมถึง "คำอธิบาย:")
    ไม่มี marker -> (ข้อความทั้งหมด, None, None) ประเมินทั้งข้อความเหมือนเดิม
    """
    text = (text or "").strip()
    match = _DEBUG_EXPLANATION_MARKER.search(text)

    if not match:
        return text, None, None

    return (
        text[:match.start()].strip(),
        text[match.end():].strip(),
        match.group(0),
    )


# ==============================================
# DEBUG MONITORING FEEDBACK FILTER
# ==============================================

# ฟีดแบ็กของ Monitoring โจทย์ตรวจสอบจุดผิด ห้ามยืนยัน/ปฏิเสธจุดที่ผู้เรียนบอก
# และห้ามระบุตำแหน่งบั๊ก/วิธีแก้ (ตัวกรองฝั่งโค้ด ไม่พึ่ง prompt อย่างเดียว)
DEBUG_MONITORING_NEUTRAL_SENTENCE = (
    "ลองไล่อัลกอริทึม (Algorithm) ทีละบรรทัดอีกครั้ง "
    "แล้วนำสิ่งที่สังเกตไปใช้ในขั้นถัดไป"
)

DEBUG_MONITORING_FEEDBACK_RULES = """

กฎเพิ่มเติมสำหรับโจทย์ตรวจสอบจุดผิด (สำคัญมาก ใช้แทนข้อ 2 และ 3 ด้านบน):
- ห้ามยืนยันหรือปฏิเสธสิ่งที่คุณบอก (ห้ามบอกว่าถูก ผิด ใช่ ไม่ใช่ หรือตรงจุดหรือไม่)
- ห้ามระบุตำแหน่งที่ผิด ประเภทข้อผิดพลาด หรือวิธีแก้ และห้ามอ้างถึงชื่อตัวแปร
  เลขบรรทัด หรือเงื่อนไขในอัลกอริทึมของโจทย์
- ให้เพียงรับทราบว่าได้อ่านสิ่งที่คุณสังเกตแล้ว และชวนให้ไล่อัลกอริทึมทีละบรรทัด
  ต่อไป
"""

# คำยืนยัน/ปฏิเสธ และคำที่ชี้ชนิดข้อผิดพลาด/วิธีแก้
_MONITORING_BLOCKED_WORDS = (
    "ถูกต้อง", "ไม่ถูก", "ถูกแล้ว", "ผิด", "ใช่", "ตรงจุด", "พบแล้ว",
    "ยังไม่พบ", "เห็นถูก",
    "ลำดับ", "เงื่อนไข", "วนซ้ำ", "ลูป", "loop", "วนรอบ", "ไม่สิ้นสุด",
    "รับค่าใหม่", "ก่อนคำนวณ", "ก่อนรับ", "สลับ", "แก้ไข", "แก้เป็น",
    "ควรเป็น", "ควรใช้", "เปลี่ยนเป็น", "เพิ่มขั้น",
)


def _monitoring_identifier_pattern(bug_info, model_answer):
    """ชื่อตัวแปรที่ปรากฏใน buggy_algorithm / model_answer ของโจทย์นั้น"""
    text = " ".join([
        (bug_info or {}).get("buggy_algorithm") or "",
        model_answer or "",
    ]).lower()

    names = {
        name for name in _IDENTIFIER_PATTERN.findall(text)
        if name not in _ALGORITHM_KEYWORDS and len(name) > 1
    }

    if not names:
        return None

    return re.compile(
        r"(?<![a-z_])(?:"
        + "|".join(sorted(map(re.escape, names), key=len, reverse=True))
        + r")(?![a-z_])"
    )


def sanitize_debug_monitoring_feedback(text, bug_info, model_answer):
    """
    กรองฟีดแบ็ก Monitoring ของโจทย์ตรวจสอบจุดผิด: ประโยคที่
    - ยืนยัน/ปฏิเสธ (ถูก/ผิด/ใช่ ฯลฯ) หรือชี้ชนิดข้อผิดพลาด/วิธีแก้
    - มีเลขขั้นตอน/บรรทัด เครื่องหมายเปรียบเทียบ "ถ้า x = 2"
    - อ้างชื่อตัวแปรของอัลกอริทึมในโจทย์ (เช่น sets, total)
    จะถูกแทนด้วย DEBUG_MONITORING_NEUTRAL_SENTENCE ประโยคที่ไม่มีปัญหาคงเดิม
    """
    text = (text or "").strip()

    if not text:
        return DEBUG_MONITORING_NEUTRAL_SENTENCE

    identifier_pattern = _monitoring_identifier_pattern(bug_info, model_answer)
    cleaned = []

    for sentence in _SENTENCE_SPLIT_PATTERN.split(text):
        if not sentence.strip():
            continue

        lowered = sentence.lower()
        leaks = (
            _DEBUG_LEAK_PATTERN.search(sentence)
            or any(word in lowered for word in _MONITORING_BLOCKED_WORDS)
            or (identifier_pattern and identifier_pattern.search(lowered))
        )

        if leaks:
            sentence = DEBUG_MONITORING_NEUTRAL_SENTENCE

            if cleaned and cleaned[-1] == sentence:
                continue

        cleaned.append(sentence.strip())

    return "\n".join(cleaned) or DEBUG_MONITORING_NEUTRAL_SENTENCE


def normalize_match_flag(value):
    """แปลง matches_model_answer เป็น bool (รับสตริง "true"/"false" ด้วย)
    คืน None ถ้าไม่มีหรืออ่านค่าไม่ได้"""
    if isinstance(value, bool):
        return value

    if isinstance(value, str):
        lowered = value.strip().lower()

        if lowered == "true":
            return True

        if lowered == "false":
            return False

    return None


def _sanitize_visible_text(text, replacement):
    """แทนประโยคที่ชี้จุดผิด และแทนทั้งข้อความถ้ามีคำว่า "ถูกต้อง"
    ข้อความที่ไม่มีปัญหาคงเดิมทุกตัวอักษร"""
    text = text or ""

    if _DEBUG_LEAK_PATTERN.search(text):
        text = _neutralize_leaking_sentences(text)

    if "ถูกต้อง" in text:
        text = replacement

    return text


def apply_debug_check_guard(result):
    """
    Guard หลังประเมินโจทย์ตรวจสอบจุดผิด

    matches_model_answer = True  -> ไม่แตะ
    matches_model_answer = False (ไม่เทียบเท่า Model Answer)
      - ห้ามระดับ GOOD
      - improvement ใช้ DEBUG_MISMATCH_IMPROVEMENT เสมอ
      - feedback/strength/progress: ประโยคที่ชี้จุดผิดถูกแทนด้วยข้อความกลาง
        และห้ามมีคำว่า "ถูกต้อง"
    ไม่มี flag (หรืออ่านค่าไม่ได้)
      - ระดับ GOOD -> ไม่แตะ
      - ระดับ PARTIAL/NEEDS_IMPROVEMENT -> กรองข้อความชี้จุดผิดและคำว่า
        "ถูกต้อง" เหมือนกรณีข้างบน (แต่ไม่เปลี่ยนระดับ และไม่บังคับ improvement
        ถ้า improvement ไม่มีปัญหา)
    """
    flag = normalize_match_flag(result.get("matches_model_answer"))
    level = result.get("understanding_level")

    if flag is True:
        return result

    if flag is None and level not in ("PARTIAL", "NEEDS_IMPROVEMENT"):
        return result

    mismatch = flag is False

    if mismatch:
        result["debug_mismatch"] = True

        if level == "GOOD":
            result["understanding_level"] = "PARTIAL"
            result["next_action"] = "HINT"

    safe_text = {
        "feedback": DEBUG_MISMATCH_FEEDBACK,
        "strength": DEBUG_MISMATCH_STRENGTH,
        "progress": "",
    }

    for field, replacement in safe_text.items():
        result[field] = _sanitize_visible_text(
            result.get(field), replacement
        )

    improvement = result.get("improvement") or ""

    if (
        mismatch
        or _DEBUG_LEAK_PATTERN.search(improvement)
        or "ถูกต้อง" in improvement
    ):
        # คำใบ้เชิงวิธีตรวจเป็นข้อความกลางเสมอ ไม่ใช้ข้อความ Typhoon
        result["improvement"] = DEBUG_MISMATCH_IMPROVEMENT

    return result


# ==============================================
# DEBUG: ห้ามชมความถูกต้องในการ์ดผลประเมินที่ไม่ใช่ระดับ GOOD
# ==============================================

DEBUG_PRAISE_NEUTRAL_FEEDBACK = (
    "คุณเขียนอัลกอริทึมได้ครบองค์ประกอบ "
    "ลองเทียบผลลัพธ์กับสิ่งที่โจทย์ต้องการอีกครั้ง"
)

# ประโยคที่ชมว่าอัลกอริทึม "ถูกต้อง/ตรงเป้าหมาย/เข้าใจแกนหลักได้ดี/ตรรกะดี/
# ใช้เงื่อนไขเหมาะสม" (ชมโครงสร้าง เช่น "มีขั้นตอนเริ่มต้นและรับค่า" ยังได้)
_DEBUG_PRAISE_PATTERN = re.compile(
    r"ถูกต้อง|ถูกแล้ว|ตรง(?:กับ|ตาม)(?:เป้าหมาย|โจทย์|ที่โจทย์)|สอดคล้อง"
    r"|เข้าใจ.{0,40}?(?:ได้ดี|อย่างดี|ดีมาก)|แกนหลัก|ตรรกะ|แก้ปัญหา"
    r"|ตอบโจทย์|สมเหตุสมผล|สมบูรณ์"
    # ชมความเหมาะสม และชม "เงื่อนไข/ลูป/การคำนวณ" ว่าดี/เหมาะ/ถูก
    r"|เหมาะสม|เหมาะกับ"
    r"|(?:เงื่อนไข|ลูป|วนซ้ำ|คำนวณ|if\s*-?\s*else).{0,30}?(?:ดี|เหมาะ|ถูก)"
)


def _replace_praising_sentences(text, replacement):
    """แทนประโยคที่ชมความถูกต้องด้วย replacement (ประโยคติดกันรวมเป็นหนึ่ง)
    ข้อความที่ไม่มีประโยคชมคงเดิมทุกตัวอักษร"""
    text = text or ""

    if not _DEBUG_PRAISE_PATTERN.search(text):
        return text

    cleaned = []

    for sentence in _SENTENCE_SPLIT_PATTERN.split(text):
        if not sentence.strip():
            continue

        if _DEBUG_PRAISE_PATTERN.search(sentence):
            sentence = replacement

            if not sentence or (cleaned and cleaned[-1] == sentence):
                continue

        cleaned.append(sentence.strip())

    return "\n".join(cleaned) or replacement


def apply_debug_praise_filter(
    result,
    feedback_replacement=DEBUG_PRAISE_NEUTRAL_FEEDBACK,
    strength_replacement=DEBUG_MISMATCH_STRENGTH
):
    """
    การ์ดผลประเมินระดับ PARTIAL/NEEDS_IMPROVEMENT (🟡/🔴) ของโจทย์ตรวจสอบจุดผิด:
    - Feedback: ประโยคที่ชมว่าอัลกอริทึมถูกต้อง/ตรงเป้าหมาย/เข้าใจแกนหลักได้ดี
      ถูกแทนด้วย DEBUG_PRAISE_NEUTRAL_FEEDBACK
    - สิ่งที่ทำได้ดี: ชมได้เฉพาะโครงสร้าง ประโยคที่ชมความถูกต้องของตรรกะถูกแทน
      ด้วย DEBUG_MISMATCH_STRENGTH
    ระดับ GOOD (🟢) ไม่แตะ
    """
    if result.get("understanding_level") not in (
        "PARTIAL", "NEEDS_IMPROVEMENT"
    ):
        return result

    result["feedback"] = _replace_praising_sentences(
        result.get("feedback"), feedback_replacement
    )
    result["strength"] = _replace_praising_sentences(
        result.get("strength"), strength_replacement
    )

    return result


# ==============================================
# NUMERIC CONDITION CHECK (โจทย์ปกติที่เฉลยมีเงื่อนไขตัวเลขเดียว)
# ==============================================

# โจทย์ที่ปิดตัวตรวจขอบเงื่อนไข (เพราะพบคำตอบที่ถูกถูกจับผิด) ใส่รหัสโจทย์ที่นี่
NUMERIC_CHECK_DISABLED_PROBLEMS = frozenset()

NUMERIC_EDGE_IMPROVEMENT = (
    "ลองไล่ค่าที่ติดกับตัวเลขในเงื่อนไข "
    "แล้วดูว่าผลตรงกับที่โจทย์ต้องการหรือไม่"
)

# ฟีดแบ็กกลางของ 🟡/🔴 โจทย์ปกติ (ไม่อ้างว่า "ครบองค์ประกอบ" เพราะระดับนี้อาจ
# เกิดจากองค์ประกอบไม่ครบ)
NORMAL_PRAISE_NEUTRAL_FEEDBACK = (
    "ลองเทียบอัลกอริทึมของคุณกับสิ่งที่โจทย์ต้องการอีกครั้ง"
)

# รูปเงื่อนไข "ถ้า <ตัวแปร> <op> <ตัวเลข>" (op เป็นสัญลักษณ์หรือคำไทย)
_NUMERIC_SUFFIX_GE = re.compile(
    r"(-?\d+)\s*(?:[^\d\s≤≥<>]{0,12}\s*)?(?:ขึ้นไป|หรือมากกว่า)"
)
_NUMERIC_SUFFIX_LE = re.compile(
    r"(-?\d+)\s*(?:[^\d\s≤≥<>]{0,12}\s*)?(?:ลงมา|หรือน้อยกว่า)"
)
_NUMERIC_WORD_REPLACEMENTS = [
    (re.compile(r"น้อยกว่าหรือเท่ากับ|ไม่เกิน|ไม่มากกว่า|ไม่สูงกว่า"), " ≤ "),
    (re.compile(r"มากกว่าหรือเท่ากับ|ไม่น้อยกว่า|ไม่ต่ำกว่า|ตั้งแต่"), " ≥ "),
    (re.compile(r"น้อยกว่า|ต่ำกว่า"), " < "),
    (re.compile(r"มากกว่า|เกินกว่า|เกิน|สูงกว่า"), " > "),
]
_NUMERIC_COMPARISON = re.compile(r"(≤|≥|<|>)\s*(-?\d+)")


# ตัวบอกว่าเริ่มทางเลือกฝั่งตรงข้าม (else) ไม่นับเป็นเงื่อนไขที่สอง เรียงจากคำยาว
# ไปสั้น ("ถ้าไม่ใช่" ต้องมาก่อน "ถ้าไม่")
_ELSE_MARKER = re.compile(
    r"แต่ถ้าไม่ใช่|ถ้าไม่ใช่|แต่ถ้าไม่|ถ้าไม่|ไม่เช่นนั้น|มิฉะนั้น"
    r"|otherwise|\belse\b"
)


def extract_single_numeric_condition(text):
    """
    ดึงเงื่อนไข "ถ้า <ตัวแปร> <op> <ตัวเลข>" จากอัลกอริทึม คืน (op, number)
    เมื่อดึงได้ "ชัดเจนเพียงเงื่อนไขเดียว" เท่านั้น (op เป็น ≤ ≥ < >)

    ตัวบอกทางเลือกฝั่งตรงข้าม (ถ้าไม่ใช่ / ถ้าไม่ / แต่ถ้าไม่ / มิฉะนั้น / ไม่เช่นนั้น /
    otherwise / else) ถูกตัดออกก่อนนับ ไม่นับเป็นเงื่อนไขที่สอง ส่วน "ถ้า" ที่เหลือ
    ถ้ามีมากกว่า 1 (เงื่อนไขจริง 2 ข้อขึ้นไป) หรือไม่เจอ op+เลข -> None
    ให้ปล่อยให้ Typhoon ตัดสิน
    """
    text = (text or "").lower()
    # เปลี่ยนตัวบอก else เป็นบรรทัดคั่น (ตัวเงื่อนไขจะถูกตัดที่บรรทัดนี้ด้วย)
    text = _ELSE_MARKER.sub("\n§\n", text)
    positions = [m.start() for m in re.finditer("ถ้า", text)]

    if len(positions) != 1:
        return None

    clause = text[positions[0] + len("ถ้า"):]
    clause = clause.split("\n")[0][:80]

    clause = clause.replace("<=", "≤").replace(">=", "≥")
    clause = _NUMERIC_SUFFIX_GE.sub(r" ≥ \1", clause)
    clause = _NUMERIC_SUFFIX_LE.sub(r" ≤ \1", clause)

    for pattern, symbol in _NUMERIC_WORD_REPLACEMENTS:
        clause = pattern.sub(symbol, clause)

    found = {
        (op, int(number))
        for op, number in _NUMERIC_COMPARISON.findall(clause)
    }

    return found.pop() if len(found) == 1 else None


def _numeric_condition_holds(op, number, value):
    return {
        ">": value > number, "≥": value >= number,
        "<": value < number, "≤": value <= number,
    }[op]


def numeric_condition_relation(student, model):
    """
    เทียบเงื่อนไขตัวเลข 2 อัน เป็นจำนวนเต็มที่ n-1, n, n+1 ของทั้งสองตัวเลข
    คืน "equivalent" (เหมือนกันทุกจุด) / "negated" (ตรงข้ามกันทุกจุด เช่น
    ผู้เรียนสลับกิ่ง) / "different" (ต่างกันบางจุด = ผิดที่ขอบ)
    """
    (student_op, student_number), (model_op, model_number) = student, model
    points = sorted({
        n + delta
        for n in (student_number, model_number) for delta in (-1, 0, 1)
    })
    pairs = [
        (
            _numeric_condition_holds(student_op, student_number, x),
            _numeric_condition_holds(model_op, model_number, x),
        )
        for x in points
    ]

    if all(a == b for a, b in pairs):
        return "equivalent"

    if all(a != b for a, b in pairs):
        return "negated"

    return "different"


# ประโยคที่พูดถึงค่าขอบ/ความหมายของตัวดำเนินการ (ใช้กรองหลังยืนยันค่าขอบแล้ว)
_BOUNDARY_TALK_PATTERN = re.compile(
    r"≥|≤|>=|<=|>|<|มากกว่า|น้อยกว่า|เท่ากับ|ตั้งแต่\s*\d|ขึ้นไป|ลงมา"
    r"|เกิน\s*\d|ไม่เกิน|ค่าขอบ|กรณีขอบ|ตรงขอบ|ติดกับตัวเลข|ตัวเลขในเงื่อนไข"
)


def numeric_condition_status(student_answer, numeric_condition):
    """เทียบเงื่อนไขตัวเลขของคำตอบกับเฉลย: "equivalent" / "negated" / "different"
    คืน None เมื่อปิดตัวตรวจ หรือดึงเงื่อนไขของคำตอบได้ไม่ชัด"""
    if not numeric_condition or not numeric_condition.get("check", True):
        return None

    student = extract_single_numeric_condition(student_answer)

    if not student:
        return None

    return numeric_condition_relation(
        student, (numeric_condition["op"], numeric_condition["number"])
    )


def apply_numeric_condition_guard(result, student_answer, numeric_condition):
    """
    โจทย์ปกติที่เฉลยมีเงื่อนไขตัวเลขเดียว (numeric_condition = {"op", "number",
    "check"}):
    1) ถ้า check เปิด และดึงเงื่อนไขของคำตอบได้ชัด และต่างจากเฉลยที่ขอบ
       (เช่น "> 5" กับเฉลย "≥ 5") -> GOOD ลดเป็น PARTIAL ฟีดแบ็ก/จุดแข็งเป็นข้อความ
       กลาง improvement เป็นคำใบ้เชิงวิธีตรวจ (ไม่ระบุตัวเลขขอบหรือรูปเงื่อนไข)
       ไม่ชัด/สลับกิ่ง (ตรงข้ามกันทุกจุด) -> ไม่แตะ ให้ Typhoon ตัดสิน
    2) ระดับ 🟡/🔴: ตัดประโยคที่ชมความถูกต้องของอัลกอริทึม/เงื่อนไข
    (กรณียืนยันค่าขอบถูก "equivalent" จัดการโดยกลไก verified facts)
    ระดับ 🟢 ที่ไม่ผิดขอบ ไม่แตะ
    """
    relation = numeric_condition_status(student_answer, numeric_condition)

    if relation == "different":
        result["numeric_edge_mismatch"] = True

        if result.get("understanding_level") == "GOOD":
            result["understanding_level"] = "PARTIAL"
            result["next_action"] = "HINT"
            result["feedback"] = DEBUG_MISMATCH_FEEDBACK
            result["strength"] = DEBUG_MISMATCH_STRENGTH

        result["improvement"] = NUMERIC_EDGE_IMPROVEMENT


    apply_debug_praise_filter(
        result,
        feedback_replacement=NORMAL_PRAISE_NEUTRAL_FEEDBACK,
        strength_replacement=""
    )

    return result


# ==============================================
# OUTPUT STEP CHECK (โจทย์ปกติ: ตรวจขั้น Output ด้วยโค้ด)
# ==============================================

# ขั้นที่ขึ้นต้นด้วยคำว่าแสดง/แสดงผล/แสดงค่า/พิมพ์ ที่ระบุตัวแปรผลลัพธ์ครบทุกตัวที่
# คำนวณไว้ ถือว่า Output ผ่าน ไม่ต้องให้ชื่อตรงกับถ้อยคำในโจทย์ (ใช้ในกลไก verified
# facts ด้านล่าง)

_STEP_SPLIT = re.compile(r"\n|(?:(?<=\s)|^)\d+(?:\.\d+)*\s*[.)]\s*(?!\d)")
_DISPLAY_STEP = re.compile(
    r"^(?:ให้\s*)?(?:แสดงผลลัพธ์|แสดงผล|แสดงค่า|แสดง|พิมพ์|print|output|display)"
    r"(?![A-Za-z])",
    re.IGNORECASE,
)
_COMPARISON_OPERATORS = re.compile(r"<=|>=|!=|==|≤|≥|≠")
_ARITHMETIC = re.compile(r"[×*+\-/÷]|(?:^|\s)x(?:\s|$)|คูณ|บวก|ลบ|หาร")


def _output_steps_and_computed(text):
    """คืน (ข้อความของขั้นแสดงผลทุกขั้น, ชื่อตัวแปรที่ถูกคำนวณ)

    ขั้นแสดงผล = ขั้นที่ขึ้นต้นด้วยคำแสดง/พิมพ์ (หลังเลขข้อ) ส่วนตัวแปรที่คำนวณ =
    ด้านซ้ายของ "=" ที่ด้านขวามีเครื่องหมายคำนวณ (× + - / ÷ x) และมีตัวอักษร
    (ค่าคงที่อย่าง "x = 0" หรือ "n = -1" ไม่นับ)"""
    display_texts = []
    computed = []

    for segment in _STEP_SPLIT.split(text or ""):
        segment = segment.strip().lstrip("-•*").strip()

        if not segment:
            continue

        verb = _DISPLAY_STEP.match(segment)

        if verb:
            display_texts.append(segment[verb.end():])

        cleaned = _COMPARISON_OPERATORS.sub(" ", segment)

        for clause in re.split(r"[,;]", cleaned):
            if "=" not in clause and "←" not in clause:
                continue

            left, right = re.split(r"=|←", clause, maxsplit=1)
            tokens = left.split()

            if not tokens:
                continue

            name = tokens[-1].strip("()[]{}:'\"")

            if (
                name
                and _ARITHMETIC.search(right)
                and re.search(r"[A-Za-z_ก-๙]", right)
                and name not in computed
            ):
                computed.append(name)

    return display_texts, computed


def _output_mentions(display_text, name):
    if name.isascii():
        return bool(re.search(
            rf"(?<![a-z0-9_]){re.escape(name.lower())}(?![a-z0-9_])",
            display_text.lower()
        ))

    return name in display_text


def output_step_status(student_answer, expected_output=None):
    """True เมื่อมีขั้นแสดงผลที่ระบุตัวแปรผลลัพธ์ "ครบทุกตัวที่คำนวณไว้" และจำนวน
    ตัวแปรที่คำนวณ/แสดง ไม่น้อยกว่าจำนวนรายการใน Output ของโจทย์ (กันกรณีคำนวณ
    ไม่ครบแต่แสดงครบเท่าที่คำนวณ) ไม่ชัด/ไม่ครบ -> False ให้ Typhoon ตัดสินเอง"""
    display_texts, computed = _output_steps_and_computed(student_answer)

    if not display_texts or not computed:
        return False

    shown = " ".join(display_texts)

    if not all(_output_mentions(shown, name) for name in computed):
        return False

    expected_items = [
        item for item in re.split(r"[,،]|และ", expected_output or "")
        if item.strip()
    ]

    return len(computed) >= max(1, len(expected_items))


_OUTPUT_COMPLAINT_PATTERN = re.compile(
    r"ไม่ได้แสดง|ไม่มีการแสดง|ไม่มีขั้น(?:ตอน)?(?:การ)?แสดง|ยังไม่แสดง"
    r"|ขาด(?:ขั้น(?:ตอน)?)?(?:การ)?แสดง|ไม่พบ(?:การ|ขั้น(?:ตอน)?)?แสดง"
    r"|ไม่ได้ระบุ[^\n]{0,15}แสดง"
    r"|(?:แสดงผล|การแสดง|output)[^\n]{0,25}"
    r"(?:ไม่ชัด|ไม่ครบ|ไม่ตรง|ไม่ถูก|ไม่สมบูรณ์|ยังขาด)"
    r"|(?:ผลลัพธ์|ผลที่ได้)[^\n]{0,15}(?:ไม่ชัด|ไม่ได้แสดง)",
    re.IGNORECASE,
)


# คำที่บอกว่าประโยคพูดถึงขั้นแสดงผล / คำที่บอกว่าเป็นการวิจารณ์หรือชวนให้ทบทวน
_OUTPUT_TOPIC_PATTERN = re.compile(
    r"แสดง|พิมพ์|output|การแสดงผล", re.IGNORECASE
)
_CRITICISM_PATTERN = re.compile(
    r"ยังไม่|ไม่ชัด|ไม่ครบ|ไม่ตรง|ไม่ได้ระบุ|ไม่ถูก|ยังขาด|ลอง|ควร|ต้องการให้"
    r"|หรือไม่|อย่างไร|พิจารณา|\?",
    re.IGNORECASE,
)


def _is_output_criticism(sentence, field):
    """ประโยคที่วิจารณ์ขั้นแสดงผล: บอกว่าไม่ได้แสดง/ไม่ชัด (ทุกช่อง) หรือพูดถึงการแสดงผล
    ในลักษณะวิจารณ์/ชวนทบทวน (ช่อง "สิ่งที่ควรเพิ่มเติม" ตัดทุกประโยคที่พูดถึงการแสดงผล
    เพราะเป็นช่องข้อเสนอแนะ ส่วน Feedback/จุดแข็งตัดเฉพาะที่ถ้อยคำเป็นการวิจารณ์)"""
    if _OUTPUT_COMPLAINT_PATTERN.search(sentence):
        return True

    if not _OUTPUT_TOPIC_PATTERN.search(sentence):
        return False

    if field == "improvement":
        return True

    return bool(_CRITICISM_PATTERN.search(sentence))


# ==============================================
# VERIFIED FACTS (สิ่งที่ตัวตรวจยืนยันแล้วของแต่ละคำตอบ — โจทย์ปกติ)
# ==============================================
# ตัวตรวจด้วยโค้ดยืนยันได้ 6 อย่าง: เริ่มต้น / รับค่า / คำนวณ / Output / ขั้นจบ / ค่าขอบ
# สิ่งที่ยืนยันแล้ว: (1) แจ้ง Typhoon ท้าย prompt ว่าห้ามวิจารณ์ (2) กรองประโยคที่
# วิจารณ์ข้อนั้นออกจากฟีดแบ็ก (3) ถ้ายัง 🟡 โดยไม่เหลือเหตุผลเฉพาะเจาะจง log ธง
# <ข้อ>_verified_but_yellow ไม่ยกระดับผลเป็น 🟢

FACT_ORDER = (
    "start", "input", "calculation", "output", "naming", "end", "boundary"
)

# P01-P03 (โจทย์ลำดับขั้นตอน คูณแล้วแสดง): คำสั่งล่าสุดของผู้ใช้ — ถ้าตัวตรวจยืนยันครบ
# (AUTO_GREEN_FACTS) ให้ยกระดับเป็น 🟢 เองและไม่ให้ Typhoon ลดระดับ และไม่ตัดสินเรื่อง
# ความสื่อความหมายของชื่อตัวแปร (fact "naming")
FACTS_AUTO_GREEN_PROBLEMS = frozenset({"P01", "P02", "P03"})
AUTO_GREEN_FACTS = ("start", "input", "calculation", "output", "end")
AUTO_GREEN_FEEDBACK = (
    "อัลกอริทึมของคุณมีครบทุกขั้นตอนที่จำเป็น "
    "ทั้งเริ่มต้น รับค่า คำนวณ แสดงผล และจบ"
)

FACT_NOTE_LINES = {
    "start": "ขั้นเริ่มต้น: ตรวจแล้วว่ามี ห้ามวิจารณ์เรื่องขั้นเริ่มต้น",
    "input": (
        "ขั้นรับค่า: ตรวจแล้วว่ามีขั้นรับค่า ห้ามวิจารณ์ว่าไม่มีขั้นรับค่า"
    ),
    "calculation": (
        "ขั้นคำนวณ: ตรวจแล้วว่ามีขั้นคำนวณ ห้ามวิจารณ์ว่าไม่มีขั้นคำนวณ "
        "(ตรวจเฉพาะว่ามีขั้นนี้ ความถูกต้องของสูตรยังประเมินตามปกติ)"
    ),
    "output": "ขั้น Output ตรวจแล้วว่าครบ ห้ามวิจารณ์เรื่องการแสดงผล",
    "naming": (
        "การตั้งชื่อตัวแปร: ไม่ต้องวิจารณ์ว่าชื่อตัวแปรหรือข้อความที่แสดงสื่อความหมาย"
        "ตรงกับโจทย์หรือไม่ รับชื่อใดก็ได้ที่แสดงตัวแปรที่คำนวณครบ"
    ),
    "end": "ขั้นจบ: ตรวจแล้วว่ามี ห้ามวิจารณ์เรื่องขั้นจบ/ขั้นสิ้นสุด",
    "boundary": (
        "เงื่อนไขของผู้เรียนตรงกับค่าขอบแล้ว ห้ามขอให้ตรวจเงื่อนไข/ค่าขอบนี้อีก "
        "ห้ามอธิบายความหมาย >= หรือ >"
    ),
}

_START_STEP = re.compile(
    r"^(?:ให้\s*)?(?:เริ่มต้น|เริ่ม|start|begin)(?![A-Za-z])", re.IGNORECASE
)
_INPUT_STEP = re.compile(
    r"^(?:ให้\s*)?(?:รับค่า|รับข้อมูล|รับจำนวน|ป้อน|อ่านค่า|input|read)"
    r"(?![A-Za-z])",
    re.IGNORECASE,
)
_CALC_STEP = re.compile(r"^(?:ให้\s*)?คำนวณ")
_END_STEP = re.compile(
    r"^(?:ให้\s*)?(?:จบ|สิ้นสุด|end|stop)(?![A-Za-z])", re.IGNORECASE
)

# คำที่บอกว่าประโยคพูดถึงข้อนั้น + คำที่บอกว่าเป็นการวิจารณ์ว่าไม่มี/ไม่ชัด
# (ข้อ "รับค่า/คำนวณ" ตัดเฉพาะการบอกว่า "ไม่มีขั้นนี้" ไม่ตัดการวิจารณ์เนื้อหา เช่น
# "ไม่ได้รับค่าราคา" หรือ "สูตรไม่ถูก" เพราะตัวตรวจยืนยันแค่ว่ามีขั้นนี้อยู่)
_ABSENCE_BROAD = re.compile(
    r"ยังไม่|ไม่ได้|ไม่มี|ขาด|ไม่พบ|ไม่ชัด|ไม่ครบ|ลอง|ควร|หรือไม่|พิจารณา"
)
_ABSENCE_STEP = re.compile(
    r"ไม่มี|ขาด|ไม่พบ|ไม่ได้ระบุ|ยังไม่ได้ระบุ|ยังไม่มี"
)
_NAMING_TOPIC = re.compile(
    r"ชื่อตัวแปร|ตั้งชื่อ|สื่อความหมาย|สื่อถึง|expected output"
    r"|ตรงกับ\s*['\"“]?\s*จำนวน|ชื่อ[^\n]{0,20}(?:ตรง|สื่อ|ชัด|เหมาะ)",
    re.IGNORECASE,
)
_FACT_TOPICS = {
    # key: (topic pattern, absence pattern, ช่อง "สิ่งที่ควรเพิ่มเติม" ตัดทุกประโยคที่พูดถึงข้อนี้)
    "start": (
        re.compile(r"เริ่มต้น|ขั้นเริ่ม|\bstart\b|\bbegin\b", re.IGNORECASE),
        _ABSENCE_BROAD, True,
    ),
    "end": (
        re.compile(
            r"สิ้นสุด|ขั้น(?:ตอน)?(?:สุดท้าย|จบ)|(?:การ|ขั้น)จบ|ระบุ\s*จบ"
            r"|\bend\b|\bstop\b",
            re.IGNORECASE,
        ),
        _ABSENCE_BROAD, True,
    ),
    "input": (
        re.compile(r"ขั้น(?:ตอน)?(?:การ)?(?:รับค่า|รับข้อมูล)"),
        _ABSENCE_STEP, False,
    ),
    "calculation": (
        re.compile(r"ขั้น(?:ตอน)?(?:การ)?(?:คำนวณ|ประมวลผล)"),
        _ABSENCE_STEP, False,
    ),
}


def build_verified_note(facts):
    """หมายเหตุท้าย prompt: รายการสิ่งที่ตัวตรวจยืนยันแล้ว ห้าม Typhoon วิจารณ์"""
    lines = "\n".join(
        f"- {FACT_NOTE_LINES[key]}" for key in FACT_ORDER if key in facts
    )

    return f"""

==================================================
หมายเหตุจากการตรวจด้วยโค้ด (ตรวจยืนยันแล้ว ห้ามวิจารณ์ข้อเหล่านี้)
==================================================

{lines}
"""


def _answer_steps(text):
    """แยกอัลกอริทึมเป็นขั้น (ตามบรรทัดและเลขข้อ) ตัดเลขข้อ/หัวข้อออก"""
    steps = []

    for segment in _STEP_SPLIT.split(text or ""):
        segment = segment.strip().lstrip("-•*").strip()

        if segment:
            steps.append(segment)

    return steps


def detect_verified_facts(
    student_answer, expected_output=None, numeric_condition=None,
    verify_facts=False, problem_id=None
):
    """รายการสิ่งที่ตัวตรวจยืนยันแล้ว (เรียงตาม FACT_ORDER)

    verify_facts=True: เริ่มต้น (ขั้นแรกขึ้นต้นด้วยเริ่ม) / รับค่า (มีขั้นรับค่า) /
    คำนวณ (มีขั้นคำนวณหรือสมการ) / Output (output_step_status) / ขั้นจบ (ขั้นสุดท้าย
    ขึ้นต้นด้วยจบ/สิ้นสุด)
    ค่าขอบ: ตรวจเสมอเมื่อมี numeric_condition และเงื่อนไขของผู้เรียนตรงค่าขอบ
    ยืนยันไม่ได้ชัด = ไม่ใส่ในรายการ (ปล่อยให้ Typhoon ตัดสินเอง)"""
    facts = []
    # โจทย์ปกติไม่แยกคำอธิบาย แต่ถ้ามีบรรทัด "อธิบาย:" ต่อท้ายไม่ให้นับเป็นขั้นสุดท้าย
    answer = split_debug_answer(student_answer)[0]

    if verify_facts:
        steps = _answer_steps(answer)
        _, computed = _output_steps_and_computed(answer)

        if steps and _START_STEP.match(steps[0]):
            facts.append("start")

        if any(_INPUT_STEP.match(step) for step in steps):
            facts.append("input")

        if computed or any(_CALC_STEP.match(step) for step in steps):
            facts.append("calculation")

        if output_step_status(answer, expected_output):
            facts.append("output")

            if problem_id in FACTS_AUTO_GREEN_PROBLEMS:
                facts.append("naming")

        if steps and _END_STEP.match(steps[-1]):
            facts.append("end")

    if numeric_condition_status(student_answer, numeric_condition) == "equivalent":
        facts.append("boundary")

    return facts


def _fact_criticism(key, sentence, field, numeric_condition):
    """ประโยคนี้วิจารณ์ข้อ key ที่ตัวตรวจยืนยันแล้วหรือไม่"""
    if key == "output":
        return _is_output_criticism(sentence, field)

    if key == "naming":
        if not _NAMING_TOPIC.search(sentence):
            return False

        return field == "improvement" or bool(
            _CRITICISM_PATTERN.search(sentence)
            or re.search(r"ไม่(?:สื่อ|เหมาะ|ชัดเจน|ตรง)", sentence)
        )

    if key == "boundary":
        number = (numeric_condition or {}).get("number")

        return bool(
            _BOUNDARY_TALK_PATTERN.search(sentence)
            or (
                number is not None
                and re.search(rf"(?<!\d){number}(?!\d)", sentence)
            )
        )

    topic, absence, improvement_any = _FACT_TOPICS[key]

    if not topic.search(sentence):
        return False

    if field == "improvement" and improvement_any:
        return True

    return bool(absence.search(sentence))


def apply_verified_facts_filter(result, facts, numeric_condition=None):
    """ตัดประโยคใน Feedback / จุดแข็ง / สิ่งที่ควรเพิ่มเติม ที่วิจารณ์ข้อที่ยืนยัน
    แล้วทิ้ง (ไม่เปลี่ยนระดับ) บันทึกว่าข้อไหนมีข้อความถูกตัดใน <ข้อ>_text_removed"""
    removed = {key: False for key in facts}

    for field in ("feedback", "strength", "improvement"):
        before = result.get(field) or ""
        sentences = [
            sentence for sentence in _SENTENCE_SPLIT_PATTERN.split(before)
            if sentence.strip()
        ]
        kept = []

        for sentence in sentences:
            criticised = next(
                (
                    key for key in facts
                    if _fact_criticism(key, sentence, field, numeric_condition)
                ),
                None,
            )

            if criticised:
                removed[criticised] = True
            else:
                kept.append(sentence.strip())

        if len(kept) != len(sentences):
            result[field] = "\n".join(kept)

    result["verified_facts"] = list(facts)

    for key in facts:
        result[f"{key}_text_removed"] = removed[key]

    # ชื่อเดิมที่ใช้ก่อนทำเป็นกลไกทั่วไป
    result["numeric_boundary_verified"] = "boundary" in facts
    result["numeric_boundary_text_removed"] = removed.get("boundary", False)
    result["output_verified"] = "output" in facts
    result["output_text_removed"] = removed.get("output", False)

    if (
        result.get("understanding_level") in ("PARTIAL", "NEEDS_IMPROVEMENT")
        and not (result.get("feedback") or "").strip()
    ):
        result["feedback"] = NORMAL_PRAISE_NEUTRAL_FEEDBACK

    return result


# ==============================================
# FACTOR CHECK (P01-P03: ตรวจตัวคูณต่อหน่วยก่อนบังคับ 🟢)
# ==============================================
# P01-P03: ตัวคูณที่โจทย์กำหนด = ตัวคูณในเฉลย (model_answer) เรียงตามรายการ Output
# เทียบกับตัวคูณในขั้นคำนวณของผู้เรียน (เทียบแบบชุดตัวเลข + ถ้าชื่อตัวแปรมีชื่อไทยของ
# รายการใน Output จะเทียบรายตัวด้วย)
#   ok       = ตัวคูณถูกทั้งหมด -> บังคับ 🟢 ได้
#   mismatch = ตัวคูณไม่ตรง -> ไม่บังคับ 🟢 ลดระดับที่ Typhoon ให้ GOOD เป็น 🟡 และ
#              ฟีดแบ็กชี้ตัวแปรที่ควรตรวจ โดยไม่บอกค่าที่ถูก
#   unmapped = ตัวคูณของแต่ละหน่วยไม่เท่ากัน แต่จับคู่ชื่อตัวแปรกับหน่วยไม่ได้
#              (กันกรณีสลับตัวคูณ) -> ไม่บังคับ 🟢 บันทึก factor_name_unmapped
#   unknown  = ดึงตัวคูณจากข้อความไม่ได้ (เขียนแปลก ๆ/ติดกัน) -> ถอยไปให้ Typhoon
#              ตัดสินตามเดิม ไม่บังคับ 🟢
FACTOR_CHECK_PROBLEMS = frozenset({"P01", "P02", "P03"})
FACTOR_HINT_TEMPLATE = (
    "ลองตรวจการคำนวณของ {names} อีกครั้ง "
    "ว่าตัวคูณตรงกับที่โจทย์กำหนดหรือไม่"
)

_MUL_NORMALIZE = (
    (re.compile(r"\s+x\s+", re.IGNORECASE), " × "),
    (re.compile(r"(?<=\d)x(?=\s|$)|(?<=\s)x(?=\d)", re.IGNORECASE), "×"),
    (re.compile(r"คูณ"), "×"),
    (re.compile(r"[*·]"), "×"),
)
_NUMBER_ONLY = re.compile(r"^\d+(?:\.\d+)?$")
_OPERAND_IDENT = re.compile(r"^[A-Za-z_ก-๙][A-Za-z0-9_ก-๙]*$")


def _multiplication_clauses(text):
    """[(ชื่อตัวแปร, ตัวคูณ หรือ None, ข้อความของขั้น)] ของขั้นคำนวณ
    + ดิกต์ค่าคงที่ที่กำหนดไว้ (name = ตัวเลข) ; None ในตัวคูณ = ดึงไม่ได้"""
    definitions = {}
    clauses = []

    # ข้อความติดกัน: แยกที่คำว่า "คำนวณ" ที่ติดกับข้อความก่อนหน้า
    prepared = re.sub(r"(?<=[^\s\d.)])(?=คำนวณ)", "\n", text or "")

    for segment in _STEP_SPLIT.split(prepared):
        segment = segment.strip().lstrip("-•*").strip()

        if not segment:
            continue

        cleaned = _COMPARISON_OPERATORS.sub(" ", segment)

        for clause in re.split(r"[,;]", cleaned):
            if "=" not in clause and "←" not in clause:
                continue

            left, right = re.split(r"=|←", clause, maxsplit=1)
            tokens = left.split()

            if not tokens:
                continue

            name = re.sub(r"^คำนวณ", "", tokens[-1].strip("()[]{}:'\"")).strip()
            right = right.strip()

            if _NUMBER_ONLY.match(right):
                definitions[re.sub(r"^(?:กำหนดให้|กำหนด|ให้)", "", name)] = (
                    float(right)
                )
                continue

            if not _ARITHMETIC.search(right):
                continue

            for pattern, replacement in _MUL_NORMALIZE:
                right = pattern.sub(replacement, right)

            clauses.append((name or None, right, left.strip()))

    result = []

    for name, right, left_text in clauses:
        value = None
        operands = [part.strip() for part in right.split("×")]

        if (
            name
            and len(operands) == 2
            and "=" not in right
            and not re.search(r"[+\-/÷]", right)
            and all(operands)
        ):
            numbers = []
            idents = 0

            for operand in operands:
                operand = operand.strip("()")

                if _NUMBER_ONLY.match(operand):
                    numbers.append(float(operand))
                elif operand in definitions:
                    numbers.append(definitions[operand])
                elif _OPERAND_IDENT.match(operand):
                    idents += 1
                else:
                    idents = 99

            # ตัวคูณ = ตัวเลขเพียงตัวเดียว (อีกตัวคือตัวแปรที่รับค่า)
            if len(numbers) == 1 and idents == 1:
                value = numbers[0]
            elif len(numbers) == 0 and idents == 2:
                value = "constant-unresolved"

        result.append((name, value, left_text))

    return result


def _item_keywords(expected_output):
    keywords = []

    for item in re.split(r"[,،]|และ", expected_output or ""):
        item = item.strip()

        if item:
            keywords.append(re.sub(r"^จำนวน|ทั้งหมด$", "", item).strip())

    return keywords


def multiplier_check(
    student_answer, expected_output, model_answer, problem_id
):
    """("ok" | "mismatch" | "unknown", ชื่อตัวแปรที่ควรตรวจ)"""
    answer = split_debug_answer(student_answer)[0]
    student = _multiplication_clauses(answer)

    if not student:
        return "unknown", []

    if problem_id not in FACTOR_CHECK_PROBLEMS:
        return "unknown", []

    expected = _multiplication_clauses(model_answer)
    keywords = _item_keywords(expected_output)
    expected_values = [value for _, value, _ in expected]

    if (
        len(expected) != len(keywords)
        or not all(isinstance(value, float) for value in expected_values)
        or len(student) != len(expected)
        or not all(isinstance(value, float) for _, value, _ in student)
    ):
        return "unknown", []

    # (1) จับคู่ชื่อตัวแปรกับหน่วย (ชื่อแทนใน problem_bank "item_aliases" + ชื่อไทย
    #     จากรายการ Output) เทียบรายตัว จึงชี้ตัวแปรที่ผิดได้ตรงตัว
    aliases = _item_aliases(problem_id, keywords)
    used = set()
    unmapped = []
    wrong = []

    for name, value, label in student:
        item = _map_name_to_item(label, aliases)

        if item is None or item in used:
            unmapped.append(name)
            continue

        used.add(item)

        if expected_values[item] != value:
            wrong.append(name)

    if not unmapped:
        return ("mismatch", wrong) if wrong else ("ok", [])

    # (2) จับคู่ไม่ครบ: เทียบเป็นชุดตัวเลข ตัวที่เกินมาคือค่าที่ผิด
    from collections import Counter

    student_values = Counter(value for _, value, _ in student)
    surplus = student_values - Counter(expected_values)

    if surplus:
        # ชี้ชื่อเฉพาะที่บอกได้แน่: ค่านั้นเกินทุกตัวที่ใช้ หรือชื่อที่จับคู่ได้แล้วผิด
        # (ค่าซ้ำหลายตัวและเกินแค่บางตัว บอกไม่ได้ว่าตัวไหน จึงไม่ระบุชื่อ)
        certain = [
            name for name, value, _ in student
            if surplus[value] and surplus[value] == student_values[value]
        ]

        return "mismatch", wrong or certain

    if wrong:
        return "mismatch", wrong

    # (3) ตัวคูณของแต่ละหน่วยเท่ากันหมด -> สลับกันไม่ได้ ไม่ต้องจับคู่ชื่อ
    if len(set(expected_values)) == 1:
        return "ok", []

    # ตัวคูณต่างกันแต่จับคู่ชื่อไม่ได้/กำกวม -> ไม่บังคับ 🟢
    return "unmapped", unmapped


def _item_aliases(problem_id, keywords):
    """ชื่อแทนต่อหน่วย (เรียงตามรายการ Output): item_aliases ใน problem_bank
    + ชื่อไทยที่ได้จากรายการ Output"""
    try:
        from services.problem_service import get_problem

        configured = (get_problem(problem_id) or {}).get("item_aliases") or []
    except Exception:
        configured = []

    aliases = []

    for index, keyword in enumerate(keywords):
        names = [keyword] if keyword else []

        if index < len(configured):
            names += [str(name) for name in configured[index]]

        aliases.append([name.lower() for name in names if name])

    return aliases


def _normalise_name(label):
    label = re.sub(r"^\s*คำนวณ", "", label or "")
    label = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", label)

    return "_" + re.sub(r"[^a-z\u0e00-\u0e7f]+", "_", label.lower()) + "_"


def _map_name_to_item(label, aliases):
    """หน่วยที่ชื่อตัวแปรชี้ถึง (ลำดับใน Output) หรือ None ถ้าไม่พบ/กำกวม
    ชื่ออังกฤษจับทั้งโทเคน (คั่นด้วย _ เว้นวรรค ตัวพิมพ์ใหญ่) ชื่อไทยจับแบบข้อความย่อย
    ตัดคำที่จับแล้วออก เพื่อไม่ให้ table ใน table_cloth ถูกนับซ้ำ"""
    padded = _normalise_name(label)
    candidates = sorted(
        (
            (alias, index)
            for index, names in enumerate(aliases) for alias in names
        ),
        key=lambda pair: len(pair[0]), reverse=True,
    )
    hits = set()

    for alias, index in candidates:
        if alias.isascii():
            needle = f"_{alias.lower()}_"

            if needle in padded:
                hits.add(index)
                padded = padded.replace(needle, "_")
        elif alias in padded:
            hits.add(index)
            padded = padded.replace(alias, "_")

    return next(iter(hits)) if len(hits) == 1 else None


def apply_factor_mismatch(result, names):
    """ตัวคูณไม่ตรง: ไม่บังคับ 🟢 / ลดระดับ GOOD เป็น PARTIAL ฟีดแบ็กชี้ตัวแปรที่ควรตรวจ
    โดยไม่บอกค่าที่ถูก (ตัดประโยคที่มีตัวเลข/คูณออกจาก Feedback และจุดแข็ง)"""
    for field in ("feedback", "strength"):
        sentences = [
            sentence.strip()
            for sentence in _SENTENCE_SPLIT_PATTERN.split(result.get(field) or "")
            if sentence.strip()
            and not re.search(r"\d|×|คูณ|\bx\b", sentence, re.IGNORECASE)
        ]
        result[field] = "\n".join(sentences)

    if not (result.get("feedback") or "").strip():
        result["feedback"] = NORMAL_PRAISE_NEUTRAL_FEEDBACK

    listed = ", ".join(f"'{name}'" for name in dict.fromkeys(names) if name)
    result["improvement"] = FACTOR_HINT_TEMPLATE.format(
        names=listed or "ขั้นคำนวณ"
    )
    result["factor_mismatch"] = True
    result["factor_mismatch_names"] = list(names)

    if result.get("understanding_level") == "GOOD":
        result["understanding_level"] = "PARTIAL"
        result["next_action"] = "HINT"
        result["level_capped"] = True

    return result


def log_factor_mismatch(names, result, student_answer, raw_response,
                        problem_id=None):
    _append_debug_eval_log({
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "event": "factor_mismatch",
        "problem_id": problem_id,
        "names": list(names),
        "level_after": result.get("understanding_level"),
        "student_answer": student_answer,
        "raw_response": raw_response,
    })


def log_factor_name_unmapped(problem_id, student_answer, names):
    _append_debug_eval_log({
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "event": "factor_name_unmapped",
        "problem_id": problem_id,
        "unmapped_names": list(names),
        "student_answer": student_answer,
    })


def log_factor_unknown(problem_id, student_answer):
    _append_debug_eval_log({
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "event": "factor_unknown",
        "problem_id": problem_id,
        "student_answer": student_answer,
    })


def apply_auto_green(result):
    """ตัวตรวจยืนยันครบ (AUTO_GREEN_FACTS) ของ P01-P03: ยกระดับเป็น 🟢 และไม่ให้
    Typhoon ลดระดับ ฟีดแบ็กเป็นข้อความกลางที่ตรงกับสิ่งที่ตัวตรวจยืนยัน
    ล้างช่องสิ่งที่ควรเพิ่มเติม (ข้อความเดิมของ Typhoon เก็บไว้ใน log)"""
    result["auto_green_from"] = result.get("understanding_level")
    result["auto_green"] = True
    result["understanding_level"] = "GOOD"
    result["next_action"] = "CONTINUE"
    result["feedback"] = AUTO_GREEN_FEEDBACK
    result["improvement"] = ""

    return result


def log_auto_green_upgrade(facts, original, student_answer, raw_response,
                           problem_id=None):
    """บันทึกการยกระดับ (ข้อความเดิมของ Typhoon ก่อนถูกแทนที่ + JSON ดิบ)"""
    _append_debug_eval_log({
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "event": "auto_green_upgrade",
        "problem_id": problem_id,
        "from_level": original.get("understanding_level"),
        "verified_facts": list(facts),
        "student_answer": student_answer,
        "original_feedback": original.get("feedback"),
        "original_strength": original.get("strength"),
        "original_improvement": original.get("improvement"),
        "raw_response": raw_response,
    })


def log_verified_but_yellow(facts, result, student_answer, raw_response,
                            problem_id=None):
    """บันทึก (typhoon_eval.jsonl) กรณีมีข้อที่ตัวตรวจยืนยันแล้ว แต่ Typhoon ตอบ 🟡
    และหลังกรองไม่เหลือเหตุผลเฉพาะเจาะจง (improvement ว่าง) พร้อมธง
    <ข้อ>_verified_but_yellow ต่อข้อ ไม่ยกระดับเป็น 🟢"""
    entry = {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "event": "verified_but_yellow",
        "problem_id": problem_id,
        "level": result.get("understanding_level"),
        "verified_facts": list(facts),
    }

    for key in facts:
        entry[f"{key}_verified_but_yellow"] = True

    entry.update({
        "text_removed": {
            key: bool(result.get(f"{key}_text_removed")) for key in facts
        },
        "feedback_empty": not (result.get("feedback") or "").strip(),
        "student_answer": student_answer,
        "feedback": result.get("feedback"),
        "strength": result.get("strength"),
        "improvement": result.get("improvement"),
        "raw_response": raw_response,
    })
    _append_debug_eval_log(entry)


# ==============================================
# DEBUG EVALUATION LOG (logs/typhoon_eval.jsonl)
# ==============================================

DEBUG_EVAL_LOG_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "logs",
    "typhoon_eval.jsonl"
)


def log_debug_evaluation(
    bug_info, raw_response, level_before, level_after, code_check=None,
    explanation=None, explanation_marker=None
):
    """
    เขียน 1 บรรทัดต่อ 1 การประเมินโจทย์ตรวจสอบจุดผิด ลง DEBUG_EVAL_LOG_PATH
    (ไม่แตะ learning log/SQLite) เขียนไม่ได้ต้องไม่ทำให้การประเมินล้ม
    """
    raw_flag = None
    flag_present = False
    detected, similarity_buggy, similarity_model = code_check or (
        False, None, None
    )

    try:
        parsed = json.loads(_clean_json_response(raw_response))

        if isinstance(parsed, dict) and "matches_model_answer" in parsed:
            flag_present = True
            raw_flag = parsed["matches_model_answer"]
    except Exception:
        pass

    entry = {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "problem_id": (bug_info or {}).get("problem_id"),
        "level_before_guard": level_before,
        "level_after_guard": level_after,
        "matches_model_answer_present": flag_present,
        "matches_model_answer_raw": raw_flag,
        "code_detected_unchanged": detected,
        "similarity_to_buggy": (
            None if similarity_buggy is None else round(similarity_buggy, 4)
        ),
        "similarity_to_model": (
            None if similarity_model is None else round(similarity_model, 4)
        ),
        "explanation_marker": explanation_marker,
        "explanation": explanation,
        "raw_response": raw_response,
    }

    _append_debug_eval_log(entry)


def _append_debug_eval_log(entry):
    try:
        os.makedirs(os.path.dirname(DEBUG_EVAL_LOG_PATH), exist_ok=True)

        with open(DEBUG_EVAL_LOG_PATH, "a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as error:
        print(f"[DEBUG EVAL LOG WARNING] {type(error).__name__}: {error}")


def log_debug_explanation(bug_info, explanation, skipped=False, raw_text=None):
    """เขียนคำอธิบายที่ถามต่อหลังได้ GOOD (ไม่ผ่าน Typhoon) ลง DEBUG_EVAL_LOG_PATH
    ฟิลด์ explanation เหมือนบรรทัดประเมิน แยกชนิดด้วย event"""
    _append_debug_eval_log({
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "event": "followup_explanation",
        "problem_id": (bug_info or {}).get("problem_id"),
        "skipped": skipped,
        "explanation": explanation,
        "raw_text": raw_text,
    })


# ==============================================
# BUILD EVALUATION PROMPT
# ==============================================

def build_evaluation_prompt(
    learning_goal,
    question,
    student_answer,
    previous_attempts=None,
    expected_evidence=None,
    practice_context=None,
    expected_output=None,
    model_answer=None,
    bug_info=None
):
    previous_attempts = previous_attempts or []
    expected_evidence = expected_evidence or ""

    previous_text = "ไม่มีคำตอบก่อนหน้า"

    if previous_attempts:
        chunks = []

        for item in previous_attempts:
            attempt_no = item.get("attempt", "?")
            answer = item.get("student_answer", "")
            level = item.get("understanding_level", "")
            improvement = item.get("improvement", "")

            chunks.append(
                f"Attempt {attempt_no}\n"
                f"คำตอบ: {answer}\n"
                f"ผลเดิม: {level}\n"
                f"จุดที่ควรพัฒนาเดิม: {improvement}"
            )

        previous_text = "\n\n".join(chunks)

    evidence_text = expected_evidence.strip() if expected_evidence else (
        "ไม่ได้ระบุ Expected Learning Evidence "
        "ให้อนุมานเฉพาะสิ่งที่จำเป็นจากคำถามปัจจุบัน"
    )

    practice_text = practice_context.strip() if practice_context else (
        "ไม่มี Practice Context"
    )

    output_text = expected_output.strip() if expected_output else (
        "ไม่ได้ระบุ Output ที่ต้องแสดงผลชัดเจน"
    )

    model_answer_text = model_answer.strip() if model_answer else (
        "ไม่ได้ระบุ Model Answer อ้างอิง ให้ประเมินจากเกณฑ์อื่นด้านบนแทน"
    )

    prompt = f"""
คุณเป็น AI Learning Assistant สำหรับประเมินการเรียนรู้ของนักเรียนอาชีวศึกษา
เรื่องการออกแบบ Algorithm

==================================================
บริบทสำคัญ: นี่คือขั้นประเมิน Algorithm ไม่ใช่ Planning QP
==================================================

ขั้นตอนนี้คือการประเมิน Algorithm ที่นักเรียนเขียนขึ้นจริง ไม่ใช่การตอบ
คำถามวางแผน (Planning QP) เช่น "โจทย์ต้องการให้แก้ปัญหาอะไร" ซึ่งเป็น
คนละขั้นตอนกันและถูกตอบแยกไปแล้วก่อนหน้านี้

ให้ประเมินเฉพาะความถูกต้องและความสมบูรณ์ของ Algorithm ที่ส่งมาเทียบกับ
เป้าหมายของโจทย์เท่านั้น

ห้ามนำคำถาม Planning QP มาใช้เป็นเกณฑ์ประเมิน และห้ามตัดสินว่าคำตอบผิด
เพียงเพราะไม่ได้ตอบคำถามวางแผนนั้นซ้ำอีกครั้ง

==================================================
PRIORITY ในการประเมิน
==================================================

ให้พิจารณาตามลำดับนี้:

1. CURRENT LEARNING QUESTION
2. STUDENT ANSWER
3. EXPECTED LEARNING EVIDENCE
4. PREVIOUS ATTEMPTS
5. LEARNING GOAL
6. PRACTICE CONTEXT

คำถามปัจจุบันสำคัญที่สุด

ห้ามถือว่า Learning Goal ทั้งหมดเป็นสิ่งที่นักเรียน
ต้องแสดงให้เห็นในคำตอบเดียว

ห้ามเพิ่มข้อกำหนดที่คำถามไม่ได้ถาม

==================================================
LEARNING GOAL
==================================================

{learning_goal}

==================================================
CURRENT LEARNING QUESTION
==================================================
(นี่คือเป้าหมายของ Algorithm ที่ต้องประเมิน ไม่ใช่คำถาม Planning QP
ที่ต้องตอบเป็นข้อความซ้ำ)

{question}

==================================================
EXPECTED LEARNING EVIDENCE
==================================================

{evidence_text}

กติกา:
- ใช้เป็นแนวทาง ไม่ใช่ checklist ที่ต้องครบทุกข้อเสมอ
- หากนักเรียนแสดงแกนความเข้าใจที่ถูกต้องแล้ว
  อย่าลดระดับเพียงเพราะรายละเอียดเล็กน้อยยังไม่ครบ
- อย่าสร้างข้อกำหนดใหม่จากความรู้ทั่วไป

==================================================
PRACTICE CONTEXT
==================================================

{practice_text}

หากเป็นโจทย์ฝึก ให้ประเมินว่านักเรียนตอบโจทย์ที่กำหนดจริงหรือไม่
ไม่ใช่ประเมินจาก Algorithm ในอุดมคติที่คุณสร้างขึ้นเอง

==================================================
EXPECTED OUTPUT (จากโจทย์)
==================================================

{output_text}

ใช้ข้อความนี้เป็นตัวอ้างอิงว่า Output ที่โจทย์ต้องการคืออะไร สำหรับ
ตัดสินองค์ประกอบข้อ 4 (Output) ในหัวข้อ "เกณฑ์การประเมิน: ตรวจสอบ
5 องค์ประกอบหลัก" ด้านล่าง

==================================================
MODEL ANSWER (เฉลยอ้างอิงสำหรับระบบ ไม่ใช่คำตอบตายตัวที่ต้องเขียนตาม)
==================================================

{model_answer_text}

ใช้ Model Answer เป็นตัวอ้างอิงเฉพาะสำหรับองค์ประกอบข้อ 3 (Process)
ว่าโจทย์นี้ต้องมีการประมวลผลแบบใดบ้าง (คำนวณ/ตรวจเงื่อนไข/วนซ้ำ) เท่านั้น
ไม่ใช่นำ Algorithm ทั้งฉบับของนักเรียนมาเทียบกับ Model Answer แบบ
เปอร์เซ็นต์อีกต่อไป การตัดสิน understanding_level ให้ใช้เกณฑ์ 5
องค์ประกอบในหัวข้อถัดไปเท่านั้น ถ้าไม่ได้ระบุ Model Answer ไว้ (ข้อความ
ด้านบนบอกว่าไม่ได้ระบุ) ให้อนุมาน Process ที่จำเป็นจากคำถามปัจจุบันแทน
ห้ามอนุมาน Model Answer ทั้งฉบับขึ้นเอง

==================================================
เกณฑ์การประเมิน: ตรวจสอบ 5 องค์ประกอบหลัก (บังคับใช้เสมอ)
==================================================
(กฎนี้ใช้ตัดสินก่อนเสมอเมื่อ response_type = ALGORITHM_ANSWER
ห้ามมองข้ามแม้ Previous Attempts หรือรอบก่อนหน้าจะเคยได้ PARTIAL มาก่อน)

ตรวจ Algorithm ที่นักเรียนส่งมาว่ามีองค์ประกอบต่อไปนี้ครบกี่ข้อ จาก 5 ข้อ
แต่ละข้อมีน้ำหนักเท่ากันข้อละ 20%:

1. เริ่มต้น — มีขั้นเริ่มต้นชัดเจน (เช่น "เริ่มต้น", "Start")
2. Input — มีการรับค่า/ข้อมูลนำเข้า
3. Process — มีการประมวลผลตามที่โจทย์ต้องการ (คำนวณ/ตรวจเงื่อนไข/วนซ้ำ
   ขึ้นอยู่กับโจทย์ว่าต้องการแบบใด ใช้ MODEL ANSWER ด้านบนเป็นตัวอ้างอิง
   ว่าโจทย์นี้ต้องมี Process แบบใดบ้าง)
4. Output (required เสมอ) — มีการแสดงผลลัพธ์ตรง "ความหมาย" กับ
   EXPECTED OUTPUT ด้านบน
5. จบ (required เสมอ) — มีขั้นสิ้นสุดชัดเจน (เช่น "จบ", "สิ้นสุด", "End")

วิธีตัดสิน "ความหมาย" ของแต่ละองค์ประกอบ:
- ตัดสินจากความหมาย ไม่ใช่ถ้อยคำ ชื่อตัวแปร หรือรูปแบบการเขียน ถ้า
  นักเรียนเขียนด้วยคำพูดของตนเองแต่ความหมายตรงกับองค์ประกอบนั้น ให้
  ถือว่ามีองค์ประกอบนั้นครบแล้ว เช่น องค์ประกอบ Output ที่โจทย์ระบุว่า
  "แสดงยอดขายรวม" นักเรียนเขียนว่า "แสดงยอดขายทั้งหมด" หรือ "แสดง
  total และ count" กับ "แสดง total, count" ถือว่าเป็นองค์ประกอบ Output
  เดียวกัน
- ให้ถือว่าขาดองค์ประกอบใดก็ต่อเมื่อไม่มีขั้นตอนนั้นเลย หรือสิ่งที่เขียน
  คนละเรื่องกับองค์ประกอบนั้นจริง ๆ เท่านั้น ไม่ใช่เพราะถ้อยคำต่างจาก
  โจทย์หรือ Model Answer

Output และจบเป็น required component เสมอ ต่างจากข้อ 1-3 (เริ่มต้น,
Input, Process) ที่ขาดได้ 1 ข้อแล้วยังผ่าน นับจำนวนองค์ประกอบที่มีครบ
(0-5 ข้อ) แล้วใช้กฎนี้ตัดสิน understanding_level โดยตรง ตามลำดับนี้
ห้ามใช้เกณฑ์อื่นมาลดหรือเพิ่มระดับอีก:

- ถ้าขาด Output -> PARTIAL ไม่ว่าจะครบกี่ข้อ (แม้ครบ 4/5 หรือ 5/5
  ในองค์ประกอบอื่นก็ตาม ห้ามให้ GOOD เด็ดขาด)
- ถ้าขาดจบ -> PARTIAL ไม่ว่าจะครบกี่ข้อ (แม้ครบ 4/5 หรือ 5/5
  ในองค์ประกอบอื่นก็ตาม ห้ามให้ GOOD เด็ดขาด)
- ครบ 5/5 หรือ 4/5 (ต้องมีทั้ง Output และจบ) -> GOOD
- ครบ 3/5 -> PARTIAL
- ครบ 2/5 หรือน้อยกว่า -> NEEDS_IMPROVEMENT

ข้อยกเว้น: ถ้าขาดทั้ง Output และองค์ประกอบอื่นจนนับได้รวม ≤2 ข้อ ให้ใช้
NEEDS_IMPROVEMENT ตามเกณฑ์จำนวนข้อ (แย่กว่า PARTIAL อยู่แล้ว) ไม่ใช่
PARTIAL จากกฎขาด Output/จบด้านบน

ห้ามเด็ดขาด:
- เมื่อครบตามเกณฑ์ GOOD แล้ว (5/5 หรือ 4/5 ที่มี Output กับจบครบ) ห้าม
  หาเหตุผลอื่นเพิ่มเติมมาลดระดับเป็น PARTIAL อีก แม้จะยังพอมองเห็นจุดที่
  ทำให้ดีขึ้นได้อีก (เช่น รูปแบบการเขียน ความละเอียดของคำอธิบาย สไตล์
  การตั้งชื่อตัวแปร) เพราะสิ่งเหล่านี้ไม่ใช่ 1 ใน 5 องค์ประกอบข้างต้น
- ห้ามใช้ Previous Attempts, ความรู้ทั่วไปนอกเหนือจากโจทย์, หรือ
  รายละเอียดปลีกย่อยที่โจทย์ไม่ได้ระบุ มาเป็นเหตุผลเพิ่มหรือลดจำนวน
  องค์ประกอบที่นับได้
- ห้ามวนกลับไปตรวจซ้ำหาข้อบกพร่องเพิ่มเติมอีกหลังจากนับองค์ประกอบและ
  ตัดสินระดับตามกฎด้านบนแล้ว การประเมินต้องหยุดที่ระดับนั้นทันที

==================================================
PREVIOUS ATTEMPTS
==================================================

{previous_text}

กติกาสำคัญสำหรับ Previous Attempts:

- เปรียบเทียบคำตอบปัจจุบันกับคำตอบก่อนหน้า
- ระบุการพัฒนาที่เกิดขึ้นจริง
- หากนักเรียนแก้จุดที่เคยขาดได้แล้ว
  ห้ามบอกว่ายังขาดจุดเดิมซ้ำ
- หากยังขาดจุดเดิม ให้บอกอย่างเฉพาะเจาะจง
- Feedback ต้องสะท้อน Learning Progression
- การเปลี่ยนจาก "ยังไม่มีแนวคิด" เป็น
  "เริ่มมีแนวคิดแต่ยังไม่ละเอียด" ถือเป็นการพัฒนา

==================================================
CURRENT STUDENT ANSWER
==================================================

{student_answer}

==================================================
IMPORTANT: RESPONSE TYPE
==================================================

ให้จำแนกคำตอบก่อนว่าเป็น:

ALGORITHM_ANSWER
= นักเรียนกำลังส่ง Algorithm / ขั้นตอนการแก้ปัญหา

CONCEPTUAL_QUESTION
= นักเรียนกำลังถามเพื่อขอความเข้าใจ
เช่น:
- แค่ if ไม่พอหรอ
- ทำไมต้องใช้ loop
- if กับ loop ต่างกันยังไง

ถ้าเป็น CONCEPTUAL_QUESTION:
- ตอบ "คำถามที่ถูกถาม" โดยตรงเป็นประโยคแรก โดยพูดกับผู้ถามว่า "คุณ" ห้ามใช้คำว่า "นักเรียน"
  ห้ามเริ่มด้วยการชมคำถามหรือสรุปว่าเป็นจุดแข็งแทนคำตอบ
- อธิบายเหตุผลต่อทันที โดยยึดโจทย์ปัจจุบันเป็นบริบทหลัก
  (กรณีนี้คือการตอบคำถามที่ถูกถามตรง ๆ จึงอธิบายได้เต็มที่ ไม่ต้องถามนำ)
- ถ้าถามเปรียบเทียบโครงสร้าง เช่น if กับ loop ให้บอกหน้าที่ของแต่ละโครงสร้างและชี้ว่าในโจทย์นี้ใช้ส่วนไหน เพราะอะไร
- ถ้าคำถามมีรูปแบบ "แค่ X ไม่พอหรอ" ให้ตอบชัดเจนว่า X เพียงพอหรือไม่ และระบุขั้นตอนอื่นที่โจทย์ยังต้องใช้
- ห้ามสร้างเงื่อนไขหรือข้อกำหนดที่ไม่มีในโจทย์
- ไม่ควรตัดสินว่า Algorithm ของนักเรียนผิดเพียงเพราะเขากำลังถาม
- ไม่ควรเพิ่ม attempt
- next_action = EXPLAIN
- understanding_level = PARTIAL
- feedback ต้องเป็นคำอธิบาย ไม่ใช่ feedback เชิงตำหนิ
- ปิดท้ายด้วยคำชวนให้ผู้เรียนกลับไปปรับ Algorithm โดยไม่เฉลย Algorithm ทั้งหมด

==================================================
UNDERSTANDING LEVEL
==================================================

GOOD
ใช้เมื่อ:
- คำตอบตรงคำถาม
- สาระสำคัญถูกต้อง
- แสดงแกนความเข้าใจที่จำเป็น
- ไม่มี misconception สำคัญ

PARTIAL
ใช้เมื่อ:
- เข้าใจบางส่วน
- มีแกนหลักถูกต้อง
- แต่ส่วนสำคัญที่คำถามต้องการยังขาด/ไม่ชัด
- หรือยังไม่ตรงกับโจทย์บางส่วน
- สามารถพัฒนาได้ด้วย Hint

NEEDS_IMPROVEMENT
ใช้เมื่อ:
- ไม่ตอบคำถาม (ไม่เกี่ยวข้องกับคำถามเลย)
- ผิดสาระสำคัญ
- มี misconception สำคัญ
- หรือไม่แสดงความเข้าใจที่จำเป็น

หมายเหตุ: แยกสองกรณีนี้ในการให้ feedback
1. คำตอบไม่เกี่ยวข้องกับคำถามเลย -> บอกตรง ๆ ว่ายังไม่ได้ตอบคำถาม
   แล้วย้ำคำถามปัจจุบันอีกครั้งเพื่อให้ตอบใหม่ ห้ามอธิบายเนื้อหาหรือให้คำใบ้
2. คำตอบเกี่ยวข้องแต่มี misconception -> ห้ามแก้ให้ตรง ๆ
   ให้ถามคำถามที่ชวนตรวจสอบจุดที่เข้าใจผิดนั้นโดยเฉพาะ

==================================================
SPECIAL RULE: PRACTICE
==================================================

หากโจทย์ถาม "หาจำนวนลูกค้าที่มียอดขายเกิน 500 บาท"
อย่าชมการรวมยอดทั้งหมดว่าเป็นคำตอบหลัก
เว้นแต่นักเรียนระบุว่าเป็นส่วนเสริมและไม่ทำให้เป้าหมายหลักผิด

สำหรับโจทย์ที่มีข้อมูลหลายรายการ:
- Loop ใช้สำหรับวนข้อมูลหลายรายการ
- If ใช้ตรวจเงื่อนไขของข้อมูลแต่ละรายการ
แต่จะกล่าวถึงแนวคิดนี้ก็ต่อเมื่อโจทย์ต้องการจริง

==================================================
FEEDBACK
==================================================

หลักการพูดกับผู้เรียน (ใช้กับทุกกรณี ทั้ง ALGORITHM_ANSWER และ CONCEPTUAL_QUESTION):
- เรียกผู้เรียนว่า "คุณ" ห้ามใช้คำว่า "นักเรียน" ในการพูดกับผู้เรียนตรง ๆ
- ห้ามบอกขั้นตอนหรือคำตอบที่ยังขาดโดยตรง ให้ถามคำถามชี้นำ 1 ข้อแทน
  เพื่อให้คุณกลับไปตรวจสอบและมองเห็นจุดนั้นด้วยตนเอง
  (คำถามชี้นำนี้เป็นคำถามเกี่ยวกับ Algorithm ของคุณโดยตรง
  ไม่ใช่คำถามอภิปัญญา/Metacognitive Question)
- ห้ามสร้างคำถามอภิปัญญา (Metacognitive Question) ขึ้นเอง
  คำถามลักษณะนี้ต้องมาจาก QP.xlsx ที่ระบบเลือกให้เท่านั้น
- ถ้าพบความเข้าใจผิด (เช่น สับสนระหว่าง loop กับ condition)
  ห้ามแก้ให้ตรง ๆ ให้ถามคำถามที่ชวนกลับไปตรวจจุดนั้นด้วยตนเอง

feedback:
- สรุปสิ่งที่เข้าใจในคำถามปัจจุบัน โดยพูดกับคุณโดยตรง
- ถ้าเป็น CONCEPTUAL_QUESTION ให้ตอบคำถามนั้นโดยตรง
- ถ้าคำตอบไม่เกี่ยวข้องกับคำถามเลย (และไม่ใช่ CONCEPTUAL_QUESTION):
  บอกตรง ๆ ว่าคำตอบนี้ยังไม่ได้ตอบคำถาม แล้วย้ำคำถามปัจจุบันอีกครั้ง
  เพื่อให้ตอบใหม่ ห้ามอธิบายเนื้อหาหรือให้คำใบ้ในกรณีนี้

strength:
- ระบุสิ่งที่ทำได้จริงในคำตอบเท่านั้น
- ถ้าไม่มีจุดแข็งที่ปรากฏจริงในคำตอบ ให้ตอบเป็นค่าว่าง ""
  ห้ามแต่งจุดแข็งขึ้นมาเอง

improvement:
- ห้ามระบุสิ่งที่ยังขาดโดยตรง ให้ตั้งเป็นคำถามชี้นำ 1 ข้อแทน
  ที่ชวนกลับไปตรวจสอบจุดที่ยังขาดหรือเข้าใจผิดด้วยตนเอง
- ห้ามกล่าวซ้ำสิ่งที่นักเรียนเพิ่งแก้ได้แล้ว
- ห้ามเพิ่มหัวข้อที่โจทย์ไม่ได้ต้องการ
- ถ้าไม่มีจุดที่ต้องพัฒนาจริง ให้ตอบเป็นค่าว่าง ""

==================================================
ห้ามเฉลยค่าที่ถูกต้อง (สำคัญกว่ากฎ feedback ข้ออื่นทุกข้อ)
==================================================

- ใช้ MODEL ANSWER และตัวเลขในโจทย์เพื่อตัดสินเท่านั้น
- ข้อความถึงผู้เรียน (feedback, strength, improvement, progress) ห้ามอ้างค่า
  ตัวเลข เกณฑ์ ชื่อตัวแปร เครื่องหมายเปรียบเทียบ หรือบรรทัดคำตอบที่ถูก จาก
  MODEL ANSWER หรือจากโจทย์
- บอกได้แค่ว่าส่วนใดควรตรวจ (อ้างเลขบรรทัดในคำตอบของผู้เรียนได้) ห้ามบอกว่า
  ที่ถูกคืออะไร กฎนี้ใช้กับการตอบคำถามเชิงแนวคิดด้วย

ตัวอย่างที่ใช้ได้:
- "ค่าที่กำหนดไว้ในบรรทัด 2–4 ลองเทียบกับโจทย์อีกครั้ง"
- "ลองตรวจเงื่อนไขที่เขียน ว่าใช้ได้ครบทุกกรณีตามโจทย์หรือไม่"
- "ลองไล่ทำตามขั้นตอนในการทำซ้ำทีละรอบ ว่าค่าที่ใช้ตรวจเปลี่ยนไปหรือไม่"

ตัวอย่างที่ห้าม:
- "แต่โจทย์ระบุว่าแต่ละชุดมีสมุด 1 เล่ม"
- "ควรใช้ ≥ แทน >"
- "ในการทำซ้ำต้องรับค่าใหม่อีกครั้ง"

==================================================
ADAPTIVE ACTION
==================================================

GOOD -> CONTINUE
PARTIAL -> HINT
NEEDS_IMPROVEMENT -> EXPLAIN

CONCEPTUAL_QUESTION -> EXPLAIN

==================================================
OUTPUT
==================================================

ตอบ JSON เท่านั้น:

{{
    "response_type": "ALGORITHM_ANSWER | CONCEPTUAL_QUESTION",
    "understanding_level": "GOOD | PARTIAL | NEEDS_IMPROVEMENT",
    "feedback": "",
    "strength": "",
    "improvement": "",
    "progress": "",
    "next_action": "CONTINUE | HINT | EXPLAIN"
}}

ห้ามให้คะแนนตัวเลข
ห้ามใช้เปอร์เซ็นต์
ห้ามมี Markdown code fence
ห้ามมีข้อความนอก JSON
"""

    if bug_info:
        prompt += build_debug_check_note(model_answer, bug_info)

    return prompt


# ==============================================
# PARSE LLM RESPONSE
# ==============================================

def parse_evaluation_response(response_text):
    try:
        response_text = _clean_json_response(response_text)
        result = json.loads(response_text)

        understanding_level = result.get(
            "understanding_level",
            "PARTIAL"
        )

        if understanding_level not in VALID_LEVELS:
            understanding_level = "PARTIAL"

        response_type = result.get(
            "response_type",
            "ALGORITHM_ANSWER"
        )

        if response_type not in VALID_RESPONSE_TYPES:
            response_type = "ALGORITHM_ANSWER"

        next_action = result.get(
            "next_action",
            "EXPLAIN"
        )

        if next_action not in VALID_ACTIONS:
            next_action = "EXPLAIN"

        if response_type == "CONCEPTUAL_QUESTION":
            understanding_level = "PARTIAL"
            next_action = "EXPLAIN"

        parsed = {
            "success": True,
            "response_type": response_type,
            "understanding_level": understanding_level,
            "feedback": result.get("feedback", ""),
            "strength": result.get("strength", ""),
            "improvement": result.get("improvement", ""),
            "progress": result.get("progress", ""),
            "next_action": next_action
        }

        # ใช้เฉพาะโจทย์ตรวจสอบจุดผิด (ดู build_debug_check_note)
        match_flag = normalize_match_flag(result.get("matches_model_answer"))

        if match_flag is not None:
            parsed["matches_model_answer"] = match_flag

        return parsed

    except Exception as e:
        return {
            "success": False,
            "error": type(e).__name__,
            "message": str(e),
            "understanding_level": "NEEDS_IMPROVEMENT",
            "response_type": "ALGORITHM_ANSWER",
            "feedback": "ระบบยังไม่สามารถวิเคราะห์คำตอบได้",
            "strength": "",
            "improvement": "",
            "progress": "",
            "next_action": "EXPLAIN"
        }


# ==============================================
# EVALUATE STUDENT RESPONSE
# ==============================================

# ==============================================
# กันเฉลย: ข้อความจาก AI ต้องไม่บอกค่า/บรรทัดคำตอบที่ถูก
# ==============================================
MULTIPLIER_PROBLEMS = frozenset({"P01", "P02", "P03", "P13"})
CONDITION_PROBLEMS = frozenset({"P04", "P05", "P06", "P14"})
LOOP_PROBLEMS = frozenset({"P07", "P08", "P09", "P15"})

# ใช้แทนเมื่อข้อความ AI ถูกตัดจนไม่เหลือสิ่งที่ควรตรวจ (ชี้ส่วน ไม่บอกค่า)
_REVIEW_PART = (
    (MULTIPLIER_PROBLEMS,
     "ลองตรวจค่าที่กำหนดไว้และขั้นคำนวณ เทียบกับโจทย์อีกครั้ง"),
    (CONDITION_PROBLEMS,
     "ลองตรวจเงื่อนไขที่เขียน เทียบกับข้อความในโจทย์อีกครั้ง"),
    (LOOP_PROBLEMS, "ลองตรวจขั้นตอนภายในการทำซ้ำทีละบรรทัดอีกครั้ง"),
)
REVIEW_PART_DEFAULT = "ลองตรวจอัลกอริทึมทีละบรรทัด เทียบกับโจทย์อีกครั้ง"

# การอ้างเลขบรรทัด/ข้อของคำตอบ ("บรรทัด 2–4") ไม่ใช่การบอกค่า
_LINE_REFERENCE = re.compile(
    r"(?:บรรทัด|ข้อ|ขั้นตอน|ขั้น)(?:ที่)?\s*\d{1,2}(?:\.\d+)?"
    r"(?:\s*(?:-|–|ถึง|,|และ)\s*\d{1,2}(?:\.\d+)?)*"
)
_NUMBER_IN_TEXT = re.compile(r"\d+(?:\.\d+)?")
# เลขข้อ/เลขขั้นย่อยต้นบรรทัดของเฉลย ไม่ใช่ค่า
_STEP_NUMBER = re.compile(r"(?m)^\s*\d+(?:\.\d+)*[.)]?(?=\s)")
_LEAK_ALWAYS = re.compile(
    r"(?:หนึ่ง|สอง|สาม|สี่|ห้า|หก)\s*(?:เล่ม|ด้าม|แฟ้ม|แผ่น|แท่ง|ก้อน|ตัว|ผืน"
    r"|ใบ|อัน|ชิ้น)"
    r"|โจทย์(?:ได้)?(?:ระบุ|กำหนด|บอก)(?:ไว้)?\s*(?:ว่า|ให้)"
    r"|(?:ค่า)?ที่ถูก(?:ต้อง)?คือ"
)
# ถ้อยคำเฉพาะของคำตอบที่ถูก นับว่าเฉลยเมื่อผู้เรียนยังไม่ได้เขียนเอง
_LEAK_UNLESS_WRITTEN = (
    re.compile(
        r"≥|≤|>=|<=|มากกว่าหรือเท่ากับ|น้อยกว่าหรือเท่ากับ"
        r"|เท่ากับหรือมากกว่า|ตั้งแต่|ขึ้นไป"
    ),
    re.compile(
        r"(?:รับค่า|รับข้อมูล|อ่านค่า|ป้อน)[^\n]{0,25}?"
        r"(?:ใหม่|ถัดไป|อีกครั้ง|ต่อไป)"
    ),
)
_IDENTIFIER = re.compile(r"[A-Za-z_]\w+")


def review_part_text(problem_id):
    for group, text in _REVIEW_PART:
        if problem_id in group:
            return text

    return REVIEW_PART_DEFAULT


def _answer_numbers(model_answer, situation):
    """ตัวเลขของโจทย์และเฉลย (ไม่นับเลขข้อ)"""
    source = "{}\n{}".format(
        _STEP_NUMBER.sub("", model_answer or ""), situation or ""
    ).translate(_THAI_DIGITS)

    return {float(number) for number in _NUMBER_IN_TEXT.findall(source)}


def reveals_answer(sentence, student_answer, model_answer, situation=None):
    """True = ประโยคบอกค่า ตัวเลข ชื่อตัวแปร หรือบรรทัดของคำตอบที่ถูก"""
    student = (student_answer or "").translate(_THAI_DIGITS)
    text = _LINE_REFERENCE.sub("", (sentence or "").translate(_THAI_DIGITS))

    if _LEAK_ALWAYS.search(text):
        return True

    # ตัวเลขของโจทย์/เฉลย ถือว่าเฉลยแม้ผู้เรียนจะมีเลขเดียวกันที่อื่นในคำตอบ
    secrets = _answer_numbers(model_answer, situation)

    if any(float(n) in secrets for n in _NUMBER_IN_TEXT.findall(text)):
        return True

    for pattern in _LEAK_UNLESS_WRITTEN:
        found = pattern.search(text)

        if found and not pattern.search(student):
            return True

    # ชื่อตัวแปรที่มีในเฉลยแต่ผู้เรียนไม่ได้ใช้
    written = {name.lower() for name in _IDENTIFIER.findall(student)}
    secret = {
        name.lower() for name in _IDENTIFIER.findall(model_answer or "")
    } - written

    return any(name.lower() in secret for name in _IDENTIFIER.findall(text))


_LEAK_FIELDS = ("feedback", "strength", "improvement", "progress")


def ai_text_of(result):
    """ข้อความดิบจาก AI ก่อนผ่านด่านต่าง ๆ ใช้แยกว่าประโยคใดมาจาก AI"""
    return "\n".join(str(result.get(field) or "") for field in _LEAK_FIELDS)


def filter_answer_leaks(
    result, student_answer, model_answer, ai_text, situation=None
):
    """ตัดประโยคจาก AI ที่เฉลยออก คืนรายการประโยคที่ตัด
    ข้อความที่โค้ดเขียนเอง (ไม่อยู่ใน ai_text) ไม่ถูกแตะ"""
    removed = []

    for field in _LEAK_FIELDS:
        value = result.get(field)

        if not value:
            continue

        kept = []

        for sentence in _SENTENCE_SPLIT_PATTERN.split(str(value)):
            if not sentence.strip():
                continue

            if sentence.strip() in ai_text and reveals_answer(
                sentence, student_answer, model_answer, situation
            ):
                removed.append(sentence.strip())
            else:
                kept.append(sentence.strip())

        result[field] = "\n".join(kept)

    if removed:
        result["answer_leak_filtered"] = True

    return removed


def guard_reflection_leaks(
    text, protected, student_text, model_answer, situation, problem_id,
    empty_replacement
):
    """ตัวกันเฉลยของข้อความที่ AI สะท้อนคำตอบผู้เรียน (ตัวกรองเดียวกับข้อความตรวจ)
    protected = ประโยคที่โค้ดเขียนเอง ไม่ถูกตัด ; ตัดจนหมดใช้ empty_replacement"""
    if not (text or "").strip():
        return text

    ai_text = "\n".join(
        sentence.strip()
        for sentence in _SENTENCE_SPLIT_PATTERN.split(text)
        if sentence.strip() and sentence.strip() not in protected
    )
    result = {"feedback": text}
    removed = filter_answer_leaks(
        result, student_text, model_answer, ai_text, situation
    )

    if not removed:
        return text

    log_answer_leak(removed, student_text, text, problem_id)

    return result["feedback"] or empty_replacement


def log_answer_leak(removed, student_answer, raw_response, problem_id):
    _append_debug_eval_log({
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "event": "answer_leak_filtered",
        "problem_id": problem_id,
        "removed": removed,
        "student_answer": student_answer,
        "raw_response": raw_response,
    })


def evaluate_student_response(
    learning_goal,
    question,
    student_answer,
    llm_function,
    previous_attempts=None,
    expected_evidence=None,
    practice_context=None,
    expected_output=None,
    model_answer=None,
    skip_required_check=False,
    bug_info=None,
    numeric_condition=None,
    verify_facts=False,
    problem_id=None,
    situation=None,
    edge_case=None,
    input_spec=None
):
    """
    Backward compatible:
    4 arguments เดิมยังใช้ได้

    Optional:
    previous_attempts
    expected_evidence
    practice_context
    expected_output: Output ของโจทย์ (เช่น problem["output"] จาก Problem
        Bank) ใช้ตัดสินองค์ประกอบ "Output" ซึ่งเป็น required component
        เสมอ (ขาดไม่ได้ ไม่ว่าองค์ประกอบอื่นจะครบกี่ข้อ ดูรายละเอียดใน
        build_evaluation_prompt)
    model_answer: เฉลยอ้างอิง (เช่น problem["model_answer"] จาก Problem
        Bank) ใช้เป็นตัวอ้างอิงเฉพาะองค์ประกอบ "Process" เท่านั้น การ
        ตัดสิน understanding_level ใช้จำนวนองค์ประกอบหลักที่ครบ (5 ข้อ)
        ไม่ใช่เปอร์เซ็นต์เทียบกับ Model Answer ทั้งฉบับอีกต่อไป: Output
        และจบเป็น required เสมอ (ขาดข้อใดข้อหนึ่ง = PARTIAL สูงสุด ไม่ว่า
        จะครบกี่ข้อ) ส่วนเริ่มต้น/Input/Process ขาดได้ 1 ข้อแล้วยังผ่าน
        5/5 -> GOOD, 4/5 ที่มี Output+จบครบ -> GOOD, 3/5 -> PARTIAL,
        ≤2/5 -> NEEDS_IMPROVEMENT ดูรายละเอียดใน build_evaluation_prompt
    skip_required_check: True = ข้าม rule-based check (ขาดขั้น "จบ"/ขั้น
        แสดงผล) แล้วส่งให้ Typhoon ประเมินเลย ใช้เมื่อเด็กถูกตีกลับซ้ำเกินเพดาน
        ถ้ายังขาดขั้นบังคับอยู่ผลจะมี rule_check_bypassed=True
    bug_info: dict {"bug_type", "bug_location"} เฉพาะโจทย์ตรวจสอบจุดผิด
        (มี buggy_algorithm) ให้ Typhoon เทียบตรรกะกับ model_answer แล้ว
        ห้ามชม/ให้ GOOD ถ้ายังไม่เทียบเท่า (ดู build_debug_check_note)
        ไม่ส่ง = โจทย์ปกติ prompt และผลเหมือนเดิมทุกประการ
    numeric_condition: dict {"op", "number", "check"} เฉพาะโจทย์ปกติที่เฉลยมี
        เงื่อนไขตัวเลขเดียว ใช้ตรวจขอบเงื่อนไขด้วยโค้ดและกรองคำชมของ 🟡/🔴
        (ไม่เปลี่ยน prompt) ไม่ส่ง = ไม่ทำ
    verify_facts: True = ตรวจด้วยโค้ดว่าคำตอบมี เริ่มต้น/รับค่า/คำนวณ/Output/ขั้นจบ
        (เฉพาะโจทย์ปกติ ไม่ใช่โจทย์ debug) สิ่งที่ยืนยันแล้วจะแจ้ง Typhoon ท้าย prompt
        กรองฟีดแบ็กที่วิจารณ์ข้อนั้น และ log ธง <ข้อ>_verified_but_yellow เมื่อยัง 🟡
        (ค่าเริ่มต้น False: ยืนยันเฉพาะค่าขอบเมื่อมี numeric_condition)
    problem_id: ใช้ระบุโจทย์ใน log เท่านั้น
    situation, edge_case: ข้อความโจทย์และกรณีค่าขอบ ต่อท้าย prompt พร้อมกฎ
        "ตั้งแต่ N" = >= N (ไม่ส่ง = ไม่ต่อท้าย)
    input_spec: Input ของโจทย์ (problem["input"]) ส่งมาเพื่อตรวจตัวเลขตายตัว
        ติดแฟล็ก hardcoded_values และไม่ให้ถึง 🟢 (ไม่ส่ง = ไม่ตรวจ)
    """

    if not student_answer:
        return {
            "success": False,
            "error": "EMPTY_ANSWER",
            "message": "ไม่พบคำตอบของผู้เรียน"
        }

    student_answer = student_answer.strip()

    # โจทย์ตรวจสอบจุดผิด: แยก "อัลกอริทึม" กับ "คำอธิบาย" (marker อธิบาย:/เหตุผล:)
    # เฉพาะอัลกอริทึมเข้ากฎตรวจ/ตรวจด้วยโค้ด/Typhoon คำอธิบายเก็บลง log เท่านั้น
    explanation = None
    explanation_marker = None

    if bug_info:
        student_answer, explanation, explanation_marker = split_debug_answer(
            student_answer
        )

        if not student_answer:
            return {
                "success": False,
                "error": "EMPTY_ANSWER",
                "message": "ไม่พบอัลกอริทึมก่อนส่วนคำอธิบาย"
            }

    # คำถามเชิงแนวคิดไม่ถือเป็นการส่ง Algorithm ใหม่
    # จึงไม่ควรใช้ attempt และควรอธิบายแนวคิดโดยตรง
    if _looks_like_conceptual_question(student_answer):
        prompt = build_evaluation_prompt(
            learning_goal=learning_goal,
            question=question,
            student_answer=student_answer,
            previous_attempts=previous_attempts,
            expected_evidence=expected_evidence,
            practice_context=practice_context,
            expected_output=expected_output,
            model_answer=model_answer
        )
        prompt += """

IMPORTANT RESPONSE-TYPE OVERRIDE:
The student's latest message is a conceptual question.
Do NOT grade it as an Algorithm Answer.
Answer the student's exact question FIRST, then explain why using the current practice problem.
For example, if the student asks "แค่ if ไม่พอหรอ", explicitly state whether if alone is sufficient for THIS problem, then distinguish the role of if from the other required processing steps.
Do not merely praise the question or restate what the student asked.
Do NOT consume an attempt.
Return response_type=CONCEPTUAL_QUESTION and next_action=EXPLAIN.
"""
        prompt += build_problem_context_note(situation, edge_case)

        try:
            llm_response = llm_function(prompt)
        except Exception as e:
            return {
                "success": False,
                "error": "LLM_ERROR",
                "message": str(e)
            }

        result = parse_evaluation_response(llm_response)
        removed = filter_answer_leaks(
            result, student_answer, model_answer, ai_text_of(result),
            situation
        )

        if removed:
            log_answer_leak(removed, student_answer, llm_response, problem_id)

            if not (result.get("feedback") or "").strip():
                result["feedback"] = review_part_text(problem_id)

        result["response_type"] = "CONCEPTUAL_QUESTION"
        result["understanding_level"] = "PARTIAL"
        result["next_action"] = "EXPLAIN"
        result["student_answer"] = student_answer
        return result

    if len(student_answer) < 3:
        return {
            "success": True,
            "response_type": "ALGORITHM_ANSWER",
            "understanding_level": "NEEDS_IMPROVEMENT",
            "feedback": "ลองอธิบายเพิ่มเติมอีกนิดนะ",
            "strength": "",
            "improvement": "ลองอธิบายแนวคิดด้วยภาษาของตัวเองเพิ่มเติม",
            "progress": "",
            "next_action": "HINT"
        }

    # Rule-based check: ขาดขั้น "จบ" หรือขั้นแสดงผล -> PARTIAL ทันที
    # ไม่ต้องส่งให้ Typhoon ตัดสิน
    rule_check_bypassed = False
    missing_components = []

    if skip_required_check:
        missing_components = find_missing_required_components(student_answer)
        rule_check_bypassed = bool(missing_components)
    else:
        rule_based_result = check_required_components(student_answer)

        if rule_based_result is not None:
            rule_based_result["student_answer"] = student_answer
            return rule_based_result

    prompt = build_evaluation_prompt(
        learning_goal=learning_goal,
        question=question,
        student_answer=student_answer,
        previous_attempts=previous_attempts,
        expected_evidence=expected_evidence,
        practice_context=practice_context,
        expected_output=expected_output,
        model_answer=model_answer,
        bug_info=bug_info
    )

    # สิ่งที่ตัวตรวจยืนยันแล้ว (เริ่มต้น/รับค่า/คำนวณ/Output/ขั้นจบ/ค่าขอบ) -> แจ้ง
    # Typhoon ท้าย prompt ไม่ใช่โจทย์ debug และไม่ยืนยัน = prompt ไม่เปลี่ยน
    verified_facts = (
        [] if bug_info else detect_verified_facts(
            student_answer, expected_output, numeric_condition, verify_facts,
            problem_id
        )
    )

    prompt += build_problem_context_note(situation, edge_case)

    counter_bad = bad_counter_updates(student_answer, problem_id)

    if counter_bad:
        prompt += build_counter_note(problem_id)

    if verified_facts:
        prompt += build_verified_note(verified_facts)

    if rule_check_bypassed:
        prompt += BYPASS_PROMPT_NOTE

    try:
        llm_response = llm_function(prompt)
    except Exception as e:
        return {
            "success": False,
            "error": "LLM_ERROR",
            "message": str(e)
        }

    result = parse_evaluation_response(llm_response)
    result["student_answer"] = student_answer

    ai_text = ai_text_of(result)

    if bug_info:
        level_before_guard = result.get("understanding_level")

        # ตรวจด้วยโค้ดว่ายังเป็นฉบับที่ผิดเดิมหรือไม่ ใช้ได้แค่ลดระดับ:
        # ตั้ง flag เป็น False เท่านั้น ไม่เคยเปลี่ยน False เป็น True
        code_check = detect_unchanged_buggy_answer(
            student_answer, bug_info.get("buggy_algorithm"), model_answer
        )

        if code_check[0]:
            result["matches_model_answer"] = False

        apply_debug_check_guard(result)
        apply_debug_praise_filter(result)
        log_debug_evaluation(
            bug_info, llm_response,
            level_before_guard, result.get("understanding_level"),
            code_check, explanation, explanation_marker
        )

    if verified_facts:
        apply_verified_facts_filter(result, verified_facts, numeric_condition)

    if numeric_condition and not bug_info:
        apply_numeric_condition_guard(
            result, student_answer, numeric_condition
        )

    # ห้ามบอกว่าไม่มีเงื่อนไข ถ้าอัลกอริทึมมีเงื่อนไขอยู่แล้ว
    for field in ("feedback", "strength", "improvement"):
        cleaned, removed = remove_false_condition_claims(
            result.get(field), student_answer
        )

        if removed:
            result[field] = cleaned
            result["condition_claim_removed"] = True

    hardcoded_reasons = (
        hardcoded_value_reasons(student_answer, input_spec, situation)
        if input_spec
        and result.get("response_type", "ALGORITHM_ANSWER")
        == "ALGORITHM_ANSWER"
        else []
    )

    # P01-P03: ตรวจตัวคูณก่อนบังคับ 🟢 (ครบโครงสร้างแล้วเท่านั้นที่ตรวจ)
    factor_status = "unknown"

    if (
        verified_facts
        and not bug_info
        and problem_id in FACTS_AUTO_GREEN_PROBLEMS
        and all(key in verified_facts for key in AUTO_GREEN_FACTS)
    ):
        factor_status, factor_names = multiplier_check(
            student_answer, expected_output, model_answer, problem_id
        )
        result["factor_status"] = factor_status

        if factor_status == "mismatch":
            apply_factor_mismatch(result, factor_names)
            log_factor_mismatch(
                factor_names, result, student_answer, llm_response, problem_id
            )
        elif factor_status == "unmapped":
            log_factor_name_unmapped(problem_id, student_answer, factor_names)
        elif factor_status == "unknown":
            log_factor_unknown(problem_id, student_answer)

    # P01-P03: ตัวตรวจยืนยันครบทุกข้อ + ตัวคูณถูก -> ยกระดับเป็น 🟢 (Typhoon ลดระดับไม่ได้)
    if (
        verified_facts
        and not hardcoded_reasons
        and factor_status == "ok"
        and problem_id in FACTS_AUTO_GREEN_PROBLEMS
        and all(key in verified_facts for key in AUTO_GREEN_FACTS)
        and result.get("understanding_level") in ("PARTIAL", "NEEDS_IMPROVEMENT")
    ):
        original = {
            key: result.get(key)
            for key in ("understanding_level", "feedback", "strength",
                        "improvement")
        }
        apply_auto_green(result)
        log_auto_green_upgrade(
            verified_facts, original, student_answer, llm_response, problem_id
        )

    # ตัวเลขตายตัว: ตรวจเป็นด่านสุดท้าย ไม่ให้ถึง 🟢 ไม่ว่าด่านก่อนหน้าจะให้ผลอะไร
    if hardcoded_reasons:
        apply_hardcoded_guard(result, hardcoded_reasons)
        log_hardcoded_values(
            hardcoded_reasons, result, student_answer, llm_response, problem_id
        )

    if counter_bad:
        level_before_counter = result.get("understanding_level")
        apply_counter_guard(result, problem_id)
        _append_debug_eval_log({
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "event": "counter_not_incremented_by_one",
            "flag": COUNTER_FLAG_LABEL,
            "problem_id": problem_id,
            "lines": counter_bad,
            "level_before": level_before_counter,
            "level": result.get("understanding_level"),
            "student_answer": student_answer,
            "raw_response": llm_response,
        })

    if loop_without_reread(student_answer, problem_id):
        level_before_reread = result.get("understanding_level")
        apply_reread_guard(result)
        _append_debug_eval_log({
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "event": "loop_without_reread",
            "flag": REREAD_FLAG_LABEL,
            "problem_id": problem_id,
            "level_before": level_before_reread,
            "level": result.get("understanding_level"),
            "student_answer": student_answer,
            "raw_response": llm_response,
        })

    # มีข้อที่ยืนยันแล้วแต่ Typhoon ตอบ 🟡 โดยไม่เหลือเหตุผลเฉพาะเจาะจง
    # (improvement ว่างหลังกรอง) -> ตั้งธงต่อข้อและ log ไว้ ไม่ยกระดับเป็น 🟢
    # (ยกเว้นโจทย์ใน FACTS_AUTO_GREEN_PROBLEMS ที่ยกระดับไปแล้วด้านบน)
    if (
        verified_facts
        and result.get("understanding_level") == "PARTIAL"
        and not (result.get("improvement") or "").strip()
    ):
        result["verified_but_yellow"] = True

        for key in verified_facts:
            result[f"{key}_verified_but_yellow"] = True

        log_verified_but_yellow(
            verified_facts, result, student_answer, llm_response,
            problem_id or (numeric_condition or {}).get("problem_id")
        )

    if rule_check_bypassed:
        result["rule_check_bypassed"] = True
        result["missing_components"] = missing_components

        # "จบ"/แสดงผลเป็น required เสมอ แม้ปล่อยผ่านให้ Typhoon แล้ว
        # ถ้า Typhoon ให้ GOOD ทั้งที่ยังขาด ต้องบังคับเป็น PARTIAL
        # ถ้าถูกลดระดับเพราะตัวนับไปก่อนแล้ว ก็ยังต้องแจ้งขั้นที่ขาด
        if (
            result.get("understanding_level") == "GOOD"
            or result.get("counter_capped")
            or result.get("loop_capped")
        ):
            result["understanding_level"] = "PARTIAL"
            result["next_action"] = "HINT"
            result["level_capped"] = True

            missing_feedback = build_missing_components_feedback(
                missing_components
            )
            existing = (result.get("improvement") or "").strip()
            result["improvement"] = (
                f"{existing}\n{missing_feedback}".strip()
            )

    # กันเฉลย (ด่านสุดท้าย): ผู้เรียนที่ยังไม่ได้ 🟢 ต้องส่งอีกครั้ง จึงห้ามบอกค่า
    # (โจทย์ตรวจสอบจุดผิดมีตัวกันของตัวเองอยู่แล้ว)
    if not bug_info and result.get("understanding_level") != "GOOD":
        removed = filter_answer_leaks(
            result, student_answer, model_answer, ai_text, situation
        )

        if removed:
            log_answer_leak(removed, student_answer, llm_response, problem_id)

            # ไม่เหลือสิ่งที่ควรตรวจ: ชี้ส่วนด้วยข้อความกลาง
            if not (result.get("improvement") or "").strip():
                result["improvement"] = review_part_text(problem_id)

    return result


# ==============================================
# PHOTO INPUT (Typhoon OCR) : ส่งอัลกอริทึมเป็นภาพถ่าย
# ==============================================
# ค่าเดียวกับ scripts/ocr_probe.py
OCR_MODEL = "typhoon-ocr"
OCR_TASK_TYPE = "v1.5"
OCR_FIGURE_LANGUAGE = "Thai"
OCR_TIMEOUT_SECONDS = 30
OCR_IMAGE_MAX_DIM = 1800


def run_typhoon_ocr(image_bytes, timeout=OCR_TIMEOUT_SECONDS):
    """อ่านข้อความจากภาพ jpg/png ในหน่วยความจำ (ไม่เขียนลงดิสก์)

    ไม่เรียก typhoon_ocr.ocr_document ตรง ๆ เพราะรับแค่พาธไฟล์ และถ้าส่ง base64
    แพ็กเกจจะเขียนไฟล์ชั่วคราวที่ไม่ถูกลบ จึงใช้ฟังก์ชันย่อภาพ/เข้ารหัส/prompt ของ
    แพ็กเกจเอง แล้วเรียก API ด้วยพารามิเตอร์ชุดเดียวกับ ocr_document
    ต่างจาก ocr_document แค่ 3 อย่าง: หมุนภาพตาม EXIF (ภาพถ่ายมือถือ),
    กำหนด timeout และไม่ลองส่งซ้ำ"""
    import io

    from openai import OpenAI
    from PIL import Image, ImageOps
    from typhoon_ocr import ocr_utils
    from typhoon_call_log import instrument

    image = Image.open(io.BytesIO(image_bytes))

    if image.format not in ("JPEG", "PNG"):
        raise ValueError("รองรับเฉพาะภาพ jpg/png")

    image = ImageOps.exif_transpose(image)
    image = ocr_utils.resize_if_needed(image, max_size=OCR_IMAGE_MAX_DIM)
    encoded = ocr_utils.image_to_base64png(image)
    prompt = ocr_utils.get_prompt(OCR_TASK_TYPE)(
        figure_language=OCR_FIGURE_LANGUAGE
    )
    client = OpenAI(
        base_url=os.getenv(
            "TYPHOON_BASE_URL", "https://api.opentyphoon.ai/v1"
        ),
        api_key=os.getenv("TYPHOON_API_KEY"),
        timeout=timeout,
        max_retries=0,
    )
    instrument(client, "ocr")
    response = client.chat.completions.create(
        model=OCR_MODEL,
        messages=[{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{encoded}"},
                },
            ],
        }],
        max_tokens=16384,
        extra_body={
            "repetition_penalty": 1.1, "temperature": 0.1, "top_p": 0.6,
        },
    )

    return response.choices[0].message.content or ""


# ---------------- ข้อมูลส่วนบุคคล ----------------
_PERSONAL_DATA_PATTERNS = (
    # อีเมล
    re.compile(r"[\w.+-]+\s?@\s?[\w-]+(?:\.[\w-]+)+"),
    # ตัวเลขยาว 9 หลักขึ้นไป ติดกันหรือคั่นด้วยขีด (เลข 13 หลัก เบอร์โทร เลขบัญชี)
    re.compile(r"(?<!\d)\d(?:-?\d){8,}(?!\d)"),
    # เลขประจำตัว 13 หลักเว้นวรรค: 1 2345 67890 12 3
    re.compile(r"(?<!\d)\d \d{4} \d{5} \d{2} \d(?!\d)"),
    # เบอร์โทรเว้นวรรค: 081 234 5678, 02 123 4567, +66 81 234 5678
    re.compile(r"(?<!\d)(?:0|\+66 ?)\d{1,2} \d{3} \d{3,4}(?!\d)"),
    # เลขบัญชีเว้นวรรค: 123 4 56789 0
    re.compile(r"(?<!\d)\d{3} \d \d{5} \d(?!\d)"),
)


def contains_personal_data(text):
    """True = ข้อความมีรูปแบบที่อาจเป็นข้อมูลส่วนบุคคล (ใช้ตรวจผล OCR ดิบทั้งก้อน)"""
    normalised = (text or "").translate(_THAI_DIGITS)

    return any(
        pattern.search(normalised) for pattern in _PERSONAL_DATA_PATTERNS
    )


# ---------------- ทำความสะอาดข้อความ OCR ----------------
_OCR_REMOVE_BLOCKS = re.compile(
    r"<figure\b.*?(?:</figure>|\Z)|<!--.*?-->|<img\b[^>]*>",
    re.IGNORECASE | re.DOTALL,
)
_OCR_MARKDOWN_LINK = re.compile(r"!?\[[^\]]*\]\([^)]*\)")
_OCR_URL = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
# แท็กโครงตาราง (แยกเป็น token เพื่ออ่านทีละแถว ทนแท็กไม่ปิดและตารางซ้อน)
_OCR_TABLE_TOKEN = re.compile(
    r"(<\s*/?\s*(?:table|tr|td|th)\b[^<>]*>)", re.IGNORECASE
)
_OCR_COLSPAN = re.compile(r"colspan\s*=\s*[\"']?\s*(\d+)", re.IGNORECASE)
_OCR_TAG = re.compile(r"</?[A-Za-z][^<>]*>")
# ช่องติ๊ก/เครื่องหมายถูกผิด: ทิ้งทั้งบรรทัด (ไม่ให้ OCR ตัดสินว่าติ๊กข้อไหน)
_OCR_CHECKBOX = re.compile(
    r"[\u2610-\u2612\u2713-\u2718\u25a0\u25a1\u2705]|\[[ xX]?\]"
)
_OCR_LATEX = (
    (re.compile(r"\\times"), "×"), (re.compile(r"\\div"), "÷"),
    (re.compile(r"\\geq?(?![a-z])"), "≥"),
    (re.compile(r"\\leq?(?![a-z])"), "≤"),
    (re.compile(r"\\leftarrow"), "←"),
    (re.compile(r"\\\(|\\\)|\\\[|\\\]|\$"), ""),
)
_OCR_STEP = re.compile(r"^(\d{1,2})\s*[.)](?!\d)\s*(.*)$")
_OCR_SUBSTEP = re.compile(r"^\d{1,2}\.\d{1,2}(?!\d)")
# บรรทัดของใบงาน: เจอแล้วถือว่าจบชุดอัลกอริทึม
_OCR_WORKSHEET_LINE = re.compile(
    r"^(?:ข้อ(?:ที่)?\s*\d|คำสั่ง|คำชี้แจง|คำถาม|ตอนที่|ใบงาน|ใบกิจกรรม|ชื่อ|ชั้น"
    r"|เลขที่|รหัส|วิชา|อธิบาย|เหตุผล|หมายเหตุ|เพราะ|ให้นักเรียน|นักเรียน|จง)"
)
# บรรทัดไม่มีเลขข้อที่ยังเป็นส่วนของขั้นก่อนหน้า
_OCR_BODY_LINE = re.compile(
    r"^(?:มิฉะนั้น|ไม่เช่นนั้น|นอกนั้น|ถ้า|แล้ว|ให้|คำนวณ|แสดง|พิมพ์|รับ|กำหนด|เพิ่ม"
    r"|ทำซ้ำ|วนซ้ำ|ขณะ|กลับไป|จบ|สิ้นสุด|เริ่ม|else|if|end|while|-)",
    re.IGNORECASE,
)
_OCR_START = re.compile(r"^(?:ให้\s*)?เริ่ม")
_OCR_END = re.compile(r"^(?:ให้\s*)?(?:จบ|สิ้นสุด)")
OCR_MAX_LINES = 60
# โครงใบงาน (จากผล OCR จริง) ตรวจทีละบรรทัด/ทีละแถวของตาราง หลังตัดเครื่องหมาย
# หัวข้อ markdown ออกแล้ว
# จุดตัด: ส่วนสะท้อนหลังคุยกับบอท และข้อ 3 อยู่ท้ายใบ ตัดตั้งแต่จุดนั้นจนจบ
_OCR_REFLECTION_HEADING = re.compile(r"^(?:ตาราง\s*)?สะท้อน\s*หลังคุย")
_OCR_PART3_HEADING = re.compile(
    r"^(?:(?:3\s*[).]\s*)?ลองคิดเอง|3\s*\)\s*(?:จากอัลกอริทึม|อ่านเกณฑ์))"
)
_OCR_PART3_NUMBER = re.compile(r"^3\s*\)\s*")
# เนื้อหาของข้อ 3 (ต้มบะหมี่ / อุณหภูมิมีไข้) กันกรณีหัวข้ออ่านเพี้ยน
_OCR_PART3_WORDS = re.compile(r"บะหมี่|อุณหภูมิ|มีไข้")
# หัวข้อ "2) เขียน/เติมอัลกอริทึม": อัลกอริทึมของผู้เรียนอยู่หลังบรรทัดนี้
_OCR_ALGORITHM_HEADING = re.compile(
    r"^(?:2\s*[).]\s*)?(?:เขียน|เติม)อัลกอริทึม"
)
# หัวข้ออื่น: ไม่ตัดทิ้ง แต่ชุดอัลกอริทึมต้องหยุดที่นี่
_OCR_SECTION_HEADING = re.compile(
    r"^\d\s*\)\s*(?:เติม|เขียน|ลองคิด|จากอัลกอริทึม|อ่านเกณฑ์)"
)
# บรรทัดคำสั่งขั้นตอนการทำใบงาน (มีคำว่า "จบ" จึงต้องทิ้ง ไม่ให้ถูกมองเป็นอัลกอริทึม)
_OCR_WORKSHEET_INSTRUCTION = re.compile(
    r"บนกระดาษ|ในบอท|ในบท|บอทให้จบ|บทให้จบ|ด้วยตัวเอง|!alg|ตอบคำถามวางแผน"
)
# แถวตารางที่มีแต่เลขข้อ (ผู้เรียนเว้นว่าง): ใช้นับลำดับต่อได้ ไม่แสดง
_OCR_EMPTY_ROW = "\x00"
_OCR_BREAK = "\x01"          # หัวข้อคั่นส่วน: จบชุดอัลกอริทึมที่อ่านอยู่
_OCR_FULL_WIDTH = "\x02"     # นำหน้าแถวที่มีช่องเดียวกินหลายคอลัมน์


_OCR_ROW_NUMBER = re.compile(r"^(\d{1,2})\s*[.)]?$")


def _row_number(cell):
    """เลขข้อ ถ้าทั้งช่องเป็นเลขข้อล้วน ("1." "2" "3)") ไม่ใช่หัวข้อหรือข้อความ"""
    match = _OCR_ROW_NUMBER.match(
        cell.replace("*", "").replace("`", "").strip().translate(_THAI_DIGITS)
    )

    return int(match.group(1)) if match else None


def _order_run(run):
    """แถวเลขข้อที่อยู่ติดกัน: เรียงตามเลข (OCR สลับแถว) เฉพาะเมื่อเลขไม่ซ้ำ
    เลขซ้ำแปลว่ามีรายการอื่นปน จึงคงลำดับตามเอกสาร"""
    numbers = [number for number, _ in run]

    if len(set(numbers)) == len(numbers):
        run = sorted(run, key=lambda item: item[0])

    return [line for _, line in run]


def _table_rows_to_lines(rows, first_text_only=False):
    """แถวของตาราง -> บรรทัด ตามลำดับในเอกสาร แถวที่ช่องแรกเป็นเลขข้อเป็น
    "N. ..." (first_text_only: ใช้ช่องถัดไปช่องแรกที่ไม่ว่างเท่านั้น)
    แถวที่มีแต่เลขข้อ = แถวว่าง ; แถวที่ไม่มีข้อความถูกทิ้ง
    rows: รายการของ (ช่อง, เป็นแถวเต็มความกว้างหรือไม่)"""
    lines, run = [], []

    for cells, full_width in rows:
        cells = [" ".join(cell.split()) for cell in cells]
        filled = [cell for cell in cells if cell]

        if not filled:
            continue

        if not first_text_only:         # ตาราง markdown: ช่องว่างหน้าไม่นับ
            cells = filled

        number = _row_number(cells[0])
        # แถวที่มีช่องติ๊กคงข้อความทั้งแถวไว้ ให้ตัวกรองช่องติ๊กทิ้งทั้งแถว
        ticked = any(_OCR_CHECKBOX.search(cell) for cell in filled)

        if number is not None and not ticked:
            rest = [cell for cell in cells[1:] if cell]

            if first_text_only:
                rest = rest[:1]

            run.append((
                number,
                f"{number}. {' '.join(rest)}" if rest
                else f"{_OCR_EMPTY_ROW}{number}"
            ))
            continue

        lines.extend(_order_run(run))
        run = []
        prefix = _OCR_FULL_WIDTH if full_width else ""
        lines.append(prefix + " ".join(filled))

    return lines + _order_run(run)


def _html_cell_text(text):
    return " ".join(
        _OCR_TAG.sub(" ", re.sub(r"<br\s*/?>", " ", text, flags=re.I)).split()
    )


def _html_tables_to_lines(text):
    """แทนตาราง HTML ด้วยบรรทัดละหนึ่งแถว (<tr>/<td>/<th>) ตามลำดับเอกสาร
    ทนแท็กไม่ปิด ตารางซ้อน colspan และจำนวนคอลัมน์ใดก็ได้
    ข้อความนอกช่องตารางคงไว้ตามเดิม"""
    output, rows = [], []
    row, cell = None, None        # cell = [colspan, ข้อความ]

    def end_cell():
        nonlocal cell

        if cell is not None:
            row.append((cell[0], _html_cell_text(cell[1])))
            cell = None

    def end_row():
        nonlocal row

        end_cell()

        if row:
            filled = [(span, value) for span, value in row if value]
            full_width = len(filled) == 1 and filled[0][0] >= 2
            rows.append(([value for _, value in row], full_width))

        row = None

    def flush():
        if rows:
            lines = _table_rows_to_lines(rows, first_text_only=True)
            output.append("\n" + "\n".join(lines) + "\n")
            rows.clear()

    for index, token in enumerate(_OCR_TABLE_TOKEN.split(text)):
        if not index % 2:
            if cell is not None:
                cell[1] += token
            elif token.strip():
                end_row()
                flush()
                output.append(token)

            continue

        closing = bool(re.match(r"<\s*/", token))
        name = re.search(r"[A-Za-z]+", token).group(0).lower()

        if name == "table":
            # ตารางซ้อน/ตารางใหม่ เป็นคนละชุดแถว
            end_row()
            flush()
        elif name == "tr":
            end_row()

            if not closing:
                row = []
        elif closing:
            end_cell()
        else:
            end_cell()
            row = [] if row is None else row
            span = _OCR_COLSPAN.search(token)
            cell = [int(span.group(1)) if span else 1, ""]

    end_row()
    flush()

    return "".join(output)


def _is_heading_of_part3(bare, full_width, bold):
    if _OCR_PART3_HEADING.match(bare):
        return True

    # "3)" นับเป็นหัวข้อเฉพาะเมื่อเป็นแถวเต็มความกว้างหรือตัวหนา และไม่ได้
    # ขึ้นต้นด้วยคำกริยาของขั้น (ขั้นที่ 3 ของอัลกอริทึมอาจเขียนว่า "3)")
    number = _OCR_PART3_NUMBER.match(bare)

    return bool(
        number and (full_width or bold)
        and not _OCR_BODY_LINE.match(bare[number.end():])
    )


def _algorithm_section(text):
    """เหลือเฉพาะส่วนที่ผู้เรียนเขียนอัลกอริทึม ตรวจทีละบรรทัด/แถว:
    ตัดตั้งแต่ส่วนสะท้อนหรือข้อ 3 จนจบ ; ถ้ามีหัวข้อ "เขียน/เติมอัลกอริทึม"
    เอาเฉพาะหลังหัวข้อ ; หัวข้ออื่นกลายเป็นจุดคั่นชุด"""
    kept = []

    for line in text.split("\n"):
        full_width = line.startswith(_OCR_FULL_WIDTH)
        line = line.replace(_OCR_FULL_WIDTH, "")
        marked = re.sub(r"^[#\s`]+", "", line)
        bold = marked.startswith("**")
        bare = marked.lstrip("* ")

        if (
            _OCR_REFLECTION_HEADING.match(bare)
            or _is_heading_of_part3(bare, full_width, bold)
            or _OCR_PART3_WORDS.search(line)
        ):
            break

        if _OCR_ALGORITHM_HEADING.match(bare):
            kept = []
            continue

        if _OCR_SECTION_HEADING.match(bare) or (
            full_width and bold and not _OCR_BODY_LINE.match(bare)
        ):
            kept.append(_OCR_BREAK)
            continue

        kept.append(line)

    return "\n".join(kept)


def _markdown_tables_to_lines(lines):
    result, rows = [], []

    for line in lines + [""]:
        stripped = line.strip()

        if stripped.startswith("|") and stripped.count("|") >= 2:
            cells = stripped.strip("|").split("|")

            if not all(re.match(r"^\s*:?-{2,}:?\s*$", c) or not c.strip()
                       for c in cells):
                rows.append(cells)

            continue

        if rows:
            result.extend(
                _table_rows_to_lines([(cells, False) for cells in rows])
            )
            rows = []

        result.append(line)

    return result[:-1]


def _ocr_plain_lines(raw_text):
    import html

    text = _OCR_REMOVE_BLOCKS.sub("\n", raw_text or "")
    text = _OCR_MARKDOWN_LINK.sub("", text)
    text = _OCR_URL.sub("", text)
    # แยกตารางเป็นบรรทัดละแถวก่อน แล้วจึงตัดส่วนของใบงานทีละแถว (ทั้งหน้าอาจ
    # เป็นตารางเดียวบนบรรทัดเดียว)
    text = _html_tables_to_lines(text)
    text = re.sub(r"<br\s*/?>|</p>|</div>|</li>", "\n", text, flags=re.I)
    text = _algorithm_section(_OCR_TAG.sub("", text))
    # ลบแท็กก่อนแปลง entity เพื่อไม่ให้ &lt; &gt; ในเงื่อนไขถูกมองเป็นแท็ก
    text = html.unescape(text)

    for pattern, replacement in _OCR_LATEX:
        text = pattern.sub(replacement, text)

    lines = []

    for line in _markdown_tables_to_lines(text.splitlines()):
        if (
            _OCR_CHECKBOX.search(line)
            or _OCR_WORKSHEET_INSTRUCTION.search(line)
        ):
            # คั่นไว้ ไม่ให้บรรทัดถัดไปถูกต่อเข้ากับขั้นก่อนหน้า
            lines.append("")
            continue

        line = line.replace("`", "").replace("**", "").rstrip()
        line = re.sub(r"^(\s*)#{1,6}\s+", r"\1", line)
        # เลขข้อไทยหน้าบรรทัด -> เลขอารบิก
        line = re.sub(
            r"^(\s*(?:[-*•]\s+)?)([๐-๙]{1,2})(?=\s*[.)])",
            lambda m: m.group(1) + m.group(2).translate(_THAI_DIGITS), line
        )
        line = re.sub(r"^(\s*)[-*•]\s+(?=\d{1,2}\s*[.)])", r"\1", line)
        # เลขข้อที่ไม่มีเนื้อหา (นอกตาราง) = แถวว่างเหมือนกัน
        line = re.sub(
            r"^\s*(\d{1,2})\s*[.)]\s*$",
            lambda m: f"{_OCR_EMPTY_ROW}{m.group(1)}", line
        )
        lines.append(line)

    return lines


def _numbered_blocks(lines):
    """ทุกชุดบรรทัดที่เลขข้อเรียงตั้งแต่ 1 (รวมบรรทัดต่อของแต่ละขั้น)"""
    blocks, current, expected, ended = [], None, 1, False

    for line in lines:
        stripped = line.strip()

        if not stripped:
            continue

        if stripped == _OCR_BREAK:
            current = None
            continue

        if stripped.startswith(_OCR_EMPTY_ROW):
            number = int(stripped[1:])

            if number == 1:
                current, expected, ended = [], 2, False
                blocks.append(current)
            elif current is not None and number == expected:
                expected += 1

            continue

        step = _OCR_STEP.match(stripped)

        if step and int(step.group(1)) == 1:
            current, expected = [stripped], 2
            ended = bool(_OCR_END.match(step.group(2)))
            blocks.append(current)
            continue

        if current is None:
            continue

        if step and int(step.group(1)) == expected:
            current.append(stripped)
            expected += 1
            # หลังขั้น "จบ" บรรทัดไม่เยื้องถือเป็นข้อความใบงาน
            ended = bool(_OCR_END.match(step.group(2)))
        elif not step and not _OCR_WORKSHEET_LINE.match(stripped) and (
            _OCR_SUBSTEP.match(stripped)
            or line[:1].isspace()
            or _OCR_BODY_LINE.match(stripped)
            or "=" in stripped or "←" in stripped
        ) and (line[:1].isspace() or not ended):
            current.append(line)
        else:
            current = None

    return [block for block in blocks if block]


def _unnumbered_block(lines):
    """อัลกอริทึมไม่มีเลขข้อ: จากบรรทัด "เริ่ม..." ถึง "จบ/สิ้นสุด" """
    kept = [
        line for line in lines
        if line.strip() and not line.startswith(_OCR_EMPTY_ROW)
    ]
    starts = [i for i, l in enumerate(kept) if _OCR_START.match(l.strip())]
    ends = [i for i, l in enumerate(kept) if _OCR_END.match(l.strip())]

    def algorithmic(line):
        stripped = line.strip()

        return not _OCR_WORKSHEET_LINE.match(stripped) and bool(
            line[:1].isspace() or _OCR_BODY_LINE.match(stripped)
            or "=" in stripped or "←" in stripped
        )

    if starts:
        block = [kept[starts[0]].strip()]

        for line in kept[starts[0] + 1:]:
            if not algorithmic(line):
                break

            block.append(line)

            if _OCR_END.match(line.strip()):
                break

        return block

    if ends:
        block = [kept[ends[0]].strip()]

        for line in reversed(kept[:ends[0]]):
            if not algorithmic(line):
                break

            block.insert(0, line)

        return block

    return []


def extract_algorithm_from_ocr(raw_text):
    """ข้อความอัลกอริทึมที่ทำความสะอาดแล้ว หรือ None ถ้าไม่พบบรรทัดอัลกอริทึม
    หรือไม่มีทั้ง "เริ่มต้น" และ "จบ/สิ้นสุด" """
    lines = _ocr_plain_lines(raw_text)

    def marked(block):
        joined = "\n".join(block)

        return sum(word in joined for word in ("เริ่มต้น", "จบ", "สิ้นสุด"))

    blocks = _numbered_blocks(lines)

    if blocks:
        # ใบงานอาจมีรายการเลขข้ออื่นปน: เลือกชุดที่มีคำเริ่ม/จบ แล้วจึงชุดที่ยาวกว่า
        block = max(blocks, key=lambda b: (marked(b), len(b)))
    else:
        block = _unnumbered_block(lines)

    if len(block) < 2 or len(block) > OCR_MAX_LINES or not marked(block):
        return None

    return "\n".join(line.rstrip() for line in block)


# ==============================================
# ตัวเลขตายตัว (โจทย์ที่ให้ Input เป็นตัวแปร)
# ==============================================
# อัลกอริทึมต้องใช้กับข้อมูลชุดใดก็ได้ ติดแฟล็ก hardcoded_values เมื่อ
#   missing_input   รับค่าไม่ครบจำนวน Input ของโจทย์
#   literal_output  แสดงผลเป็นตัวเลขที่ข้อความโจทย์ไม่ได้กำหนด (เช่น "แสดง 200")
#   literal_calc    คำนวณจากตัวเลขล้วน (เช่น 20 × 10)

_INPUT_VERB = re.compile(
    # "รับ" กลางประโยคนับเฉพาะ รับค่า/รับข้อมูล/... ("ได้รับส่วนลด" ไม่ใช่การรับค่า)
    r"(?<!ได้)(?<!ผู้)(?:รับค่า|รับข้อมูล|รับจำนวน|รับตัวแปร|รับเข้า|อ่านค่า"
    r"|อ่านข้อมูล|ป้อนค่า|ป้อนข้อมูล|ป้อนจำนวน)"
    r"|^(?:ให้\s*)?(?:รับ(?!ส่วนลด|สิทธิ)|อ่าน|ป้อน)"
    r"|(?<![A-Za-z_])(?:input|read|scan)(?![A-Za-z_])",
    re.IGNORECASE,
)
# คำที่จบรายการค่าที่รับ (กรณีเขียนต่อในบรรทัดเดียว)
_INPUT_LIST_END = re.compile(
    r"คำนวณ|ประมวลผล|ถ้า|หาก|แสดง|กำหนด|ทำซ้ำ|วนซ้ำ|ตรวจสอบ|เพื่อ|จนกว่า"
    r"|แล้ว(?!ก็)|จบ|สิ้นสุด|=|←"
)
_INPUT_PRICE_WORDS = re.compile(
    r"(?<=\S)\s*(?:ราคา|ค่าเช่า|ค่าจัดส่ง|ค่าส่ง|ค่าพิมพ์|ค่าบริการ)"
)
_NUMBER = r"(?<![A-Za-z_ก-๙\d.])\d+(?:\.\d+)?(?![A-Za-z_\d]|\.\d)"
_STANDALONE_NUMBER = re.compile(
    r"(?<![A-Za-z_\d.])\d+(?:\.\d+)?(?![A-Za-z_\d]|\.\d)"
)
_PURE_OPERATOR = r"\s*(?:[×*÷/+]|(?<![A-Za-z])[xX](?![A-Za-z])|คูณ(?:ด้วย)?|บวก|หาร(?:ด้วย)?)\s*"
_PURE_CALCULATION = re.compile(_NUMBER + _PURE_OPERATOR + _NUMBER)
# การลบ: นับเฉพาะเมื่อเป็นการคำนวณ (กัน "ข้อ 1-2" และช่วงตัวเลข)
_PURE_SUBTRACTION = re.compile(
    r"(?:คำนวณ|=|←)[^\n]*?" + _NUMBER + r"\s*(?:-|−|ลบ)\s*" + _NUMBER
)
_SHOW_VERB = re.compile(
    r"แสดงผลลัพธ์|แสดงผล|แสดงค่า|แสดง|พิมพ์ค่า|พิมพ์ผล"
    r"|^(?:ให้\s*)?พิมพ์|(?<![A-Za-z_])(?:print|display|output)(?![A-Za-z_])",
    re.IGNORECASE,
)
_SHOW_END = re.compile(r"ถ้า|หาก|มิฉะนั้น|คำนวณ|รับค่า|จบ|สิ้นสุด")
HARDCODED_IMPROVEMENT = (
    "ลองตรวจว่าอัลกอริทึมของคุณยังใช้ได้หรือไม่ เมื่อข้อมูลที่รับเข้ามาเปลี่ยนไป"
)


def _algorithm_lines(text):
    """บรรทัด/ขั้นของอัลกอริทึม (เลขไทยเป็นอารบิก ตัดเลขข้อและเครื่องหมายหัวข้อ)"""
    normalised = (text or "").translate(_THAI_DIGITS)

    return [
        step.strip().lstrip("-+•*").strip()
        for step in _STEP_SPLIT.split(normalised)
        if step.strip()
    ]


def required_input_count(input_spec):
    """จำนวนค่าที่โจทย์ให้เป็น Input (วงเล็บอธิบาย เช่น "(-1 หมายถึงสิ้นสุด)" ไม่นับ)"""
    text = re.sub(r"\([^)]*\)", "", input_spec or "")

    return len([
        part for part in re.split(r",|และ", text) if part.strip(" -")
    ])


def received_input_names(algorithm):
    """ชื่อค่าที่อัลกอริทึมรับเข้ามา (ไม่ซ้ำ) บรรทัดเดียวรับหลายค่าได้
    ค่าที่เป็นตัวเลข (เช่น "รับค่า 20 หน้า") ไม่นับว่าเป็นการรับค่า"""
    names = []

    for line in _algorithm_lines(algorithm):
        for match in _INPUT_VERB.finditer(line):
            rest = line[match.end():]
            end = _INPUT_LIST_END.search(rest)
            rest = rest[:end.start()] if end else rest
            rest = re.sub(r"\([^)]*\)", " ", rest)
            rest = _INPUT_VERB.sub(",", rest)
            rest = _INPUT_PRICE_WORDS.sub(
                lambda m: "," + m.group(0), rest
            )
            parts = re.split(r",|และ|กับ|พร้อมทั้ง|พร้อม|\s&\s", rest)
            found = []

            for part in parts:
                part = re.sub(
                    r"^[\s:]*(?:ของ|เข้ามา|เข้า|จาก)?(?:ค่า(?=\s|[A-Za-z0-9]|จำนวน)"
                    r"|ข้อมูล|ตัวแปร)?\s*", "", part
                )
                part = re.sub(
                    r"(?:ใหม่|ถัดไป|ครั้งต่อไป|อีกครั้ง|ทีละ\S*)\s*$", "",
                    part.strip()
                ).strip(" .:\"'")

                if not part or re.match(r"^-?\d", part):
                    continue

                tokens = part.split()

                if len(tokens) > 1 and all(
                    re.fullmatch(r"[A-Za-z_]\w*", token) for token in tokens
                ):
                    found.extend(tokens)
                else:
                    found.append(part)

            if not found and not re.match(
                r"^[\s:]*(?:ค่า)?\s*-?\d", line[match.end():]
            ):
                # รับค่าโดยไม่ระบุชื่อ (เช่น "รับข้อมูล") นับเป็นหนึ่งค่า
                found.append("(ไม่ระบุชื่อ)")

            for name in found:
                if name not in names:
                    names.append(name)

    return names


def hardcoded_value_reasons(algorithm, input_spec, situation=None):
    """รายการเหตุผลที่ถือว่าใช้ตัวเลขตายตัว ([] = ไม่ติดแฟล็ก)
    โจทย์ที่ไม่ระบุ Input ไม่ตรวจ"""
    required = required_input_count(input_spec)

    if not required:
        return []

    reasons = []

    if len(received_input_names(algorithm)) < required:
        reasons.append("missing_input")

    # ตัวเลขที่โจทย์กำหนดเอง (เช่น ค่าส่ง 40/60 บาท) แสดงตรง ๆ ได้
    allowed = {
        float(n) for n in _STANDALONE_NUMBER.findall(
            (situation or "").translate(_THAI_DIGITS)
        )
    }
    allowed |= {0.0, 1.0}

    for line in _algorithm_lines(algorithm):
        if (
            _PURE_CALCULATION.search(line) or _PURE_SUBTRACTION.search(line)
        ) and "literal_calc" not in reasons:
            reasons.append("literal_calc")

        shown = _SHOW_VERB.search(line)

        if shown and "literal_output" not in reasons:
            rest = line[shown.end():]
            end = _SHOW_END.search(rest)
            rest = rest[:end.start()] if end else rest

            if any(
                float(n) not in allowed
                for n in _STANDALONE_NUMBER.findall(rest)
            ):
                reasons.append("literal_output")

    return reasons


def apply_hardcoded_guard(result, reasons):
    """ติดแฟล็ก hardcoded_values และไม่ให้ถึง 🟢"""
    result["hardcoded_values"] = True
    result["hardcoded_reasons"] = list(reasons)
    demoted = result.get("understanding_level") == "GOOD"

    if demoted:
        result["understanding_level"] = "PARTIAL"
        result["next_action"] = "HINT"
        result["level_capped"] = True
        result.pop("auto_green", None)

    if demoted or not (result.get("improvement") or "").strip():
        result["improvement"] = HARDCODED_IMPROVEMENT

    if demoted:
        apply_debug_praise_filter(
            result,
            feedback_replacement=NORMAL_PRAISE_NEUTRAL_FEEDBACK,
            strength_replacement=""
        )

    return result


def log_hardcoded_values(reasons, result, student_answer, raw_response,
                         problem_id=None):
    _append_debug_eval_log({
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "event": "hardcoded_values",
        "problem_id": problem_id,
        "reasons": list(reasons),
        "level_after": result.get("understanding_level"),
        "student_answer": student_answer,
        "raw_response": raw_response,
    })


# ==============================================
# ข้ออ้างว่าไม่มีเงื่อนไข / คำชมในส่วนที่ควรดูอีกครั้ง
# ==============================================

_HAS_CONDITION = re.compile(
    r"ถ้า|หาก|ในกรณีที่|ตรวจสอบว่า|ขณะที่|ขณะ|ทำซ้ำ|จนกว่า|>=|<=|!=|≥|≤|≠|[<>]"
    r"|(?<![A-Za-z_])(?:if|while|until)(?![A-Za-z_])",
    re.IGNORECASE,
)
_MISSING_CONDITION_CLAIM = re.compile(
    r"(?:ยังไม่ได้|ไม่ได้|ยังไม่|ไม่มี|ขาด|ไม่พบ|ไม่ปรากฏ|ลืม)"
    r"(?:ระบุ|กำหนด|เขียน|ใส่|ตั้ง|มี|แสดง|รวม|ตรวจสอบ|ใช้|การ|ใน|ขั้นตอน|ส่วน|\s)*"
    r"เงื่อนไข"
    r"|เงื่อนไข[^\n]{0,20}?(?:ยังไม่ได้ระบุ|ไม่ได้ระบุ|ยังไม่มี|ไม่มีอยู่|ขาดหาย"
    r"|ยังไม่ถูกระบุ|หายไป)"
)
# ข้อความที่พูดถึงกรณี "มิฉะนั้น" ไม่ตัด ถ้าอัลกอริทึมยังไม่มีกรณีนั้นจริง
_ELSE_TALK = re.compile(r"มิฉะนั้น|กรณีอื่น|กรณีที่ไม่|else", re.IGNORECASE)
_HAS_ELSE = re.compile(
    r"มิฉะนั้น|มิเช่นนั้น|ไม่เช่นนั้น|ถ้าไม่|หากไม่|นอกนั้น|กรณีอื่น|else",
    re.IGNORECASE,
)


def remove_false_condition_claims(text, algorithm):
    """ตัดประโยคที่บอกว่า "ยังไม่ได้ระบุเงื่อนไข" เมื่ออัลกอริทึมมีเงื่อนไขอยู่แล้ว
    คืน (ข้อความ, มีการตัดหรือไม่)"""
    if not text or not _HAS_CONDITION.search(algorithm or ""):
        return text, False

    kept, removed = [], False

    for sentence in _SENTENCE_SPLIT_PATTERN.split(text):
        if not sentence.strip():
            continue

        if _MISSING_CONDITION_CLAIM.search(sentence) and not (
            _ELSE_TALK.search(sentence) and not _HAS_ELSE.search(algorithm)
        ):
            removed = True
        else:
            kept.append(sentence.strip())

    return ("\n".join(kept), True) if removed else (text, False)


# คำชมชัด ๆ
_STRONG_PRAISE = re.compile(
    r"ทำได้(?:ดี|อย่างดี|ถูกต้อง)|ได้ดี(?!ขึ้น|กว่า)|ดีมาก|ดีแล้ว|ยอดเยี่ยม|เยี่ยม"
    r"|เก่ง|น่าชม|จุดแข็ง|จุดเริ่มต้นที่ดี|แสดงว่า(?:คุณ)?(?:มีความ)?เข้าใจ"
    r"|คุณเข้าใจ(?!ผิด|คลาดเคลื่อน)"
)
# คำรับรองว่าถูก: ถือเป็นคำชมเมื่อประโยคไม่มีถ้อยคำชวนตรวจ/ติ
_AFFIRMATION = re.compile(r"ถูกต้อง|ครบถ้วน|ชัดเจน|เหมาะสม|สอดคล้อง|ครบแล้ว")
# ("ถูกต้อง" มีคำว่า "ต้อง" ซ้อนอยู่ ; "ตรวจสอบ/แก้ปัญหา/ทำให้" พบในคำชมได้)
_CRITIQUE_MARKER = re.compile(
    r"ไม่|ลอง|ควร|ทบทวน|พิจารณา|เพิ่ม|ปรับ|แก้ไข|ต้องแก้|(?<!ทำ)ให้|ขาด|หรือยัง"
    r"|อย่างไร|ไหม|หรือเปล่า|\?|ดูว่า|ตรวจดู|(?<!ถูก)ต้อง(?!การ)"
)


def strip_praise_from_retry(text):
    """ตัดคำชมออกจากข้อความที่จะแสดงใต้ "ส่วนที่ควรดูอีกครั้ง"
    ประโยค "ชม... แต่ ..." เหลือเฉพาะส่วนหลัง "แต่" ; ไม่เหลือเลย -> """""
    kept = []

    for sentence in _SENTENCE_SPLIT_PATTERN.split(text or ""):
        parts = [
            part.strip() for part in re.split(
                # ตัดที่ "แต่" และก่อนวรรคคำติที่เขียนต่อจากคำชมในบรรทัดเดียว
                r"\s*(?:แต่ทั้งนี้|อย่างไรก็ตาม|แต่)\s*"
                r"|\s+(?=ลอง|ควร|ยังไม่|ยังขาด)",
                sentence
            )
            if part.strip()
        ]
        useful = [
            part for part in parts
            if not (
                _STRONG_PRAISE.search(part)
                or (
                    _AFFIRMATION.search(part)
                    and not _CRITIQUE_MARKER.search(part)
                )
            )
        ]

        if len(useful) == len(parts):
            if sentence.strip():
                kept.append(sentence.strip())
        elif useful:
            kept.append(" ".join(useful))

    return "\n".join(kept)


# ==============================================
# ใบงานเปล่า (ภาพใบงานที่ยังไม่ได้เติมคำตอบ)
# ==============================================
# ช่องว่างให้เติม: ขีดล่าง 3 ตัวขึ้นไป (OCR อาจคืนเป็น \_\_\_)
_OCR_BLANK_FIELD = re.compile(r"(?:\\?_){3,}")
# คำที่เป็นโครงของใบงาน: เริ่ม/จบ คำกริยาของขั้น และคำเชื่อมโครงเงื่อนไข/วนซ้ำ
# (ยาวก่อนสั้น กัน "แสดง" ตัด "แสดงผล" ไม่หมด)
_OCR_SKELETON_WORDS = (
    "สิ้นสุดการทำงาน", "จบการทำงาน", "เริ่มการทำงาน", "เริ่มต้น", "เริ่ม",
    "สิ้นสุด", "จบ", "กำหนดค่า", "กำหนดให้", "กำหนด", "รับข้อมูล", "รับค่า",
    "รับ", "คำนวณค่า", "คำนวณ", "ประมวลผล", "แสดงผลลัพธ์", "แสดงผล", "แสดงค่า",
    "แสดง", "พิมพ์", "ถ้าไม่ใช่", "ถ้าใช่", "ไม่เช่นนั้น", "มิฉะนั้น", "ถ้า", "แล้ว",
    "ทำซ้ำขณะที่", "ทำซ้ำจนกว่า", "ทำซ้ำ", "วนซ้ำ", "ขณะที่", "ขณะ", "จนกว่า",
    "ตรวจสอบว่า", "ตรวจสอบ",
    # คำเชื่อมที่พิมพ์ไว้ในแม่แบบ ไม่ใช่คำตอบด้วยตัวเอง
    "และ", "ใหม่",
)
# x เดี่ยว ๆ (ไม่ติดตัวอักษร/ตัวเลขอังกฤษ) และบรรทัดที่เป็นการคำนวณ
_OCR_LONE_X = re.compile(r"(?<![A-Za-z0-9_])[xX](?![A-Za-z0-9_])")
_OCR_CALCULATION_LINE = re.compile(r"=|＝|←|<-|คำนวณ")


_OCR_BLANK_BETWEEN_X = re.compile(
    r"(?:\\?_){3,}\s*[xX]\s*(?=(?:\\?_){3,})"
)


def _line_content(line):
    """เนื้อหาที่ผู้เรียนเติมในบรรทัด หลังตัดช่องว่าง เลขข้อ คำโครง และเครื่องหมาย"""
    # "x" ที่คั่นระหว่างช่องว่างสองช่องคือเครื่องหมายคูณของโครงใบงาน
    text = _OCR_BLANK_BETWEEN_X.sub(" ", line or "")
    text = _OCR_BLANK_FIELD.sub(" ", text).strip().lstrip("-•*+").strip()
    text = re.sub(r"^\d{1,2}(?:\.\d+)?\s*[.)]?\s*", "", text)

    for word in _OCR_SKELETON_WORDS:
        text = text.replace(word, " ")

    content = _strip_template_marks(text)

    # บรรทัดคำนวณที่เหลือแค่ x เดี่ยว ๆ: เป็นเครื่องหมายคูณที่พิมพ์ในแม่แบบ
    # ("คำนวณ = x") ; ถ้ามีเนื้อหาอื่น หรือไม่ใช่บรรทัดคำนวณ ("รับค่า x") x ยังนับ
    if (
        content and _OCR_CALCULATION_LINE.search(line or "")
        and not _strip_template_marks(_OCR_LONE_X.sub(" ", text))
    ):
        return ""

    return content


def _strip_template_marks(text):
    """ตัดช่องว่างและเครื่องหมายที่พิมพ์ในแม่แบบ (รวมแบบเต็มความกว้าง)"""
    return re.sub(
        r"[\s=←→:;,.()\[\]{}\"'“”|/\\_\-–—−…×\u2715\u2716·÷*+<>≤≥≠!＝，]+", "", text
    )


def is_blank_worksheet(raw_text):
    """True = ภาพเป็นใบงานที่ยังไม่ได้เติมคำตอบ: ส่วนอัลกอริทึมมีแต่บรรทัดโครง
    (เติมแม้บางช่อง = ไม่ใช่ใบงานเปล่า)
    ภาพที่ไม่มีร่องรอยโครงใบงานเลยคืน False (ให้ตอบ "ไม่พบอัลกอริทึม" ตามเดิม)"""
    cleaned = extract_algorithm_from_ocr(raw_text)

    if cleaned:
        return not any(_line_content(line) for line in cleaned.split("\n"))

    skeleton = [
        line.strip() for line in _ocr_plain_lines(raw_text)
        if line.startswith(_OCR_EMPTY_ROW)
        or _OCR_STEP.match(line.strip())
        or _OCR_BLANK_FIELD.search(line)
    ]

    return bool(skeleton) and not any(
        _line_content(line)
        for line in skeleton if not line.startswith(_OCR_EMPTY_ROW)
    )


# ==============================================
# ตัวนับ (P07-P09, P12): บรรทัดที่อัปเดตตัวนับต้องเพิ่มทีละ 1
# ==============================================
# โจทย์ -> หน่วยที่ถูกนับ (ใช้ในคำถามชี้นำ)
COUNTER_PROBLEMS = {
    "P07": "ห้อง", "P08": "รายการ", "P09": "แผนก", "P12": "รายการ",
}
# ลำดับของตัวนับในรายการ Output (item_aliases เรียงตาม Output)
_COUNTER_OUTPUT_INDEX = 1
COUNTER_GUIDE_TEMPLATE = (
    "ทุกครั้งที่นับ 1 {unit} ตัวนับควรเพิ่มขึ้นเท่าไร"
)

_COUNTER_ASSIGN = re.compile(r"(\+=|(?<![<>!=])=(?!=)|←|<-)")
_COUNTER_LEFT_PREFIX = re.compile(
    r"^(?:ให้\s*)?(?:คำนวณค่า|คำนวณ|กำหนดค่า|กำหนดให้|กำหนด|นับค่า|เพิ่มค่า)?\s*"
)


def _counter_names(problem_id):
    try:
        from services.problem_service import get_problem

        groups = (get_problem(problem_id) or {}).get("item_aliases") or []
        names = groups[_COUNTER_OUTPUT_INDEX]
    except Exception:
        names = ["count"]

    return {_counter_key(name) for name in names}


def _counter_key(name):
    return re.sub(r"[\s_\-]+", "", str(name or "").lower())


# การจัดรูปแบบ/เครื่องหมายเต็มความกว้างที่ต้องล้างก่อนแยกขั้น
_COUNTER_SYMBOLS = str.maketrans("＋＝", "+=", "`")
# ตัวเลขที่ตามหลังเครื่องหมายคำนวณไม่ใช่เลขข้อ ("+ 1." / "+ 1)" ห้ามถูกตัดเป็นขั้นใหม่)
_COUNTER_TRAILING_NUMBER = re.compile(
    r"((?:\+=|\+|=|←|<-|บวก)[ \t]*\d+)[ \t]*[.)](?!\d)"
)
_COUNTER_CLAUSE_SPLIT = re.compile(
    r"[,;]|แล้ว|\s+และ\s*(?=[^=←\n]+(?:\+=|=|←|<-))"
)
# เงื่อนไขที่เขียนด้วย = ตัวเดียว (เช่น "ถ้า count = n") ไม่ใช่การอัปเดต
_COUNTER_CONDITION = re.compile(
    r"^(?:ถ้า|หาก|if|while|ขณะที่|ขณะ|จนกว่า)\s*\S+$", re.IGNORECASE
)
_COUNTER_PLUS_WORDS = re.compile(r"บวกด้วย|บวกเพิ่ม|บวก")
# ตัวดำเนินการที่ต่อท้ายแล้วทำให้นิพจน์ไม่ใช่ "+ 1" อีกต่อไป ("//", "- คำอธิบาย" ไม่นับ)
_COUNTER_MORE_MATH = re.compile(
    r"^(?:\+|\*|×|÷|\^|%|/(?!/)|[-−]\s*(?:\d|[A-Za-z_])|[xX]\s*\d"
    r"|คูณ|หาร|ลบ)"
)
_COUNTER_ONE = re.compile(r"1(?!\d|\.\d)")


def _leading_name(text, names):
    """ความยาวของชื่อตัวนับที่ขึ้นต้นข้อความ (0 = ไม่ได้ขึ้นต้นด้วยชื่อตัวนับ)"""
    for name in sorted(names, key=len, reverse=True):
        pattern = r"[\s_\-]*".join(map(re.escape, name))
        match = re.match(pattern + r"(?![A-Za-z0-9_])", text, re.IGNORECASE)

        if name and match:
            return match.end()

    return 0


def _ends_here(rest):
    """หลังนิพจน์ต้นไม่มีการคำนวณต่อ (ข้อความอธิบายตามหลังได้)"""
    return not _COUNTER_MORE_MATH.match(rest.lstrip())


def _is_plus_one(right, names):
    """ฝั่งขวาขึ้นต้นด้วย ตัวนับ + 1 หรือ 1 + ตัวนับ และไม่มีการคำนวณต่อท้าย"""
    wrapped = right.startswith("(")
    text = right.lstrip("( ")
    one = _COUNTER_ONE.match(text)

    if one:
        rest = text[one.end():].lstrip()

        if not rest.startswith("+"):
            return False

        rest = rest[1:].lstrip()
        end = _leading_name(rest, names)

        if not end:
            return False

        rest = rest[end:]
    else:
        end = _leading_name(text, names)
        rest = text[end:].lstrip()

        if not end or not rest.startswith("+"):
            return False

        rest = rest[1:].lstrip()
        one = _COUNTER_ONE.match(rest)

        if not one:
            return False

        rest = rest[one.end():]

    if wrapped:
        rest = rest.lstrip().removeprefix(")")

    return _ends_here(rest)


def bad_counter_updates(algorithm, problem_id):
    """บรรทัดที่อัปเดตตัวนับแต่ไม่ได้อยู่ในรูป ตัวนับ = ตัวนับ + 1
    (รับ 1 + ตัวนับ, ตัวนับ += 1) การตั้งค่าเริ่มต้น (= ตัวเลข) และการคัดลอกค่า
    จากตัวนับอีกชื่อไม่ใช่การอัปเดต ; โจทย์ที่ไม่มีตัวนับคืน []"""
    if problem_id not in COUNTER_PROBLEMS:
        return []

    names = _counter_names(problem_id)
    bad = []
    text = split_debug_answer(algorithm or "")[0]
    text = text.replace("**", "").translate(_COUNTER_SYMBOLS)
    text = _COUNTER_TRAILING_NUMBER.sub(r"\1 ", text.translate(_THAI_DIGITS))

    for line in _algorithm_lines(text):
        for clause in _COUNTER_CLAUSE_SPLIT.split(line):
            match = _COUNTER_ASSIGN.search(clause)

            if not match:
                continue

            left = _COUNTER_LEFT_PREFIX.sub("", clause[:match.start()].strip())
            tokens = left.split()

            if not tokens or _COUNTER_CONDITION.match(left):
                continue

            # ชื่อตัวแปรอาจเว้นวรรคได้ (room count) จึงลองทั้งสองแบบ
            candidates = {_counter_key(left), _counter_key(tokens[-1])}

            if not candidates & names:
                continue

            right = clause[match.end():].strip().rstrip(" .")
            right = _COUNTER_PLUS_WORDS.sub("+", right)

            if match.group(1) == "+=":
                one = _COUNTER_ONE.match(right)
                ok = bool(one) and _ends_here(right[one.end():])
            else:
                start = re.match(r"-?\d+(?!\d|\.\d)", right)

                if start and _ends_here(right[start.end():]):
                    continue                  # ตั้งค่าเริ่มต้น

                end = _leading_name(right, names)

                if end and _ends_here(right[end:]):
                    continue                  # คัดลอกค่า

                ok = _is_plus_one(right, candidates & names)

            if not ok:
                bad.append(clause.strip())

    return bad


def counter_guide_question(problem_id):
    return COUNTER_GUIDE_TEMPLATE.format(
        unit=COUNTER_PROBLEMS.get(problem_id, "ครั้ง")
    )


def build_counter_note(problem_id):
    """หมายเหตุท้าย prompt (ประเมิน และฟีดแบ็ก Monitoring) เมื่อตัวนับผิดรูปแบบ"""
    return f"""

==================================================
หมายเหตุจากการตรวจด้วยโค้ด: ตัวนับไม่ได้เพิ่มทีละ 1
==================================================

- ตัวนับใช้นับจำนวนครั้ง ไม่ใช่ใช้รวมค่าข้อมูล
- ห้ามแนะนำให้นำ "ค่าที่รับเข้ามา" ไปบวกในตัวนับ ไม่ว่าจะเรียกด้วยชื่อใด
- ห้ามถามว่าตัวนับควรใช้ค่าที่รับเข้ามา หรือค่าที่เพิ่มขึ้นจากตัวแปรเดิม
- ห้ามบอกคำตอบว่าต้องบวกเท่าไร
- ถ้าจะชี้นำเรื่องตัวนับ ใช้แนวนี้: "{counter_guide_question(problem_id)}"
"""


# คำแนะนำเรื่องตัวนับที่พาไปผิดทาง (ชวนให้เอาค่าข้อมูลมาบวกตัวนับ)
_COUNTER_TOPIC = re.compile(
    r"ตัวนับ|การนับ|(?<![A-Za-z])(?:count|cnt|counter)(?![A-Za-z])"
    r"|จำนวน(?:ห้อง|แผนก|รายการ|ครั้ง)", re.IGNORECASE,
)
_COUNTER_BAD_ADVICE = re.compile(
    r"ค่าที่รับ|รับเข้ามา|ข้อมูลที่รับ|ค่าที่ป้อน|ค่าที่เพิ่มขึ้นจากตัวแปรเดิม"
    r"|ตัวแปรเดิม|จำนวนผู้เข้าร่วม|จำนวนอุปกรณ์|จำนวนเอกสาร|จำนวนที่"
    r"|(?<![A-Za-z])(?:amount|docs|n)(?![A-Za-z])"
    r"|\+\s*(?:count|cnt|ตัวนับ)|แทน\s*(?:ค่า\s*)?1(?!\d)",
    re.IGNORECASE,
)


def remove_bad_counter_advice(text):
    """ตัดประโยคที่พูดถึงตัวนับพร้อมค่าข้อมูล/ค่าที่รับเข้ามา คืน (ข้อความ, ตัดหรือไม่)"""
    kept, removed = [], False

    for sentence in _SENTENCE_SPLIT_PATTERN.split(text or ""):
        if not sentence.strip():
            continue

        if _COUNTER_TOPIC.search(sentence) and _COUNTER_BAD_ADVICE.search(
            sentence
        ):
            removed = True
        else:
            kept.append(sentence.strip())

    return ("\n".join(kept), True) if removed else (text or "", False)


# ==============================================
# การวนซ้ำต้องรับค่าใหม่ในลูป (P07-P09, P15)
# ==============================================
# ลดระดับเฉพาะเมื่อพบการวนซ้ำชัดเจน และหลังจุดเริ่มวนซ้ำไม่มีการรับค่าเลย ไม่แน่ใจ
# = ไม่ลด (P12 เป็นโจทย์ตรวจสอบจุดผิด มีด่านของตัวเอง จึงไม่รวม)
REREAD_PROBLEMS = frozenset({"P07", "P08", "P09", "P15"})
REREAD_GUIDE_QUESTION = (
    "ในแต่ละรอบของการทำซ้ำ ค่าที่ใช้ตรวจว่าจะหยุดหรือไม่ เปลี่ยนไปได้อย่างไร"
)
REREAD_FLAG_LABEL = "ในการทำซ้ำไม่มีการรับค่าใหม่"

# รวมคำที่ OCR อ่านเพี้ยนเล็กน้อย (ทาซ้ำ, ทำซ้า, วนซ้า)
_LOOP_START = re.compile(
    r"ท[ำา]\s*ซ[้]?[ำา]|วน\s*ซ[้]?[ำา]|วนลูป|วนรอบ|ขณะ|จนกว่า|ตราบใดที่"
    r"|ตราบเท่าที่|เรื่อย\s*ๆ|(?<![A-Za-z])(?:while|until|loop|repeat|for|do)"
    r"(?![A-Za-z])",
    re.IGNORECASE,
)
# กระโดดกลับ: "กลับไปข้อ 3", "ทำซ้ำข้อ 3-5", "กลับไปรับค่า"
_LOOP_JUMP = re.compile(
    r"(?:กลับ(?:ไป)?|วนกลับ|ย้อน(?:กลับ)?|goto|go\s*to"
    r"|(?:ทำ|วน)\s*ซ้ำ)\s*(?:ไป)?\s*(?:ทำ)?(?:ที่|ใน)?\s*"
    r"(?:ข้อ|ขั้นตอน|ขั้น|บรรทัด)(?:ที่)?\s*(\d{1,2}(?:\.\d+)?)",
    re.IGNORECASE,
)
# การรับค่าในทุกรูปที่พบ (ผ่อนปรน: ยอมพลาดดีกว่าลดระดับคนที่เขียนถูก)
_LOOP_READ = re.compile(
    r"(?<!ได้)(?<!ผู้)รับ(?!ส่วนลด|สิทธิ)(?=\s*(?:ค[่้]?[าๅ]|ข้อมูล|จำนวน|ตัวเลข|เลข"
    r"|[A-Za-z_]|ใหม่|เข้า|อีก|ต่อ|$))"
    r"|(?:^|[\s,;:]|แล้ว|ให้)รับ(?!ส่วนลด|สิทธิ)"
    r"|ร[ัิ]?บ\s*ค[่้]?[าๅ]"                      # OCR: รบค่า, รับคา
    r"|อ่าน|ป้อน|กรอก|ใส่(?:ค่า|ข้อมูล|จำนวน|ตัวเลข)|ถาม"
    r"|ค่าใหม่|ค่าถัดไป|ตัวถัดไป|ตัวต่อไป|ข้อมูลใหม่|ข้อมูลถัดไป|จำนวนใหม่"
    r"|(?<![A-Za-z])(?:input|read|scanf?|cin|get|enter|prompt)(?![A-Za-z])",
    re.IGNORECASE,
)
# "รับค่า n ไปเรื่อย ๆ / ทีละค่า / จนกว่า ..." คือการรับซ้ำในบรรทัดเดียว
_READ_REPEATEDLY = re.compile(
    r"(?:รับ|อ่าน|ป้อน|กรอก|input|read)"
    r"(?:(?!แล้ว|ทำซ้ำ|วนซ้ำ|ขณะ).)*?(?:จนกว่า|เรื่อย|ทีละ|ซ้ำ|until)",
    re.IGNORECASE,
)
_LEADING_STEP = re.compile(r"^\s*(\d{1,2}(?:\.\d+)?)\s*[.)]?\s")
# ขั้นสะสม/นับ: ถ้าไม่มีหลังคำวนซ้ำ แปลว่าคำนั้นอยู่ท้ายลูป
_LOOP_UPDATE = re.compile(r"\+|บวก|เพิ่ม|สะสม|นับ|รวม")


def _jump_reads_again(match, steps, index):
    """กระโดดกลับไปยังขั้นที่มีการรับค่าอยู่ก่อนถึงจุดเริ่มลูปหรือไม่
    คืน None ถ้าไม่รู้ว่าขั้นเป้าหมายอยู่ตรงไหน"""
    target = match.group(1)

    for position, (number, _) in enumerate(steps[:index]):
        if number == target:
            # อ่านค่าได้ถ้าขั้นเป้าหมายหรือขั้นถัดมา (ก่อนจุดเริ่มลูป) รับค่า
            return any(
                _LOOP_READ.search(line)
                for _, line in steps[position:index]
                if not _LOOP_START.search(line)
            )

    return None


def loop_without_reread(algorithm, problem_id):
    """True = มีการทำซ้ำ แต่หลังจุดเริ่มทำซ้ำไม่มีการรับค่าอีกเลย"""
    if problem_id not in REREAD_PROBLEMS:
        return False

    body = split_debug_answer(algorithm or "")[0].translate(_THAI_DIGITS)
    steps = []

    for line in body.splitlines():
        # เขียนหลายขั้นในบรรทัดเดียว ("1. เริ่ม 2. รับค่า ...") ให้แยกก่อน
        for part in re.split(r"(?<=\s)(?=\d{1,2}(?:\.\d+)?[.)]\s)", line):
            if part.strip():
                number = _LEADING_STEP.match(part)
                steps.append((number.group(1) if number else None, part))

    # รับค่าตั้งแต่ 2 ขั้นขึ้นไป = มีการรับครั้งแรกและรับใหม่แล้ว ไม่ว่าจะวางคำวนซ้ำ
    # ไว้หัวหรือท้ายลูป
    if sum(bool(_LOOP_READ.search(part)) for _, part in steps) >= 2:
        return False

    for index, (_, line) in enumerate(steps):
        start = _LOOP_START.search(line)
        jump = _LOOP_JUMP.search(line)

        if not start and not jump:
            continue

        if _READ_REPEATEDLY.search(line):
            return False

        # หลังคำเริ่มทำซ้ำในบรรทัดเดียวกัน และทุกบรรทัดถัดไป
        after = line[(start or jump).end():]
        rest = [after] + [later for _, later in steps[index + 1:]]

        if any(_LOOP_READ.search(piece) for piece in rest):
            return False

        jumps = [
            found for piece in [line] + [t for _, t in steps[index + 1:]]
            for found in _LOOP_JUMP.finditer(piece)
        ]

        outcomes = [
            _jump_reads_again(found, steps, index) for found in jumps
        ]

        if any(outcome is not False for outcome in outcomes):
            return False

        # คำวนซ้ำอยู่ท้ายลูป (ไม่มีขั้นสะสมตามหลัง) และไม่รู้ว่ากลับไปไหน: ไม่ลด
        if not outcomes and not any(_LOOP_UPDATE.search(p) for p in rest):
            return False

        return True

    return False


def apply_reread_guard(result):
    """ลูปไม่รับค่าใหม่: ไม่ให้ถึง 🟢 และให้ข้อควรดูเป็นคำถามนำที่ไม่บอกคำตอบ"""
    result["loop_without_reread"] = True

    if result.get("understanding_level") == "GOOD":
        result["understanding_level"] = "PARTIAL"
        result["next_action"] = "HINT"
        result["level_capped"] = True
        result["loop_capped"] = True
        result.pop("auto_green", None)
        apply_debug_praise_filter(
            result,
            feedback_replacement=NORMAL_PRAISE_NEUTRAL_FEEDBACK,
            strength_replacement=""
        )

    # ข้อควรดูของด่านอื่น (เช่น ตัวนับ) ยังคงอยู่ต่อท้าย ข้อความ AI เดิมถูกแทน
    kept = (
        result.get("improvement")
        if result.get("counter_not_incremented_by_one") else ""
    )
    result["improvement"] = f"{REREAD_GUIDE_QUESTION}\n{kept or ''}".strip()

    return result


COUNTER_FLAG_LABEL = "ตัวนับไม่ได้เพิ่มทีละ 1"


def apply_counter_guard(result, problem_id):
    """ตัวนับผิดรูปแบบ: ไม่ให้ถึง 🟢 ตัดคำแนะนำที่พาผิดทาง และให้ข้อควรดูเป็น
    คำถามชี้นำเรื่องตัวนับ"""
    for field in ("feedback", "strength", "improvement"):
        result[field], _ = remove_bad_counter_advice(result.get(field))

    result["counter_not_incremented_by_one"] = True
    result["improvement"] = counter_guide_question(problem_id)

    if result.get("understanding_level") == "GOOD":
        result["understanding_level"] = "PARTIAL"
        result["next_action"] = "HINT"
        result["level_capped"] = True
        result["counter_capped"] = True
        result.pop("auto_green", None)
        apply_debug_praise_filter(
            result,
            feedback_replacement=NORMAL_PRAISE_NEUTRAL_FEEDBACK,
            strength_replacement=""
        )

    return result

