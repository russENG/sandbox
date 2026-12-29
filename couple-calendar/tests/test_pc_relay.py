"""クラウドで開けないページを自宅の PC で開く機能のテスト。"""

from __future__ import annotations

import threading
import time
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from couple_calendar import pc_agent
from couple_calendar.browser import BrowserError, NoAnswer, PageView
from couple_calendar.concierge import Concierge
from couple_calendar.line_app import LineBot, create_app
from couple_calendar.pc_relay import FallbackViewer, PcRelay, encode_view

from .conftest import make_settings
from .test_concierge import FakeAnthropic

URL = "https://house.example/1"
PAGE = PageView(URL, "物件", "栗橋駅 徒歩14分", [{"text": "図", "url": URL + "/map"}], b"\xff\xd8jpeg", False, 200)
AUTH = {"X-Agent-Secret": "pc-secret"}


class Viewer:
    def __init__(self, result):
        self.result, self.count = result, 0

    def view(self, url, screen=1):
        self.count += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest.fixture
def served(calendar):
    settings = make_settings(pc_agent_secret="pc-secret")
    bot = LineBot(settings, Concierge(settings, calendar, client=FakeAnthropic([]).client()))
    bot.pc_relay = PcRelay(wait=5)
    return bot.pc_relay, TestClient(create_app(lambda: bot))


def _pc(client, viewer):
    """PC 側のふりをして、仕事を1つ片付ける。"""
    def work():
        for _ in range(100):
            job = client.post("/agent/next", headers=AUTH).json()
            if job:
                client.post(f"/agent/result/{job['id']}", headers=AUTH, json=pc_agent.run_job(viewer, job))
                return
            time.sleep(0.02)

    client.post("/agent/next", headers=AUTH)
    threading.Thread(target=work, daemon=True).start()


@pytest.mark.parametrize("cloud", [NoAnswer("応答なし"), replace(PAGE, status=403)])
def test_pc_opens_what_the_cloud_cannot(served, cloud):
    relay, client = served
    cloud, pc = Viewer(cloud), Viewer(PAGE)
    viewer = FallbackViewer(cloud, relay)
    _pc(client, pc)
    page = viewer.view(URL)
    assert (page.text, page.via, page.screenshot) == (PAGE.text, "自宅のPC", PAGE.screenshot)
    _pc(client, pc)
    viewer.view(URL)
    assert (cloud.count, pc.count) == (1, 2)  # 2回目からは直接 PC で開く


def test_pc_is_not_used_when_cloud_works_or_pc_is_off():
    relay = PcRelay()
    assert FallbackViewer(Viewer(PAGE), relay).view(URL).via == "クラウド"
    assert FallbackViewer(Viewer(replace(PAGE, status=403)), relay).view(URL).status == 403
    with pytest.raises(NoAnswer, match="今は動いていません"):
        FallbackViewer(Viewer(NoAnswer("応答なし")), relay).view(URL)


def test_errors_and_silence_from_pc(served):
    relay, client = served
    _pc(client, Viewer(BrowserError("だめ")))
    with pytest.raises(BrowserError, match="PCでも開けません.*だめ"):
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


def test_agent_refuses_other_schemes():
    viewer = Viewer(PAGE)
    assert "error" in pc_agent.run_job(viewer, {"url": "file:///C:/Users"}) and viewer.count == 0
    assert encode_view(PAGE)["status"] == 200
