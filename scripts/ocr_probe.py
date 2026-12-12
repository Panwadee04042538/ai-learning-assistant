"""
ทดลองอ่านข้อความจากภาพด้วย Typhoon OCR (ใช้ทดลองเท่านั้น ไม่เกี่ยวกับบอต)

    python scripts/ocr_probe.py img1.jpg img2.png

ใช้คีย์ TYPHOON_API_KEY จาก .env ของโปรเจกต์ ผลลัพธ์พิมพ์ออกหน้าจอและบันทึกลง
scripts/ocr_probe_output.txt (เขียนทับทุกครั้งที่รัน)
ต้องติดตั้งแพ็กเกจ typhoon-ocr ใน Python ตัวที่ใช้รัน

หมายเหตุ: ภาพถูกส่งไปประมวลผลที่ API ภายนอกของ Typhoon
"""

import os
import sys
import time
import traceback

from dotenv import load_dotenv

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SCRIPT_DIR)
OUTPUT_PATH = os.path.join(SCRIPT_DIR, "ocr_probe_output.txt")

MODEL = "typhoon-ocr"
TASK_TYPE = "v1.5"
FIGURE_LANGUAGE = "Thai"
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png")

# คำแนะนำเมื่อ API ไม่รับรุ่น/task_type นี้ (สคริปต์ไม่ลองเองและไม่รันซ้ำ)
ALTERNATIVES_HINT = (
    "API อาจไม่รับ model/task_type นี้ ตัวเลือกที่ลองแทนได้ "
    "(แก้ค่า MODEL / TASK_TYPE ต้นไฟล์แล้วรันใหม่เอง):\n"
    '  - MODEL = "typhoon-ocr-preview", TASK_TYPE = "default"\n'
    '  - MODEL = "typhoon-ocr-preview", TASK_TYPE = "structure"\n'
    "  (แพ็กเกจ typhoon_ocr กำหนดว่ารุ่น preview ใช้ได้เฉพาะ default/structure "
    "ส่วนชื่อรุ่นที่ API เปิดให้ใช้ตอนนี้ให้ตรวจจากเอกสาร Typhoon)"
)


def looks_like_model_error(error):
    """error จาก API ที่น่าจะเกี่ยวกับรุ่น/รูปแบบคำขอ (ไม่ใช่คีย์ เครือข่าย หรือไฟล์)"""
    status = getattr(error, "status_code", None)

    if status == 404:
        return True

    return status in (400, 422) and "model" in str(error).lower()


def main(paths):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    if not paths:
        print("วิธีใช้: python scripts/ocr_probe.py img1.jpg [img2.png ...]")
        return 1

    # ต้องโหลด .env ก่อน import typhoon_ocr (แพ็กเกจอ่าน TYPHOON_BASE_URL ตอน import)
    load_dotenv(os.path.join(PROJECT_ROOT, ".env"))
    api_key = os.getenv("TYPHOON_API_KEY")

    if not api_key:
        print("ไม่พบ TYPHOON_API_KEY ในไฟล์ .env")
        return 1

    os.environ["TYPHOON_OCR_API_KEY"] = api_key

    try:
        from typhoon_ocr import ocr_document
    except ImportError:
        print(traceback.format_exc())
        print(
            f"import typhoon_ocr ไม่ได้ใน Python ตัวนี้: {sys.executable}\n"
            "ตรวจว่าติดตั้ง typhoon-ocr ไว้ใน Python ตัวเดียวกับที่ใช้รัน"
        )
        return 1

    failed = 0

    with open(OUTPUT_PATH, "w", encoding="utf-8") as output:

        def emit(text=""):
            # กันคีย์หลุดไปกับข้อความ error
            text = str(text).replace(api_key, "***")
            print(text)
            output.write(text + "\n")
            output.flush()

        emit(
            f"model={MODEL} task_type={TASK_TYPE} "
            f"figure_language={FIGURE_LANGUAGE}"
        )

        for path in paths:
            emit("=" * 60)
            emit(f"ไฟล์: {path}")
            started = time.perf_counter()

            try:
                if not os.path.isfile(path):
                    raise FileNotFoundError(f"ไม่พบไฟล์: {path}")

                if not path.lower().endswith(IMAGE_EXTENSIONS):
                    raise ValueError("รองรับเฉพาะ jpg/jpeg/png")

                text = ocr_document(
                    path,
                    model=MODEL,
                    figure_language=FIGURE_LANGUAGE,
                    task_type=TASK_TYPE,
                )
                emit("-" * 60)
                emit(text)
                emit("-" * 60)
            except Exception as error:
                failed += 1
                emit("ERROR:")
                emit(traceback.format_exc().rstrip())

                if looks_like_model_error(error):
                    emit(ALTERNATIVES_HINT)

            emit(f"เวลาที่ใช้: {time.perf_counter() - started:.2f} วินาที")

        emit("=" * 60)
        emit(f"ทั้งหมด {len(paths)} ไฟล์ error {failed} ไฟล์")

    print(f"บันทึกผลไว้ที่ {OUTPUT_PATH}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
