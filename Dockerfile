FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MIKAN_HOST=0.0.0.0 MIKAN_PORT=8788
WORKDIR /app
ARG INSTALL_FFPROBE=0
RUN case "$INSTALL_FFPROBE" in \
      0) ;; \
      1) apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/* ;; \
      *) exit 2 ;; \
    esac
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --create-home app
COPY --chown=10001:10001 . .
RUN mkdir -p /app/data && chown 10001:10001 /app/data
USER 10001:10001
EXPOSE 8788
CMD ["python", "run.py"]
