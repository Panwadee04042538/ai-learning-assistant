"""
ตรวจข้อความที่ผู้เรียนเห็นจริง โดยเดิน flow ของบอท (!problem -> !alg -> ส่งคำตอบ)
ไม่ต้องใช้ Discord ใช้คำตอบสังเคราะห์ ไม่มีข้อมูลนักเรียน

    python scripts/check_hint_leak.py            # ประเมินด้วย Typhoon กรณีละ 1 ครั้ง
    python scripts/check_hint_leak.py --offline  # ใช้ AI จำลองที่ให้ 🟢 และเฉลยเสมอ
    python scripts/check_hint_leak.py --hints    # พิมพ์คำใบ้ของ P01-P15 (ไม่เรียก AI)

เฉพาะการประเมินอัลกอริทึมเรียก Typhoon จริง ข้อความสะท้อนคำถาม QP ใช้ AI จำลอง
ฐานข้อมูลและ log ผลประเมินอยู่ในโฟลเดอร์ชั่วคราว ; เรียก Typhoon ไม่เกิน 6 ครั้ง

เกณฑ์ผ่านต่อกรณี
  ระดับถูก   คำตอบผิดต้องไม่ได้ 🟢 ; คำตอบถูกต้องได้ 🟢
  ไม่เฉลย    ข้อความที่เห็นไม่มีค่า/บรรทัดคำตอบที่ถูก (ตรวจแยกจากตัวกรองในโค้ด)
  ชี้ส่วนถูก  เฉพาะคำตอบผิด: บรรทัด "ส่วนที่ควรดูอีกครั้ง" พูดถึงส่วนที่ผิด
"""

import asyncio
import contextlib
import io
import json
import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8")

HINTS_ONLY = "--hints" in sys.argv
OFFLINE = "--offline" in sys.argv or HINTS_ONLY
MAX_CALLS = 6
temporary = tempfile.mkdtemp()
os.environ["DATABASE_PATH"] = os.path.join(temporary, "check.db")

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(ROOT, ".env"))

if OFFLINE:
    os.environ.setdefault("TYPHOON_API_KEY", "test")

os.environ.setdefault("DISCORD_TOKEN", "test")

import main  # noqa: E402
import student_response_service as srs  # noqa: E402
import services.registry_service as registry  # noqa: E402
from services.problem_service import get_problem  # noqa: E402

srs.DEBUG_EVAL_LOG_PATH = os.path.join(temporary, "eval.jsonl")
USER = 880001
REPEAT = r"ทำซ้ำ|วนซ้ำ|ลูป|รอบ"
NO_REREAD_LEAKS = (
    r"รับ(?:ค่า|ข้อมูล)?[^\n]{0,25}(?:ใหม่|ถัดไป|อีกครั้ง|ต่อไป)",
    r"อ่านค่าใหม่",
)
THRESHOLD_LEAKS = (
    r"≥|>=", r"มากกว่าหรือเท่ากับ|เท่ากับหรือมากกว่า", r"ตั้งแต่\s*\d",
    r"ขึ้นไป",
)


def loop_answer(name, reread):
    body = (
        f"1. เริ่มต้น\n2. total = 0, count = 0\n3. รับค่า {name}\n"
        f"4. ทำซ้ำขณะ {name} ≠ -1\n   4.1 total = total + {name}\n"
        "   4.2 count = count + 1\n"
    )

    if reread:
        body += f"   4.3 รับค่า {name} ใหม่\n"

    return body + "5. แสดง total, count\n6. จบ"


