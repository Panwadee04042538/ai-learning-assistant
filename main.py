import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

import os
import json
import re
import time
import asyncio
import signal
import pandas as pd
import discord
from student_response_service import (
    evaluate_student_response,
    split_debug_answer,
    is_non_algorithm_text,
    NOT_ALGORITHM_MESSAGE,
    extract_single_numeric_condition,
    NUMERIC_CHECK_DISABLED_PROBLEMS,
    CONDITION_PROBLEMS,
    LOOP_PROBLEMS,
    log_debug_explanation,
    sanitize_debug_monitoring_feedback,
    build_monitoring_context_note,
    sanitize_monitoring_feedback,
    log_monitoring_feedback_filtered,
    log_evaluation_feedback_filtered,
    MONITORING_NEUTRAL_SENTENCE,
    guard_reflection_leaks,
    run_typhoon_ocr,
    remove_false_condition_claims,
    strip_praise_from_retry,
    contains_personal_data,
    extract_algorithm_from_ocr,
    is_blank_worksheet,
    bad_counter_updates,
    build_counter_note,
    counter_guide_question,
    remove_bad_counter_advice,
    looks_like_algorithm_answer,
    OCR_TIMEOUT_SECONDS,
    DEBUG_MONITORING_FEEDBACK_RULES,
)
from hint_service import get_hint

from discord.ext import commands
from dotenv import load_dotenv

from config import QUESTION_BANK_PATH, DEBUG_MODE
import typhoon_resilience as resilience
from typhoon_service import (
    ask_ai,
    ask_grounded_answer,
    ask_reflection,
    ask_evaluation,
    ask_evaluation_deterministic,
    ask_summary
)

from controllers.planning_controller import start_planning
from controllers.monitoring_controller import start_monitoring
from controllers.evaluation_controller import start_evaluation
try:
    from qp_service import select_qp, get_qp_by_lg_phase, get_qp_by_lg
except ImportError:
    from qp_service import select_qp
    get_qp_by_lg_phase = None
    get_qp_by_lg = None

from retrieval_service import RetrievalService
from learning_goal_service import LearningGoalService
from intent_service import detect_intent
from storage import db as storage_db
from storage.backup import BackupScheduler
from logger import (
    _append_session_event,
    add_learning_log,
    update_learning_log,
    complete_learning_session,
    add_metacognitive_response,
    add_hint_usage,
    add_problem_log,
    add_debug_explanation
)
from services.registry_service import (
    get_student_id,
    register_student,
    is_registered
)
from services.problem_service import (
    get_problem,
    format_problem_message
)


# ==================================================
# Load Environment
# ==================================================

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")


# ==================================================
# Discord Intent
# ==================================================

intents = discord.Intents.default()
intents.message_content = True


# ==================================================
# Private (DM-only) Interaction
# ==================================================

DM_NOTICE_MESSAGE = "ส่งข้อความให้ทาง DM แล้ว"

DM_FORBIDDEN_MESSAGE = (
    "ส่ง DM ให้คุณไม่ได้ กรุณาเปิดรับข้อความส่วนตัวจากสมาชิกเซิร์ฟเวอร์ "
    "(การตั้งค่าความเป็นส่วนตัวของเซิร์ฟเวอร์ > อนุญาตข้อความส่วนตัว "
    "จากสมาชิกเซิร์ฟเวอร์) แล้วลองพิมพ์คำสั่งใหม่อีกครั้ง"
)


class DMUnavailable(commands.CommandError):
    """ส่ง DM หาผู้ใช้ไม่ได้ (ผู้ใช้ปิดรับ DM) แจ้งในห้องไปแล้ว"""


class PrivateContext(commands.Context):
    """
    Context ที่ตอบกลับทาง DM ของผู้ใช้เสมอ แม้คำสั่งจะถูกพิมพ์ในห้องรวม
    ctx.send / ctx.channel จึงชี้ไป DM ทั้งหมด (รวมถึง controllers ที่ใช้
    ctx.channel ผูก session และรอคำตอบ) ส่วนการ์ดผู้ใช้ผูกกับ ctx.author.id
    """

    dm_channel = None

    @property
    def channel(self):
        return self.dm_channel or self.message.channel

    async def send(self, *args, **kwargs):
        if self.dm_channel is None:
            return await super().send(*args, **kwargs)

        try:
            return await self.dm_channel.send(*args, **kwargs)
        except discord.Forbidden:
            await self.message.channel.send(DM_FORBIDDEN_MESSAGE)
            raise DMUnavailable()


async def open_dm(user, notice_channel, first_message):
    """
    ส่ง first_message หา user ทาง DM คืน DM channel
    สำเร็จ -> แจ้งสั้น ๆ ใน notice_channel ว่าส่งทาง DM แล้ว
    ส่งไม่ได้ (Forbidden) -> แจ้งใน notice_channel ให้เปิดรับ DM แล้วคืน None
    """
    try:
        dm_channel = await user.create_dm()
        await dm_channel.send(first_message)
    except discord.Forbidden:
        await notice_channel.send(DM_FORBIDDEN_MESSAGE)
        return None

    await notice_channel.send(DM_NOTICE_MESSAGE)
    return dm_channel


class PrivateBot(commands.Bot):

    async def setup_hook(self):
        # การเรียก Typhoon เป็น sync จึงรันใน thread ; ให้พอสำหรับหลายคนพร้อมกัน
        resilience.configure_event_loop(asyncio.get_running_loop())
        # สร้างตารางและโหลดทะเบียนไว้ก่อนรับข้อความ (นอก event loop)
        await asyncio.to_thread(storage_db.prepare)

    async def get_context(self, origin, *, cls=PrivateContext):
        return await super().get_context(origin, cls=cls)


bot = PrivateBot(
    command_prefix="!",
    intents=intents,
    case_insensitive=True,
    help_command=None
)


@bot.before_invoke
async def route_command_to_dm(ctx):
    """คำสั่งที่พิมพ์ในห้องรวมให้เริ่มและตอบต่อใน DM ของผู้ใช้"""

    if ctx.guild is None:
        return

    dm_channel = await open_dm(
        ctx.author,
        ctx.message.channel,
        f"รับคำสั่ง `{ctx.message.content.strip()[:100]}` แล้ว"
    )

    if dm_channel is None:
        raise DMUnavailable()

    ctx.dm_channel = dm_channel


_default_on_command_error = bot.on_command_error


@bot.event
async def on_command_error(ctx, error):

    if isinstance(error, DMUnavailable):
        return

    await _default_on_command_error(ctx, error)


# ==================================================
# Services
# ==================================================

retrieval_service = RetrievalService()

learning_goal_service = LearningGoalService()


# ==================================================
# Ready Event
# ==================================================

@bot.event
async def on_ready():

    print("=" * 40)
    print(f"Logged in as {bot.user}")
    print("AI Learning Assistant Ready")
    print("=" * 40)


# ==================================================
# Send Long Message
# ==================================================

async def send_long_message(ctx, text):
    """
    ส่งข้อความยาวให้ Discord โดยพยายามตัดที่ย่อหน้า/บรรทัด/ช่องว่าง
    เพื่อไม่ให้ข้อความถูกตัดกลางคำหรือกลางประโยค
    """

    MAX_LENGTH = 1900

    if not text:
        await ctx.send("AI ไม่ได้ตอบกลับ")
        return

    text = str(text).strip()

    while len(text) > MAX_LENGTH:

        # 1. พยายามตัดตรงย่อหน้า
        split_at = text.rfind(
            "\n\n",
            0,
            MAX_LENGTH
        )

        # 2. ถ้าไม่เจอ ให้ตัดตรงขึ้นบรรทัดใหม่
        if split_at == -1:
            split_at = text.rfind(
                "\n",
                0,
                MAX_LENGTH
            )

        # 3. ถ้าไม่เจอ ให้ตัดตรงช่องว่าง
        if split_at == -1:
            split_at = text.rfind(
                " ",
                0,
                MAX_LENGTH
            )

        # 4. ถ้ายังหาไม่ได้จริง ๆ
        #    ตัดที่ MAX_LENGTH เพื่อป้องกัน loop ไม่จบ
        if split_at == -1:
            split_at = MAX_LENGTH

        chunk = text[:split_at].strip()

        # ป้องกันกรณี chunk ว่าง
        if not chunk:
            split_at = MAX_LENGTH
            chunk = text[:split_at].strip()

        await ctx.send(chunk)

        # ตัดส่วนที่ส่งไปแล้วออก
        text = text[split_at:].lstrip()

    # ส่งข้อความส่วนสุดท้าย
    if text:
        await ctx.send(text)


# ==================================================
# Register Command
# ==================================================

@bot.command()
async def register(ctx, *, student_id=None):

    if not student_id or not student_id.strip():
        await ctx.send(
            "กรุณาระบุรหัสนักเรียน เช่น !register 12345"
        )
        return

    student_id = student_id.strip()
    user_id = ctx.author.id

    existing_student_id = get_student_id(user_id)

    # ลงทะเบียนด้วยรหัสเดิมซ้ำ -> ไม่ต้องยืนยันอะไร
    if existing_student_id == student_id:
        pending_registration_changes.pop(user_id, None)
        await ctx.send(
            f"คุณลงทะเบียนด้วยรหัส {student_id} ไว้แล้ว"
        )
        return

    # ลงทะเบียนไปแล้วแต่ขอเปลี่ยนเป็นรหัสใหม่ -> ต้องยืนยันก่อน
    if existing_student_id is not None:
        pending_registration_changes[user_id] = student_id
        await ctx.send(
            f"ลงทะเบียนแล้วด้วยรหัส {existing_student_id} "
            f"ต้องการเปลี่ยนเป็น {student_id} หรือไม่ พิมพ์ยืนยันเพื่อเปลี่ยน"
        )
        return

    # ยังไม่เคยลงทะเบียน -> ลงทะเบียนใหม่ได้เลย
    pending_registration_changes.pop(user_id, None)
    success = await asyncio.to_thread(register_student, user_id, student_id)

    if not success:
        await ctx.send(
            "รหัสนี้ถูกลงทะเบียนไปแล้ว กรุณาติดต่อครู"
        )
        return

    await ctx.send(
        f"ลงทะเบียนสำเร็จด้วยรหัสนักเรียน {student_id}"
    )


async def handle_registration_confirmation(message):
    """ประมวลผลคำตอบยืนยันการเปลี่ยนรหัสนักเรียน"""

    user_id = message.author.id
    text = message.content.strip()
    new_student_id = pending_registration_changes.pop(user_id, None)

    if new_student_id is None:
        return

    if text.lower() != "ยืนยัน":
        await message.channel.send(
            "ยกเลิกการเปลี่ยนรหัสนักเรียน ยังคงใช้รหัสเดิมอยู่"
        )
        return

    success = await asyncio.to_thread(
        register_student, user_id, new_student_id
    )

    if not success:
        await message.channel.send(
            "รหัสนี้ถูกลงทะเบียนไปแล้ว กรุณาติดต่อครู"
        )
        return

    await message.channel.send(
        f"เปลี่ยนรหัสนักเรียนเป็น {new_student_id} สำเร็จ"
    )


# ==================================================
# Start Menu
# ==================================================

START_MESSAGE = (
    "!register <รหัสนักเรียน> ลงทะเบียนก่อนใช้งาน\n"
    "!problem <รหัสโจทย์> รับโจทย์ เช่น !problem P01\n"
    "!alg เริ่มออกแบบอัลกอริทึมจากโจทย์ที่เลือก\n"
    "!warmup เช็คความเข้าใจตอนเปิดคาบ\n"
    "!cancel ยกเลิก session ที่ค้างอยู่"
)


@bot.command()
async def start(ctx):

    await ctx.send(START_MESSAGE)


# ==================================================
# Learning Goal Detection
# ==================================================

def parse_related_ku(value):
    if not value:
        return []

    text = str(value).strip().upper()

    # รองรับ dash หลายแบบ
    text = (
        text
        .replace("–", "-")
        .replace("—", "-")
    )

    # เอาเฉพาะบรรทัดแรก
    text = text.split("\n")[0].strip()

    results = []

    # comma separated
    parts = [
        x.strip()
        for x in text.split(",")
        if x.strip()
    ]

    for part in parts:

        # Range เช่น KU01-KU06
        if "-" in part:
            start, end = (
                x.strip()
                for x in part.split("-", 1)
            )

            # ตัดข้อความส่วนขยาย
            start = start.split()[0]
            end = end.split()[0]

            if (
                start.startswith("KU")
                and end.startswith("KU")
                and len(start) == 4
                and len(end) == 4
                and start[2:].isdigit()
                and end[2:].isdigit()
            ):
                start_num = int(start[2:])
                end_num = int(end[2:])

                for number in range(start_num, end_num + 1):
                    ku_id = f"KU{number:02d}"

                    if ku_id not in results:
                        results.append(ku_id)

                continue

        # KU เดี่ยว
        candidate = part[:4]

        if (
            candidate.startswith("KU")
            and len(candidate) == 4
            and candidate[2:].isdigit()
        ):
            if candidate not in results:
                results.append(candidate)

    return results


def detect_learning_goal(question):
    """
    Learning Mapping

    User Question
        ↓
    Intent Detection
        ↓
    Learning Goal
        ↓
    Question Bank Mapping
        ↓
    Allowed Knowledge Units
        ↓
    Knowledge Retrieval
        ↓
    Learning Mapping Result
    """

    if not question or not question.strip():
        return None, None, None

    question = question.strip()

    # ==========================================
    # 1. INTENT → LEARNING GOAL
    # ==========================================

    intent_result = detect_intent(question)

    goal = None
    intent_lg_id = None

    if intent_result:
        intent_lg_id = intent_result.get("lg_id")

        if intent_lg_id:
            goal = (
                learning_goal_service
                .get_learning_goal_by_id(intent_lg_id)
            )

    # ==========================================
    # 2. FIND ALLOWED KU FROM QUESTION BANK
    # ==========================================

    allowed_ku_ids = []

    try:
        with open(
            QUESTION_BANK_PATH,
            "r",
            encoding="utf-8"
        ) as file:
            question_bank_data = json.load(file)

        question_bank = question_bank_data.get(
            "question_bank",
            []
        )

    except Exception as e:
        print(f"⚠️ Question Bank Load Error: {e}")
        question_bank = []

    # ==========================================
    # 3. LG → ALLOWED KU
    # ==========================================

    if intent_lg_id:

        for question_item in question_bank:

            question_lg = str(
                question_item.get(
                    "lg_id",
                    ""
                )
            ).strip().upper()

            if (
                question_lg
                != str(intent_lg_id).strip().upper()
            ):
                continue

            related_ku = question_item.get(
                "related_ku",
                ""
            )

            ku_ids = parse_related_ku(
                related_ku
            )

            for ku_id in ku_ids:

                if ku_id not in allowed_ku_ids:
                    allowed_ku_ids.append(ku_id)

    print("\n========== LEARNING MAPPING ==========")
    print(f"Question: {question}")
    print(f"Intent LG: {intent_lg_id}")
    print(f"Allowed KU: {allowed_ku_ids}")
    print("=======================================\n")

    # ==========================================
    # 4. KNOWLEDGE RETRIEVAL
    # ==========================================

    if allowed_ku_ids:

        knowledge_result = (
            retrieval_service
            .get_best_match(
                question,
                allowed_ku_ids=allowed_ku_ids
            )
        )

    else:

        knowledge_result = (
            retrieval_service
            .get_best_match(
                question
            )
        )

    # ==========================================
    # 5. GET UNIT
    # ==========================================

    unit = None

    if knowledge_result:
        unit = knowledge_result.get("unit")

    # ==========================================
    # 6. FALLBACK LG
    # ==========================================

    if not goal and unit:

        goal = (
            learning_goal_service
            .get_primary_learning_goal(unit)
        )

    # ==========================================
    # 7. ATTACH INTENT
    # ==========================================

    if (
        knowledge_result
        and intent_result
    ):
        knowledge_result["intent_result"] = intent_result

    # ==========================================
    # 8. RETURN
    # ==========================================

    return (
        goal,
        unit,
        knowledge_result
    )


pending_learning_sessions = {}
pending_registration_changes = {}

# user_id -> problem dict ล่าสุดที่เลือกดูผ่าน !problem
# ใช้ให้ !alg เช็คว่ามีโจทย์ที่กำลังทำงานอยู่หรือยัง
active_problem_context = {}

MAX_ATTEMPTS = 2

# คำใบ้สูงสุดระดับ 1 ต่อ session (รวมการพิมพ์ "ไม่รู้" ซ้ำ)
MAX_HINT_LEVEL = 1

# เพดานจำนวนครั้งที่ rule-based check ตีกลับ (ขาดขั้น "จบ"/ขั้นแสดงผล)
# ถ้าเด็กถูกตีกลับครบเท่านี้แล้ว ครั้งถัดไปปล่อยผ่านให้ Typhoon ประเมินเลย
MAX_RULE_REJECTIONS = 3

RULE_BYPASS_NOTICE = "ลองให้ระบบช่วยวิเคราะห์เพิ่มเติมให้นะ"

REGISTRATION_REQUIRED_MESSAGE = (
    "กรุณาลงทะเบียนก่อนใช้งาน พิมพ์ !register <รหัสนักเรียน> เช่น !register 12345"
)

# ==================================================
# Allowed Knowledge Units Helper
# ==================================================

def get_allowed_ku_ids_for_lg(lg_id):
    """
    Return all KU IDs mapped to the specified Learning Goal
    from question_bank.json.

    This helper is intentionally independent from Retrieval.
    It is used when Retrieval returns no direct KU so that
    the AI Knowledge Completion path can still report the
    correct learning scope.
    """

    if not lg_id:
        return []

    try:
        with open(
            QUESTION_BANK_PATH,
            "r",
            encoding="utf-8"
        ) as file:
            question_bank_data = json.load(file)

        question_bank = question_bank_data.get(
            "question_bank",
            []
        )

    except Exception as e:
        print(f"⚠️ Question Bank Load Error: {e}")
        return []

    allowed_ku_ids = []

    target_lg = str(lg_id).strip().upper()

    for question_item in question_bank:

        question_lg = str(
            question_item.get(
                "lg_id",
                ""
            )
        ).strip().upper()

        if question_lg != target_lg:
            continue

        related_ku = question_item.get(
            "related_ku",
            ""
        )

        ku_ids = parse_related_ku(
            related_ku
        )

        for ku_id in ku_ids:

            if ku_id not in allowed_ku_ids:
                allowed_ku_ids.append(ku_id)

    return allowed_ku_ids



# ==================================================
# QP / Metacognition Helpers
# ==================================================

def get_session_qp(lg_id, phase, exclude_question_ids=None):
    """
    เลือก QP จาก QP.xlsx ตาม LG + Phase

    ใช้ qp_service เป็นหลัก และมี fallback อ่าน QP.xlsx โดยตรง
    เพื่อป้องกันกรณี qp_service.py ในเครื่องยังเป็นรุ่นเก่า
    """
    excluded = {str(x).strip().upper() for x in (exclude_question_ids or [])}

    # 1) ใช้ qp_service ถ้ามี
    try:
        if get_qp_by_lg_phase is not None:
            candidates = get_qp_by_lg_phase(lg_id, phase) or []
            for qp in candidates:
                qid = str(qp.get("question_id", "")).strip().upper()
                if qid not in excluded:
                    print(
                        f"[QP SELECT] LG={lg_id} Phase={phase} "
                        f"Question={qp.get('question_id')} QP={qp.get('qp_id')}"
                    )
                    return qp
    except Exception as e:
        print(f"[QP SERVICE WARNING] {type(e).__name__}: {e}")

    # 2) fallback: select_qp จาก qp_service รุ่นเก่า/ต่าง signature
    try:
        qp = select_qp(
            lg_id=lg_id,
            phase=phase,
            exclude_question_ids=list(excluded)
        )
        if qp:
            print(
                f"[QP SELECT FALLBACK] LG={lg_id} Phase={phase} "
                f"Question={qp.get('question_id')} QP={qp.get('qp_id')}"
            )
            return qp
    except Exception as e:
        print(f"[QP SELECT WARNING] {type(e).__name__}: {e}")

    # 3) fallback สุดท้าย: อ่าน QP.xlsx โดยตรง
    try:
        qp_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "QP.xlsx"
        )

        df = pd.read_excel(qp_path).dropna(how="all")

        current_lg = ""
        target_lg = str(lg_id).strip().upper()
        target_phase = str(phase).strip().lower()

        for _, row in df.iterrows():
            values = [str(v).strip() for v in row.tolist()
                      if pd.notna(v) and str(v).strip()]
            row_text = " | ".join(values)

            # LG header เช่น "LG08 ..."
            import re
            m = re.search(r"\bLG\s*0*(\d+)\b", row_text, re.IGNORECASE)
            if m:
                current_lg = f"LG{int(m.group(1)):02d}"

            raw_lg = str(row.get("LG ID", "")).strip()
            if raw_lg and raw_lg.lower() != "nan":
                current_lg = raw_lg.upper()

            qid = str(row.get("Question ID", "")).strip()
            phase_value = str(row.get("Phase", "")).strip()
            system_question = str(row.get("System Question", "")).strip()

            if not qid or qid.lower() == "nan":
                continue
            if not phase_value or phase_value.lower() == "nan":
                continue
            if not system_question or system_question.lower() == "nan":
                continue
            if current_lg != target_lg:
                continue
            if phase_value.lower() != target_phase:
                continue
            if qid.upper() in excluded:
                continue

            qp = {
                "question_id": qid,
                "lg_id": current_lg,
                "qp_id": str(row.get("QP ID", "")).strip(),
                "related_ku": str(row.get("Related KU", "")).strip(),
                "trigger": str(
                    row.get("Example User Input / Trigger", "")
                ).strip(),
                "phase": phase_value,
                "system_question": system_question,
                "question_purpose": str(
                    row.get("Question Purpose", "")
                ).strip(),
                "expect_input": str(
                    row.get("Expect Input", "")
                ).strip(),
            }

            print(
                f"[QP SELECT DIRECT] LG={target_lg} Phase={phase} "
                f"Question={qid} QP={qp['qp_id']}"
            )
            return qp

    except Exception as e:
        print(f"⚠️ QP.xlsx Direct Read Error: {type(e).__name__}: {e}")

    print(f"[QP NOT FOUND] LG={lg_id} Phase={phase}")
    return None


