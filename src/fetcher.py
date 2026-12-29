from __future__ import annotations

import asyncio
import html
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import feedparser
import httpx
import yaml

from .config import CONFIG_DIR
from .insights import load_learning
from .state import PostState


@dataclass
class NewsItem:
    title: str
    summary: str
    url: str
    source: str
    published: str
    score: float = 0.0


def _clean_html(text: str) -> str:
    no_tags = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(no_tags)).strip()


def load_sources_config(path: Path | None = None) -> dict[str, Any]:
    cfg_path = path or (CONFIG_DIR / "sources.yaml")
    with cfg_path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


async def _fetch_single_feed(
    client: httpx.AsyncClient,
    feed_cfg: dict[str, Any],
) -> list[NewsItem]:
    url = feed_cfg["url"]
    source_name = feed_cfg["name"]
    priority = int(feed_cfg.get("priority", 2))
    try:
        resp = await client.get(url, timeout=15.0, follow_redirects=True)
        resp.raise_for_status()
    except Exception:
        return []

    parsed = feedparser.parse(resp.text)
    items: list[NewsItem] = []
    for entry in parsed.entries[:20]:
        title = _clean_html(entry.get("title", ""))
        link = (entry.get("link") or "").strip()
        summary = _clean_html(entry.get("summary") or entry.get("description") or "")
        published = entry.get("published") or entry.get("updated") or ""
        if not title or not link:
            continue
        base_score = 3 if priority == 1 else 1
        items.append(
            NewsItem(
                title=title,
                summary=summary,
                url=link,
                source=source_name,
                published=published,
                score=base_score,
            )
        )
    return items


async def fetch_fresh_football_news(
    state: PostState,
    config_path: Path | None = None,
    limit: int = 5,
) -> list[NewsItem]:
    cfg = load_sources_config(config_path)
    feeds = cfg.get("feeds", [])
    priority_keywords = [kw.lower() for kw in cfg.get("priority_keywords", [])]
    exclude_keywords = [kw.lower() for kw in cfg.get("exclude_keywords", [])]
    learned_boosts: dict[str, float] = load_learning().get("keyword_boosts", {})

    headers = {"User-Agent": "Mozilla/5.0 (compatible; FootballEditorialBot/1.0)"}
    async with httpx.AsyncClient(headers=headers) as client:
        results = await asyncio.gather(*[_fetch_single_feed(client, f) for f in feeds])

    candidates: list[NewsItem] = []
    seen_urls: set[str] = set()

    for feed_items in results:
        for item in feed_items:
            if item.url in seen_urls:
                continue
            seen_urls.add(item.url)

            if state.is_posted(item.url, item.title):
                continue

            haystack = f"{item.title} {item.summary}".lower()
            if any(ex in haystack for ex in exclude_keywords):
                continue

            kw_hits = sum(1 for kw in priority_keywords if kw in haystack)
            learned_bonus = sum(float(b) for kw, b in learned_boosts.items() if kw in haystack)
            item.score += kw_hits * 2 + learned_bonus
            candidates.append(item)

    candidates.sort(key=lambda x: x.score, reverse=True)
    return candidates[:limit]


def fetch_article_full_text(url: str, *, max_chars: int = 3500) -> str:
    """Extracts clean full article text via trafilatura for deeper factual writing."""
    if not url:
        return ""
    try:
        import trafilatura

        resp = httpx.get(
            url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; FootballEditorialBot/1.0)"},
            timeout=12.0,
            follow_redirects=True,
        )
        if resp.is_error:
            return ""
        extracted = trafilatura.extract(resp.text, include_comments=False, include_tables=False)
        if not extracted:
            return ""
        cleaned = re.sub(r"\s+", " ", extracted).strip()
        return cleaned[:max_chars]
    except Exception:
        return ""
