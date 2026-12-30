"""LINE Messaging API の Webhook サーバー（Cloud Run などで動かす）。

エンドポイント:
  POST /callback                LINE からの Webhook（署名を検証する）
  POST /tasks/sync-work-trips   仕事のカレンダーの出張・移動を取り込む（Cloud Scheduler から X-Cron-Secret 付きで呼ぶ）
  POST /tasks/send-reminders    時刻が来たリマインドを送る（Cloud Scheduler から毎分、X-Cron-Secret 付きで呼ぶ）
  GET  /media/<名前>.png        LINE に送ったカレンダー画像（LINE のサーバーが取りに来る）
  POST /agent/next, /agent/result/<id>  PC の Chrome の拡張機能とのやりとり（X-Agent-Secret 付き）
  GET  /healthz                 ヘルスチェック

テキストと画像のメッセージを受け付ける。
  - 1:1 トーク: 送られたテキスト・画像にそのまま応答する。画像を複数枚まとめて送ったときは、全部そろってから1回で読む
  - グループ   : 呼びかけがなくても、すべてのテキストに応答する（「りまいんたろう、〜」やメンションの部分は取り除いて読む）。
                 グループに送られた画像は少しの間覚えておき、次のテキスト（「これ入れて」など）と一緒に読む
"""

from __future__ import annotations

import hmac
import json
import logging
import threading
import time
from collections import OrderedDict
from datetime import datetime
from importlib.util import find_spec
from dataclasses import dataclass, field
from typing import Callable, Sequence

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse, Response
from linebot.v3 import WebhookParser
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    ApiClient,
    Configuration,
    ImageMessage,
    MessagingApi,
    MessagingApiBlob,
    PushMessageRequest,
    ReplyMessageRequest,
    ShowLoadingAnimationRequest,
    TextMessage,
)
from linebot.v3.messaging.exceptions import ApiException
from linebot.v3.webhooks import (
    GroupSource,
    ImageMessageContent,
    MessageEvent,
    RoomSource,
    TextMessageContent,
    UserSource,
)

from .concierge import IMAGE_ONLY_TEXT, Concierge
from .config import Member, Settings, get_settings
from .extras import Extras, GmailSender, MediaStore
from .browser import WebViewer
from .gcal import CoupleCalendar
from .history import ChatHistory
from .images import ImageInput, prepare_image
from .pc_relay import MAX_RESULT_BYTES, FallbackViewer, PcRelay
from .reminders import ReminderBook
from .requests import RequestBox
from .store import GcsStore, MemoryStore
from .work_sync import WorkTripSync, build_sync

log = logging.getLogger(__name__)

LINE_TEXT_LIMIT = 5000
LINE_MAX_MESSAGES = 5
MAX_IMAGES_PER_TURN = 10
IMAGE_SET_TTL = 10 * 60  # まとめ送りの画像がそろうのを待つ時間（秒）
GROUP_IMAGE_TTL = 15 * 60  # グループの画像を覚えておく時間（秒）
MAX_GROUP_IMAGES = 4
HONORIFICS = ("さん", "くん", "君", "ちゃん", "様")
SEPARATORS = " 、,，:：　!！"


def split_for_line(text: str, limit: int = LINE_TEXT_LIMIT - 100) -> list[str]:
    """LINE の1メッセージの文字数上限に合わせて分割する（最大5通）。"""
    chunks: list[str] = []
    rest = text.strip()
    while rest and len(chunks) < LINE_MAX_MESSAGES:
        if len(rest) <= limit:
            chunks.append(rest)
            break
        cut = rest.rfind("\n", 0, limit)
        cut = cut if cut > limit // 2 else limit
        chunks.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    return chunks or ["（空のメッセージ）"]


def _remove_span(text: str, index: int, length: int) -> str:
    """メンション部分（@名前）を取り除く。

    LINE の index/length は UTF-16 単位のことがあり、絵文字が前にあると Python の文字位置とずれる。
    両方で切ってみて、「@」で始まる方を採用する。
    """
    by_char = text[index : index + length]
    if by_char.startswith("@"):
        return text[:index] + text[index + length :]
    units = text.encode("utf-16-le")
    head, mention, tail = units[: index * 2], units[index * 2 : (index + length) * 2], units[(index + length) * 2 :]
    try:
        if mention.decode("utf-16-le").startswith("@"):
            return head.decode("utf-16-le") + tail.decode("utf-16-le")
    except UnicodeDecodeError:
        pass
    return text[:index] + text[index + length :]


