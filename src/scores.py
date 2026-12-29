from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from PIL import Image, ImageDraw
from pydantic import BaseModel, Field
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from .card_generator import FONT_BOLD_CANDIDATES, FONT_REGULAR_CANDIDATES, _load_font, _wrap_text
from .config import OUTPUT_DIR, STATE_DIR, Settings
from .facebook_client import FacebookClient

SPORTSDB_DAY_URL = "https://www.thesportsdb.com/api/v1/json/123/eventsday.php"
POSTED_SCORES_PATH = STATE_DIR / "posted_scores.json"

LEAGUE_VN_MAP = {
    "English Premier League": "NGOẠI HẠNG ANH",
    "UEFA Champions League": "CHAMPIONS LEAGUE",
    "Spanish La Liga": "LA LIGA",
    "Italian Serie A": "SERIE A",
    "German Bundesliga": "BUNDESLIGA",
}

BIG_CLUB_KEYWORDS = (
    "manchester united",
    "man utd",
    "arsenal",
    "liverpool",
    "manchester city",
    "man city",
    "chelsea",
    "tottenham",
    "real madrid",
    "barcelona",
    "bayern munich",
    "paris sg",
    "paris saint-germain",
    "inter milan",
    "ac milan",
    "juventus",
    "atletico madrid",
)

FINISHED_STATUSES = {"FT", "Match Finished", "AET", "PEN"}


@dataclass
class FinishedMatch:
    event_id: str
    league: str
    league_vn: str
    home_team: str
    away_team: str
    home_score: int
    away_score: int
    date_event: str
    status: str


class ScorePostContent(BaseModel):
    tagline: str = Field(description="1 câu nhận định cực ngắn cho ảnh tỷ số (tối đa 10 từ, viết HOA).")
    caption: str = Field(
        description="Bài đăng Facebook sau trận (90-140 từ), chia 3 đoạn bằng \\n\\n, trung thực với đúng tỷ số, KHÔNG bịa tên cầu thủ ghi bàn nếu không được cung cấp, kết bằng câu hỏi kéo fan 2 đội bình luận + 3 hashtag."
    )


def _load_posted_score_ids(path: Path | None = None) -> set[str]:
    target = path or POSTED_SCORES_PATH
    if not target.exists():
        return set()
    data = json.loads(target.read_text(encoding="utf-8"))
    return set(data.get("event_ids", []))


