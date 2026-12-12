"""
ข้อจำกัดของการเรียก Typhoon: ลองซ้ำ เวลารวม คิวจำกัดอัตรา ข้อความระหว่างรอ
และการไม่บล็อก event loop (ไม่ต่อเครือข่าย)

    python -m pytest tests/test_typhoon_resilience.py
"""

import ast
import asyncio
import json
import os
import sys
import time
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ.setdefault("TYPHOON_API_KEY", "test")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("DISCORD_TOKEN", "test")

import httpx2  # noqa: E402
import openai  # noqa: E402

import main  # noqa: E402
import typhoon_call_log  # noqa: E402
import typhoon_resilience as resilience  # noqa: E402
import typhoon_service  # noqa: E402

REQUEST = httpx2.Request("POST", "http://typhoon.invalid/v1/chat/completions")


def quota(retry_after=None):
    headers = {} if retry_after is None else {"retry-after": str(retry_after)}
    cause = openai.RateLimitError(
        "x", response=httpx2.Response(429, headers=headers, request=REQUEST),
        body=None,
    )
    error = typhoon_service.TyphoonQuotaError("x")
    error.__cause__ = cause

    return error


def server_error():
    error = typhoon_service.TyphoonServerError("x")
    error.__cause__ = openai.InternalServerError(
        "x", response=httpx2.Response(503, request=REQUEST), body=None
    )

    return error


def connection_error():
    return openai.APIConnectionError(request=REQUEST)


def timeout_error():
    return openai.APITimeoutError(request=REQUEST)


def fast_policy(deadline=2.0):
    return resilience.Policy(request_timeout=1.0, deadline=deadline)


def log_rows():
    try:
        with open(typhoon_call_log.CALL_LOG_PATH, encoding="utf-8") as file:
            return [json.loads(line) for line in file]
    except FileNotFoundError:
        return []


class FakeCall:
    def __init__(self, *steps):
        self.steps = list(steps)
        self.timeouts = []

    def __call__(self, prompt):
        self.timeouts.append(resilience.request_timeout.get())
        step = self.steps.pop(0)

        if isinstance(step, (int, float)):
            time.sleep(step)
            return "ช้า"

        if isinstance(step, Exception):
            raise step

        return step


def run_call(fake, policy=None):
    return asyncio.run(resilience.call_typhoon(
        fake, "p", policy or fast_policy(), "qp_test"
    ))