@dataclass
class _ImageSet:
    created: float
    images: dict[int, ImageInput] = field(default_factory=dict)


@dataclass
class _Chat:
    member: Member | None
    user_id: str | None
    chat_id: str | None
    direct: bool  # 1:1 トークか


def _record_text(answer: str) -> str:
    """履歴に残す返信の文章（メールの下書きやリマインドの予約内容、画像を送ったことも含める）。"""
    parts = [*getattr(answer, "notices", ()), str(answer)]
    if getattr(answer, "image_urls", ()):
        parts.append(f"（画像を{len(answer.image_urls)}枚送信）")
    return "\n".join(parts)


def extra_messages(answer: str) -> list:
    """返信の文章のほかに送るメッセージ（メールの下書きなどの文章と、カレンダー画像）。"""
    notices = [TextMessage(text=t[: LINE_TEXT_LIMIT]) for t in getattr(answer, "notices", ())]
    images = [ImageMessage(original_content_url=u, preview_image_url=u) for u in getattr(answer, "image_urls", ())]
    return notices + images


def _compose(text: str, extra: Sequence) -> list:
    """返信の文章 → 画像の順に並べる。ただしメールの下書きなどの文章は、返信（「送ってよいですか？」）の前に置く。

    LINE は1回に5通までなので、超える分は文章の後ろを削る。
    """
    notices = [m for m in extra if isinstance(m, TextMessage)]
    images = [m for m in extra if not isinstance(m, TextMessage)]
    room = max(1, LINE_MAX_MESSAGES - len(notices) - len(images))
    texts = [TextMessage(text=t) for t in split_for_line(text)][:room]
    return (notices + texts + images)[:LINE_MAX_MESSAGES]


