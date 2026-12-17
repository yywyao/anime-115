# syntax=docker/dockerfile:1
# anime115 自有镜像：门户 Web + 转存引擎 + 账号系统（不依赖任何第三方镜像）
FROM python:3.14-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e

ARG PIP_INDEX_URL=
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    ANIME115_STATE_DIR=/data/state \
    ANIME115_WEB_DIR=/data/web \
    ANIME115_SERVICES_FILE=/data/secrets/services.json \
    ANIME115_ACCOUNT_DIR=/data/state/app

WORKDIR /app

COPY requirements.txt ./
RUN if [ -n "$PIP_INDEX_URL" ]; then pip install --require-hashes -i "$PIP_INDEX_URL" -r requirements.txt; else pip install --require-hashes -r requirements.txt; fi \
    && useradd --system --uid 1000 --user-group --home-dir /app --shell /usr/sbin/nologin anime115

COPY anime115 ./anime115
COPY manage.py ./manage.py

USER anime115
EXPOSE 7897

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:7897/healthz', timeout=3)"]

CMD ["python", "-m", "uvicorn", "anime115.server:app", "--host", "0.0.0.0", "--port", "7897"]