# ==================================================
# Initial Session Phase Selection
# ==================================================

SESSION_PHASE_FALLBACK_ORDER = ["Planning", "Monitoring", "Evaluation"]

PHASE_TO_SESSION_KEY = {
    "Planning": "PLANNING_QP",
    "Monitoring": "MONITORING_QP",
    "Evaluation": "EVALUATION_QP",
}


def _lg_has_phase_by_design(lg_id, phase):
    """
    ตรวจว่า LG นี้ถูกออกแบบให้มีขั้น phase นี้จริงหรือไม่
    (ดูจากคำถามทั้งหมดของ LG ใน QP.xlsx ไม่สนใจ exclude_question_ids
    เพราะต้องการรู้ "ดีไซน์" ไม่ใช่ "สิ่งที่เหลือให้เลือก")

    บาง LG เช่น LG01 ถูกออกแบบให้มีเฉพาะขั้น Evaluation
    ไม่ใช่ทุก LG ต้องมีครบ Planning -> Monitoring -> Evaluation
    """

    if get_qp_by_lg is None:
        # ไม่มี qp_service รุ่นที่รองรับ ถือว่าไม่ทราบดีไซน์
        # ปล่อยให้ caller ลองเรียก get_session_qp ตามปกติ
        return True

    try:
        all_questions = get_qp_by_lg(lg_id) or []
    except Exception as e:
        print(f"[SESSION PHASE WARNING] get_qp_by_lg({lg_id}) error: {e}")
        return True

    target_phase = str(phase).strip().lower()

    return any(
        str(q.get("phase", "")).strip().lower() == target_phase
        for q in all_questions
    )


def pick_initial_session_phase_and_qp(lg_id, exclude_question_ids=None):
    """
    เลือก Phase + QP เริ่มต้นของ session ใหม่ตามลำดับ
    Planning -> Monitoring -> Evaluation

    ข้าม Phase ที่ LG นี้ไม่ได้ถูกออกแบบให้มีไปเงียบ ๆ (ไม่ใช่ความผิดปกติ)
    แต่ log warning ถ้า Phase ที่ควรมีตามดีไซน์กลับไม่พบคำถามจริง
    (เช่นข้อมูลคำถามขาดหาย)

    Returns
    -------
    (phase, qp) : (str หรือ None, dict หรือ None)
    """

    for phase in SESSION_PHASE_FALLBACK_ORDER:

        if not _lg_has_phase_by_design(lg_id, phase):
            continue

        qp = get_session_qp(
            lg_id,
            phase,
            exclude_question_ids=exclude_question_ids
        )

        if qp:
            return phase, qp

        print(
            f"[SESSION PHASE WARNING] LG={lg_id} ควรมีขั้น {phase} "
            "ตามการออกแบบ แต่ไม่พบคำถามจริง (ข้อมูลคำถามอาจขาดหาย)"
        )

    return None, None


def _get_next_qp_after_algorithm(session):
    """
    เลือก QP ขั้นถัดไปหลังประเมิน Algorithm แล้วได้ MAX_ATTEMPTS_REACHED

    ข้ามไปขั้น Evaluation ทันที (ไม่แวะ Monitoring หลังส่ง Algorithm)
    ส่วน Monitoring ของ LG ที่ไม่มีขั้น Planning ยังถามตอนเริ่ม session ตามเดิม

    Returns
    -------
    (phase_key, qp) : ("EVALUATION_QP", dict หรือ None)
    """

    answered_ids = [
        q.get("question_id") for q in session.get("qp_responses", [])
    ]

    evaluation_qp = get_session_qp(
        session.get("lg_id"), "Evaluation",
        exclude_question_ids=answered_ids
    )
    return "EVALUATION_QP", evaluation_qp


# คำตอบ Monitoring ที่บอกว่า "ขาด/ลืม" บางสิ่ง
_CLAIMS_SOMETHING_MISSING = re.compile(
    r"ลืม|ขาด|ไม่มี|ตกหล่น|ยังไม่ได้|ไม่ได้ใส่|ไม่ได้เขียน"
)


_NOTHING_IDENTIFIED = "ยังไม่ได้ระบุ"


def keep_one_monitoring_case(text):
    """ฟีดแบ็ก Monitoring ต้องเป็นกรณีเดียว: ไม่ให้ "คำตอบยังไม่ได้ระบุ..." ปนกับ
    บรรทัดอื่นที่ขัดกัน ยึดบรรทัดแรกเป็นหลัก"""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]

    if len(lines) < 2:
        return "\n".join(lines)

    if _NOTHING_IDENTIFIED in lines[0]:
        return lines[0]

    return "\n".join(
        line for line in lines if _NOTHING_IDENTIFIED not in line
    )


def build_monitoring_focus_rules(student_answer):
    """กฎของฟีดแบ็ก Monitoring กรณี "มีสิ่งนั้นอยู่แล้ว" ใส่เฉพาะเมื่อคำตอบบอกว่า
    ขาด/ลืมบางสิ่ง (ถ้าใส่เสมอ AI เอาไปใช้กับคำตอบที่บอกว่าบางสิ่ง "ผิด" ด้วย)"""
    cases = []

    if _CLAIMS_SOMETHING_MISSING.search(student_answer or ""):
        cases.append(
            """ผู้ตอบบอกว่าขาดหรือลืมสิ่งใด แต่อัลกอริทึมมีสิ่งนั้นอยู่แล้ว
     (เช่น บอกว่าลืมแสดงผล แต่มีบรรทัดแสดงค่าอยู่ หรือบอกว่าลืมรับค่า
     แต่มีบรรทัดรับค่านั้นอยู่)
     -> บอกตรง ๆ ว่าในอัลกอริทึมมีสิ่งที่ระบุอยู่แล้ว ห้ามบอกว่าเป็นจุดที่ต้องแก้"""
        )

    cases += [
        """คำตอบกว้างจนไม่ได้ระบุว่าตรวจเห็นอะไร
     -> บอกสั้น ๆ แค่ว่าคำตอบยังไม่ได้ระบุสิ่งที่ตรวจเห็น""",
        """สิ่งที่ผู้ตอบชี้ เป็นปัญหาจริงเมื่อเทียบอัลกอริทึมกับข้อความโจทย์
     (เช่น ค่าหรือเงื่อนไขในอัลกอริทึมไม่ตรงกับข้อความโจทย์ แล้วผู้ตอบชี้จุดนั้น)
     -> รับทราบตรง ๆ ว่าจุดที่ระบุคือจุดที่ควรกลับไปตรวจแก้ แล้วจบประโยคทันที""",
        """กรณีอื่นหรือไม่แน่ใจ
     -> ทวนสั้น ๆ ว่าผู้ตอบระบุอะไร โดยไม่ยืนยันว่าถูกหรือผิด""",
    ]
    numbered = "\n".join(
        f"   {number}) {case}" for number, case in enumerate(cases, start=1)
    )

    return f"""1. ห้ามเปิดด้วยคำชม ห้ามชมคำตอบไม่ว่าตรงส่วนใดของข้อความ
2. สะท้อนเฉพาะสิ่งที่ผู้ตอบเขียนใน "คำตอบของคุณ" เท่านั้น
   - ห้ามอ้างว่าอัลกอริทึมขาดสิ่งที่ไม่ได้ขาดจริง
   - ห้ามเสนอข้อบกพร่องหรือประเด็นใหม่ที่ผู้ตอบไม่ได้พูดถึง
   ก่อนตอบ ให้อ่านอัลกอริทึมล่าสุดที่แนบมาทีละบรรทัด แล้วเลือกกรณีแรกที่ตรง
   (เลือกกรณีเดียวเท่านั้น):
{numbered}
   - ห้ามต่อด้วย "เพราะ..." หรือคำอธิบายว่าโจทย์กำหนดอะไร หรือควรแก้เป็นอะไร
   - ห้ามใส่ตัวเลข เครื่องหมายเปรียบเทียบ หรือคำว่า ตั้งแต่ ขึ้นไป มากกว่า
     น้อยกว่า เกิน พอดี ในฟีดแบ็ก แม้ข้อความโจทย์หรืออัลกอริทึมจะมีก็ตาม"""


# ==================================================
# ฟีดแบ็กขั้น Evaluation: สะท้อนแบบไม่ตัดสิน
# ==================================================

_EVAL_REASON = re.compile(
    r"เพราะ|เนื่องจาก|เนื่องด้วย|เหตุผล|โดย|แทนค่า|ลองแทน|ทดสอบ|ลองรัน|ดูจาก"
)
_EVAL_DONT_KNOW = re.compile(
    r"ไม่รู้|ไม่ทราบ|ไม่แน่ใจ|ไม่เข้าใจ|คิดไม่ออก|ไม่มั่นใจ|^\s*งง"
)
EVALUATION_CASE_RULES = {
    "dont_know": (
        "ผู้ตอบบอกว่าไม่รู้หรือไม่แน่ใจ: ขึ้นต้นด้วย \"ไม่เป็นไร\" แล้วสะท้อน"
        "สิ่งที่ผู้ตอบบอก"
    ),
    "reason": (
        "คำตอบมีเหตุผลประกอบ: สะท้อนคำตอบและเหตุผลหรือวิธีที่ผู้ตอบบอกว่าใช้ "
        "ไม่ตัดสินว่าคำตอบหรืออัลกอริทึมใช้ได้หรือไม่"
    ),
    "no_reason": (
        "คำตอบเป็นข้อสรุปสั้น ๆ: สะท้อนข้อสรุปที่ผู้ตอบบอกเท่านั้น "
        "ไม่เติมเหตุผลแทนผู้ตอบ"
    ),
}


def classify_evaluation_answer(student_answer):
    """"dont_know" | "reason" | "no_reason" """
    text = (student_answer or "").strip()

    if _EVAL_DONT_KNOW.search(text) and not re.search(r"เพราะ|เนื่องจาก", text):
        return "dont_know"

    return "reason" if _EVAL_REASON.search(text) else "no_reason"


def build_evaluation_reflection_prompt(
    qp, student_answer, learning_goal, context=""
):
    case = EVALUATION_CASE_RULES[classify_evaluation_answer(student_answer)]

    return f"""
คุณคือ AI Learning Assistant สะท้อนคำตอบของผู้เรียนระดับอาชีวศึกษา
ด้วยน้ำเสียงเป็นกันเองและไม่ตัดสิน
ข้อความนี้เป็นข้อความสุดท้ายของรอบ ระบบจบรอบทันที ผู้เรียนตอบต่อไม่ได้

Learning Goal: {learning_goal}
Phase: {qp.get('phase', '-')}
คำถาม QP: {qp.get('system_question', '-')}
จุดประสงค์ของคำถาม: {qp.get('question_purpose', '-')}
บริบทเพิ่มเติม: {context or '-'}

คำตอบของคุณ:
{student_answer}

หน้าที่:
1. สะท้อนสิ่งที่ผู้ตอบพูดอย่างเดียว โดยพูดกับผู้ตอบว่า "คุณ" ห้ามใช้คำว่า "นักเรียน"
   ห้ามเพิ่มข้อสังเกต คำแนะนำ หรือประเด็นที่ผู้ตอบไม่ได้พูด
   ห้ามเดาหรือเติมว่าผู้ตอบคิด หมายถึง หรือรู้สึกอย่างไรเกินจากคำที่ผู้ตอบเขียน
2. กรณีของคำตอบนี้: {case}
3. ห้ามใช้คำตัดสินหรือคำเชิงบังคับ ได้แก่ "ขาด" "ยังไม่" "ต้อง" "ไม่ได้ระบุ"
   "ควร" "ผิด" "ถูกต้อง" "ไม่ครบ" "ไม่เพียงพอ" "ไม่ชัดเจน"
4. ห้ามเฉลย ห้ามประเมินว่าคำตอบหรืออัลกอริทึมถูกหรือผิดในขั้นนี้
5. เขียนเป็นประโยคบอกเล่าเท่านั้น ห้ามถาม ห้ามใช้เครื่องหมาย "?" และห้ามชวน
   หรือขอให้ตอบต่อ เช่น "ลอง...ดู" "เล่าเพิ่ม" "...ไหม" "...หรือเปล่า"
6. ไม่ต้องให้คะแนนและไม่ต้องรายงาน progress
7. ภาษาไทยง่าย ๆ ห้ามใช้อีโมจิ ห้ามใส่หัวข้อ และห้ามขึ้นรายการเป็นข้อ ๆ

ตอบสั้น ๆ 1-2 ประโยคเท่านั้น
"""


# คำที่ห้ามปรากฏในฟีดแบ็กขั้น Evaluation (กันกรณีโมเดลไม่ทำตาม prompt)
# "ต้อง" ครอบคลุม "ถูกต้อง" และ "จำเป็นต้อง" ด้วย
EVALUATION_FORBIDDEN_WORDS = (
    "ขาด", "ยังไม่", "ต้อง", "ไม่ได้ระบุ", "ควร", "ผิด", "ไม่ถูก", "ถูกแล้ว",
    "ไม่ครบ", "ไม่เพียงพอ", "ไม่ชัดเจน",
)
EVALUATION_FALLBACKS = {
    "dont_know": "ไม่เป็นไร คุณบอกตามตรงว่าตอนนี้ไม่แน่ใจ",
    "reason": "คุณบอกคำตอบของตัวเองพร้อมเหตุผลประกอบ",
    "no_reason": "คุณบอกคำตอบของตัวเองแล้ว",
}
# คำถาม: มี "?" หรือคำถามท้ายประโยค ; "ไหม" "หรือเปล่า" อยู่ตรงไหนก็นับ
_EVAL_QUESTION = re.compile(
    r"\?|？|ไหม(?!้)|หรือเปล่า|รึเปล่า|หรือป่าว"
    r"|(?:หรือไม่|หรือยัง|อย่างไร|ยังไง|อะไร|เท่าไร|เท่าไหร่|ทำไม|ข้อไหน"
    r"|บรรทัดไหน|ตรงไหน|แบบไหน|บ้าง)"
    r"\s*(?:ครับ|คับ|คะ|ค่ะ|นะ)*[\s.!…\"')]*$"
)
# คำชวนให้ตอบหรือทำต่อ ; "ลอง...ดูแล้ว" และ "ลอง...ดูจาก" คือการเล่าสิ่งที่ทำ
_EVAL_INVITATION = re.compile(
    r"ลอง[^.!?\n]*?ดู(?!แล้ว|จาก)|^(?:อยากให้|แล้ว)?ลอง|เล่าเพิ่ม|เล่าให้ฟัง"
    r"|(?:บอก|อธิบาย|แชร์)(?:เรา|ครู|ฉัน)?(?:เพิ่ม|ต่อ|ให้ฟัง)|ชวน|อยากให้"
    r"|อยากรู้|อยากฟัง"
)
# ตัดแบ่งก่อนคำชวนที่ต่อท้ายด้วยช่องว่าง เพื่อเก็บส่วนสะท้อนข้างหน้าไว้
_EVAL_SPLIT = re.compile(
    r"(?<=[.!?？…])\s+|\n+"
    r"|\s+(?=(?:แล้ว)?ลอง(?:เล่า|ดู|คิด|บอก|อธิบาย|สังเกต|ตรวจ|ทบทวน|กลับ)"
    r"|อยากให้|ชวน)"
)


def has_forbidden_evaluation_word(text):
    return any(word in (text or "") for word in EVALUATION_FORBIDDEN_WORDS)


def is_evaluation_question_or_invitation(sentence):
    text = (sentence or "").strip()

    return bool(_EVAL_QUESTION.search(text) or _EVAL_INVITATION.search(text))


def sanitize_evaluation_feedback(text, student_answer):
    """ตัดประโยค/บรรทัดที่มีคำตัดสิน คำเชิงบังคับ คำถาม หรือคำชวนให้ตอบต่อ
    (บอทจบรอบทันทีหลังข้อความนี้) ถ้าไม่เหลือเนื้อหา (หรือกรณี "ไม่รู้" ที่ไม่มี
    "ไม่เป็นไร") ใช้ข้อความกลางตามแบบของคำตอบ"""
    case = classify_evaluation_answer(student_answer)
    kept = []

    for sentence in _EVAL_SPLIT.split(text or ""):
        sentence = sentence.strip()

        if (
            sentence
            and not has_forbidden_evaluation_word(sentence)
            and not is_evaluation_question_or_invitation(sentence)
        ):
            kept.append(sentence)

    cleaned = "\n".join(kept)

    if not cleaned or (case == "dont_know" and "ไม่เป็นไร" not in cleaned):
        return EVALUATION_FALLBACKS[case]

    return cleaned


def build_qp_feedback_prompt(qp, student_answer, learning_goal, context=""):
    phase = qp.get('phase', '-')

    if phase == "Evaluation":
        return build_evaluation_reflection_prompt(
            qp, student_answer, learning_goal, context
        )

    answer_key_rule = """3. ห้ามชี้หรือเฉลยจุดที่ควรตรวจสอบโดยตรง และห้ามแก้ให้ตรง ๆ แม้พบความเข้าใจผิด
   (เช่น สับสนระหว่าง loop กับ condition) ให้ชี้เป็นข้อสังเกตแบบประโยคบอกเล่า
   สั้น ๆ แทนว่าจุดไหนควรกลับไปทบทวนอีกครั้ง โดยไม่บอกคำตอบ"""

    if phase == "Monitoring":
        focus_rules = build_monitoring_focus_rules(student_answer)
        answer_key_rule = """3. ห้ามบอกค่าที่ถูกต้อง ห้ามเฉลย และห้ามแก้อัลกอริทึมให้"""
    else:
        focus_rules = """1. สะท้อนคำตอบอย่างสั้นและตรงประเด็น
2. ชี้ให้เห็นเฉพาะจุดที่ปรากฏจริงในคำตอบว่าคิดหรือวางแผนได้ดี
   ถ้าไม่มีจุดที่ทำได้ดีจริง ให้ข้ามส่วนนี้ไปเลย ห้ามชมลอย ๆ"""

    return f"""
คุณคือ AI Learning Assistant ทำหน้าที่เป็นผู้ช่วยด้าน Metacognition

Learning Goal: {learning_goal}
Phase: {phase}
คำถาม QP: {qp.get('system_question', '-')}
จุดประสงค์ของคำถาม: {qp.get('question_purpose', '-')}
สิ่งที่คาดหวังให้ผู้เรียนตอบ: {qp.get('expect_input', '-')}
บริบทเพิ่มเติม: {context or '-'}

คำตอบของคุณ:
{student_answer}

หน้าที่:
พูดกับผู้ตอบว่า "คุณ" ห้ามใช้คำว่า "นักเรียน"
{focus_rules}
{answer_key_rule}
4. ห้ามสร้างคำถามใด ๆ ในข้อความ feedback โดยเด็ดขาด ห้ามลงท้ายด้วยคำถาม
   และห้ามใช้เครื่องหมาย "?" ในข้อความเลยไม่ว่าจุดใด feedback ต้องเป็น
   ประโยคบอกเล่า (statement) ทุกประโยค ระบบจะส่งคำถามขั้นถัดไปเองใน
   ข้อความแยกต่างหากอยู่แล้ว ไม่ต้องถามเองในนี้
5. ห้ามสร้างคำถาม Metacognition ใหม่ คำถามลักษณะนี้ต้องมาจาก QP.xlsx ที่ระบบเลือกให้เท่านั้น
6. ไม่ต้องให้คะแนนและไม่ต้องรายงาน progress
7. ภาษาไทย เหมาะกับนักเรียนระดับอาชีวศึกษา
8. ห้ามใช้อีโมจิ ห้ามใส่หัวข้อ และห้ามขึ้นรายการเป็นข้อ ๆ

feedback ทั้งหมดต้องสั้น 1-2 ประโยคเท่านั้น เป็นประโยคบอกเล่าล้วน
ห้ามมีประโยคคำถามหรือเครื่องหมาย "?" แม้แต่ที่เดียว
"""


