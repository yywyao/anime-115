# Changelog

## Unreleased

The first public release is in development. The proposed version is `v0.1.0`.

- Added a monthly episode calendar with day mosaics, local archive updates, and separate personal filters. Refined the mobile navigation dock and keyboard handling.
- Matched shared feed entries using confirmed torrent hashes and preserved the source list across later polls. Separated release labels from measured media streams.
- Added optional year-based poster maintenance. New TMDB portrait candidates must have an explicit neutral language tag.
- Switched local publishing to native moves that reject collisions and cross-device moves. Cloud organization leaves the source directory in place.
- Third-party collection synchronization is outside the v0.1.0 acceptance scope. Existing integrations and saved data are retained.

- Added a Chinese Auto Downloader page for rules, previews, manual checks, review, queues, and history. Downloads use the existing 115 workflow and can continue to VPS after cloud organization.
- Added optional AniList home rankings and exact-ID artwork fallbacks, and removed the title logo from the detail view while preserving its metadata and cache.
- Fixed cold and stale Bangumi episode pagination for long-running series.
- Added OpenList service settings and an optional managed deployment profile. Managed storage service settings now have persistent volumes.
- Hardened storage endpoint changes, feedback redaction and update compatibility checks for new automation and storage data.
- Added bilingual deployment documentation and recorded the distribution checks that apply to release artifacts.
- Fixed missing artwork by queuing TMDB refreshes and using exact work and episode matches from the enabled fallback providers.
- Added resumable downloads for 115 files with a matching upstream ETag and verified byte range. Auto Downloader rules can choose a subdirectory within their organized VPS library path.
- Added in-place library registration for managed Sonarr and excluded the historical catalog snapshot from the commit tree, Docker build, update manifest, and portable archive.
- Added independent media roots for 115 and VPS, existing-folder approval for Auto Downloader, and season directories with stable, identity-verified Chinese series names.
- Added content-verified file reuse and kept conflicting files intact. Managed Sonarr verifies the imported file against the resolved TVDB episodes and leaves the Anime115 path in place.
- Restored VPS subset downloads, FFprobe controls, batch results, and work-based setup for existing RSS providers in the Seanime frontend.
- Expanded opt-in notifications across the existing delivery channels. Added background Bangumi season discovery, incremental mapping refreshes, and configurable refresh intervals with per-source diagnostics.
- Added the GPL-3.0-only license for Anime115-authored source and retained upstream and third-party notices in the portable package.
- Updated OpenSSL in the Debian application image and updated the Python cryptography wheels to include their upstream OpenSSL security release.

See the [release licensing review](docs/release-licensing.md) for current distribution status.
