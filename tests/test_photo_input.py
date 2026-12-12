"""
ส่งอัลกอริทึมเป็นภาพถ่าย (OCR) ในขั้นรอรับอัลกอริทึม
OCR ถูก mock ทั้งหมด ไม่มีการเรียก API จริง

    python -m pytest tests/test_photo_input.py
"""

import asyncio
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ.setdefault("TYPHOON_API_KEY", "test")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("DISCORD_TOKEN", "test")

import logger  # noqa: E402
import main  # noqa: E402
import student_response_service as srs  # noqa: E402
from services.problem_service import get_problem  # noqa: E402

P04 = get_problem("P04")


def p04_algorithm(threshold=20):
    return (
        "1. เริ่มต้น\n2. รับค่า pages, price\n3. คำนวณ cost = pages × price\n"
        f"4. ถ้า pages >= {threshold}\n   cost = cost - 10\n"
        "5. แสดงค่า cost\n6. จบ"
    )


def worksheet(algorithm):
    """ผล OCR แบบมีหัวใบงานและข้อความข้ออื่นปน"""
    return (
        "# ใบงาน อัลกอริทึม\nคำสั่ง ให้นักเรียนเขียนอัลกอริทึม\n"
        f"![ตรา](https://example.com/a.png)\n\n{algorithm}\n\n"
        "ข้อ 3 การต้มบะหมี่ ☑ ถูกต้อง\n☐ เป็นไข้ควรพักผ่อน"
    )


class FakeAttachment:
    def __init__(self, filename="work.jpg", data=b"\xff\xd8jpeg-bytes",
                 content_type="image/jpeg", size=None):
        self.filename = filename
        self.content_type = content_type
        self.data = data
        self.size = len(data) if size is None else size
        self.reads = 0

    async def read(self):
        self.reads += 1
        return self.data


class _Base(unittest.TestCase):

    USER_ID = 9961
    MODE = "both"

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        main.pending_learning_sessions.clear()
        self.sent = []
        self.ocr_calls = []
        self.ocr_result = worksheet(p04_algorithm())
        self.evaluations = []
        self.hints = []
        self.eval_result = {
            "success": True, "understanding_level": "PARTIAL",
            "feedback": "f", "strength": "s", "improvement": "i",
            "next_action": "HINT", "response_type": "ALGORITHM_ANSWER",
        }
        test = self

        class Sent:
            async def delete(self):
                pass

        class Channel:
            async def send(self, text=None, **kwargs):
                test.sent.append(text or "")
                return Sent()

        class Author:
            id = test.USER_ID
            bot = False

            def __str__(self):
                return "photo#9961"

        self.channel = Channel()
        self.author = Author()

        def fake_ocr(data, timeout=None):
            self.ocr_calls.append(data)
            value = self.ocr_result

            if isinstance(value, Exception):
                raise value

            return value

        def fake_evaluate(*args, **kwargs):
            self.evaluations.append((args, kwargs))
            return dict(self.eval_result)

        def forbidden(*args, **kwargs):
            raise AssertionError("ห้ามเรียก API จริงในเทสต์")

        self.fake_evaluate = fake_evaluate
        self.patches = [
            patch.dict(os.environ, {
                "DATABASE_PATH": os.path.join(self.tmpdir, "t.db")
            }),
            patch("openai.resources.chat.completions.Completions.create",
                  forbidden),
            patch.object(main, "ALGORITHM_INPUT_MODE", self.MODE),
            patch.object(main, "run_typhoon_ocr", fake_ocr),
            patch.object(main, "evaluate_student_response", fake_evaluate),
            patch.object(main, "is_registered", lambda uid: True),
            patch.object(
                main, "add_hint_usage", lambda **kw: self.hints.append(kw)
            ),
            patch.object(main, "add_metacognitive_response", lambda **kw: None),
            patch.object(main, "ask_ai", lambda prompt: "ฟีดแบ็ก"),
        ]
        for patcher in self.patches:
            patcher.start()

        self.log_id = logger.add_learning_log(
            user_id=self.USER_ID, username="photo", user_question="!alg P04"
        )["session_id"]
        self.session = self._new_session()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        main.pending_learning_sessions.clear()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _new_session(self, phase="ALGORITHM_ANSWER"):
        session = {
            "learning_goal": "LG02", "lg_id": "LG02", "problem_id": "P04",
            "question": "q", "algorithm_question": P04["situation"],
            "expected_output": P04["output"],
            "model_answer": P04["model_answer"],
            "edge_case": P04["edge_case"], "bug_info": None,
            "numeric_condition": main._numeric_condition_for(P04, "P04"),
            "question_id": "Q04", "hint_question_id": "Q07",
            "attempt": 1, "max_attempts": 2, "hint_level": 0,
            "attempt_history": [], "qp_responses": [],
            "active_qp": {
                "question_id": "Q07", "phase": "Monitoring",
                "system_question": "คำถาม",
            },
            "phase": phase, "main_question_count": 1,
            "session_id": self.log_id,
        }
        main.pending_learning_sessions[self.USER_ID] = session

        return session

    def _message(self, content="", attachments=()):
        message = type("M", (), {})()
        message.author = self.author
        message.channel = self.channel
        message.content = content
        message.attachments = list(attachments)

        return message

    def _say(self, content="", attachments=()):
        self.sent.clear()
        asyncio.run(main.on_message(self._message(content, attachments)))

        return "\n".join(self.sent)

    def _photo(self, raw=None, attachment=None):
        if raw is not None:
            self.ocr_result = raw

        return self._say(attachments=[attachment or FakeAttachment()])

    def _log(self):
        return logger.find_learning_log(self.log_id)

    def _inputs(self):
        return self._log().get("algorithm_inputs", [])

    def assertNotCounted(self):
        self.assertEqual(self.evaluations, [])
        self.assertEqual(self.session["attempt"], 1)
        self.assertEqual(self.session["attempt_history"], [])
        self.assertEqual(self.session["phase"], "ALGORITHM_ANSWER")
        self.assertEqual(self._inputs(), [])