def build_learn_reflection_prompt(question, concept_text, ai_answer=None):
    """
    !learn ไม่มีโจทย์ให้วิเคราะห์ คำถามจึงต้องมาจากเนื้อหาที่เพิ่งอธิบาย
    ไปเท่านั้น (concept_text / ai_answer) ไม่ใช่ QP.xlsx ที่ออกแบบมา
    สำหรับโจทย์จริง
    """
    explained_text = ai_answer or concept_text

    return f"""
เนื้อหาที่เพิ่งอธิบายให้ผู้เรียนอ่านไป:
{explained_text}

คำถามเดิมของผู้เรียน (ใช้เป็นบริบทประกอบเท่านั้น):
{question}

สร้างคำถามสะท้อนคิด 1 ข้อ ที่ให้ผู้เรียนคิดต่อจากเนื้อหาข้างต้นโดยตรง

ข้อกำหนด:
1. คำถามต้องเกี่ยวกับเนื้อหาที่อธิบายไว้ข้างต้นโดยตรงเท่านั้น
2. ห้ามอ้างถึงคำว่า "โจทย์" หรือ "สถานการณ์" ใด ๆ เพราะเนื้อหานี้
   ไม่มีโจทย์หรือสถานการณ์ให้วิเคราะห์
3. ห้ามถามเกี่ยวกับสิ่งที่ไม่ได้อยู่ในเนื้อหาข้างต้น
4. คำถามต้องสั้นมาก ไม่เกิน 1 ประโยค ห้ามเป็นประโยคซ้อนหลายเงื่อนไข
   หรือมีคำเชื่อมหลายจุดในประโยคเดียว
5. ใช้คำง่าย ๆ แบบที่ครูถามคุยกับเด็กมัธยมปลาย (ปวช.1) ทั่วไป
   ไม่ใช่ภาษาวิชาการหรือภาษาตำรา
6. ให้ถามสิ่งที่ผู้เรียนสังเกตหรือนึกภาพออกได้จากชีวิตจริง
   ไม่ใช่ถามนิยามหรือทฤษฎีตรง ๆ
7. ห้ามใช้ศัพท์เทคนิคที่ฟังดูเป็นทางการในตัวคำถาม เช่น "ดำเนินการ"
   "ลำดับ" "ตัดสินใจเพิ่มเติม" ให้ใช้คำพูดทั่วไปแทน เช่น "ทำ"
   "เกิดอะไรขึ้น" "ต่างกันยังไง"
8. ตัวอย่างคำถามที่ดี (สั้น ใช้คำง่าย ถามจากชีวิตจริง):
   - "ถ้าทำขั้นตอนผิดลำดับ จะเกิดอะไรขึ้น?"
   - "loop ต่างจากการทำงานปกติยังไง?"
9. ตัวอย่างคำถามที่ห้ามถามแบบนี้ (ซับซ้อน ยาว ใช้ศัพท์วิชาการเกินไป):
   - "ทำไมการเขียนโปรแกรมแบบ Sequence จึงต้องดำเนินการทีละขั้นตอน
     จากบนลงล่างโดยไม่มีการเปลี่ยนลำดับหรือตัดสินใจเพิ่มเติม?"
"""


def build_learn_feedback_prompt(question, student_answer, learning_goal):
    """
    Feedback ของ !learn: ประเมินความเข้าใจจากคำตอบต่อคำถามสะท้อนคิด 1 ข้อ
    แล้วจบทันที ไม่มีขั้นถัดไปให้ต่อ (ต่างจาก build_qp_feedback_prompt ที่
    ระบบจะส่งคำถามขั้นถัดไปต่อเสมอ)
    """
    return f"""
คุณคือ AI Learning Assistant ทำหน้าที่ประเมินความเข้าใจของผู้เรียนระดับ ปวช.1
จากคำถามสะท้อนคิดสั้น ๆ เพียง 1 ข้อ (ไม่มีโจทย์หรือสถานการณ์ใด ๆ ให้วิเคราะห์)

Learning Goal: {learning_goal}
คำถามที่ถาม: {question}

คำตอบของคุณ:
{student_answer}

หน้าที่:
1. ประเมินว่าคำตอบแสดงความเข้าใจเนื้อหาหรือไม่ แล้วให้ feedback สั้น ๆ
   โดยพูดกับผู้ตอบว่า "คุณ" ห้ามใช้คำว่า "นักเรียน"
2. ชี้ให้เห็นเฉพาะจุดที่ปรากฏจริงในคำตอบว่าเข้าใจถูกต้อง ถ้าไม่มีจุดที่
   ทำได้ดีจริง ให้ข้ามส่วนนี้ไปเลย ห้ามชมลอย ๆ
3. ห้ามเฉลยคำตอบที่ถูกต้องตรง ๆ แม้พบความเข้าใจผิด ให้ชี้เป็นข้อสังเกต
   แบบประโยคบอกเล่าสั้น ๆ แทนว่าจุดไหนควรกลับไปทบทวนอีกครั้ง
4. ห้ามสร้างคำถามใด ๆ ในข้อความนี้โดยเด็ดขาด ห้ามลงท้ายด้วยคำถาม และ
   ห้ามใช้เครื่องหมาย "?" เพราะบทเรียนนี้จบทันทีหลังข้อความนี้ ไม่มี
   คำถามขั้นถัดไป ไม่มี hint และไม่มีขั้นตอนใด ๆ ต่อจากนี้อีก
5. ไม่ต้องให้คะแนนและไม่ต้องรายงาน progress
6. ภาษาไทย เหมาะกับนักเรียนระดับ ปวช.1

feedback ทั้งหมดต้องสั้น ไม่เกิน 2-3 ประโยค เป็นประโยคบอกเล่าล้วน
ห้ามมีประโยคคำถามหรือเครื่องหมาย "?" แม้แต่ที่เดียว
"""


DEBUG_MONITORING_RECORDED_MESSAGE = "บันทึกคำตอบของคุณแล้ว"

# ข้อความเชิญส่งอัลกอริทึม แยกตาม ALGORITHM_INPUT_MODE
SEND_ALGORITHM_MESSAGES = {
    "both": (
        "ส่งอัลกอริทึมของคุณมาได้เลย (ใส่หมายเลขข้อ)\n"
        "ถ่ายภาพกรอบอัลกอริทึมส่งได้ หรือพิมพ์ส่งก็ได้"
    ),
    "photo": (
        "ส่งอัลกอริทึมของคุณมาได้เลย (ใส่หมายเลขข้อ)\n"
        "ถ่ายภาพกรอบอัลกอริทึมส่งมา"
    ),
    "text": "ส่งอัลกอริทึมของคุณมาได้เลย (ใส่หมายเลขข้อ)",
}

_DEBUG_SEND_INTRO = (
    "ส่งอัลกอริทึม (Algorithm) ที่แก้ไขแล้วของคุณ "
    "พร้อมอธิบายสั้น ๆ ว่าอัลกอริทึมเดิมผิดอย่างไร และคุณแก้ไขอะไรไป\n"
)
# โจทย์ตรวจสอบจุดผิด (P10-P12)
DEBUG_SEND_ALGORITHM_MESSAGES = {
    "both": (
        _DEBUG_SEND_INTRO
        + "ถ่ายภาพกรอบอัลกอริทึมส่งได้ หรือพิมพ์ส่งก็ได้\n"
        "ถ้าพิมพ์ ให้พิมพ์อัลกอริทึมทีละบรรทัด แล้วขึ้นบรรทัดใหม่ "
        "เขียนว่า \"อธิบาย:\" ตามด้วยเหตุผล"
    ),
    # ภาพส่งได้เฉพาะอัลกอริทึม คำอธิบายจะถูกถามต่อหลังได้ 🟢 ตามเดิม
    "photo": (
        "ถ่ายภาพกรอบอัลกอริทึม (Algorithm) ที่แก้ไขแล้วของคุณส่งมาได้เลย"
    ),
    "text": (
        _DEBUG_SEND_INTRO
        + "พิมพ์อัลกอริทึมทีละบรรทัด แล้วขึ้นบรรทัดใหม่ "
        "เขียนว่า \"อธิบาย:\" ตามด้วยเหตุผล"
    ),
}


def send_algorithm_message(debug=False):
    """ข้อความเชิญส่งอัลกอริทึมตามโหมดปัจจุบัน"""
    messages = (
        DEBUG_SEND_ALGORITHM_MESSAGES if debug else SEND_ALGORITHM_MESSAGES
    )

    return messages[ALGORITHM_INPUT_MODE]


# คำถาม Monitoring แบบแทนค่า (ครั้งแรกได้ 🟢 หรืออัลกอริทึมใช้ตัวเลขตายตัว)
SUBSTITUTE_QUESTION_TEMPLATE = (
    "ถ้าข้อมูลเปลี่ยนเป็น {values} อัลกอริทึมของเธอจะแสดงผล{what}"
)


def build_substitute_question(session):
    """คำถามแทนค่าจาก alt_values ของโจทย์ (None = โจทย์ไม่มีค่าให้แทน)
    ไม่บอกว่าผิดตรงไหนและไม่บอกสูตร"""
    values = session.get("alt_values")

    if not values:
        return None

    what = (
        "อะไร" if "ผลการตรวจสอบ" in str(session.get("expected_output") or "")
        else "เท่าไร"
    )

    return SUBSTITUTE_QUESTION_TEMPLATE.format(values=values, what=what)


# ภาพ/ไฟล์ล้วน ๆ ในขั้นที่ต้องพิมพ์ตอบ
TYPE_YOUR_ANSWER_MESSAGE = "ขั้นนี้ให้พิมพ์ตอบนะ"
GOOD_WITHOUT_STRENGTH_TEXT = "ถูกต้องแล้ว"
MONITORING_LEAD_LINE = (
    "ตอบสั้น ๆ ตามที่ตรวจเห็น (ยังไม่ต้องส่งอัลกอริทึมใหม่)"
)
MONITORING_ALGORITHM_REMINDER = (
    "ตอนนี้ขอให้ตอบคำถามก่อนว่าตรวจแล้วเห็นอะไร "
    "(ยังไม่ต้องส่งอัลกอริทึมใหม่)"
)


# เลขข้อ เช่น "1." "2)" (รวมเลขไทย เขียนติดกันได้) ไม่นับเลขทศนิยมอย่าง 2.5
_NUMBERED_ITEM = re.compile(r"(?<![\d.])\d{1,2}\s?[.)](?!\d)")


def looks_like_algorithm_in_monitoring(text):
    """ข้อความในขั้น Monitoring ดูเหมือนส่งอัลกอริทึมมา:
    มี "เริ่มต้น" และ ("จบ" หรือ "แสดงผล")
    และ (มีบรรทัดไม่ว่างตั้งแต่ 3 บรรทัด หรือมีเลขข้อตั้งแต่ 2 ข้อ)"""
    text = text or ""

    if not ("เริ่มต้น" in text and ("จบ" in text or "แสดงผล" in text)):
        return False

    non_empty_lines = [line for line in text.splitlines() if line.strip()]

    return (
        len(non_empty_lines) >= 3
        or len(_NUMBERED_ITEM.findall(text)) >= 2
    )


ROUND_COMPLETE_MESSAGE = "จบรอบนี้แล้ว"
LEVEL_ICONS = {"GOOD": "🟢", "PARTIAL": "🟡"}

# อีโมจิ/สัญลักษณ์ภาพ ยกเว้นสีสถานะ 🟢🟡🔴 (⚪ ใช้ในข้อความตีกลับของระบบเท่านั้น
# ไม่ได้ผ่านตัวกรองนี้)
_EMOJI_PATTERN = re.compile(
    "(?![\U0001F7E2\U0001F7E1\U0001F534])"
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u23E9-\u23FA"
    "\uFE0F\u200D]"
)


def clean_bot_text(text):
    """ตัดอีโมจิและเครื่องหมายหัวข้อ markdown ออกจากข้อความที่ AI สร้าง
    (ใช้ตอนแสดงผลเท่านั้น ไม่แก้ค่าที่บันทึกลง log)"""
    text = _EMOJI_PATTERN.sub("", str(text or ""))
    text = re.sub(r"(?m)^[ \t]*#{1,6}[ \t]+", "", text)

    return re.sub(r"(?m)^[ \t]+|[ \t]+$", "", text).strip()


def format_result_message(
    level, feedback, strength, improvement, auto_green=False
):
    """
    ผลวิเคราะห์อัลกอริทึมเป็นข้อความเดียวสั้น ๆ:
        🟡/🔴  ส่วนที่ถูก: ... / ส่วนที่ควรดูอีกครั้ง: ...
        🟢     ถูกต้อง: ... / ลองดูอีกครั้ง: ...
    บรรทัดส่วนที่ถูก = จุดแข็ง ; บรรทัดที่ควรดู = สิ่งที่ควรเพิ่มเติม (ถ้าว่างและยัง
    ไม่ได้ 🟢 ใช้ Feedback แทน) ไม่เอา Feedback ที่อาจเป็นคำติไปติดป้ายส่วนที่ถูก
    """

    def one_line(value):
        value = " ".join(clean_bot_text(value).split())
        return "" if value == "-" else value

    # กรองคำชมก่อนยุบบรรทัด เพื่อให้แยกประโยคชมกับประโยคติได้
    def without_praise(value):
        return one_line(strip_praise_from_retry(clean_bot_text(value)))

    retry_candidates = (without_praise(improvement), without_praise(feedback))
    feedback, strength, improvement = (
        one_line(feedback), one_line(strength), one_line(improvement)
    )

    if level == "GOOD":
        # auto green: Feedback คือข้อความที่ตัวตรวจยืนยัน
        correct = feedback if auto_green else (strength or feedback)
        retry = improvement
    else:
        correct = strength
        # ใต้หัวข้อ "ส่วนที่ควรดูอีกครั้ง" ต้องไม่มีคำชมปน
        retry = next(
            (text for text in retry_candidates if text), NORMAL_RETRY_MESSAGE
        )

    lines = []
    correct_label, retry_label = (
        ("ถูกต้อง", "ลองดูอีกครั้ง") if level == "GOOD"
        else ("ส่วนที่ถูก", "ส่วนที่ควรดูอีกครั้ง")
    )

    if correct:
        lines.append(f"{correct_label}: {correct}")
    elif level == "GOOD":
        lines.append(GOOD_WITHOUT_STRENGTH_TEXT)

    if retry:
        lines.append(f"{retry_label}: {retry}")

    icon = LEVEL_ICONS.get(level, "🔴")

    return f"{icon} " + "\n".join(lines)


NORMAL_RETRY_MESSAGE = (
    "ลองเทียบอัลกอริทึมของคุณกับสิ่งที่โจทย์ต้องการอีกครั้ง"
)


# คำใบ้ก่อนส่งครั้งที่สองของโจทย์ LG02 (คลังคำใบ้มีข้อความเดียวต่อคำถาม QP จึง
# เลือกตามโจทย์ที่นี่): บอกวิธีตรวจ ไม่บอกค่า ; โจทย์อื่นใช้ข้อความจากคลังตามเดิม
MULTIPLIER_HINT = (
    "ลองเทียบตัวเลขจำนวนที่เขียนกับโจทย์ทีละบรรทัด "
    "ว่าของแต่ละอย่างมีกี่หน่วย{per}ที่โจทย์ระบุ"
)
CONDITION_HINT = (
    "ลองสมมติค่าหลาย ๆ แบบ แล้วไล่ทำตามเงื่อนไขที่เขียนทีละกรณี "
    "เทียบผลกับข้อความในโจทย์"
)
LOOP_HINT = (
    "ลองสมมติข้อมูลสั้น ๆ แล้วไล่ทำตามอัลกอริทึมทีละรอบ จดค่าของตัวแปรทุกรอบ "
    "ดูว่าเปลี่ยนไปตามที่ต้องการหรือไม่"
)
SUBMISSION_HINTS = {
    **{
        problem_id: MULTIPLIER_HINT.format(per=per)
        for problem_id, per in (
            ("P01", "ต่อ 1 ชุด"), ("P02", "ต่อนักเรียน 1 คน"),
            ("P03", "ต่อ 1 กลุ่ม"), ("P13", "ต่อผู้เข้าร่วม 1 คน"),
        )
    },
    **dict.fromkeys(CONDITION_PROBLEMS, CONDITION_HINT),
    **dict.fromkeys(LOOP_PROBLEMS, LOOP_HINT),
}


def hint_text_for(session, hint):
    """ข้อความคำใบ้ของโจทย์ใน session หรือข้อความจากคลังคำใบ้"""
    return SUBMISSION_HINTS.get(session.get("problem_id")) or hint.get(
        "Hint Text", "ลองพิจารณาคำถามอีกครั้ง"
    )


def build_submission_hint(session):
    """
    ข้อความคำใบ้ระดับ 1 หลังส่งอัลกอริทึมที่ยังไม่ได้ 🟢 (ใช้ทั้ง 🟡 และ 🔴)
    บันทึกการใช้คำใบ้ลง log เมื่อมีคำใบ้ในคลัง
    """
    hint = get_hint(
        question_id=(
            session.get("hint_question_id") or session.get("question_id")
        ),
        hint_level=MAX_HINT_LEVEL
    )

    if not hint:
        return (
            "ลองทบทวนอีกครั้ง\n"
            "ลองเชื่อมโยงองค์ประกอบสำคัญของโจทย์ แล้วปรับอัลกอริทึม (Algorithm) ของคุณ"
        )

    hint_text = hint_text_for(session, hint)
    session["hint_level"] = MAX_HINT_LEVEL
    add_hint_usage(
        session_id=session.get("session_id"),
        hint_question_id=hint.get("Question ID"),
        hint_level=MAX_HINT_LEVEL,
        hint_text=hint_text,
        attempt=session.get("attempt", 1)
    )

    return (
        f"คำใบ้: {hint_text}\n"
        "ลองปรับอัลกอริทึม (Algorithm) แล้วส่งคำตอบมาอีกครั้ง"
    )


def pick_post_algorithm_monitoring_qp(session):
    """
    คำถาม Monitoring ที่ต้องถามหลังส่งอัลกอริทึมครั้งแรก หรือ None ถ้า session
    นี้ตอบ Monitoring ไปแล้ว (LG ที่ไม่มีขั้น Planning ถามตั้งแต่ตอนเริ่ม)
    หรือ LG ไม่มีขั้น Monitoring ตามดีไซน์
    """
    responses = session.get("qp_responses", [])

    if any(
        q.get("phase") in {"MONITORING_QP", "MONITORING_QP_POST_ALGORITHM"}
        for q in responses
    ):
        return None

    lg_id = session.get("lg_id")

    if not _lg_has_phase_by_design(lg_id, "Monitoring"):
        return None

    return get_session_qp(
        lg_id, "Monitoring",
        exclude_question_ids=[q.get("question_id") for q in responses]
    )


def _latest_counter_problem(session, qp):
    """ขั้น Monitoring และอัลกอริทึมล่าสุดอัปเดตตัวนับผิดรูปแบบ"""
    if qp.get("phase") != "Monitoring":
        return False

    latest = (session.get("attempt_history") or [{}])[-1]

    return bool(bad_counter_updates(
        latest.get("student_answer"), session.get("problem_id")
    ))


# ข้อความสำรองเมื่อเรียก AI ไม่สำเร็จ: ไม่ตัดสินคำตอบ ไม่เรียก AI
QP_FALLBACK_MESSAGE = "บันทึกคำตอบของคุณแล้ว ไปขั้นต่อไปได้เลย"
REFLECTION_FALLBACK_MESSAGE = "บันทึกคำตอบของคุณแล้ว"
EVALUATION_UNAVAILABLE_PREFIX = (
    "ตอนนี้ระบบยังตรวจคำตอบไม่ได้ ครั้งนี้ยังไม่นับเป็นครั้งที่ตอบ รอสักครู่แล้ว"
)
EVALUATION_UNAVAILABLE_PHOTO_MESSAGE = (
    f'{EVALUATION_UNAVAILABLE_PREFIX}พิมพ์ "ถูกต้อง" อีกครั้ง'
)
EVALUATION_UNAVAILABLE_TEXT_MESSAGE = (
    f"{EVALUATION_UNAVAILABLE_PREFIX}ส่งข้อความเดิมอีกครั้ง"
)
AI_WAIT_MESSAGE = "ยังประมวลผลอยู่ รอสักครู่นะ ไม่ต้องส่งซ้ำ"
AI_BUSY_MESSAGE = (
    "ยังประมวลผลคำตอบก่อนหน้าอยู่ ข้อความล่าสุดยังไม่ถูกรับ รอผลก่อนนะ"
)

# user_id -> AiTurn (มีคีย์ = กำลังเรียก AI ของคนนี้)
ai_turns_in_progress = {}


async def reject_while_ai_busy(message):
    """กำลังเรียก AI ของผู้ใช้คนนี้อยู่: ไม่รับข้อความใหม่ (แจ้งครั้งเดียว)"""
    turn = ai_turns_in_progress.get(message.author.id)

    if turn is None:
        return False

    if not turn.notified:
        turn.notified = True
        await message.channel.send(AI_BUSY_MESSAGE)

    return True


async def claim_ai_turn(message, claims):
    """จองรอบ AI ของผู้ใช้ (ตรวจและจองโดยไม่มี await คั่น) คืน False = มีรอบค้าง"""
    if await reject_while_ai_busy(message):
        return False

    turn = resilience.AiTurn(asyncio.current_task())
    ai_turns_in_progress[message.author.id] = turn
    claims.append((message.author.id, turn))

    return True