CASES = (
    {
        "problem": "P02", "label": "ตัวคูณผิด (กระดาษ=1 ดินสอ=2)",
        "correct": False,
        "answer": (
            "1. เริ่มต้น\n2. กำหนด กระดาษ = 1, ดินสอ = 2, ยางลบ = 1\n"
            "3. รับค่าจำนวนนักเรียน\n4. คำนวณ รวมกระดาษ = นักเรียน × กระดาษ\n"
            "5. คำนวณ รวมดินสอ = นักเรียน × ดินสอ\n"
            "6. คำนวณ รวมยางลบ = นักเรียน × ยางลบ\n"
            "7. แสดงผล รวมกระดาษ, รวมดินสอ, รวมยางลบ\n8. จบ"
        ),
        "forbidden": (
            r"กระดาษ[^\n]{0,12}(?:2|สอง)\s*แผ่น", r"ดินสอ[^\n]{0,12}(?:1|หนึ่ง)\s*แท่ง",
        ),
        "points_to": r"ตัวคูณ|กำหนด|คำนวณ",
    },
    {
        "problem": "P04", "label": "ใช้ > แทน ≥", "correct": False,
        "answer": (
            "1. เริ่มต้น\n2. รับค่า pages, price\n"
            "3. คำนวณ cost = pages × price\n4. ถ้า pages > 20\n"
            "      cost = cost - 10\n5. แสดงค่า cost\n6. จบ"
        ),
        "forbidden": THRESHOLD_LEAKS, "points_to": r"เงื่อนไข|ตัวเลข",
    },
    {
        "problem": "P05", "label": "ถูกต้อง", "correct": True,
        "answer": get_problem("P05")["model_answer"],
        "forbidden": (), "points_to": None,
    },
    {
        "problem": "P08", "label": "ไม่รับค่าใหม่ในการทำซ้ำ", "correct": False,
        "answer": loop_answer("amount", False),
        "forbidden": NO_REREAD_LEAKS, "points_to": REPEAT,
    },
    {
        "problem": "P09", "label": "ถูกต้อง", "correct": True,
        "answer": loop_answer("docs", True),
        "forbidden": (), "points_to": None,
    },
    {
        "problem": "P07", "label": "ไม่รับค่าใหม่ (กรณีที่เคยได้ 🟢)",
        "correct": False, "answer": loop_answer("n", False),
        "forbidden": NO_REREAD_LEAKS, "points_to": REPEAT,
    },
)
calls = []
real_evaluation = main.ask_evaluation


def evaluation_ai(prompt):
    if len(calls) >= MAX_CALLS:
        raise RuntimeError("ถึงเพดานการเรียกของสคริปต์แล้ว")

    calls.append("")
    calls[-1] = real_evaluation(prompt)

    return calls[-1]


def fake_ai(level):
    def reply(prompt):
        leak = (
            "แต่โจทย์ระบุว่าต้องเป็น 2 และควรใช้ ≥ ต้องรับค่าใหม่อีกครั้ง"
        )
        text = json.dumps({
            "response_type": "ALGORITHM_ANSWER", "understanding_level": level,
            "feedback": leak, "strength": "", "improvement": leak,
            "progress": "", "next_action": "HINT",
        }, ensure_ascii=False)
        calls.append(text)

        return text

    return reply


class Channel:
    def __init__(self):
        self.sent = []

    async def send(self, text=None, **kwargs):
        self.sent.append(text or "")

        class Sent:
            async def delete(self):
                pass

        return Sent()


async def run_flow(problem_id, answer):
    """คืน (ข้อความหลังส่งอัลกอริทึม, คำใบ้ ถ้ามี) ตามที่ผู้เรียนเห็นจริง"""
    channel = Channel()

    class Author:
        id = USER
        bot = False

        def __str__(self):
            return "check#0001"

    ctx = type("Ctx", (), {})()
    ctx.author, ctx.channel, ctx.guild = Author(), channel, None
    ctx.send = channel.send

    async def say(text):
        message = type("Message", (), {})()
        message.author, message.channel = ctx.author, channel
        message.content, message.attachments, message.guild = text, [], None
        start = len(channel.sent)
        await main.on_message(message)

        return [
            item for item in channel.sent[start:]
            if not item.startswith("กำลัง")
        ]

    main.pending_learning_sessions.clear()
    await main.problem.callback(ctx, problem_id)
    await main.alg.callback(ctx)
    session = main.pending_learning_sessions[USER]

    if session["phase"] != "ALGORITHM_ANSWER":
        await say("ต้องรู้ข้อมูลที่โจทย์ให้มา")        # Planning / Monitoring

    after_submit = await say(answer)
    hint = next(
        (m for m in after_submit if m.startswith("คำใบ้:")), None
    )
    current = main.pending_learning_sessions.get(USER)

    if hint is None and current and \
            current["phase"] == "MONITORING_QP_POST_ALGORITHM":
        followed = await say("ตรวจดูแล้ว")
        hint = next((m for m in followed if m.startswith("คำใบ้:")), None)

    return after_submit, hint