class LineBot:
    def __init__(
        self,
        settings: Settings,
        concierge: Concierge,
        clock: Callable[[], float] = time.monotonic,
        *,
        reminders: ReminderBook | None = None,
        media: MediaStore | None = None,
        history: ChatHistory | None = None,
    ) -> None:
        if not settings.line_channel_secret or not settings.line_channel_access_token:
            raise RuntimeError("LINE_CHANNEL_SECRET と LINE_CHANNEL_ACCESS_TOKEN を設定してください。")
        self.settings = settings
        self.concierge = concierge
        self.reminders = reminders
        self.media = media
        self.history = history
        self.pc_relay: PcRelay | None = None
        self.parser = WebhookParser(settings.line_channel_secret)
        self._line_config = Configuration(access_token=settings.line_channel_access_token)
        self._clock = clock
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._image_sets: dict[str, _ImageSet] = {}
        self._group_images: dict[str, list[tuple[float, ImageInput]]] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ LINE API

    def reply(self, reply_token: str, text: str, extra: Sequence = ()) -> list[str]:
        """返信して、送ったメッセージの ID を返す（リプライで引用されたときに、どの返信か分かるように記録する）。"""
        with ApiClient(self._line_config) as client:
            resp = MessagingApi(client).reply_message(
                ReplyMessageRequest(reply_token=reply_token, messages=_compose(text, extra))
            )
        return [m.id for m in (getattr(resp, "sent_messages", None) or [])]

    def push(self, to: str, text: str, extra: Sequence = ()) -> list[str]:
        with ApiClient(self._line_config) as client:
            resp = MessagingApi(client).push_message(PushMessageRequest(to=to, messages=_compose(text, extra)))
        return [m.id for m in (getattr(resp, "sent_messages", None) or [])]

    def show_loading(self, user_id: str) -> None:
        """「入力中…」のアニメーションを出す（1:1 トークのみ対応）。失敗しても処理は続ける。"""
        try:
            with ApiClient(self._line_config) as client:
                MessagingApi(client).show_loading_animation(
                    ShowLoadingAnimationRequest(chat_id=user_id, loading_seconds=60)
                )
        except Exception:
            log.warning("ローディング表示に失敗しました", exc_info=True)

    def download_content(self, message_id: str) -> bytes:
        """送られた画像の中身を LINE から取得する（Webhook にはメッセージIDしか入っていない）。"""
        with ApiClient(self._line_config) as client:
            return bytes(MessagingApiBlob(client).get_message_content(message_id))

    def respond(self, reply_token: str, chat_id: str | None, text: str) -> None:
        """返信する。返信トークンが使えなかったとき（処理に時間がかかって期限が切れた等）だけプッシュで送る。

        返信は無料で通数にも数えられないが、プッシュは月の無料通数を使う。
        text が Concierge の返信（Answer）なら、カレンダー画像やメールの下書きも一緒に送る。
        """
        extra = extra_messages(text)
        try:
            ids = self.reply(reply_token, text, extra)
        except ApiException as e:
            if e.status != 400 or not chat_id:
                raise
            log.warning("返信トークンが使えなかったため、プッシュで送ります: %s", e.reason)
            ids = self.push(chat_id, text, extra)
        self._record(chat_id, self.settings.concierge_name, _record_text(text), message_ids=ids or ())

    # ---- 履歴

    def _now(self) -> datetime:
        return self.concierge.calendar.now()

    def _record(self, chat_id: str | None, speaker: str, text: str, *, at: datetime | None = None, **kw) -> None:
        """トークの履歴に残す。記録に失敗しても、返信は止めない。"""
        if self.history is None:
            return
        try:
            self.history.record(chat_id, speaker=speaker, text=text, at=at or self._now(), **kw)
        except Exception:
            log.warning("トーク履歴の記録に失敗しました", exc_info=True)

    def _record_incoming(self, event: MessageEvent, chat: "_Chat", text: str) -> None:
        self._record(
            chat.chat_id,
            chat.member.name if chat.member else "不明",
            text,
            message_ids=[event.message.id],
            quoted_message_id=getattr(event.message, "quoted_message_id", None),
        )

    def send_due_reminders(self, now: datetime) -> int:
        """時刻が来たリマインドを送る（プッシュなので、月の無料通数を使う）。送った件数を返す。"""
        if self.reminders is None:
            return 0
        sent = 0
        for r in self.reminders.take_due(now):
            title = r.get("title")  # Claude Code からの報告なら入っている
            text = f"{title or '【リマインド】'}\n{r['message']}"
            try:
                ids = self.push(r["to"], text)
            except Exception:
                retry = self.reminders.put_back(r)
                log.exception("リマインドの送信に失敗しました（%s）: %s", "次の回にもう一度送ります" if retry else "あきらめます", r.get("id"))
                continue
            sent += 1
            log.info("リマインドを送りました: id=%s at=%s to=%s", r.get("id"), r.get("at"), r.get("to"))
            self._record(r["to"], title or f"{self.settings.concierge_name}（リマインド）", text, at=now, message_ids=ids or ())
        return sent

    # ------------------------------------------------------------------ Webhook

    def _first_time(self, webhook_event_id: str | None) -> bool:
        """同じイベントの再送を一度だけ処理する。"""
        if not webhook_event_id:
            return True
        with self._lock:
            if webhook_event_id in self._seen:
                return False
            self._seen[webhook_event_id] = None
            while len(self._seen) > 1000:
                self._seen.popitem(last=False)
            return True

    def _chat(self, event: MessageEvent) -> _Chat:
        source = event.source
        user_id = getattr(source, "user_id", None)
        if isinstance(source, GroupSource):
            chat_id, direct = source.group_id, False
        elif isinstance(source, RoomSource):
            chat_id, direct = source.room_id, False
        else:
            chat_id, direct = user_id, True
        return _Chat(self.settings.member_by_line_id(user_id), user_id, chat_id, direct)

    def _addressed_text(self, message: TextMessageContent) -> str | None:
        """グループでボット宛てのメッセージなら、呼びかけ部分を除いた本文を返す。宛てでなければ None。"""
        text = message.text
        mentionees = getattr(message.mention, "mentionees", None) or []
        self_mentions = [m for m in mentionees if getattr(m, "is_self", False)]
        if self_mentions:
            for m in sorted(self_mentions, key=lambda m: m.index, reverse=True):
                text = _remove_span(text, m.index, m.length)
            return text.strip()
        stripped = text.strip()
        # 「りまいん」と「りまいんたろう」の両方があるときに備え、長い呼び方から順に試す
        for word in sorted(self.settings.group_trigger_words, key=len, reverse=True):
            if stripped.startswith(word):
                rest = stripped[len(word) :]
                for honorific in HONORIFICS:  # 「りまいんたろうさん、〜」も呼びかけとして扱う
                    if rest.startswith(honorific):
                        rest = rest[len(honorific) :]
                        break
                return rest.lstrip(SEPARATORS).strip()
        return None

    def handle_events(self, events: list) -> None:
        for event in events:
            if not isinstance(event, MessageEvent):
                continue
            if not isinstance(event.message, (TextMessageContent, ImageMessageContent)):
                continue
            if not self._first_time(event.webhook_event_id):
                continue
            chat = self._chat(event)
            try:
                if isinstance(event.message, ImageMessageContent):
                    self.handle_image(event, chat)
                else:
                    self.handle_text(event, chat)
            except Exception:
                log.exception("メッセージの処理に失敗しました")
                try:
                    self.respond(
                        event.reply_token, chat.chat_id, "ごめんなさい、エラーが起きました。少し時間をおいてもう一度お試しください。"
                    )
                except Exception:
                    log.exception("エラー通知の送信にも失敗しました")

    # ---- テキスト

    def handle_text(self, event: MessageEvent, chat: _Chat) -> None:
        text = event.message.text.strip()

        # 「ID」と送ると、設定に使う ID を返す（メンバー、またはセットアップモード中のみ）
        if text.upper() in ("ID", "ＩＤ") and (chat.member or self.settings.line_setup_mode):
            lines = [f"あなたのユーザーID: {chat.user_id}"]
            if not chat.direct:
                lines.append(f"このトークのID: {chat.chat_id}")
            self.reply(event.reply_token, "\n".join(lines))
            return

        if chat.member is None:
            # 夫婦以外からのメッセージには応答しない（カレンダーを守るため）
            log.info("未登録のユーザーからのメッセージを無視しました: %s", chat.user_id)
            if self.settings.line_setup_mode and chat.direct:
                self.reply(
                    event.reply_token,
                    f"セットアップ中です。あなたのユーザーIDは\n{chat.user_id}\nです。"
                    "MEMBER1_LINE_USER_ID または MEMBER2_LINE_USER_ID に設定してください。",
                )
            return

        if not chat.direct:
            # グループでも呼びかけなしで応答する。呼びかけがあれば、その部分を除いて読む
            addressed = self._addressed_text(event.message)
            if addressed is not None:
                text = addressed

        if text in ("リセット", "reset"):
            self.concierge.reset(chat.chat_id)
            self._take_group_images(chat.chat_id)
            self.reply(event.reply_token, "会話をリセットしました。")
            self._record(chat.chat_id, "（システム）", "会話をリセットしました", reset=True)
            return

        images: list[ImageInput] = []
        if chat.direct:
            self.show_loading(chat.user_id)
        else:
            images = self._take_group_images(chat.chat_id)
            if images:
                text = (
                    f"{text or IMAGE_ONLY_TEXT}\n"
                    f"（このトークに少し前に送られた画像を{len(images)}枚添付します。発言の内容に関係するときだけ使ってください）"
                )

        quoted = getattr(event.message, "quoted_message_id", None)
        try:
            answer = self.concierge.reply(chat.chat_id, chat.member.name, text, images, quoted_message_id=quoted)
        finally:
            # 今の発言は、返信を考えたあとに記録する（考える前に記録すると、履歴と今の発言が二重に渡る）
            self._record_incoming(event, chat, event.message.text.strip())
        self.respond(event.reply_token, chat.chat_id, answer)

    # ---- 画像

    def handle_image(self, event: MessageEvent, chat: _Chat) -> None:
        if chat.member is None:
            log.info("未登録のユーザーからの画像を無視しました: %s", chat.user_id)
            return
        message: ImageMessageContent = event.message
        if chat.direct:
            self.show_loading(chat.user_id)

        provider = getattr(message.content_provider, "type", "line")
        if provider != "line":
            if chat.direct:
                self.respond(event.reply_token, chat.chat_id, "この画像は読み込めませんでした。保存してから送り直してみてください。")
            return
        try:
            image = prepare_image(self.download_content(message.id))
        except ValueError:
            if chat.direct:
                self.respond(event.reply_token, chat.chat_id, "この画像は読み込めませんでした。別の形式で送り直してみてください。")
            return

        if not chat.direct:
            self._remember_group_image(chat.chat_id, image)  # 次のテキストと一緒に読む
            self._record_incoming(event, chat, "（画像）")
            return

        image_set = message.image_set
        if image_set is not None and (image_set.total or 0) > 1:
            images = self._collect_image_set(image_set.id, image_set.index, image_set.total, image)
            if images is None:
                return  # まだ全部そろっていない。最後の1枚が届いたときにまとめて返信する
        else:
            images = [image]

        text = None
        if len(images) > MAX_IMAGES_PER_TURN:
            images = images[:MAX_IMAGES_PER_TURN]
            text = f"{IMAGE_ONLY_TEXT}（画像が多いため、最初の{MAX_IMAGES_PER_TURN}枚だけ添付しています。残りは分けて送るよう伝えてください）"
        try:
            answer = self.concierge.reply(chat.chat_id, chat.member.name, text, images)
        finally:
            self._record_incoming(event, chat, f"（画像{len(images)}枚）" if len(images) > 1 else "（画像）")
        self.respond(event.reply_token, chat.chat_id, answer)

    def _collect_image_set(
        self, set_id: str, index: int | None, total: int, image: ImageInput
    ) -> list[ImageInput] | None:
        """まとめ送りの画像をためる。全部そろったら番号順のリストを返し、まだなら None。"""
        now = self._clock()
        with self._lock:
            for key in [k for k, s in self._image_sets.items() if now - s.created > IMAGE_SET_TTL]:
                del self._image_sets[key]
            bucket = self._image_sets.setdefault(set_id, _ImageSet(created=now))
            slot = index if index and index not in bucket.images else max(bucket.images, default=0) + 1
            bucket.images[slot] = image
            if len(bucket.images) < total:
                return None
            del self._image_sets[set_id]
            return [bucket.images[k] for k in sorted(bucket.images)]

    def _remember_group_image(self, chat_id: str, image: ImageInput) -> None:
        now = self._clock()
        with self._lock:
            kept = [(t, img) for t, img in self._group_images.get(chat_id, []) if now - t <= GROUP_IMAGE_TTL]
            kept.append((now, image))
            self._group_images[chat_id] = kept[-MAX_GROUP_IMAGES:]

    def _take_group_images(self, chat_id: str) -> list[ImageInput]:
        now = self._clock()
        with self._lock:
            stored = self._group_images.pop(chat_id, [])
        return [img for t, img in stored if now - t <= GROUP_IMAGE_TTL]