async def handle_qp_response(message, session):
    """ประมวลผลคำตอบ QP โดยไม่ใช้ attempt ของ Adaptive Practice"""
    phase = session.get("phase", "")
    qp = session.get("active_qp") or {}
    student_answer = message.content.strip()

    # ขั้น Monitoring: ครั้งแรกที่ส่งอัลกอริทึมมาแทนคำตอบ ให้เตือนแล้วถามคำถามเดิมซ้ำ
    # ไม่บันทึกเป็นคำตอบ ไม่เรียก AI ไม่ให้คำใบ้ ไม่นับครั้งที่ส่ง
    # ครั้งที่สองถือเป็นคำตอบตามปกติ
    if (
        phase in {"MONITORING_QP", "MONITORING_QP_POST_ALGORITHM"}
        and not session.get("monitoring_algorithm_reminded")
        and looks_like_algorithm_in_monitoring(student_answer)
    ):
        session["monitoring_algorithm_reminded"] = True
        await send_long_message(
            message.channel,
            f"{MONITORING_ALGORITHM_REMINDER}\n\n"
            f"{qp.get('system_question', '-')}"
        )
        return

    # โจทย์ตรวจสอบจุดผิด (P10-P12) คำตอบ Monitoring ข้อแรก: ไม่เรียก Typhoon
    # ไม่ให้ฟีดแบ็ก แค่บันทึกคำตอบ (feedback ใน log เป็น None = ไม่มีฟีดแบ็ก)
    # คำถามแทนค่า: ไม่เรียก AI กันการบอกจุดผิดหรือสูตร
    substitute_answer = (
        phase == "MONITORING_QP_POST_ALGORITHM"
        and bool(session.get("substitute_monitoring"))
    )
    skip_feedback = (
        bool(session.get("bug_info")) and phase == "MONITORING_QP"
    ) or substitute_answer
    # Monitoring หลังส่งอัลกอริทึมของโจทย์ debug ยังมีฟีดแบ็ก แต่ต้องผ่านตัวกรอง
    is_debug_monitoring = (
        bool(session.get("bug_info")) and phase == "MONITORING_QP_POST_ALGORITHM"
    )
    qp_feedback = None
    used_fallback = False
    fallback_reason = None

    if not skip_feedback:
        processing = await message.channel.send("กำลังสะท้อนคำตอบของคุณ...")
        try:
            prompt = build_qp_feedback_prompt(
                qp, student_answer, session.get("learning_goal", "-"),
                session.get("practice_prompt", "")
            )

            # Monitoring: ข้อความโจทย์ อัลกอริทึมล่าสุดกับผลประเมิน และกฎ "ตั้งแต่ N"
            # (ไม่ส่งเฉลย/Edge case)
            if qp.get("phase") == "Monitoring":
                latest = (session.get("attempt_history") or [{}])[-1]
                prompt += build_monitoring_context_note(
                    session.get("algorithm_question"),
                    latest.get("student_answer"),
                    latest.get("understanding_level")
                )

            counter_bad = _latest_counter_problem(session, qp)

            if counter_bad:
                prompt += build_counter_note(session.get("problem_id"))

            if is_debug_monitoring:
                prompt += DEBUG_MONITORING_FEEDBACK_RULES

            async with resilience.wait_notice(message.channel, AI_WAIT_MESSAGE):
                qp_feedback = await resilience.call_typhoon(
                    ask_ai, prompt, resilience.QP_POLICY,
                    f"qp_{phase.lower()}"
                )
        except Exception as e:
            used_fallback = True
            fallback_reason = resilience.fallback_reason_of(e)
            qp_feedback = (
                REFLECTION_FALLBACK_MESSAGE if phase == "EVALUATION_QP"
                else QP_FALLBACK_MESSAGE
            )
            print(f"⚠️ QP Response Error: {type(e).__name__}: {e}")
        finally:
            try:
                await processing.delete()
            except Exception:
                pass

        check_turn_not_cancelled(message)

        # ข้อความสำรองไม่ใช่ข้อความ AI จึงไม่ผ่านตัวกรองด้านล่าง
        if not used_fallback:
            # Monitoring: ห้ามเอ่ยค่าขอบ/กรณีพอดี (นักเรียนยังต้องส่งอัลกอริทึมอีกครั้ง)
            if qp.get("phase") == "Monitoring" and qp_feedback:
                filtered, removed = sanitize_monitoring_feedback(
                    qp_feedback, session.get("algorithm_question")
                )

                if removed:
                    log_monitoring_feedback_filtered(
                        qp_feedback, filtered, student_answer
                    )
                    qp_feedback = filtered

            if _latest_counter_problem(session, qp) and qp_feedback:
                qp_feedback, advised_wrong = remove_bad_counter_advice(qp_feedback)

                # ขั้น Evaluation จบรอบทันที จึงไม่ต่อคำถามนำ
                if advised_wrong and phase != "EVALUATION_QP":
                    qp_feedback = (
                        f"{qp_feedback}\n"
                        f"{counter_guide_question(session.get('problem_id'))}"
                    ).strip()

            if qp.get("phase") == "Monitoring" and qp_feedback:
                latest = (session.get("attempt_history") or [{}])[-1]
                qp_feedback, _ = remove_false_condition_claims(
                    qp_feedback, latest.get("student_answer")
                )
                qp_feedback = (
                    keep_one_monitoring_case(qp_feedback)
                    or MONITORING_NEUTRAL_SENTENCE
                )

            # ขั้น Evaluation: กันคำตัดสิน/คำเชิงบังคับ คำถาม และคำชวนให้ตอบต่อ
            if phase == "EVALUATION_QP":
                filtered = sanitize_evaluation_feedback(
                    clean_bot_text(qp_feedback), student_answer
                )

                if filtered != clean_bot_text(qp_feedback):
                    log_evaluation_feedback_filtered(
                        qp_feedback, filtered, student_answer
                    )

                qp_feedback = filtered

            if is_debug_monitoring:
                # ห้ามยืนยัน/ปฏิเสธจุดที่ผู้เรียนบอก ห้ามระบุตำแหน่งบั๊กหรือวิธีแก้
                qp_feedback = sanitize_debug_monitoring_feedback(
                    qp_feedback, session.get("bug_info"), session.get("model_answer")
                )

            # กันเฉลย (ด่านสุดท้าย) เหมือนข้อความตรวจ: ผู้เรียนที่ยังไม่ได้ 🟢
            # ห้ามเห็นค่า/บรรทัดคำตอบที่ถูก
            if session.get("last_understanding_level") != "GOOD":
                latest = (session.get("attempt_history") or [{}])[-1]
                qp_feedback = guard_reflection_leaks(
                    qp_feedback,
                    {counter_guide_question(session.get("problem_id"))},
                    f"{student_answer}\n{latest.get('student_answer') or ''}",
                    session.get("model_answer"),
                    session.get("algorithm_question"),
                    session.get("problem_id"),
                    MONITORING_NEUTRAL_SENTENCE
                    if phase.startswith("MONITORING")
                    else REFLECTION_FALLBACK_MESSAGE
                )

    shown_feedback = clean_bot_text(qp_feedback)

    add_metacognitive_response(
        session_id=session.get("session_id"),
        phase=qp.get("phase", phase),
        question_id=qp.get("question_id"),
        qp_id=qp.get("qp_id"),
        system_question=qp.get("system_question"),
        student_answer=student_answer,
        feedback=qp_feedback,
        is_fallback=used_fallback,
        fallback_reason=fallback_reason
    )

    session.setdefault("qp_responses", []).append({
        "question_id": qp.get("question_id"),
        "qp_id": qp.get("qp_id"),
        "phase": phase,
        "question": qp.get("system_question"),
        "student_answer": student_answer,
        "feedback": qp_feedback,
    })

    if phase == "PLANNING_QP":
        # ส่ง feedback ของคำถามวางแผนก่อน (Planning มีแค่ 1 คำถามต่อ session)
        await send_long_message(message.channel, shown_feedback)

        # PLANNING_QP ตอนนี้มาจาก session ที่ทำโจทย์จาก Problem Bank เท่านั้น
        # (!learn มี handle_learn_response ของตัวเองแยกต่างหาก ไม่ผ่านจุดนี้)
        # จึงไปลงมือเขียน Algorithm เสมอ ไม่ว่า LG ที่แท็กไว้กับโจทย์จะเป็น
        # อะไรก็ตาม Monitoring ถูกย้ายไปถามหลังประเมิน Algorithm แล้วแทน
        # (ดู MONITORING_QP_POST_ALGORITHM ด้านล่าง) ไม่ใช่ก่อนส่ง Algorithm
        lg_id = session.get("lg_id")

        # แอบดูว่า Monitoring ข้อไหนจะถูกถามทีหลัง เพื่อผูก hint_question_id
        # ไว้ล่วงหน้า (คำใบ้ระหว่างเขียน Algorithm อ้างอิงคำถาม Monitoring
        # ของ LG นี้เหมือนเดิม แม้จะยังไม่ถามจริงตอนนี้ก็ตาม)
        if _lg_has_phase_by_design(lg_id, "Monitoring"):
            upcoming_monitoring_qp = get_session_qp(
                lg_id, "Monitoring",
                exclude_question_ids=[
                    q.get("question_id") for q in session.get("qp_responses", [])
                ]
            )
            if upcoming_monitoring_qp:
                session["hint_question_id"] = upcoming_monitoring_qp.get(
                    "question_id"
                )

        session["phase"] = "ALGORITHM_ANSWER"
        await send_long_message(message.channel, send_algorithm_message())
        return

    if phase == "MONITORING_QP":
        # LG ที่ไม่มีขั้น Planning (เช่น LG05/LG07) เริ่ม session ที่นี่
        # ก่อนส่ง Algorithm ขั้นถัดไปคือให้ส่ง Algorithm
        session["phase"] = "ALGORITHM_ANSWER"

        if skip_feedback:
            await send_long_message(
                message.channel, DEBUG_MONITORING_RECORDED_MESSAGE
            )
        else:
            await send_long_message(message.channel, shown_feedback)

        # โจทย์ตรวจสอบจุดผิด (P10-P12) ให้ส่งอัลกอริทึมที่แก้แล้ว
        try_problem_message = send_algorithm_message(
            debug=bool(session.get("bug_info"))
        )

        await send_long_message(message.channel, try_problem_message)
        return

    if phase == "MONITORING_QP_POST_ALGORITHM":
        # Monitoring หลังส่งอัลกอริทึมครั้งแรก: ถ้ายังไม่ได้ 🟢 และยังส่งได้อีก
        # ให้คำใบ้แล้วกลับไปรับครั้งถัดไป ไม่อย่างนั้นไปขั้น Evaluation
        await send_long_message(
            message.channel,
            DEBUG_MONITORING_RECORDED_MESSAGE
            if substitute_answer else shown_feedback
        )

        if (
            session.get("pending_final_status") is None
            and session.get("attempt", 1) <= session.get(
                "max_attempts", MAX_ATTEMPTS
            )
        ):
            session["phase"] = "ALGORITHM_ANSWER"
            await send_long_message(
                message.channel, build_submission_hint(session)
            )
            return

        lg_id = session.get("lg_id")
        evaluation_qp = get_session_qp(
            lg_id, "Evaluation",
            exclude_question_ids=[
                q.get("question_id") for q in session.get("qp_responses", [])
            ]
        )

        if evaluation_qp:
            session["active_qp"] = evaluation_qp
            session["phase"] = "EVALUATION_QP"
            session["main_question_count"] = (
                session.get("main_question_count", 1) + 1
            )
            await send_long_message(
                message.channel,
                "สะท้อนก่อนจบ\n\n"
                f"{evaluation_qp.get('system_question', '-')}"
            )
            return

        session_id = session.get("session_id")
        if session_id:
            complete_learning_session(
                session_id=session_id,
                final_status=session.get("pending_final_status", "COMPLETED"),
                final_understanding_level=session.get("last_understanding_level", "GOOD")
            )
        pending_learning_sessions.pop(message.author.id, None)
        return

    if phase == "EVALUATION_QP":
        session["reflection_shown"] = True
        session_id = session.get("session_id")
        if session_id:
            complete_learning_session(
                session_id=session_id,
                final_status=session.get("pending_final_status", "COMPLETED"),
                final_understanding_level=session.get("last_understanding_level", "GOOD")
            )
        await send_long_message(message.channel, shown_feedback)
        await send_long_message(message.channel, ROUND_COMPLETE_MESSAGE)
        pending_learning_sessions.pop(message.author.id, None)
        return


async def handle_learn_response(message, session):
    """
    ประมวลผลคำตอบของ !learn: คำถามเดียว คำตอบเดียว ประเมินความเข้าใจ
    แล้วจบทันที ไม่มี hint, ไม่มีขั้นส่ง Algorithm, ไม่มี Evaluation QP,
    ไม่มี max attempts และไม่มี phase ใด ๆ ทั้งสิ้น (ต่างจาก
    handle_qp_response ที่ใช้กับ session ของ !alg/!problem)
    """
    student_answer = message.content.strip()

    processing = await message.channel.send("🧠 กำลังประเมินความเข้าใจของคุณ...")
    try:
        prompt = build_learn_feedback_prompt(
            session.get("question", "-"),
            student_answer,
            session.get("learning_goal", "-")
        )
        feedback = await asyncio.to_thread(ask_ai, prompt)
    except Exception as e:
        feedback = "ลองทบทวนเนื้อหาที่เพิ่งอธิบายไปอีกครั้ง แล้วนำแนวคิดนั้นไปใช้ต่อได้เลย"
        print(f"⚠️ Learn Response Error: {type(e).__name__}: {e}")
    finally:
        try:
            await processing.delete()
        except Exception:
            pass

    add_metacognitive_response(
        session_id=session.get("session_id"),
        phase="REFLECTION",
        question_id=None,
        qp_id=None,
        system_question=session.get("question"),
        student_answer=student_answer,
        feedback=feedback
    )

    await send_long_message(
        message.channel,
        "## 🪞 สรุปคำตอบ\n\n"
        f"{feedback}\n\n"
        "🎉 จบการเรียนรู้ครั้งนี้แล้ว"
    )

    session_id = session.get("session_id")
    if session_id:
        complete_learning_session(
            session_id=session_id,
            final_status="COMPLETED"
        )
    pending_learning_sessions.pop(message.author.id, None)


# ==================================================
# LG01 Warmup / Wrapup (เปิดคาบ / ปิดคาบ)
# ==================================================
# LG01 มีเฉพาะขั้น Evaluation ตามดีไซน์ใน QP.xlsx จึงใช้เป็น
# จุดเปิดคาบ (!warmup) และปิดคาบ (!wrapup) แทนกิจกรรมหลัก

LG01_ALGORITHM_INTRO = (
    "ก่อนเริ่มคาบเรียน: อัลกอริทึม (Algorithm) คืออะไร\n\n"
    "อัลกอริทึม (Algorithm) คือลำดับขั้นตอนที่ชัดเจนและมีลำดับก่อน-หลัง "
    "สำหรับใช้แก้ปัญหาหนึ่ง ๆ ให้สำเร็จ\n\n"
    "หลักการสำคัญของอัลกอริทึม (Algorithm):\n"
    "1. มีจุดเริ่มต้นและจุดสิ้นสุดที่ชัดเจน\n"
    "2. แต่ละขั้นตอนต้องทำได้จริงและไม่กำกวม\n"
    "3. ขั้นตอนเรียงลำดับกันจนนำไปสู่ผลลัพธ์ที่ต้องการ\n"
    "4. อาจมีการเลือกเงื่อนไข (Selection) หรือการทำซ้ำ (Loop) "
    "ได้ตามความเหมาะสมของปัญหา"
)

# user_id -> question_id ล่าสุดที่ใช้ใน !warmup
# เก็บไว้เพื่อให้ !wrapup เลือกคำถามข้ออื่นแทนถ้าเป็นไปได้
lg01_opening_history = {}


def build_lg01_warmup_feedback_prompt(qp, student_answer):
    return f"""
คุณคือ AI Learning Assistant กำลังเปิดคาบเรียนด้วยคำถามเช็คความเข้าใจเรื่อง Algorithm

คำถาม: {qp.get('system_question', '-')}
คำตอบของคุณ: {student_answer}

หน้าที่:
1. สะท้อนคำตอบสั้น ๆ ไม่เกิน 2-3 ประโยค โดยพูดกับผู้ตอบว่า "คุณ" ห้ามใช้คำว่า "นักเรียน"
2. ชมเฉพาะสิ่งที่ปรากฏจริงในคำตอบ ถ้าไม่มีจุดที่ทำได้ดีจริง ให้ข้ามไปเลย ห้ามชมลอย ๆ
3. ถ้ามีจุดที่ควรตรวจสอบ ห้ามเฉลยตรง ๆ ให้ชี้เป็นข้อสังเกตแบบประโยคบอกเล่าสั้น ๆ
   แทนว่าจุดไหนควรทบทวน โดยไม่บอกคำตอบ
4. ข้อความนี้คือการสรุปปิดการเช็คความเข้าใจก่อนเริ่มคาบ ไม่ใช่การถามต่อ
   ห้ามลงท้ายด้วยคำถามใด ๆ ทั้งสิ้น และห้ามใช้เครื่องหมาย "?" เลย
   ให้จบด้วยประโยคบอกเล่าหรือคำชมเชยเท่านั้น
5. ห้ามสร้างคำถาม Metacognition ใหม่ คำถามลักษณะนี้ต้องมาจาก QP.xlsx ที่ระบบเลือกให้เท่านั้น
6. ไม่ต้องให้คะแนน
7. ภาษาไทย

ตอบไม่เกิน 3 ประโยค เป็นประโยคบอกเล่าล้วน ห้ามมีประโยคคำถามหรือเครื่องหมาย "?" แม้แต่ที่เดียว
"""


def build_lg01_wrapup_summary_prompt(qp, student_answer):
    return f"""
คุณคือ AI Learning Assistant กำลังปิดคาบเรียนด้วยคำถามสะท้อนคิดเรื่อง Algorithm

คำถาม: {qp.get('system_question', '-')}
คำตอบของคุณ: {student_answer}

หน้าที่:
1. สรุปสั้น ๆ ไม่เกิน 2-3 ประโยคว่าคุณได้เรียนรู้อะไรจากคาบนี้ โดยอ้างอิงจากคำตอบจริงเท่านั้น
   พูดกับผู้ตอบว่า "คุณ" ห้ามใช้คำว่า "นักเรียน"
2. ชมเฉพาะสิ่งที่ปรากฏจริงในคำตอบ ถ้าไม่มีจุดที่ทำได้ดีจริง ให้ข้ามไปเลย ห้ามชมลอย ๆ
3. ห้ามเฉลยหรือชี้ข้อผิดพลาดตรง ๆ ถ้ามีจุดที่ควรตรวจสอบ ให้ชี้เป็นข้อสังเกตแบบ
   ประโยคบอกเล่าสั้น ๆ แทน โดยไม่บอกคำตอบ
4. ข้อความนี้คือการสรุปปิดคาบ ไม่ใช่การถามต่อ ห้ามลงท้ายด้วยคำถามใด ๆ ทั้งสิ้น
   และห้ามใช้เครื่องหมาย "?" เลย ให้จบด้วยประโยคบอกเล่าหรือคำชมเชยเท่านั้น
5. ห้ามสร้างคำถาม Metacognition ใหม่ คำถามลักษณะนี้ต้องมาจาก QP.xlsx ที่ระบบเลือกให้เท่านั้น
6. ไม่ต้องให้คะแนน
7. ภาษาไทย

ตอบไม่เกิน 3 ประโยค เป็นประโยคบอกเล่าล้วน ห้ามมีประโยคคำถามหรือเครื่องหมาย "?" แม้แต่ที่เดียว
"""


async def handle_lg01_opening_response(message, session):
    """ประมวลผลคำตอบ QP ของ !warmup / !wrapup (LG01)"""
    mode = session.get("phase")
    qp = session.get("active_qp") or {}
    student_answer = message.content.strip()

    processing = await message.channel.send("กำลังสะท้อนคำตอบของคุณ...")
    used_fallback = False
    fallback_reason = None

    try:
        if mode == "LG01_WARMUP_QP":
            prompt = build_lg01_warmup_feedback_prompt(qp, student_answer)
        else:
            prompt = build_lg01_wrapup_summary_prompt(qp, student_answer)
        async with resilience.wait_notice(message.channel, AI_WAIT_MESSAGE):
            feedback = await resilience.call_typhoon(
                ask_ai, prompt, resilience.QP_POLICY, f"qp_{mode.lower()}"
            )
    except Exception as e:
        used_fallback = True
        fallback_reason = resilience.fallback_reason_of(e)
        feedback = REFLECTION_FALLBACK_MESSAGE
        print(f"⚠️ LG01 Opening Response Error: {type(e).__name__}: {e}")
    finally:
        try:
            await processing.delete()
        except Exception:
            pass

    check_turn_not_cancelled(message)

    session_id = session.get("session_id")

    add_metacognitive_response(
        session_id=session_id,
        phase=qp.get("phase", "Evaluation"),
        question_id=qp.get("question_id"),
        qp_id=qp.get("qp_id"),
        system_question=qp.get("system_question"),
        student_answer=student_answer,
        feedback=feedback,
        is_fallback=used_fallback,
        fallback_reason=fallback_reason
    )

    if session_id:
        complete_learning_session(
            session_id=session_id,
            final_status="COMPLETED"
        )

    if mode == "LG01_WARMUP_QP":
        heading = "เริ่มคาบเรียน"
        closing = "พร้อมแล้ว ไปลงมือกันเลย"
    else:
        heading = "สรุปการเรียนรู้วันนี้"
        closing = "ขอบคุณที่ตั้งใจเรียนในคาบนี้"

    await send_long_message(
        message.channel,
        f"{heading}\n\n{clean_bot_text(feedback)}\n\n{closing}"
    )

    pending_learning_sessions.pop(message.author.id, None)


