FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# カレンダー画像の日本語フォント（IPAex ゴシック）と、playwright が使う libatomic
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-ipaexfont-gothic libatomic1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install ".[browser]"
# Web ページを見るためのブラウザ（画面なしの Chromium）
RUN playwright install --with-deps --only-shell chromium && rm -rf /var/lib/apt/lists/*
# ブラウザが起動しないイメージを本番に出さないための確認
RUN python -c "import couple_calendar.line_app; from playwright.sync_api import sync_playwright as s; p = s().start(); b = p.chromium.launch(); g = b.new_page(); g.set_content('ok'); assert g.screenshot(); b.close(); p.stop()"

# Cloud Run は PORT 環境変数でポートを指定する
CMD exec uvicorn couple_calendar.line_app:app --host 0.0.0.0 --port ${PORT:-8080}
