from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import Field
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from .config import TACTICS_DIR, Settings
from .kv_store import StateKV, create_kv
from .writer import GeneratedPost


class TacticPost(GeneratedPost):
    caption: str = Field(
        description=(
            "Bài phân tích chiến thuật chuyên sâu, súc tích và trình bày rõ ràng cho Facebook (350-550 từ). "
            "Chia bố cục mạch lạc bằng tiêu đề mục ngắn, gạch đầu dòng (•) và xuống dòng kép; "
            "giàu dẫn chứng từ ghi chú gốc, kết bằng 1 câu hỏi mở và 3 hashtag."
        )
    )

TACTICS_QUEUE_DIR = TACTICS_DIR
TACTICS_DONE_DIR = TACTICS_QUEUE_DIR / "done"
TACTICS_KV_KEY = "daily_sports:tactics_queue"


def _slugify(text: str, max_len: int = 28) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower()).strip("-")
    return cleaned[:max_len] or "note"


def _resolve_kv(explicit_dir: Path | None, kv: StateKV | None) -> StateKV:
    if kv is not None:
        return kv
    if explicit_dir is not None:
        return StateKV()
    return create_kv()


def _load_kv_queue(store: StateKV) -> dict[str, Any]:
    data = store.get_json(TACTICS_KV_KEY) or {}
    data.setdefault("queued", [])
    data.setdefault("done", [])
    return data


