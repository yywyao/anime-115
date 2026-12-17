FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN useradd --system --uid 1000 --user-group --home-dir /app --shell /usr/sbin/nologin anime115 \
    && mkdir -p /data/state /data/collector /data/state/collector-requests \
    && chown -R anime115:anime115 /app /data/state /data/collector
COPY --chown=anime115:anime115 collector_v3.py naming.py net.py ./
COPY --chown=anime115:anime115 seed ./seed
USER anime115
CMD ["python3", "-B", "/app/collector_v3.py", "serve", "--seconds", "240", "--interval", "600"]