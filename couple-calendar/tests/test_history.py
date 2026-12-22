"""トーク履歴の記録と、それを使った「これ」「リプライ」の理解、リマインドの確実さのテスト。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from couple_calendar.concierge import Concierge
from couple_calendar.extras import Extras, Turn, build_extra_tools, current_turn
from couple_calendar.gcal import CalendarError
from couple_calendar.history import ChatHistory
from couple_calendar.line_app import LineBot, create_app
from couple_calendar.reminders import ReminderBook
from couple_calendar.store import MemoryStore
from couple_calendar.tools import build_tools

from .conftest import TZ
from .test_concierge import FakeAnthropic, _message
from .test_line_app import GROUP, _post, text_event


def _user_text(request: dict) -> str:
    content = request["messages"][-1]["content"]
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in content if b.get("type") == "text")


@pytest.fixture
def history():
    return ChatHistory(MemoryStore(), "Asia/Tokyo")


# ---------------------------------------------------------------- 記録


def test_record_recent_and_find(history):
    t = datetime(2026, 12, 22, 20, 49, tzinfo=TZ)
    history.record("G1", speaker="りまいんたろう", text="浦和7:47発の熱海行きがおすすめです", at=t, message_ids=["B1"])
    history.record("G1", speaker="たろう", text="これでスケジュールいれといて", at=t + timedelta(minutes=33),
                   message_ids=["U1"], quoted_message_id="B1")
    history.record("G2", speaker="はなこ", text="別のトーク", at=t)

    recent = history.recent("G1", t + timedelta(hours=1))
    assert [r["speaker"] for r in recent] == ["りまいんたろう", "たろう"]
    assert history.find("B1")["text"].startswith("浦和7:47発")
    assert history.find("U1")["quoted_message_id"] == "B1"
    assert history.find("../x") is None and history.find("nothing") is None


def test_recent_skips_old_days(history):
    now = datetime(2026, 12, 22, 9, 0, tzinfo=TZ)
    history.record("G1", speaker="たろう", text="5日前", at=now - timedelta(days=5))
    history.record("G1", speaker="たろう", text="昨日", at=now - timedelta(days=1))
    assert [r["text"] for r in history.recent("G1", now)] == ["昨日"]


# ---------------------------------------------------------------- 「これ」とリプライ


def test_new_session_reads_past_talk_so_kore_is_understood(settings, calendar, history):
    """実際に起きたこと: 乗換案内の33分後の「これでスケジュールいれといて」が通じなかった。"""
    calendar.fixed_now = datetime(2026, 12, 22, 21, 22, tzinfo=TZ)
    history.record("G1", speaker="たろう", text="明日焼津に12:45に着きたい", at=calendar.fixed_now - timedelta(minutes=40))
    history.record("G1", speaker="りまいんたろう", text="浦和7:47発の熱海行きで、焼津には11:50ごろ着きます。",
                   at=calendar.fixed_now - timedelta(minutes=33))
    fake = FakeAnthropic([
        _message("m1", [{"type": "text", "text": "入れました"}], "end_turn"),
        _message("m2", [{"type": "text", "text": "はい"}], "end_turn"),
    ])
    concierge = Concierge(settings, calendar, client=fake.client(), history=history)

    concierge.reply("G1", "たろう", "これでスケジュールいれといて")
    first = _user_text(fake.requests[0])
    assert "[これまでのトーク（記録）]" in first
    assert "12/22(火) 20:49 りまいんたろう: 浦和7:47発の熱海行き" in first
    assert first.index("[記録ここまで]") < first.index("これでスケジュールいれといて")

    # 同じ会話の2回目には、記録を付け直さない
    concierge.reply("G1", "たろう", "ありがとう")
    assert "これまでのトーク" not in _user_text(fake.requests[1])


def test_reset_marker_hides_older_talk(settings, calendar, history):
    history.record("G1", speaker="たろう", text="古い話題", at=calendar.fixed_now - timedelta(minutes=50))
    history.record("G1", speaker="（システム）", text="会話をリセットしました", at=calendar.fixed_now - timedelta(minutes=40),
                   reset=True)
    fake = FakeAnthropic([_message("m1", [{"type": "text", "text": "はい"}], "end_turn")])
    Concierge(settings, calendar, client=fake.client(), history=history).reply("G1", "たろう", "こんにちは")
    assert "古い話題" not in _user_text(fake.requests[0])


def test_quoted_message_is_passed(settings, calendar, history):
    history.record("G1", speaker="りまいんたろう", text="今日から12/27までの、ねこさんの予定です。",
                   at=calendar.fixed_now - timedelta(minutes=5), message_ids=["B9"])
    fake = FakeAnthropic([_message("m1", [{"type": "text", "text": "はい"}] , "end_turn"),
                          _message("m2", [{"type": "text", "text": "はい"}], "end_turn")])
    concierge = Concierge(settings, calendar, client=fake.client(), history=history)
    concierge.reply("G1", "はなこ", "21時のがきてないよ", quoted_message_id="B9")
    text = _user_text(fake.requests[0])
    assert "[リプライ]" in text and "今日から12/27までの、ねこさんの予定です。" in text

    concierge.reply("G1", "はなこ", "これは？", quoted_message_id="UNKNOWN")
    assert "引用元は記録に残っていません" in _user_text(fake.requests[1])


class IdBot(LineBot):
    """LINE に送ったふりをして、送ったメッセージに ID を振る。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.sent: list[tuple[str, str]] = []

    def reply(self, reply_token, text, extra=()):
        self.sent.append(("reply", text))
        return [f"B{len(self.sent)}"]

    def push(self, to, text, extra=()):
        self.sent.append(("push", text))
        return [f"B{len(self.sent)}"]


