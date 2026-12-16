"""共有カレンダーの予定を画像（PNG）にする。スマホの縦長画面で読みやすい形にする。

  - week : 1日1行の予定表（最大14日）
  - month: 月のカレンダー（マスごとに予定のタイトルを3件まで）
"""

from __future__ import annotations

import glob
import io
import os
from datetime import date, timedelta
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

from .gcal import CoupleCalendar, weekday_ja

# Google カレンダーの予定の色 (colorId → 色)
EVENT_COLORS = {
    "1": "#7986cb", "2": "#33b679", "3": "#8e24aa", "4": "#e67c73", "5": "#f6bf26", "6": "#f4511e",
    "7": "#039be5", "8": "#616161", "9": "#3f51b5", "10": "#0b8043", "11": "#d50000",
}
DEFAULT_COLOR = "#039be5"
WIDTH = 1080
BG, INK, MUTED, LINE_C = "#ffffff", "#202124", "#70757a", "#dadce0"
SAT, SUN, TODAY = "#1a73e8", "#d93025", "#e8f0fe"

FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/ipaexfont-gothic/ipaexg.ttf",
    "/usr/share/fonts/**/ipaexg.ttf",
    "/usr/share/fonts/**/NotoSansCJK-Regular.ttc",
    "C:/Windows/Fonts/meiryo.ttc",
    "C:/Windows/Fonts/msgothic.ttc",
    "/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc",
]


@lru_cache(maxsize=1)
def _font_path() -> str | None:
    for pattern in [os.environ.get("CALENDAR_FONT", ""), *FONT_CANDIDATES]:
        if not pattern:
            continue
        hits = glob.glob(pattern, recursive=True)
        if hits:
            return hits[0]
    return None


@lru_cache(maxsize=16)
def font(size: int) -> ImageFont.ImageFont:
    path = _font_path()
    return ImageFont.truetype(path, size) if path else ImageFont.load_default(size)


def _fit(draw: ImageDraw.ImageDraw, text: str, f: ImageFont.ImageFont, width: int) -> str:
    """幅に収まるように末尾を「…」で切る。"""
    if draw.textlength(text, font=f) <= width:
        return text
    while text and draw.textlength(text + "…", font=f) > width:
        text = text[:-1]
    return text + "…"


def _day_color(d: date) -> str:
    return SUN if d.weekday() == 6 else SAT if d.weekday() == 5 else INK


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _events_by_day(cal: CoupleCalendar, first: date, last: date) -> dict[date, list[dict]]:
    """日ごとの予定（終日予定が先、そのあと開始時刻順）。複数日の予定は各日に出す。"""
    days: dict[date, list[dict]] = {first + timedelta(n): [] for n in range((last - first).days + 1)}
    for ev in cal.list_events(first, last):
        s, e = cal.event_bounds(ev)
        all_day = "date" in ev.get("start", {})
        owner = cal.settings.owner_label(cal.detect_owner(ev))
        color = EVENT_COLORS.get(ev.get("colorId") or "", DEFAULT_COLOR)
        title = ev.get("summary") or "(タイトルなし)"
        d = s.date()
        end_day = (e - timedelta(seconds=1)).date()
        while d <= end_day:
            if d in days:
                label = "終日" if all_day else (f"{s:%H:%M}" if d == s.date() else "〜")
                days[d].append({"all_day": all_day, "start": s, "label": label, "title": title,
                                "owner": owner, "color": color})
            d += timedelta(days=1)
    for items in days.values():
        items.sort(key=lambda x: (not x["all_day"], x["start"]))
    return days


