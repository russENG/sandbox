"""Web ページを本物のブラウザ（ヘッドレス Chromium）で開いて見る。見るだけで、クリックや入力はしない。

JavaScript で表示されるページも読め、画面の写真も撮れる。安全のために:
  - 毎回まっさらな状態で開く（Cookie やログイン情報を持たない）
  - 通信はすべて GuardProxy を通し、インターネット上の公開アドレスにしかつながせない
    （ページやその転送先が、サーバー内部の認証情報の配布元 169.254.169.254 などを読みに行くのを防ぐ）
  - 開ける URL の制限は extras.view_page で行う
"""

from __future__ import annotations

import ipaddress
import logging
import os
import select
import socket
import socketserver
import threading
from dataclasses import dataclass
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

VIEW_WIDTH, VIEW_HEIGHT = 430, 1400  # スマホで読みやすい幅
TEXT_LIMIT = 12000
LINK_LIMIT = 80
ALLOWED_PORTS = (80, 443)
REFUSED_STATUS = (401, 403, 405, 429)  # 自動のブラウザやクラウドからの表示を断るサイトが返す番号
NO_ANSWER = (
    "サイトのサーバーが接続に応答しませんでした。クラウドのサーバーからの接続を止めているサイトか、一時的に止まっているサイトです。"
    "スマホでは開けることが多いです。"
)


class BrowserError(RuntimeError):
    """ページを開けなかった（メッセージはそのまま Claude に見せる）。"""


class NoAnswer(BrowserError):
    """サイトのサーバーが応答しなかった。"""


@dataclass
class PageView:
    url: str
    title: str
    text: str
    links: list[dict]
    screenshot: bytes  # JPEG
    has_more_below: bool
    status: int | None
    via: str = "クラウド"  # どこで開いたか


def connect_public(host: str, port: int) -> socket.socket:
    """名前を引き、公開アドレスのときだけつなぐ（調べたアドレスにそのままつなぐので、後から差し替えられない）。"""
    if port not in ALLOWED_PORTS:
        raise PermissionError(f"port {port}")
    infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    addresses = [i[4][0] for i in infos]
    if not addresses or not all(ipaddress.ip_address(a).is_global for a in addresses):
        raise PermissionError("not a public address")
    return socket.create_connection((addresses[0], port), timeout=15)


class _ProxyHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        client: socket.socket = self.request
        client.settimeout(30)
        upstream = None
        try:
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = client.recv(65536)
                if not chunk or len(head) > 65536:
                    return
                head += chunk
            line, rest = head.split(b"\r\n", 1)
            method, target, version = line.decode("latin-1").split(" ", 2)
            try:
                if method == "CONNECT":
                    host, _, port = target.rpartition(":")
                    upstream = connect_public(host.strip("[]"), int(port))
                    client.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
                else:
                    u = urlsplit(target)
                    if u.scheme != "http" or not u.hostname:
                        raise PermissionError("bad request")
                    upstream = connect_public(u.hostname, u.port or 80)
                    path = (u.path or "/") + (f"?{u.query}" if u.query else "")
                    headers, body = rest.split(b"\r\n\r\n", 1)
                    # 1接続1リクエストにする（つなぎ先を毎回調べ直すため）
                    kept = [h for h in headers.split(b"\r\n")
                            if h.split(b":", 1)[0].strip().lower() not in (b"connection", b"proxy-connection")]
                    upstream.sendall(b"\r\n".join([f"{method} {path} {version}".encode("latin-1"), *kept,
                                                    b"Connection: close"]) + b"\r\n\r\n" + body)
            except (OSError, ValueError) as e:
                name = (urlsplit(target).hostname if "://" in target else target.rpartition(":")[0]) or ""
                self.server.failures[name.lower()] = (  # type: ignore[attr-defined]
                    "このアドレスは開けません。" if isinstance(e, (PermissionError, ValueError))
                    else "サイトのアドレスが見つかりませんでした。URL が間違っているかもしれません。" if isinstance(e, socket.gaierror)
                    else NO_ANSWER
                )
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            self._relay(client, upstream)
        except (OSError, ValueError):
            pass
        finally:
            if upstream is not None:
                upstream.close()

    @staticmethod
    def _relay(a: socket.socket, b: socket.socket) -> None:
        while True:
            ready, _, _ = select.select([a, b], [], [], 60)
            if not ready:
                return
            for s in ready:
                data = s.recv(65536)
                if not data:
                    return
                (b if s is a else a).sendall(data)


