from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from .affiliate import build_affiliate_comment
from .card_generator import generate_news_card
from .config import OUTPUT_DIR, STATE_DIR, Settings
from .facebook_client import FacebookClient
from .fetcher import NewsItem, fetch_fresh_football_news
from .insights import format_insights_report, refresh_insights_and_learn
from .kv_store import StateKV, create_kv
from .reels_generator import build_reel_video
from .scores import run_auto_scores
from .seeding import format_seeding_messages, generate_seeding_kit
from .state import PostState
from .tactics import (
    TACTICS_QUEUE_DIR,
    enqueue_tactic_note,
    list_queued_notes,
    mark_note_done,
    read_tactic_note,
    write_tactic_post,
)
from .writer import generate_idea_pitches, write_facebook_post


IDEA_TTL_SECONDS = 48 * 3600  # Ý tưởng có hiệu lực 48 giờ (tránh đăng tin thể thao đã nguội)
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

# Lịch trợ lý tự nhắc theo giờ Việt Nam: (slot_key, hour, minute, weekday_only_or_None, mô tả)
# weekday: 0=Thứ 2 ... 6=Chủ Nhật; None = mỗi ngày
DAILY_REMINDERS: list[tuple[str, int, int, int | None, str]] = [
    ("morning_ideas", 7, 30, None, "☀️ 07:30 mỗi ngày — Gửi 5 ý tưởng bài sáng để anh duyệt đăng"),
    ("noon_seeding", 11, 45, None, "🕛 11:45 mỗi ngày — Gửi bộ Seeding (3 comment dạo + 1 bài Group)"),
    ("evening_ideas", 19, 30, None, "🌆 19:30 mỗi ngày — Gửi 5 ý tưởng khung giờ vàng buổi tối"),
    ("tactic_wed", 20, 0, 2, "📚 20:00 Thứ 4 — Tự lấy 1 ghi chú NotebookLM trong hàng đợi viết bài Chiến Thuật"),
    ("tactic_sun", 20, 0, 6, "📚 20:00 Chủ Nhật — Tự lấy 1 ghi chú NotebookLM trong hàng đợi viết bài Chiến Thuật"),
    ("weekly_insights", 21, 0, 6, "📊 21:00 Chủ Nhật hàng tuần — Tổng kết Insights tuần & chủ đề thắng lớn"),
    ("silent_learn", 22, 0, None, "🧠 22:00 mỗi ngày — Âm thầm cập nhật dữ liệu học tối ưu (không nhắn làm phiền)"),
]


PENDING_KV_KEY = "daily_sports:telegram_pending"


class PendingStore:
    """Persists pending Telegram ideas and drafts so buttons keep working across restarts & serverless."""

    def __init__(self, path: Path | None = None, kv: StateKV | None = None) -> None:
        self._explicit_path = path is not None
        self.path = path or (STATE_DIR / "telegram_pending.json")
        self.kv = kv if kv is not None else (create_kv() if not self._explicit_path else StateKV())
        self.data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        data: dict[str, Any] | None = None
        if self.kv.enabled:
            data = self.kv.get_json(PENDING_KV_KEY)
        if data is None and self.path.exists():
            with self.path.open("r", encoding="utf-8") as f:
                data = json.load(f)
        if data is None:
            data = {}
        data.setdefault("ideas", {})
        data.setdefault("drafts", {})
        data.setdefault("last_update_id", 0)
        return data

    def save(self) -> None:
        if self.kv.enabled:
            self.kv.set_json(PENDING_KV_KEY, self.data)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)

    def _prune_expired(self) -> None:
        now = time.time()
        self.data["ideas"] = {
            k: v
            for k, v in self.data.get("ideas", {}).items()
            if (now - float(v.get("created_at", now))) <= IDEA_TTL_SECONDS
        }

    def put_idea(self, payload: dict[str, Any]) -> str:
        self.data = self._load()
        self._prune_expired()
        idea_id = uuid.uuid4().hex[:8]
        entry = dict(payload)
        entry.setdefault("created_at", time.time())
        self.data["ideas"][idea_id] = entry
        self.save()
        return idea_id

    def get_idea(self, idea_id: str) -> dict[str, Any] | None:
        self.data = self._load()
        idea = self.data["ideas"].get(idea_id)
        if not idea:
            return None
        if (time.time() - float(idea.get("created_at", time.time()))) > IDEA_TTL_SECONDS:
            self.data["ideas"].pop(idea_id, None)
            self.save()
            return None
        return idea

    def delete_idea(self, idea_id: str) -> None:
        self.data = self._load()
        self.data["ideas"].pop(idea_id, None)
        self.save()

    def put_draft(self, payload: dict[str, Any]) -> str:
        self.data = self._load()
        draft_id = uuid.uuid4().hex[:8]
        self.data["drafts"][draft_id] = payload
        self.save()
        return draft_id

    def get_draft(self, draft_id: str) -> dict[str, Any] | None:
        self.data = self._load()
        return self.data["drafts"].get(draft_id)

    def delete_draft(self, draft_id: str) -> None:
        self.data = self._load()
        self.data["drafts"].pop(draft_id, None)
        self.save()

    def set_last_update_id(self, offset: int) -> None:
        self.data = self._load()
        self.data["last_update_id"] = offset
        self.save()

    def was_reminder_sent(self, slot_key: str, date_str: str) -> bool:
        self.data = self._load()
        return self.data.get("reminders_sent", {}).get(slot_key) == date_str

    def mark_reminder_sent(self, slot_key: str, date_str: str) -> None:
        self.data = self._load()
        self.data.setdefault("reminders_sent", {})[slot_key] = date_str
        self.save()


