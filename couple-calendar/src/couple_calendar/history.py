"""トークの履歴の記録。

夫婦の発言・りまいんたろうの返信・リマインドを、1件ずつ Store に置く。
  - history/<トークID>/<日付>/<時刻>-<乱数>.json  時刻順に読むための置き場所
  - messages/<LINEのメッセージID>.json             引用（リプライ）されたメッセージを ID で探すための置き場所

使い道:
  - 会話が途切れたあと（30分たった・サーバーが入れ替わった）に、直近のやりとりを読み直して「これ」「さっきの」を理解する
  - LINE のリプライ機能で引用されたメッセージが何だったかを、正確に知る
"""

from __future__ import annotations

import itertools
import re
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Sequence
from zoneinfo import ZoneInfo

from .gcal import weekday_ja
from .store import Store, get_json, put_json

PREFIX = "history/"
INDEX = "messages/"
TEXT_LIMIT = 4000  # 1件に残す文字数
_SEQ = itertools.count()  # 同じ時刻に記録したものも、記録した順に並ぶように


class ChatHistory:
    def __init__(self, store: Store, timezone: str) -> None:
        self.store = store
        self.tz = ZoneInfo(timezone)

    def record(
        self,
        chat_id: str | None,
        *,
        speaker: str,
        text: str,
        at: datetime,
        message_ids: Sequence[str] = (),
        quoted_message_id: str | None = None,
        reset: bool = False,
    ) -> dict | None:
        if not chat_id:
            return None
        at = at.astimezone(self.tz)
        rec = {
            "at": at.strftime("%Y-%m-%dT%H:%M:%S"),
            "speaker": speaker,
            "text": text[:TEXT_LIMIT],
            "message_ids": [m for m in message_ids if m],
        }
        if quoted_message_id:
            rec["quoted_message_id"] = quoted_message_id
        if reset:
            rec["reset"] = True  # 「リセット」と言われた印。これより前の記録は、次の会話に持ち込まない
        put_json(self.store, f"{PREFIX}{chat_id}/{at:%Y%m%d}/{at:%H%M%S%f}-{next(_SEQ) % 10**8:08d}{secrets.token_hex(2)}.json", rec)
        for mid in rec["message_ids"]:
            put_json(self.store, f"{INDEX}{mid}.json", {**rec, "chat_id": chat_id})
        return rec

    def find(self, message_id: str | None) -> dict | None:
        """LINE のメッセージIDから、記録したメッセージを探す。"""
        if not message_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", message_id):
            return None
        return get_json(self.store, f"{INDEX}{message_id}.json")

    def recent(self, chat_id: str | None, now: datetime, *, days: int = 2, limit: int = 40) -> list[dict]:
        """直近 days 日（今日を含めて days+1 日分）の記録を、古い順に最大 limit 件返す。"""
        if not chat_id:
            return []
        now = now.astimezone(self.tz)
        keys: list[str] = []
        for back in range(days, -1, -1):
            keys += self.store.list_keys(f"{PREFIX}{chat_id}/{now - timedelta(days=back):%Y%m%d}/")
        keys = keys[-limit:]
        with ThreadPoolExecutor(max_workers=8) as pool:
            items = list(pool.map(lambda k: get_json(self.store, k), keys))
        return [i for i in items if i is not None]


def format_line(rec: dict, text_limit: int = 1500) -> str:
    """「12/22(火) 20:49 りまいんたろう: 〜」の形にする。"""
    at = datetime.fromisoformat(rec["at"])
    text = rec.get("text", "")
    if len(text) > text_limit:
        text = text[:text_limit] + "…（以下略）"
    return f"{at.month}/{at.day}({weekday_ja(at.date())}) {at:%H:%M} {rec.get('speaker', '?')}: {text}"
