# ==========================================
# problem_service.py
# AI Learning Assistant
#
# Problem Bank (คลังปัญหา)
#
# โหลดโจทย์ PBL จาก data/problem_bank.json และช่วยจัดรูปแบบ
# ข้อความสำหรับส่งใน Discord
# ==========================================

import json
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(BASE_DIR)

PROBLEM_BANK_PATH = os.path.join(
    PROJECT_ROOT,
    "data",
    "problem_bank.json"
)


# ==========================================
# Load Problem Bank
# ==========================================

def _load_problems():
    """โหลดรายการโจทย์ทั้งหมดจากไฟล์"""

    if not os.path.exists(PROBLEM_BANK_PATH):
        return []

    try:
        with open(
            PROBLEM_BANK_PATH,
            "r",
            encoding="utf-8"
        ) as file:

            data = json.load(file)

        if not isinstance(data, list):
            return []

        return data

    except (json.JSONDecodeError, FileNotFoundError):
        return []


# ==========================================
# Public API
# ==========================================

def get_problem(problem_id):
    """
    คืนโจทย์ที่ตรงกับรหัสที่ระบุ

    Parameters
    ----------
    problem_id : str
        รหัสโจทย์ เช่น "P01" (ไม่สนตัวพิมพ์เล็ก/ใหญ่)

    Returns
    -------
    dict หรือ None ถ้าไม่พบโจทย์รหัสนี้
    """

    if not problem_id:
        return None

    target_id = str(problem_id).strip().upper()

    for problem in _load_problems():

        if str(problem.get("id", "")).strip().upper() == target_id:
            return problem

    return None


def get_problems_by_round(round_number):
    """
    คืนรายการโจทย์ทั้งหมดในรอบที่ระบุ

    Returns
    -------
    list[dict]
    """

    try:
        target_round = int(round_number)
    except (TypeError, ValueError):
        return []

    return [
        problem
        for problem in _load_problems()
        if problem.get("round") == target_round
    ]


PROBLEM_NEXT_STEP_MESSAGE = "พิมพ์ !alg เมื่อพร้อม"

# เส้นคั่นในการ์ดโจทย์ ใช้อักขระเส้น (ไม่ใช้ ---- เพราะ Discord อาจแปลงเป็นรูปแบบอื่น)
PROBLEM_CARD_SEPARATOR = "─" * 13


def format_problem_message(problem):
    """
    จัดรูปแบบโจทย์สำหรับส่งใน Discord: ข้อความธรรมดา คั่นส่วนด้วยเส้น
    เฉพาะป้ายหัวข้อเป็นตัวหนา

    โจทย์ทั่วไปแสดง สถานการณ์ / Input / Process / Output
    โจทย์ตรวจสอบจุดผิด (มี buggy_algorithm) แสดง "อัลกอริทึมที่กำหนด" แทน
    Process โดยไม่เฉลย bug_type/bug_location/model_answer
    """

    if not problem:
        return "ไม่พบข้อมูลโจทย์"

    lines = [
        f"โจทย์ {problem.get('id', '-')} {problem.get('title', '-')}",
        PROBLEM_CARD_SEPARATOR,
        f"**สถานการณ์:** {problem.get('situation', '-')}",
        PROBLEM_CARD_SEPARATOR,
        f"**Input:** {problem.get('input', '-')}",
    ]
    buggy_algorithm = problem.get("buggy_algorithm")

    if buggy_algorithm:
        # คงบล็อกโค้ดไว้เพื่อรักษาการเยื้องของอัลกอริทึม
        lines.append(
            f"**อัลกอริทึมที่กำหนด:**\n```\n{buggy_algorithm}\n```"
        )
    else:
        lines.append(f"**Process:** {problem.get('process') or '-'}")

    lines.append(f"**Output:** {problem.get('output', '-')}")
    lines.append(PROBLEM_CARD_SEPARATOR)
    lines.append(PROBLEM_NEXT_STEP_MESSAGE)

    return "\n".join(lines)
