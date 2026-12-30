"""ブラウザでページを見る機能のテスト（本物の Chromium は使わない）。"""

from __future__ import annotations

import json
import socket
from dataclasses import replace

import pytest

from couple_calendar import browser
from couple_calendar.browser import BrowserError, GuardProxy, PageView, connect_public
from couple_calendar.concierge import Concierge, _known_text
from couple_calendar.extras import Extras, MediaStore, Turn, build_extra_tools, current_turn
from couple_calendar.gcal import CalendarError
from couple_calendar.reminders import ReminderBook
from couple_calendar.store import MemoryStore

from .test_concierge import FakeAnthropic, _message


class FakeViewer:
    def __init__(self, error: str | None = None):
        self.opened, self.error = [], error

    def view(self, url, screen=1):
        self.opened.append((url, screen))
        if self.error:
            raise BrowserError(self.error)
        return PageView(url=url, title="動物園", text="本日開園", screenshot=b"jpeg", has_more_below=True, status=200,
                        links=[{"text": "料金", "url": "https://zoo.example/price"}])


@pytest.fixture
def extras(settings, calendar):
    store = MemoryStore()
    return Extras(settings, calendar, store, ReminderBook(store, "Asia/Tokyo"),
                  media=MediaStore(store, "https://bot.example.com"), browser=FakeViewer())


def _view(extras, turn, *args, tools=None, **kwargs):
    tools = tools or {fn.__name__: fn for fn in build_extra_tools(extras)}
    token = current_turn.set(turn)
    try:
        return tools["view_page"](*args, **kwargs)
    finally:
        current_turn.reset(token)


def _turn(text=""):
    return Turn("G1", "member1", "たろう", known_text=lambda: text)


def test_view_returns_text_and_picture_and_can_send_it(extras):
    turn = _turn("https://zoo.example/ これ見て")
    text, image = _view(extras, turn, "https://zoo.example", send_screenshot=True)
    assert json.loads(text["text"])["text"] == "本日開園"
    assert image["source"]["media_type"] == "image/jpeg"
    name = turn.image_urls[0].rsplit("/", 1)[1]
    assert name.endswith(".jpg") and extras.media.get(name) == b"jpeg"


def test_only_urls_seen_in_talk_or_pages_are_opened(extras):
    tools = {fn.__name__: fn for fn in build_extra_tools(extras)}
    turn = _turn("https://zoo.example/ これ見て")
    for bad in ("https://evil.example/?q=ADHD病院", "https://zoo.example/?q=secret", "https://zoo.example/price"):
        with pytest.raises(CalendarError, match="出ていない"):
            _view(extras, turn, bad, tools=tools)
    _view(extras, turn, "https://zoo.example/", tools=tools)
    _view(extras, turn, "https://zoo.example/price", tools=tools)  # 開いたページのリンクはたどれる
    assert [u for u, _ in extras.browser.opened] == ["https://zoo.example/", "https://zoo.example/price"]
    for bad in ("file:///etc/passwd", "javascript:alert(1)", "https://"):
        with pytest.raises(CalendarError):
            _view(extras, turn, bad, tools=tools)


def test_refused_page_is_marked(extras):
    turn = _turn("https://zoo.example/")
    view = extras.browser.view
    extras.browser.view = lambda *a: replace(view(*a), status=403)
    assert "断った" in json.loads(_view(extras, turn, "https://zoo.example/")[0]["text"])["refused"]


@pytest.mark.parametrize("error,expected", [
    (TimeoutError(), "応答しませんでした"), (socket.gaierror(), "見つかりません"), (PermissionError(), "開けません")])
def test_proxy_remembers_why_it_failed(monkeypatch, error, expected):
    def fail(*args):
        raise error

    monkeypatch.setattr(browser, "connect_public", fail)
    with GuardProxy() as proxy, socket.create_connection(proxy.server_address, timeout=5) as s:
        s.sendall(b"CONNECT Shop.example:443 HTTP/1.1\r\n\r\n")
        assert s.recv(100).startswith(b"HTTP/1.1 403")
        assert expected in proxy.failures["shop.example"]


def test_page_limit_and_errors(extras):
    turn = _turn("https://zoo.example/")
    extras.browser.error = "ページを開けませんでした。"
    for _ in range(8):
        with pytest.raises(CalendarError, match="開けませんでした"):
            _view(extras, turn, "https://zoo.example/")
    with pytest.raises(CalendarError, match="8 ページまで"):
        _view(extras, turn, "https://zoo.example/")


def test_known_text_ignores_what_claude_wrote():
    messages = [
        {"role": "user", "content": "https://user.example"},
        {"role": "assistant", "content": [
            {"type": "text", "text": "https://written.example"},
            {"type": "tool_use", "id": "t", "name": "create_event", "input": {"memo": "https://input.example"}},
            {"type": "web_search_tool_result", "tool_use_id": "s",
             "content": [{"type": "web_search_result", "url": "https://found.example", "title": "x"}]}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t", "content": "https://echoed.example"},
            {"type": "text", "text": "https://photo-note.example"}]},
    ]
    known = _known_text(messages)
    for ok in ("user", "found", "photo-note"):
        assert f"https://{ok}.example" in known
    for ng in ("written", "input", "echoed"):
        assert ng not in known


def test_concierge_opens_url_from_the_talk(settings, calendar, extras):
    fake = FakeAnthropic([
        _message("m1", [{"type": "tool_use", "id": "t1", "name": "view_page",
                         "input": {"url": "https://zoo.example/today"}}], "tool_use"),
        _message("m2", [{"type": "text", "text": "今日は開園しています。"}], "end_turn"),
    ])
    concierge = Concierge(settings, calendar, client=fake.client(), extras=extras)
    assert concierge.reply("G1", "たろう", "https://zoo.example/today 見て") == "今日は開園しています。"
    assert extras.browser.opened == [("https://zoo.example/today", 1)]
    assert "# ブラウザでページを見る" in json.dumps(fake.requests[0]["system"], ensure_ascii=False)


@pytest.mark.parametrize("address", ["169.254.169.254", "127.0.0.1", "10.0.0.5", "192.168.1.1", "0.0.0.0"])
def test_private_addresses_are_refused(monkeypatch, address):
    monkeypatch.setattr(browser.socket, "getaddrinfo",
                        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 80))])
    monkeypatch.setattr(browser.socket, "create_connection", lambda *a, **k: pytest.fail("つないではいけない"))
    with pytest.raises(PermissionError):
        connect_public("innocent.example", 80)


@pytest.mark.parametrize("request_line", [
    "GET http://169.254.169.254/computeMetadata/v1/ HTTP/1.1", "CONNECT 127.0.0.1:443 HTTP/1.1",
    "CONNECT example.com:22 HTTP/1.1",
])
def test_proxy_blocks_internal_targets(request_line):
    with GuardProxy() as proxy, socket.create_connection(proxy.server_address, timeout=5) as s:
        s.sendall(f"{request_line}\r\nHost: x\r\n\r\n".encode())
        assert s.recv(100).startswith(b"HTTP/1.1 403")
