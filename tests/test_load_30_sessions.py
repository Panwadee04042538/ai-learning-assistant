"""
โหลดจำลอง 30 เซสชันพร้อมกันผ่าน main.on_message จริง ใช้ SDK จริงกับ transport
จำลองที่ช้า/ล้ม/429/ค้างปนกัน (ไม่ต่อเครือข่าย ไม่เรียก Typhoon)

เวลาถูกย่อลงเพื่อให้เทสเร็ว ยกเว้นเทสคิว chat ที่ใช้ค่าจริง

    python -m pytest tests/test_load_30_sessions.py -s
"""

import asyncio
import json
import os
import re
import sys
import threading
import time
import unittest
from collections import Counter
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ.setdefault("TYPHOON_API_KEY", "test")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("DISCORD_TOKEN", "test")

import httpx2  # noqa: E402
from openai import OpenAI  # noqa: E402

import main  # noqa: E402
import typhoon_call_log  # noqa: E402
import typhoon_resilience as resilience  # noqa: E402
import typhoon_service  # noqa: E402
from services.problem_service import get_problem  # noqa: E402

P04 = get_problem("P04")
USERS = range(5001, 5031)
STAGES = ("alg_text", "alg_photo", "evaluation", "planning", "monitoring")
# พฤติกรรม -> (จำนวน HTTP request ที่คาด, เหตุผล fallback หรือ None = สำเร็จ)
BEHAVIOURS = {
    "ok": (1, None),
    "slow": (1, None),
    "429_then_ok": (2, None),
    "connect_then_ok": (2, None),
    "always_500": (2, "server_error"),
    "429_long": (1, "rate_limit_429"),
    "timeout": (1, "timeout"),
    "hang": (1, "deadline"),
}
MARKER = re.compile(r"zz(\d{4})zz")
EVALUATION_REPLY = json.dumps({
    "response_type": "ALGORITHM_ANSWER", "understanding_level": "PARTIAL",
    "feedback": "มีการรับค่า", "strength": "มีการรับค่า",
    "improvement": "ลองตรวจขั้นแสดงผล", "progress": "",
    "next_action": "HINT",
}, ensure_ascii=False)


class FakeTyphoon:
    """เซิร์ฟเวอร์จำลอง: เลือกพฤติกรรมจากเลขผู้ใช้ในข้อความ (เฉพาะในเทส)"""

    def __init__(self, behaviour_of):
        self.behaviour_of = behaviour_of
        self.release = threading.Event()
        self.lock = threading.Lock()
        self.active, self.peak, self.requests = Counter(), Counter(), Counter()
        self.running = 0
        self.times = []

    def __call__(self, request):
        body = request.content.decode("utf-8")
        users = set(MARKER.findall(body))
        assert len(users) == 1, users
        user = int(users.pop())

        with self.lock:
            self.times.append(time.monotonic())
            self.requests[user] += 1
            number = self.requests[user]
            self.active[user] += 1
            self.running += 1
            self.peak[user] = max(self.peak[user], self.active[user])

        try:
            return self.respond(
                self.behaviour_of(user), number, request,
                "Return ONLY valid JSON" in body
            )
        finally:
            with self.lock:
                self.active[user] -= 1
                self.running -= 1

    def respond(self, behaviour, number, request, wants_json):
        if behaviour == "hang":
            self.release.wait(20)
        elif behaviour == "slow":
            time.sleep(1.2)
        else:
            time.sleep(0.35)

        if behaviour == "always_500":
            return httpx2.Response(500, json={})

        if behaviour == "429_long":
            return httpx2.Response(429, headers={"retry-after": "60"}, json={})

        if behaviour == "429_then_ok" and number == 1:
            return httpx2.Response(429, headers={"retry-after": "0.1"}, json={})

        if behaviour == "connect_then_ok" and number == 1:
            raise httpx2.ConnectError("x", request=request)

        if behaviour == "timeout":
            raise httpx2.ReadTimeout("x", request=request)

        return httpx2.Response(200, json={
            "id": "x", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{
                "index": 0, "finish_reason": "stop",
                "message": {
                    "role": "assistant",
                    "content": (
                        EVALUATION_REPLY if wants_json
                        else "คุณบอกคำตอบของตัวเองแล้ว"
                    ),
                },
            }],
        })

    def client(self):
        return typhoon_call_log.instrument(OpenAI(
            api_key="test", base_url="http://typhoon.invalid/v1",
            max_retries=0,
            http_client=httpx2.Client(transport=httpx2.MockTransport(self)),
        ))


