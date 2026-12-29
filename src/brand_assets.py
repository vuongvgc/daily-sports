from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

from .card_generator import FONT_BOLD_CANDIDATES, FONT_REGULAR_CANDIDATES, _load_font
from .config import BASE_DIR

ASSETS_DIR = BASE_DIR / "assets"


def _draw_vertical_gradient(img: Image.Image, top_rgb: tuple[int, int, int], bottom_rgb: tuple[int, int, int]) -> None:
    w, h = img.size
    draw = ImageDraw.Draw(img)
    for y in range(h):
        ratio = y / max(1, h - 1)
        r = int(top_rgb[0] + (bottom_rgb[0] - top_rgb[0]) * ratio)
        g = int(top_rgb[1] + (bottom_rgb[1] - top_rgb[1]) * ratio)
        b = int(top_rgb[2] + (bottom_rgb[2] - top_rgb[2]) * ratio)
        draw.line([(0, y), (w, y)], fill=(r, g, b))


def generate_avatar(output_path: Path | None = None) -> Path:
    """Generates a 1024x1024 minimalist football editorial avatar (safe for circular crop)."""
    out = output_path or (ASSETS_DIR / "avatar.png")
    size = 1024
    cx, cy = size // 2, size // 2
    img = Image.new("RGB", (size, size), (10, 22, 26))
    _draw_vertical_gradient(img, (12, 36, 32), (8, 17, 23))
    draw = ImageDraw.Draw(img)

    # Subtle outer tactical rings (fits cleanly inside Facebook circular avatar)
    draw.ellipse([92, 92, size - 92, size - 92], outline=(24, 62, 54), width=4)
    draw.ellipse([142, 142, size - 142, size - 142], outline=(16, 185, 129), width=6)

    # Subtle pitch halfway line & center circle motif in upper-middle
    eye_cy = 370
    # Tactical "eye" / radar lens representing "Đọc Vị"
    draw.arc([cx - 210, eye_cy - 115, cx + 210, eye_cy + 115], start=200, end=340, fill=(16, 185, 129), width=10)
    draw.arc([cx - 210, eye_cy - 115, cx + 210, eye_cy + 115], start=20, end=160, fill=(16, 185, 129), width=10)

    # Stylized football / radar core inside the eye
    r_core = 68
    draw.ellipse([cx - r_core, eye_cy - r_core, cx + r_core, eye_cy + r_core], outline=(248, 250, 252), width=8)
    # Inner pentagon (classic football motif)
    pts = []
    for i in range(5):
        angle = math.radians(-90 + i * 72)
        pts.append((cx + 30 * math.cos(angle), eye_cy + 30 * math.sin(angle)))
    draw.polygon(pts, fill=(16, 185, 129))
    for px, py in pts:
        vx, vy = px - cx, py - eye_cy
        dist = math.hypot(vx, vy) or 1
        ex, ey = cx + vx / dist * (r_core - 4), eye_cy + vy / dist * (r_core - 4)
        draw.line([(px, py), (ex, ey)], fill=(248, 250, 252), width=5)

    # Brand typography cleanly centered in lower half (inside safe circle)
    font_main = _load_font(FONT_BOLD_CANDIDATES, 108)
    font_sub = _load_font(FONT_BOLD_CANDIDATES, 62)

    t1 = "ĐỌC VỊ"
    b1 = draw.textbbox((0, 0), t1, font=font_main)
    draw.text((cx - (b1[2] - b1[0]) // 2, 515), t1, font=font_main, fill=(248, 250, 252))

    # Accent divider
    draw.rectangle([cx - 110, 648, cx + 110, 658], fill=(16, 185, 129))

    t2 = "BÓNG ĐÁ"
    b2 = draw.textbbox((0, 0), t2, font=font_sub)
    draw.text((cx - (b2[2] - b2[0]) // 2, 682), t2, font=font_sub, fill=(16, 185, 129))

    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, format="PNG", optimize=True)
    return out


def generate_cover(output_path: Path | None = None) -> Path:
    """Generates a 1640x624 (2x Facebook cover ratio) editorial banner."""
    out = output_path or (ASSETS_DIR / "cover.png")
    w, h = 1640, 624
    img = Image.new("RGB", (w, h), (10, 22, 26))
    _draw_vertical_gradient(img, (13, 40, 35), (8, 17, 23))
    draw = ImageDraw.Draw(img)

    # Pitch blueprint lines
    line_col = (24, 58, 50)
    draw.rectangle([48, 42, w - 48, h - 42], outline=line_col, width=3)
    draw.line([(w // 2, 42), (w // 2, h - 42)], fill=line_col, width=3)
    draw.ellipse([w // 2 - 150, h // 2 - 150, w // 2 + 150, h // 2 + 150], outline=line_col, width=3)
    # Penalty boxes left & right
    draw.rectangle([48, 145, 220, h - 145], outline=line_col, width=3)
    draw.rectangle([w - 220, 145, w - 48, h - 145], outline=line_col, width=3)

    # Subtle tactical passing network cleanly tucked on far right
    nodes = [(1340, 155), (1470, 115), (1560, 235), (1415, 315), (1545, 435), (1365, 485)]
    edges = [(0, 1), (1, 2), (0, 3), (3, 2), (3, 4), (3, 5), (4, 5)]
    for i, j in edges:
        draw.line([nodes[i], nodes[j]], fill=(20, 95, 76), width=3)
    for nx, ny in nodes:
        draw.ellipse([nx - 10, ny - 10, nx + 10, ny + 10], fill=(16, 185, 129))
        draw.ellipse([nx - 18, ny - 18, nx + 18, ny + 18], outline=(24, 90, 74), width=2)

    # Center-safe brand block (safe on both Facebook Desktop & Mobile crops)
    cx = w // 2
    draw.rectangle([cx - 65, 158, cx + 65, 168], fill=(16, 185, 129))

    font_title = _load_font(FONT_BOLD_CANDIDATES, 96)
    font_sub = _load_font(FONT_BOLD_CANDIDATES, 32)
    font_tag = _load_font(FONT_REGULAR_CANDIDATES, 26)

    title = "ĐỌC VỊ BÓNG ĐÁ"
    tb = draw.textbbox((0, 0), title, font=font_title)
    draw.text((cx - (tb[2] - tb[0]) // 2, 198), title, font=font_title, fill=(248, 250, 252))

    sub = "TIN NHANH QUỐC TẾ  •  GÓC NHÌN SẮC SẢO"
    sb = draw.textbbox((0, 0), sub, font=font_sub)
    draw.text((cx - (sb[2] - sb[0]) // 2, 330), sub, font=font_sub, fill=(16, 185, 129))

    tag = "Ngoại hạng Anh  |  Champions League  |  Chuyển nhượng  |  Phân tích 90 phút"
    gb = draw.textbbox((0, 0), tag, font=font_tag)
    draw.text((cx - (gb[2] - gb[0]) // 2, 405), tag, font=font_tag, fill=(148, 163, 184))

    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, format="PNG", optimize=True)
    return out


if __name__ == "__main__":
    a = generate_avatar()
    c = generate_cover()
    print(f"Avatar: {a}")
    print(f"Cover:  {c}")
