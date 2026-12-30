"""リマインド（決めた時刻に LINE でお知らせする）の予約帳。

予約は Store に1件1ファイルで置く。キーに時刻を入れておき、時刻が来たものだけを読む。
送るのは Cloud Scheduler から毎分呼ばれる /tasks/send-reminders（LineBot.send_due_reminders）。
"""

from __future__ import annotations

import secrets
from datetime import datetime
from zoneinfo import ZoneInfo

from .store import Store, get_json, put_json

PREFIX = "reminders/"
STAMP = "%Y%m%dT%H%M"
MAX_ATTEMPTS = 10  # 送信に失敗したら、次の回（1分後）にまた送る。この回数まで


class ReminderBook:
    def __init__(self, store: Store, timezone: str) -> None:
        self.store = store
        self.tz = ZoneInfo(timezone)

    def _key(self, when: datetime, reminder_id: str) -> str:
        return f"{PREFIX}{when.astimezone(self.tz):{STAMP}}-{reminder_id}.json"

    def add(self, *, to: str, chat_id: str | None, when: datetime, message: str, created_by: str | None,
            title: str | None = None) -> dict:
        reminder = {
            "id": secrets.token_hex(4),
            "to": to,  # 送り先（トークのID または ユーザーID）
            "chat_id": chat_id,  # 頼まれたトーク（一覧・取り消しの範囲）
            "at": when.astimezone(self.tz).strftime("%Y-%m-%dT%H:%M"),
            "message": message,
            "created_by": created_by,
        }
        if title:  # リマインドではなく、Claude Code からの報告（request_cli.py）
            reminder["title"] = title
        put_json(self.store, self._key(when, reminder["id"]), reminder)
        return reminder

    def _entries(self) -> list[tuple[str, dict]]:
        out = []
        for key in self.store.list_keys(PREFIX):
            item = get_json(self.store, key)
            if item is not None:
                out.append((key, item))
        return out

    def list(self, chat_id: str | None) -> list[dict]:
        return [r for _, r in self._entries() if r.get("chat_id") == chat_id and not r.get("title")]

    def cancel(self, chat_id: str | None, reminder_id: str) -> dict | None:
        for key, r in self._entries():
            if r.get("id") == reminder_id and r.get("chat_id") == chat_id:
                return r if self.store.claim(key) else None
        return None

    def put_back(self, reminder: dict) -> bool:
        """送れなかったリマインドを予約帳に戻す（次の回にもう一度送る）。戻したら True。"""
        reminder = {**reminder, "attempts": reminder.get("attempts", 0) + 1}
        if reminder["attempts"] >= MAX_ATTEMPTS:
            return False
        when = datetime.fromisoformat(reminder["at"]).replace(tzinfo=self.tz)
        put_json(self.store, self._key(when, reminder["id"]), reminder)
        return True

    def take_due(self, now: datetime) -> list[dict]:
        """時刻が来た予約を取り出す（取り出したものは予約帳から消える）。"""
        stamp = now.astimezone(self.tz).strftime(STAMP)
        due = []
        for key in self.store.list_keys(PREFIX):
            if key[len(PREFIX) : len(PREFIX) + len(stamp)] > stamp:
                break  # キーは時刻順に並んでいる
            item = get_json(self.store, key)
            if item is not None and self.store.claim(key):
                due.append(item)
        return due