def test_line_records_talk_and_resolves_reply_to_bot_message(settings, calendar, history):
    fake = FakeAnthropic([
        _message("m1", [{"type": "text", "text": "浦和7:47発がおすすめです。明日の朝お知らせしましょうか？"}], "end_turn"),
        _message("m2", [{"type": "text", "text": "入れました"}], "end_turn"),
    ])
    concierge = Concierge(settings, calendar, client=fake.client(), history=history)
    bot = IdBot(settings, concierge, history=history)
    client = TestClient(create_app(lambda: bot))

    _post(client, [text_event("明日の焼津の行き方は？", GROUP, event_id="e1")])
    concierge.reset("G1")  # 時間がたって会話が途切れた
    event = text_event("これでスケジュールいれといて", GROUP, event_id="e2")
    event["message"]["quotedMessageId"] = "B1"
    _post(client, [event])

    second = _user_text(fake.requests[1])
    assert "たろう: 明日の焼津の行き方は？" in second  # 履歴（自分の発言）
    assert "[リプライ]" in second and "浦和7:47発がおすすめです" in second  # 引用された返信
    assert second.count("これでスケジュールいれといて") == 1  # 今の発言は二重に入らない
    speakers = [r["speaker"] for r in history.recent("G1", calendar.now())]
    assert speakers == ["たろう", "りまいんたろう", "たろう", "りまいんたろう"]
    assert history.find("m-e2")["quoted_message_id"] == "B1"


# ---------------------------------------------------------------- リマインドを確実に


def test_reminder_is_not_put_on_the_calendar(calendar, service):
    guarded = {fn.__name__: fn for fn in build_tools(calendar, reminder_guard=True)}
    with pytest.raises(CalendarError, match="create_reminder"):
        guarded["create_event"]("【リマインド】明日はADHD病院", "2026-12-21T21:00", "2026-12-21T21:15", owner="はなこ")
    assert service.store == {}
    # Claude Code（MCP）からは、これまでどおり作れる
    plain = {fn.__name__: fn for fn in build_tools(calendar)}
    plain["create_event"]("リマインド会議", "2026-12-21T21:00", owner="たろう")
    assert len(service.store) == 1


def test_reminder_confirmation_is_always_shown(settings, calendar):
    store = MemoryStore()
    extras = Extras(settings, calendar, store, ReminderBook(store, "Asia/Tokyo"))
    tools = {fn.__name__: fn for fn in build_extra_tools(extras)}
    turn = Turn(chat_id="G1", speaker_key="member2", speaker_name="はなこ")
    token = current_turn.set(turn)
    try:
        tools["create_reminder"]("2026-12-21T21:00", "明日はADHD病院です", to="はなこ")
    finally:
        current_turn.reset(token)
    assert turn.notices == ["⏰ リマインドを予約しました\n12/21(月) 21:00\n送り先: はなこさんとの1:1トーク\n内容: 明日はADHD病院です"]


class FlakyBot(LineBot):
    def __init__(self, *args, fail_times=1, **kwargs):
        super().__init__(*args, **kwargs)
        self.fail_times = fail_times
        self.pushes = []

    def push(self, to, text, extra=()):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("LINE is down")
        self.pushes.append((to, text))
        return ["P1"]


def test_failed_reminder_is_retried_next_minute(settings, calendar, history):
    book = ReminderBook(MemoryStore(), "Asia/Tokyo")
    bot = FlakyBot(settings, Concierge(settings, calendar, client=FakeAnthropic([]).client()),
                   reminders=book, history=history)
    book.add(to="U_hana", chat_id="G1", when=calendar.now(), message="病院の日です", created_by="はなこ")

    assert bot.send_due_reminders(calendar.now()) == 0  # 1回目は LINE の失敗
    assert bot.send_due_reminders(calendar.now() + timedelta(minutes=1)) == 1  # 次の回に届く
    assert bot.pushes == [("U_hana", "【リマインド】\n病院の日です")]
    assert history.find("P1")["speaker"] == "りまいんたろう（リマインド）"
    assert book.take_due(calendar.now() + timedelta(days=1)) == []
