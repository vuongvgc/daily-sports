from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from .config import Settings


class FacebookClient:
    def __init__(self, settings: Settings) -> None:
        self.page_id = settings.fb_page_id
        self.token = settings.fb_page_access_token
        self.base_url = f"https://graph.facebook.com/{settings.fb_api_version}"

    def _require_credentials(self) -> None:
        if not self.page_id or not self.token:
            raise ValueError(
                "Thiếu FB_PAGE_ID hoặc FB_PAGE_ACCESS_TOKEN trong fb_football/.env."
            )

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def verify_page_token(self) -> dict[str, Any]:
        self._require_credentials()
        resp = httpx.get(
            f"{self.base_url}/{self.page_id}",
            params={"fields": "id,name,fan_count"},
            headers=self._auth_headers(),
            timeout=15.0,
        )
        if resp.is_error:
            raise RuntimeError(f"Facebook API error {resp.status_code}: {resp.text}")
        return resp.json()

    def publish_photo_post(self, *, image_path: Path, caption: str) -> dict[str, Any]:
        self._require_credentials()
        with image_path.open("rb") as img_file:
            resp = httpx.post(
                f"{self.base_url}/{self.page_id}/photos",
                data={"caption": caption},
                headers=self._auth_headers(),
                files={"source": (image_path.name, img_file, "image/png")},
                timeout=30.0,
            )
        if resp.is_error:
            raise RuntimeError(f"Facebook API error {resp.status_code}: {resp.text}")
        return resp.json()

    def publish_text_post(self, *, message: str) -> dict[str, Any]:
        self._require_credentials()
        resp = httpx.post(
            f"{self.base_url}/{self.page_id}/feed",
            data={"message": message},
            headers=self._auth_headers(),
            timeout=20.0,
        )
        if resp.is_error:
            raise RuntimeError(f"Facebook API error {resp.status_code}: {resp.text}")
        return resp.json()

    def post_comment(self, *, post_id: str, message: str) -> dict[str, Any]:
        self._require_credentials()
        resp = httpx.post(
            f"{self.base_url}/{post_id}/comments",
            data={"message": message},
            headers=self._auth_headers(),
            timeout=20.0,
        )
        if resp.is_error:
            raise RuntimeError(f"Facebook API error {resp.status_code}: {resp.text}")
        return resp.json()

    def publish_reel(self, *, video_path: Path, description: str) -> dict[str, Any]:
        """Publishes a vertical MP4 via the official 3-step Meta Facebook Reels API."""
        self._require_credentials()
        file_bytes = video_path.read_bytes()

        # Step 1: Initialize upload session
        r1 = httpx.post(
            f"{self.base_url}/{self.page_id}/video_reels",
            data={"upload_phase": "start"},
            headers=self._auth_headers(),
            timeout=20.0,
        )
        if r1.is_error:
            raise RuntimeError(f"Reels start error {r1.status_code}: {r1.text}")
        start_data = r1.json()
        video_id = start_data["video_id"]
        upload_url = start_data["upload_url"]

        # Step 2: Upload binary MP4
        r2 = httpx.post(
            upload_url,
            content=file_bytes,
            headers={
                "Authorization": f"OAuth {self.token}",
                "offset": "0",
                "file_size": str(len(file_bytes)),
                "Content-Type": "application/octet-stream",
            },
            timeout=90.0,
        )
        if r2.is_error:
            raise RuntimeError(f"Reels upload error {r2.status_code}: {r2.text}")

        # Step 3: Publish Reel
        r3 = httpx.post(
            f"{self.base_url}/{self.page_id}/video_reels",
            data={
                "upload_phase": "finish",
                "video_id": video_id,
                "video_state": "PUBLISHED",
                "description": description,
            },
            headers=self._auth_headers(),
            timeout=30.0,
        )
        if r3.is_error:
            raise RuntimeError(f"Reels finish error {r3.status_code}: {r3.text}")
        result = r3.json()
        result["video_id"] = video_id
        return result


def exchange_for_long_lived_page_token(
    *,
    app_id: str,
    app_secret: str,
    short_lived_user_token: str,
    api_version: str = "v21.0",
) -> list[dict[str, Any]]:
    """Exchanges a short-lived User Token for a long-lived User Token, then lists never-expiring Page Tokens."""
    base = f"https://graph.facebook.com/{api_version}"
    r1 = httpx.get(
        f"{base}/oauth/access_token",
        params={
            "grant_type": "fb_exchange_token",
            "client_id": app_id,
            "client_secret": app_secret,
            "fb_exchange_token": short_lived_user_token,
        },
        timeout=15.0,
    )
    r1.raise_for_status()
    long_user_token = r1.json()["access_token"]

    r2 = httpx.get(
        f"{base}/me/accounts",
        params={"fields": "id,name,access_token", "access_token": long_user_token},
        timeout=15.0,
    )
    r2.raise_for_status()
    return r2.json().get("data", [])
