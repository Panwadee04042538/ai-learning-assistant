"""
จำกัดเวลารอการเรียก Typhoon และให้หลายคนใช้พร้อมกันได้

- timeout ต่อคำขอ + เวลารวมสูงสุดต่อการเรียกหนึ่งครั้ง (รวมรอคิวและพักก่อนลองซ้ำ)
- ปิด retry ของ SDK (typhoon_service ตั้ง max_retries=0) แล้วลองซ้ำเองไม่เกิน 1 ครั้ง
  พักแบบ async ; ไม่ลองซ้ำเมื่อ timeout
- คิวจำกัดอัตรา chat และ OCR (ใช้ได้กับบอทโปรเซสเดียว)
- ข้อความบอกผู้เรียนเมื่อรอนาน

ค่าทั้งหมดอ่านตอนเรียก จึงปรับในเทสได้
"""

import asyncio
import contextlib
import contextvars
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import typhoon_call_log


@dataclass(frozen=True)
class Policy:
    request_timeout: float      # ต่อ HTTP request
    deadline: float             # รวมทั้งการเรียก


# คำถาม QP (Planning, Monitoring, สะท้อนผล, !warmup)
QP_POLICY = Policy(request_timeout=20.0, deadline=30.0)
# ประเมินอัลกอริทึม
EVALUATION_POLICY = Policy(request_timeout=30.0, deadline=45.0)

BACKOFF_SECONDS = 2.0
MAX_RETRY_AFTER_SECONDS = 5.0   # 429 ที่ให้รอนานกว่านี้ไม่ลองซ้ำ
MAX_ATTEMPTS = 2                # ครั้งแรก + ลองซ้ำไม่เกิน 1 ครั้ง
WAIT_NOTICE_SECONDS = 8.0
WORKER_THREADS = 48

# timeout ของ request ปัจจุบัน typhoon_service อ่านค่านี้ตอนส่ง
request_timeout = contextvars.ContextVar("typhoon_request_timeout", default=None)

# thread สำหรับส่ง HTTP request แยกจาก default executor: ตัวประเมินที่รันใน
# default executor รอผลจาก pool นี้ จึงไม่แย่ง thread กันจนค้าง
REQUEST_EXECUTOR = ThreadPoolExecutor(
    max_workers=WORKER_THREADS, thread_name_prefix="typhoon-request"
)


def configure_event_loop(loop):
    """ตั้ง default executor (ที่ asyncio.to_thread ใช้) ให้พอสำหรับหลายคนพร้อมกัน"""
    executor = ThreadPoolExecutor(
        max_workers=WORKER_THREADS, thread_name_prefix="bot-worker"
    )
    loop.set_default_executor(executor)

    return executor


# ---------------------------------------------------------------------------
# คิวจำกัดอัตรา
# ---------------------------------------------------------------------------

class RateLimiter:
    """หน้าต่างเลื่อน: ในช่วง window วินาทีใด ๆ ผ่านได้ไม่เกิน limit ครั้ง
    ทุกกฎต้องผ่านพร้อมกัน ; ผู้รอเข้าคิวตามลำดับมาก่อน"""

    MARGIN = 0.02               # กันนาฬิกาและ sleep คลาดเคลื่อน

    def __init__(self, rules, clock=time.monotonic):
        self.rules = tuple(rules)           # ((limit, window_seconds), ...)
        self.clock = clock
        self._stamps = deque()
        self._lock = None
        self._loop = None

    def reset(self):
        self._stamps.clear()
        self._lock = None
        self._loop = None

    def _queue(self):
        loop = asyncio.get_running_loop()

        if self._loop is not loop:
            self._loop, self._lock = loop, asyncio.Lock()

        return self._lock

    def _wait_needed(self, now):
        longest = max((window for _, window in self.rules), default=0)

        while self._stamps and now - self._stamps[0] >= longest + self.MARGIN:
            self._stamps.popleft()

        wait = 0.0

        for limit, window in self.rules:
            if len(self._stamps) >= limit:
                wait = max(
                    wait, self._stamps[-limit] + window + self.MARGIN - now
                )

        return wait

    async def acquire(self, still_wanted=None):
        """รอจนส่งได้ คืน True ; ถ้า still_wanted() เป็น False คืน False
        โดยไม่ใช้โควตา"""
        async with self._queue():
            while True:
                if still_wanted is not None and not still_wanted():
                    return False

                wait = self._wait_needed(self.clock())

                if wait <= 0:
                    self._stamps.append(self.clock())

                    return True

                # ตื่นเป็นช่วงสั้น ๆ เพื่อให้คำขอที่ไม่ต้องการแล้วออกจากคิวได้
                await asyncio.sleep(min(wait, 1.0))


