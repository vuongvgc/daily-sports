from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import STATE_DIR
from .kv_store import UpstashKV

POSTED_KV_KEY = "daily_sports:posted"


def normalize_title(title: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\s]", " ", title.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def url_hash(url: str) -> str:
    return hashlib.sha256(url.strip().encode("utf-8")).hexdigest()[:16]


class PostState:
    """Tracks already-posted articles and enforces the 70/30 editorial tone mix."""

    def __init__(self, path: Path | None = None, kv: UpstashKV | None = None) -> None:
        self._explicit_path = path is not None
        self.path = path or (STATE_DIR / "posted.json")
        self.kv = kv if kv is not None else (UpstashKV() if not self._explicit_path else UpstashKV("", ""))
        self.data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        data: dict[str, Any] | None = None
        if self.kv.enabled:
            data = self.kv.get_json(POSTED_KV_KEY)
        if data is None and self.path.exists():
            with self.path.open("r", encoding="utf-8") as f:
                data = json.load(f)
        if data is None:
            data = {}
        data.setdefault("posted", [])
        data.setdefault("tone_counts", {"70_sharp": 0, "30_witty": 0})
        return data

    def save(self) -> None:
        # Keep the last 500 posted entries to bound file/KV size
        self.data["posted"] = self.data["posted"][-500:]
        if self.kv.enabled:
            self.kv.set_json(POSTED_KV_KEY, self.data)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)

    def is_posted(self, url: str, title: str) -> bool:
        target_hash = url_hash(url)
        target_norm = normalize_title(title)
        for item in self.data["posted"]:
            if item.get("url_hash") == target_hash:
                return True
            if target_norm and item.get("norm_title") == target_norm:
                return True
        return False

    def next_tone(self) -> str:
        """Selects '70_sharp' or '30_witty' to stay close to a 70/30 ratio."""
        sharp = int(self.data["tone_counts"].get("70_sharp", 0))
        witty = int(self.data["tone_counts"].get("30_witty", 0))
        total = sharp + witty
        if total == 0:
            return "70_sharp"
        # If witty share is below 30% and we already have at least 2 sharp posts, pick witty
        if (witty / total) < 0.30 and sharp >= 2:
            return "30_witty"
        return "70_sharp"

    def record(
        self,
        *,
        url: str,
        title: str,
        source: str,
        tone: str,
        fb_post_id: str | None = None,
        dry_run: bool = False,
    ) -> None:
        self.data["posted"].append(
            {
                "url_hash": url_hash(url),
                "url": url,
                "title": title,
                "norm_title": normalize_title(title),
                "source": source,
                "tone": tone,
                "fb_post_id": fb_post_id,
                "dry_run": dry_run,
                "posted_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        counts = self.data["tone_counts"]
        if tone in counts:
            counts[tone] = int(counts[tone]) + 1
        self.save()