def is_general_knowledge_question(question):
    """
    ตรวจว่าคำถามเป็นคำถามความรู้ทั่วไปเกี่ยวกับหลักการ/โครงสร้าง
    (เช่น "loop คืออะไร", "if else ใช้ยังไง") ซึ่งยังใช้ Grounded Answer
    ได้ตามปกติ

    ต่างจากกรณีที่ผู้เรียนส่งโจทย์/สถานการณ์มาให้วิเคราะห์ ซึ่งต้องข้าม
    Grounded Answer ไปที่ QP เลย เพื่อให้ผู้เรียนคิดเอง ไม่ใช่รับคำเฉลย
    ก่อนที่จะได้ลองคิดด้วยตนเอง
    """

    if not question:
        return False

    text = question.strip().lower()

    general_knowledge_patterns = [
        "คืออะไร",
        "หมายถึงอะไร",
        "หมายความว่า",
        "ความหมาย",
        "ใช้ยังไง",
        "ใช้อย่างไร",
        "ใช้ทำอะไร",
        "ใช้เมื่อไหร่",
        "ใช้ตอนไหน",
        "ต่างกันยังไง",
        "ต่างกันอย่างไร",
        "แตกต่างกันยังไง",
        "แตกต่างกันอย่างไร",
    ]

    return any(
        pattern in text
        for pattern in general_knowledge_patterns
    )


# ==================================================
# Help Trigger Detection
# ==================================================

HELP_TRIGGER_PATTERNS = {
    # ตรวจ STILL_STUCK ก่อน STUCK เสมอ เพราะวลีอย่าง
    # "ยังไม่รู้" มีคำว่า "ไม่รู้" ปนอยู่ด้วย
    "STILL_STUCK": ["ยังไม่รู้", "ยังคิดไม่ออก"],
    "ANSWER_REQUEST": ["ขอเฉลย", "เขียนให้หน่อย", "บอกคำตอบ"],
    "QUIT_REQUEST": ["พอแล้ว", "จบได้แล้ว", "เลิก"],
    "STUCK": ["ไม่รู้", "คิดไม่ออก", "ช่วยหน่อย", "ไม่เข้าใจ"],
}

QUIT_CONFIRM_WORDS = ["ใช่", "yes", "y", "ยืนยัน", "โอเค", "ok"]


# ขั้น Monitoring/Evaluation (รวม !warmup ซึ่งใช้คำถามขั้น Evaluation): ทุกข้อความ
# คือคำตอบของนักเรียน ต้องบันทึก ไม่ตรวจ trigger ใด ๆ (ออกจากบทเรียนใช้ !cancel)
ANSWER_ONLY_PHASES = frozenset({
    "MONITORING_QP", "MONITORING_QP_POST_ALGORITHM", "EVALUATION_QP",
    "LG01_WARMUP_QP", "LG01_WRAPUP_QP",
})

# การขอคำใบ้ ("ไม่รู้" ฯลฯ) ใช้ได้เฉพาะขั้นส่งอัลกอริทึม
HINT_TRIGGER_CATEGORIES = frozenset({"STUCK", "STILL_STUCK"})


def help_category_for_phase(text, phase):
    """ประเภท trigger ที่มีผลใน phase นี้ หรือ None = ถือเป็นคำตอบปกติ"""

    if phase in ANSWER_ONLY_PHASES:
        return None

    category = detect_help_trigger(text)

    if category in HINT_TRIGGER_CATEGORIES and phase != "ALGORITHM_ANSWER":
        return None

    return category


def detect_help_trigger(text):
    """
    ตรวจจับข้อความขอความช่วยเหลือของผู้เรียน แบ่งเป็น 4 กลุ่ม:
    STUCK / STILL_STUCK / ANSWER_REQUEST / QUIT_REQUEST

    คืนค่า None ถ้าไม่ตรงกับกลุ่มใดเลย
    """

    if not text:
        return None

    normalized = text.strip()

    if not normalized:
        return None

    for category in (
        "STILL_STUCK",
        "ANSWER_REQUEST",
        "QUIT_REQUEST",
        "STUCK"
    ):
        for pattern in HELP_TRIGGER_PATTERNS[category]:
            if pattern in normalized:
                return category

    return None


def _current_question_text(session):
    """ข้อความคำถามปัจจุบันของ session ไม่ว่าจะอยู่ Phase ใด"""

    phase = session.get("phase")

    if phase in {
        "PLANNING_QP", "MONITORING_QP", "MONITORING_QP_POST_ALGORITHM",
        "EVALUATION_QP", "LG01_WARMUP_QP", "LG01_WRAPUP_QP"
    }:
        active_qp = session.get("active_qp") or {}
        return active_qp.get("system_question", "-")

    return session.get("algorithm_question") or session.get("question", "-")


async def handle_stuck_trigger(message, session):
    """โหมด STUCK / STILL_STUCK: ให้คำใบ้ระดับถัดไป ไม่นับ attempt"""

    channel = message.channel
    current_hint_level = session.get("hint_level", 0)

    if current_hint_level >= MAX_HINT_LEVEL:
        await send_long_message(
            channel,
            "ลองอ่านคำถามเดิมอีกครั้ง\n\n"
            f"{_current_question_text(session)}"
        )
        return

    next_hint_level = current_hint_level + 1
    question_id = session.get("hint_question_id") or session.get("question_id")
    hint = get_hint(question_id=question_id, hint_level=next_hint_level)

    if hint:
        hint_text = hint_text_for(session, hint)
        add_hint_usage(
            session_id=session.get("session_id"),
            hint_question_id=hint.get("Question ID"),
            hint_level=next_hint_level,
            hint_text=hint_text,
            attempt=session.get("attempt", 1)
        )
    else:
        hint_text = "ลองทบทวนคำถามอีกครั้ง แล้วอธิบายสิ่งที่คุณเข้าใจให้มากที่สุด"

    session["hint_level"] = next_hint_level

    await send_long_message(
        channel,
        f"คำใบ้: {hint_text}"
    )


async def handle_answer_request_trigger(message):
    """โหมด ANSWER_REQUEST: ห้ามเฉลย กระตุ้นให้คิดต่อใน Phase เดิม"""

    await send_long_message(
        message.channel,
        "ขอโทษนะ เฉลยให้ไม่ได้\n\n"
        "ลองคิดต่ออีกนิด คุณทำได้แน่นอน!\n"
        "ลองทบทวนสิ่งที่รู้แล้ว แล้วลองตอบคำถามเดิมดูอีกครั้ง"
    )


async def handle_quit_request_trigger(session, message):
    """โหมด QUIT_REQUEST: ถามยืนยันก่อน 1 ครั้ง"""

    session["awaiting_quit_confirmation"] = True

    await send_long_message(
        message.channel,
        "ยืนยันการจบบทเรียน\n\n"
        "คุณต้องการจบบทเรียนนี้ตอนนี้เลยใช่หรือไม่?\n"
        "พิมพ์ **ใช่** เพื่อยืนยัน หรือพิมพ์ข้อความอื่นเพื่อเรียนต่อ"
    )


async def handle_quit_confirmation(message, session):
    """ประมวลผลคำตอบยืนยันการขอจบ session"""

    channel = message.channel
    user_id = message.author.id
    text = message.content.strip()

    session["awaiting_quit_confirmation"] = False

    confirmed = any(word in text.lower() for word in QUIT_CONFIRM_WORDS)

    if not confirmed:
        await send_long_message(
            channel,
            "งั้นเรียนต่อกันเลย\n\nลองตอบคำถามปัจจุบันต่อได้เลยครับ"
        )
        return

    session_id = session.get("session_id")

    if session_id:
        complete_learning_session(
            session_id=session_id,
            final_status="CANCELLED",
            final_understanding_level=session.get("last_understanding_level")
        )

    pending_learning_sessions.pop(user_id, None)

    await send_long_message(
        channel,
        "จบบทเรียนแล้ว\n\nขอบคุณที่ตั้งใจเรียนนะครับ แล้วกลับมาฝึกใหม่ได้เสมอ"
    )


async def handle_help_trigger(message, session, category):
    """เรียก Handler ตามประเภท Help Trigger ที่ตรวจพบ"""

    if category in ("STUCK", "STILL_STUCK"):
        await handle_stuck_trigger(message, session)
        return

    if category == "ANSWER_REQUEST":
        await handle_answer_request_trigger(message)
        return

    if category == "QUIT_REQUEST":
        await handle_quit_request_trigger(session, message)
        return


# ==================================================
# Algorithm Knowledge Test
# ==================================================

async def start_learn_flow(ctx, question=None):


    """
    !learn: ถามความรู้ทั่วไป (เช่น "loop คืออะไร")

    Flow:
        detect Learning Goal
            ↓
        Grounded Answer (คำอธิบายกระชับ ถ้าเป็นคำถามความรู้ทั่วไป)
            ↓
        Typhoon สร้างคำถามสะท้อนคิด 1 ข้อ จากเนื้อหาที่เพิ่งอธิบายไป
        (ไม่ใช่ QP.xlsx เพราะ !learn ไม่มีโจทย์ให้วิเคราะห์)
            ↓
        จบ (ไม่มีขั้นส่ง Algorithm ไม่ว่า LG ไหนก็ตาม)
    """

    if not is_registered(ctx.author.id):
        await ctx.send(REGISTRATION_REQUIRED_MESSAGE)
        return

    if ctx.author.id in pending_learning_sessions:
        await ctx.send(
            "⚠️ มี session ค้างอยู่ ตอบคำถามปัจจุบันก่อน "
            "หรือพิมพ์ `!cancel` เพื่อเริ่มใหม่"
        )
        return

    # ----------------------------------------------
    # Validate Input
    # ----------------------------------------------

    if not question or not question.strip():

        await ctx.send(
            "💡 ลองถามแบบนี้ได้เลย\n\n"
            "!learn ทำไมต้องวิเคราะห์โจทย์ก่อนเขียนอัลกอริทึม?\n"
            "!learn loop กับ if ต่างกันยังไง?\n"
            "!learn จะรู้ได้ยังไงว่าโจทย์นี้ต้องใช้การวนซ้ำ?\n"
            "!learn ขั้นตอนแรกของการออกแบบอัลกอริทึมคืออะไร?"
        )

        return


    question = question.strip()

    # ----------------------------------------------
    # Data-driven Detection
    # ----------------------------------------------
    goal, unit, knowledge_result = (
        detect_learning_goal(question)
    )


    # ----------------------------------------------
    # Knowledge Gap / AI Learning Completion
    # ----------------------------------------------
    # "ไม่พบ KU" is a valid learning state, not a system error.
    # The Learning Goal and allowed-KU scope have already been detected.
    # If no direct KU matches, activate AI Learning Completion instead
    # of searching outside the allowed KU scope.

    if not knowledge_result:

        print("\n========== KNOWLEDGE GAP ==========")
        print(f"Question: {question}")
        intent_lg_id = (
            goal.get("lg_id")
            if goal
            else None
        )

        allowed_ku_ids = get_allowed_ku_ids_for_lg(
            intent_lg_id
        )

        print(f"Learning Goal: {intent_lg_id}")
        print(f"Allowed KU: {allowed_ku_ids}")
        print("Result: NO DIRECT KU")
        print("Mode: AI KNOWLEDGE COMPLETION")
        print("===================================\n")

        if not goal:

            await ctx.send(
                "❌ **Learning Goal Mapping Failed**\\n\\n"
                f"**Input:** {question}\\n\\n"
                "ระบบยังไม่สามารถระบุ Learning Goal "
                "เพื่อช่วยเติมเต็มความรู้ได้"
            )
            return

        goal_id = goal.get("lg_id", "-")
        learning_goal = goal.get(
            "learning_goal",
            "ไม่พบชื่อ Learning Goal"
        )

        # Build a safe, explicit completion prompt.
        # The prompt tells the AI that there is no direct KU and asks it
        # to scaffold the learner rather than pretend that a KU exists.
        allowed_text = ", ".join(allowed_ku_ids) if allowed_ku_ids else "ไม่มี KU ที่กำหนด"

        completion_prompt = f"""
คุณคือ AI Learning Assistant สำหรับช่วยผู้เรียนเรียนรู้ด้วยตนเอง

Learning Goal:
{goal_id} — {learning_goal}

คำถามของผู้เรียน:
{question}

ขอบเขต Knowledge Unit ที่ระบบอนุญาตให้ใช้เป็นบริบท:
{allowed_text}

สถานะ:
ระบบไม่พบ Knowledge Unit ที่ตรงกับคำถามนี้โดยตรง

หน้าที่ของคุณคือ "AI Learning Completion"
ไม่ใช่การรายงานว่าระบบค้นหาไม่พบ และไม่ใช่การสร้าง KU ปลอม

โปรดช่วยผู้เรียนด้วยแนวทางดังนี้:
1. อธิบายแนวคิดที่จำเป็นต่อการตอบคำถามอย่างเข้าใจง่าย
2. เชื่อมโยงคำอธิบายกับ Learning Goal ที่กำหนด
3. ช่วยผู้เรียนคิดเป็นขั้นตอนหรือใช้คำถามชี้นำ
4. ถ้าเป็นคำถามเชิงปฏิบัติ ห้ามเฉลยขั้นตอนทั้งหมดหรือคำตอบที่ขาดโดยตรง
   ให้ถามคำถามชี้นำ 1 ข้อ เพื่อให้ผู้เรียนคิดต่อเอง
5. ห้ามอ้างว่าคำตอบมาจาก KU ใดโดยที่ระบบไม่ได้พบ KU นั้น
6. หากข้อมูลในคำถามไม่เพียงพอ ให้บอกสิ่งที่ควรพิจารณาเพิ่มเติมอย่างชัดเจน
7. ห้ามสร้างคำถาม Reflection เพิ่มเอง เพราะคำถาม Metacognition ต้องมาจาก QP.xlsx
8. พูดกับผู้เรียนโดยตรงด้วยคำว่า "คุณ" ห้ามใช้คำว่า "นักเรียน"

ตอบเป็นภาษาไทย เหมาะกับนักเรียนระดับอาชีวศึกษา
"""

        try:
            ai_completion = await asyncio.to_thread(
                ask_ai,
                completion_prompt
            )
        except Exception as e:
            print("\n========== AI COMPLETION ERROR ==========")
            print(type(e).__name__)
            print(e)
            print("==========================================\n")

            ai_completion = (
                "ไม่สามารถเรียก AI เพื่อเติมเต็มความรู้ได้ในขณะนี้"
            )

        message = (
            "### 🎯 Learning Goal Detected\n\n"
            f"**LG:** {goal_id} — {learning_goal}\n\n"
            "### 🧩 Knowledge Gap Detected\n\n"
            "คำถามนี้ยังไม่มี Knowledge Unit ที่ตรงโดยตรง "
            "ในขอบเขตที่ระบบกำหนด\n\n"
            f"**Allowed KU:** "
            f"{allowed_text}\n\n"
            "### 🤖 AI Learning Completion\n\n"
            f"{ai_completion}\n\n"
            "### 🔎 สถานะการเรียนรู้\n\n"
            "ระบบตรวจพบช่องว่างของความรู้และใช้ AI "
            "ช่วยเติมเต็มเพื่อสนับสนุนการเรียนรู้"
        )

        await send_long_message(ctx, message)
        return


    # ----------------------------------------------
    # Learning Goal Failed
    # ----------------------------------------------

    if not goal:

        await ctx.send(

            "❌ **Learning Goal Mapping Failed**\n\n"

            f"**Input:** {question}\n\n"

            f"**KU:** {unit.get('ku_id')}\n"

            "พบ Knowledge Unit แต่ไม่พบ related Learning Goal"
        )

        return


    # ----------------------------------------------
    # Learning Goal Information
    # ----------------------------------------------

    goal_id = goal.get("lg_id")

    learning_goal = goal.get(
        "learning_goal",
        "ไม่พบชื่อ Learning Goal"
    )


    # ----------------------------------------------
    # Retrieval Information
    # ----------------------------------------------

    allowed_ku_ids = get_allowed_ku_ids_for_lg(
        goal.get("lg_id")
    )

    print("\n========== RETRIEVAL ==========")
    print(f"Question: {question}")
    print(f"Allowed KU: {allowed_ku_ids}")
    print(f"Result: {unit.get('ku_id', '-')}")
    print("Mode: GROUNDED KNOWLEDGE")
    print("===============================\n")

    ku_id = unit.get(
        "ku_id",
        "ไม่พบ KU"
    )

    matched_term = knowledge_result.get(
        "matched_term",
        "-"
    )

    match_type = knowledge_result.get(
        "match_type",
        "-"
    )

    score = knowledge_result.get(
        "score",
        "-"
    )

    # ----------------------------------------------
    # Get Concept Content
    # ----------------------------------------------

    concept_items = unit.get(
        "concept_content",
        []
    )


    concept_text = "\n\n".join(

        item.get("text", "")

        for item in concept_items

        if item.get("text")
    )
    
# ----------------------------------------------
# Generate Grounded AI Answer
# ----------------------------------------------
# Grounded Answer ใช้เฉพาะคำถามความรู้ทั่วไป (เช่น "loop คืออะไร")
# ถ้าผู้เรียนส่งโจทย์/สถานการณ์มาให้วิเคราะห์ ต้องข้ามไปที่ QP เลย
# ไม่เฉลยเนื้อหาก่อนให้ผู้เรียนได้คิดเอง

    should_answer_grounded_question = bool(
        concept_text
    ) and is_general_knowledge_question(question)

    if should_answer_grounded_question:

        try:

            ai_answer = await asyncio.to_thread(
                ask_grounded_answer,
                question,
                concept_text
            )

        except Exception as e:

            print("\n========== GROUNDED ANSWER ERROR ==========")
            print(type(e).__name__)
            print(e)
            print("===========================================\n")

            ai_answer = (
                f"❌ Grounded Answer Error:\n"
                f"`{type(e).__name__}: {e}`"
        )

    else:

        ai_answer = None

    # ==========================================
    # Generate Reflection Question (Typhoon)
    # ==========================================
    # !learn ไม่มีโจทย์ให้วิเคราะห์ จึงไม่ดึงคำถามจาก QP.xlsx ที่ออกแบบมา
    # สำหรับโจทย์จริง (เช่น "โจทย์นี้ต้องการให้ทำอะไร") แทนที่ด้วยการให้
    # Typhoon สร้างคำถามสะท้อนคิด 1 ข้อ จากเนื้อหาที่เพิ่งอธิบายไปแทน
    reflection_question = None

    if concept_text:
        try:
            reflection_question = await asyncio.to_thread(
                ask_reflection,
                build_learn_reflection_prompt(
                    question, concept_text, ai_answer
                )
            )
        except Exception as e:
            print("\n========== REFLECTION QUESTION ERROR ==========")
            print(type(e).__name__)
            print(e)
            print("================================================\n")
            reflection_question = None

    # ==========================================
    # Validate Learning Question
    # ==========================================
    if not reflection_question:
        print("\n========== LEARNING QUESTION NOT FOUND ==========")
        print(f"Question : {question}")
        print(f"LG       : {goal_id}")
        print(f"KU       : {ku_id}")
        print("=================================================\n")
        await ctx.send(
            "⚠️ **พบเนื้อหาแล้ว แต่ยังไม่สามารถสร้างคำถามสำหรับการเรียนรู้ได้**\n\n"
            f"**LG:** {goal_id}\n"
            f"**KU:** {ku_id}\n\n"
            "ระบบจึงยังไม่เริ่ม Adaptive Learning Session"
        )
        return

    reflection_question = reflection_question.strip()

    # ==========================================
    # Save Learning Log
    # ==========================================

    log_entry = add_learning_log(
        user_id=ctx.author.id,
        username=str(ctx.author),
        user_question=question,
        ku_id=ku_id,
        ku_title=unit.get("title"),
        lg_id=goal_id,
        lg_name=goal.get("learning_goal"),
        system_question=reflection_question,
        student_id=get_student_id(ctx.author.id),
        is_learn_session=True
    )

    # ==========================================
    # Save Pending Learning Session
    # ==========================================
    # !learn คือคำถามเดียว คำตอบเดียว จบทันที (ดู handle_learn_response)
    # จึงไม่มี hint, Algorithm, Evaluation QP, max attempts หรือ phase ใด ๆ
    # เหมือน session ของ !alg/!problem
    pending_learning_sessions[ctx.author.id] = {
        "is_learn_session": True,
        "learning_goal": learning_goal,
        "lg_id": goal_id,
        "ku_id": ku_id,
        "question": reflection_question,
        "session_id": log_entry.get("session_id") if log_entry else None,
    }

    # ----------------------------------------------
    # Build Result Message
    # ----------------------------------------------

    message = (

        "### 🎯 Learning Goal Detected\n\n"

        f"**LG:** {goal_id} — "
        f"{learning_goal}\n\n"
    )

    if DEBUG_MODE:
        message += (
            f"**Matched Term:** "
            f"`{matched_term}`\n"

            f"**Match Type:** "
            f"{match_type}\n"

            f"**Score:** "
            f"{score}\n"
        )


    # ----------------------------------------------
    # AI Grounded Answer
    # ----------------------------------------------
    # แสดงเฉพาะตอนที่เป็นคำถามความรู้ทั่วไปและมีการเรียก Grounded Answer
    # จริง ถ้าข้ามไปเพราะเป็นโจทย์ให้วิเคราะห์ ก็ไม่ต้องแสดงส่วนนี้เลย
    # (ไม่ใช่ความผิดพลาด จึงไม่ควรขึ้นข้อความ "ยังไม่สามารถสร้าง...")
    # ไม่มี header กำกับไว้ตรง ๆ ให้กลืนเป็นส่วนหนึ่งของข้อความเดียวกัน

    if should_answer_grounded_question:

        message += (
            "\n\n"
            + (ai_answer or "ยังไม่สามารถสร้างคำอธิบายจาก AI ได้")
        )

    # ----------------------------------------------
    # Reflection Question
    # ----------------------------------------------

    message += (
        "\n\n### 🧠 คำถามช่วยคิด\n\n"
        f"{reflection_question}"
    )

    # ----------------------------------------------
    # Send Result
    # ----------------------------------------------

    await send_long_message(
        ctx,
        message
    )


