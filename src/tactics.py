from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from .config import BASE_DIR, Settings
from .writer import GeneratedPost

TACTICS_QUEUE_DIR = BASE_DIR / "tactics_queue"
TACTICS_DONE_DIR = TACTICS_QUEUE_DIR / "done"


def _slugify(text: str, max_len: int = 36) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower()).strip("-")
    return cleaned[:max_len] or "note"


def enqueue_tactic_note(text: str, *, title_hint: str = "", queue_dir: Path | None = None) -> Path:
    target_dir = queue_dir or TACTICS_QUEUE_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    first_line = title_hint or (text.strip().splitlines()[0] if text.strip() else "tactic")
    filename = f"{stamp}_{_slugify(first_line)}.md"
    path = target_dir / filename
    path.write_text(text.strip() + "\n", encoding="utf-8")
    return path


def list_queued_notes(queue_dir: Path | None = None) -> list[Path]:
    target_dir = queue_dir or TACTICS_QUEUE_DIR
    if not target_dir.exists():
        return []
    files = [
        p
        for p in target_dir.iterdir()
        if p.is_file() and p.suffix.lower() in {".md", ".txt"} and not p.name.startswith(".")
    ]
    files.sort(key=lambda p: p.name)
    return files


def mark_note_done(note_path: Path, *, done_dir: Path | None = None) -> Path:
    target_done = done_dir or (note_path.parent / "done")
    target_done.mkdir(parents=True, exist_ok=True)
    dest = target_done / note_path.name
    shutil.move(str(note_path), str(dest))
    return dest


def write_tactic_post(note_text: str, *, settings: Settings) -> GeneratedPost:
    """Transforms a raw NotebookLM / football book tactical note into a sharp Facebook editorial post."""
    if not settings.gemini_api_key:
        raise ValueError("Thiếu GEMINI_API_KEY trong .env.")

    prompt = f"""Bạn là biên tập viên trưởng của Fanpage "{settings.page_name}".
Dưới đây là ghi chú phân tích chiến thuật bóng đá mà chủ Page trích xuất từ sách kinh điển qua NotebookLM.
Hãy chuyển hóa ghi chú này thành 1 bài đăng Facebook chuyên mục "ĐỌC VỊ CHIẾN THUẬT" thật sâu sắc, dễ hiểu, sắc bén và khiến người đọc muốn bấm Lưu (Save) & Chia sẻ:

Quy tắc bắt buộc:
- Bám sát 100% kiến thức, tên sách/HLV/thuật ngữ chiến thuật trong ghi chú gốc — KHÔNG bịa thêm kiến thức sai lệch.
- Giải thích khái niệm chiến thuật gọn gàng, đời thường, dễ hình dung với fan xem Ngoại hạng Anh / C1.
- BẮT BUỘC đặt category_tag = "ĐỌC VỊ CHIẾN THUẬT" và tone_used = "70_sharp".
- Chọn card_style phù hợp nhất ('editorial', 'quote' nếu có câu trích dẫn đắt giá từ sách/HLV, hoặc 'stat' nếu có con số nổi bật).
- Chia 4 đoạn rõ ràng bằng xuống dòng kép (\\n\\n):
  + Đoạn 1: Câu mở đầu (hook) đánh thẳng vào nghịch lý hoặc góc nhìn chiến thuật thú vị.
  + Đoạn 2 & 3: Phân tích cốt lõi từ sách (ngắn gọn, súc tích, mỗi đoạn 2-4 câu).
  + Đoạn 4: 1 câu hỏi mở để anh em fan bóng đá bàn luận + 3 hashtag (#DocViChienThuat #ChienThuatBongDa #DocViBongDa).
- KHÔNG chèn đường link nào vào caption.

Ghi chú từ NotebookLM:
{note_text[:5000]}
"""

    client = genai.Client(api_key=settings.gemini_api_key)

    @retry(
        retry=retry_if_exception_type(genai_errors.ServerError),
        stop=stop_after_attempt(4),
        wait=wait_exponential(multiplier=2, min=2, max=12),
        reraise=True,
    )
    def _call():
        return client.models.generate_content(
            model=settings.gemini_model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=GeneratedPost,
                temperature=0.65,
            ),
        )

    resp = _call()
    data = json.loads((resp.text or "").strip())
    data["category_tag"] = "ĐỌC VỊ CHIẾN THUẬT"
    data["tone_used"] = "70_sharp"
    return GeneratedPost(**data)