class GuardProxy(socketserver.ThreadingTCPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _ProxyHandler)
        self.failures: dict[str, str] = {}  # つなげなかったホスト名 → 理由

    def __enter__(self) -> "GuardProxy":
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *args) -> None:
        self.shutdown()
        self.server_close()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


_LINKS_JS = """() => {
  const seen = new Set(), out = [];
  for (const a of document.querySelectorAll('a[href]')) {
    if (!/^https?:/.test(a.href) || seen.has(a.href)) continue;
    const text = (a.innerText || a.getAttribute('aria-label') || '').trim().replace(/\\s+/g, ' ').slice(0, 80);
    if (!text) continue;
    seen.add(a.href); out.push({text, url: a.href});
  }
  return out;
}"""


def _failure(reason: str) -> BrowserError:
    return NoAnswer(reason) if reason == NO_ANSWER else BrowserError(reason)


class WebViewer:
    def __init__(self, sandbox: bool = False) -> None:
        self._sandbox = sandbox  # Chromium 自身の隔離。PC では必ず使う（コンテナの中では使えない）
        self._lock = threading.Lock()  # メモリを使うので、同時に開くのは1つだけ

    @staticmethod
    def _goto(page, url: str, failures: dict[str, str], host: str):
        """ページを開く。証明書の不足分の取得が間に合わないなど、一時的な失敗なら1回だけ開き直す。"""
        from playwright.sync_api import Error, TimeoutError

        try:
            return page.goto(url, wait_until="domcontentloaded", timeout=30000)
        except TimeoutError:
            raise
        except Error as e:
            log.warning("ページを開けませんでした（%s）: %s", host, e.message.splitlines()[0][:200])
            if "Download is starting" in str(e) or host in failures:
                raise
        page.wait_for_timeout(1500)
        return page.goto(url, wait_until="domcontentloaded", timeout=30000)

    def view(self, url: str, screen: int = 1) -> PageView:
        from playwright.sync_api import Error, TimeoutError, sync_playwright

        # Chromium には、API キーなどの入った環境変数を渡さない
        env = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "HOME", "LANG", "TEMP", "TMP", "SYSTEMROOT")}
        host = (urlsplit(url).hostname or "").lower()
        with self._lock, GuardProxy() as proxy, sync_playwright() as p:
            browser = p.chromium.launch(
                env=env,
                chromium_sandbox=self._sandbox,
                # <-loopback>: 自分自身（localhost）あての通信も proxy に通して止める
                proxy={"server": proxy.url, "bypass": "<-loopback>"},
                args=["--disable-dev-shm-usage", "--disable-quic",
                      "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"],
            )
            try:
                context = browser.new_context(
                    viewport={"width": VIEW_WIDTH, "height": VIEW_HEIGHT}, device_scale_factor=2,
                    is_mobile=True, locale="ja-JP", timezone_id="Asia/Tokyo",
                    accept_downloads=False, service_workers="block",
                )
                page = context.new_page()
                page.set_default_timeout(15000)
                try:
                    response = self._goto(page, url, proxy.failures, host)
                except TimeoutError as e:
                    raise BrowserError("ページの表示に時間がかかりすぎたため、開けませんでした。") from e
                except Error as e:
                    if "Download is starting" in str(e):
                        raise BrowserError("PDF などのファイルは開けません。web_fetch で読んでみてください。") from e
                    raise _failure(proxy.failures.get(host, "ページを開けませんでした。")) from e
                if host in proxy.failures:
                    raise _failure(proxy.failures[host])
                try:
                    page.wait_for_load_state("networkidle", timeout=6000)
                except TimeoutError:
                    pass  # 通信が続くページは、今見えているところまでで読む
                try:
                    if screen > 1:
                        page.evaluate("y => window.scrollTo(0, y)", (screen - 1) * VIEW_HEIGHT)
                        page.wait_for_timeout(1000)
                    return PageView(
                        url=page.url,
                        title=page.title(),
                        text=page.inner_text("body"),
                        links=page.evaluate(_LINKS_JS)[:LINK_LIMIT],
                        screenshot=page.screenshot(type="jpeg", quality=75),
                        has_more_below=page.evaluate(
                            "() => window.scrollY + window.innerHeight + 20 < document.documentElement.scrollHeight"),
                        status=response.status if response else None,
                    )
                except Error as e:
                    raise BrowserError("ページを読み取れませんでした。") from e
            finally:
                browser.close()
