from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from .config import CONFIG_DIR, STATE_DIR, Settings
from .state import PostState

LEARNING_PATH = STATE_DIR / "learning.json"


def load_learning(path: Path | None = None) -> dict[str, Any]:
    target = path or LEARNING_PATH
    if not target.exists():
        return {"keyword_boosts": {}, "tone_avg": {}, "top_posts": [], "updated_at": None}
    with target.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_learning(data: dict[str, Any], path: Path | None = None) -> None:
    target = path or LEARNING_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def fetch_page_posts_and_metrics(settings: Settings, limit: int = 20) -> dict[str, Any]:
    if not settings.fb_page_id or not settings.fb_page_access_token:
        raise ValueError("Thiếu FB_PAGE_ID hoặc FB_PAGE_ACCESS_TOKEN.")

    base = f"https://graph.facebook.com/{settings.fb_api_version}"
    headers = {"Authorization": f"Bearer {settings.fb_page_access_token}"}

    # 1. Page overview
    r_page = httpx.get(
        f"{base}/{settings.fb_page_id}",
        params={"fields": "id,name,fan_count,followers_count"},
        headers=headers,
        timeout=15.0,
    )
    if r_page.is_error:
        raise RuntimeError(f"Facebook Page info error {r_page.status_code}: {r_page.text}")
    page_info = r_page.json()

    # 2. Recent posts with likes/comments/shares
    r_posts = httpx.get(
        f"{base}/{settings.fb_page_id}/posts",
        params={
            "fields": "id,message,created_time,shares,likes.summary(true).limit(0),comments.summary(true).limit(0)",
            "limit": limit,
        },
        headers=headers,
        timeout=20.0,
    )
    if r_posts.is_error:
        raise RuntimeError(f"Facebook posts error {r_posts.status_code}: {r_posts.text}")
    raw_posts = r_posts.json().get("data", [])

    enriched: list[dict[str, Any]] = []
    for p in raw_posts:
        post_id = p.get("id", "")
        likes = int(p.get("likes", {}).get("summary", {}).get("total_count", 0))
        comments = int(p.get("comments", {}).get("summary", {}).get("total_count", 0))
        shares = int(p.get("shares", {}).get("count", 0)) if isinstance(p.get("shares"), dict) else 0
        reach = 0

        # Try fetching per-post reach (graceful fallback if post is brand-new or metric unavailable)
        try:
            r_ins = httpx.get(
                f"{base}/{post_id}/insights",
                params={"metric": "post_impressions_unique"},
                headers=headers,
                timeout=10.0,
            )
            if r_ins.is_success:
                ins_data = r_ins.json().get("data", [])
                if ins_data and ins_data[0].get("values"):
                    reach = int(ins_data[0]["values"][0].get("value", 0) or 0)
        except Exception:
            pass

        msg_text = (p.get("message") or "").strip()
        first_line = msg_text.splitlines()[0][:90] if msg_text else "(Cập nhật ảnh)"
        score = likes + comments * 3 + shares * 5 + round(reach * 0.05, 2)
        enriched.append(
            {
                "post_id": post_id,
                "message_preview": first_line,
                "full_message": msg_text,
                "created_time": p.get("created_time", ""),
                "likes": likes,
                "comments": comments,
                "shares": shares,
                "reach": reach,
                "score": round(score, 2),
            }
        )

    return {"page": page_info, "posts": enriched}


