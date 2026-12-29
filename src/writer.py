from __future__ import annotations

import json
from pydantic import BaseModel, Field
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from .config import Settings
from .fetcher import NewsItem, fetch_article_full_text


class GeneratedPost(BaseModel):
    headline: str = Field(
        description="Tiêu đề ngắn gọn, ấn tượng cho ảnh card (tối đa 12 từ, viết HOA hoặc Title Case, tiếng Việt). Nếu card_style='quote', đây là câu trích dẫn đắt giá nhất."
    )
    category_tag: str = Field(
        description="Nhãn chuyên mục ngắn in hoa, ví dụ: NGOẠI HẠNG ANH, CHAMPIONS LEAGUE, CHUYỂN NHƯỢNG, BÓNG ĐÁ CHÂU ÂU."
    )
    card_style: str = Field(
        default="editorial",
        description="Chọn 1 trong 3 kiểu ảnh hợp nội dung nhất: 'editorial' (tin nhận định chung), 'quote' (khi bài có phát biểu đắt giá của HLV/cầu thủ), hoặc 'stat' (khi bài có con số thống kê nổi bật kiểu Opta).",
    )
    quote_author: str = Field(
        default="",
        description="Tên nhân vật phát biểu (ví dụ: 'Pep Guardiola', 'Gary Neville') khi card_style='quote'; để trống nếu không dùng.",
    )
    stat_highlight: str = Field(
        default="",
        description="Con số nổi bật cực ngắn tối đa 3 từ (ví dụ: 'TOP 1', '18 CÚ SÚT', '3 NĂM') khi card_style='stat'; để trống nếu không dùng.",
    )
    caption: str = Field(
        description="Nội dung bài đăng Facebook hoàn chỉnh (120-200 từ), chia đoạn dễ đọc, kết bằng 1 câu hỏi kéo bình luận, kèm 3 hashtag tiếng Việt ở cuối."
    )
    affiliate_keywords: list[str] = Field(
        description="2-4 từ khóa ngắn tiếng Việt liên quan đến đồ bóng đá/CLB/vị trí trong bài để ghép sản phẩm sau này."
    )
    tone_used: str = Field(description="70_sharp hoặc 30_witty")


class IdeaPitch(BaseModel):
    index: int = Field(description="Số thứ tự tin gốc (0-indexed)")
    pitch_title: str = Field(description="Tiêu đề ý tưởng tiếng Việt ngắn gọn, sắc bén (tối đa 14 từ)")
    angle: str = Field(description="Góc khai thác dự kiến trong 1-2 câu ngắn gọn để chủ Page duyệt")
    recommended_tone: str = Field(description="70_sharp hoặc 30_witty")


class IdeaPitchList(BaseModel):
    pitches: list[IdeaPitch]


TONE_INSTRUCTIONS = {
    "70_sharp": (
        "Phong cách 70% — GÓC NHÌN SẮC SẢO / BÓC TÁCH 1 CHI TIẾT ĐẮT GIÁ:\n"
        "- Không đưa tin khô khan kiểu báo chí, KHÔNG dùng văn mẫu troll/cà khịa cũ rích (cấm dùng các từ như 'vào hang', 'văn mẫu', 'chú tư', 'chu kỳ buông').\n"
        "- Chọn đúng 1 chi tiết hoặc nghịch lý đắt giá trong tin, viết thẳng thắn như một người xem bóng đá có gu, có chính kiến rõ ràng.\n"
        "- Mở bài bằng 1 câu hook mạnh, 2 đoạn thân bài ngắn gọn, kết bài bằng 1 câu hỏi mở kích thích tranh luận văn minh."
    ),
    "30_witty": (
        "Phong cách 30% — TIN NÓNG NGẮN + CHÂM BIẾM TINH TẾ:\n"
        "- Nhịp nhanh, dí dỏm, hơi châm biếm nhẹ nhàng thông minh (kiểu bình luận viên sắc sảo).\n"
        "- TUYỆT ĐỐI KHÔNG dùng văn mẫu troll nhảm/lặp lại (cấm 'vào hang', 'văn mẫu', 'nổ hũ', 'tấu hài').\n"
        "- Độ dài ngắn gọn (100-150 từ), kết bằng 1 câu hỏi vui hoặc chấm điểm dễ comment."
    ),
}


