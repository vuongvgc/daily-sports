from __future__ import annotations

import gc
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from PIL import Image, ImageDraw
from pydantic import BaseModel, Field
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from .card_generator import FONT_BOLD_CANDIDATES, FONT_REGULAR_CANDIDATES, _load_font, _wrap_text
from .config import Settings
from .fetcher import NewsItem, fetch_article_full_text

ZEROTTS_REPO_ID = "zeroweight-ai/ZeroTTS"
ZEROTTS_VOICE = "quangminh"  # MIT License (commercial-OK), 48kHz neural VN + inline EN


class ReelScene(BaseModel):
    on_screen_text: str = Field(
        description="Chữ hiển thị to trên màn hình Reels (tối đa 14 từ tiếng Việt, ngắn gọn, dễ đọc trên điện thoại)."
    )
    voiceover: str = Field(
        description="Lời đọc tiếng Việt tự nhiên cho cảnh này (15-25 từ, nhịp nhanh cuốn hút, không có ký tự đặc biệt/hashtag)."
    )


class ReelScript(BaseModel):
    category_tag: str = Field(description="Nhãn chuyên mục in hoa, ví dụ: NGOẠI HẠNG ANH, CHUYỂN NHƯỢNG.")
    title: str = Field(description="Tiêu đề ngắn gọn cho toàn bộ Reels (tối đa 9 từ, viết HOA).")
    scenes: list[ReelScene] = Field(description="Đúng 4 cảnh liên tiếp: Hook -> Dữ kiện -> Góc nhìn sắc sảo -> Câu hỏi kéo comment.")
    fb_description: str = Field(description="Mô tả ngắn cho Facebook Reels (2-3 câu) kèm 4 hashtag bóng đá tiếng Việt.")


@dataclass
class RenderedReel:
    video_path: Path
    cover_frame_path: Path
    script: ReelScript
    duration_seconds: float


