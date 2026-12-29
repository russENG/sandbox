"""クラウドから開けないページを、自宅の PC の専用ブラウザに開いてもらう（クラウド側）。

PC で動く pc_agent が数秒おきに POST /agent/next へ仕事を聞きに来て、結果を POST /agent/result/<id> で返す。
PC から出ていく通信だけなので、PC やルーターに外からの入口は要らない。
仕事はメモリに置く（Cloud Run は1インスタンスで動かす。入れ替わったら、その1回が時間切れになるだけ）。
"""

from __future__ import annotations

import base64
import logging
import secrets
import threading
import time
from collections import deque
from typing import Any, Callable
from urllib.parse import urlsplit

from .browser import LINK_LIMIT, BrowserError, NoAnswer, PageView, WebViewer

log = logging.getLogger(__name__)

ONLINE_SECONDS = 20  # この間に聞きに来ていれば、PC は動いているとみなす
WAIT_SECONDS = 75
MAX_RESULT_BYTES = 8_000_000
BLOCKED_STATUS = (403, 405)  # クラウドからの表示を断られたとみて、PC で開き直す番号


def encode_view(page: PageView) -> dict:
    return {
        "url": page.url, "title": page.title, "text": page.text[:100_000], "links": page.links,
        "screenshot": base64.b64encode(page.screenshot).decode("ascii"),
        "has_more_below": page.has_more_below, "status": page.status,
    }


def decode_view(data: dict) -> PageView:
    screenshot = base64.b64decode(data["screenshot"], validate=True)
    if not screenshot.startswith(b"\xff\xd8"):
        raise ValueError("not a JPEG")
    return PageView(
        url=str(data["url"]), title=str(data["title"]), text=str(data["text"]),
        links=[{"text": str(i["text"]), "url": str(i["url"])} for i in data["links"][:LINK_LIMIT]],
        screenshot=screenshot, has_more_below=bool(data["has_more_below"]),
        status=int(data["status"]) if data["status"] is not None else None, via="自宅のPC",
    )


class PcRelay:
    def __init__(self, clock: Callable[[], float] = time.monotonic, wait: float = WAIT_SECONDS) -> None:
        self._clock, self._wait = clock, wait
        self._last_seen: float | None = None
        self._waiting: deque[dict] = deque()
        self._jobs: dict[str, dict[str, Any]] = {}  # id → {"done": Event, "result": …}
        self._lock = threading.Lock()

    @property
    def online(self) -> bool:
        return self._last_seen is not None and self._clock() - self._last_seen < ONLINE_SECONDS

    def next_job(self) -> dict:
        """PC が聞きに来たときに渡す仕事（なければ空）。"""
        with self._lock:
            self._last_seen = self._clock()
            return self._waiting.popleft() if self._waiting else {}

    def finish(self, job_id: str, result: dict) -> bool:
        with self._lock:
            self._last_seen = self._clock()
            job = self._jobs.get(job_id)
            if job is None:
                return False
            job["result"] = result
            job["done"].set()
            return True

    def view(self, url: str, screen: int = 1) -> PageView:
        job = {"id": secrets.token_hex(12), "url": url, "screen": screen}
        slot: dict[str, Any] = {"done": threading.Event(), "result": None}
        with self._lock:
            self._jobs[job["id"]] = slot
            self._waiting.append(job)
        try:
            if not slot["done"].wait(self._wait):
                raise BrowserError("自宅のPCで開こうとしましたが、返事がありませんでした。")
        finally:
            with self._lock:
                self._jobs.pop(job["id"], None)
                if job in self._waiting:
                    self._waiting.remove(job)
        result = slot["result"]
        if result.get("error"):
            raise BrowserError(f"自宅のPCでも開けませんでした: {str(result['error'])[:300]}")
        try:
            return decode_view(result["page"])
        except (KeyError, TypeError, ValueError) as e:
            raise BrowserError("自宅のPCからの返事を読み取れませんでした。") from e


class FallbackViewer:
    """まずクラウドで開き、断られたか応答がないときだけ、自宅の PC で開く。"""

    def __init__(self, cloud: WebViewer, pc: PcRelay) -> None:
        self.cloud, self.pc = cloud, pc
        self._pc_hosts: set[str] = set()  # PC でなら開けたサイト（次からは直接 PC で開く）

    def view(self, url: str, screen: int = 1) -> PageView:
        host = (urlsplit(url).hostname or "").lower()
        if host in self._pc_hosts and self.pc.online:
            return self.pc.view(url, screen)
        page = None
        try:
            page = self.cloud.view(url, screen)
            if page.status not in BLOCKED_STATUS or not self.pc.online:
                return page
        except NoAnswer as e:
            if not self.pc.online:
                raise NoAnswer(f"{e} 自宅のPCが動いていれば開けるかもしれませんが、今は動いていません。") from e
        log.info("クラウドから開けないため、自宅のPCで開きます: %s", host)
        try:
            result = self.pc.view(url, screen)
        except BrowserError:
            if page is not None:
                return page  # 断りの画面を返す（refused の印が付く）
            raise
        if result.status not in BLOCKED_STATUS:
            self._pc_hosts.add(host)
        return result