def write_facebook_post(
    item: NewsItem,
    *,
    tone: str,
    settings: Settings,
) -> GeneratedPost:
    if not settings.gemini_api_key:
        raise ValueError(
            "Thiếu GEMINI_API_KEY. Hãy điền vào fb_football/.env (hoặc .env ở thư mục gốc)."
        )

    tone_key = tone if tone in TONE_INSTRUCTIONS else "70_sharp"
    full_text = fetch_article_full_text(item.url)
    article_body = full_text if len(full_text) > len(item.summary) + 120 else item.summary

    prompt = f"""Bạn là biên tập viên trưởng của Fanpage bóng đá "{settings.page_name}".
Hãy đọc kỹ bài báo bóng đá nước ngoài dưới đây và viết lại thành 1 bài đăng Facebook tiếng Việt thật sâu sắc, giàu dữ kiện thật và cuốn hút.

{TONE_INSTRUCTIONS[tone_key]}

Quy tắc bắt buộc:
- Khai thác tối đa chi tiết đắt giá, con số thống kê hoặc câu trích dẫn thật từ bài gốc (không bịa thêm tỷ số hay phát biểu không có trong bài).
- Giữ nguyên tên cầu thủ, HLV, CLB chuẩn quốc tế (ví dụ: Man United, Arsenal, Guardiola, Rashford...).
- Dùng từ ngữ bóng đá tiếng Việt tự nhiên, sắc gọn, không dịch word-by-word hay dùng từ lạ nghĩa.
- Chọn card_style phù hợp nhất ('editorial', 'quote' nếu có phát biểu nổi bật, 'stat' nếu có con số ấn tượng).
- BẮT BUỘC chia đoạn rõ ràng bằng xuống dòng kép (\\n\\n):
  + Đoạn 1: Câu mở đầu (hook) ngắn gọn 1-2 câu.
  + Đoạn 2 & 3: Thân bài bóc tách góc nhìn & dữ kiện thật, mỗi đoạn 2-3 câu.
  + Đoạn 4: 1 câu hỏi mở kéo bình luận.
  + Đoạn cuối: 3 hashtag tiếng Việt.
- KHÔNG chèn đường link nào vào caption.
- Đặt tone_used = "{tone_key}".

Bài gốc:
- Nguồn: {item.source}
- Tiêu đề: {item.title}
- Nội dung chi tiết: {article_body}
"""

    client = genai.Client(api_key=settings.gemini_api_key)

    @retry(
        retry=retry_if_exception_type(genai_errors.ServerError),
        stop=stop_after_attempt(4),
        wait=wait_exponential(multiplier=2, min=2, max=12),
        reraise=True,
    )
    def _call_model():
        return client.models.generate_content(
            model=settings.gemini_model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=GeneratedPost,
                temperature=0.7,
            ),
        )

    response = _call_model()

    raw_text = (response.text or "").strip()
    data = json.loads(raw_text)
    data["tone_used"] = tone_key
    return GeneratedPost(**data)


def generate_idea_pitches(
    items: list[NewsItem],
    *,
    settings: Settings,
) -> list[IdeaPitch]:
    """Generates short Vietnamese editorial angle pitches for a batch of RSS news items."""
    if not items:
        return []
    if not settings.gemini_api_key:
        raise ValueError("Thiếu GEMINI_API_KEY trong .env.")

    bullet_lines = []
    for idx, item in enumerate(items):
        bullet_lines.append(f"[{idx}] ({item.source}) {item.title}\nTóm tắt: {item.summary[:300]}")

    prompt = f"""Bạn là biên tập viên trưởng Fanpage bóng đá "{settings.page_name}".
Dưới đây là {len(items)} tin bóng đá nước ngoài mới nhất. Với mỗi tin, hãy đề xuất 1 ý tưởng bài đăng Facebook sắc sảo, không trùng lặp văn mẫu troll cũ.
- Chọn recommended_tone là "70_sharp" (góc nhìn sắc sảo/chi tiết đắt giá) cho ~70% tin và "30_witty" (tin nóng ngắn châm biếm tinh tế) cho ~30% tin.
- Trả về đúng {len(items)} ý tưởng tương ứng index từ 0 đến {len(items) - 1}.

Danh sách tin:
{chr(10).join(bullet_lines)}
"""

    client = genai.Client(api_key=settings.gemini_api_key)

    @retry(
        retry=retry_if_exception_type(genai_errors.ServerError),
        stop=stop_after_attempt(4),
        wait=wait_exponential(multiplier=2, min=2, max=12),
        reraise=True,
    )
    def _call_model():
        return client.models.generate_content(
            model=settings.gemini_model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=IdeaPitchList,
                temperature=0.6,
            ),
        )

    response = _call_model()
    raw_text = (response.text or "").strip()
    parsed = IdeaPitchList(**json.loads(raw_text))
    return parsed.pitches