def generate_reel_script(item: NewsItem, *, settings: Settings) -> ReelScript:
    if not settings.gemini_api_key:
        raise ValueError("Thiếu GEMINI_API_KEY trong .env.")

    full_text = fetch_article_full_text(item.url, max_chars=2800)
    article_body = full_text if len(full_text) > len(item.summary) + 100 else item.summary

    prompt = f"""Bạn là đạo diễn nội dung ngắn (Facebook Reels 20 giây) cho Fanpage "{settings.page_name}".
Hãy chuyển bài báo bóng đá nước ngoài dưới đây thành kịch bản Reels 4 cảnh tiếng Việt cực cuốn, giàu dữ kiện thật, nhịp nhanh, sắc sảo (KHÔNG dùng văn mẫu troll cũ):
- Cảnh 1 (Hook): Câu mở đầu đánh thẳng vào điều gây tò mò/tranh cãi.
- Cảnh 2 (Dữ kiện): Chi tiết/con số đắt giá lấy từ bài gốc (không bịa số liệu).
- Cảnh 3 (Góc nhìn): Nhận định thẳng thắn kiểu người trong nghề.
- Cảnh 4 (CTA): 1 câu hỏi mở kêu gọi khán giả bình luận bên dưới.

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
    def _call():
        return client.models.generate_content(
            model=settings.gemini_model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=ReelScript,
                temperature=0.7,
            ),
        )

    resp = _call()
    script = ReelScript(**json.loads((resp.text or "").strip()))
    script.scenes = script.scenes[:4]
    return script


def _render_reel_slide(
    *,
    category_tag: str,
    title: str,
    scene_text: str,
    scene_index: int,
    total_scenes: int,
    page_name: str,
    source_name: str,
    output_path: Path,
) -> Path:
    """Renders a 1080x1920 vertical 9:16 editorial Reels frame (respecting FB Reels safe zones)."""
    w, h = 1080, 1920
    img = Image.new("RGB", (w, h), (10, 22, 26))
    draw = ImageDraw.Draw(img)

    # Dark emerald pitch gradient
    for y in range(h):
        ratio = y / h
        r = int(10 + 5 * ratio)
        g = int(28 + 18 * (1 - ratio))
        b = int(32 + 10 * ratio)
        draw.line([(0, y), (w, y)], fill=(r, g, b))

    # Subtle vertical pitch frame lines
    line_col = (24, 56, 48)
    draw.rectangle([52, 160, w - 52, h - 320], outline=line_col, width=2)
    draw.ellipse([w // 2 - 220, h // 2 - 220, w // 2 + 220, h // 2 + 220], outline=line_col, width=2)

    accent = (16, 185, 129)

    # Top safe header (starts at y=220 to avoid Reels top UI)
    draw.rectangle([92, 220, 210, 232], fill=accent)
    tag_font = _load_font(FONT_BOLD_CANDIDATES, 32)
    tag_txt = category_tag.strip().upper() or "BÓNG ĐÁ"
    tb = draw.textbbox((0, 0), tag_txt, font=tag_font)
    pill_w = (tb[2] - tb[0]) + 48
    pill_h = (tb[3] - tb[1]) + 26
    draw.rounded_rectangle([92, 264, 92 + pill_w, 264 + pill_h], radius=12, fill=accent)
    draw.text((116, 274), tag_txt, font=tag_font, fill=(9, 18, 22))

    # Title block
    title_font = _load_font(FONT_BOLD_CANDIDATES, 54)
    title_lines = _wrap_text(draw, title.strip().upper(), title_font, max_width=w - 184)
    ty = 365
    for line in title_lines[:3]:
        draw.text((92, ty), line, font=title_font, fill=(226, 232, 240))
        ty += 68

    # Progress bar dots for scenes
    dot_y = ty + 30
    seg_w = (w - 184 - (total_scenes - 1) * 16) // max(1, total_scenes)
    for i in range(total_scenes):
        x0 = 92 + i * (seg_w + 16)
        fill = accent if i <= scene_index else (38, 66, 60)
        draw.rounded_rectangle([x0, dot_y, x0 + seg_w, dot_y + 10], radius=5, fill=fill)

    # Center hero subtitle card (high contrast for mobile viewing)
    card_top = 690
    card_bottom = 1360
    draw.rounded_rectangle(
        [76, card_top, w - 76, card_bottom],
        radius=28,
        fill=(14, 30, 35),
        outline=(28, 76, 64),
        width=3,
    )

    body_size = 70
    body_font = _load_font(FONT_BOLD_CANDIDATES, body_size)
    body_lines: list[str] = []
    while body_size >= 48:
        body_font = _load_font(FONT_BOLD_CANDIDATES, body_size)
        body_lines = _wrap_text(draw, scene_text.strip(), body_font, max_width=w - 220)
        if len(body_lines) <= 5:
            break
        body_size -= 6

    lh = int(body_size * 1.32)
    total_h = len(body_lines) * lh
    start_y = card_top + max(40, ((card_bottom - card_top) - total_h) // 2)
    text_color = accent if scene_index == total_scenes - 1 else (248, 250, 252)

    for idx, line in enumerate(body_lines[:6]):
        lb = draw.textbbox((0, 0), line, font=body_font)
        lx = (w - (lb[2] - lb[0])) // 2
        draw.text((lx, start_y + idx * lh), line, font=body_font, fill=text_color)

    # Footer above Reels bottom caption safe zone (y=1470)
    brand_font = _load_font(FONT_BOLD_CANDIDATES, 36)
    meta_font = _load_font(FONT_REGULAR_CANDIDATES, 28)
    brand_txt = page_name.upper()
    bb = draw.textbbox((0, 0), brand_txt, font=brand_font)
    draw.text(((w - (bb[2] - bb[0])) // 2, 1455), brand_txt, font=brand_font, fill=accent)

    src_txt = f"Nguồn tin: {source_name}"
    sb = draw.textbbox((0, 0), src_txt, font=meta_font)
    draw.text(((w - (sb[2] - sb[0])) // 2, 1510), src_txt, font=meta_font, fill=(148, 163, 184))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(output_path, format="PNG", optimize=True)
    return output_path


def _synthesize_batch_voices(texts: list[str], work_dir: Path) -> list[Path]:
    """Synthesizes all 4 scenes with ZeroTTS (MIT commercial-OK, 48kHz neural VN+EN).
    Falls back cleanly to offline macOS voice if ZeroTTS is unavailable."""
    audio_paths: list[Path] = []
    try:
        import numpy as np
        import soundfile as sf
        from zerotts import ZeroTTS

        tts = ZeroTTS.from_pretrained(ZEROTTS_REPO_ID)
        default_sr = int(getattr(tts, "sample_rate", 48000) or 48000)
        try:
            for idx, text in enumerate(texts):
                wav_path = work_dir / f"voice_{idx}.wav"
                mp3_path = work_dir / f"voice_{idx}.mp3"
                raw_out = tts.synthesize(text, voice=ZEROTTS_VOICE, cfg_scale=1.0)
                audio, sr = raw_out if isinstance(raw_out, (tuple, list)) and len(raw_out) == 2 else (raw_out, default_sr)
                arr = np.asarray(audio, dtype=np.float32).reshape(-1)
                sf.write(str(wav_path), arr, int(sr))
                subprocess.run(
                    ["ffmpeg", "-y", "-i", str(wav_path), "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-c:a", "libmp3lame", "-b:a", "128k", str(mp3_path)],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                wav_path.unlink(missing_ok=True)
                audio_paths.append(mp3_path)
            return audio_paths
        finally:
            del tts
            gc.collect()
    except Exception:
        audio_paths.clear()

    # Fallback: offline macOS Vietnamese voice
    for idx, text in enumerate(texts):
        aiff_path = work_dir / f"voice_{idx}.aiff"
        mp3_path = work_dir / f"voice_{idx}.mp3"
        subprocess.run(
            ["say", "-v", "Linh", "-r", "195", "-o", str(aiff_path), text],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(aiff_path), "-c:a", "libmp3lame", "-b:a", "128k", str(mp3_path)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        aiff_path.unlink(missing_ok=True)
        audio_paths.append(mp3_path)
    return audio_paths


def _probe_duration(media_path: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ],
        text=True,
    ).strip()
    return max(1.5, float(out))


def build_reel_video(
    item: NewsItem,
    *,
    settings: Settings,
    work_dir: Path,
    script: ReelScript | None = None,
) -> RenderedReel:
    """Generates a complete 1080x1920 Vietnamese voiced Facebook Reel MP4 (0 VND)."""
    work_dir.mkdir(parents=True, exist_ok=True)
    reel_script = script or generate_reel_script(item, settings=settings)

    segment_paths: list[Path] = []
    total_duration = 0.0
    cover_frame = work_dir / "slide_0.png"

    audio_paths = _synthesize_batch_voices([s.voiceover for s in reel_script.scenes], work_dir)

    for idx, scene in enumerate(reel_script.scenes):
        slide_path = work_dir / f"slide_{idx}.png"
        audio_path = audio_paths[idx]
        seg_path = work_dir / f"seg_{idx}.mp4"

        _render_reel_slide(
            category_tag=reel_script.category_tag,
            title=reel_script.title,
            scene_text=scene.on_screen_text,
            scene_index=idx,
            total_scenes=len(reel_script.scenes),
            page_name=settings.page_name,
            source_name=item.source,
            output_path=slide_path,
        )
        dur = _probe_duration(audio_path) + 0.35
        total_duration += dur
        frames = max(30, int(round(dur * 30)))

        # Subtle Ken Burns slow zoom-in (1.0 -> 1.05) for smooth mobile Reels motion
        zoom_filter = (
            f"zoompan=z='min(zoom+0.0004,1.05)':"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={frames}:s=1080x1920:fps=30"
        )

        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(slide_path),
                "-i",
                str(audio_path),
                "-vf",
                zoom_filter,
                "-t",
                f"{dur:.2f}",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-ar",
                "44100",
                "-ac",
                "2",
                "-shortest",
                str(seg_path),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        segment_paths.append(seg_path)

    concat_list = work_dir / "concat.txt"
    concat_list.write_text(
        "\n".join(f"file '{p.resolve()}'" for p in segment_paths),
        encoding="utf-8",
    )

    final_mp4 = work_dir / "reel.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_list),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(final_mp4),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    return RenderedReel(
        video_path=final_mp4,
        cover_frame_path=cover_frame,
        script=reel_script,
        duration_seconds=round(total_duration, 1),
    )