class Channel:
    def __init__(self):
        self.sent = []

    async def send(self, text=None, **kwargs):
        self.sent.append(text or "")

        class Sent:
            async def delete(self):
                pass

        return Sent()

    @property
    def text(self):
        return "\n".join(self.sent)


def author(user_id):
    return type("Author", (), {
        "id": user_id, "bot": False,
        "__str__": lambda self: f"load#{user_id}",
    })()


def message(user_id, channel, content, attachments=()):
    item = type("Message", (), {})()
    item.author = author(user_id)
    item.channel = channel
    item.content = content
    item.attachments = list(attachments)
    item.guild = None

    return item


class LoadHarness(unittest.TestCase):

    def setUp(self):
        main.pending_learning_sessions.clear()
        main.active_problem_context.clear()
        main.ai_turns_in_progress.clear()
        self.saved, self.ocr_calls = [], []

        def no_ocr(data, timeout=None):
            self.ocr_calls.append(1)
            raise AssertionError("ไม่ควรอ่านภาพ")

        self.patches = [
            patch.object(main, "is_registered", lambda uid: True),
            patch.object(main, "get_student_id", lambda uid: f"S-{uid}"),
            patch.object(
                main, "add_learning_log", lambda **kw: {"session_id": "load"}
            ),
            patch.object(main, "update_learning_log", lambda **kw: None),
            patch.object(main, "add_hint_usage", lambda **kw: None),
            patch.object(
                main, "add_metacognitive_response",
                lambda **kw: self.saved.append(kw)
            ),
            patch.object(main, "complete_learning_session", lambda **kw: None),
            patch.object(main, "_append_session_event", lambda *a, **kw: None),
            patch.object(main, "run_typhoon_ocr", no_ocr),
        ]

        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()

        main.pending_learning_sessions.clear()
        main.active_problem_context.clear()
        main.ai_turns_in_progress.clear()

    async def make_session(self, user_id, stage):
        """สร้าง session ด้วย flow จริง แล้วตั้งให้อยู่ในขั้นที่ต้องการ
        คืน (ข้อความที่จะส่ง, ข้อความยืนยันของรอบสอง)"""
        channel = Channel()
        ctx = type("Ctx", (), {})()
        ctx.author, ctx.channel, ctx.send = author(user_id), channel, channel.send
        main.active_problem_context[user_id] = P04
        await main.start_algorithm_flow(ctx, None)
        session = main.pending_learning_sessions[user_id]
        marker = f"zz{user_id}zz"
        algorithm = f"{P04['model_answer']}\nหมายเหตุ {marker}"

        if stage == "planning":
            return f"ต้องรู้ข้อมูลที่รับเข้ามา {marker}"

        if stage in ("evaluation", "monitoring"):
            session["phase"] = (
                "EVALUATION_QP" if stage == "evaluation"
                else "MONITORING_QP_POST_ALGORITHM"
            )
            session["active_qp"] = main.get_session_qp(
                session["lg_id"],
                "Evaluation" if stage == "evaluation" else "Monitoring"
            )
            session["attempt_history"] = [
                {"student_answer": P04["model_answer"]}
            ]

            return f"คิดว่าครบแล้ว {marker}"

        session["phase"] = "ALGORITHM_ANSWER"

        if stage == "alg_photo":
            session["pending_ocr"] = {"text": algorithm, "seconds": 1.0}

            return "ถูกต้อง"

        return algorithm


