FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY collector_v2.py naming.py net.py ./
COPY seed ./seed
RUN mkdir -p /data/state /data/collector
CMD ["sh", "-c", "while true; do python3 /app/collector_v2.py run --seconds 240; sleep 600; done"]