def _default_bot() -> LineBot:
    settings = get_settings()
    calendar = CoupleCalendar(settings)
    if settings.state_bucket:
        store = GcsStore(settings.state_bucket)
    else:
        log.warning("STATE_BUCKET が未設定のため、リマインドなどをメモリに置きます（再起動で消えます）")
        store = MemoryStore()
    reminders = ReminderBook(store, settings.timezone)
    media = MediaStore(store, settings.public_base_url) if settings.public_base_url else None
    mailer = (
        GmailSender(settings.gmail_address, settings.gmail_app_password)
        if settings.gmail_address and settings.gmail_app_password
        else None
    )
    browser = WebViewer() if settings.browser and find_spec("playwright") else None
    pc_relay = PcRelay() if browser and settings.pc_agent_secret else None
    if browser and pc_relay:
        browser = FallbackViewer(browser, pc_relay)
    extras = Extras(settings, calendar, store, reminders, media=media, mailer=mailer, browser=browser,
                    requests=RequestBox(store) if settings.claude_requests else None)
    history = ChatHistory(store, settings.timezone)
    concierge = Concierge(settings, calendar, extras=extras, history=history)
    bot = LineBot(settings, concierge, reminders=reminders, media=media, history=history)
    bot.pc_relay = pc_relay
    return bot