@patch.object(resilience, "BACKOFF_SECONDS", 0.05)
class RetryTest(unittest.TestCase):

    def test_values_in_use(self):
        self.assertEqual(
            (resilience.QP_POLICY.request_timeout,
             resilience.QP_POLICY.deadline), (20, 30)
        )
        self.assertEqual(
            (resilience.EVALUATION_POLICY.request_timeout,
             resilience.EVALUATION_POLICY.deadline), (30, 45)
        )
        self.assertEqual(resilience.MAX_ATTEMPTS, 2)
        self.assertEqual(resilience.MAX_RETRY_AFTER_SECONDS, 5)
        self.assertEqual(resilience.WAIT_NOTICE_SECONDS, 8)
        self.assertGreaterEqual(resilience.WORKER_THREADS, 32)
        self.assertGreaterEqual(resilience.REQUEST_EXECUTOR._max_workers, 32)
        self.assertEqual(resilience.chat_limiter.__class__.MARGIN, 0.02)

    def test_one_retry_for_server_connection_and_short_429(self):
        for error in (server_error(), connection_error(), quota(),
                      quota(0.1)):
            with self.subTest(error=type(error).__name__):
                fake = FakeCall(error, "ได้แล้ว")

                self.assertEqual(run_call(fake), "ได้แล้ว")
                self.assertEqual(len(fake.timeouts), 2)

    def test_never_more_than_one_retry(self):
        fake = FakeCall(server_error(), server_error(), "ไม่ควรถูกเรียก")

        with self.assertRaises(resilience.TyphoonUnavailable) as caught:
            run_call(fake)

        self.assertEqual(
            (caught.exception.reason, caught.exception.attempts),
            ("server_error", 2),
        )
        self.assertEqual(len(fake.timeouts), 2)

    def test_no_retry_on_timeout_long_429_or_other_errors(self):
        for error, reason in (
            (timeout_error(), "timeout"),
            (quota(60), "rate_limit_429"),
            (ValueError("x"), "error_ValueError"),
        ):
            with self.subTest(reason=reason):
                fake = FakeCall(error, "ไม่ควรถูกเรียก")

                with self.assertRaises(
                    resilience.TyphoonUnavailable
                ) as caught:
                    run_call(fake)

                self.assertEqual(caught.exception.reason, reason)
                self.assertEqual(len(fake.timeouts), 1)

    def test_the_overall_deadline_cuts_a_slow_call(self):
        started = time.perf_counter()

        with self.assertRaises(resilience.TyphoonUnavailable) as caught:
            asyncio.run(self._timed(FakeCall(1.5), fast_policy(0.3), started))

        self.assertEqual(caught.exception.reason, "deadline")

    async def _timed(self, fake, policy, started):
        try:
            await resilience.call_typhoon(fake, "p", policy, "qp_test")
        finally:
            self.assertLess(time.perf_counter() - started, 1.0)

    def test_the_request_timeout_never_exceeds_the_time_left(self):
        fake = FakeCall(server_error(), "ได้แล้ว")

        run_call(fake, resilience.Policy(request_timeout=5, deadline=1.0))

        self.assertLessEqual(fake.timeouts[0], 1.0)
        self.assertLess(fake.timeouts[1], fake.timeouts[0])

    def test_each_failed_call_logs_one_fallback_line(self):
        with self.assertRaises(resilience.TyphoonUnavailable):
            run_call(FakeCall(server_error(), server_error()))

        run_call(FakeCall("ได้แล้ว"))
        rows = [r for r in log_rows() if r.get("event") == "fallback"]

        self.assertEqual(len(rows), 1)
        self.assertEqual(
            (rows[0]["kind"], rows[0]["reason"], rows[0]["attempts"]),
            ("qp_test", "server_error", 2),
        )

    def test_the_backoff_does_not_block_the_event_loop(self):
        async def scenario():
            gaps, done = [], False

            async def heartbeat():
                last = time.perf_counter()

                while not done:
                    await asyncio.sleep(0.01)
                    now = time.perf_counter()
                    gaps.append(now - last)
                    last = now

            beat = asyncio.create_task(heartbeat())
            await resilience.call_typhoon(
                FakeCall(server_error(), 0.3), "p", fast_policy(), "qp_test"
            )
            done = True
            await beat

            return max(gaps)

        with patch.object(resilience, "BACKOFF_SECONDS", 0.3):
            self.assertLess(asyncio.run(scenario()), 0.2)