def compute_learning_from_posts(
    posts: list[dict[str, Any]],
    *,
    state: PostState,
    tracked_keywords: list[str],
) -> dict[str, Any]:
    """Learns which topics & tones generate the highest engagement to boost future RSS ranking."""
    posted_by_id = {
        str(item.get("fb_post_id")): item
        for item in state.data.get("posted", [])
        if item.get("fb_post_id")
    }

    tone_scores: dict[str, list[float]] = {"70_sharp": [], "30_witty": []}
    kw_scores: dict[str, list[float]] = {}

    for post in posts:
        pid = str(post.get("post_id", ""))
        score = float(post.get("score", 0))
        meta = posted_by_id.get(pid)
        if meta and meta.get("tone") in tone_scores:
            tone_scores[meta["tone"]].append(score)

        haystack = f"{post.get('full_message', '')} {(meta or {}).get('title', '')}".lower()
        for kw in tracked_keywords:
            if kw.lower() in haystack:
                kw_scores.setdefault(kw.lower(), []).append(score)

    tone_avg = {
        tone: round(sum(vals) / len(vals), 2)
        for tone, vals in tone_scores.items()
        if vals
    }

    # Normalize keyword boosts into [0.5 .. 5.0] based on average engagement score
    keyword_boosts: dict[str, float] = {}
    if kw_scores:
        avgs = {kw: sum(v) / len(v) for kw, v in kw_scores.items()}
        max_avg = max(avgs.values()) or 1.0
        for kw, avg in avgs.items():
            if avg > 0:
                keyword_boosts[kw] = round(min(5.0, max(0.5, (avg / max_avg) * 5.0)), 2)

    top_posts = sorted(posts, key=lambda x: x.get("score", 0), reverse=True)[:5]
    return {
        "keyword_boosts": keyword_boosts,
        "tone_avg": tone_avg,
        "top_posts": [
            {
                "post_id": p["post_id"],
                "preview": p["message_preview"],
                "reach": p["reach"],
                "likes": p["likes"],
                "comments": p["comments"],
                "shares": p["shares"],
                "score": p["score"],
            }
            for p in top_posts
        ],
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def refresh_insights_and_learn(
    settings: Settings,
    *,
    state: PostState | None = None,
    learning_path: Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    import yaml

    st = state or PostState()
    sources_cfg = yaml.safe_load((CONFIG_DIR / "sources.yaml").read_text(encoding="utf-8")) or {}
    tracked_keywords = sources_cfg.get("priority_keywords", [])

    raw = fetch_page_posts_and_metrics(settings, limit=20)
    learned = compute_learning_from_posts(
        raw["posts"],
        state=st,
        tracked_keywords=tracked_keywords,
    )
    save_learning(learned, path=learning_path)
    return raw["page"], learned


def format_insights_report(page_info: dict[str, Any], learned: dict[str, Any]) -> str:
    name = page_info.get("name", "Fanpage")
    fans = page_info.get("followers_count", page_info.get("fan_count", 0))

    lines = [
        f"📈 BÁO CÁO INSIGHTS — {name}",
        f"• Người theo dõi: {fans}",
    ]

    tone_avg = learned.get("tone_avg", {})
    if tone_avg:
        sharp = tone_avg.get("70_sharp", 0)
        witty = tone_avg.get("30_witty", 0)
        lines.append(f"• Điểm tương tác TB: 70% Sắc sảo ({sharp}) | 30% Châm biếm ({witty})")

    top_posts = learned.get("top_posts", [])
    if top_posts:
        lines.append("\n🏆 Top bài hiệu quả gần đây:")
        for idx, p in enumerate(top_posts[:3], start=1):
            lines.append(
                f"{idx}. {p['preview'] or '(Bài ảnh)'}\n"
                f"   👁 {p['reach']} reach | 👍 {p['likes']} | 💬 {p['comments']} | 🔁 {p['shares']}"
            )
    else:
        lines.append("\nChưa có đủ dữ liệu bài đăng để xếp hạng.")

    boosts = learned.get("keyword_boosts", {})
    if boosts:
        top_kws = sorted(boosts.items(), key=lambda kv: kv[1], reverse=True)[:5]
        kw_str = ", ".join(f"{k} (+{v})" for k, v in top_kws)
        lines.append(f"\n🧠 Chủ đề bot đang tự ưu tiên: {kw_str}")
    else:
        lines.append("\n🧠 Bot sẽ tự nâng điểm ưu tiên chủ đề ngay khi các bài bắt đầu có tương tác.")

    return "\n".join(lines)
