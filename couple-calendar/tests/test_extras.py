"""リマインド・カレンダー画像・メール送信・Web 検索の追加機能のテスト。"""

from __future__ import annotations

import io
import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from linebot.v3.messaging import ImageMessage, TextMessage
from PIL import Image

from couple_calendar import calimage
from couple_calendar.concierge import Concierge
from couple_calendar.extras import Extras, MediaStore, Turn, build_extra_tools, current_turn
from couple_calendar.gcal import CalendarError
from couple_calendar.line_app import LineBot, _compose, create_app
from couple_calendar.reminders import ReminderBook
from couple_calendar.store import MemoryStore

from .conftest import TZ
from .test_concierge import FakeAnthropic, _message


class FakeMailer:
    address = "taro@gmail.example"

    def __init__(self):
        self.sent: list[dict] = []

    def send(self, to, subject, body, cc=None):
        self.sent.append({"to": to, "subject": subject, "body": body, "cc": cc})


@pytest.fixture
def extras(settings, calendar):
    store = MemoryStore()
    return Extras(
        settings, calendar, store, ReminderBook(store, "Asia/Tokyo"),
        media=MediaStore(store, "https://bot.example.com"), mailer=FakeMailer(),
    )


@pytest.fixture
def tools(extras):
    return {fn.__name__: fn for fn in build_extra_tools(extras)}


def in_turn(turn: Turn, fn, *args, **kwargs):
    token = current_turn.set(turn)
    try:
        return json.loads(fn(*args, **kwargs))
    finally:
        current_turn.reset(token)


TARO_TURN = dict(chat_id="G1", speaker_key="member1", speaker_name="たろう")


# ---------------------------------------------------------------- リマインド


def test_reminder_book_takes_only_due_items_once():
    book = ReminderBook(MemoryStore(), "Asia/Tokyo")
    base = datetime(2026, 11, 16, 8, 0, tzinfo=TZ)
    book.add(to="G1", chat_id="G1", when=base + timedelta(minutes=30), message="later", created_by="たろう")
    book.add(to="G1", chat_id="G1", when=base + timedelta(minutes=5), message="soon", created_by="たろう")
    assert book.take_due(base) == []
    assert [r["message"] for r in book.take_due(base + timedelta(minutes=5))] == ["soon"]
    assert book.take_due(base + timedelta(minutes=5)) == []
    assert [r["message"] for r in book.list("G1")] == ["later"]


def test_create_list_cancel_reminder(tools, extras):
    turn = Turn(**TARO_TURN)
    r = in_turn(turn, tools["create_reminder"], "2026-11-17T07:00", "燃えるごみの日です")
    assert r["weekday"] == "火" and r["to"] == "このトーク"
    listed = in_turn(turn, tools["list_reminders"])
    assert [x["message"] for x in listed["reminders"]] == ["燃えるごみの日です"]
    # 別のトークからは見えない・消せない
    other = Turn(chat_id="U_hana", speaker_key="member2", speaker_name="はなこ")
    assert in_turn(other, tools["list_reminders"])["count"] == 0
    with pytest.raises(CalendarError):
        in_turn(other, tools["cancel_reminder"], r["id"])
    assert in_turn(turn, tools["cancel_reminder"], r["id"])["ok"]
    assert in_turn(turn, tools["list_reminders"])["count"] == 0


def test_reminder_to_member_goes_to_their_direct_chat(tools, extras):
    in_turn(Turn(**TARO_TURN), tools["create_reminder"], "2026-11-16T18:00", "牛乳を買って", to="はなこ")
    [due] = extras.reminders.take_due(datetime(2026, 11, 16, 18, 0, tzinfo=TZ))
    assert due["to"] == "U_hana" and due["chat_id"] == "G1"


def test_reminder_in_the_past_is_rejected(tools):
    with pytest.raises(CalendarError):
        in_turn(Turn(**TARO_TURN), tools["create_reminder"], "2026-11-16T07:59", "遅い")


def test_tools_need_a_line_turn(tools):
    with pytest.raises(CalendarError):
        tools["list_reminders"]()


# ---------------------------------------------------------------- カレンダー画像


def _seed(service):
    service.store["a"] = {"id": "a", "summary": "歯医者", "colorId": "9",
                          "start": {"dateTime": "2026-11-17T10:00:00+09:00"},
                          "end": {"dateTime": "2026-11-17T11:00:00+09:00"}}
    service.store["b"] = {"id": "b", "summary": "旅行（とても長いタイトルの予定がここに入ります）", "colorId": "10",
                          "start": {"date": "2026-11-21"}, "end": {"date": "2026-11-24"}}


@pytest.mark.parametrize("render", [
    lambda cal: calimage.render_week(cal, datetime(2026, 11, 16).date(), 7),
    lambda cal: calimage.render_month(cal, 2026, 11),
])
def test_render_calendar_images(calendar, service, render):
    _seed(service)
    img = Image.open(io.BytesIO(render(calendar)))
    assert img.format == "PNG" and img.width == calimage.WIDTH and img.height > 500


def test_send_calendar_image_attaches_url(tools, extras, service):
    _seed(service)
    turn = Turn(**TARO_TURN)
    res = in_turn(turn, tools["send_calendar_image"], "month", "2026-11-20")
    assert res["sent"] == "2026年11月のカレンダー"
    [url] = turn.image_urls
    assert url.startswith("https://bot.example.com/media/")
    assert extras.media.get(url.rsplit("/", 1)[1]).startswith(b"\x89PNG")
    assert extras.media.get("../secret.png") is None


# ---------------------------------------------------------------- メール