def create_app(
    bot_factory: Callable[[], LineBot] = _default_bot,
    sync_factory: Callable[[], WorkTripSync] = build_sync,
) -> FastAPI:
    app = FastAPI(title="Couple Calendar Concierge")
    state: dict[str, object] = {}
    lock = threading.Lock()
    sync_lock = threading.Lock()

    def get_bot() -> LineBot:
        with lock:
            if "bot" not in state:
                state["bot"] = bot_factory()
            return state["bot"]  # type: ignore[return-value]

    def get_sync() -> WorkTripSync:
        with lock:
            if "sync" not in state:
                state["sync"] = sync_factory()
            return state["sync"]  # type: ignore[return-value]

    def run_sync(sync: WorkTripSync) -> dict:
        if not sync_lock.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="already running")
        try:
            return sync.run().to_dict()
        finally:
            sync_lock.release()

    @app.get("/healthz")
    def healthz() -> PlainTextResponse:
        return PlainTextResponse("ok")

    @app.post("/callback")
    async def callback(request: Request) -> PlainTextResponse:
        signature = request.headers.get("x-line-signature", "")
        body = (await request.body()).decode("utf-8")
        bot = get_bot()
        try:
            events = bot.parser.parse(body, signature)
        except InvalidSignatureError:
            raise HTTPException(status_code=400, detail="invalid signature")
        # LINE の返信トークンは使い切りなので、返信を送り終えてから 200 を返す
        await run_in_threadpool(bot.handle_events, events)
        return PlainTextResponse("OK")

    def check_cron(request: Request, secret: str | None) -> None:
        given = request.headers.get("x-cron-secret", "")
        if not secret or not hmac.compare_digest(given.encode(), secret.encode()):
            raise HTTPException(status_code=403, detail="forbidden")

    @app.post("/tasks/sync-work-trips")
    async def sync_work_trips(request: Request) -> dict:
        sync = get_sync()
        check_cron(request, sync.settings.cron_secret)
        return await run_in_threadpool(run_sync, sync)

    @app.post("/tasks/send-reminders")
    async def send_reminders(request: Request) -> dict:
        bot = get_bot()
        check_cron(request, bot.settings.cron_secret)
        now = bot.concierge.calendar.now()
        return {"sent": await run_in_threadpool(bot.send_due_reminders, now)}

    def get_relay(request: Request) -> PcRelay:
        bot = get_bot()
        secret, given = bot.settings.pc_agent_secret, request.headers.get("x-agent-secret", "")
        if bot.pc_relay is None or not secret or not hmac.compare_digest(given.encode(), secret.encode()):
            raise HTTPException(status_code=403, detail="forbidden")
        return bot.pc_relay

    @app.post("/agent/next")
    async def agent_next(request: Request) -> dict:
        relay = get_relay(request)
        try:
            hosts = (await request.json()).get("hosts") or []
        except (ValueError, AttributeError):
            hosts = []
        return relay.next_job(hosts if isinstance(hosts, list) else [])

    @app.post("/agent/result/{job_id}")
    async def agent_result(job_id: str, request: Request) -> dict:
        relay = get_relay(request)
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_RESULT_BYTES:
                raise HTTPException(status_code=413, detail="too large")
        try:
            result = json.loads(body)
        except ValueError:
            result = None
        if not isinstance(result, dict):
            raise HTTPException(status_code=400, detail="bad request")
        return {"ok": relay.finish(job_id, result)}

    @app.get("/media/{name}")
    async def media(name: str) -> Response:
        bot = get_bot()
        data = await run_in_threadpool(bot.media.get, name) if bot.media else None
        if data is None:
            raise HTTPException(status_code=404, detail="not found")
        return Response(content=data, media_type="image/jpeg" if name.endswith(".jpg") else "image/png", headers={"Cache-Control": "private, max-age=86400"})

    return app


logging.basicConfig(level=logging.INFO)
app = create_app()