# ----------------------------------------------------------------------
# ภาพปกติ -> ยืนยัน -> นับรอบเดียว
# ----------------------------------------------------------------------

class PhotoConfirmTest(_Base):

    def test_photo_shows_the_cleaned_lines_and_waits(self):
        shown = self._photo()

        self.assertIn(
            f"อ่านได้ดังนี้\n```\n{p04_algorithm()}\n```\n"
            "ระบบอาจอ่านผิด อ่านให้ครบทุกบรรทัด โดยเฉพาะตัวเลข\n"
            "ถ้าตรงกับที่เขียน พิมพ์ ถูกต้อง เพื่อส่งตรวจ\n"
            "ถ้าไม่ตรง พิมพ์ฉบับแก้ไขทั้งก้อน หรือส่งภาพใหม่",
            shown,
        )
        for noise in ("ใบงาน", "คำสั่ง", "http", "บะหมี่", "☑", "ไข้"):
            self.assertNotIn(noise, shown)
        self.assertNotCounted()

    def test_confirm_counts_one_round_and_is_evaluated_like_typed_text(self):
        self._photo()
        self._say("ถูกต้อง")

        self.assertEqual(len(self.evaluations), 1)
        photo_args, photo_kwargs = self.evaluations[0]
        self.assertEqual(self.session["attempt"], 2)
        self.assertEqual(len(self.session["attempt_history"]), 1)

        # พิมพ์ข้อความเดียวกันเอง: อาร์กิวเมนต์ที่ส่งเข้าระบบตรวจต้องเหมือนกัน
        self.evaluations.clear()
        self.session = self._new_session()
        self._say(p04_algorithm())
        typed_args, typed_kwargs = self.evaluations[0]

        self.assertEqual(photo_args[:3], typed_args[:3])
        self.assertEqual(photo_args[4:], typed_args[4:])
        self.assertEqual(photo_kwargs, typed_kwargs)

    def test_polite_confirm_words_work_and_a_second_yes_does_not_count(self):
        self._photo()
        self._say("ถูกต้องค่ะ")
        self.session["phase"] = "ALGORITHM_ANSWER"

        shown = self._say("ถูกต้อง")

        self.assertEqual(len(self.evaluations), 1)
        self.assertIn(main.NOT_ALGORITHM_MESSAGE, shown)

    def test_the_input_record_is_saved_without_the_image(self):
        raw = worksheet(p04_algorithm())
        self._photo(raw)
        self._say("ถูกต้อง")

        (record,) = self._inputs()
        self.assertEqual(record["input_mode"], "photo")
        # เก็บเฉพาะส่วนอัลกอริทึม ไม่เก็บหัวใบงานหรือส่วนอื่น
        self.assertNotEqual(raw, p04_algorithm())
        self.assertEqual(record["ocr_raw_text"], p04_algorithm())
        self.assertEqual(record["confirmed_text"], p04_algorithm())
        self.assertIs(record["edited"], False)
        self.assertIsInstance(record["ocr_seconds"], float)
        self.assertIs(record["counted"], True)
        self.assertNotIn("jpeg-bytes", json.dumps(self._log()))
        self.assertEqual(
            self._log()["student_responses"][-1]["answer"], p04_algorithm()
        )

    def test_worksheet_header_and_other_parts_are_never_stored(self):
        raw = (
            "ใบงานรายบุคคล\nรหัส TR07 กลุ่ม D โจทย์ P04 วันที่ 27/9/67\n"
            "ชื่อ สมชาย ใจดี\n\n"
            "2) เขียนอัลกอริทึม\n\n" + p04_algorithm() +
            "\n\n3) อ่านเกณฑ์ในกรอบ อุณหภูมิ 37.5 องศา เพราะ มีไข้"
        )
        self._photo(raw)

        self.assertNotIn("สมชาย", json.dumps(
            self.session["pending_ocr"], ensure_ascii=False
        ))
        self._say("ถูกต้อง")

        stored = json.dumps(self._log(), ensure_ascii=False)

        for other in ("ใบงาน", "TR07", "สมชาย", "27/9/67", "37.5", "มีไข้"):
            with self.subTest(other=other):
                self.assertNotIn(other, stored)

        self.assertEqual(self._inputs()[0]["ocr_raw_text"], p04_algorithm())

    def test_typed_answers_are_recorded_as_text(self):
        self._say(p04_algorithm())

        (record,) = self._inputs()
        self.assertEqual(record["input_mode"], "text")
        self.assertIsNone(record["ocr_raw_text"])
        self.assertIsNone(record["ocr_seconds"])
        self.assertIs(record["edited"], False)
        self.assertEqual(self.ocr_calls, [])

    def test_rule_rejection_after_confirm_is_not_counted(self):
        self.eval_result = {
            "success": True, "understanding_level": "PARTIAL",
            "counts_attempt": False, "feedback": "ขาดขั้นจบ",
            "strength": "", "improvement": "", "next_action": "HINT",
            "response_type": "ALGORITHM_ANSWER",
        }
        self._photo()

        shown = self._say("ถูกต้อง")

        self.assertIn("⚪", shown)
        self.assertEqual(self.session["attempt"], 1)
        self.assertIs(self._inputs()[0]["counted"], False)

    def test_failed_evaluation_keeps_the_result_for_another_yes(self):
        for failure in (
            {"success": False, "message": "LLM ล่ม"}, RuntimeError("boom")
        ):
            with self.subTest(failure=type(failure).__name__):
                self.session = self._new_session()
                self._photo()

                def broken(*args, **kwargs):
                    if isinstance(failure, Exception):
                        raise failure
                    return dict(failure)

                with patch.object(main, "evaluate_student_response", broken):
                    self._say("ถูกต้อง")

                self.assertEqual(self.session["attempt"], 1)
                self.assertIn("pending_ocr", self.session)
                self.evaluations.clear()
                self._say("ถูกต้อง")
                self.assertEqual(len(self.evaluations), 1)


