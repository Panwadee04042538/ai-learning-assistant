import pytest


@pytest.fixture(autouse=True)
def isolated_sqlite_db(tmp_path, monkeypatch):
    """ทุกเทสต์ใช้ฐานข้อมูล SQLite ชั่วคราวของตัวเอง ไม่แตะข้อมูลจริง"""

    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "test.db"))

    from storage import db

    # ไฟล์ค้างของเทสต้องไม่ลง logs/ จริง
    monkeypatch.setattr(db, "UNWRITTEN_DIR", str(tmp_path / "logs"))

    from storage import backup

    # ไฟล์สำรองของเทสต้องไม่ลง backups/ จริง
    monkeypatch.setattr(backup, "BACKUP_DIR", str(tmp_path / "backups"))

    yield

    db.shutdown(timeout=10)         # ปิด connection ที่ค้างกับฐานข้อมูลของเทสนี้


@pytest.fixture(autouse=True)
def isolated_eval_log(tmp_path, monkeypatch):
    """ไม่ให้เทสต์เขียน logs/typhoon_eval.jsonl ของการเทสจริง"""

    import student_response_service

    monkeypatch.setattr(
        student_response_service, "DEBUG_EVAL_LOG_PATH",
        str(tmp_path / "logs" / "typhoon_eval.jsonl")
    )


@pytest.fixture(autouse=True)
def isolated_call_log(tmp_path, monkeypatch):
    """ไม่ให้เทสต์เขียน logs/typhoon_calls.jsonl ของการใช้งานจริง"""

    import typhoon_call_log

    monkeypatch.setattr(
        typhoon_call_log, "CALL_LOG_PATH",
        str(tmp_path / "logs" / "typhoon_calls.jsonl")
    )


@pytest.fixture(autouse=True)
def ai_functions_are_restored_after_each_test():
    """เทสที่ทิ้งฟังก์ชัน AI ตัวปลอมไว้ใน main ต้องล้มทันที ไม่ลามไปเทสถัดไป"""

    import sys

    names = (
        "ask_ai", "ask_evaluation", "ask_evaluation_deterministic",
        "run_typhoon_ocr", "evaluate_student_response",
    )
    main = sys.modules.get("main")
    before = {name: getattr(main, name) for name in names} if main else {}

    yield

    leaked = [
        name for name, value in before.items()
        if getattr(main, name) is not value
    ]

    for name in leaked:
        setattr(main, name, before[name])

    assert not leaked, f"เทสนี้ไม่คืนค่า main.{', main.'.join(leaked)}"


@pytest.fixture(autouse=True)
def no_rate_limit_between_tests(monkeypatch):
    """คิวจำกัดอัตราจำประวัติข้ามเทส จึงปิดไว้ (เทสของคิวตั้งกฎเอง)"""

    import typhoon_resilience

    for limiter in (
        typhoon_resilience.chat_limiter, typhoon_resilience.ocr_limiter
    ):
        monkeypatch.setattr(limiter, "rules", ())
        limiter.reset()


@pytest.fixture(autouse=True)
def default_algorithm_input_mode(monkeypatch):
    """ผลเทสต์ไม่ขึ้นกับ ALGORITHM_INPUT_MODE ใน .env (เทสต์โหมดอื่น patch เอง)"""

    import os
    import sys

    os.environ.setdefault("TYPHOON_API_KEY", "test")
    main = sys.modules.get("main")

    if main is not None:
        monkeypatch.setattr(main, "ALGORITHM_INPUT_MODE", "both")