class ThirtySessionsTest(LoadHarness):

    def test_slow_failing_and_rate_limited_calls_stay_isolated(self):
        names = list(BEHAVIOURS)
        plan = {
            user: (STAGES[i % len(STAGES)], names[i % len(names)])
            for i, user in enumerate(USERS)
        }
        healthy = set()
        fake = FakeTyphoon(
            lambda user: "ok" if user in healthy else plan[user][1]
        )
        policy = self.policy = resilience.Policy(
            request_timeout=3.0, deadline=4.0
        )

        with patch.object(typhoon_service, "client", fake.client()), \
                patch.object(resilience, "QP_POLICY", policy), \
                patch.object(resilience, "EVALUATION_POLICY", policy), \
                patch.object(resilience, "BACKOFF_SECONDS", 0.1), \
                patch.object(resilience, "WAIT_NOTICE_SECONDS", 0.8), \
                patch.object(resilience.chat_limiter, "rules", ((100, 1.0),)):
            try:
                asyncio.run(self.scenario(plan, healthy, fake))
            finally:
                # ปล่อย request ที่ค้าง และรอให้จบก่อนถอด patch ของ log
                fake.release.set()
                deadline = time.monotonic() + 10

                while fake.running and time.monotonic() < deadline:
                    time.sleep(0.05)

                time.sleep(0.2)

    async def scenario(self, plan, healthy, fake):
        policy = self.policy
        resilience.configure_event_loop(asyncio.get_running_loop())
        first = {}

        for user, (stage, _) in plan.items():
            first[user] = await self.make_session(user, stage)

        channels = {user: Channel() for user in plan}
        before = {
            user: (
                main.pending_learning_sessions[user].get("attempt", 1),
                len(main.pending_learning_sessions[user].get(
                    "attempt_history", []
                )),
            )
            for user in plan
        }
        sessions = {u: main.pending_learning_sessions[u] for u in plan}
        finished, lags, running = {}, [], True
        started = time.perf_counter()

        async def heartbeat():
            last = time.perf_counter()

            while running:
                await asyncio.sleep(0.02)
                now = time.perf_counter()
                lags.append(now - last - 0.02)
                last = now

        async def student(user):
            send = lambda: main.on_message(
                message(user, channels[user], first[user])
            )
            original = asyncio.create_task(send())
            await asyncio.sleep(0.1)
            await send()                    # ส่งซ้ำระหว่างรอ 2 ครั้ง
            await send()
            await original
            finished[user] = time.perf_counter() - started

        beat = asyncio.create_task(heartbeat())
        await asyncio.gather(*(student(user) for user in plan))
        running = False
        await beat
        total = time.perf_counter() - started

        by_behaviour = {}

        for user, (_, behaviour) in plan.items():
            by_behaviour.setdefault(behaviour, []).append(finished[user])

        print(f"\n[โหลด] 30 เซสชัน รวม {total:.2f}s | event loop หน่วงสูงสุด "
              f"{max(lags) * 1000:.0f} ms")

        for behaviour, values in by_behaviour.items():
            print(f"   {behaviour:16s} n={len(values)} เสร็จภายใน "
                  f"{min(values):.2f}-{max(values):.2f}s")

        # 1) ไม่มีเซสชันใดบล็อกอีกเซสชัน
        self.assertEqual(len(finished), 30)
        self.assertLess(total, policy.deadline + 3)
        self.assertLess(
            max(by_behaviour["ok"]), min(by_behaviour["hang"]) - 1.0
        )
        self.assertLess(max(lags), 0.5)

        # 2) ไม่เรียก AI ซ้อนต่อผู้ใช้หนึ่งคน และข้อความซ้ำไม่ทำให้เรียกเพิ่ม
        for user, (stage, behaviour) in plan.items():
            with self.subTest(user=user, stage=stage, behaviour=behaviour):
                self.assertEqual(fake.peak[user], 1)
                self.assertEqual(
                    fake.requests[user], BEHAVIOURS[behaviour][0]
                )
                self.assertEqual(
                    channels[user].sent.count(main.AI_BUSY_MESSAGE), 1
                )
                self.assertLessEqual(
                    channels[user].sent.count(main.AI_WAIT_MESSAGE), 1
                )

                if behaviour in ("slow", "hang"):
                    self.assertIn(main.AI_WAIT_MESSAGE, channels[user].sent)

        self.assertEqual(main.ai_turns_in_progress, {})

        # 3) ใช้ข้อความสำรอง = ไม่นับครั้งที่ตอบ ไม่ให้ระดับ
        fallback_users = [
            u for u, (_, b) in plan.items() if BEHAVIOURS[b][1]
        ]
        self.assertTrue(
            {plan[u][0] for u in fallback_users} == set(STAGES),
            "ข้อความสำรองต้องถูกทดสอบครบทุกขั้น",
        )

        for user in fallback_users:
            stage = plan[user][0]
            shown = channels[user].text

            with self.subTest(user=user, stage=stage):
                if stage.startswith("alg"):
                    session = sessions[user]
                    self.assertEqual(
                        (session.get("attempt", 1),
                         len(session.get("attempt_history", []))),
                        before[user],
                    )
                    self.assertEqual(session["phase"], "ALGORITHM_ANSWER")
                    expected = (
                        main.EVALUATION_UNAVAILABLE_PHOTO_MESSAGE
                        if stage == "alg_photo"
                        else main.EVALUATION_UNAVAILABLE_TEXT_MESSAGE
                    )
                    self.assertIn(expected, channels[user].sent)

                    if stage == "alg_photo":
                        self.assertIn("pending_ocr", session)

                    for mark in ("🟢", "🟡", "🔴", "รายละเอียด:"):
                        self.assertNotIn(mark, shown)
                elif stage == "evaluation":
                    self.assertIn(
                        main.REFLECTION_FALLBACK_MESSAGE, channels[user].sent
                    )
                    self.assertIn(main.ROUND_COMPLETE_MESSAGE, shown)
                else:
                    self.assertIn(main.QP_FALLBACK_MESSAGE, shown)

        stored = Counter(row.get("feedback") for row in self.saved)
        qp_fallbacks = [
            plan[u][0] for u in fallback_users
            if not plan[u][0].startswith("alg")
        ]
        self.assertEqual(
            stored[main.REFLECTION_FALLBACK_MESSAGE],
            qp_fallbacks.count("evaluation"),
        )
        self.assertEqual(
            stored[main.QP_FALLBACK_MESSAGE],
            len(qp_fallbacks) - qp_fallbacks.count("evaluation"),
        )

        # 4) log ระบุ fallback ถูกต้อง
        with open(typhoon_call_log.CALL_LOG_PATH, encoding="utf-8") as file:
            raw = file.read()

        rows = [json.loads(line) for line in raw.splitlines()]
        fallbacks = [r for r in rows if r.get("event") == "fallback"]
        kinds = {
            "alg_text": "algorithm_evaluation",
            "alg_photo": "algorithm_evaluation",
            "evaluation": "qp_evaluation_qp",
            "planning": "qp_planning_qp",
            "monitoring": "qp_monitoring_qp_post_algorithm",
        }
        self.assertEqual(
            Counter((r["kind"], r["reason"], r["attempts"]) for r in fallbacks),
            Counter(
                (kinds[plan[u][0]], BEHAVIOURS[plan[u][1]][1],
                 BEHAVIOURS[plan[u][1]][0])
                for u in fallback_users
            ),
        )
        succeeded = {r["call_id"] for r in rows if r.get("status") == "ok"}
        self.assertEqual(
            succeeded & {r["call_id"] for r in fallbacks}, set()
        )
        self.assertNotIn("zz5", raw)
        self.assertNotIn("S-50", raw)

        # 5) รอบสอง: ระบบกลับมาปกติ ส่ง "ถูกต้อง"/ข้อความเดิมแล้วตรวจได้ ไม่อ่านภาพใหม่
        for user in fallback_users:
            stage = plan[user][0]

            if not stage.startswith("alg"):
                continue

            healthy.add(user)
            channel = Channel()
            await main.on_message(message(user, channel, first[user]))

            with self.subTest(retry=user, stage=stage):
                self.assertIn("🟡", channel.text)
                self.assertEqual(
                    len(sessions[user]["attempt_history"]), 1
                )

        self.assertEqual(self.ocr_calls, [])


