from __future__ import annotations

import json
import traceback
from http.server import BaseHTTPRequestHandler

from src.config import Settings
from src.kv_store import UpstashKV
from src.telegram_bot import FootballApprovalBot


class handler(BaseHTTPRequestHandler):
    """Vercel Serverless Function handling Telegram Bot Webhook updates."""

    def _send_json(self, status_code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        kv = UpstashKV()
        self._send_json(
            200,
            {
                "ok": True,
                "service": "daily-sports-telegram-webhook",
                "upstash_redis_enabled": kv.enabled,
            },
        )

    def do_POST(self) -> None:  # noqa: N802
        try:
            settings = Settings.load()

            # Verify Telegram secret token header if configured
            if settings.telegram_webhook_secret:
                got_secret = (self.headers.get("X-Telegram-Bot-Api-Secret-Token") or "").strip()
                if got_secret != settings.telegram_webhook_secret:
                    self._send_json(403, {"ok": False, "error": "Invalid webhook secret token"})
                    return

            content_len = int(self.headers.get("Content-Length") or "0")
            raw_body = self.rfile.read(content_len) if content_len > 0 else b"{}"
            update = json.loads(raw_body.decode("utf-8"))

            bot = FootballApprovalBot(settings)
            bot.handle_update(update)

            self._send_json(200, {"ok": True})
        except Exception as exc:
            traceback.print_exc()
            # Return 200 to prevent Telegram from retrying endlessly on non-transient errors
            self._send_json(200, {"ok": False, "error": str(exc)})