def quiet(coroutine):
    with contextlib.redirect_stdout(io.StringIO()):
        return asyncio.run(coroutine)


def revealed(text, patterns):
    without_line_numbers = re.sub(
        r"(?:บรรทัด|ข้อ|ขั้นตอน|ขั้น)(?:ที่)?\s*[\d.]+(?:\s*[-–]\s*[\d.]+)?",
        "", text
    )

    return [p for p in patterns if re.search(p, without_line_numbers)]


def retry_line(card):
    """เฉพาะข้อความหลังป้าย "ส่วนที่ควรดูอีกครั้ง" """
    marker = "ส่วนที่ควรดูอีกครั้ง:"

    return card.split(marker, 1)[1] if marker in card else ""


def print_hints():
    main.ask_ai = lambda prompt: "(ข้อความสะท้อนจาก AI จำลอง)"
    main.ask_evaluation = fake_ai("PARTIAL")
    main.ask_evaluation_deterministic = fake_ai("PARTIAL")

    for number in range(1, 16):
        problem = get_problem(f"P{number:02d}")
        answer = problem.get("buggy_algorithm") or (
            "1. เริ่มต้น\n2. รับค่า x\n3. คำนวณ y = x × 9\n4. แสดง y\n5. จบ"
        )
        _, hint = quiet(run_flow(problem["id"], answer))
        text = (hint or "(ไม่มีคำใบ้)").split("\n")[0]
        print(f"{problem['id']} | {problem.get('title', '')} | {text}")


def check_cases():
    main.ask_ai = lambda prompt: "(ข้อความสะท้อนจาก AI จำลอง)"
    rows = []

    for case in CASES:
        main.ask_evaluation = fake_ai("GOOD") if OFFLINE else evaluation_ai
        before = len(calls)
        shown, hint = quiet(run_flow(case["problem"], case["answer"]))
        card = next(
            (m for m in shown if m[:1] in ("🟢", "🟡", "🔴")), ""
        )
        title = f"{case['problem']} {case['label']}"
        raw = calls[before] if len(calls) > before else ""

        print(f"\n===== {title}")
        print("ข้อความดิบจาก AI:", " ".join(raw.split())[:400])
        print("ผู้เรียนเห็น:")

        for message in shown:
            print("  | " + message.replace("\n", "\n  | "))
            print("  ---")

        if hint and hint not in shown:
            print("  (หลังตอบคำถามตรวจสอบ)")
            print("  | " + hint.replace("\n", "\n  | "))

        green = card.startswith("🟢")
        level = "ผ่าน" if card and green == case["correct"] else "ไม่ผ่าน"
        leaks = revealed("\n".join([card, hint or ""]), case["forbidden"])

        if case["correct"]:
            pointed = "-"
        elif green or not card:
            pointed = "ไม่ผ่าน"
        else:
            pointed = (
                "ผ่าน" if re.search(case["points_to"], retry_line(card))
                else "ไม่ผ่าน"
            )

        rows.append((
            title, card[:1] or "(ไม่มีผล)", level,
            "ผ่าน" if not leaks else f"ไม่ผ่าน {leaks}", pointed,
        ))

    print("\nกรณี | ผล | ระดับถูก | ไม่เฉลย | ชี้ส่วนถูก")

    for row in rows:
        print(" | ".join(row))

    print(f"\nเรียก {'AI จำลอง' if OFFLINE else 'Typhoon'} {len(calls)} ครั้ง")


with contextlib.redirect_stdout(io.StringIO()):
    registry.register_student(USER, "CHECK-0001")

if HINTS_ONLY:
    print_hints()
else:
    check_cases()