chat_limiter = RateLimiter([(4, 1.0)])
ocr_limiter = RateLimiter([(2, 1.0), (15, 60.0)])


# ---------------------------------------------------------------------------
# การเรียก
# ---------------------------------------------------------------------------

class TyphoonUnavailable(Exception):
    """เรียกไม่สำเร็จภายในข้อจำกัด ผู้เรียกต้องใช้ข้อความสำรอง"""

    def __init__(self, reason, attempts):
        super().__init__(reason)
        self.reason = reason
        self.attempts = attempts


def _error_chain(error):
    while error is not None:
        yield error
        error = error.__cause__


def fallback_reason_of(error):
    """เหตุผลที่ใช้ข้อความสำรอง (ค่าเดียวกับใน typhoon_calls.jsonl ; error อื่น
    ที่ไม่ได้มาจากการเรียก AI เก็บเฉพาะชื่อชนิด ไม่เก็บข้อความ)"""
    if isinstance(error, TyphoonUnavailable):
        return error.reason

    return f"error_{type(error).__name__}"


def _retry_after_of(error):
    for item in _error_chain(error):
        headers = getattr(getattr(item, "response", None), "headers", None)

        if headers is None:
            continue

        for name, divisor in (("retry-after-ms", 1000), ("retry-after", 1)):
            value = headers.get(name)

            if value is not None:
                try:
                    return float(value) / divisor
                except ValueError:
                    return float("inf")     # รูปแบบวันที่: ไม่รอ

    return None


def classify_error(error):
    """คืน (เหตุผล, วินาทีที่ต้องพักก่อนลองซ้ำ หรือ None = ไม่ลองซ้ำ)"""
    names = {type(item).__name__ for item in _error_chain(error)}

    if any("Timeout" in name for name in names):
        return "timeout", None

    status = next(
        (
            code for code in (
                getattr(item, "status_code", None)
                for item in _error_chain(error)
            )
            if code is not None
        ),
        None
    )

    if status == 429 or "TyphoonQuotaError" in names:
        wait = _retry_after_of(error)

        if wait is not None and wait > MAX_RETRY_AFTER_SECONDS:
            return "rate_limit_429", None

        return "rate_limit_429", max(BACKOFF_SECONDS, wait or 0.0)

    if status is not None and status >= 500:
        return "server_error", BACKOFF_SECONDS

    if "APIConnectionError" in names:
        return "connection_error", BACKOFF_SECONDS

    return f"error_{type(error).__name__}", None


async def call_typhoon(func, prompt, policy, kind):
    """เรียก func(prompt) (ฟังก์ชัน sync) ใน thread ภายใต้ข้อจำกัดของ policy
    ล้มหรือหมดเวลา -> บันทึก fallback แล้ว raise TyphoonUnavailable"""
    loop = asyncio.get_running_loop()
    started = loop.time()
    call_id = uuid.uuid4().hex[:12]
    sent = 0

    async def attempts():
        nonlocal sent

        for number in range(1, MAX_ATTEMPTS + 1):
            await chat_limiter.acquire()
            remaining = policy.deadline - (loop.time() - started)

            if remaining <= 0:
                raise TyphoonUnavailable("deadline", sent)

            token = request_timeout.set(
                min(policy.request_timeout, remaining)
            )

            try:
                with typhoon_call_log.attempt_scope(call_id, number, kind):
                    context = contextvars.copy_context()
            finally:
                request_timeout.reset(token)

            sent = number

            try:
                return await loop.run_in_executor(
                    REQUEST_EXECUTOR, context.run, func, prompt
                )
            except Exception as error:
                reason, delay = classify_error(error)
                left = policy.deadline - (loop.time() - started)

                if number >= MAX_ATTEMPTS or delay is None or delay >= left:
                    raise TyphoonUnavailable(reason, sent) from error

                await asyncio.sleep(delay)

    try:
        try:
            return await asyncio.wait_for(attempts(), policy.deadline)
        except asyncio.TimeoutError:
            # request ที่ค้างใน thread จะจบเองตาม timeout ต่อคำขอ ผลถูกทิ้ง
            raise TyphoonUnavailable("deadline", sent) from None
    except TyphoonUnavailable as failure:
        typhoon_call_log.log_fallback(
            kind, failure.reason, failure.attempts, call_id,
            round((loop.time() - started) * 1000)
        )
        raise


