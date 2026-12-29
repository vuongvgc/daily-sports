from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_BOLD_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/SFNS.ttf",
    "/System/Library/Fonts/HelveticaNeue.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]

FONT_REGULAR_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/System/Library/Fonts/SFNS.ttf",
    "/System/Library/Fonts/HelveticaNeue.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def _load_font(candidates: list[str], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if bbox[2] - bbox[0] <= max_width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def generate_news_card(
    *,
    headline: str,
    category_tag: str,
    page_name: str,
    source_name: str,
    output_path: Path,
    card_style: str = "editorial",
    quote_author: str = "",
    stat_highlight: str = "",
) -> Path:
    """Renders a crisp 1080x1080 copyright-safe editorial football card (editorial | quote | stat)."""
    width, height = 1080, 1080
    img = Image.new("RGB", (width, height), color=(11, 20, 26))
    draw = ImageDraw.Draw(img)

    # Subtle vertical pitch-inspired dark emerald gradient
    for y in range(height):
        ratio = y / height
        r = int(10 + 6 * ratio)
        g = int(24 + 22 * (1 - ratio))
        b = int(32 + 12 * ratio)
        draw.line([(0, y), (width, y)], fill=(r, g, b))

    # Minimal geometric pitch lines in background (low contrast)
    line_color = (26, 54, 48)
    draw.rectangle([56, 56, width - 56, height - 56], outline=line_color, width=2)
    draw.ellipse([width - 340, -140, width + 180, 380], outline=line_color, width=2)

    # Top emerald accent bar
    accent = (16, 185, 129)
    draw.rectangle([96, 112, 220, 124], fill=accent)

    # Category pill
    tag_font = _load_font(FONT_BOLD_CANDIDATES, 30)
    tag_text = category_tag.strip().upper() or "BÓNG ĐÁ"
    tag_box = draw.textbbox((0, 0), tag_text, font=tag_font)
    pill_w = (tag_box[2] - tag_box[0]) + 48
    pill_h = (tag_box[3] - tag_box[1]) + 28
    draw.rounded_rectangle(
        [96, 156, 96 + pill_w, 156 + pill_h],
        radius=12,
        fill=accent,
    )
    draw.text((120, 166), tag_text, font=tag_font, fill=(9, 18, 22))

    style = (card_style or "editorial").strip().lower()

    if style == "quote" and quote_author.strip():
        # Quote Card: large decorative emerald quotation mark + quote text + author attribution
        qmark_font = _load_font(FONT_BOLD_CANDIDATES, 170)
        draw.text((92, 230), "“", font=qmark_font, fill=accent)

        quote_clean = f"“{headline.strip().strip('“”\"')}”"
        font_size = 62
        quote_font = _load_font(FONT_BOLD_CANDIDATES, font_size)
        lines: list[str] = []
        while font_size >= 44:
            quote_font = _load_font(FONT_BOLD_CANDIDATES, font_size)
            lines = _wrap_text(draw, quote_clean, quote_font, max_width=width - 192)
            if len(lines) <= 5:
                break
            font_size -= 6

        lh = int(font_size * 1.3)
        start_y = 355
        for idx, line in enumerate(lines[:5]):
            draw.text((96, start_y + idx * lh), line, font=quote_font, fill=(248, 250, 252))

        author_y = start_y + min(len(lines), 5) * lh + 32
        draw.rectangle([96, author_y + 18, 152, author_y + 24], fill=accent)
        author_font = _load_font(FONT_BOLD_CANDIDATES, 36)
        draw.text((170, author_y), quote_author.strip().upper(), font=author_font, fill=accent)

    elif style == "stat" and stat_highlight.strip():
        # Stat / Big Number Card (Opta-style scroll-stopper)
        stat_txt = stat_highlight.strip().upper()
        stat_size = 156 if len(stat_txt) <= 6 else (120 if len(stat_txt) <= 10 else 92)
        stat_font = _load_font(FONT_BOLD_CANDIDATES, stat_size)
        sb = draw.textbbox((0, 0), stat_txt, font=stat_font)
        draw.text((96, 285), stat_txt, font=stat_font, fill=accent)

        # Underline divider below hero stat
        div_y = 285 + (sb[3] - sb[1]) + 42
        draw.rectangle([96, div_y, 260, div_y + 8], fill=(248, 250, 252))

        sub_size = 56
        sub_font = _load_font(FONT_BOLD_CANDIDATES, sub_size)
        lines = _wrap_text(draw, headline.strip().upper(), sub_font, max_width=width - 192)
        while len(lines) > 4 and sub_size >= 42:
            sub_size -= 6
            sub_font = _load_font(FONT_BOLD_CANDIDATES, sub_size)
            lines = _wrap_text(draw, headline.strip().upper(), sub_font, max_width=width - 192)

        lh = int(sub_size * 1.28)
        for idx, line in enumerate(lines[:4]):
            draw.text((96, div_y + 38 + idx * lh), line, font=sub_font, fill=(248, 250, 252))

    else:
        # Default Editorial Card
        headline_clean = headline.strip().upper()
        font_size = 72
        lines = []
        headline_font = _load_font(FONT_BOLD_CANDIDATES, font_size)
        while font_size >= 48:
            headline_font = _load_font(FONT_BOLD_CANDIDATES, font_size)
            lines = _wrap_text(draw, headline_clean, headline_font, max_width=width - 192)
            if len(lines) <= 5:
                break
            font_size -= 6

        line_height = int(font_size * 1.28)
        total_text_h = len(lines) * line_height
        start_y = max(270, (height - total_text_h) // 2 - 20)

        for idx, line in enumerate(lines[:6]):
            y = start_y + idx * line_height
            draw.text((96, y), line, font=headline_font, fill=(248, 250, 252))

    # Divider & footer
    draw.line([(96, height - 170), (width - 96, height - 170)], fill=(45, 76, 70), width=2)

    brand_font = _load_font(FONT_BOLD_CANDIDATES, 34)
    meta_font = _load_font(FONT_REGULAR_CANDIDATES, 26)
    draw.text((96, height - 138), page_name.upper(), font=brand_font, fill=accent)

    source_label = f"Nguồn tin: {source_name}"
    s_box = draw.textbbox((0, 0), source_label, font=meta_font)
    draw.text(
        (width - 96 - (s_box[2] - s_box[0]), height - 132),
        source_label,
        font=meta_font,
        fill=(148, 163, 184),
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(output_path, format="PNG", optimize=True)
    return output_path