def enqueue_tactic_note(
    text: str,
    *,
    title_hint: str = "",
    queue_dir: Path | None = None,
    kv: StateKV | None = None,
) -> Path:
    target_dir = queue_dir or TACTICS_QUEUE_DIR
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    first_line = title_hint or (text.strip().splitlines()[0] if text.strip() else "tactic")
    slug = _slugify(first_line)
    filename = f"{stamp}_{slug}.md"
    normalized_text = text.strip() + "\n"

    store = _resolve_kv(queue_dir, kv)
    if store.enabled:
        data = _load_kv_queue(store)
        existing_names = {item.get("name") for item in data["queued"]}
        counter = 1
        while filename in existing_names:
            filename = f"{stamp}_{slug[:24]}_{counter}.md"
            counter += 1
        data["queued"].append(
            {
                "name": filename,
                "content": normalized_text,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        store.set_json(TACTICS_KV_KEY, data)
        return target_dir / filename

    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / filename
    path.write_text(normalized_text, encoding="utf-8")
    return path


def list_queued_notes(queue_dir: Path | None = None, kv: StateKV | None = None) -> list[Path]:
    target_dir = queue_dir or TACTICS_QUEUE_DIR
    store = _resolve_kv(queue_dir, kv)
    if store.enabled:
        data = _load_kv_queue(store)
        names = [item["name"] for item in data["queued"] if item.get("name")]
        return [target_dir / name for name in sorted(names)]

    if not target_dir.exists():
        return []
    files = [
        p
        for p in target_dir.iterdir()
        if p.is_file() and p.suffix.lower() in {".md", ".txt"} and not p.name.startswith(".")
    ]
    files.sort(key=lambda p: p.name)
    return files


def read_tactic_note(
    note_ref: Path | str,
    *,
    queue_dir: Path | None = None,
    kv: StateKV | None = None,
) -> str | None:
    note_path = Path(note_ref)
    name = note_path.name
    store = _resolve_kv(queue_dir, kv)
    if store.enabled:
        data = _load_kv_queue(store)
        for item in data["queued"]:
            if item.get("name") == name:
                return str(item.get("content", ""))

    if note_path.exists():
        return note_path.read_text(encoding="utf-8")
    alt_path = (queue_dir or TACTICS_QUEUE_DIR) / name
    if alt_path.exists():
        return alt_path.read_text(encoding="utf-8")
    return None


def mark_note_done(
    note_path: Path | str,
    *,
    done_dir: Path | None = None,
    kv: StateKV | None = None,
) -> Path:
    path = Path(note_path)
    name = path.name
    store = kv if kv is not None else (StateKV() if (done_dir is not None or path.exists()) else create_kv())
    if store.enabled:
        data = _load_kv_queue(store)
        data["queued"] = [item for item in data["queued"] if item.get("name") != name]
        data["done"].append({"name": name, "done_at": datetime.now(timezone.utc).isoformat()})
        data["done"] = data["done"][-100:]
        store.set_json(TACTICS_KV_KEY, data)
        return (done_dir or TACTICS_DONE_DIR) / name

    target_done = done_dir or (path.parent / "done")
    target_done.mkdir(parents=True, exist_ok=True)
    dest = target_done / name
    if path.exists():
        shutil.move(str(path), str(dest))
    return dest


def write_tactic_post(note_text: str, *, settings: Settings) -> GeneratedPost:
    """Transforms a raw NotebookLM / football book tactical note into a sharp Facebook editorial post."""
    if not settings.gemini_api_key:
        raise ValueError("Thiếu GEMINI_API_KEY trong .env.")

    prompt = f"""Bạn là biên tập viên trưởng của Fanpage "{settings.page_name}".
Dưới đây là ghi chú phân tích chiến thuật bóng đá mà chủ Page trích xuất từ sách kinh điển qua NotebookLM.
Hãy chuyển hóa ghi chú này thành 1 bài phân tích Facebook chuyên mục "ĐỌC VỊ CHIẾN THUẬT" có chiều sâu, giàu giá trị chuyên môn, súc tích (KHÔNG viết quá ngắn hời hợt, cũng KHÔNG lan man sáo rỗng) để người đọc thấy xứng đáng bấm Lưu (Save) & Chia sẻ.

Quy tắc bắt buộc:
- Độ dài chuẩn: 350–550 từ (đủ ý, phân tích rõ bản chất & dẫn chứng, tránh tóm tắt cụt lủn).
- Bám sát 100% kiến thức, tên sách/tác giả/HLV/cầu thủ/con số thống kê/thuật ngữ trong ghi chú gốc — KHÔNG bịa thêm dữ kiện sai lệch.
- Giải thích thuật ngữ chiến thuật sắc gọn, đời thường, dễ hình dung với fan xem Ngoại hạng Anh / C1.
- BẮT BUỘC đặt category_tag = "ĐỌC VỊ CHIẾN THUẬT" và tone_used = "70_sharp".
- Chọn card_style phù hợp nhất ('editorial', 'quote' nếu có câu trích dẫn đắt giá từ sách/HLV, hoặc 'stat' nếu có con số nổi bật).
- Trình bày RÕ RÀNG, thoáng mắt trên điện thoại bằng xuống dòng kép giữa các đoạn, tiêu đề mục ngắn gọn và gạch đầu dòng (•) khi phân tách ý:
  1. Mở bài (Hook — 2 đến 3 câu): Đánh thẳng vào nghịch lý, ngộ nhận phổ biến hoặc phát hiện đắt giá nhất trong ghi chú.
  2. Mục 1 — Bản chất / Cơ chế cốt lõi (có tiêu đề mục ngắn, ví dụ 📌 BẢN CHẤT VẤN ĐỀ hoặc tiêu đề riêng sát chủ đề): Phân tích rõ "tại sao" và "vận hành thế nào", không nói chung chung.
  3. Mục 2 — Dẫn chứng thực chiến / Các điểm then chốt (có tiêu đề mục ngắn, dùng 2–4 gạch đầu dòng • gọn sắc): Đưa ví dụ cụ thể, số liệu, tên sách/HLV/cầu thủ từ ghi chú gốc để bài có sức nặng.
  4. Mục 3 — Đúc kết cho bóng đá hiện đại (2–3 câu): Góc nhìn ứng dụng thực tế khi xem Ngoại hạng Anh / C1.
  5. Kết bài: 1 câu hỏi mở kích thích anh em fan bóng đá tranh luận chuyên môn + 3 hashtag (#DocViChienThuat #ChienThuatBongDa #DocViBongDa).
- KHÔNG dùng markdown ** hay ### (vì Facebook không render markdown); dùng IN HOA ngắn gọn hoặc emoji tiết chế (📌, ⚽, 🔎, 👉) để phân tách mục.
- KHÔNG chèn đường link nào vào caption.

Ghi chú từ NotebookLM:
{note_text[:10000]}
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
                response_schema=TacticPost,
                temperature=0.65,
            ),
        )

    resp = _call()
    data = json.loads((resp.text or "").strip())
    data["category_tag"] = "ĐỌC VỊ CHIẾN THUẬT"
    data["tone_used"] = "70_sharp"
    return GeneratedPost(**data)
