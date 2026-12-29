from __future__ import annotations

import asyncio
import json
from urllib.parse import quote_plus

import feedparser
import httpx
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, Field
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from .config import Settings
from .fetcher import NewsItem, _clean_html, fetch_fresh_football_news
from .state import PostState

VN_FOOTBALL_FEEDS = [
    ("VnExpress Thể thao", "https://vnexpress.net/rss/the-thao.rss"),
    ("Thanh Niên Thể thao", "https://thanhnien.vn/rss/the-thao.rss"),
]


class CommentDraft(BaseModel):
    topic: str = Field(description="Chủ đề nóng đang được các Page bóng đá lớn đưa tin")
    search_keyword: str = Field(description="Từ khóa ngắn 2-3 từ để tìm nhanh bài viết mới nhất trên Facebook (ví dụ: 'Harry Kane', 'Rashford Bayern', 'Arsenal')")
    angle: str = Field(description="Chiến thuật comment (ví dụ: Phản biện nhẹ / Bóc số liệu / Góc nhìn thực tế)")
    comment_text: str = Field(description="Nội dung bình luận 1-3 câu sắc sảo, dễ lên top like, KHÔNG xin follow hay spam link")


class GroupPostDraft(BaseModel):
    target_group_hint: str = Field(description="Gợi ý loại group phù hợp (ví dụ: Group fan Ngoại hạng Anh / Group bóng đá tổng hợp)")
    post_text: str = Field(description="Bài đăng group tự nhiên như thành viên thật (80-130 từ), có câu hỏi tranh luận mở, không mùi quảng cáo")


class SeedingKit(BaseModel):
    comments: list[CommentDraft] = Field(description="3 mẫu bình luận dạo sắc sảo cho 3 chủ đề nóng nhất")
    group_post: GroupPostDraft = Field(description="1 bài thảo luận chất lượng để đăng vào Group bóng đá")


async def _fetch_vn_hot_topics(limit: int = 3) -> list[NewsItem]:
    headers = {"User-Agent": "Mozilla/5.0 (compatible; FootballEditorialBot/1.0)"}
    items: list[NewsItem] = []
    football_hints = ("bóng đá", "ngoại hạng", "premier", "champions", "man utd", "arsenal", "liverpool", "man city", "real", "barca", "hlv", "cầu thủ", "tuyển", "v-league", "world cup")

    async with httpx.AsyncClient(headers=headers) as client:
        for name, url in VN_FOOTBALL_FEEDS:
            try:
                resp = await client.get(url, timeout=12.0, follow_redirects=True)
                resp.raise_for_status()
            except Exception:
                continue
            parsed = feedparser.parse(resp.text)
            for entry in parsed.entries[:15]:
                title = _clean_html(entry.get("title", ""))
                summary = _clean_html(entry.get("summary") or entry.get("description") or "")
                hay = f"{title} {summary}".lower()
                if any(h in hay for h in football_hints):
                    items.append(
                        NewsItem(
                            title=title,
                            summary=summary,
                            url=(entry.get("link") or "").strip(),
                            source=name,
                            published=entry.get("published") or "",
                        )
                    )
                if len(items) >= limit:
                    return items
    return items


def generate_seeding_kit(settings: Settings, state: PostState | None = None) -> SeedingKit:
    if not settings.gemini_api_key:
        raise ValueError("Thiếu GEMINI_API_KEY trong .env.")

    st = state or PostState()
    intl_items = asyncio.run(fetch_fresh_football_news(st, limit=3))
    vn_items = asyncio.run(_fetch_vn_hot_topics(limit=3))
    combined = (vn_items + intl_items)[:5]
    if not combined:
        raise RuntimeError("Không lấy được tin bóng đá nóng nào để soạn bộ Seeding.")

    lines = []
    for idx, it in enumerate(combined, start=1):
        lines.append(f"{idx}. [{it.source}] {it.title}\n   Tóm tắt: {it.summary[:240]}")

    prompt = f"""Bạn là chuyên gia tăng trưởng cộng đồng cho Fanpage bóng đá "{settings.page_name}" (phong cách: góc nhìn sắc sảo, thẳng thắn, không văn mẫu troll cũ).

Dưới đây là các chủ đề bóng đá đang nóng nhất hôm nay trên báo chí Việt Nam & quốc tế:
{chr(10).join(lines)}

Hãy soạn 1 BỘ SEEDING THỰC CHIẾN để chủ Page dùng chính tư cách Page "{settings.page_name}" đi tương tác kéo follow tự nhiên:
1. **3 mẫu bình luận dạo (`comments`)** cho 3 chủ đề nóng nhất:
   - Ngắn gọn (1-3 câu), đọc là muốn bấm Like ngay vì quá sắc hoặc nói đúng tim đen.
   - TUYỆT ĐỐI KHÔNG chèn link, KHÔNG xin follow, KHÔNG quảng cáo Page.
   - Không dùng văn mẫu troll nhàm ("vào hang", "văn mẫu", "chú tư").
2. **1 mẫu bài đăng Group (`group_post`)**:
   - Viết tự nhiên như một fan bóng đá có kiến thức mở chủ đề bàn luận trong Group (80-130 từ, chia 3 đoạn ngắn, kết bằng câu hỏi kích thích anh em vào tranh luận).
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
                response_schema=SeedingKit,
                temperature=0.75,
            ),
        )

    resp = _call()
    return SeedingKit(**json.loads((resp.text or "").strip()))


def format_seeding_messages(kit: SeedingKit, page_name: str) -> list[str]:
    """Splits output into clean copy-pasteable Telegram messages."""
    msgs: list[str] = []

    comment_lines = [
        f"💬 BỘ COMMENT DẠO HÔM NAY (dùng tư cách Page {page_name} thả dưới bài các Page bóng đá lớn):\n"
    ]
    for idx, c in enumerate(kit.comments, start=1):
        fb_search_url = f"https://www.facebook.com/search/posts/?q={quote_plus(c.search_keyword or c.topic)}"
        comment_lines.append(
            f"🔹 Mẫu {idx} — {c.topic}\n"
            f"({c.angle})\n"
            f"\"{c.comment_text}\"\n"
            f"🔎 Tìm bài FB để thả comment: {fb_search_url}\n"
        )
    msgs.append("\n".join(comment_lines))

    gp = kit.group_post
    msgs.append(
        f"👥 MẪU BÀI ĐĂNG GROUP ({gp.target_group_hint}):\n\n"
        f"{gp.post_text}"
    )
    return msgs