def render_week(cal: CoupleCalendar, first: date, days: int = 7) -> bytes:
    days = max(1, min(days, 14))
    last = first + timedelta(days=days - 1)
    by_day = _events_by_day(cal, first, last)
    today = cal.now().date()
    f_title, f_day, f_wd, f_ev, f_small = font(44), font(40), font(26), font(32), font(26)

    row_h = {d: max(110, 30 + 52 * len(items)) for d, items in by_day.items()}
    header = 110
    height = header + sum(row_h.values()) + 20
    img = Image.new("RGB", (WIDTH, height), BG)
    draw = ImageDraw.Draw(img)
    draw.text((40, 32), f"{first:%Y/%m/%d}〜{last:%m/%d} の予定", font=f_title, fill=INK)

    y = header
    for d, items in by_day.items():
        h = row_h[d]
        if d == today:
            draw.rectangle([0, y, WIDTH, y + h], fill=TODAY)
        draw.line([0, y, WIDTH, y], fill=LINE_C, width=2)
        draw.text((40, y + 22), f"{d.month}/{d.day}", font=f_day, fill=_day_color(d))
        draw.text((40, y + 70), f"({weekday_ja(d)})", font=f_wd, fill=_day_color(d))
        if not items:
            draw.text((220, y + 36), "予定なし", font=f_small, fill=MUTED)
        for i, ev in enumerate(items):
            ey = y + 20 + 52 * i
            draw.rounded_rectangle([210, ey + 4, 222, ey + 40], radius=4, fill=ev["color"])
            draw.text((238, ey + 4), ev["label"], font=f_ev, fill=MUTED)
            owner = f"【{ev['owner']}】"
            ow = draw.textlength(owner, font=f_small)
            draw.text((WIDTH - 40 - ow, ey + 10), owner, font=f_small, fill=MUTED)
            draw.text((340, ey + 4), _fit(draw, ev["title"], f_ev, int(WIDTH - 40 - ow - 360)), font=f_ev, fill=INK)
        y += h
    return _png(img)


def render_month(cal: CoupleCalendar, year: int, month: int) -> bytes:
    first = date(year, month, 1)
    next_month = date(year + month // 12, month % 12 + 1, 1)
    grid_start = first - timedelta(days=first.weekday())  # 月曜始まり
    weeks = ((next_month - grid_start).days + 6) // 7
    grid_end = grid_start + timedelta(days=7 * weeks - 1)
    by_day = _events_by_day(cal, grid_start, grid_end)
    today = cal.now().date()
    f_title, f_head, f_num, f_ev = font(48), font(28), font(28), font(22)

    margin, header, head_row = 16, 100, 50
    cell_w = (WIDTH - 2 * margin) // 7
    cell_h = 190
    height = header + head_row + cell_h * weeks + margin
    img = Image.new("RGB", (WIDTH, height), BG)
    draw = ImageDraw.Draw(img)
    draw.text((margin + 20, 26), f"{year}年{month}月", font=f_title, fill=INK)
    for i, wd in enumerate("月火水木金土日"):
        color = SUN if i == 6 else SAT if i == 5 else MUTED
        x = margin + i * cell_w + cell_w // 2 - 14
        draw.text((x, header + 8), wd, font=f_head, fill=color)

    top = header + head_row
    for n in range(7 * weeks):
        d = grid_start + timedelta(days=n)
        x, y = margin + (n % 7) * cell_w, top + (n // 7) * cell_h
        if d == today:
            draw.rectangle([x, y, x + cell_w, y + cell_h], fill=TODAY)
        draw.rectangle([x, y, x + cell_w, y + cell_h], outline=LINE_C, width=1)
        in_month = d.month == month
        draw.text((x + 8, y + 4), str(d.day), font=f_num, fill=_day_color(d) if in_month else LINE_C)
        items = by_day.get(d, [])
        shown = items[:4] if len(items) <= 4 else items[:3]
        for i, ev in enumerate(shown):
            ey = y + 42 + 34 * i
            draw.rounded_rectangle([x + 4, ey, x + cell_w - 4, ey + 30], radius=5, fill=ev["color"])
            text = ev["title"]  # マスが狭いので時刻は出さない（時刻は週の予定表で見る）
            draw.text((x + 8, ey + 3), _fit(draw, text, f_ev, cell_w - 14), font=f_ev, fill="#ffffff")
        if len(items) > len(shown):
            draw.text((x + 8, y + 42 + 34 * 3 + 2), f"他{len(items) - len(shown)}件", font=f_ev, fill=MUTED)
    return _png(img)
