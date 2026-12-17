FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY collector_v3.py naming.py net.py ./
COPY seed ./seed
RUN mkdir -p /data/state /data/collector
CMD ["python3", "-B", "/app/collector_v3.py", "serve", "--seconds", "240", "--interval", "600"]