def test_email_needs_confirmation_in_a_later_turn(tools, extras):
    first = Turn(**TARO_TURN)
    draft = in_turn(first, tools["prepare_email"], "agent@example.com", "内見のお願い", "日曜を希望します。\nたろう")
    assert "agent@example.com" in first.notices[0] and "内見のお願い" in first.notices[0]
    with pytest.raises(CalendarError, match="同じ発言"):
        in_turn(first, tools["send_email"], draft["draft_id"])
    assert extras.mailer.sent == []

    # 別の人の「送って」では送らない
    with pytest.raises(CalendarError):
        in_turn(Turn(chat_id="G1", speaker_key="member2", speaker_name="はなこ"), tools["send_email"], draft["draft_id"])

    second = Turn(**TARO_TURN)
    assert in_turn(second, tools["send_email"], draft["draft_id"])["ok"]
    assert extras.mailer.sent == [{"to": ["agent@example.com"], "subject": "内見のお願い",
                                   "body": "日曜を希望します。\nたろう", "cc": None}]
    with pytest.raises(CalendarError):  # 二重送信しない
        in_turn(Turn(**TARO_TURN), tools["send_email"], draft["draft_id"])


def test_email_only_for_the_gmail_owner_and_valid_addresses(tools):
    hana = Turn(chat_id="U_hana", speaker_key="member2", speaker_name="はなこ")
    with pytest.raises(CalendarError, match="たろう"):
        in_turn(hana, tools["prepare_email"], "a@example.com", "件名", "本文")
    with pytest.raises(CalendarError, match="形が正しく"):
        in_turn(Turn(**TARO_TURN), tools["prepare_email"], "not-an-address", "件名", "本文")


def test_expired_draft_is_not_sent(tools, extras, calendar):
    draft = in_turn(Turn(**TARO_TURN), tools["prepare_email"], "a@example.com", "件名", "本文")
    calendar.fixed_now = calendar.fixed_now + timedelta(minutes=31)
    with pytest.raises(CalendarError, match="有効期限"):
        in_turn(Turn(**TARO_TURN), tools["send_email"], draft["draft_id"])
    assert extras.mailer.sent == []


# ---------------------------------------------------------------- コンシェルジュ・LINE との連携


def test_concierge_offers_tools_and_returns_image(settings, calendar, extras):
    fake = FakeAnthropic([
        _message("m1", [{"type": "tool_use", "id": "t1", "name": "send_calendar_image",
                         "input": {"view": "week"}}], "tool_use"),
        _message("m2", [{"type": "text", "text": "今週の予定です。"}], "end_turn"),
    ])
    concierge = Concierge(settings, calendar, client=fake.client(), extras=extras)
    answer = concierge.reply("U_taro", "たろう", "今週の予定を画像で")

    names = [t["name"] for t in fake.requests[0]["tools"]]
    for name in ("create_reminder", "send_calendar_image", "prepare_email", "send_email", "web_search", "web_fetch"):
        assert name in names
    assert "# リマインド" in json.dumps(fake.requests[0]["system"], ensure_ascii=False)
    assert answer == "今週の予定です。"
    assert len(answer.image_urls) == 1 and answer.image_urls[0].startswith("https://bot.example.com/media/")


def test_web_search_can_be_turned_off(calendar):
    from .conftest import make_settings

    settings = make_settings(web_search=False)
    fake = FakeAnthropic([_message("m1", [{"type": "text", "text": "はい"}], "end_turn")])
    Concierge(settings, calendar, client=fake.client()).reply("U_taro", "たろう", "こんにちは")
    assert "web_search" not in [t["name"] for t in fake.requests[0]["tools"]]


def test_compose_puts_draft_before_reply_and_images_after():
    extra = [TextMessage(text="【メールの下書き】"), ImageMessage(original_content_url="https://x/a.png",
                                                                 preview_image_url="https://x/a.png")]
    msgs = _compose("送ってよいですか？", extra)
    assert [type(m).__name__ for m in msgs] == ["TextMessage", "TextMessage", "ImageMessage"]
    assert msgs[0].text == "【メールの下書き】" and msgs[1].text == "送ってよいですか？"


class PushRecorder(LineBot):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.pushes = []

    def push(self, to, text, extra=()):
        self.pushes.append((to, text))


def test_reminder_and_media_endpoints(settings, calendar, extras):
    from .conftest import make_settings

    settings = make_settings(cron_secret="s3cret")
    concierge = Concierge(settings, calendar, client=FakeAnthropic([]).client(), extras=extras)
    bot = PushRecorder(settings, concierge, reminders=extras.reminders, media=extras.media)
    client = TestClient(create_app(lambda: bot))

    extras.reminders.add(to="G1", chat_id="G1", when=calendar.now(), message="出発の時間です", created_by="たろう")
    assert client.post("/tasks/send-reminders").status_code == 403
    res = client.post("/tasks/send-reminders", headers={"X-Cron-Secret": "s3cret"})
    assert res.json() == {"sent": 1}
    assert bot.pushes == [("G1", "【リマインド】\n出発の時間です")]

    url = extras.media.put_png(b"\x89PNG fake")
    name = url.rsplit("/", 1)[1]
    got = client.get(f"/media/{name}")
    assert got.status_code == 200 and got.headers["content-type"] == "image/png"
    assert client.get("/media/nothing-here-at-all-xxxxx.png").status_code == 404


def test_cited_text_blocks_are_joined_without_breaks(settings, calendar):
    fake = FakeAnthropic([_message("m1", [
        {"type": "text", "text": "新宿から"},
        {"type": "text", "text": "ロマンスカーで約75分です。"},
    ], "end_turn")])
    answer = Concierge(settings, calendar, client=fake.client()).reply("U_taro", "たろう", "箱根への行き方")
    assert answer == "新宿からロマンスカーで約75分です。"
