from __future__ import annotations

from pathlib import Path

from src.affiliate import build_affiliate_comment, match_local_product
from src.card_generator import generate_news_card
from src.config import Settings
from src.insights import compute_learning_from_posts
from src.reels_generator import _render_reel_slide
from src.scores import FinishedMatch, _is_big_club_match, generate_scoreboard_card
from src.state import PostState
from src.kv_store import StateKV
from src.tactics import enqueue_tactic_note, list_queued_notes, mark_note_done, read_tactic_note
from src.telegram_bot import PendingStore


def _dummy_settings(*, enable_affiliate: bool = False) -> Settings:
    return Settings(
        page_name="Đọc Vị Bóng Đá",
        fb_page_id="123456",
        fb_page_access_token="token",
        fb_api_version="v21.0",
        gemini_api_key="test",
        gemini_model="gemini-3.5-flash-lite",
        dry_run=True,
        max_posts_per_run=1,
        enable_affiliate=enable_affiliate,
        shopee_affiliate_mode="local",
        shopee_app_id="",
        shopee_secret="",
    )


def test_state_dedup_and_70_30_ratio(tmp_path: Path) -> None:
    state = PostState(tmp_path / "posted.json")
    assert state.next_tone() == "70_sharp"

    state.record(url="https://example.com/1", title="Arsenal draw 1-1", source="Sky", tone="70_sharp")
    assert state.is_posted("https://example.com/1", "other")
    assert state.is_posted("https://example.com/other", "Arsenal draw 1-1!")
    assert state.next_tone() == "70_sharp"

    state.record(url="https://example.com/2", title="Man United win 2-0", source="BBC", tone="70_sharp")
    # After 2 sharp posts, 3rd post should switch to witty to track ~70/30
    assert state.next_tone() == "30_witty"


def test_card_generator_creates_png(tmp_path: Path) -> None:
    out_ed = generate_news_card(
        headline="Thắng 2-0 chưa phải lúc thở phào của Man United",
        category_tag="Ngoại hạng Anh",
        page_name="Đọc Vị Bóng Đá",
        source_name="Sky Sports Football",
        output_path=tmp_path / "card_editorial.png",
        card_style="editorial",
    )
    out_quote = generate_news_card(
        headline="Chiến thắng này không che được lỗ hổng ở hàng thủ",
        category_tag="Ngoại hạng Anh",
        page_name="Đọc Vị Bóng Đá",
        source_name="Sky Sports Football",
        output_path=tmp_path / "card_quote.png",
        card_style="quote",
        quote_author="Gary Neville",
    )
    out_stat = generate_news_card(
        headline="Số đại diện Ngoại hạng Anh còn sót lại trong Top 10 thế giới",
        category_tag="Bóng đá châu Âu",
        page_name="Đọc Vị Bóng Đá",
        source_name="The Guardian",
        output_path=tmp_path / "card_stat.png",
        card_style="stat",
        stat_highlight="DUY NHẤT 1",
    )
    for out in (out_ed, out_quote, out_stat):
        assert out.exists()
        assert out.stat().st_size > 10_000


def test_affiliate_disabled_by_default() -> None:
    res = build_affiliate_comment(
        keywords=["thủ môn", "Donnarumma"],
        caption="Thủ môn Man City lại có pha xử lý thót tim",
        settings=_dummy_settings(enable_affiliate=False),
    )
    assert res is None


def test_affiliate_local_match_when_enabled() -> None:
    res = build_affiliate_comment(
        keywords=["thủ môn", "Donnarumma"],
        caption="Thủ môn Man City lại có pha xử lý thót tim",
        settings=_dummy_settings(enable_affiliate=True),
    )
    assert res is not None
    assert "găng tay" in res.product_name.lower()
    assert "shopee.vn" in res.comment_text


def test_local_product_no_match_returns_none() -> None:
    assert match_local_product(["không khớp gì cả"], "nội dung không liên quan") is None


def test_telegram_pending_store_roundtrip(tmp_path: Path) -> None:
    store = PendingStore(tmp_path / "pending.json")
    idea_id = store.put_idea({"pitch_title": "Test pitch", "tone": "70_sharp"})
    assert store.get_idea(idea_id)["pitch_title"] == "Test pitch"
    store.delete_idea(idea_id)
    assert store.get_idea(idea_id) is None

    draft_id = store.put_draft({"headline": "Test headline", "tone": "30_witty"})
    reloaded = PendingStore(tmp_path / "pending.json")
    assert reloaded.get_draft(draft_id)["headline"] == "Test headline"

    # Multi-process safety: updating last_update_id on one instance must not wipe ideas written by another
    bot_store = PendingStore(tmp_path / "pending.json")
    cli_store = PendingStore(tmp_path / "pending.json")
    new_idea_id = cli_store.put_idea({"pitch_title": "Cross-process idea", "tone": "70_sharp"})
    bot_store.set_last_update_id(999)
    assert bot_store.get_idea(new_idea_id)["pitch_title"] == "Cross-process idea"