class TurnCancelled(Exception):
    """ผู้เรียนยกเลิกแล้ว: โค้ดใน thread ต้องหยุดก่อนใช้หรือบันทึกผล AI"""


class AiTurn:
    """การประมวลผลคำตอบหนึ่งข้อความของผู้เรียน ยกเลิกได้ (!cancel)

    cancel() หยุด task ที่รอ AI (ไม่แสดง/บันทึกอะไรต่อ) และการเรียก AI ที่ thread
    ของตัวประเมินกำลังรออยู่ ; request ที่ส่งไปแล้วอาจจบเองภายหลัง ผลถูกทิ้ง"""

    def __init__(self, task=None):
        self.task = task
        self.cancelled = False
        self.notified = False       # แจ้ง "ข้อความล่าสุดยังไม่ถูกรับ" แล้ว
        self._calls = []

    def track(self, future):
        self._calls.append(future)

        if self.cancelled:
            future.cancel()

    def cancel(self):
        self.cancelled = True

        for future in self._calls:
            future.cancel()

        if self.task is not None:
            self.task.cancel()

    def raise_if_cancelled(self):
        """เรียกบน event loop หลังรอ AI ก่อนแสดงหรือบันทึกผล"""
        if self.cancelled:
            raise asyncio.CancelledError()


def threaded_llm(func, policy, kind, loop, turn=None):
    """ฟังก์ชัน sync สำหรับส่งให้โค้ดที่รันใน thread (ตัวประเมิน) ตัวการลองซ้ำ คิว
    และเวลารวมทำงานบน event loop ห้ามเรียกบน event loop เอง"""

    def call(prompt):
        if turn is not None and turn.cancelled:
            raise TurnCancelled()

        future = asyncio.run_coroutine_threadsafe(
            call_typhoon(func, prompt, policy, kind), loop
        )

        if turn is not None:
            turn.track(future)

        try:
            reply = future.result()
        except BaseException:
            if turn is not None and turn.cancelled:
                raise TurnCancelled() from None

            raise

        # ผลมาถึงหลังยกเลิก: ไม่ส่งต่อให้ตัวประเมิน (จึงไม่มีการเขียน log ผลเก่า)
        if turn is not None and turn.cancelled:
            raise TurnCancelled()

        return reply

    call.wrapped = func

    return call


# ---------------------------------------------------------------------------
# ข้อความระหว่างรอ
# ---------------------------------------------------------------------------

@contextlib.asynccontextmanager
async def wait_notice(channel, text, after=None, still_wanted=None):
    """ส่ง text หนึ่งครั้งถ้างานในบล็อกใช้เวลาเกิน after วินาที แล้วลบเมื่อจบ"""
    delay = WAIT_NOTICE_SECONDS if after is None else after
    state = {"sending": False, "message": None}

    async def later():
        await asyncio.sleep(delay)

        if still_wanted is not None and not still_wanted():
            return

        state["sending"] = True

        try:
            state["message"] = await channel.send(text)
        except Exception as error:
            print(f"⚠️ Wait notice error: {type(error).__name__}")

    task = asyncio.create_task(later())

    try:
        yield
    finally:
        if not state["sending"]:
            task.cancel()

        # asyncio.wait ไม่ยก error ของ task ข้อความรอ และไม่กลืนการยกเลิก
        # ของ task ผู้เรียกที่มาถึงระหว่างรอ
        await asyncio.wait([task])

        if state["message"] is not None:
            with contextlib.suppress(Exception):
                await state["message"].delete()