class RealEvaluationPathTest(_Base):
    """ผ่าน evaluate_student_response จริง (mock แค่ LLM): กฎตัวเลขใช้เหมือนข้อความพิมพ์"""

    def submit(self, via_photo, threshold):
        def good(prompt):
            return json.dumps({
                "response_type": "ALGORITHM_ANSWER",
                "understanding_level": "GOOD", "feedback": "ครบ",
                "strength": "ดี", "improvement": "", "progress": "",
                "next_action": "CONTINUE",
            }, ensure_ascii=False)

        self.session = self._new_session()

        with patch.object(
            main, "evaluate_student_response", srs.evaluate_student_response
        ), patch.object(main, "ask_evaluation", good):
            if via_photo:
                self._photo(worksheet(p04_algorithm(threshold)))
                shown = self._say("ถูกต้อง")
            else:
                shown = self._say(p04_algorithm(threshold))

        return shown.split("\n", 1)[1]

    def test_wrong_and_right_thresholds_match_typed_results(self):
        for threshold, icon in ((10, "🟡"), (20, "🟢")):
            with self.subTest(threshold=threshold):
                photo = self.submit(True, threshold)
                typed = self.submit(False, threshold)

                self.assertEqual(photo, typed)
                self.assertIn(icon, photo)


# ----------------------------------------------------------------------
# ผล OCR ที่ใช้ไม่ได้
# ----------------------------------------------------------------------

class RejectedOcrTest(_Base):

    def test_links_only_or_no_start_and_end_are_not_evaluated(self):
        cases = {
            "links": "![รูป](https://x.test/a.png)\n[ดูต่อ](http://x.test)\n"
                     "https://example.com/algorithm",
            "other_topic": "ข้อ 3 การต้มบะหมี่\n1. ต้มน้ำ\n2. ใส่เส้น\n3. ปรุง",
            "worksheet_only": "ใบงาน\nคำสั่ง จงตอบคำถาม\n☐ ก ☑ ข",
            "figure": "<figure>ภาพแสดง\n1. เริ่มต้น\n2. จบ</figure>",
        }

        for label, raw in cases.items():
            with self.subTest(case=label):
                shown = self._photo(raw)

                self.assertIn("ไม่พบอัลกอริทึมในภาพ", shown)
                self.assertIn("หรือพิมพ์ส่ง", shown)
                self.assertNotIn("อ่านได้ดังนี้", shown)
                self.assertNotIn("pending_ocr", self.session)
                self.assertNotCounted()

    def test_empty_ocr_result_is_a_read_failure(self):
        self.assertIn("อ่านภาพไม่ได้", self._photo("   \n "))
        self.assertNotCounted()

    def test_personal_data_discards_everything(self):
        samples = {
            "id13": "เลขประจำตัว 1103700123456",
            "id13_spaced": "1 1037 00123 45 6",
            "phone": "โทร 081-234-5678",
            "phone_spaced": "081 234 5678",
            "account": "บัญชี 123-4-56789-0",
            "email": "ติดต่อ student@example.com",
            "thai_digits": "โทร ๐๘๑๒๓๔๕๖๗๘",
        }

        for label, secret in samples.items():
            with self.subTest(case=label):
                console = io.StringIO()

                with contextlib.redirect_stdout(console):
                    shown = self._photo(f"{secret}\n{p04_algorithm()}")

                self.assertIn("ข้อมูลส่วนบุคคล", shown)
                self.assertNotIn("pages", shown)
                self.assertNotIn(secret, shown + console.getvalue())
                self.assertNotIn("pending_ocr", self.session)
                self.assertNotIn(secret, json.dumps(
                    self._log(), ensure_ascii=False
                ))
                self.assertNotCounted()

    def test_ordinary_algorithm_numbers_are_not_personal_data(self):
        for text in (
            p04_algorithm(), "ค่า 40 60 80 100 120", "total = 0, count = 0",
            "ปี 2569 ราคา 15000 บาท", "ทำซ้ำจนพบ -1",
        ):
            with self.subTest(text=text):
                self.assertFalse(srs.contains_personal_data(text))

    def test_ocr_error_then_typing_still_works(self):
        console = io.StringIO()

        with contextlib.redirect_stdout(console):
            shown = self._photo(RuntimeError("detail-from-api"))

        self.assertIn("อ่านภาพไม่ได้ ให้ถ่ายใหม่ หรือพิมพ์ส่ง", shown)
        self.assertNotIn("detail-from-api", shown + console.getvalue())
        self.assertNotCounted()

        self._say(p04_algorithm())
        self.assertEqual(len(self.evaluations), 1)

    def test_timeout_is_not_counted_and_typing_still_works(self):
        def slow(data, timeout=None):
            time.sleep(0.4)
            return worksheet(p04_algorithm())

        with patch.object(main, "run_typhoon_ocr", slow), \
                patch.object(main, "OCR_TIMEOUT_SECONDS", 0.05):
            shown = self._photo()

        self.assertIn("อ่านภาพไม่ได้", shown)
        self.assertNotIn("pending_ocr", self.session)
        self.assertNotCounted()
        self._say(p04_algorithm())
        self.assertEqual(len(self.evaluations), 1)

    def test_default_timeout_is_30_seconds(self):
        self.assertEqual(srs.OCR_TIMEOUT_SECONDS, 30)


# ----------------------------------------------------------------------
# แก้ไข / ส่งภาพใหม่ / ข้อความอื่นระหว่างรอยืนยัน
# ----------------------------------------------------------------------

