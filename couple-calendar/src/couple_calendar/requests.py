"""Claude Code への「お願い箱」。りまいんたろうにできない仕事（修正・調査など）を、PC の Claude Code に渡す。

依頼は Store に1件1ファイルで置く。PC 側（request_cli.py）が見張って作業し、結果はリマインドと同じ仕組みで LINE に届く。
返事をするまで依頼は箱に残るので、PC が止まっていても失われない。
"""

from __future__ import annotations

import secrets
from datetime import datetime

from .store import Store, get_json, put_json

PREFIX = "requests/"
MAX_OPEN = 10


class RequestBox:
    def __init__(self, store: Store) -> None:
        self.store = store

    def add(self, *, chat_id: str, requested_by: str, request: str, said: str, now: datetime) -> dict:
        item = {
            "id": secrets.token_hex(4),
            "at": now.isoformat(timespec="minutes"),
            "chat_id": chat_id,
            "requested_by": requested_by,
            "request": request,
            "said": said,  # 本人の発言そのまま（まとめ方が本人の意図とずれていないか、作業の前に見比べる）
        }
        put_json(self.store, f"{PREFIX}{now:%Y%m%dT%H%M%S}-{item['id']}.json", item)
        return item

    def list(self, chat_id: str | None = None) -> list[dict]:
        items = [get_json(self.store, key) for key in self.store.list_keys(PREFIX)]
        return [i for i in items if i is not None and chat_id in (None, i["chat_id"])]