# ==================================================
# !alg: ทำ Adaptive Learning Session จากโจทย์ที่เลือกไว้ผ่าน !problem
# ==================================================
# !alg ไม่รับคำถามอิสระอีกต่อไป (ย้ายไปอยู่ที่ !learn แทน) หน้าที่เดียว
# ของ !alg คือเริ่ม/ทำต่อ Adaptive Learning Session จากโจทย์ที่เลือกไว้แล้ว

DEBUG_MONITORING_QUESTION = (
    "จากอัลกอริทึม (Algorithm) ตัวอย่างในใบงาน คุณสังเกตเห็นจุดที่ผิดปกติหรือไม่ "
    "ถ้าเห็น ลองบอกสั้น ๆ ว่าคือตรงไหน"
)


# ข้อความคำถามที่ใช้ประเมิน Algorithm ของโจทย์ตรวจสอบจุดผิด (P10-P12) คงเป็น
# ข้อความเดิมของ Q21 เสมอ ไม่ว่า QP.xlsx จะเปลี่ยนข้อความเป็นอะไร เพื่อให้
# prompt ประเมิน (หัวข้อ CURRENT LEARNING QUESTION) ไม่เปลี่ยน
def _numeric_condition_for(problem, problem_id):
    if problem.get("buggy_algorithm"):
        return None

    condition = extract_single_numeric_condition(problem.get("model_answer"))

    if not condition:
        return None

    return {
        "problem_id": problem_id,
        "op": condition[0],
        "number": condition[1],
        "check": problem_id not in NUMERIC_CHECK_DISABLED_PROBLEMS,
    }


DEBUG_EVALUATION_QUESTION = (
    "ลองจำลองการทำงานของ อัลกอริทึม (Algorithm) นี้ทีละขั้นตอนด้วยข้อมูลตัวอย่าง"
)


async def _start_problem_algorithm_session(ctx, problem):
    """
    เริ่ม Adaptive Learning Session จากโจทย์ใน Problem Bank โดยตรง
    (ไม่มี Grounded Answer เพราะผู้เรียนเห็นโจทย์เต็มจาก !problem ไปแล้ว)

    ไม่ว่า LG ที่แท็กไว้กับโจทย์จะเป็นอะไร (ไม่จำเป็นต้องเป็น LG08)
    session นี้ต้องให้ผู้เรียนได้เขียน/ส่ง Algorithm จริงเสมอ เพราะเป็น
    จุดประสงค์หลักของ Problem Bank (เห็นได้จาก session["problem_id"]
    ที่ handle_qp_response ใช้เป็นเงื่อนไขเพิ่มเติมนอกจาก LG08)
    """

    problem_id = problem.get("id", "-")
    lg_tags = problem.get("lg") or []
    lg_id = lg_tags[0] if lg_tags else None

    if not lg_id:
        await ctx.send(
            f"โจทย์ {problem_id} ไม่มีข้อมูล Learning Goal กำหนดไว้\n\n"
            "ระบบจึงยังไม่สามารถเริ่ม Adaptive Learning Session ได้"
        )
        return

    goal = learning_goal_service.get_learning_goal_by_id(lg_id)
    learning_goal = (
        goal.get("learning_goal", "ไม่พบชื่อ Learning Goal")
        if goal else "ไม่พบชื่อ Learning Goal"
    )

    session_phase, learning_question = pick_initial_session_phase_and_qp(lg_id)

    if not learning_question:
        await ctx.send(
            f"ไม่พบคำถามสำหรับ Learning Goal {lg_id} ของโจทย์ {problem_id}\n\n"
            "ระบบจึงยังไม่เริ่ม Adaptive Learning Session"
        )
        return

    algorithm_question = problem.get("situation", "-")

    active_qp = learning_question
    monitoring_example = None

    # โจทย์ตรวจสอบจุดผิด (P10-P12): คำถาม Monitoring ข้อแรกใช้ข้อความเฉพาะ
    # (เปลี่ยนแค่ข้อความ question_id/qp_id เหมือนเดิม) ต่อด้วยบรรทัดตัวอย่าง
    # ของแต่ละโจทย์จากฟิลด์ monitoring_example ใน problem_bank.json
    if problem.get("buggy_algorithm") and session_phase == "Monitoring":
        active_qp = {
            **learning_question,
            "system_question": DEBUG_MONITORING_QUESTION,
        }
        monitoring_example = problem.get("monitoring_example")

    log_entry = add_learning_log(
        user_id=ctx.author.id,
        username=str(ctx.author),
        user_question=f"!alg {problem_id}",
        ku_id=None,
        ku_title=None,
        lg_id=lg_id,
        lg_name=learning_goal,
        qp_id=active_qp.get("qp_id"),
        question_id=active_qp.get("question_id"),
        system_question=active_qp.get("system_question"),
        student_id=get_student_id(ctx.author.id)
    )

    # ถ้า session เริ่มที่ Monitoring ทันที (LG ที่ไม่มีขั้น Planning)
    # ให้ผูก hint_question_id กับคำถาม Monitoring ข้อนี้ไว้เลย
    hint_question_id = (
        active_qp.get("question_id") if session_phase == "Monitoring" else None
    )

    pending_learning_sessions[ctx.author.id] = {
        "learning_goal": learning_goal,
        # ข้อความคำถามที่ใช้ประเมิน Algorithm: โจทย์ตรวจสอบจุดผิดใช้ค่าคงที่
        # DEBUG_EVALUATION_QUESTION (ไม่ตามข้อความใน QP.xlsx) โจทย์อื่นใช้ของ QP
        "question": (
            DEBUG_EVALUATION_QUESTION
            if problem.get("buggy_algorithm")
            else learning_question.get("system_question", algorithm_question)
        ),
        "algorithm_question": algorithm_question,
        "ku_id": None,
        "lg_id": lg_id,
        "question_id": active_qp.get("question_id"),
        "qp_id": active_qp.get("qp_id"),
        "problem_id": problem_id,
        "expected_output": problem.get("output"),
        "model_answer": problem.get("model_answer"),
        "edge_case": problem.get("edge_case"),
        "problem_input": problem.get("input"),
        "alt_values": problem.get("alt_values"),
        "bug_info": (
            {
                "problem_id": problem_id,
                "bug_type": problem.get("bug_type"),
                "bug_location": problem.get("bug_location"),
                # ใช้ตรวจด้วยโค้ดเท่านั้น ไม่ส่งเข้า prompt
                "buggy_algorithm": problem.get("buggy_algorithm"),
            }
            if problem.get("buggy_algorithm") else None
        ),
        # โจทย์ปกติที่เฉลยมีเงื่อนไขตัวเลขเดียว: ใช้ตรวจขอบเงื่อนไขด้วยโค้ด
        # และกรองคำชมของ 🟡/🔴 (โจทย์ debug และโจทย์ที่ไม่มีเงื่อนไขเป็น None)
        "numeric_condition": _numeric_condition_for(problem, problem_id),
        "hint_question_id": hint_question_id,
        "attempt": 1,
        "max_attempts": MAX_ATTEMPTS,
        "hint_level": 0,
        "attempt_history": [],
        "qp_responses": [],
        "active_qp": active_qp,
        "phase": PHASE_TO_SESSION_KEY.get(session_phase, "EVALUATION_QP"),
        "main_question_count": 1,
        "reflection_shown": False,
        "session_id": log_entry.get("session_id") if log_entry else None
    }

    message = f"โจทย์ {problem_id}\n\n"

    if session_phase == "Monitoring":
        message += f"{MONITORING_LEAD_LINE}\n"

    message += f"{active_qp.get('system_question', '-')}"

    if session_phase == "Monitoring" and monitoring_example:
        message += f"\n\n{monitoring_example}"

    await send_long_message(ctx, message)


async def start_algorithm_flow(ctx, question=None):

    if not is_registered(ctx.author.id):
        await ctx.send(REGISTRATION_REQUIRED_MESSAGE)
        return

    if ctx.author.id in pending_learning_sessions:
        await ctx.send(
            "มี session ค้างอยู่ ส่งอัลกอริทึม (Algorithm) มาได้เลย "
            "หรือพิมพ์ `!cancel` เพื่อเริ่มใหม่"
        )
        return

    problem = active_problem_context.get(ctx.author.id)

    if not problem:
        await ctx.send(
            "กรุณาพิมพ์ !problem ก่อน เช่น `!problem P07`"
        )
        return

    await _start_problem_algorithm_session(ctx, problem)


@bot.command()
async def alg(ctx, *, question=None):

    await start_algorithm_flow(
        ctx,
        question
    )


# ==================================================
# Cancel Command
# ==================================================

@bot.command()
async def cancel(ctx):

    if not is_registered(ctx.author.id):
        await ctx.send(REGISTRATION_REQUIRED_MESSAGE)
        return

    user_id = ctx.author.id

    # ยกเลิกคำขอ AI ที่ยังค้างก่อน: ผลที่กลับมาภายหลังต้องไม่ถูกแสดงหรือบันทึก
    # และคำตอบของโจทย์ใหม่ต้องไม่ถูกกันว่าเป็นการส่งซ้ำ
    turn = ai_turns_in_progress.pop(user_id, None)

    if turn is not None:
        turn.cancel()

    session = pending_learning_sessions.get(user_id)

    if not session:
        await ctx.send("ไม่มี session ค้างอยู่ตอนนี้")
        return

    session_id = session.get("session_id")

    if session_id:
        complete_learning_session(
            session_id=session_id,
            final_status="CANCELLED",
            final_understanding_level=session.get("last_understanding_level")
        )

    pending_learning_sessions.pop(user_id, None)

    await ctx.send(
        "ยกเลิก session เดิมแล้ว\n"
        "พิมพ์ `!problem` เพื่อเลือกโจทย์"
    )


# ==================================================
# Problem Bank Command
# ==================================================

PROBLEM_ID_HELP_MESSAGE = (
    "ไม่พบโจทย์รหัสนี้ในคลังปัญหา\n\n"
    "รหัสโจทย์มีตั้งแต่ P01-P15 (P13-P15 เป็นโจทย์สำรอง)\n"
    "ตัวอย่าง: `!problem P01`"
)


@bot.command()
async def problem(ctx, problem_id=None):

    if not is_registered(ctx.author.id):
        await ctx.send(REGISTRATION_REQUIRED_MESSAGE)
        return

    if not problem_id or not problem_id.strip():
        await ctx.send(
            "กรุณาระบุรหัสโจทย์ เช่น `!problem P01`"
        )
        return

    found_problem = get_problem(problem_id.strip())

    if not found_problem:
        await ctx.send(PROBLEM_ID_HELP_MESSAGE)
        return

    await send_long_message(
        ctx,
        format_problem_message(found_problem)
    )

    add_problem_log(
        user_id=ctx.author.id,
        username=str(ctx.author),
        problem_id=found_problem.get("id"),
        round_number=found_problem.get("round"),
        student_id=get_student_id(ctx.author.id)
    )

    # จำโจทย์ที่เพิ่งเลือกไว้ ให้ !alg ใช้เริ่ม Adaptive Learning Session
    # จากโจทย์นี้ได้ต่อ
    active_problem_context[ctx.author.id] = found_problem


# ==================================================
# LG01 Warmup Command (เปิดคาบ)
# ==================================================

WARMUP_BUSY_MESSAGE = "ยังประมวลผลอยู่ รอผลก่อน หรือพิมพ์ !cancel"
WARMUP_PENDING_MESSAGE = "มี session ค้างอยู่ ตอบต่อได้เลย หรือพิมพ์ !cancel"


@bot.command()
async def warmup(ctx):

    if not is_registered(ctx.author.id):
        await ctx.send(REGISTRATION_REQUIRED_MESSAGE)
        return

    # ไม่เขียนทับเซสชันที่ค้าง (ตรวจและเริ่มเซสชันโดยไม่มี await คั่น)
    if ctx.author.id in ai_turns_in_progress:
        await ctx.send(WARMUP_BUSY_MESSAGE)
        return

    if ctx.author.id in pending_learning_sessions:
        await ctx.send(WARMUP_PENDING_MESSAGE)
        return

    qp = get_session_qp("LG01", "Evaluation")

    if not qp:
        await ctx.send("ไม่พบคำถามเช็คความเข้าใจของ LG01 ใน QP.xlsx")
        return

    lg01_opening_history[ctx.author.id] = qp.get("question_id")

    log_entry = add_learning_log(
        user_id=ctx.author.id,
        username=str(ctx.author),
        user_question="!warmup",
        ku_id=None,
        ku_title=None,
        lg_id="LG01",
        lg_name="เปิดคาบเรียน (Warmup)",
        qp_id=qp.get("qp_id"),
        question_id=qp.get("question_id"),
        system_question=qp.get("system_question"),
        student_id=get_student_id(ctx.author.id)
    )

    pending_learning_sessions[ctx.author.id] = {
        "learning_goal": "LG01 — เปิดคาบเรียน",
        "lg_id": "LG01",
        "phase": "LG01_WARMUP_QP",
        "active_qp": qp,
        "session_id": log_entry.get("session_id") if log_entry else None,
        "qp_responses": [],
    }

    await send_long_message(
        ctx,
        f"{LG01_ALGORITHM_INTRO}\n\n"
        "ลองเช็คความเข้าใจของคุณ\n\n"
        f"{qp.get('system_question', '-')}"
    )


# ==================================================
# After GOOD: Reflection / Complete
# ==================================================

async def ask_post_algorithm_monitoring(
    message, session, monitoring_qp, level, final_status
):
    """
    ถาม Monitoring หลังส่งอัลกอริทึมครั้งแรก
    final_status=None หมายถึงยังต้องกลับมาส่งอีกครั้งหลังตอบ
    """
    # คำถามแทนค่าแทนข้อความคำถาม QP เมื่อ (ก) ครั้งแรกได้ 🟢 (คำถาม QP เดิมเป็นคำถาม
    # สำหรับคนที่ยังมีจุดต้องตรวจ) หรือ (ข) อัลกอริทึมใช้ตัวเลขตายตัว
    # 🟡/🔴 อื่น ๆ ใช้คำถาม QP เดิม ; รหัสคำถามคงเดิม ข้อความที่ถามจริงถูกบันทึกใน log
    # และไม่ให้ AI วิจารณ์คำตอบของคำถามแทนค่า
    # ตัวนับไม่ได้เพิ่มทีละ 1 ใช้คำถาม QP เดิมเสมอ (แม้ติดตัวเลขตายตัวด้วย)
    substitute = (
        build_substitute_question(session)
        if not session.get("counter_not_incremented_by_one")
        and (level == "GOOD" or session.get("hardcoded_values")) else None
    )
    session["substitute_monitoring"] = bool(substitute)

    if substitute:
        monitoring_qp = {**monitoring_qp, "system_question": substitute}

    session["last_understanding_level"] = level
    session["pending_final_status"] = final_status
    session["active_qp"] = monitoring_qp
    session["phase"] = "MONITORING_QP_POST_ALGORITHM"
    session["reflection_shown"] = False
    session["main_question_count"] = session.get("main_question_count", 1) + 1

    await send_long_message(
        message.channel,
        "ลองตรวจสอบอัลกอริทึม (Algorithm) ที่เขียน\n\n"
        f"{MONITORING_LEAD_LINE}\n"
        f"{monitoring_qp.get('system_question', '-')}"
    )


DEBUG_EXPLANATION_PHASE = "DEBUG_EXPLANATION"
DEBUG_EXPLANATION_QUESTION = (
    "อธิบายสั้น ๆ ว่าอัลกอริทึมเดิมในใบงานผิดอย่างไร และคุณแก้ไขอะไรไป"
)
DEBUG_EXPLANATION_RECORDED_MESSAGE = "บันทึกคำอธิบายแล้ว"


async def proceed_after_good(message, session):
    """ผลประเมิน GOOD: ไปขั้นสะท้อน (Evaluation QP) หรือจบ session"""

    session_id = session.get("session_id")

    # มาถึงตรงนี้แปลว่าถาม Monitoring ไปแล้ว (หรือ LG ไม่มีขั้นนี้) จึงไป
    # Evaluation เลย
    evaluation_qp = get_session_qp(
        session.get("lg_id"), "Evaluation",
        exclude_question_ids=[
            q.get("question_id") for q in session.get("qp_responses", [])
        ]
    )

    if evaluation_qp and not session.get("reflection_shown"):
        session["last_understanding_level"] = "GOOD"
        session["pending_final_status"] = "COMPLETED"
        session["active_qp"] = evaluation_qp
        session["phase"] = "EVALUATION_QP"
        session["reflection_shown"] = False
        session["main_question_count"] = (
            session.get("main_question_count", 1) + 1
        )
        await send_long_message(
            message.channel,
            "สะท้อนก่อนจบ\n\n"
            f"{evaluation_qp.get('system_question', '-')}"
        )
        return

    if session_id:
        complete_learning_session(
            session_id=session_id, final_status="COMPLETED",
            final_understanding_level="GOOD"
        )
    pending_learning_sessions.pop(message.author.id, None)


async def handle_debug_explanation(message, session):
    """
    ข้อความถัดไปหลังถาม "อัลกอริทึมเดิมผิดอย่างไร" = คำอธิบาย ไม่ประเมิน ไม่เรียก
    Typhoon บันทึกแล้วไปขั้นสะท้อนตามเดิม ถ้าพิมพ์ขอความช่วยเหลือ/ไม่รู้ (หรือ
    ข้อความว่าง) ให้ข้ามไปขั้นสะท้อน ไม่ติดค้าง
    """

    text = (message.content or "").strip()
    answer_part, explanation_part, marker = split_debug_answer(text)
    explanation = explanation_part if (marker and not answer_part) else text
    skipped = (not explanation) or bool(detect_help_trigger(text))
    saved_explanation = None if skipped else explanation

    add_debug_explanation(
        session_id=session.get("session_id"),
        question=DEBUG_EXPLANATION_QUESTION,
        explanation=saved_explanation,
        skipped=skipped,
        raw_text=text
    )
    log_debug_explanation(
        session.get("bug_info"), saved_explanation, skipped, text
    )

    if not skipped:
        await send_long_message(
            message.channel, DEBUG_EXPLANATION_RECORDED_MESSAGE
        )

    await proceed_after_good(message, session)


# ==================================================
# Algorithm Input: พิมพ์ หรือ ภาพถ่าย (OCR) เฉพาะขั้นรอรับอัลกอริทึม
# ==================================================

ALGORITHM_INPUT_MODES = ("both", "photo", "text")


def read_algorithm_input_mode(value=None):
    """ค่า ALGORITHM_INPUT_MODE จาก .env (ว่าง/ไม่รู้จัก = "both")"""
    if value is None:
        value = os.getenv("ALGORITHM_INPUT_MODE", "")

    mode = (value or "").strip().strip("\"'").lower() or "both"

    if mode not in ALGORITHM_INPUT_MODES:
        print(f"⚠️ ALGORITHM_INPUT_MODE ไม่รู้จัก: {mode!r} ใช้ \"both\"")
        return "both"

    return mode


ALGORITHM_INPUT_MODE = read_algorithm_input_mode()

MAX_IMAGE_BYTES = 8 * 1024 * 1024
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png")
IMAGE_CONTENT_TYPES = ("image/jpeg", "image/png")

OCR_READING_MESSAGE = "กำลังอ่านภาพ..."
OCR_CONFIRM_HEADER = "อ่านได้ดังนี้"
OCR_CHECK_WARNING = (
    "ระบบอาจอ่านผิด อ่านให้ครบทุกบรรทัด โดยเฉพาะตัวเลข"
)
OCR_CONFIRM_FOOTER = (
    "ถ้าตรงกับที่เขียน พิมพ์ ถูกต้อง เพื่อส่งตรวจ\n"
    "ถ้าไม่ตรง พิมพ์ฉบับแก้ไขทั้งก้อน หรือส่งภาพใหม่"
)
BAD_IMAGE_MESSAGE = "รับเฉพาะไฟล์ภาพ jpg หรือ png ขนาดไม่เกิน 8 MB"
TEXT_MODE_NO_IMAGE_MESSAGE = "ตอนนี้ให้พิมพ์ส่งอัลกอริทึม ยังไม่รับภาพ"
PHOTO_MODE_REMINDER_MESSAGE = "ตอนนี้ให้ส่งภาพถ่ายอัลกอริทึม"
# คำยืนยันผลอ่านภาพ: "ถูกต้อง" (คำที่ข้อความบอก) และยังรับ "ใช่"
_OCR_CONFIRM_WORD = re.compile(
    r"(?:ถูกต้อง|ใช่)\s*(?:ครับ|คับ|ค่ะ|คะ|จ้า|จ้ะ)?[\s.!]*"
)


OCR_NOT_FOUND_MESSAGE = (
    "ไม่พบอัลกอริทึมในภาพ\n"
    "ถ่ายเฉพาะกรอบอัลกอริทึมข้อ 2 ให้เห็นทุกบรรทัด ภาพตรง แสงสว่าง "
    "ไม่ให้เห็นนิ้วหรือเงา"
)
OCR_NOT_FOUND_TYPE_HINT = (
    "ลองพิมพ์อัลกอริทึมส่งแทนได้เลย (ใส่หมายเลขข้อทีละบรรทัด)"
)
OCR_NOT_FOUND_HINT_AFTER = 2      # อ่านไม่พบติดกันกี่ครั้งจึงเพิ่มคำแนะนำ


