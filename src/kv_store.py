from __future__ import annotations

import json
import os
from typing import Any

import httpx


class StateKV:
    """Base interface for key-value JSON state storage."""

    backend_name: str = "local"

    @property
    def enabled(self) -> bool:
        return False

    def get_json(self, key: str) -> dict[str, Any] | None:
        return None

    def set_json(self, key: str, value: dict[str, Any]) -> None:
        return None


class PostgresKV(StateKV):
    """Neon / Postgres JSONB key-value store (auto-creates `kv_store` table)."""

    backend_name: str = "postgres"

    def __init__(self, database_url: str | None = None) -> None:
        self.database_url = (
            database_url
            or os.getenv("DATABASE_URL", "")
            or os.getenv("POSTGRES_URL", "")
        ).strip()
        self._table_ready = False

    @property
    def enabled(self) -> bool:
        return bool(self.database_url)

    def _connect(self):
        import psycopg2

        return psycopg2.connect(self.database_url, connect_timeout=10)

    def _ensure_table(self, cur) -> None:
        if self._table_ready:
            return
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS kv_store (
                key TEXT PRIMARY KEY,
                value JSONB NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        self._table_ready = True

    def get_json(self, key: str) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        with self._connect() as conn:
            with conn.cursor() as cur:
                self._ensure_table(cur)
                cur.execute("SELECT value FROM kv_store WHERE key = %s", (key,))
                row = cur.fetchone()
                if not row:
                    return None
                val = row[0]
                return val if isinstance(val, dict) else json.loads(val)

    def set_json(self, key: str, value: dict[str, Any]) -> None:
        if not self.enabled:
            return
        payload = json.dumps(value, ensure_ascii=False)
        with self._connect() as conn:
            with conn.cursor() as cur:
                self._ensure_table(cur)
                cur.execute(
                    """
                    INSERT INTO kv_store (key, value, updated_at)
                    VALUES (%s, %s::jsonb, NOW())
                    ON CONFLICT (key)
                    DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()
                    """,
                    (key, payload),
                )
            conn.commit()


class UpstashKV(StateKV):
    """Minimal zero-dependency Upstash Redis REST client using httpx."""

    backend_name: str = "upstash"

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


def create_kv() -> StateKV:
    """Auto-selects storage backend: Neon Postgres (DATABASE_URL/POSTGRES_URL) -> Upstash Redis -> Local JSON."""
    pg = PostgresKV()
    if pg.enabled:
        return pg
    upstash = UpstashKV()
    if upstash.enabled:
        return upstash
    return StateKV()
