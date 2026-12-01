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
COPY --chown=10001:10001 run.py NOTICE-Catalog-Data.md NOTICE-React-MIT.txt ./
COPY --chown=10001:10001 mikan115/*.py ./mikan115/
COPY --chown=10001:10001 templates/index.html ./templates/
COPY --chown=10001:10001 seed/catalog.sqlite seed/update-manifest.json seed/ai-reviewed-links.json seed/bangumi-zh-hans.json seed/tmdb-original-titles.json seed/tmdb-japanese-logos.json seed/tmdb-japanese-posters.json seed/tmdb-logo-scopes.json ./seed/
COPY --chown=10001:10001 static/artwork-placeholder.svg static/mikan115-ui.js ./static/
COPY --chown=10001:10001 static/assets/mikan115-app.js ./static/assets/
COPY --chown=10001:10001 static/provider-logos/*.svg static/provider-logos/*.png ./static/provider-logos/
COPY --chown=10001:10001 static/seanime/static/css/*.css ./static/seanime/static/css/
COPY --chown=10001:10001 static/seanime/static/js/*.js ./static/seanime/static/js/
COPY --chown=10001:10001 static/seanime/static/js/async/*.js ./static/seanime/static/js/async/
COPY --chown=10001:10001 static/seanime/static/font/*.woff2 ./static/seanime/static/font/
COPY --chown=10001:10001 seanime-web/LICENSE seanime-web/NOTICE.md seanime-web/DEPENDENCY-NOTICES.txt seanime-web/Embla-MIT.txt seanime-web/React-Icons-LICENSE.txt seanime-web/Inter-OFL.txt seanime-web/Noto-Sans-SC-OFL.txt ./seanime-web/
RUN mkdir -p /app/data && chown 10001:10001 /app/data
USER 10001:10001
EXPOSE 8788
CMD ["python", "run.py"]