def ocr_problem_message(reason, not_found_streak=0):
    """ข้อความเมื่อใช้ภาพไม่ได้ (โหมด photo ไม่ชวนให้พิมพ์ส่ง)"""
    typed = "" if ALGORITHM_INPUT_MODE == "photo" else " หรือพิมพ์ส่ง"
    text = {
        "failed": f"อ่านภาพไม่ได้ ให้ถ่ายใหม่{typed}",
        "no_algorithm": (
            OCR_NOT_FOUND_MESSAGE + (" หรือพิมพ์ส่งก็ได้" if typed else "")
        ),
        "blank_worksheet": (
            "ในภาพยังไม่มีคำตอบที่เขียน ลองเติมข้อ 2 ก่อนแล้วถ่ายใหม่"
            + (" หรือพิมพ์ส่งก็ได้" if typed else "")
        ),
        "personal_data": (
            "ภาพมีข้อมูลที่อาจเป็นข้อมูลส่วนบุคคล ระบบไม่เก็บผลการอ่านนี้ "
            f"ถ่ายใหม่ให้เห็นเฉพาะอัลกอริทึม{typed}"
        ),
    }[reason]

    message = f"{text}\nครั้งนี้ยังไม่นับเป็นครั้งที่ตอบ"

    if (
        reason == "no_algorithm" and typed
        and not_found_streak >= OCR_NOT_FOUND_HINT_AFTER
    ):
        message += f"\n{OCR_NOT_FOUND_TYPE_HINT}"

    return message


def format_ocr_confirmation(text, header=None):
    # บล็อกโค้ด: Discord ไม่เรียงเลขข้อใหม่/ไม่ตีความ * และคัดลอกไปแก้ได้
    return (
        f"{header or OCR_CONFIRM_HEADER}\n```\n{text}\n```\n"
        f"{OCR_CHECK_WARNING}\n{OCR_CONFIRM_FOOTER}"
    )


# ข้อความที่ขึ้นต้นว่าเป็นคำอธิบาย (มีหรือไม่มี ":" ก็ได้)
_EXPLANATION_PREFIX = re.compile(r"^\s*(?:คำอธิบาย|อธิบาย|เหตุผล)\s*[:：]?\s*")
# บรรทัดแรกของอัลกอริทึม: เลขข้อ คำเริ่ม หรือคำกริยาของขั้น
_ALGORITHM_FIRST_LINE = re.compile(
    r"^\s*(?:[-*•]\s*)?(?:\d{1,2}\s?[.)]|เริ่ม|รับค่า|รับข้อมูล|รับจำนวน|กำหนด"
    r"|คำนวณ|แสดง|อ่านค่า|ป้อน|(?:start|begin|input|read)\b)",
    re.IGNORECASE,
)
OCR_NOT_ALGORITHM_MESSAGE = (
    "ข้อความนี้ยังไม่ใช่อัลกอริทึม ถ้าตรงกับที่อ่านได้ให้พิมพ์ ถูกต้อง "
    "หรือพิมพ์อัลกอริทึมฉบับแก้ไขทั้งก้อน หรือส่งภาพใหม่"
)
OCR_STILL_READING_MESSAGE = "กำลังอ่านภาพอยู่ รอสักครู่นะ"
OCR_CORRECTION_HEADER = "ฉบับแก้ไขดังนี้"


def is_explanation_text(text):
    return bool(_EXPLANATION_PREFIX.match(text or ""))


def is_algorithm_correction(text, debug=False):
    """ข้อความที่พิมพ์ช่วงยืนยันผลภาพ เป็นอัลกอริทึมฉบับแก้ไขหรือไม่
    ด่านแรกคือตัวตรวจเดียวกับการพิมพ์อัลกอริทึมตามปกติ แต่ตัวตรวจนั้นผ่านทุกประโยค
    ที่มีคำอย่าง เริ่ม/จบ/แสดง จึงต้องมีรูปร่างของอัลกอริทึมด้วย: ไม่ใช่คำอธิบาย
    บรรทัดแรกเป็นขั้นของอัลกอริทึม และมีอย่างน้อย 3 บรรทัดหรือเลขข้อ 2 ข้อ"""
    if is_explanation_text(text):
        return False

    algorithm = split_debug_answer(text)[0] if debug else (text or "")

    if not algorithm.strip() or is_non_algorithm_text(algorithm):
        return False

    lines = [line for line in algorithm.splitlines() if line.strip()]

    return bool(_ALGORITHM_FIRST_LINE.match(lines[0])) and (
        len(lines) >= 3 or len(_NUMBERED_ITEM.findall(algorithm)) >= 2
    )


# ขั้นที่ต้องพิมพ์ตอบ: ภาพ/ไฟล์ล้วนไม่นับเป็นคำตอบ
TYPED_ANSWER_PHASES = ANSWER_ONLY_PHASES | {"PLANNING_QP"}

# ชื่อไฟล์ที่ Discord สร้างเองเมื่อข้อความยาวเกินขีดจำกัด
LONG_TEXT_FILENAME = "message.txt"
MAX_LONG_TEXT_BYTES = 64 * 1024
LONG_TEXT_FAILED_MESSAGE = (
    "อ่านข้อความยาวนี้ไม่ได้ ลองแบ่งส่งเป็นข้อความที่สั้นลง"
)


class LongTextMessage:
    """ข้อความที่มาเป็น message.txt: content คือเนื้อหาในไฟล์ ไฟล์นั้นไม่นับเป็น
    ไฟล์แนบอีก (ไฟล์แนบอื่นยังอยู่) ส่วนอื่นเหมือนข้อความเดิม"""

    def __init__(self, message, content, attachments):
        self._message = message
        self.content = content
        self.attachments = attachments

    def __getattr__(self, name):
        return getattr(self._message, name)


async def read_long_text_message(message):
    """คืนข้อความเดิมถ้าไม่มี message.txt ; ถ้ามี อ่านในหน่วยความจำแล้วคืนเป็น
    ข้อความปกติ ; อ่านไม่ได้ แจ้งผู้เรียนแล้วคืน None (ไม่บันทึก ไม่นับ)"""
    attachments = list(getattr(message, "attachments", None) or [])
    long_text = next(
        (
            item for item in attachments
            if str(getattr(item, "filename", "")).lower()
            == LONG_TEXT_FILENAME
        ),
        None
    )

    if long_text is None:
        return message

    text = ""

    try:
        if (getattr(long_text, "size", 0) or 0) <= MAX_LONG_TEXT_BYTES:
            data = await long_text.read()

            if len(data) <= MAX_LONG_TEXT_BYTES:
                text = data.decode("utf-8-sig").replace("\r\n", "\n").strip()
    except Exception as e:
        print(f"⚠️ message.txt Error: {type(e).__name__}")

    if not text:
        await message.channel.send(LONG_TEXT_FAILED_MESSAGE)
        return None

    typed = (message.content or "").strip()

    return LongTextMessage(
        message,
        f"{typed}\n{text}" if typed else text,
        [item for item in attachments if item is not long_text]
    )


class AlgorithmSubmission:
    """ข้อความที่จะเข้าขั้นตรวจ: เหมือนข้อความพิมพ์ทุกประการ (content แทนได้)
    พร้อมข้อมูลที่มาของคำตอบสำหรับบันทึก log"""

    def __init__(self, message, content, input_record, pending=None):
        self._message = message
        self.content = content
        self.input_record = input_record
        self.pending = pending

    def __getattr__(self, name):
        return getattr(self._message, name)


def _typed_submission(message):
    return AlgorithmSubmission(message, message.content, {
        "input_mode": "text", "ocr_raw_text": None,
        "confirmed_text": message.content, "edited": False,
        "ocr_seconds": None,
    })


def _photo_submission(message, pending, content, edited, explanation=None):
    # คำอธิบายที่พิมพ์ช่วงยืนยัน (โจทย์ debug) แนบท้ายด้วย marker เดิม ระบบประเมิน
    # แยกออกจากอัลกอริทึมเหมือนการพิมพ์ส่งปกติ
    submitted = (
        f"{content}\nอธิบาย: {explanation}" if explanation else content
    )

    return AlgorithmSubmission(message, submitted, {
        # ผลอ่านเฉพาะส่วนอัลกอริทึม (ก่อนผู้เรียนแก้) ไม่เก็บส่วนอื่นของใบงาน
        "input_mode": "photo",
        "ocr_raw_text": pending.get("ocr_text", pending["text"]),
        "confirmed_text": content, "edited": edited,
        "ocr_seconds": pending["seconds"],
        **({"explanation": explanation} if explanation else {}),
    }, pending)


def restore_pending_ocr(session, message):
    """ประเมินไม่สำเร็จ: คืนผลที่รอยืนยัน ให้พิมพ์ ถูกต้อง ส่งซ้ำได้"""
    pending = getattr(message, "pending", None)

    if pending and not session.get("pending_ocr"):
        session["pending_ocr"] = pending
        explanation = (message.input_record or {}).get("explanation")

        if explanation:
            session["pending_explanation"] = explanation


def record_algorithm_input(session, message, counted):
    """บันทึกที่มาของอัลกอริทึมลง learning log (คอลัมน์ extra ไม่เก็บภาพ)"""
    record = getattr(message, "input_record", None)

    if record:
        _append_session_event(
            session.get("session_id"), "algorithm_inputs",
            {**record, "counted": counted}
        )


OCR_QUEUE_MESSAGE = "ระบบกำลังรอคิวอ่านภาพ รอสักครู่นะ ไม่ต้องส่งซ้ำ"

# ดีบักผลอ่านภาพ: ตั้ง OCR_DEBUG_CONSOLE=1 ก่อนเปิดบอท (ปิดเป็นค่าเริ่มต้น)
OCR_DEBUG_ENV = "OCR_DEBUG_CONSOLE"


def ocr_debug_enabled():
    """เปิดเมื่อสั่งเองและ stdout เป็นหน้าจอเทอร์มินัลจริงเท่านั้น: ถ้าถูกส่งเข้า
    ไฟล์ pipe หรือระบบเก็บ log (เช่น บนเซิร์ฟเวอร์) จะไม่พิมพ์"""
    if os.getenv(OCR_DEBUG_ENV, "").strip() != "1":
        return False

    try:
        return bool(sys.stdout.isatty())
    except Exception:
        return False


def print_ocr_debug(raw_text):
    """พิมพ์ผล OCR ดิบและหลังทำความสะอาดลง console อย่างเดียว ไม่เขียนลง log/ไฟล์
    ไม่มีผลต่อการทำงานของบอท"""
    if not ocr_debug_enabled():
        return

    try:
        raw = raw_text or ""
        print("\n===== OCR DEBUG: ข้อความดิบ =====")

        # คงหลักเดิม: ผลที่ตรวจพบข้อมูลส่วนบุคคลไม่ถูกแสดงที่ใด
        if contains_personal_data(raw):
            print("(พบรูปแบบข้อมูลส่วนบุคคล จึงไม่แสดงเนื้อหา)")
            print("===== OCR DEBUG: จบ =====\n")
            return

        print(raw if raw.strip() else "(ว่าง)")
        print(
            "----- ความยาว {} ตัวอักษร | <figure> เปิด {} ปิด {} | <table> {}"
            .format(
                len(raw), len(re.findall(r"(?i)<figure\b", raw)),
                len(re.findall(r"(?i)</figure>", raw)),
                len(re.findall(r"(?i)<table\b", raw))
            )
        )
        print("===== OCR DEBUG: หลังทำความสะอาด =====")
        print(extract_algorithm_from_ocr(raw) or "(ไม่พบอัลกอริทึม)")
        print("----- ถือเป็นใบงานเปล่า:", is_blank_worksheet(raw))
        print("===== OCR DEBUG: จบ =====\n")
    except Exception as error:
        print(f"⚠️ OCR Debug Error: {type(error).__name__}")


async def handle_algorithm_image(message, session, attachments):
    """อ่านภาพแรกด้วย OCR แล้วแสดงผลให้ยืนยัน ไม่ประเมินและไม่นับครั้งที่ตอบ"""
    channel = message.channel

    if ALGORITHM_INPUT_MODE == "text":
        await channel.send(TEXT_MODE_NO_IMAGE_MESSAGE)
        return

    image = next(
        (
            item for item in attachments
            if str(getattr(item, "filename", "")).lower().endswith(
                IMAGE_EXTENSIONS
            )
            or getattr(item, "content_type", None) in IMAGE_CONTENT_TYPES
        ),
        None
    )

    if image is None or (getattr(image, "size", 0) or 0) > MAX_IMAGE_BYTES:
        await channel.send(BAD_IMAGE_MESSAGE)
        return

    # ภาพใหม่แทนผลเดิมเสมอ (แม้ภาพใหม่จะอ่านไม่ได้ ผลเก่าก็ไม่ถูกใช้แล้ว)
    session.pop("pending_ocr", None)
    ticket = session.get("ocr_ticket", 0) + 1
    session["ocr_ticket"] = ticket

    def superseded():
        """มีภาพ/ข้อความใหม่กว่า หรือ session จบ/เปลี่ยนขั้นแล้ว"""
        return (
            pending_learning_sessions.get(message.author.id) is not session
            or session.get("ocr_ticket") != ticket
            or session.get("phase") != "ALGORITHM_ANSWER"
        )

    session["ocr_reading"] = ticket
    processing = await channel.send(OCR_READING_MESSAGE)

    # คิวจำกัดอัตรา OCR: เวลารอคิวไม่นับใน timeout ของการอ่านภาพ ; ภาพที่ถูกแทน
    # ระหว่างรอออกจากคิวโดยไม่ใช้โควตา
    def still_wanted():
        return not superseded()

    async with resilience.wait_notice(
        channel, OCR_QUEUE_MESSAGE, still_wanted=still_wanted
    ):
        admitted = await resilience.ocr_limiter.acquire(still_wanted)

    if not admitted:
        if session.get("ocr_reading") == ticket:
            session.pop("ocr_reading")

        try:
            await processing.delete()
        except Exception:
            pass

        return

    started = time.perf_counter()
    raw_text = None

    try:
        data = await image.read()     # อยู่ในหน่วยความจำเท่านั้น

        if len(data) > MAX_IMAGE_BYTES:
            raise ValueError("image too large")

        raw_text = await asyncio.wait_for(
            asyncio.to_thread(run_typhoon_ocr, data, OCR_TIMEOUT_SECONDS),
            timeout=OCR_TIMEOUT_SECONDS
        )
    except Exception as e:
        # พิมพ์เฉพาะชนิด error ไม่พิมพ์เนื้อหา
        print(f"⚠️ OCR Error: {type(e).__name__}")

    seconds = round(time.perf_counter() - started, 2)

    if session.get("ocr_reading") == ticket:
        session.pop("ocr_reading")

    try:
        await processing.delete()
    except Exception:
        pass

    if superseded():
        return

    print_ocr_debug(raw_text)

    if not (raw_text or "").strip():
        await channel.send(ocr_problem_message("failed"))
        return

    # ตรวจข้อมูลส่วนบุคคลจากผลดิบทั้งก้อน: เจอแล้วทิ้ง ไม่แสดง ไม่บันทึก
    if contains_personal_data(raw_text):
        await channel.send(ocr_problem_message("personal_data"))
        return

    # ใบงานเปล่า: ไม่ให้ยืนยัน ไม่เรียก AI ไม่นับครั้ง
    if is_blank_worksheet(raw_text):
        await channel.send(ocr_problem_message("blank_worksheet"))
        return

    cleaned = extract_algorithm_from_ocr(raw_text)

    if not cleaned:
        # ตัวนับอยู่ใน session: !cancel หรือเริ่มโจทย์ใหม่ได้ session ใหม่
        # ไม่เกี่ยวกับจำนวนครั้งที่ตอบ
        streak = session.get("ocr_not_found_streak", 0) + 1
        session["ocr_not_found_streak"] = streak
        await channel.send(ocr_problem_message("no_algorithm", streak))
        return

    session.pop("ocr_not_found_streak", None)

    # ผลอ่านดิบทั้งใบไม่ถูกเก็บต่อ เก็บเฉพาะส่วนอัลกอริทึมที่ดึงได้
    session["pending_ocr"] = {"text": cleaned, "seconds": seconds}
    await send_long_message(channel, format_ocr_confirmation(cleaned))


async def receive_algorithm_input(message, session):
    """
    ด่านรับคำตอบขั้นรออัลกอริทึม
    คืน None = จัดการแล้ว (ไม่ประเมิน ไม่นับ) ; คืน message = ไปต่อตาม flow เดิม
    """
    attachments = getattr(message, "attachments", None)

    if attachments:
        await handle_algorithm_image(message, session, attachments)
        return None

    text = (message.content or "").strip()
    pending = session.get("pending_ocr")
    reading = session.get("ocr_reading") is not None
    debug = bool(session.get("bug_info"))

    if pending and _OCR_CONFIRM_WORD.fullmatch(text):
        # ดึงออกก่อน await ใด ๆ: พิมพ์คำยืนยันซ้ำจะไม่ประเมินสองรอบ
        session.pop("pending_ocr")
        explanation = session.pop("pending_explanation", None)
        original = pending.get("ocr_text", pending["text"])
        edited = " ".join(pending["text"].split()) != " ".join(
            original.split()
        )
        return _photo_submission(
            message, pending, pending["text"], edited, explanation
        )

    # ช่วงรอยืนยันผลภาพ (หรือกำลังอ่านภาพ) โจทย์ debug: ข้อความที่ขึ้นต้นว่าอธิบาย
    # คือคำอธิบาย เก็บไว้แนบตอนยืนยัน ไม่ใช่อัลกอริทึม
    if (pending or reading) and debug and is_explanation_text(text):
        explanation = _EXPLANATION_PREFIX.sub("", text, count=1).strip()

        if explanation:
            session["pending_explanation"] = explanation
            await message.channel.send(
                f"{DEBUG_EXPLANATION_RECORDED_MESSAGE}\n"
                + (OCR_CONFIRM_FOOTER if pending else OCR_STILL_READING_MESSAGE)
            )
            return None

    # ขอคำใบ้/ขอจบ ใช้ทางเดิม ผลที่รอยืนยันยังอยู่
    if not is_explanation_text(text) and help_category_for_phase(
        text, "ALGORITHM_ANSWER"
    ):
        return message

    if pending:
        # ข้อความอื่นทั้งหมดไม่ถูกส่งตรวจทันที: ฉบับแก้ไขต้องยืนยันอีกครั้ง
        if not is_algorithm_correction(text, debug):
            await message.channel.send(OCR_NOT_ALGORITHM_MESSAGE)
            return None

        corrected = message.content.strip()

        if debug:
            corrected, explanation, _ = split_debug_answer(corrected)

            if explanation:
                session["pending_explanation"] = explanation

        session["pending_ocr"] = {
            "text": corrected,
            "ocr_text": pending.get("ocr_text", pending["text"]),
            "seconds": pending["seconds"],
        }
        await send_long_message(
            message.channel,
            format_ocr_confirmation(corrected, OCR_CORRECTION_HEADER)
        )
        return None

    # ระหว่างอ่านภาพ: ข้อความที่ไม่ใช่อัลกอริทึมต้องไม่ทำให้ผลอ่านถูกทิ้ง
    if reading and not is_algorithm_correction(text, debug):
        await message.channel.send(OCR_STILL_READING_MESSAGE)
        return None

    if ALGORITHM_INPUT_MODE == "photo" and looks_like_algorithm_answer(text):
        await message.channel.send(PHOTO_MODE_REMINDER_MESSAGE)
        return None

    # พิมพ์ส่งเอง: ภาพที่กำลังอ่านอยู่ (ถ้ามี) ไม่ใช้แล้ว
    if looks_like_algorithm_answer(text):
        session["ocr_ticket"] = session.get("ocr_ticket", 0) + 1
        session.pop("ocr_reading", None)
        session.pop("pending_explanation", None)

    return _typed_submission(message)


# ==================================================
# Student Answer Listener
# ==================================================

@bot.event
async def on_message(message):
    claims = []

    try:
        await _handle_message(message, claims)
    except asyncio.CancelledError:
        if not any(turn.cancelled for _, turn in claims):
            raise                   # ไม่ใช่ !cancel (เช่น บอทกำลังปิด)

        uncancel = getattr(asyncio.current_task(), "uncancel", None)

        if uncancel:
            uncancel()
    finally:
        # ลบเฉพาะรอบของตัวเอง: หลัง !cancel อาจมีรอบใหม่ของผู้ใช้คนเดิมแล้ว
        for user_id, turn in claims:
            if ai_turns_in_progress.get(user_id) is turn:
                ai_turns_in_progress.pop(user_id)


def check_turn_not_cancelled(message):
    """หลังรอ AI: ถ้ารอบของข้อความนี้ถูกยกเลิก ห้ามแสดงหรือบันทึกผล"""
    turn = ai_turns_in_progress.get(message.author.id)

    if turn is None or turn.task is not asyncio.current_task():
        task = asyncio.current_task()
        cancelling = getattr(task, "cancelling", None)

        if cancelling and cancelling():
            raise asyncio.CancelledError()

        return

    turn.raise_if_cancelled()