class TelegramAPI:
    def __init__(self, bot_token: str) -> None:
        if not bot_token:
            raise ValueError("Thiếu TELEGRAM_BOT_TOKEN trong fb_football/.env.")
        self.base_url = f"https://api.telegram.org/bot{bot_token}"

    def _post(self, method: str, *, data: dict[str, Any] | None = None, files: Any = None, timeout: float = 30.0) -> dict[str, Any]:
        resp = httpx.post(f"{self.base_url}/{method}", data=data, files=files, timeout=timeout)
        if resp.is_error:
            raise RuntimeError(f"Telegram API error {resp.status_code}: {resp.text}")
        return resp.json()

    def get_updates(self, offset: int = 0, timeout: int = 25) -> list[dict[str, Any]]:
        resp = httpx.get(
            f"{self.base_url}/getUpdates",
            params={"offset": offset, "timeout": timeout, "allowed_updates": json.dumps(["message", "callback_query"])},
            timeout=timeout + 10,
        )
        if resp.is_error:
            raise RuntimeError(f"Telegram getUpdates error {resp.status_code}: {resp.text}")
        return resp.json().get("result", [])

    def send_message(
        self,
        chat_id: str | int,
        text: str,
        *,
        buttons: list[list[dict[str, str]]] | None = None,
    ) -> dict[str, Any]:
        safe_text = text if len(text) <= 4090 else text[:4087] + "..."
        payload: dict[str, Any] = {"chat_id": str(chat_id), "text": safe_text}
        if buttons:
            payload["reply_markup"] = json.dumps({"inline_keyboard": buttons})
        return self._post("sendMessage", data=payload)

    def send_photo(
        self,
        chat_id: str | int,
        photo_path: Path,
        caption: str,
        *,
        buttons: list[list[dict[str, str]]] | None = None,
    ) -> dict[str, Any]:
        # Telegram photo caption limit is 1024 chars
        safe_caption = caption if len(caption) <= 1000 else caption[:997] + "..."
        payload: dict[str, Any] = {"chat_id": str(chat_id), "caption": safe_caption}
        if buttons:
            payload["reply_markup"] = json.dumps({"inline_keyboard": buttons})
        with photo_path.open("rb") as f:
            return self._post("sendPhoto", data=payload, files={"photo": (photo_path.name, f, "image/png")}, timeout=45.0)

    def send_video(
        self,
        chat_id: str | int,
        video_path: Path,
        caption: str,
        *,
        buttons: list[list[dict[str, str]]] | None = None,
    ) -> dict[str, Any]:
        safe_caption = caption if len(caption) <= 1000 else caption[:997] + "..."
        payload: dict[str, Any] = {
            "chat_id": str(chat_id),
            "caption": safe_caption,
            "supports_streaming": "true",
        }
        if buttons:
            payload["reply_markup"] = json.dumps({"inline_keyboard": buttons})
        with video_path.open("rb") as f:
            return self._post("sendVideo", data=payload, files={"video": (video_path.name, f, "video/mp4")}, timeout=90.0)

    def answer_callback(self, callback_query_id: str, text: str = "") -> None:
        self._post("answerCallbackQuery", data={"callback_query_id": callback_query_id, "text": text})

    def clear_buttons(self, chat_id: str | int, message_id: int) -> None:
        try:
            self._post(
                "editMessageReplyMarkup",
                data={"chat_id": str(chat_id), "message_id": message_id, "reply_markup": json.dumps({"inline_keyboard": []})},
            )
        except Exception:
            pass

    def set_my_commands(self, commands: list[dict[str, str]]) -> None:
        try:
            self._post("setMyCommands", data={"commands": json.dumps(commands)})
        except Exception:
            pass

    def set_webhook(self, url: str, *, secret_token: str = "") -> dict[str, Any]:
        payload: dict[str, Any] = {
            "url": url,
            "allowed_updates": json.dumps(["message", "callback_query"]),
        }
        if secret_token:
            payload["secret_token"] = secret_token
        return self._post("setWebhook", data=payload)

    def delete_webhook(self, *, drop_pending_updates: bool = False) -> dict[str, Any]:
        return self._post("deleteWebhook", data={"drop_pending_updates": str(drop_pending_updates).lower()})

    def download_file_text(self, file_id: str) -> str:
        info = self._post("getFile", data={"file_id": file_id})
        file_path = info.get("result", {}).get("file_path")
        if not file_path:
            raise RuntimeError("Không lấy được đường dẫn file từ Telegram.")
        token = self.base_url.rsplit("/bot", 1)[-1]
        resp = httpx.get(f"https://api.telegram.org/file/bot{token}/{file_path}", timeout=20.0)
        resp.raise_for_status()
        return resp.text