def test_insights_learning_boosts_winning_keywords(tmp_path: Path) -> None:
    state = PostState(tmp_path / "posted.json")
    state.record(
        url="https://example.com/arsenal",
        title="Arsenal title race",
        source="Sky",
        tone="70_sharp",
        fb_post_id="123_1",
    )
    posts = [
        {
            "post_id": "123_1",
            "message_preview": "Arsenal tự đánh rơi nhịp đua",
            "full_message": "Arsenal tự đánh rơi nhịp đua Ngoại hạng Anh",
            "reach": 500,
            "likes": 40,
            "comments": 15,
            "shares": 5,
            "score": 135.0,
        }
    ]
    learned = compute_learning_from_posts(
        posts,
        state=state,
        tracked_keywords=["arsenal", "chelsea"],
    )
    assert "arsenal" in learned["keyword_boosts"]
    assert learned["keyword_boosts"]["arsenal"] == 5.0
    assert "chelsea" not in learned["keyword_boosts"]
    assert learned["tone_avg"]["70_sharp"] == 135.0


def test_reel_slide_renderer_creates_vertical_png(tmp_path: Path) -> None:
    out = _render_reel_slide(
        category_tag="Ngoại hạng Anh",
        title="Harry Kane số một thế giới",
        scene_text="Tiền bạc không còn là bảo chứng tuyệt đối cho Ngoại hạng Anh.",
        scene_index=0,
        total_scenes=4,
        page_name="Đọc Vị Bóng Đá",
        source_name="The Guardian",
        output_path=tmp_path / "slide_0.png",
    )
    assert out.exists()
    assert out.stat().st_size > 15_000


def test_scoreboard_card_and_big_club_filter(tmp_path: Path) -> None:
    assert _is_big_club_match("Crystal Palace", "Arsenal")
    assert not _is_big_club_match("Burnley", "Luton Town")

    match = FinishedMatch(
        event_id="999",
        league="English Premier League",
        league_vn="NGOẠI HẠNG ANH",
        home_team="Crystal Palace",
        away_team="Arsenal",
        home_score=1,
        away_score=1,
        date_event="2026-12-27",
        status="FT",
    )
    out = generate_scoreboard_card(
        match,
        tagline="PHÁO THỦ ĐÁNH RƠI 2 ĐIỂM QUÝ GIÁ",
        page_name="Đọc Vị Bóng Đá",
        output_path=tmp_path / "scoreboard.png",
    )
    assert out.exists()
    assert out.stat().st_size > 15_000


def test_tactics_queue_fifo_and_done(tmp_path: Path) -> None:
    qdir = tmp_path / "tactics_queue"
    p1 = enqueue_tactic_note("Gegenpressing từ sách Inverting the Pyramid", title_hint="01_gegenpressing", queue_dir=qdir)
    p2 = enqueue_tactic_note("Inverted Fullback của Pep Guardiola", title_hint="02_inverted_fb", queue_dir=qdir)
    queued = list_queued_notes(qdir)
    assert len(queued) == 2
    assert queued[0].name == p1.name

    moved = mark_note_done(p1)
    assert moved.exists()
    assert not p1.exists()
    assert len(list_queued_notes(qdir)) == 1
    assert list_queued_notes(qdir)[0].name == p2.name


class _MemoryKV(StateKV):
    backend_name = "memory"

    def __init__(self) -> None:
        self._store: dict[str, dict] = {}

    @property
    def enabled(self) -> bool:
        return True

    def get_json(self, key: str):
        return self._store.get(key)

    def set_json(self, key: str, value: dict) -> None:
        self._store[key] = value


def test_tactics_queue_kv_persistence() -> None:
    kv = _MemoryKV()
    p1 = enqueue_tactic_note(
        "Mắt xích yếu nhất trong bóng đá hiện đại",
        title_hint="mat-xich-yeu-nhat-trong-bong-da-sieu-dai-ten-file",
        kv=kv,
    )
    # Callback data must fit Telegram's 64-byte limit
    assert len(f"tactic_queue:{p1.name}".encode("utf-8")) <= 64
    assert len(f"tactic_now:{p1.name}".encode("utf-8")) <= 64

    queued = list_queued_notes(kv=kv)
    assert len(queued) == 1
    assert queued[0].name == p1.name
    assert "Mắt xích yếu nhất" in (read_tactic_note(p1, kv=kv) or "")

    mark_note_done(p1, kv=kv)
    assert list_queued_notes(kv=kv) == []
    assert read_tactic_note(p1, kv=kv) is None