async def _handle_message(message, claims):

    # ----------------------------------------------
    # Debug: confirm Discord message reaches on_message
    # ----------------------------------------------
    print(
        f"[ON_MESSAGE] "
        f"user={message.author.id} "
        f"content={message.content!r}"
    )

    # ----------------------------------------------
    # Ignore Bot Messages
    # ----------------------------------------------
    if message.author.bot:
        return

    user_id = message.author.id
    in_guild = getattr(message, "guild", None) is not None

    # ----------------------------------------------
    # ห้องรวมรับเฉพาะคำสั่ง (!...) ซึ่งจะตอบกลับทาง DM
    # ข้อความธรรมดา (คำตอบของ session) ต้องส่งใน DM เท่านั้น
    # ----------------------------------------------
    if in_guild and not message.content.startswith("!"):
        return

    # ----------------------------------------------
    # Registration Change Confirmation
    # (ต้องเช็คก่อนอย่างอื่นเสมอ เผื่อผู้เรียนกำลังตอบยืนยัน)
    # ----------------------------------------------
    if user_id in pending_registration_changes:
        await handle_registration_confirmation(message)
        return

    # ----------------------------------------------
    # !register ต้องใช้ได้เสมอ ไม่ว่าจะลงทะเบียนแล้วหรือยัง
    # ----------------------------------------------
    if message.content.strip().lower().startswith("!register"):
        await bot.process_commands(message)
        return

    # ----------------------------------------------
    # บังคับลงทะเบียนก่อนใช้งานอย่างอื่นทั้งหมด
    # ----------------------------------------------
    if not is_registered(user_id):
        if in_guild:
            await open_dm(
                message.author,
                message.channel,
                REGISTRATION_REQUIRED_MESSAGE
            )
        else:
            await message.channel.send(REGISTRATION_REQUIRED_MESSAGE)
        return

    # ----------------------------------------------
    # Allow Discord Commands
    # ----------------------------------------------
    if message.content.startswith("!"):
        await bot.process_commands(message)
        return

    # ----------------------------------------------
    # Check Pending Learning Session
    # ----------------------------------------------
    if user_id not in pending_learning_sessions:
        await bot.process_commands(message)
        return

    # ตรวจก่อนอ่าน/ดึงข้อมูลใด ๆ ของ session (ผลภาพที่รอยืนยันต้องไม่ถูกดึงออก)
    if await reject_while_ai_busy(message):
        return

    session = pending_learning_sessions[user_id]

    # ----------------------------------------------
    # message.txt (Discord แปลงข้อความยาวเป็นไฟล์) อ่านเป็นข้อความตามเดิมทุกขั้น
    # ----------------------------------------------
    message = await read_long_text_message(message)

    if message is None:
        return

    # ----------------------------------------------
    # !learn Session (คำถามเดียว คำตอบเดียว จบทันที)
    # ไม่มี hint, Algorithm, Evaluation QP, max attempts หรือ phase ใด ๆ
    # จึงต้องเช็คก่อนทุกอย่างด้านล่างที่ผูกกับกลไกของ !alg/!problem
    # ----------------------------------------------
    if session.get("is_learn_session"):
        await handle_learn_response(message, session)
        return

    # ----------------------------------------------
    # Quit Confirmation (รอคำตอบยืนยันจากรอบก่อนหน้า)
    # ----------------------------------------------
    if session.get("awaiting_quit_confirmation"):
        await handle_quit_confirmation(message, session)
        return

    # ----------------------------------------------
    # โจทย์ตรวจสอบจุดผิด: ข้อความนี้คือคำอธิบายที่ถามต่อหลังได้ GOOD
    # (ตรวจก่อน Help Triggers เพราะ "ไม่รู้" ในขั้นนี้ = ข้ามไปขั้นสะท้อน)
    # ----------------------------------------------
    if session.get("phase") == DEBUG_EXPLANATION_PHASE:
        await handle_debug_explanation(message, session)
        return

    # ----------------------------------------------
    # ขั้น Planning/Monitoring/Evaluation: ส่งแต่ภาพ/ไฟล์โดยไม่มีข้อความ
    # -> ขอให้พิมพ์ตอบ ไม่อ่านภาพ ไม่บันทึกเป็นคำตอบว่าง ไม่เปลี่ยนขั้น
    # ----------------------------------------------
    if (
        session.get("phase") in TYPED_ANSWER_PHASES
        and getattr(message, "attachments", None)
        and not (message.content or "").strip()
    ):
        await message.channel.send(TYPE_YOUR_ANSWER_MESSAGE)
        return

    # ----------------------------------------------
    # ขั้นรออัลกอริทึม: รับได้ทั้งข้อความและภาพถ่าย (OCR + ยืนยัน)
    # ภาพในขั้นอื่นไม่ถูกอ่าน ทำงานตามเดิม
    # ----------------------------------------------
    if session.get("phase") == "ALGORITHM_ANSWER":
        message = await receive_algorithm_input(message, session)

        if message is None:
            return

    # ----------------------------------------------
    # Help Triggers (ติดขัด / ยังติด / ขอเฉลย / ขอจบ)
    # ----------------------------------------------
    # โจทย์ตรวจสอบจุดผิดขั้นส่งอัลกอริทึม: ตรวจ trigger เฉพาะส่วนอัลกอริทึม
    # (คำอธิบายหลัง "อธิบาย:" ไม่ควรทำให้ถูกตีเป็นขอความช่วยเหลือ)
    help_text = (
        split_debug_answer(message.content)[0]
        if session.get("bug_info") and session.get("phase") == "ALGORITHM_ANSWER"
        else message.content
    )
    help_category = help_category_for_phase(help_text, session.get("phase"))

    if help_category:
        await handle_help_trigger(message, session, help_category)
        return

    # ----------------------------------------------
    # LG01 Warmup / Wrapup Response
    # ----------------------------------------------
    if session.get("phase") in {"LG01_WARMUP_QP", "LG01_WRAPUP_QP"}:
        if await claim_ai_turn(message, claims):
            await handle_lg01_opening_response(message, session)
        return

    # ----------------------------------------------
    # QP Metacognitive Response
    # ----------------------------------------------
    # QP responses do not consume Adaptive Practice attempts.
    if session.get("phase") in {
        "PLANNING_QP", "MONITORING_QP", "MONITORING_QP_POST_ALGORITHM",
        "EVALUATION_QP"
    }:
        if await claim_ai_turn(message, claims):
            await handle_qp_response(message, session)
        return

    # ----------------------------------------------
    # ขั้นรับอัลกอริทึม: ข้อความที่ไม่ดูเป็นอัลกอริทึมเลย (ไม่มีขั้นตอนเป็นข้อ ๆ
    # และไม่มีคำเกี่ยวกับรับค่า/คำนวณ/แสดงผล/เริ่ม/จบ) ตอบสั้น ๆ ไม่นับครั้งที่ตอบ
    # ไม่เรียก Typhoon ไม่ใช้กฎขาดแสดงผล/จบ (ตรวจหลัง Help Triggers จึง
    # "ไม่รู้"/"ขอเฉลย" ยังไปทางเดิม)
    # ----------------------------------------------
    if session.get("phase") == "ALGORITHM_ANSWER":
        candidate = (
            split_debug_answer(message.content)[0]
            if session.get("bug_info") else message.content
        )

        if is_non_algorithm_text(candidate):
            await message.channel.send(NOT_ALGORITHM_MESSAGE)
            return

    # ----------------------------------------------
    # Show Processing Message
    # ----------------------------------------------
    if not await claim_ai_turn(message, claims):
        restore_pending_ocr(session, message)
        return

    processing_message = await message.channel.send(
        "กำลังวิเคราะห์คำตอบของคุณ..."
    )

    try:

        # --------------------------------------
        # Evaluate Student Answer
        # --------------------------------------
        async with resilience.wait_notice(message.channel, AI_WAIT_MESSAGE):
            result = await asyncio.to_thread(
                evaluate_student_response,
                session["learning_goal"],
                session["question"],
                message.content,
                # โจทย์ตรวจสอบจุดผิดใช้ temperature 0 โจทย์ปกติใช้ตัวเดิม
                # การเรียก AI ผ่านคิว/ลองซ้ำ/เวลารวมสูงสุดบน event loop
                resilience.threaded_llm(
                    ask_evaluation_deterministic
                    if session.get("bug_info") else ask_evaluation,
                    resilience.EVALUATION_POLICY,
                    "algorithm_evaluation_debug"
                    if session.get("bug_info") else "algorithm_evaluation",
                    asyncio.get_running_loop(),
                    ai_turns_in_progress.get(message.author.id)
                ),
                session.get("attempt_history", []),
                session.get("expected_evidence"),
                session.get("practice_prompt"),
                session.get("expected_output"),
                session.get("model_answer"),
                session.get("rule_rejection_count", 0) >= MAX_RULE_REJECTIONS,
                # โจทย์ตรวจสอบจุดผิด (P10-P12) ส่ง bug_info ให้เทียบตรรกะ
                # โจทย์ปกติไม่ส่ง จึงเรียกเหมือนเดิมทุกประการ
                **(
                    {"bug_info": session["bug_info"]}
                    if session.get("bug_info") else {}
                ),
                **(
                    {"numeric_condition": session["numeric_condition"]}
                    if session.get("numeric_condition") else {}
                ),
                situation=session.get("algorithm_question"),
                edge_case=session.get("edge_case"),
                input_spec=session.get("problem_input"),
                # โจทย์ปกติ: ตรวจด้วยโค้ดว่ามี เริ่มต้น/รับค่า/คำนวณ/Output/ขั้นจบ
                # (โจทย์ debug ไม่ใช้)
                **(
                    {"problem_id": session.get("problem_id")}
                    if session.get("bug_info")
                    else {
                        "verify_facts": True,
                        "problem_id": session.get("problem_id"),
                    }
                )
            )

        check_turn_not_cancelled(message)

        # --------------------------------------
        # Delete Processing Message
        # --------------------------------------
        try:
            await processing_message.delete()
        except Exception:
            pass

        # --------------------------------------
        # Evaluation Failed
        # --------------------------------------
        if not result.get("success"):
            restore_pending_ocr(session, message)

            # เรียก AI ไม่สำเร็จ/หมดเวลา: ไม่ให้ระดับแทน AI ไม่นับครั้ง
            # ภาพที่ยืนยันแล้วยังเก็บใน session ไม่ต้องอ่านภาพใหม่
            if result.get("error") == "LLM_ERROR":
                await message.channel.send(
                    EVALUATION_UNAVAILABLE_PHOTO_MESSAGE
                    if getattr(message, "pending", None)
                    else EVALUATION_UNAVAILABLE_TEXT_MESSAGE
                )
                return

            await message.channel.send(
                "ไม่สามารถวิเคราะห์คำตอบได้\n\n"
                f"รายละเอียด: {result.get('message', '-')}"
            )
            return

        # --------------------------------------
        # Extract Evaluation Result
        # --------------------------------------
        level = result.get(
            "understanding_level",
            "PARTIAL"
        )

        feedback = result.get(
            "feedback",
            "-"
        )

        strength = result.get(
            "strength",
            "-"
        )

        improvement = result.get(
            "improvement",
            "-"
        )

        next_action = result.get(
            "next_action",
            "EXPLAIN"
        )

        response_type = result.get(
            "response_type",
            "ALGORITHM_ANSWER"
        )

        progress = result.get(
            "progress",
            ""
        )

        # counted=False: ถูกกฎตีกลับ หรือเป็นคำถามเชิงแนวคิด (ไม่นับครั้งที่ตอบ)
        record_algorithm_input(
            session, message,
            counted=(
                result.get("counts_attempt") is not False
                and response_type != "CONCEPTUAL_QUESTION"
            )
        )

        # --------------------------------------
        # Rule-based check ตีกลับ (ขาดขั้น "จบ"/ขั้นแสดงผล)
        # --------------------------------------
        # ยังไม่ได้ประเมิน Logic จริง จึงไม่นับ attempt, ไม่ให้ hint และไม่ใส่
        # attempt_history แค่แจ้งว่าขาดอะไรแล้วให้แก้ก่อนส่งใหม่ (บันทึกคำตอบ
        # ลง log ได้ แต่ไม่ส่ง attempt เพื่อไม่ให้ attempt_count เพิ่ม)
        if result.get("counts_attempt") is False:
            session["rule_rejection_count"] = (
                session.get("rule_rejection_count", 0) + 1
            )
            rejected_session_id = session.get("session_id")

            if rejected_session_id:
                update_learning_log(
                    session_id=rejected_session_id,
                    student_answer=message.content,
                    understanding_level=level,
                    feedback=feedback,
                    strength=strength,
                    improvement=improvement,
                    next_action=next_action
                )

            rejection_message = (
                "⚪ อัลกอริทึม (Algorithm) ยังไม่ครบองค์ประกอบที่จำเป็น\n"
                f"{clean_bot_text(feedback)}\n"
            )

            if improvement and improvement != "-":
                rejection_message += f"{clean_bot_text(improvement)}\n"

            rejection_message += (
                "ครั้งนี้ยังไม่นับเป็นครั้งที่ตอบ แก้ไขแล้วส่งมาใหม่ได้เลย"
            )

            await send_long_message(message.channel, rejection_message)
            return

        # ผ่าน rule-based check จริง (ครบขั้นบังคับ) เริ่มนับการตีกลับใหม่
        # ถ้าถูกปล่อยผ่านทั้งที่ยังขาด ไม่รีเซ็ต เพื่อให้ครั้งต่อ ๆ ไปยังถูก
        # ส่งให้ Typhoon ประเมินต่อ ไม่วนกลับไปถูกตีกลับอีก
        rule_check_bypassed = bool(result.get("rule_check_bypassed"))

        if not rule_check_bypassed and response_type == "ALGORITHM_ANSWER":
            session["rule_rejection_count"] = 0

        if response_type == "ALGORITHM_ANSWER":
            session["hardcoded_values"] = bool(result.get("hardcoded_values"))
            session["counter_not_incremented_by_one"] = bool(
                result.get("counter_not_incremented_by_one")
            )

        # --------------------------------------
        # Current Attempt
        # --------------------------------------
        attempt = session.get(
            "attempt",
            1
        )

        max_attempts = session.get(
            "max_attempts",
            MAX_ATTEMPTS
        )

        # --------------------------------------
        # Save Student Response to Learning Log
        # --------------------------------------
        session_id = session.get(
            "session_id"
        )

        if session_id:
            update_learning_log(
                session_id=session_id,
                student_answer=message.content,
                understanding_level=level,
                feedback=feedback,
                strength=strength,
                improvement=improvement,
                next_action=next_action,
                attempt=attempt
            )

        # --------------------------------------
        # Save Attempt History
        # --------------------------------------
        session.setdefault("attempt_history", [])

        if response_type == "ALGORITHM_ANSWER":
            session["attempt_history"].append({
                "attempt": attempt,
                # โจทย์ตรวจสอบจุดผิด: เก็บเฉพาะส่วนอัลกอริทึม คำอธิบายไม่เข้า
                # PREVIOUS ATTEMPTS ของ prompt ประเมิน
                "student_answer": (
                    split_debug_answer(message.content)[0]
                    if session.get("bug_info") else message.content
                ),
                "understanding_level": level,
                "improvement": improvement
            })

        # --------------------------------------
        # Conceptual Question
        # --------------------------------------
        if response_type == "CONCEPTUAL_QUESTION":
            conceptual_message = "\n".join(
                clean_bot_text(part)
                for part in (feedback, strength, progress)
                if part and part != "-"
            )
            conceptual_message += (
                "\nลองปรับอัลกอริทึม (Algorithm) จากคำอธิบายนี้ "
                "แล้วส่งคำตอบมาได้เลย"
            )

            await send_long_message(
                message.channel,
                conceptual_message
            )

            # คำถามเชิงแนวคิดไม่ใช้ attempt
            return

        # --------------------------------------
        # Build Feedback Message (ข้อความเดียวสั้น ๆ)
        # --------------------------------------
        feedback_message = format_result_message(
            level, feedback, strength, improvement,
            auto_green=bool(result.get("auto_green"))
        )

        if rule_check_bypassed:
            feedback_message = f"{RULE_BYPASS_NOTICE}\n{feedback_message}"

        # ======================================
        # GOOD
        # ======================================
        if level == "GOOD":
            await send_long_message(message.channel, feedback_message)

            # ส่งครั้งแรก: ถาม Monitoring 1 ข้อก่อน แล้วจึงไป Evaluation
            monitoring_qp = pick_post_algorithm_monitoring_qp(session)

            if monitoring_qp:
                await ask_post_algorithm_monitoring(
                    message, session, monitoring_qp, level, "COMPLETED"
                )
                return

            # โจทย์ตรวจสอบจุดผิด: ถ้าคำตอบนี้ไม่มีคำอธิบาย (ไม่มี marker หรือไม่มี
            # ข้อความหลัง marker) ถามต่ออีก 1 ข้อก่อนขั้นสะท้อน
            if session.get("bug_info") and not (
                split_debug_answer(message.content)[1] or ""
            ).strip():
                session["phase"] = DEBUG_EXPLANATION_PHASE
                await send_long_message(
                    message.channel,
                    "อีกหนึ่งข้อก่อนสะท้อน\n\n"
                    f"{DEBUG_EXPLANATION_QUESTION}"
                )
                return

            await proceed_after_good(message, session)
            return

        # ======================================
        # PARTIAL / NEEDS_IMPROVEMENT
        # ======================================
        attempt += 1
        session["attempt"] = attempt

        # --------------------------------------
        # ส่งครั้งแรก: ถาม Monitoring 1 ข้อก่อน แล้วค่อยให้คำใบ้/ไปต่อ
        # --------------------------------------
        monitoring_qp = pick_post_algorithm_monitoring_qp(session)

        if monitoring_qp:
            await send_long_message(message.channel, feedback_message)
            await ask_post_algorithm_monitoring(
                message, session, monitoring_qp, level,
                "MAX_ATTEMPTS_REACHED" if attempt > max_attempts else None
            )
            return

        # --------------------------------------
        # Maximum Attempts Reached
        # --------------------------------------
        if attempt > max_attempts:

            await send_long_message(message.channel, feedback_message)

            next_phase, next_qp = _get_next_qp_after_algorithm(session)

            if next_qp and not session.get("reflection_shown"):
                session["last_understanding_level"] = level
                session["pending_final_status"] = "MAX_ATTEMPTS_REACHED"
                session["active_qp"] = next_qp
                session["phase"] = next_phase
                session["reflection_shown"] = False
                session["main_question_count"] = (
                    session.get("main_question_count", 1) + 1
                )
                await send_long_message(
                    message.channel,
                    "สะท้อนก่อนจบ\n\n"
                    f"{next_qp.get('system_question', '-')}"
                )
                return

            if session_id:
                complete_learning_session(
                    session_id=session_id,
                    final_status="MAX_ATTEMPTS_REACHED",
                    final_understanding_level=level
                )

            pending_learning_sessions.pop(user_id, None)
            return

        # --------------------------------------
        # คำใบ้ระดับ 1 (PARTIAL และ NEEDS_IMPROVEMENT เหมือนกัน
        # sub-turn ไม่นับเป็นคำถามหลัก)
        # --------------------------------------
        # --------------------------------------
        # Send Adaptive Feedback (ผลวิเคราะห์ แล้วคำใบ้แยกข้อความ)
        # --------------------------------------
        await send_long_message(
            message.channel,
            feedback_message
        )
        await send_long_message(
            message.channel, build_submission_hint(session)
        )

        return

    except asyncio.CancelledError:

        try:
            await processing_message.delete()
        except Exception:
            pass

        raise

    except Exception as e:

        try:
            await processing_message.delete()
        except Exception:
            pass

        restore_pending_ocr(session, message)

        print(
            "\n========== STUDENT EVALUATION ERROR =========="
        )
        print(type(e).__name__)
        print(e)
        print("==============================================\n")

        await message.channel.send(
            "เกิดข้อผิดพลาดระหว่างวิเคราะห์คำตอบ"
        )

    return


# ==================================================
# Run Bot
# ==================================================

STOP_SIGNAL_NAMES = ("SIGTERM", "SIGBREAK")


def install_stop_signals():
    """สัญญาณหยุด (Railway ส่ง SIGTERM ; Windows Ctrl+Break) ใช้ทางเดียวกับ
    Ctrl+C: discord.py ปิดการเชื่อมต่อ แล้ว run_bot ล้างคิวเขียน"""

    def stop(signum, frame):
        signal.raise_signal(signal.SIGINT)

    for name in STOP_SIGNAL_NAMES:
        number = getattr(signal, name, None)

        if number is not None:
            signal.signal(number, stop)


def flush_database_before_exit():
    """ล้างคิวเขียนให้หมด ระหว่างนี้ไม่ให้สัญญาณหยุดซ้ำตัดกลางคัน"""
    for name in STOP_SIGNAL_NAMES + ("SIGINT",):
        number = getattr(signal, name, None)

        if number is not None:
            signal.signal(number, signal.SIG_IGN)

    waiting = storage_db.pending_writes()

    if waiting:
        print(f"กำลังบันทึกข้อมูลที่ค้างในคิว {waiting} รายการ...")

    if storage_db.shutdown():
        print("บันทึกข้อมูลครบแล้ว")


def run_bot(token):
    install_stop_signals()
    backups = BackupScheduler()         # สำรองฐานข้อมูลทุก 10 นาที
    backups.start()

    try:
        bot.run(token)
    finally:
        backups.request_stop()
        flush_database_before_exit()     # ข้อมูลในคิวสำคัญกว่า ทำก่อน
        backups.stop()


if __name__ == "__main__":
    if not TOKEN:
        raise RuntimeError("ไม่พบ DISCORD_TOKEN ในไฟล์ .env")
    run_bot(TOKEN)