class WhileWaitingTest(_Base):

    def test_a_typed_correction_replaces_the_ocr_text(self):
        self._photo(worksheet(p04_algorithm(10)))

        shown = self._say(p04_algorithm(20))

        self.assertEqual(
            shown, main.format_ocr_confirmation(
                p04_algorithm(20), main.OCR_CORRECTION_HEADER
            )
        )
        self.assertNotCounted()
        self._say("ถูกต้อง")
        self.assertEqual(len(self.evaluations), 1)
        self.assertEqual(self.evaluations[0][0][2], p04_algorithm(20))
        (record,) = self._inputs()
        self.assertEqual(record["input_mode"], "photo")
        self.assertIs(record["edited"], True)
        self.assertEqual(record["confirmed_text"], p04_algorithm(20))
        self.assertIn("pages >= 10", record["ocr_raw_text"])
        self.assertNotIn("pending_ocr", self.session)

    def test_retyping_the_same_text_is_not_an_edit(self):
        self._photo()
        self._say(p04_algorithm())
        self._say("ถูกต้อง")

        self.assertIs(self._inputs()[0]["edited"], False)

    def test_fragments_and_no_keep_waiting_without_counting(self):
        self._photo()

        for text in ("ไม่ใช่", "แก้ข้อ 4 เป็น >= 20", "ผิดตรงบรรทัดสาม", "ok"):
            with self.subTest(text=text):
                shown = self._say(text)

                self.assertEqual(shown, main.OCR_NOT_ALGORITHM_MESSAGE)
                self.assertIn("pending_ocr", self.session)
                self.assertNotCounted()

    def test_asking_for_a_hint_keeps_the_pending_result(self):
        self._photo()

        shown = self._say("ไม่รู้")

        self.assertIn("คำใบ้", shown)
        self.assertIn("pending_ocr", self.session)
        self.assertNotCounted()
        self._say("ถูกต้อง")
        self.assertEqual(len(self.evaluations), 1)

    def test_a_new_photo_replaces_the_old_result(self):
        self._photo(worksheet(p04_algorithm(10)))
        self._photo(worksheet(p04_algorithm(20)))

        self._say("ถูกต้อง")

        self.assertEqual(len(self.evaluations), 1)
        self.assertEqual(self.evaluations[0][0][2], p04_algorithm(20))

    def test_an_unreadable_new_photo_discards_the_old_result(self):
        self._photo()
        self._photo(RuntimeError("x"))

        self._say("ถูกต้อง")

        self.assertNotCounted()


class OverlappingMessagesTest(_Base):
    """ข้อความมาถึงระหว่าง OCR ยังอ่านไม่เสร็จ"""

    def run_during_ocr(self, action):
        def ocr(data, timeout=None):
            time.sleep(0.25 if data == b"slow" else 0.01)
            return worksheet(p04_algorithm(10 if data == b"slow" else 20))

        async def scenario():
            first = asyncio.create_task(main.on_message(self._message(
                attachments=[FakeAttachment(data=b"slow")]
            )))
            await asyncio.sleep(0.05)
            await action()
            await first

        with patch.object(main, "run_typhoon_ocr", ocr):
            asyncio.run(scenario())

    def test_the_newest_photo_wins_even_if_the_older_one_finishes_later(self):
        async def second_photo():
            await main.on_message(self._message(
                attachments=[FakeAttachment(data=b"fast")]
            ))

        self.run_during_ocr(second_photo)

        self.assertIn("pages >= 20", self.session["pending_ocr"]["text"])
        self.assertNotIn("pages >= 10", "\n".join(self.sent))

    def test_typing_during_ocr_drops_the_late_result(self):
        async def typed():
            await main.on_message(self._message(p04_algorithm(20)))

        self.run_during_ocr(typed)

        self.assertEqual(len(self.evaluations), 1)
        self.assertNotIn("pending_ocr", self.session)
        self.assertNotIn("อ่านได้ดังนี้", "\n".join(self.sent))

    def test_cancel_during_ocr_shows_nothing(self):
        async def cancel():
            main.pending_learning_sessions.pop(self.USER_ID)

        self.run_during_ocr(cancel)

        self.assertNotIn("อ่านได้ดังนี้", "\n".join(self.sent))


# ----------------------------------------------------------------------
# ขั้นอื่น / ไฟล์แนบ
# ----------------------------------------------------------------------

class OtherPhasesTest(_Base):

    def test_images_with_text_outside_algorithm_answer_are_never_read(self):
        for phase in (
            "PLANNING_QP", "MONITORING_QP", "MONITORING_QP_POST_ALGORITHM",
            "EVALUATION_QP",
        ):
            with self.subTest(phase=phase):
                self.session = self._new_session(phase)
                image = FakeAttachment()

                shown = self._say("คำตอบของฉัน", [image])

                self.assertEqual(self.ocr_calls, [])
                self.assertEqual(image.reads, 0)
                self.assertNotIn("อ่านภาพ", shown)
                self.assertEqual(
                    self.session["qp_responses"][-1]["student_answer"],
                    "คำตอบของฉัน",
                )


class ImageOnlyOutsideAlgorithmTest(_Base):

    PHASES = (
        "PLANNING_QP", "MONITORING_QP", "MONITORING_QP_POST_ALGORITHM",
        "EVALUATION_QP", "LG01_WARMUP_QP",
    )

    def test_image_only_asks_to_type_without_recording_or_advancing(self):
        for phase in self.PHASES:
            for content in ("", "   "):
                with self.subTest(phase=phase, content=content):
                    self.session = self._new_session(phase)
                    before = json.dumps(self.session, sort_keys=True)
                    saved, ai = [], []
                    image = FakeAttachment()

                    with patch.object(
                        main, "add_metacognitive_response",
                        lambda **kw: saved.append(kw)
                    ), patch.object(
                        main, "ask_ai", lambda p: ai.append(p) or "x"
                    ):
                        shown = self._say(content, [image])

                    self.assertEqual(shown, "ขั้นนี้ให้พิมพ์ตอบนะ")
                    self.assertEqual((saved, ai, self.ocr_calls), ([], [], []))
                    self.assertEqual(image.reads, 0)
                    self.assertEqual(
                        json.dumps(self.session, sort_keys=True), before
                    )
                    self.assertEqual(self.hints, [])

    def test_typing_after_that_is_recorded_normally(self):
        self.session = self._new_session("MONITORING_QP_POST_ALGORITHM")
        self.session["pending_final_status"] = None
        self.session["attempt"] = 2
        self._say(attachments=[FakeAttachment()])

        self._say("ตรวจแล้ว")

        self.assertEqual(
            self.session["qp_responses"][-1]["student_answer"], "ตรวจแล้ว"
        )
        self.assertEqual(self.session["phase"], "ALGORITHM_ANSWER")


