"""クラウドで開けないページをPC の Chrome で見る機能のテスト。"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from couple_calendar.extras import Extras, Turn, build_extra_tools, current_turn
from couple_calendar.gcal import CalendarError
from couple_calendar.browser import BrowserError, NoAnswer, PageView
from couple_calendar.concierge import Concierge
from couple_calendar.line_app import LineBot, create_app
from couple_calendar.pc_relay import FallbackViewer, PcRelay

from couple_calendar.reminders import ReminderBook
from couple_calendar.store import MemoryStore

from .conftest import make_settings
from .test_concierge import FakeAnthropic

URL = "https://house.example/1"
PAGE = PageView(URL, "物件", "クラウドで見た", [], b"\xff\xd8jpeg", False, 200)
FROM_PC = {"page": {"url": URL, "title": "物件", "text": "栗橋駅 徒歩14分", "links": [], "screenshot": "",
                    "has_more_below": False, "status": 200}}
AUTH = {"X-Agent-Secret": "pc-secret"}


class Cloud:
    def __init__(self, result):
        self.result = result

    def view(self, url, screen=1):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest.fixture
def served(calendar):
    settings = make_settings(pc_agent_secret="pc-secret")
    bot = LineBot(settings, Concierge(settings, calendar, client=FakeAnthropic([]).client()))
    bot.pc_relay = PcRelay(wait=5)
    return bot.pc_relay, TestClient(create_app(lambda: bot))


def _chrome(client, result=FROM_PC, hosts=("house.example",)):
    """拡張機能のふりをして、仕事を1つ片付ける。"""
    def work():
        for _ in range(100):
            job = client.post("/agent/next", headers=AUTH, json={"hosts": list(hosts)}).json()
            if job:
                client.post(f"/agent/result/{job['id']}", headers=AUTH, json=result)
                return
            time.sleep(0.02)

    client.post("/agent/next", headers=AUTH, json={"hosts": list(hosts)})
    threading.Thread(target=work, daemon=True).start()


@pytest.mark.parametrize("cloud", [NoAnswer("応答なし"), replace(PAGE, status=403)])
def test_chrome_opens_allowed_site_the_cloud_cannot(served, cloud):
    relay, client = served
    _chrome(client)
    page = FallbackViewer(Cloud(cloud), relay).view(URL, owner=True)
    assert (page.text, page.via) == ("栗橋駅 徒歩14分", "PCのChrome")


def test_chrome_is_only_for_owner_and_allowed_sites(served):
    relay, client = served
    viewer = FallbackViewer(Cloud(PAGE), relay)
    with pytest.raises(BrowserError, match="動いていない"):
        viewer.view(URL, owner=True, use_pc=True)
    client.post("/agent/next", headers=AUTH, json={"hosts": ["house.example"]})
    with pytest.raises(BrowserError, match="持ち主"):
        viewer.view(URL, use_pc=True)
    with pytest.raises(BrowserError, match="許可されていません"):
        viewer.view("https://bank.example/", owner=True, use_pc=True)
    with pytest.raises(NoAnswer, match="持ち主"):
        FallbackViewer(Cloud(NoAnswer("応答なし")), relay).view(URL)
    assert viewer.view(URL, owner=True).via == "クラウド"  # 開けるならクラウドを使う
    assert relay.next_job() == {}  # Chrome には何も頼んでいない


def test_view_page_tool_checks_the_speaker(served, settings, calendar):
    relay, client = served
    store = MemoryStore()
    x = Extras(settings, calendar, store, ReminderBook(store, "Asia/Tokyo"), browser=FallbackViewer(Cloud(PAGE), relay))
    view_page = {f.__name__: f for f in build_extra_tools(x)}["view_page"]

    def call(key):
        token = current_turn.set(Turn("G1", key, "x", known_text=lambda: URL))
        try:
            return view_page(URL, use_my_chrome=True)
        finally:
            current_turn.reset(token)

    _chrome(client)
    with pytest.raises(CalendarError, match="持ち主"):
        call("member2")
    info = json.loads(call("member1"))
    assert info["opened_from"] == "PCのChrome" and info["text"] == "栗橋駅 徒歩14分" and info["screenshot_sent"] is False


def test_errors_and_silence_from_chrome(served):
    relay, client = served
    _chrome(client, {"error": "だめ"})
    with pytest.raises(BrowserError, match="Chromeでも開けません.*だめ"):
        relay.view(URL)
    _chrome(client, {"page": {"url": URL}})
    with pytest.raises(BrowserError, match="読み取れません"):
        relay.view(URL)
    silent = PcRelay(wait=0.05)
    with pytest.raises(BrowserError, match="返事がありません"):
        silent.view(URL)
    assert silent.next_job() == {}  # 時間切れの仕事は渡さない


def test_online_expires():
    now = [100.0]
    relay = PcRelay(clock=lambda: now[0])
    assert not relay.online
    relay.next_job()
    assert relay.online
    now[0] += 30
    assert not relay.online


def test_endpoints_need_the_secret(served, settings, calendar):
    _, client = served
    for path in ("/agent/next", "/agent/result/x"):
        assert client.post(path, json={}).status_code == 403
        assert client.post(path, json={}, headers={"X-Agent-Secret": "wrong"}).status_code == 403
    assert client.post("/agent/result/unknown", json={}, headers=AUTH).json() == {"ok": False}
    assert client.post("/agent/result/x", content=b"[]", headers=AUTH).status_code == 400
    off = LineBot(settings, Concierge(settings, calendar, client=FakeAnthropic([]).client()))
    assert TestClient(create_app(lambda: off)).post("/agent/next", headers={"X-Agent-Secret": ""}).status_code == 403