class FakeTime:
    """นาฬิกาจำลอง: asyncio.sleep เลื่อนเวลาทันที"""

    def __init__(self):
        self.now = 0.0
        self._sleep = asyncio.sleep

    def clock(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds
        await self._sleep(0)


class RateLimiterTest(unittest.TestCase):

    def grant_times(self, rules, count):
        fake = FakeTime()
        limiter = resilience.RateLimiter(rules, clock=fake.clock)
        granted = []

        async def one():
            await limiter.acquire()
            granted.append(fake.now)

        async def scenario():
            await asyncio.gather(*(one() for _ in range(count)))

        with patch.object(resilience.asyncio, "sleep", fake.sleep):
            asyncio.run(scenario())

        return granted

    def assert_never_more_than(self, times, limit, window):
        for index in range(len(times) - limit):
            self.assertGreaterEqual(
                times[index + limit] - times[index], window
            )

    def test_ocr_rules_15_per_minute_and_2_per_second(self):
        rules = ((2, 1.0), (15, 60.0))
        # กฎจริงของ ocr_limiter (conftest ปิดไว้ จึงสร้างใหม่ด้วยค่าเดียวกัน)
        source = open(
            os.path.join(ROOT, "typhoon_resilience.py"), encoding="utf-8"
        ).read()
        self.assertIn("ocr_limiter = RateLimiter([(2, 1.0), (15, 60.0)])", source)
        self.assertIn("chat_limiter = RateLimiter([(4, 1.0)])", source)

        times = self.grant_times(rules, 40)

        self.assert_never_more_than(times, 2, 1.0)
        self.assert_never_more_than(times, 15, 60.0)
        self.assertLess(times[14], 10)          # 15 แรกไม่ต้องรอเป็นนาที
        self.assertGreaterEqual(times[15], 60)

    def test_chat_rule_4_per_second(self):
        times = self.grant_times(((4, 1.0),), 30)

        self.assert_never_more_than(times, 4, 1.0)
        self.assertLess(times[-1], 8.5)

    def test_an_unwanted_waiter_leaves_without_using_a_slot(self):
        fake = FakeTime()
        limiter = resilience.RateLimiter(((1, 10.0),), clock=fake.clock)

        async def scenario():
            self.assertTrue(await limiter.acquire())
            self.assertFalse(await limiter.acquire(lambda: False))
            self.assertTrue(await limiter.acquire())

            return fake.now

        with patch.object(resilience.asyncio, "sleep", fake.sleep):
            self.assertLess(asyncio.run(scenario()), 11)


class FakeChannel:
    def __init__(self):
        self.sent, self.deleted = [], []

    async def send(self, text=None, **kwargs):
        self.sent.append(text or "")
        channel = self

        class Sent:
            async def delete(self):
                channel.deleted.append(text)

        return Sent()


class WaitNoticeTest(unittest.TestCase):

    def run_block(self, work, after=0.05, still_wanted=None):
        channel = FakeChannel()

        async def scenario():
            async with resilience.wait_notice(
                channel, "รอ", after=after, still_wanted=still_wanted
            ):
                await asyncio.sleep(work)

        asyncio.run(scenario())

        return channel

    def test_sent_once_only_when_slow(self):
        self.assertEqual(self.run_block(0.01).sent, [])
        slow = self.run_block(0.3)
        self.assertEqual(slow.sent, ["รอ"])
        self.assertEqual(slow.deleted, ["รอ"])

    def test_not_sent_when_no_longer_wanted(self):
        self.assertEqual(
            self.run_block(0.2, still_wanted=lambda: False).sent, []
        )


class NoBlockingCallsTest(unittest.TestCase):
    """ห้ามเรียกฟังก์ชัน sync ที่ไป Typhoon บน event loop ตรง ๆ"""

    BLOCKING = {
        "ask_ai", "ask_grounded_answer", "ask_reflection", "ask_summary",
        "ask_evaluation", "ask_evaluation_deterministic", "run_typhoon_ocr",
        "evaluate_student_response",
    }
    FILES = (
        "main.py", "controllers/planning_controller.py",
        "controllers/monitoring_controller.py",
        "controllers/evaluation_controller.py",
    )

    def test_async_functions_never_call_typhoon_directly(self):
        for name in self.FILES:
            with open(os.path.join(ROOT, name), encoding="utf-8-sig") as file:
                tree = ast.parse(file.read())

            for function in ast.walk(tree):
                if not isinstance(function, ast.AsyncFunctionDef):
                    continue

                for node in ast.walk(function):
                    if (
                        isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Name)
                    ):
                        with self.subTest(file=name, function=function.name):
                            self.assertNotIn(node.func.id, self.BLOCKING)

    def test_the_bot_sets_at_least_32_workers_on_startup(self):
        async def scenario():
            await main.bot.setup_hook()
            loop = asyncio.get_running_loop()

            return loop._default_executor._max_workers

        self.assertGreaterEqual(asyncio.run(scenario()), 32)


if __name__ == "__main__":
    unittest.main()