def long_text_file(text, filename="message.txt", encoding="utf-8", size=None):
    data = text if isinstance(text, bytes) else text.encode(encoding)

    return FakeAttachment(
        filename, data=data, content_type="text/plain; charset=utf-8",
        size=size,
    )


class PlanningImageOnlyTest(_Base):

    def test_planning_stays_put_then_a_typed_answer_moves_on(self):
        self.session = self._new_session("PLANNING_QP")
        saved = []

        with patch.object(
            main, "add_metacognitive_response", lambda **kw: saved.append(kw)
        ):
            shown = self._say(attachments=[FakeAttachment()])

            self.assertEqual(shown, "ขั้นนี้ให้พิมพ์ตอบนะ")
            self.assertEqual(saved, [])
            self.assertEqual(self.session["phase"], "PLANNING_QP")
            self.assertEqual(self.session["qp_responses"], [])

            self._say("ต้องรู้จำนวนหน้า")

        self.assertEqual(
            [r["student_answer"] for r in saved], ["ต้องรู้จำนวนหน้า"]
        )
        self.assertEqual(self.session["phase"], "ALGORITHM_ANSWER")


class LongTextFileTest(_Base):
    """message.txt = ข้อความยาวที่ Discord แปลงเป็นไฟล์ อ่านเป็นข้อความตามปกติ"""

    LONG_ANSWER = "ต้องรู้จำนวนหน้าและราคาต่อหน้า " * 200

    def test_qp_phases_record_the_file_content_as_the_answer(self):
        for phase in (
            "PLANNING_QP", "MONITORING_QP", "MONITORING_QP_POST_ALGORITHM",
            "EVALUATION_QP",
        ):
            with self.subTest(phase=phase):
                self.session = self._new_session(phase)
                saved = []
                file = long_text_file(self.LONG_ANSWER)

                with patch.object(
                    main, "add_metacognitive_response",
                    lambda **kw: saved.append(kw)
                ), patch.object(main, "complete_learning_session",
                                lambda **kw: None):
                    shown = self._say(attachments=[file])

                self.assertNotIn(main.TYPE_YOUR_ANSWER_MESSAGE, shown)
                self.assertEqual(
                    [r["student_answer"] for r in saved],
                    [self.LONG_ANSWER.strip()],
                )
                self.assertEqual(file.reads, 1)
                self.assertEqual(self.ocr_calls, [])

    def test_a_long_algorithm_is_evaluated_like_typed_text(self):
        for mode in ("both", "text"):
            with self.subTest(mode=mode):
                self.session = self._new_session()
                self.evaluations.clear()

                with patch.object(main, "ALGORITHM_INPUT_MODE", mode):
                    self._say(attachments=[long_text_file(
                        p04_algorithm().replace("\n", "\r\n"),
                        encoding="utf-8-sig",
                    )])

                self.assertEqual(len(self.evaluations), 1)
                self.assertEqual(self.evaluations[0][0][2], p04_algorithm())
                self.assertEqual(self.session["attempt"], 2)
                self.assertEqual(
                    self._inputs()[-1]["input_mode"], "text"
                )
                self.assertEqual(self.ocr_calls, [])

    def test_photo_mode_treats_it_as_typed_text(self):
        with patch.object(main, "ALGORITHM_INPUT_MODE", "photo"):
            shown = self._say(attachments=[long_text_file(p04_algorithm())])

        self.assertEqual(shown, main.PHOTO_MODE_REMINDER_MESSAGE)
        self.assertNotCounted()

    def test_it_can_be_the_correction_while_waiting_for_confirmation(self):
        self._photo(worksheet(p04_algorithm(10)))

        self._say(attachments=[long_text_file(p04_algorithm(20))])
        self.assertNotCounted()
        self._say("ถูกต้อง")

        self.assertEqual(self.evaluations[0][0][2], p04_algorithm(20))
        self.assertIs(self._inputs()[0]["edited"], True)
        self.assertEqual(self._inputs()[0]["input_mode"], "photo")

    def test_typed_words_and_the_file_are_joined(self):
        self.session = self._new_session("PLANNING_QP")

        self._say("คำตอบคือ", [long_text_file("ต้องรู้จำนวนหน้า")])

        self.assertEqual(
            self.session["qp_responses"][-1]["student_answer"],
            "คำตอบคือ\nต้องรู้จำนวนหน้า",
        )

    def test_an_image_sent_together_is_not_lost(self):
        # มีข้อความ (จากไฟล์) แล้ว ภาพในขั้น QP ไม่ถูกอ่าน
        self.session = self._new_session("PLANNING_QP")
        image = FakeAttachment()

        self._say(attachments=[image, long_text_file("คำตอบยาว")])

        self.assertEqual(
            self.session["qp_responses"][-1]["student_answer"], "คำตอบยาว"
        )
        self.assertEqual((image.reads, self.ocr_calls), (0, []))

    def test_unreadable_files_are_not_recorded(self):
        cases = {
            "empty": long_text_file("   \n "),
            "not_utf8": long_text_file(b"\xff\xfe\x00\x81\x9c"),
            "too_big": long_text_file(
                "ก", size=main.MAX_LONG_TEXT_BYTES + 1
            ),
        }

        for label, file in cases.items():
            for phase in ("PLANNING_QP", "ALGORITHM_ANSWER"):
                with self.subTest(case=label, phase=phase):
                    self.session = self._new_session(phase)

                    with contextlib.redirect_stdout(io.StringIO()):
                        shown = self._say(attachments=[file])

                    self.assertEqual(shown, main.LONG_TEXT_FAILED_MESSAGE)
                    self.assertEqual(self.session["phase"], phase)
                    self.assertEqual(self.session["qp_responses"], [])
                    self.assertEqual(self.session["attempt"], 1)
                    self.assertEqual(self.evaluations, [])

    def test_other_text_files_are_not_read(self):
        self.session = self._new_session("PLANNING_QP")
        other = long_text_file("คำตอบ", filename="answer.txt")

        shown = self._say(attachments=[other])

        self.assertEqual(shown, main.TYPE_YOUR_ANSWER_MESSAGE)
        self.assertEqual(other.reads, 0)


