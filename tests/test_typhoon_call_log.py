"""
log ของ HTTP request ที่ยิงจริงไป Typhoon (ใช้ SDK จริงกับ transport จำลอง
ไม่ต่อเครือข่าย)

    python -m pytest tests/test_typhoon_call_log.py
"""

import json
import os
import sys
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ.setdefault("TYPHOON_API_KEY", "test")

import httpx2  # noqa: E402
from openai import OpenAI  # noqa: E402

import typhoon_call_log  # noqa: E402
import typhoon_service  # noqa: E402

SECRET_PROMPT = "ข้อความของผู้เรียน-ห้ามบันทึก"
SECRET_REPLY = "ข้อความตอบกลับ-ห้ามบันทึก"
FIELDS = {
    "start", "duration_ms", "kind", "call_id", "attempt", "status",
    "http_status", "retry_after",
}


def ok_response(request):
    return httpx2.Response(200, json={
        "id": "x", "object": "chat.completion", "created": 0, "model": "m",
        "choices": [{
            "index": 0, "finish_reason": "stop",
            "message": {"role": "assistant", "content": SECRET_REPLY},
        }],
    })


def rate_limited(request):
    return httpx2.Response(
        429, headers={"retry-after-ms": "10"},
        json={"error": {"message": SECRET_PROMPT}},
    )


def read_timeout(request):
    raise httpx2.ReadTimeout(SECRET_PROMPT, request=request)


class CallLogTest(unittest.TestCase):

    def client(self, *steps):
        queue = list(steps)

        return typhoon_call_log.instrument(OpenAI(
            api_key="test", base_url="http://typhoon.invalid/v1",
            http_client=httpx2.Client(transport=httpx2.MockTransport(
                lambda request: queue.pop(0)(request)
            )),
        ))

    def entries(self):
        with open(typhoon_call_log.CALL_LOG_PATH, encoding="utf-8") as file:
            return [json.loads(line) for line in file]

    def raw_log(self):
        with open(typhoon_call_log.CALL_LOG_PATH, encoding="utf-8") as file:
            return file.read()

    def ask(self, client, func=None):
        with patch.object(typhoon_service, "client", client), \
                patch("time.sleep", lambda seconds: None):
            return (func or typhoon_service.ask_ai)(SECRET_PROMPT)

    def test_every_sdk_retry_is_one_line(self):
        reply = self.ask(self.client(rate_limited, read_timeout, ok_response))
        rows = self.entries()

        self.assertEqual(reply, SECRET_REPLY)
        self.assertEqual([r["attempt"] for r in rows], [1, 2, 3])
        self.assertEqual(
            [r["status"] for r in rows], ["http_error", "timeout", "ok"]
        )
        self.assertEqual([r["http_status"] for r in rows], [429, None, 200])
        self.assertEqual(rows[0]["retry_after"], 0.01)
        self.assertEqual(len({r["call_id"] for r in rows}), 1)
        self.assertEqual({r["kind"] for r in rows}, {"ask_ai"})

        for row in rows:
            self.assertTrue(FIELDS <= set(row))
            self.assertGreaterEqual(row["duration_ms"], 0)

    def test_no_text_is_stored(self):
        self.ask(self.client(rate_limited, read_timeout, ok_response))

        self.assertNotIn("ห้ามบันทึก", self.raw_log())

    def test_errors_still_reach_the_caller_as_before(self):
        with self.assertRaises(typhoon_service.TyphoonQuotaError):
            self.ask(self.client(rate_limited, rate_limited, rate_limited))

        self.assertEqual(len(self.entries()), 3)

    def test_calls_get_different_ids_and_their_own_kind(self):
        self.ask(self.client(ok_response), typhoon_service.ask_evaluation)

        with typhoon_call_log.call_kind("qp_planning_qp"):
            self.ask(self.client(ok_response))

        rows = self.entries()

        self.assertEqual(
            [r["kind"] for r in rows],
            ["algorithm_evaluation", "qp_planning_qp"],
        )
        self.assertNotEqual(rows[0]["call_id"], rows[1]["call_id"])

    def test_a_broken_log_does_not_break_the_call(self):
        with patch.object(typhoon_call_log, "CALL_LOG_PATH", ROOT):
            self.assertEqual(
                self.ask(self.client(ok_response)), SECRET_REPLY
            )

    def test_the_real_client_is_instrumented_with_limits(self):
        client = typhoon_service.client

        self.assertEqual(client._send_request.__name__, "logged_send")
        self.assertEqual(client.max_retries, 0)
        self.assertEqual(client.timeout.read, 30)
        self.assertEqual(client.timeout.connect, 5)

    def test_each_request_gets_the_timeout_of_its_kind(self):
        seen = []

        def record(request):
            seen.append(request.extensions["timeout"])

            return ok_response(request)

        for func in (typhoon_service.ask_ai, typhoon_service.ask_evaluation):
            self.ask(self.client(record), func)

        self.assertEqual([t["read"] for t in seen], [20, 30])
        self.assertEqual([t["connect"] for t in seen], [5, 5])


if __name__ == "__main__":
    unittest.main()
