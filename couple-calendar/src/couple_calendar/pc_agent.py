"""自宅の PC で動かす、りまいんたろうの専用ブラウザ（PC 側）。

クラウドに数秒おきに仕事を聞きに行き、頼まれたページを開いて結果を返す。
  - 普段使いの Chrome とは別の、毎回まっさらなブラウザを使う（ログイン情報や履歴には触れない）
  - 自宅内の機器や localhost にはつながない（browser.GuardProxy）
  - 開いたページは agent.log に残る

設定は、引数で渡す JSON ファイル {"url": "https://…run.app", "secret": "…"}。
"""

from __future__ import annotations

import json
import logging
import sys
import time
import urllib.error
import urllib.request
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .browser import BrowserError, WebViewer
from .pc_relay import encode_view

POLL_SECONDS = 4
log = logging.getLogger("pc_agent")


def post(base: str, secret: str, path: str, body: dict) -> dict:
    request = urllib.request.Request(
        base.rstrip("/") + path, data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "X-Agent-Secret": secret},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read())


def run_job(viewer: WebViewer, job: dict) -> dict:
    url = str(job["url"])
    if not url.lower().startswith(("https://", "http://")):
        return {"error": "このアドレスは開けません。"}
    log.info("開きます: %s", url)
    try:
        return {"page": encode_view(viewer.view(url, max(1, min(int(job.get("screen", 1)), 20))))}
    except BrowserError as e:
        return {"error": str(e)}
    except Exception:
        log.exception("ブラウザのエラー")
        return {"error": "ブラウザでエラーが起きました。"}


def main() -> None:
    config_path = Path(sys.argv[1])
    config = json.loads(config_path.read_text(encoding="utf-8-sig"))
    if not config["url"].startswith("https://"):
        raise SystemExit("url は https:// で始まる必要があります")
    handler = RotatingFileHandler(config_path.with_name("agent.log"), maxBytes=500_000, backupCount=2, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler], format="%(asctime)s %(message)s")
    log.info("起動しました")
    viewer, failing = WebViewer(sandbox=True), False
    while True:
        try:
            job = post(config["url"], config["secret"], "/agent/next", {})
            if failing:
                log.info("つながりました")
                failing = False
            if job.get("id"):
                post(config["url"], config["secret"], f"/agent/result/{job['id']}", run_job(viewer, job))
                continue
        except (OSError, ValueError) as e:  # 回線切れ・スリープ明けなど
            if not failing:
                log.warning("つながりません: %s", e)
            failing = True
            time.sleep(30)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