class InviteMessageTest(unittest.TestCase):

    def messages(self, mode):
        with patch.object(main, "ALGORITHM_INPUT_MODE", mode):
            return (
                main.send_algorithm_message(),
                main.send_algorithm_message(debug=True),
            )

    def test_both_mentions_photo_and_typing(self):
        for text in self.messages("both"):
            self.assertIn("ถ่ายภาพกรอบอัลกอริทึมส่งได้ หรือพิมพ์ส่งก็ได้", text)

    def test_photo_mode_never_invites_typing(self):
        for text in self.messages("photo"):
            self.assertIn("ถ่ายภาพกรอบอัลกอริทึม", text)
            self.assertNotIn("พิมพ์", text)

    def test_text_mode_never_mentions_photos(self):
        for text in self.messages("text"):
            self.assertNotIn("ภาพ", text)

    def test_debug_explanation_instruction_stays_when_typing_is_allowed(self):
        for mode in ("both", "text"):
            self.assertIn('"อธิบาย:"', self.messages(mode)[1])


class SubmissionStageMessageWiringTest(_Base):
    """ข้อความหลังตอบ Planning / Monitoring ใช้ตามโหมดจริง"""

    def after_qp(self, phase, bug_info=None):
        results = {}

        for mode in ("both", "photo", "text"):
            self.session = self._new_session(phase)
            self.session["bug_info"] = bug_info

            with patch.object(main, "ALGORITHM_INPUT_MODE", mode):
                shown = self._say("คำตอบของฉัน")
                expected = main.send_algorithm_message(debug=bool(bug_info))

            results[mode] = (shown, expected)

        return results

    def test_after_planning_and_first_monitoring(self):
        bug = {"problem_id": "P12"}

        for phase, info in (
            ("PLANNING_QP", None), ("MONITORING_QP", None),
            ("MONITORING_QP", bug),
        ):
            for mode, (shown, expected) in self.after_qp(phase, info).items():
                with self.subTest(phase=phase, debug=bool(info), mode=mode):
                    self.assertTrue(shown.endswith(expected), shown)


class AttachmentRulesTest(_Base):

    def test_wrong_type_or_too_big_is_not_downloaded(self):
        for image in (
            FakeAttachment("notes.txt", content_type="text/plain"),
            FakeAttachment("a.gif", content_type="image/gif"),
            FakeAttachment(size=8 * 1024 * 1024 + 1),
        ):
            with self.subTest(name=image.filename, size=image.size):
                shown = self._say(attachments=[image])

                self.assertEqual(shown, main.BAD_IMAGE_MESSAGE)
                self.assertEqual(image.reads, 0)
                self.assertEqual(self.ocr_calls, [])
                self.assertNotCounted()

    def test_exactly_8_mb_and_png_are_accepted(self):
        for image in (
            FakeAttachment(size=8 * 1024 * 1024),
            FakeAttachment("B.PNG", content_type=None),
        ):
            with self.subTest(name=image.filename):
                self.assertIn("อ่านได้ดังนี้", self._photo(attachment=image))

    def test_only_the_first_image_is_read(self):
        text = FakeAttachment("note.txt", content_type="text/plain")
        first = FakeAttachment("1.jpg", data=b"first")
        second = FakeAttachment("2.jpg", data=b"second")

        self._say(attachments=[text, first, second])

        self.assertEqual(self.ocr_calls, [b"first"])
        self.assertEqual((first.reads, second.reads), (1, 0))


# ----------------------------------------------------------------------
# โหมด
# ----------------------------------------------------------------------

class ModeSettingTest(unittest.TestCase):

    def test_values(self):
        for value, expected in (
            ("both", "both"), ("photo", "photo"), ("text", "text"),
            ("PHOTO", "photo"), (' "text" ', "text"), ("", "both"),
        ):
            with self.subTest(value=value):
                self.assertEqual(
                    main.read_algorithm_input_mode(value), expected
                )

        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main.read_algorithm_input_mode("camera"), "both")

    def test_reads_the_environment_with_both_as_default(self):
        with patch.dict(os.environ, {"ALGORITHM_INPUT_MODE": "photo"}):
            self.assertEqual(main.read_algorithm_input_mode(), "photo")

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ALGORITHM_INPUT_MODE", None)
            self.assertEqual(main.read_algorithm_input_mode(), "both")


class BothModeTest(_Base):

    def test_both_accepts_text_and_photo(self):
        self.assertIn("อ่านได้ดังนี้", self._photo())
        self.session = self._new_session()
        self._say(p04_algorithm())
        self.assertEqual(len(self.evaluations), 1)


class TextModeTest(_Base):

    MODE = "text"

    def test_images_are_refused_and_not_downloaded(self):
        image = FakeAttachment()

        shown = self._say(attachments=[image])

        self.assertEqual(shown, main.TEXT_MODE_NO_IMAGE_MESSAGE)
        self.assertEqual(image.reads, 0)
        self.assertEqual(self.ocr_calls, [])
        self.assertNotCounted()

    def test_typing_works(self):
        self._say(p04_algorithm())

        self.assertEqual(len(self.evaluations), 1)


