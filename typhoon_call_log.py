"""
บันทึกทุก HTTP request ที่ยิงจริงไป Typhoon (รวมการลองซ้ำภายใน SDK) ลง
logs/typhoon_calls.jsonl

เก็บเฉพาะเวลา ชนิดการเรียก ครั้งที่ลอง และสถานะ ห้ามเก็บข้อความ (prompt/คำตอบ
ข้อความ error) หรือ ID ของผู้เรียน ; call_id เป็นเลขสุ่ม ใช้จับกลุ่มการลองซ้ำ
ของการเรียกครั้งเดียวกันเท่านั้น

โมดูลนี้บันทึกอย่างเดียว ไม่เปลี่ยน timeout การลองซ้ำ หรือค่าใด ๆ ของ client
และการบันทึกที่ล้มต้องไม่ทำให้การเรียกล้ม
"""

import contextlib
import contextvars
import json
import os
import threading
import time
import uuid
from datetime import datetime

CALL_LOG_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "logs", "typhoon_calls.jsonl"
)

_kind = contextvars.ContextVar("typhoon_call_kind", default=None)
_call_id = contextvars.ContextVar("typhoon_call_id", default=None)
_attempt = contextvars.ContextVar("typhoon_call_attempt", default=None)
_write_lock = threading.Lock()


@contextlib.contextmanager
def call_kind(kind):
    """ตั้งชนิดของการเรียกในบล็อกนี้ (asyncio.to_thread ส่งค่าต่อให้ thread เอง)"""
    token = _kind.set(kind)

    try:
        yield
    finally:
        _kind.reset(token)


@contextlib.contextmanager
def logical_call(default_kind):
    """การเรียกหนึ่งครั้งของแอป (อาจมีหลาย HTTP request ถ้ามีการลองซ้ำ)"""
    id_token = _call_id.set(_call_id.get() or uuid.uuid4().hex[:12])
    kind_token = _kind.set(_kind.get() or default_kind)

    try:
        yield
    finally:
        _kind.reset(kind_token)
        _call_id.reset(id_token)


@contextlib.contextmanager
def attempt_scope(call_id, number, kind):
    """ใช้โดยตัวลองซ้ำของแอป: ทุกครั้งของการเรียกเดียวกันใช้ call_id เดียวกัน"""
    tokens = (
        (_call_id, _call_id.set(call_id)),
        (_attempt, _attempt.set(number)),
        (_kind, _kind.set(kind)),
    )

    try:
        yield
    finally:
        for variable, token in reversed(tokens):
            variable.reset(token)


def log_fallback(kind, reason, attempts, call_id, duration_ms):
    """หนึ่งบรรทัดต่อการเรียกที่ล้มจนต้องใช้ข้อความสำรอง"""
    _write({
        "start": datetime.now().astimezone().isoformat(
            timespec="milliseconds"
        ),
        "event": "fallback",
        "kind": kind,
        "call_id": call_id,
        "status": "fallback",
        "reason": reason,
        "attempts": attempts,
        "duration_ms": duration_ms,
    })


def _write(entry):
    try:
        line = json.dumps(entry, ensure_ascii=False)

        with _write_lock:
            os.makedirs(os.path.dirname(CALL_LOG_PATH), exist_ok=True)

            with open(CALL_LOG_PATH, "a", encoding="utf-8") as file:
                file.write(line + "\n")
    except Exception as error:
        print(f"⚠️ Typhoon call log error: {type(error).__name__}")


def _attempt_number(request):
    try:
        return int(request.headers.get("x-stainless-retry-count", "0")) + 1
    except Exception:
        return None


def _retry_after(response):
    """ค่าที่เซิร์ฟเวอร์ส่งมา หน่วยวินาที (รูปวันที่เก็บเป็นข้อความตามเดิม)"""
    try:
        milliseconds = response.headers.get("retry-after-ms")

        if milliseconds is not None:
            return float(milliseconds) / 1000

        seconds = response.headers.get("retry-after")

        if seconds is None:
            return None

        try:
            return float(seconds)
        except ValueError:
            return str(seconds)[:40]
    except Exception:
        return None


def instrument(client, default_kind="unknown"):
    """ครอบ client._send_request ของ instance นี้ SDK เรียกเมธอดนี้หนึ่งครั้งต่อ
    หนึ่ง HTTP request (ไม่ใช่ stream จึงรวมเวลาอ่านผลตอบกลับแล้ว)
    client จำลองที่ไม่มีเมธอดนี้คืนกลับตามเดิม"""
    send = getattr(client, "_send_request", None)

    if not callable(send):
        return client

    def logged_send(request, *args, **kwargs):
        entry = {
            "start": datetime.now().astimezone().isoformat(
                timespec="milliseconds"
            ),
            "duration_ms": None,
            "kind": _kind.get() or default_kind,
            "call_id": _call_id.get() or uuid.uuid4().hex[:12],
            "attempt": _attempt.get() or _attempt_number(request),
            "status": "error",
            "http_status": None,
            "retry_after": None,
        }
        started = time.perf_counter()

        try:
            response = send(request, *args, **kwargs)
            code = response.status_code
            entry["http_status"] = code
            entry["status"] = "ok" if code < 400 else "http_error"
            entry["retry_after"] = _retry_after(response)

            return response
        except BaseException as error:
            name = type(error).__name__
            entry["status"] = (
                "timeout" if "Timeout" in name else "connection_error"
            )
            entry["error_type"] = name

            raise
        finally:
            entry["duration_ms"] = round(
                (time.perf_counter() - started) * 1000
            )
            _write(entry)

    client._send_request = logged_send

    return client