def _save_posted_score_id(event_id: str, match_label: str, fb_post_id: str | None, path: Path | None = None) -> None:
    target = path or POSTED_SCORES_PATH
    data: dict[str, Any] = {"event_ids": [], "history": []}
    if target.exists():
        data = json.loads(target.read_text(encoding="utf-8"))
    if event_id not in data.get("event_ids", []):
        data.setdefault("event_ids", []).append(event_id)
    data.setdefault("history", []).append(
        {
            "event_id": event_id,
            "match": match_label,
            "fb_post_id": fb_post_id,
            "posted_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    data["event_ids"] = data["event_ids"][-300:]
    data["history"] = data["history"][-300:]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _is_big_club_match(home: str, away: str) -> bool:
    hay = f"{home} {away}".lower()
    return any(club in hay for club in BIG_CLUB_KEYWORDS)


def fetch_finished_big_matches(state_path: Path | None = None) -> list[FinishedMatch]:
    """Fetches recently finished (FT) headline matches from TheSportsDB free API."""
    already_posted = _load_posted_score_ids(state_path)
    now_utc = datetime.now(timezone.utc)
    dates = [
        now_utc.strftime("%Y-%m-%d"),
        (now_utc - timedelta(days=1)).strftime("%Y-%m-%d"),
    ]

    matches: list[FinishedMatch] = []
    seen_ids: set[str] = set()
    headers = {"User-Agent": "Mozilla/5.0 (compatible; FootballScoreBot/1.0)"}

    for day in dates:
        try:
            resp = httpx.get(SPORTSDB_DAY_URL, params={"d": day, "s": "Soccer"}, headers=headers, timeout=12.0)
            if resp.is_error or not resp.text.strip().startswith("{"):
                continue
            events = resp.json().get("events") or []
        except Exception:
            continue

        for ev in events:
            eid = str(ev.get("idEvent") or "").strip()
            if not eid or eid in already_posted or eid in seen_ids:
                continue

            league = (ev.get("strLeague") or "").strip()
            if league not in LEAGUE_VN_MAP:
                continue

            status = (ev.get("strStatus") or "").strip()
            if status not in FINISHED_STATUSES:
                continue

            h_raw = ev.get("intHomeScore")
            a_raw = ev.get("intAwayScore")
            if h_raw is None or a_raw is None or str(h_raw).strip() == "" or str(a_raw).strip() == "":
                continue

            home = (ev.get("strHomeTeam") or "").strip()
            away = (ev.get("strAwayTeam") or "").strip()
            if not _is_big_club_match(home, away):
                continue

            seen_ids.add(eid)
            matches.append(
                FinishedMatch(
                    event_id=eid,
                    league=league,
                    league_vn=LEAGUE_VN_MAP[league],
                    home_team=home,
                    away_team=away,
                    home_score=int(h_raw),
                    away_score=int(a_raw),
                    date_event=ev.get("dateEvent") or day,
                    status=status,
                )
            )

    return matches


def generate_scoreboard_card(
    match: FinishedMatch,
    *,
    tagline: str,
    page_name: str,
    output_path: Path,
) -> Path:
    """Renders a 1080x1080 Full-Time Scoreboard Card."""
    w, h = 1080, 1080
    img = Image.new("RGB", (w, h), (10, 22, 26))
    draw = ImageDraw.Draw(img)

    for y in range(h):
        ratio = y / h
        r = int(10 + 5 * ratio)
        g = int(28 + 20 * (1 - ratio))
        b = int(32 + 10 * ratio)
        draw.line([(0, y), (w, y)], fill=(r, g, b))

    accent = (16, 185, 129)
    line_col = (26, 54, 48)
    draw.rectangle([52, 52, w - 52, h - 52], outline=line_col, width=2)
    draw.line([(w // 2, 52), (w // 2, h - 52)], fill=(18, 42, 38), width=2)
    draw.ellipse([w // 2 - 170, 310, w // 2 + 170, 650], outline=(22, 52, 46), width=2)

    # Top centered pill: FULL-TIME • LEAGUE
    pill_font = _load_font(FONT_BOLD_CANDIDATES, 30)
    pill_text = f"FULL-TIME  •  {match.league_vn}"
    pb = draw.textbbox((0, 0), pill_text, font=pill_font)
    pw = (pb[2] - pb[0]) + 56
    ph = (pb[3] - pb[1]) + 28
    px = (w - pw) // 2
    draw.rounded_rectangle([px, 126, px + pw, 126 + ph], radius=14, fill=accent)
    draw.text((px + 28, 136), pill_text, font=pill_font, fill=(9, 18, 22))

    # Central Scoreboard Panel
    draw.rounded_rectangle([84, 270, w - 84, 670], radius=28, fill=(13, 28, 33), outline=(30, 74, 64), width=3)

    # Big Score in the middle
    score_font = _load_font(FONT_BOLD_CANDIDATES, 150)
    score_str = f"{match.home_score} - {match.away_score}"
    sb = draw.textbbox((0, 0), score_str, font=score_font)
    draw.text(((w - (sb[2] - sb[0])) // 2, 315), score_str, font=score_font, fill=accent)

    # Team names cleanly balanced left & right below score
    team_font = _load_font(FONT_BOLD_CANDIDATES, 40)
    home_lines = _wrap_text(draw, match.home_team.upper(), team_font, max_width=380)
    away_lines = _wrap_text(draw, match.away_team.upper(), team_font, max_width=380)

    for idx, line in enumerate(home_lines[:2]):
        lb = draw.textbbox((0, 0), line, font=team_font)
        lx = 300 - (lb[2] - lb[0]) // 2
        draw.text((lx, 520 + idx * 52), line, font=team_font, fill=(248, 250, 252))

    vs_font = _load_font(FONT_BOLD_CANDIDATES, 30)
    vb = draw.textbbox((0, 0), "VS", font=vs_font)
    draw.text(((w - (vb[2] - vb[0])) // 2, 535), "VS", font=vs_font, fill=(100, 116, 139))

    for idx, line in enumerate(away_lines[:2]):
        lb = draw.textbbox((0, 0), line, font=team_font)
        lx = (w - 300) - (lb[2] - lb[0]) // 2
        draw.text((lx, 520 + idx * 52), line, font=team_font, fill=(248, 250, 252))

    # Editorial tagline underneath
    tag_font = _load_font(FONT_BOLD_CANDIDATES, 44)
    tag_lines = _wrap_text(draw, tagline.strip().upper(), tag_font, max_width=w - 192)
    ty = 735
    for line in tag_lines[:2]:
        lb = draw.textbbox((0, 0), line, font=tag_font)
        draw.text(((w - (lb[2] - lb[0])) // 2, ty), line, font=tag_font, fill=(248, 250, 252))
        ty += 58

    # Footer
    draw.line([(96, h - 155), (w - 96, h - 155)], fill=(45, 76, 70), width=2)
    brand_font = _load_font(FONT_BOLD_CANDIDATES, 34)
    meta_font = _load_font(FONT_REGULAR_CANDIDATES, 26)
    draw.text((96, h - 122), page_name.upper(), font=brand_font, fill=accent)
    date_txt = f"Kết quả chính thức ({match.date_event})"
    db = draw.textbbox((0, 0), date_txt, font=meta_font)
    draw.text((w - 96 - (db[2] - db[0]), h - 116), date_txt, font=meta_font, fill=(148, 163, 184))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(output_path, format="PNG", optimize=True)
    return output_path


def write_score_post(match: FinishedMatch, *, settings: Settings) -> ScorePostContent:
    if not settings.gemini_api_key:
        raise ValueError("Thiếu GEMINI_API_KEY trong .env.")

    prompt = f"""Bạn là biên tập viên Fanpage "{settings.page_name}" (giọng sắc sảo, thẳng thắn, KHÔNG dùng văn mẫu troll cũ).
Trận đấu vừa kết thúc (Full-Time):
- Giải đấu: {match.league_vn} ({match.league})
- Kết quả: {match.home_team} {match.home_score} - {match.away_score} {match.away_team}

Hãy viết 1 bài đăng cập nhật kết quả FT thật gọn và hút bình luận:
- TUYỆT ĐỐI KHÔNG bịa tên cầu thủ ghi bàn, phút ghi bàn hay thẻ đỏ (vì chỉ có tỷ số chính thức).
- Tập trung vào ý nghĩa của tỷ số này với cục diện mùa giải, tâm lý hai đội, và đặt 1 câu hỏi sắc bén kéo fan vào bình luận.
- Chia 3 đoạn bằng \\n\\n, kèm 3 hashtag tiếng Việt ở cuối.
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
                response_schema=ScorePostContent,
                temperature=0.65,
            ),
        )

    resp = _call()
    return ScorePostContent(**json.loads((resp.text or "").strip()))


def run_auto_scores(
    settings: Settings,
    *,
    dry_run: bool = False,
    max_posts: int = 2,
    notify_telegram: Any | None = None,
) -> list[dict[str, Any]]:
    """Automatically publishes FT scoreboard posts for newly finished headline matches."""
    matches = fetch_finished_big_matches()
    if not matches:
        return []

    fb = None if dry_run else FacebookClient(settings)
    published: list[dict[str, Any]] = []
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    for idx, match in enumerate(matches[:max_posts], start=1):
        content = write_score_post(match, settings=settings)
        out_dir = OUTPUT_DIR / f"score_{stamp}_{idx}"
        card_path = generate_scoreboard_card(
            match,
            tagline=content.tagline,
            page_name=settings.page_name,
            output_path=out_dir / "scoreboard.png",
        )
        label = f"{match.home_team} {match.home_score}-{match.away_score} {match.away_team}"
        fb_post_id: str | None = None

        if not dry_run:
            assert fb is not None
            res = fb.publish_photo_post(image_path=card_path, caption=content.caption)
            fb_post_id = res.get("post_id") or res.get("id")
            _save_posted_score_id(match.event_id, label, fb_post_id)

            if notify_telegram and settings.telegram_chat_id:
                link = ""
                if fb_post_id and "_" in str(fb_post_id):
                    p1, p2 = str(fb_post_id).split("_", 1)
                    link = f"\n🔗 https://www.facebook.com/{p1}/posts/{p2}"
                notify_telegram(
                    settings.telegram_chat_id,
                    f"⚽ Đã tự động đăng kết quả FT ({match.league_vn}):\n{label}{link}",
                )

        published.append(
            {
                "event_id": match.event_id,
                "label": label,
                "card_path": str(card_path),
                "fb_post_id": fb_post_id,
                "dry_run": dry_run,
            }
        )

    return published