class PhotoModeTest(_Base):

    MODE = "photo"

    def test_a_typed_algorithm_gets_a_reminder(self):
        shown = self._say(p04_algorithm())

        self.assertEqual(shown, main.PHOTO_MODE_REMINDER_MESSAGE)
        self.assertNotCounted()

    def test_yes_and_corrections_work_while_waiting(self):
        for reply in ("ถูกต้อง", p04_algorithm(10)):
            with self.subTest(reply=reply[:10]):
                self.session = self._new_session()
                self.evaluations.clear()
                self._photo()

                self._say(reply)

                if reply != "ถูกต้อง":
                    self.assertEqual(self.evaluations, [])
                    self._say("ถูกต้อง")

                self.assertEqual(len(self.evaluations), 1)

    def test_hints_still_work(self):
        self.assertIn("คำใบ้", self._say("ไม่รู้"))
        self.assertNotCounted()

    def test_problem_messages_do_not_invite_typing(self):
        for raw in (
            RuntimeError("x"), "ไม่มีอัลกอริทึม",
            f"081-234-5678\n{p04_algorithm()}",
        ):
            with self.subTest(raw=str(raw)[:15]):
                shown = self._photo(raw)

                # ข้อความอ่านไม่พบใช้ "ถ่ายเฉพาะกรอบ..." ข้อความอื่นใช้ "ถ่ายใหม่"
                self.assertIn("ถ่าย", shown)
                self.assertNotIn("พิมพ์ส่ง", shown)


# ----------------------------------------------------------------------
# ทำความสะอาดข้อความ
# ----------------------------------------------------------------------

class CleaningTest(unittest.TestCase):

    def test_html_table_is_ordered_by_number_without_empty_rows(self):
        raw = (
            "<table><tr><th>ข้อ</th><th>ขั้นตอน</th></tr>"
            "<tr><td>2</td><td>รับค่า pages</td></tr>"
            "<tr><td>1</td><td>เริ่มต้น</td></tr>"
            "<tr><td>3</td><td>ถ้า pages &gt;= 20 ลด 10</td></tr>"
            "<tr><td>4.</td><td>จบ</td></tr>"
            "<tr><td>5</td><td> </td></tr><tr><td></td><td></td></tr></table>"
        )

        self.assertEqual(
            srs.extract_algorithm_from_ocr(raw),
            "1. เริ่มต้น\n2. รับค่า pages\n3. ถ้า pages >= 20 ลด 10\n4. จบ",
        )

    def test_markdown_table_with_thai_numbers(self):
        raw = (
            "| ลำดับ | ขั้นตอน |\n|---|---|\n| ๒ | แสดงค่า x |\n"
            "| ๑ | เริ่มต้น |\n| ๓ | สิ้นสุด |\n| ๔ |  |"
        )

        self.assertEqual(
            srs.extract_algorithm_from_ocr(raw),
            "1. เริ่มต้น\n2. แสดงค่า x\n3. สิ้นสุด",
        )

    def test_only_the_algorithm_block_starting_at_one_is_kept(self):
        raw = (
            "1. อ่านคำชี้แจง\n2. ตอบในช่องว่าง\n\n" + p04_algorithm()
            + "\nให้นักเรียนตอบข้อต่อไป\nข้อ 3 เป็นไข้ควรทำอย่างไร\n"
            "8. ข้อความหลงมา"
        )

        self.assertEqual(
            srs.extract_algorithm_from_ocr(raw), p04_algorithm()
        )

    # ---- โครงใบงานจริง (ย่อจากผล OCR จริง ไม่มีข้อมูลนักเรียน) ----

    NOODLES = (
        "3) จากอัลกอริทึมต้มบะหมี่ด้านล่างทำให้บะหมี่ไม่สุก ให้ระบุจุดที่ผิด\n"
        "อัลกอริทึมต้มบะหมี่\n<table>"
        + "".join(
            f"<tr><td>{n}.</td><td>{step}</td></tr>" for n, step in enumerate(
                ("เริ่มต้น", "รอ 3 นาที", "ต้มน้ำให้เดือด", "ใส่เส้น", "กิน",
                 "สิ้นสุด"), start=1
            )
        )
        + "</table>\nจุดผิดอยู่ที่บรรทัด 2"
    )
    HEADER = (
        "ใบงานรายบุคคล\n1. ทำข้อ 1-2 บนกระดาษก่อน\n"
        "2. พิมพ์ !alg ในบอท ตอบคำถามวางแผน แล้วส่งอัลกอริทึม\n"
        "3. ใช้บอทให้จบ แล้วทำข้อ 3 ด้วยตัวเอง\n\n"
        "2) เขียนอัลกอริทึมที่แก้แล้ว\n"
        "เขียนใหม่ทั้งอัลกอริทึม ต้องมีเริ่มต้น / แสดงผล / จบ\n\n"
    )

    def sheet(self, rows, footer=None):
        table = "".join(
            f"<tr><td>{n}.</td><td>{text}</td></tr>"
            for n, text in enumerate(rows, start=1)
        )

        return (
            f"{self.HEADER}<table>{table}</table>\n\n"
            f"{self.NOODLES if footer is None else footer}"
        )

    def test_a_blank_answer_never_picks_the_noodle_or_instruction_lists(self):
        for label, raw in (
            ("all_blank", self.sheet([""] * 9)),
            ("first_blank_no_start_or_end",
             self.sheet(["", "รับค่า", "ดำเนินการ", "แสดงผล", ""])),
        ):
            with self.subTest(case=label):
                self.assertIsNone(srs.extract_algorithm_from_ocr(raw))

    def test_a_short_answer_beats_the_longer_noodle_list(self):
        self.assertEqual(
            srs.extract_algorithm_from_ocr(
                self.sheet(["เริ่มต้น", "แสดงค่า x", "จบ", "", ""])
            ),
            "1. เริ่มต้น\n2. แสดงค่า x\n3. จบ",
        )

    def test_blank_rows_in_the_middle_do_not_cut_off_the_end(self):
        raw = self.sheet(
            ["เริ่มต้น", "กำหนด total=0", "รับค่า amount", "", "", "สิ้นสุด"]
        )

        self.assertEqual(
            srs.extract_algorithm_from_ocr(raw),
            "1. เริ่มต้น\n2. กำหนด total=0\n3. รับค่า amount\n6. สิ้นสุด",
        )

    def test_the_fever_question_and_tick_boxes_are_dropped(self):
        fever = (
            "อุณหภูมิร่างกายตั้งแต่ 37.5 องศาขึ้นไป ถือว่า \"มีไข้\"\n"
            "<table><tr><td>อุณหภูมิ 36.8 องศา</td><td>☑ ไม่มีไข้</td>"
            "<td>เพราะ ต่ำกว่า</td></tr></table>"
        )

        self.assertEqual(
            srs.extract_algorithm_from_ocr(
                self.sheet(["เริ่มต้น", "จบ"], footer=fever)
            ),
            "1. เริ่มต้น\n2. จบ",
        )

    def test_bare_numbers_without_text_are_not_shown(self):
        raw = "1. เริ่มต้น\n2. แสดง x\n3. จบ\n4.\n5.\n6.\n"

        self.assertEqual(
            srs.extract_algorithm_from_ocr(raw),
            "1. เริ่มต้น\n2. แสดง x\n3. จบ",
        )

    def test_unnumbered_algorithm_from_start_to_end(self):
        raw = (
            "ชื่อ ........\nเริ่มต้น\nรับค่า n\nคำนวณ a = n × 2\nแสดง a\nจบ\n"
            "ข้อ 3 การต้มบะหมี่"
        )

        self.assertEqual(
            srs.extract_algorithm_from_ocr(raw),
            "เริ่มต้น\nรับค่า n\nคำนวณ a = n × 2\nแสดง a\nจบ",
        )

    def test_one_of_start_or_end_is_enough(self):
        for raw in (
            "1. เริ่มต้น\n2. รับค่า n\n3. แสดง n",
            "1. รับค่า n\n2. แสดง n\n3. จบ",
        ):
            with self.subTest(raw=raw[:12]):
                self.assertEqual(srs.extract_algorithm_from_ocr(raw), raw)

    def test_links_images_and_urls_are_removed(self):
        raw = (
            "1. เริ่มต้น ![x](a.png)\n2. แสดง [ลิงก์](http://a.test) ค่า\n"
            "3. จบ https://a.test/path"
        )

        self.assertEqual(
            srs.extract_algorithm_from_ocr(raw),
            "1. เริ่มต้น\n2. แสดง  ค่า\n3. จบ",
        )

    def test_latex_operators_and_code_fences(self):
        raw = (
            "```\n1. เริ่มต้น\n2. คำนวณ c = a $\\times$ b\n"
            "3. ถ้า c \\(\\geq\\) 5\n4. จบ\n```"
        )

        self.assertEqual(
            srs.extract_algorithm_from_ocr(raw),
            "1. เริ่มต้น\n2. คำนวณ c = a × b\n3. ถ้า c ≥ 5\n4. จบ",
        )


