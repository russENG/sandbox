FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# カレンダー画像の日本語フォント（IPAex ゴシック）
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-ipaexfont-gothic \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install ".[browser]"
# Web ページを見るためのブラウザ（画面なしの Chromium）
RUN playwright install --with-deps --only-shell chromium && rm -rf /var/lib/apt/lists/*

# Cloud Run は PORT 環境変数でポートを指定する
CMD exec uvicorn couple_calendar.line_app:app --host 0.0.0.0 --port ${PORT:-8080}
