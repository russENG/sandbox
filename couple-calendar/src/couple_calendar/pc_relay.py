"""普段使いの Chrome で、許可したサイトのページを見る（クラウド側）。

Chrome の拡張機能（extension/）が数秒おきに POST /agent/next へ仕事を聞きに来て、結果を POST /agent/result/<id> で返す。
PC から出ていく通信だけなので、PC やルーターに外からの入口は要らない。どのサイトを見てよいかは Chrome の権限で決まる。
仕事はメモリに置く（Cloud Run は1インスタンスで動かす。入れ替わったら、その1回が時間切れになるだけ）。
"""

from __future__ import annotations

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


def decode_view(data: dict) -> PageView:
    return PageView(
        url=str(data["url"]), title=str(data["title"]), text=str(data["text"]),
        links=[{"text": str(i["text"]), "url": str(i["url"])} for i in data["links"][:LINK_LIMIT]],
        screenshot=b"", has_more_below=False,
        status=int(data["status"]) if data["status"] is not None else None, via="PCのChrome",
    )


class PcRelay:
    def __init__(self, clock: Callable[[], float] = time.monotonic, wait: float = WAIT_SECONDS) -> None:
        self._clock, self._wait = clock, wait
        self._last_seen: float | None = None
        self.hosts: frozenset[str] = frozenset()  # Chrome で許可されているサイト
        self._waiting: deque[dict] = deque()
        self._jobs: dict[str, dict[str, Any]] = {}  # id → {"done": Event, "result": …}
        self._lock = threading.Lock()

    @property
    def online(self) -> bool:
        return self._last_seen is not None and self._clock() - self._last_seen < ONLINE_SECONDS

    def next_job(self, hosts: list[str] | None = None) -> dict:
        """PC が聞きに来たときに渡す仕事（なければ空）。"""
        with self._lock:
            self._last_seen = self._clock()
            self.hosts = frozenset(str(h).lower() for h in hosts or [])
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
                raise BrowserError("PCのChromeで開こうとしましたが、返事がありませんでした。")
        finally:
            with self._lock:
                self._jobs.pop(job["id"], None)
                if job in self._waiting:
                    self._waiting.remove(job)
        result = slot["result"]
        if result.get("error"):
            raise BrowserError(f"PCのChromeでも開けませんでした: {str(result['error'])[:300]}")
        try:
            return decode_view(result["page"])
        except (KeyError, TypeError, ValueError) as e:
            raise BrowserError("PCのChromeからの返事を読み取れませんでした。") from e


class FallbackViewer:
    """ふだんはクラウドで開く。PC の Chrome は、頼んだのが持ち主で、そのサイトが許可されているときだけ使う。"""

    supports_pc = True

    def __init__(self, cloud: WebViewer, pc: PcRelay) -> None:
        self.cloud, self.pc = cloud, pc

    def _pc_problem(self, host: str) -> str | None:
        if not self.pc.online:
            return "PC の Chrome が動いていないため、普段の Chrome では開けません。"
        if host not in self.pc.hosts:
            return f"{host} は普段の Chrome で許可されていません。PC でそのサイトを開き、拡張機能のボタンから許可すると見られます。"
        return None

    def view(self, url: str, screen: int = 1, *, owner: bool = False, use_pc: bool = False) -> PageView:
        host = (urlsplit(url).hostname or "").lower()
        problem = self._pc_problem(host) if owner else "普段の Chrome は、持ち主からの依頼でだけ使えます。"
        if use_pc:
            if problem:
                raise BrowserError(problem)
            return self.pc.view(url, screen)
        page = None
        try:
            page = self.cloud.view(url, screen)
            if page.status not in BLOCKED_STATUS or problem:
                return page
        except NoAnswer as e:
            if problem:
                raise NoAnswer(f"{e} {problem}") from e
        log.info("クラウドから開けないため、PC の Chrome で開きます: %s", host)
        try:
            return self.pc.view(url, screen)
        except BrowserError:
            if page is not None:
                return page  # 断りの画面を返す（refused の印が付く）
            raise
