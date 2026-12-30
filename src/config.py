from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

BASE_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BASE_DIR.parent
CONFIG_DIR = BASE_DIR / "config"
_IS_VERCEL = bool(os.getenv("VERCEL"))
STATE_DIR = Path("/tmp/daily_sports_state") if _IS_VERCEL else (BASE_DIR / "state")
OUTPUT_DIR = Path("/tmp/daily_sports_output") if _IS_VERCEL else (BASE_DIR / "output")
TACTICS_DIR = Path("/tmp/daily_sports_tactics") if _IS_VERCEL else (BASE_DIR / "tactics_queue")


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    page_name: str
    fb_page_id: str
    fb_page_access_token: str
    fb_api_version: str
    gemini_api_key: str
    gemini_model: str
    dry_run: bool
    max_posts_per_run: int
    enable_affiliate: bool
    shopee_affiliate_mode: str
    shopee_app_id: str
    shopee_secret: str
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_webhook_secret: str = ""
    upstash_redis_rest_url: str = ""
    upstash_redis_rest_token: str = ""

    @classmethod
    def load(cls, env_path: Path | None = None) -> "Settings":
        # Merge root .env first, then fb_football/.env (non-empty values take precedence), then process env
        merged: dict[str, str] = {}
        root_env = REPO_ROOT / ".env"
        if root_env.exists():
            for k, v in dotenv_values(root_env).items():
                if v:
                    merged[k] = v

        local_env = env_path or (BASE_DIR / ".env")
        if local_env.exists():
            for k, v in dotenv_values(local_env).items():
                if v:
                    merged[k] = v

        def get(key: str, default: str = "") -> str:
            env_val = os.getenv(key)
            if env_val:
                return env_val.strip()
            return merged.get(key, default).strip()

        return cls(
            page_name=get("PAGE_NAME", "Đọc Vị Bóng Đá"),
            fb_page_id=get("FB_PAGE_ID"),
            fb_page_access_token=get("FB_PAGE_ACCESS_TOKEN"),
            fb_api_version=get("FB_API_VERSION", "v21.0"),
            gemini_api_key=get("GEMINI_API_KEY"),
            gemini_model=get("GEMINI_MODEL", "gemini-3.5-flash-lite"),
            dry_run=_as_bool(get("DRY_RUN", "true"), default=True),
            max_posts_per_run=max(1, int(get("MAX_POSTS_PER_RUN", "1"))),
            enable_affiliate=_as_bool(get("ENABLE_AFFILIATE", "false"), default=False),
            shopee_affiliate_mode=get("SHOPEE_AFFILIATE_MODE", "local").lower(),
            shopee_app_id=get("SHOPEE_APP_ID"),
            shopee_secret=get("SHOPEE_SECRET"),
            telegram_bot_token=get("TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=get("TELEGRAM_CHAT_ID"),
            telegram_webhook_secret=get("TELEGRAM_WEBHOOK_SECRET"),
            upstash_redis_rest_url=get("UPSTASH_REDIS_REST_URL"),
            upstash_redis_rest_token=get("UPSTASH_REDIS_REST_TOKEN"),
        )
