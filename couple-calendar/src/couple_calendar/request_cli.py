"""お願い箱の PC 側。Claude Code が使う（gcloud のログインで Cloud Storage を読み書きするので、鍵は要らない）。

  python -m couple_calendar.request_cli watch            依頼が届くまで待ち、届いたら内容を出して終わる
  python -m couple_calendar.request_cli list             まだ返事をしていない依頼
  python -m couple_calendar.request_cli reply ID FILE    FILE の文章を LINE に返し、依頼を箱から消す
  python -m couple_calendar.request_cli progress ID FILE 途中経過を LINE に送る（依頼は箱に残す）

バケットは --bucket か環境変数 STATE_BUCKET で指定する。watch の --skip には、作業中の依頼の ID を並べる。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .reminders import ReminderBook
from .requests import RequestBox
from .store import Store

REPORT_TITLE = "【Claude からの報告】"
PROGRESS_TITLE = "【Claude の途中経過】"
MAX_FAILURES = 10


class GcloudStore:
    """gcloud コマンドで読み書きする Store。"""

    def __init__(self, bucket: str, gcloud: str | None = None) -> None:
        self.root = f"gs://{bucket}/"
        self.gcloud = gcloud or shutil.which("gcloud") or "gcloud"

    def _run(self, *args: str, data: bytes | None = None) -> bytes | None:
        """結果を返す。対象がなければ None、そのほかの失敗は例外。"""
        p = subprocess.run([self.gcloud, "storage", *args], input=data, capture_output=True, timeout=60)
        if p.returncode == 0:
            return p.stdout
        err = p.stderr.decode("utf-8", "replace")
        if "matched no objects" in err or "not found: 404" in err:
            return None
        raise RuntimeError(err.strip()[-500:])

    def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        if self._run("cp", "-", self.root + key, f"--content-type={content_type}", data=data) is None:
            raise RuntimeError("保存先が見つかりません")

    def get_bytes(self, key: str) -> bytes | None:
        return self._run("cat", self.root + key)

    def list_keys(self, prefix: str) -> list[str]:
        out = self._run("ls", f"{self.root}{prefix}**") or b""
        return sorted(line.strip()[len(self.root) :] for line in out.decode("utf-8").splitlines() if line.strip())

    def claim(self, key: str) -> bool:
        return self._run("rm", self.root + key) is not None


def send(store: Store, request_id: str, text: str, now: datetime, *, done: bool) -> bool:
    """依頼のあったトークに文章を送る（サーバーが1分以内に届ける）。依頼がなければ False。"""
    text = text.strip()
    if not text:
        raise ValueError("文章が空です")
    for key in store.list_keys("requests/"):
        if not key.endswith(f"-{request_id}.json"):
            continue
        item = json.loads(store.get_bytes(key) or b"null")
        if item is None:
            return False
        ReminderBook(store, str(now.tzinfo)).add(
            to=item["chat_id"], chat_id=item["chat_id"], when=now, message=text, created_by="Claude",
            title=REPORT_TITLE if done else PROGRESS_TITLE,
        )
        if done:
            store.claim(key)
        return True
    return False


def watch(store: Store, skip: set[str], interval: float, sleep=time.sleep) -> list[dict]:
    """新しい依頼が届くまで待つ。通信の失敗が続いたら例外で終わる（黙って止まらないように）。"""
    failures = 0
    while True:
        try:
            items = [i for i in RequestBox(store).list() if i["id"] not in skip]
            failures = 0
            if items:
                return items
        except (RuntimeError, subprocess.TimeoutExpired):
            failures += 1
            if failures >= MAX_FAILURES:
                raise
        sleep(interval)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=["watch", "list", "reply", "progress"])
    p.add_argument("id", nargs="?")
    p.add_argument("file", nargs="?", type=Path)
    p.add_argument("--bucket", default=os.environ.get("STATE_BUCKET"))
    p.add_argument("--gcloud")
    p.add_argument("--skip", default="", help="作業中の依頼の ID（カンマ区切り）")
    p.add_argument("--interval", type=float, default=60)
    a = p.parse_args()
    if not a.bucket:
        p.error("--bucket を指定してください")
    store = GcloudStore(a.bucket, a.gcloud)
    if a.command in ("watch", "list"):
        items = RequestBox(store).list() if a.command == "list" else watch(store, set(a.skip.split(",")), a.interval)
        print(json.dumps(items, ensure_ascii=False, indent=1))
        return
    if not a.id or not a.file:
        p.error("ID と FILE を指定してください")
    now = datetime.now(ZoneInfo(os.environ.get("TIMEZONE", "Asia/Tokyo")))
    if not send(store, a.id, a.file.read_text("utf-8"), now, done=a.command == "reply"):
        sys.exit("その依頼は見つかりません")
    print("ok")


if __name__ == "__main__":
    main()