class RealChatLimitTest(LoadHarness):
    """ค่าจริง: คิว chat 4 ครั้ง/วินาที และเวลาจริงของ policy"""

    def test_thirty_students_at_once_stay_within_four_per_second(self):
        fake = FakeTyphoon(lambda user: "ok")

        with patch.object(typhoon_service, "client", fake.client()), \
                patch.object(resilience.chat_limiter, "rules", ((4, 1.0),)):
            asyncio.run(self.scenario())

        times = sorted(fake.times)
        self.assertEqual(len(times), 30)
        spans = [times[i + 4] - times[i] for i in range(len(times) - 4)]
        print(f"\n[คิว chat จริง] 30 request กระจาย {times[-1] - times[0]:.2f}s "
              f"| ช่วงสั้นสุดของ 5 request ติดกัน {min(spans):.2f}s")
        self.assertGreaterEqual(min(spans), 0.97)

        with open(typhoon_call_log.CALL_LOG_PATH, encoding="utf-8") as file:
            self.assertNotIn('"fallback"', file.read())

    async def scenario(self):
        resilience.configure_event_loop(asyncio.get_running_loop())
        first = {}

        for index, user in enumerate(USERS):
            stage = STAGES[index % len(STAGES)]
            first[user] = await self.make_session(user, stage)

        await asyncio.gather(*(
            main.on_message(message(user, Channel(), first[user]))
            for user in USERS
        ))


