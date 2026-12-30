"""Claude Code への「お願い箱」のテスト。"""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from couple_calendar.concierge import Concierge, build_system_prompt
from couple_calendar.extras import Extras, Turn, build_extra_tools, current_turn
from couple_calendar.gcal import CalendarError
from couple_calendar.line_app import LineBot
from couple_calendar.reminders import ReminderBook
from couple_calendar.request_cli import send, watch
from couple_calendar.requests import MAX_OPEN, RequestBox
from couple_calendar.store import MemoryStore

from .conftest import TZ
from .test_concierge import FakeAnthropic

NOW = datetime(2026, 11, 16, 8, 0, tzinfo=TZ)


@pytest.fixture
def x(settings, calendar):
    store = MemoryStore()
    return Extras(settings, calendar, store, ReminderBook(store, "Asia/Tokyo"), requests=RequestBox(store))


def call(x, name, *args, key="member1"):
    turn = Turn("G1", key, "たろう", said="Claudeに直してもらって")
    token = current_turn.set(turn)
    try:
        return json.loads({f.__name__: f for f in build_extra_tools(x)}[name](*args)), turn
    finally:
        current_turn.reset(token)


def test_owner_request_goes_into_the_box(x):
    result, turn = call(x, "ask_claude", "画像が届かないのを直す")
    [item] = watch(x.store, set(), 0)
    assert item["id"] == result["id"] and item["chat_id"] == "G1"
    assert (item["request"], item["said"]) == ("画像が届かないのを直す", "Claudeに直してもらって")
    assert "画像が届かないのを直す" in turn.notices[0]
    assert call(x, "list_claude_requests")[0]["count"] == 1


def test_only_owner_can_ask_and_box_has_a_limit(x):
    with pytest.raises(CalendarError, match="だけ受け付け"):
        call(x, "ask_claude", "何か", key="member2")
    with pytest.raises(CalendarError, match="空"):
        call(x, "ask_claude", " ")
    for _ in range(MAX_OPEN):
        call(x, "ask_claude", "何か")
    with pytest.raises(CalendarError, match="いっぱい"):
        call(x, "ask_claude", "何か")


def test_report_reaches_line_and_closes_the_request(x, settings, calendar, monkeypatch):
    rid = call(x, "ask_claude", "直す")[0]["id"]
    bot = LineBot(settings, Concierge(settings, calendar, client=FakeAnthropic([]).client()), reminders=x.reminders)
    pushed = []
    monkeypatch.setattr(bot, "push", lambda to, text, extra=(): pushed.append((to, text)) or [])

    assert send(x.store, rid, "調べています", NOW, done=False)
    assert x.reminders.list("G1") == []  # リマインドの一覧には出さない
    assert bot.send_due_reminders(NOW) == 1
    assert len(x.requests.list()) == 1  # 途中経過では消えない
    assert send(x.store, rid, "直しました", NOW, done=True)
    bot.send_due_reminders(NOW)
    assert pushed == [("G1", "【Claude の途中経過】\n調べています"), ("G1", "【Claude からの報告】\n直しました")]
    assert x.requests.list() == [] and send(x.store, rid, "もう一度", NOW, done=True) is False


def test_watch_skips_known_requests_and_reports_repeated_failures(x):
    first = call(x, "ask_claude", "1つ目")[0]["id"]
    naps = []

    def sleep(_):
        naps.append(1)
        call(x, "ask_claude", "2つ目")

    assert [i["request"] for i in watch(x.store, {first}, 0, sleep)] == ["2つ目"] and len(naps) == 1

    class Broken(MemoryStore):
        def list_keys(self, prefix):
            raise RuntimeError("offline")

    with pytest.raises(RuntimeError, match="offline"):
        watch(Broken(), set(), 0, lambda _: None)


def test_prompt_mentions_requests_only_when_enabled(x, settings):
    assert "ask_claude" in build_system_prompt(settings, x)
    x.requests = None
    assert "ask_claude" not in build_system_prompt(settings, x)
    assert "ask_claude" not in {f.__name__ for f in build_extra_tools(x)}