class FootballApprovalBot:
    """2-stage approval workflow on Telegram: Ideas -> Draft (Card + Caption) -> Live Facebook Post."""

    def __init__(self, settings: Settings, store: PendingStore | None = None, state: PostState | None = None) -> None:
        self.settings = settings
        self.tg = TelegramAPI(settings.telegram_bot_token)
        self.store = store or PendingStore()
        self.state = state or PostState()

    def _is_authorized(self, chat_id: str | int) -> bool:
        if not self.settings.telegram_chat_id:
            return True
        return str(chat_id) == str(self.settings.telegram_chat_id)

    def send_idea_batch(self, chat_id: str | int, count: int = 5) -> int:
        self.tg.send_message(chat_id, f"🔍 Đang quét {count} tin bóng đá nước ngoài mới nhất để lên ý tưởng...")
        items = asyncio.run(fetch_fresh_football_news(self.state, limit=count))
        if not items:
            self.tg.send_message(chat_id, "Hiện chưa có tin bóng đá mới nào chưa xử lý.")
            return 0

        pitches = generate_idea_pitches(items, settings=self.settings)
        sent = 0
        for pitch in pitches:
            if pitch.index < 0 or pitch.index >= len(items):
                continue
            item = items[pitch.index]
            tone = pitch.recommended_tone if pitch.recommended_tone in {"70_sharp", "30_witty"} else "70_sharp"
            tone_label = "70% Sắc sảo" if tone == "70_sharp" else "30% Châm biếm tinh tế"

            idea_id = self.store.put_idea(
                {
                    "item": asdict(item),
                    "tone": tone,
                    "pitch_title": pitch.pitch_title,
                    "angle": pitch.angle,
                }
            )
            sent += 1
            msg = (
                f"💡 Ý TƯỞNG #{sent} [{tone_label}]\n"
                f"Tiêu đề: {pitch.pitch_title}\n\n"
                f"Góc khai thác: {pitch.angle}\n"
                f"Nguồn: {item.source} (hạn duyệt 48h)"
            )
            buttons = [
                [
                    {"text": "✅ Viết bài này", "callback_data": f"idea_ok:{idea_id}"},
                    {"text": "❌ Bỏ qua", "callback_data": f"idea_skip:{idea_id}"},
                ]
            ]
            self.tg.send_message(chat_id, msg, buttons=buttons)

        return sent

    def _produce_draft(self, chat_id: str | int, item_dict: dict[str, Any], tone: str) -> None:
        item = NewsItem(**item_dict)
        self.tg.send_message(chat_id, f"✍️ Đang viết bài hoàn chỉnh & xuất ảnh card cho tin từ {item.source}...")

        post = write_facebook_post(item, tone=tone, settings=self.settings)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        post_dir = OUTPUT_DIR / f"tg_{stamp}"
        card_path = generate_news_card(
            headline=post.headline,
            category_tag=post.category_tag,
            page_name=self.settings.page_name,
            source_name=item.source,
            output_path=post_dir / "card.png",
            card_style=post.card_style,
            quote_author=post.quote_author,
            stat_highlight=post.stat_highlight,
        )

        affiliate = build_affiliate_comment(
            keywords=post.affiliate_keywords,
            caption=post.caption,
            settings=self.settings,
        )

        draft_id = self.store.put_draft(
            {
                "item": item_dict,
                "tone": post.tone_used,
                "headline": post.headline,
                "category_tag": post.category_tag,
                "card_style": post.card_style,
                "quote_author": post.quote_author,
                "stat_highlight": post.stat_highlight,
                "caption": post.caption,
                "card_path": str(card_path),
                "affiliate_comment": affiliate.comment_text if affiliate else None,
                "affiliate_product": affiliate.product_name if affiliate else None,
            }
        )

        self.store.data = self.store._load()
        self.store.data["latest_draft_id"] = draft_id
        self.store.save()

        preview_caption = (
            f"📝 BẢN NHÁP [{post.tone_used}]\n\n"
            f"{post.caption}\n\n"
            f"❓ Anh có muốn đăng bài này lên {self.settings.page_name} không?"
        )
        if affiliate:
            preview_caption += f"\n🛒 [Comment Affiliate]: {affiliate.product_name}"

        buttons = [
            [
                {"text": "🚀 Đăng ngay", "callback_data": f"draft_pub:{draft_id}"},
                {"text": "🔄 Viết lại góc khác", "callback_data": f"draft_regen:{draft_id}"},
            ],
            [{"text": "🗑️ Hủy bài", "callback_data": f"draft_cancel:{draft_id}"}],
        ]
        if len(preview_caption) <= 1000:
            self.tg.send_photo(chat_id, card_path, preview_caption, buttons=buttons)
        else:
            # Telegram sendPhoto caption limit is 1024 chars; send card image + full text message so user sees the entire analysis
            self.tg.send_photo(
                chat_id,
                card_path,
                f"🖼️ Ảnh card — {post.category_tag} [{post.card_style}]\n📌 {post.headline}",
            )
            self.tg.send_message(chat_id, preview_caption, buttons=buttons)

    def produce_and_send_reel(self, chat_id: str | int) -> None:
        self.tg.send_message(chat_id, "🎬 Đang quét tin nóng nhất, thu giọng tiếng Việt & dựng video Facebook Reels 20s (chờ ~15-25 giây)...")
        items = asyncio.run(fetch_fresh_football_news(self.state, limit=1))
        if not items:
            self.tg.send_message(chat_id, "Hiện chưa có tin bóng đá mới nào để làm Reels.")
            return

        item = items[0]
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        work_dir = OUTPUT_DIR / f"reel_{stamp}"
        rendered = build_reel_video(item, settings=self.settings, work_dir=work_dir)

        reel_id = self.store.put_draft(
            {
                "type": "reel",
                "item": asdict(item),
                "video_path": str(rendered.video_path),
                "description": rendered.script.fb_description,
                "title": rendered.script.title,
            }
        )
        caption = (
            f"🎬 BẢN NHÁP REELS ({rendered.duration_seconds}s) — {rendered.script.title}\n\n"
            f"{rendered.script.fb_description}\n\n"
            f"❓ Anh xem thử video rồi bấm nút đăng lên Reels của {self.settings.page_name} nhé:"
        )
        buttons = [
            [
                {"text": "🚀 Đăng Reels lên FB", "callback_data": f"reel_pub:{reel_id}"},
                {"text": "🗑️ Hủy Reels", "callback_data": f"draft_cancel:{reel_id}"},
            ]
        ]
        self.tg.send_video(chat_id, rendered.video_path, caption, buttons=buttons)

    def produce_tactic_draft(self, chat_id: str | int, note_path: Path) -> None:
        note_text = read_tactic_note(note_path)
        if not note_text:
            self.tg.send_message(chat_id, "File ghi chú chiến thuật không còn tồn tại trong hàng đợi.")
            return

        self.tg.send_message(chat_id, f"📚 Đang biên tập bài Đọc Vị Chiến Thuật từ ghi chú `{note_path.name}`...")
        post = write_tactic_post(note_text, settings=self.settings)

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        post_dir = OUTPUT_DIR / f"tactic_{stamp}"
        card_path = generate_news_card(
            headline=post.headline,
            category_tag="ĐỌC VỊ CHIẾN THUẬT",
            page_name=self.settings.page_name,
            source_name="NotebookLM • Sách Chiến Thuật",
            output_path=post_dir / "card.png",
            card_style=post.card_style,
            quote_author=post.quote_author,
            stat_highlight=post.stat_highlight,
        )

        draft_id = self.store.put_draft(
            {
                "type": "tactic",
                "tactic_note_name": note_path.name,
                "tactic_note_path": str(note_path),
                "item": {
                    "title": post.headline,
                    "url": f"tactic://{note_path.name}",
                    "source": "NotebookLM Chiến Thuật",
                    "summary": "",
                    "published": "",
                },
                "tone": "70_sharp",
                "headline": post.headline,
                "category_tag": "ĐỌC VỊ CHIẾN THUẬT",
                "card_style": post.card_style,
                "quote_author": post.quote_author,
                "stat_highlight": post.stat_highlight,
                "caption": post.caption,
                "card_path": str(card_path),
                "affiliate_comment": None,
                "affiliate_product": None,
            }
        )
        preview_caption = (
            f"📚 BẢN NHÁP CHIẾN THUẬT [{post.card_style}]\n\n"
            f"{post.caption}\n\n"
            f"❓ Anh có muốn đăng bài này lên {self.settings.page_name} không?"
        )
        buttons = [
            [
                {"text": "🚀 Đăng ngay", "callback_data": f"draft_pub:{draft_id}"},
                {"text": "🗑️ Hủy bài", "callback_data": f"draft_cancel:{draft_id}"},
            ]
        ]
        if len(preview_caption) <= 1000:
            self.tg.send_photo(chat_id, card_path, preview_caption, buttons=buttons)
        else:
            # Telegram sendPhoto caption limit is 1024 chars; send card image + full text message so user sees the entire analysis
            self.tg.send_photo(
                chat_id,
                card_path,
                f"🖼️ Ảnh card — {post.category_tag} [{post.card_style}]\n📌 {post.headline}",
            )
            self.tg.send_message(chat_id, preview_caption, buttons=buttons)

    def _publish_draft(self, chat_id: str | int, draft_id: str, message_id: int | None = None) -> None:
        draft = self.store.get_draft(draft_id)
        if not draft:
            self.tg.send_message(chat_id, "Bản nháp không còn tồn tại hoặc đã đăng rồi ạ.")
            return
        fb = FacebookClient(self.settings)
        card_path = Path(draft["card_path"])
        if not card_path.exists():
            # Stateless serverless fallback (e.g. Vercel): re-render card PNG to OUTPUT_DIR
            source_name = draft.get("item", {}).get("source", self.settings.page_name)
            card_path = generate_news_card(
                headline=draft.get("headline", ""),
                category_tag=draft.get("category_tag", "BÓNG ĐÁ"),
                page_name=self.settings.page_name,
                source_name=source_name,
                output_path=OUTPUT_DIR / f"pub_{draft_id}.png",
                card_style=draft.get("card_style", "editorial"),
                quote_author=draft.get("quote_author", ""),
                stat_highlight=draft.get("stat_highlight", ""),
            )
        res = fb.publish_photo_post(image_path=card_path, caption=draft["caption"])
        post_id = res.get("post_id") or res.get("id")
        if draft.get("affiliate_comment") and post_id:
            fb.post_comment(post_id=post_id, message=draft["affiliate_comment"])

        item = draft["item"]
        self.state.record(
            url=item["url"],
            title=item["title"],
            source=item["source"],
            tone=draft["tone"],
            fb_post_id=post_id,
            dry_run=False,
        )
        tactic_ref = draft.get("tactic_note_name") or draft.get("tactic_note_path")
        if tactic_ref:
            mark_note_done(tactic_ref)
        self.store.delete_draft(draft_id)
        if message_id:
            self.tg.clear_buttons(chat_id, message_id)

        fb_link = ""
        if post_id and "_" in str(post_id):
            page_part, post_part = str(post_id).split("_", 1)
            fb_link = f"\n🔗 https://www.facebook.com/{page_part}/posts/{post_part}"
        self.tg.send_message(chat_id, f"🎉 Đã đăng thành công lên {self.settings.page_name}!{fb_link}")

    def _handle_callback(self, cb: dict[str, Any]) -> None:
        cb_id = cb["id"]
        data = cb.get("data", "")
        msg = cb.get("message", {})
        chat_id = msg.get("chat", {}).get("id")
        message_id = msg.get("message_id")

        if not chat_id or not self._is_authorized(chat_id):
            self.tg.answer_callback(cb_id, "Không có quyền thao tác.")
            return

        action, _, obj_id = data.partition(":")

        if action == "tactic_queue":
            if message_id:
                self.tg.clear_buttons(chat_id, message_id)
            queued = list_queued_notes()
            self.tg.answer_callback(cb_id, "Đã lưu vào hàng đợi!")
            self.tg.send_message(
                chat_id,
                f"📥 Đã lưu vào hàng đợi chiến thuật! Hiện có {len(queued)} ghi chú đang chờ tự động lên bài vào 20:00 Thứ 4 & Chủ Nhật.",
            )
            return

        if action == "tactic_now":
            note_path = TACTICS_QUEUE_DIR / obj_id
            if message_id:
                self.tg.clear_buttons(chat_id, message_id)
            self.tg.answer_callback(cb_id, "Đang biên tập bài chiến thuật...")
            try:
                self.produce_tactic_draft(chat_id, note_path)
            except Exception as exc:
                self.tg.send_message(chat_id, f"⚠️ Lỗi khi biên tập bài chiến thuật: {exc}")
            return

        if action == "ideas_more":
            self.tg.answer_callback(cb_id, "Đang tìm loạt ý tưởng mới...")
            try:
                self.send_idea_batch(chat_id, count=5)
            except Exception as exc:
                self.tg.send_message(chat_id, f"⚠️ Lỗi khi quét ý tưởng: {exc}")
            return

        if action == "idea_skip":
            idea = self.store.get_idea(obj_id)
            if idea:
                item = idea["item"]
                self.state.record(
                    url=item["url"],
                    title=item["title"],
                    source=item["source"],
                    tone="skipped",
                    fb_post_id=None,
                    dry_run=True,
                )
                self.store.delete_idea(obj_id)
            if message_id:
                self.tg.clear_buttons(chat_id, message_id)
            self.tg.answer_callback(cb_id, "Đã bỏ qua ý tưởng này.")
            return

        if action == "idea_ok":
            idea = self.store.get_idea(obj_id)
            if not idea:
                self.tg.answer_callback(cb_id, "Ý tưởng đã hết hạn (48h) hoặc đã xử lý.")
                self.tg.send_message(chat_id, "⏳ Ý tưởng này đã quá hạn 48h hoặc đã được xử lý rồi. Anh gõ /ideas để lấy tin mới nhé!")
                return
            self.store.delete_idea(obj_id)
            if message_id:
                self.tg.clear_buttons(chat_id, message_id)
            self.tg.answer_callback(cb_id, "Đang viết bài & tạo ảnh...")
            try:
                self._produce_draft(chat_id, idea["item"], idea["tone"])
            except Exception as exc:
                self.tg.send_message(chat_id, f"⚠️ Lỗi khi viết bài: {exc}")
            return

        if action == "draft_cancel":
            self.store.delete_draft(obj_id)
            if message_id:
                self.tg.clear_buttons(chat_id, message_id)
            self.tg.answer_callback(cb_id, "Đã hủy bản nháp.")
            self.tg.send_message(chat_id, "🗑️ Đã hủy bản nháp.")
            return

        if action == "draft_regen":
            draft = self.store.get_draft(obj_id)
            if not draft:
                self.tg.answer_callback(cb_id, "Bản nháp không còn tồn tại.")
                return
            self.store.delete_draft(obj_id)
            if message_id:
                self.tg.clear_buttons(chat_id, message_id)
            next_tone = "30_witty" if draft["tone"] == "70_sharp" else "70_sharp"
            self.tg.answer_callback(cb_id, "Đang viết lại góc khác...")
            try:
                self._produce_draft(chat_id, draft["item"], next_tone)
            except Exception as exc:
                self.tg.send_message(chat_id, f"⚠️ Lỗi khi viết lại: {exc}")
            return

        if action == "reel_pub":
            draft = self.store.get_draft(obj_id)
            if not draft:
                self.tg.answer_callback(cb_id, "Bản nháp Reels không còn tồn tại hoặc đã đăng.")
                return
            self.tg.answer_callback(cb_id, "Đang upload Reels lên Facebook...")
            try:
                fb = FacebookClient(self.settings)
                res = fb.publish_reel(
                    video_path=Path(draft["video_path"]),
                    description=draft["description"],
                )
                video_id = res.get("video_id")
                item = draft["item"]
                self.state.record(
                    url=item["url"],
                    title=item["title"],
                    source=item["source"],
                    tone="reel",
                    fb_post_id=str(video_id) if video_id else None,
                    dry_run=False,
                )
                self.store.delete_draft(obj_id)
                if message_id:
                    self.tg.clear_buttons(chat_id, message_id)
                reel_link = f"\n🔗 https://www.facebook.com/reel/{video_id}" if video_id else ""
                self.tg.send_message(chat_id, f"🎬🎉 Đã đăng Facebook Reels thành công lên {self.settings.page_name}!{reel_link}")
            except Exception as exc:
                self.tg.send_message(chat_id, f"⚠️ Đăng Facebook Reels thất bại: {exc}")
            return

        if action == "draft_pub":
            draft = self.store.get_draft(obj_id)
            if not draft:
                self.tg.answer_callback(cb_id, "Bản nháp không còn tồn tại hoặc đã đăng.")
                return
            self.tg.answer_callback(cb_id, "Đang đăng lên Facebook...")
            try:
                self._publish_draft(chat_id, obj_id, message_id=message_id)
            except Exception as exc:
                self.tg.send_message(chat_id, f"⚠️ Đăng Facebook thất bại: {exc}")
            return

    def _handle_message(self, message: dict[str, Any]) -> None:
        chat_id = message.get("chat", {}).get("id")
        text = (message.get("text") or "").strip()
        lower = text.lower()
        if not chat_id:
            return

        if lower.startswith("/myid"):
            self.tg.send_message(chat_id, f"Chat ID của anh là: {chat_id}")
            return

        if not self._is_authorized(chat_id):
            return

        # Support uploading .md / .txt tactical notes exported from NotebookLM directly to bot chat
        doc = message.get("document")
        if doc:
            fname = (doc.get("file_name") or "").lower()
            if fname.endswith((".md", ".txt")):
                try:
                    content = self.tg.download_file_text(doc["file_id"])
                    saved = enqueue_tactic_note(content, title_hint=Path(fname).stem)
                    self.tg.send_message(
                        chat_id,
                        f"📚 Đã nhận file ghi chú chiến thuật `{saved.name}`!\nAnh muốn làm gì tiếp?",
                        buttons=[
                            [
                                {"text": "✍️ Viết & duyệt đăng ngay", "callback_data": f"tactic_now:{saved.name}"},
                                {"text": "📥 Lưu hàng đợi (T4 & CN)", "callback_data": f"tactic_queue:{saved.name}"},
                            ]
                        ],
                    )
                except Exception as exc:
                    self.tg.send_message(chat_id, f"⚠️ Không đọc được file: {exc}")
                return

        if lower.startswith("/start") or lower.startswith("/help"):
            self.tg.send_message(
                chat_id,
                f"⚽ Bot biên tập Fanpage {self.settings.page_name}\n\n"
                "Các lệnh hỗ trợ:\n"
                "• /ideas — Quét 5 tin bóng đá mới nhất & gửi danh sách ý tưởng\n"
                "• /tactic <nội dung NotebookLM> — Nạp ghi chú chiến thuật (hoặc thả file .md/.txt)\n"
                "• /reels — Tự dựng video Facebook Reels 20s (ZeroTTS) duyệt 1 nút\n"
                "• /seeding — Soạn sẵn 3 mẫu comment dạo + link tìm FB + 1 bài Group\n"
                "• /insights — Đọc số liệu Page & tự học chủ đề kéo reach cao\n"
                "• /lich — Xem lịch trợ lý tự nhắc & tự đăng FT\n"
                "• /status — Xem thống kê bài đã đăng & tỷ lệ 70/30\n"
                "• /myid — Xem Telegram Chat ID",
            )
        elif lower.startswith("/tactic"):
            body = text[len("/tactic") :].strip()
            if not body:
                queued = list_queued_notes()
                q_list = "\n".join(f"• {p.name}" for p in queued[:8]) if queued else "(Trống)"
                self.tg.send_message(
                    chat_id,
                    f"📚 HÀNG ĐỢI CHIẾN THUẬT NOTEBOOKLM ({len(queued)} bài đang chờ):\n{q_list}\n\n"
                    "Cách nạp bài:\n"
                    "1. Copy đoạn phân tích từ NotebookLM rồi nhắn:\n   /tactic <dán nội dung vào đây>\n"
                    "2. Hoặc gửi thẳng file .md / .txt vào chat này!",
                )
                return
            saved = enqueue_tactic_note(body)
            self.tg.send_message(
                chat_id,
                f"📚 Đã nhận ghi chú chiến thuật ({len(body)} ký tự)!\nAnh muốn viết ngay hay lưu vào hàng đợi Thứ 4 & Chủ Nhật?",
                buttons=[
                    [
                        {"text": "✍️ Viết & duyệt đăng ngay", "callback_data": f"tactic_now:{saved.name}"},
                        {"text": "📥 Lưu hàng đợi (T4 & CN)", "callback_data": f"tactic_queue:{saved.name}"},
                    ]
                ],
            )
        elif lower.startswith("/reels"):
            try:
                self.produce_and_send_reel(chat_id)
            except Exception as exc:
                self.tg.send_message(chat_id, f"⚠️ Lỗi khi dựng Reels: {exc}")
        elif lower.startswith("/lich"):
            lines = [f"🗓️ LỊCH TRỢ LÝ TỰ NHẮC ({self.settings.page_name} — giờ VN):\n"]
            for _, _, _, _, desc in DAILY_REMINDERS:
                lines.append(f"• {desc}")
            lines.append("• ⚽ Tự động quét & đăng tỷ số FT trận cầu đinh mỗi 15 phút (không cần duyệt)")
            self.tg.send_message(chat_id, "\n".join(lines))
        elif lower.startswith("/ideas"):
            try:
                self.send_idea_batch(chat_id, count=5)
            except Exception as exc:
                self.tg.send_message(chat_id, f"⚠️ Lỗi khi quét ý tưởng: {exc}")
        elif lower.startswith("/seeding"):
            self.tg.send_message(chat_id, "🎯 Đang quét tin nóng VN & quốc tế để soạn bộ Comment dạo + Bài Group cho anh...")
            try:
                kit = generate_seeding_kit(self.settings, state=self.state)
                for m in format_seeding_messages(kit, self.settings.page_name):
                    self.tg.send_message(chat_id, m)
            except Exception as exc:
                self.tg.send_message(chat_id, f"⚠️ Lỗi khi soạn bộ seeding: {exc}")
        elif lower.startswith("/insights"):
            self.tg.send_message(chat_id, "📊 Đang lấy số liệu Insights từ Facebook & cập nhật trọng số ưu tiên...")
            try:
                page_info, learned = refresh_insights_and_learn(self.settings, state=self.state)
                self.tg.send_message(chat_id, format_insights_report(page_info, learned))
            except Exception as exc:
                self.tg.send_message(chat_id, f"⚠️ Lỗi khi đọc Insights: {exc}")
        elif lower.startswith("/status"):
            counts = self.state.data.get("tone_counts", {})
            sharp = counts.get("70_sharp", 0)
            witty = counts.get("30_witty", 0)
            aff = "BẬT" if self.settings.enable_affiliate else "TẮT (nuôi Page sạch)"
            self.tg.send_message(
                chat_id,
                f"📊 Trạng thái {self.settings.page_name}:\n"
                f"• Bài 70% Sắc sảo: {sharp}\n"
                f"• Bài 30% Châm biếm: {witty}\n"
                f"• Shopee Affiliate: {aff}",
            )

    def check_and_fire_reminders(self, now: datetime | None = None) -> list[str]:
        """Checks Vietnam local time and fires due daily assistant reminders (at most once per day)."""
        if not self.settings.telegram_chat_id:
            return []

        current = now or datetime.now(VN_TZ)
        today = current.strftime("%Y-%m-%d")
        chat_id = self.settings.telegram_chat_id
        fired: list[str] = []

        for slot_key, hour, minute, weekday_only, _ in DAILY_REMINDERS:
            if weekday_only is not None and current.weekday() != weekday_only:
                continue
            # Fire within a 10-minute window after scheduled time so we never spam late if restarted hours later
            scheduled_mins = hour * 60 + minute
            current_mins = current.hour * 60 + current.minute
            if not (scheduled_mins <= current_mins < scheduled_mins + 10):
                continue
            if self.store.was_reminder_sent(slot_key, today):
                continue

            self.store.mark_reminder_sent(slot_key, today)
            fired.append(slot_key)
            try:
                if slot_key == "morning_ideas":
                    self.tg.send_message(chat_id, f"☀️ Chào buổi sáng anh! Đến giờ lên bài sáng cho {self.settings.page_name} rồi:")
                    self.send_idea_batch(chat_id, count=5)
                elif slot_key == "noon_seeding":
                    self.tg.send_message(chat_id, "🕛 Nghỉ trưa rồi anh ơi! Em soạn sẵn bộ Comment dạo + Bài Group, anh tốn 2 phút thả kéo follow nhé:")
                    kit = generate_seeding_kit(self.settings, state=self.state)
                    for m in format_seeding_messages(kit, self.settings.page_name):
                        self.tg.send_message(chat_id, m)
                elif slot_key == "evening_ideas":
                    self.tg.send_message(chat_id, f"🌆 Khung giờ vàng buổi tối (19h30–21h)! Em gửi 5 ý tưởng mới nhất để anh chọn bài tối cho {self.settings.page_name}:")
                    self.send_idea_batch(chat_id, count=5)
                elif slot_key in {"tactic_wed", "tactic_sun"}:
                    queued = list_queued_notes()
                    if queued:
                        self.produce_tactic_draft(chat_id, queued[0])
                elif slot_key == "weekly_insights":
                    page_info, learned = refresh_insights_and_learn(self.settings, state=self.state)
                    self.tg.send_message(chat_id, "📊 TỔNG KẾT TUẦN — " + format_insights_report(page_info, learned))
                elif slot_key == "silent_learn":
                    refresh_insights_and_learn(self.settings, state=self.state)
            except Exception as exc:
                print(f"[WARN] Lỗi khi chạy nhắc lịch {slot_key}: {exc}")

        return fired

    def handle_update(self, upd: dict[str, Any]) -> None:
        """Handles a single Telegram update dict (used by both Vercel webhook and polling loop)."""
        if "callback_query" in upd:
            cb = upd["callback_query"]
            print(f"[CALLBACK] data={cb.get('data')} chat={cb.get('message', {}).get('chat', {}).get('id')}")
            self._handle_callback(cb)
        elif "message" in upd:
            msg = upd["message"]
            print(f"[MSG] text={msg.get('text')!r} chat={msg.get('chat', {}).get('id')}")
            self._handle_message(msg)

    def run_forever(self) -> None:
        self.tg.set_my_commands(
            [
                {"command": "ideas", "description": "Quét 5 tin mới & gửi ý tưởng duyệt"},
                {"command": "tactic", "description": "Nạp ghi chú chiến thuật từ NotebookLM"},
                {"command": "reels", "description": "Dựng video Facebook Reels 20s (ZeroTTS)"},
                {"command": "seeding", "description": "3 mẫu comment dạo + link tìm FB + 1 bài Group"},
                {"command": "insights", "description": "Xem số liệu Page & tự học chủ đề hot"},
                {"command": "lich", "description": "Xem lịch trợ lý tự nhắc & tự đăng FT"},
                {"command": "status", "description": "Xem thống kê bài đã đăng & tỷ lệ 70/30"},
                {"command": "help", "description": "Hướng dẫn toàn bộ lệnh của bot"},
            ]
        )
        print(f"🤖 Telegram Approval Bot đang chạy cho Page '{self.settings.page_name}' (nhắc lịch + tự đăng tỷ số FT 15p/lần)... (Ctrl+C để dừng)")
        offset = int(self.store.data.get("last_update_id", 0))
        last_score_check = 0.0
        while True:
            try:
                self.check_and_fire_reminders()
                if time.time() - last_score_check >= 900:  # Quét tỷ số FT mỗi 15 phút
                    last_score_check = time.time()
                    try:
                        run_auto_scores(
                            self.settings,
                            dry_run=False,
                            max_posts=2,
                            notify_telegram=self.tg.send_message,
                        )
                    except Exception as exc:
                        print(f"[WARN] Lỗi tự động quét tỷ số FT: {exc}")
                updates = self.tg.get_updates(offset=offset, timeout=25)
                for upd in updates:
                    offset = upd["update_id"] + 1
                    self.store.set_last_update_id(offset)
                    self.handle_update(upd)
            except KeyboardInterrupt:
                print("\nĐã dừng Telegram Bot.")
                break
            except Exception as exc:
                print(f"[WARN] Lỗi polling Telegram: {exc}")
                time.sleep(3)
