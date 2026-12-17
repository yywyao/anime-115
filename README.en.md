# Anime115

[简体中文](README.md) | English

Anime115 is a self-hosted anime tracking and media management suite for NAS and personal servers. It brings Bangumi collections, Mikan Project RSS, 115 cloud transfers, subtitle organization, anime discovery, an airing calendar, and multi-source metadata collection together in one place.

## Highlights

- **Subscriptions and automated transfers**: Follow Mikan RSS feeds, filter by fansub group and quality, and run idempotent transfer jobs with retries, failure queues, and resumable progress.
- **115 cloud integration**: Configure cookies once and let Anime115 create folders, transfer new episodes, and normalize/rename external subtitles.
- **Bangumi integration**: OAuth sign-in, five collection states, ratings, collection sync, and automatic follow actions. Clicking the active collection state again removes the collection.
- **Multilingual artwork and metadata**: The collector aggregates Bangumi, TMDB, AniList, and Mikan metadata and keeps the top ten poster and backdrop candidates per language (Chinese, Japanese, English, and textless) ranked by votes and size.
- **Consistent image rules**: Posters and backdrops only fall back to images of the same type and aspect (no backdrop-to-poster cropping). The textless chain is textless → Japanese → Chinese; without TMDB artwork, Anime115 falls back to AniList, then to the Bangumi cover for posters.
- **Smart defaults**: A fresh install without a TMDB key uses Bangumi artwork by default. Saving a TMDB key for the first time automatically selects Japanese posters and textless backdrops without overriding existing custom preferences.
- **Cover manager and presets**: In Settings, configure each poster/backdrop and language slot with a fixed rank 1–10, random selection from the top N, or random selection from chosen candidates, then apply globally. Search titles by name, preview thumbnails and full-size images, override a single title, and save/apply/delete named presets. Collection cards can optionally use the same TMDB artwork resolver (off by default; falls back to AniList / Bangumi when missing).
- **Grouped settings and unified UI**: Settings is organized into Account & Storage, Artwork & Metadata, Subscriptions & Notifications, and System & Security. Desktop and mobile share the same page shells, filter chips, controls, icon set, and dialog interactions.
- **Discovery, search, and calendar**: Home hero, card discovery feed, seasonal/weekly airing calendar, top-rated list, and related recommendations with non-Japanese titles filtered out. Desktop cards expose quick collection controls on hover.
- **Reliable outbound networking**: Fixed user agent, per-source rate limits and concurrency, exponential backoff with `Retry-After`, request deduplication, timeouts, connection pooling, circuit breaking, and source isolation. SQLite-backed cache, negative caching, conditional requests, stale-while-revalidate, and image caching.
- **Built-in operations**: Status dashboard (`/#/status`) for request counts, cache hit rate, 429/403 responses, latency, and task backlog. In-app updates support update checks, manual/automatic updates, and rollback. Feedback generates redacted diagnostics and opens a prefilled GitHub Issue.
- **Responsive PWA**: Consistent desktop and mobile UI, Service Worker app shell, dark theme, and local image cache.

## Deployment

Docker Compose is recommended (Linux, NAS, or Windows hosts with Docker):

```bash
cd deploy
cp .env.example .env
chmod 600 .env
mkdir -p data/state/app data/secrets web
touch data/secrets/services.json && chmod 600 data/secrets/services.json
docker compose -f compose.example.yaml build web collector
docker compose -f compose.example.yaml up -d web collector
curl -sS http://127.0.0.1:7897/healthz
```

- Frontend sources live in `ab-ui/`; publish `ab-ui/dist/` to `web/` (the example Compose setup handles this).
- See `deploy/Caddyfile.example` for reverse proxy and HTTPS setup.
- The first start initializes the administrator account. Sign in and configure 115 cookies, Bangumi account, and an optional TMDB key in Settings.
- On first start the collector imports the bundled mapping seed and backfills metadata, Chinese summaries, RSS warm-up, and artwork candidates. It also runs without a TMDB key.
- Upgrade, backup, rollback, and host update helper details are in [`deploy/README.md`](deploy/README.md).

## Key Environment Variables

| Variable | Description |
|---|---|
| `ANIME115_STATE_DIR` | State directory (default `/data/state` in container) |
| `ANIME115_WEB_DIR` | Frontend static directory (default `/data/web`) |
| `ANIME115_ACCOUNT_DIR` | Account and KV state directory (default `/data/state/app`) |
| `ANIME115_SERVICES_FILE` | External service credentials JSON (default `/data/secrets/services.json`) |
| `ANIME115_BANGUMI_CLIENT_ID / CLIENT_SECRET / REDIRECT_URI` | Bangumi OAuth credentials injected via environment or secrets |
| `ANIME115_RSS_HOSTS` | Extra allowed RSS hosts, comma-separated (default only `mikanani.me`) |
| `ANIME115_HTTP_UA` | Fixed outbound user agent, default `anime115/<version> (+https://github.com/yywyao/anime-115)` |
| `ANIME115_NET_<SOURCE>_QPS / _CONCURRENCY / _CACHE_TTL` | Per-source overrides for rate limits, concurrency, timeouts, retries, circuit breaking, and cache policy |
| `ANIME115_POSTER_CACHE_MB` | Local image cache limit in MB (default 512) |
| `ANIME115_TRANSFER_CONCURRENCY` | 115 transfer concurrency (default 1) |

## Development and Testing

```bash
# Backend tests
cd server && python -m pytest tests -q

# Frontend type check and build
cd ab-ui && npm run build

# End-to-end tests against a running instance
export ANIME115_TEST_USER=admin ANIME115_TEST_PASS='<password>'
export ANIME115_BASE_URL=http://127.0.0.1:7897
cd ab-ui && npm run test:e2e
```

Full gate: `pwsh tools/ci.ps1` on Windows or `bash tools/ci.sh` on Linux. `python tools/build_release.py` produces a distributable archive containing only source, deployment templates, and documentation while excluding test artifacts and internal working directories.

## Project Layout

```text
server/      FastAPI backend (accounts, transfers, RSS, Bangumi, collector status, updates)
ab-ui/       React + Vite + Tailwind frontend (PWA)
collector/   Standalone metadata collector (Bangumi / TMDB / AniList / Mikan)
deploy/      Docker Compose, environment examples, reverse proxy, update/rollback helpers
tools/       Release builder and CI gate scripts
```

## Security Notes

- Never commit `.env`, `state/`, cookies, TMDB keys, Bangumi secrets, or production databases.
- Expose the service behind HTTPS, restrict access to admin endpoints, and keep regular backups.
- Feedback diagnostics are redacted automatically, but review the report before opening an issue.