# ----------------------------------------------------------------------
# ตัวเรียก OCR (ไม่มีการเรียกเครือข่าย)
# ----------------------------------------------------------------------

class OcrCallTest(unittest.TestCase):

    def setUp(self):
        try:
            from typhoon_ocr import ocr_utils
        except ImportError:
            self.skipTest("ไม่ได้ติดตั้ง typhoon_ocr")

        from PIL import Image

        self.ocr_utils = ocr_utils
        buffer = io.BytesIO()
        Image.new("RGB", (640, 480), "white").save(buffer, format="PNG")
        self.png = buffer.getvalue()

    def call(self, data):
        captured = {}

        class FakeClient:
            def __init__(self, **kwargs):
                captured["client"] = kwargs
                completions = type("C", (), {})()
                completions.create = self.create
                self.chat = type("Chat", (), {"completions": completions})()

            def create(self, **kwargs):
                captured["request"] = kwargs
                message = type("Msg", (), {"content": "ผลอ่าน"})()
                choice = type("Ch", (), {"message": message})()
                return type("R", (), {"choices": [choice]})()

        def no_disk(*args, **kwargs):
            raise AssertionError("ห้ามเขียนภาพลงดิสก์")

        with patch("openai.OpenAI", FakeClient), \
                patch("tempfile.NamedTemporaryFile", no_disk), \
                patch("tempfile.mkstemp", no_disk):
            captured["text"] = srs.run_typhoon_ocr(data)

        return captured

    def test_in_memory_request_matches_the_package(self):
        captured = self.call(self.png)

        self.assertEqual(captured["text"], "ผลอ่าน")
        self.assertEqual(captured["client"]["timeout"], 30)
        self.assertEqual(captured["client"]["max_retries"], 0)
        request = captured["request"]
        self.assertEqual(request["model"], "typhoon-ocr")
        self.assertEqual(request["max_tokens"], 16384)
        self.assertEqual(request["extra_body"], {
            "repetition_penalty": 1.1, "temperature": 0.1, "top_p": 0.6,
        })

        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "a.png")

            with open(path, "wb") as file:
                file.write(self.png)

            expected = self.ocr_utils.prepare_ocr_messages(
                path, task_type="v1.5", target_image_dim=1800,
                figure_language="Thai",
            )

        self.assertEqual(request["messages"], expected)

    def test_other_formats_are_refused_before_any_request(self):
        from PIL import Image

        buffer = io.BytesIO()
        Image.new("RGB", (10, 10)).save(buffer, format="GIF")

        with self.assertRaises(ValueError):
            self.call(buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