class OcrQueueLoadTest(LoadHarness):
    """ภาพ 30 ใบพร้อมกัน (คิว OCR ย่อเวลา: 2 ใบ/0.2s และ 15 ใบ/3s)"""

    def test_images_queue_up_with_one_notice_each(self):
        calls, lock = [], threading.Lock()

        def fake_ocr(data, timeout=None):
            with lock:
                calls.append(time.monotonic())

            time.sleep(0.1)

            return P04["model_answer"]

        class Image:
            filename, content_type, size = "a.png", "image/png", 10

            async def read(self):
                return b"png"

        channels = {user: Channel() for user in USERS}

        async def scenario():
            resilience.configure_event_loop(asyncio.get_running_loop())

            for user in USERS:
                await self.make_session(user, "alg_text")

            await asyncio.gather(*(
                main.on_message(message(user, channels[user], "", [Image()]))
                for user in USERS
            ))

        with patch.object(main, "run_typhoon_ocr", fake_ocr), \
                patch.object(
                    resilience.ocr_limiter, "rules",
                    ((2, 0.2), (15, 3.0))
                ), \
                patch.object(resilience, "WAIT_NOTICE_SECONDS", 1.0):
            asyncio.run(scenario())

        times = sorted(calls)
        self.assertEqual(len(times), 30)

        for limit, window in ((2, 0.2), (15, 3.0)):
            for i in range(len(times) - limit):
                self.assertGreaterEqual(
                    times[i + limit] - times[i], window - 0.03
                )

        notices = [
            channels[u].sent.count(main.OCR_QUEUE_MESSAGE) for u in USERS
        ]
        print(f"\n[คิว OCR] ได้ข้อความรอคิว {sum(notices)} จาก 30 คน")
        self.assertEqual(max(notices), 1)
        self.assertGreaterEqual(sum(notices), 15)

        for user in USERS:
            with self.subTest(user=user):
                self.assertIn(
                    "pending_ocr", main.pending_learning_sessions[user]
                )


class EdgeCaseTest(LoadHarness):

    def failing_client(self):
        return patch.object(
            typhoon_service, "client",
            FakeTyphoon(lambda user: "429_long").client()
        )

    def test_warmup_uses_the_reflection_fallback(self):
        user, channel = 5001, Channel()
        main.pending_learning_sessions[user] = {
            "learning_goal": "LG01", "lg_id": "LG01",
            "phase": "LG01_WARMUP_QP",
            "active_qp": {"phase": "Evaluation", "system_question": "q"},
            "session_id": "w", "qp_responses": [],
        }

        with self.failing_client():
            asyncio.run(main.on_message(
                message(user, channel, "คือลำดับขั้นตอน zz5001zz")
            ))

        self.assertIn(main.REFLECTION_FALLBACK_MESSAGE, channel.text)
        self.assertNotIn(user, main.pending_learning_sessions)

    def test_a_confirmed_photo_keeps_its_debug_explanation(self):
        user, channel = 5002, Channel()
        problem = get_problem("P12")
        algorithm = f"{problem['model_answer']}\nหมายเหตุ zz5002zz"

        async def scenario():
            main.active_problem_context[user] = problem
            ctx = type("Ctx", (), {})()
            ctx.author, ctx.channel = author(user), Channel()
            ctx.send = ctx.channel.send
            await main.start_algorithm_flow(ctx, None)
            session = main.pending_learning_sessions[user]
            session["phase"] = "ALGORITHM_ANSWER"
            session["pending_ocr"] = {"text": algorithm, "seconds": 1.0}
            session["pending_explanation"] = "ตัวนับผิด"
            await main.on_message(message(user, channel, "ถูกต้อง"))

            return session

        with self.failing_client():
            session = asyncio.run(scenario())

        self.assertIn(main.EVALUATION_UNAVAILABLE_PHOTO_MESSAGE, channel.sent)
        self.assertEqual(session["pending_ocr"]["text"], algorithm)
        self.assertEqual(session["pending_explanation"], "ตัวนับผิด")
        self.assertEqual(session.get("attempt_history", []), [])

    def test_a_replaced_image_leaves_the_queue_without_using_a_slot(self):
        user, channel = 5003, Channel()
        read = []

        def fake_ocr(data, timeout=None):
            read.append(data)

            return P04["model_answer"]

        class Image:
            filename, content_type, size = "a.png", "image/png", 10

            def __init__(self, data):
                self.data = data

            async def read(self):
                return self.data

        async def scenario():
            await self.make_session(user, "alg_text")
            await resilience.ocr_limiter.acquire()       # คิวเต็มก่อน
            first = asyncio.create_task(main.on_message(
                message(user, channel, "", [Image(b"old")])
            ))
            await asyncio.sleep(0.1)
            await main.on_message(
                message(user, channel, "", [Image(b"new")])
            )
            await first

        with patch.object(main, "run_typhoon_ocr", fake_ocr), \
                patch.object(resilience.ocr_limiter, "rules", ((1, 0.6),)), \
                patch.object(resilience, "WAIT_NOTICE_SECONDS", 5.0):
            asyncio.run(scenario())

        self.assertEqual(read, [b"new"])
        self.assertIn("pending_ocr", main.pending_learning_sessions[user])


if __name__ == "__main__":
    unittest.main()
