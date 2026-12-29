from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path

from .affiliate import build_affiliate_comment
from .card_generator import generate_news_card
from .config import OUTPUT_DIR, Settings
from .facebook_client import FacebookClient, exchange_for_long_lived_page_token
from .fetcher import fetch_fresh_football_news
from .insights import format_insights_report, refresh_insights_and_learn
from .scores import run_auto_scores
from .seeding import format_seeding_messages, generate_seeding_kit
from .state import PostState
from .telegram_bot import FootballApprovalBot
from .writer import write_facebook_post


def cmd_run(*, dry_run_override: bool | None = None, limit_override: int | None = None) -> None:
    settings = Settings.load()
    dry_run = settings.dry_run if dry_run_override is None else dry_run_override
    max_posts = limit_override or settings.max_posts_per_run

    state = PostState()
    items = asyncio.run(fetch_fresh_football_news(state, limit=max_posts))
    if not items:
        print("Không có tin bóng đá mới nào chưa đăng.")
        return

    fb_client = None if dry_run else FacebookClient(settings)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    for idx, item in enumerate(items, start=1):
        tone = state.next_tone()
        print(f"[{idx}/{len(items)}] Đang biên tập ({tone}): {item.title} ({item.source})")

        post = write_facebook_post(item, tone=tone, settings=settings)

        post_dir = OUTPUT_DIR / f"{stamp}_{idx}"
        card_path = generate_news_card(
            headline=post.headline,
            category_tag=post.category_tag,
            page_name=settings.page_name,
            source_name=item.source,
            output_path=post_dir / "card.png",
            card_style=post.card_style,
            quote_author=post.quote_author,
            stat_highlight=post.stat_highlight,
        )

        affiliate = build_affiliate_comment(
            keywords=post.affiliate_keywords,
            caption=post.caption,
            settings=settings,
        )

        preview_data = {
            "source": item.source,
            "source_url": item.url,
            "tone_used": post.tone_used,
            "category_tag": post.category_tag,
            "headline": post.headline,
            "caption": post.caption,
            "card_path": str(card_path),
            "affiliate_enabled": settings.enable_affiliate,
            "affiliate_comment": affiliate.comment_text if affiliate else None,
        }
        (post_dir / "post.json").write_text(
            json.dumps(preview_data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        fb_post_id: str | None = None
        if dry_run:
            print(f"  [DRY-RUN] Đã xuất bài + ảnh vào: {post_dir}")
            print(f"  Headline: {post.headline}")
        else:
            assert fb_client is not None
            res = fb_client.publish_photo_post(image_path=card_path, caption=post.caption)
            fb_post_id = res.get("post_id") or res.get("id")
            print(f"  [LIVE] Đã đăng lên Facebook! post_id={fb_post_id}")
            if affiliate and fb_post_id:
                fb_client.post_comment(post_id=fb_post_id, message=affiliate.comment_text)
                print(f"  [AFFILIATE] Đã bình luận link sản phẩm: {affiliate.product_name}")

        if not dry_run:
            state.record(
                url=item.url,
                title=item.title,
                source=item.source,
                tone=post.tone_used,
                fb_post_id=fb_post_id,
                dry_run=False,
            )


def cmd_check_fb() -> None:
    settings = Settings.load()
    client = FacebookClient(settings)
    info = client.verify_page_token()
    print("Kết nối Facebook Page thành công:")
    print(json.dumps(info, ensure_ascii=False, indent=2))


def cmd_exchange_token(app_id: str, app_secret: str, short_token: str) -> None:
    settings = Settings.load()
    pages = exchange_for_long_lived_page_token(
        app_id=app_id,
        app_secret=app_secret,
        short_lived_user_token=short_token,
        api_version=settings.fb_api_version,
    )
    if not pages:
        print("Không tìm thấy Fanpage nào gắn với tài khoản này.")
        return
    print("Danh sách Page & Long-lived Page Access Token:")
    for p in pages:
        print(f"- Name: {p.get('name')}")
        print(f"  FB_PAGE_ID={p.get('id')}")
        print(f"  FB_PAGE_ACCESS_TOKEN={p.get('access_token')}\n")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Hệ thống tự động quét tin & đăng Fanpage bóng đá 70/30")
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="Quét tin mới, biên tập, tạo ảnh và đăng (hoặc dry-run)")
    run_p.add_argument("--dry-run", action="store_true", help="Chỉ xuất ra output/, không đăng lên Facebook")
    run_p.add_argument("--live", action="store_true", help="Đăng thật lên Facebook Page")
    run_p.add_argument("--limit", type=int, default=None, help="Số bài tối đa mỗi lần chạy")

    sub.add_parser("check-fb", help="Kiểm tra FB_PAGE_ID và FB_PAGE_ACCESS_TOKEN")

    ex_p = sub.add_parser("exchange-token", help="Đổi User Token ngắn hạn sang Page Token dài hạn")
    ex_p.add_argument("--app-id", required=True)
    ex_p.add_argument("--app-secret", required=True)
    ex_p.add_argument("--short-token", required=True)

    sub.add_parser("telegram-bot", help="Chạy Telegram bot duyệt 2 vòng (Ý tưởng -> Bài viết -> Đăng FB)")

    ideas_p = sub.add_parser("send-ideas", help="Quét tin và bắn ngay loạt ý tưởng vào Telegram")
    ideas_p.add_argument("--count", type=int, default=5, help="Số ý tưởng muốn gửi (mặc định 5)")

    sub.add_parser("insights", help="Đọc Facebook Insights & cập nhật trọng số học tối ưu chủ đề")
    sub.add_parser("seeding", help="Soạn bộ 3 mẫu comment dạo + 1 bài đăng Group gửi vào Telegram")
    sub.add_parser("reels", help="Tự dựng 1 video Facebook Reels 20s và gửi Telegram duyệt 1 nút")

    scores_p = sub.add_parser("auto-scores", help="Quét & tự động đăng tỷ số FT các trận cầu đinh")
    scores_p.add_argument("--dry-run", action="store_true", help="Chỉ vẽ Scoreboard Card thử, chưa đăng FB")
    scores_p.add_argument("--limit", type=int, default=2, help="Số trận tối đa mỗi lượt")

    wh_p = sub.add_parser("set-webhook", help="Đăng ký URL Webhook Telegram (dùng cho Vercel)")
    wh_p.add_argument("--url", required=True, help="VD: https://daily-sports.vercel.app/api/telegram")
    wh_p.add_argument("--delete", action="store_true", help="Xóa webhook để quay về chế độ polling local")

    return parser


def main() -> None:
    args = build_parser().parse_args()
    if args.command == "run":
        dry_override = True if args.dry_run else (False if args.live else None)
        cmd_run(dry_run_override=dry_override, limit_override=args.limit)
    elif args.command == "check-fb":
        cmd_check_fb()
    elif args.command == "exchange-token":
        cmd_exchange_token(args.app_id, args.app_secret, args.short_token)
    elif args.command == "telegram-bot":
        settings = Settings.load()
        FootballApprovalBot(settings).run_forever()
    elif args.command == "send-ideas":
        settings = Settings.load()
        if not settings.telegram_chat_id:
            raise ValueError("Thiếu TELEGRAM_CHAT_ID trong fb_football/.env.")
        sent = FootballApprovalBot(settings).send_idea_batch(settings.telegram_chat_id, count=args.count)
        print(f"Đã gửi {sent} ý tưởng tới Telegram chat {settings.telegram_chat_id}.")
    elif args.command == "insights":
        settings = Settings.load()
        page_info, learned = refresh_insights_and_learn(settings)
        print(format_insights_report(page_info, learned))
    elif args.command == "seeding":
        settings = Settings.load()
        kit = generate_seeding_kit(settings)
        msgs = format_seeding_messages(kit, settings.page_name)
        if settings.telegram_bot_token and settings.telegram_chat_id:
            bot = FootballApprovalBot(settings)
            for m in msgs:
                bot.tg.send_message(settings.telegram_chat_id, m)
            print("Đã gửi bộ Seeding (Comment dạo + Bài Group) tới Telegram.")
        else:
            for m in msgs:
                print(m + "\n" + "-" * 40)
    elif args.command == "reels":
        settings = Settings.load()
        if not settings.telegram_chat_id:
            raise ValueError("Thiếu TELEGRAM_CHAT_ID trong fb_football/.env.")
        FootballApprovalBot(settings).produce_and_send_reel(settings.telegram_chat_id)
        print("Đã dựng xong Reels và gửi tới Telegram để duyệt.")
    elif args.command == "auto-scores":
        settings = Settings.load()
        notifier = FootballApprovalBot(settings).tg.send_message if (not args.dry_run and settings.telegram_bot_token) else None
        results = run_auto_scores(settings, dry_run=args.dry_run, max_posts=args.limit, notify_telegram=notifier)
        if not results:
            print("Chưa có trận cầu đinh mới kết thúc (FT).")
        for r in results:
            print(f"- {r['label']} | dry_run={r['dry_run']} | card={r['card_path']} | post_id={r['fb_post_id']}")
    elif args.command == "set-webhook":
        settings = Settings.load()
        bot = FootballApprovalBot(settings)
        if args.delete:
            res = bot.tg.delete_webhook()
            print("Đã xóa Telegram webhook:", json.dumps(res, ensure_ascii=False))
        else:
            res = bot.tg.set_webhook(args.url, secret_token=settings.telegram_webhook_secret)
            print("Đã đăng ký Telegram webhook:", json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
