from __future__ import annotations

import json
import os
from typing import Any

import httpx


class UpstashKV:
    """Minimal zero-dependency Upstash Redis REST client using httpx.

    Falls back cleanly (enabled=False) when UPSTASH_REDIS_REST_URL / TOKEN are unset.
    """

    def __init__(self, url: str | None = None, token: str | None = None) -> None:
        self.url = (url or os.getenv("UPSTASH_REDIS_REST_URL", "")).strip().rstrip("/")
        self.token = (token or os.getenv("UPSTASH_REDIS_REST_TOKEN", "")).strip()

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.token)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def get_json(self, key: str) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        resp = httpx.post(
            self.url,
            headers=self._headers(),
            json=["GET", key],
            timeout=10.0,
        )
        resp.raise_for_status()
        raw = resp.json().get("result")
        if not raw:
            return None
        if isinstance(raw, dict):
            return raw
        return json.loads(raw)

    def set_json(self, key: str, value: dict[str, Any]) -> None:
        if not self.enabled:
            return
        payload = json.dumps(value, ensure_ascii=False)
        resp = httpx.post(
            self.url,
            headers=self._headers(),
            json=["SET", key, payload],
            timeout=10.0,
        )
        resp.raise_for_status()
