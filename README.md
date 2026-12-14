# Anime115

[Local trial and maintenance](docs/public-jobs.md)

**Self-hosted anime automation and media library management for 115 Cloud.**

[![简体中文](https://img.shields.io/badge/Language-简体中文-2563eb?style=flat-square)](README.zh-CN.md)

Anime115 brings anime discovery, multi-source RSS subscriptions, cloud transfers, media organization, VPS downloads and STRM libraries into a single self-hosted workflow. It integrates with Emby, Jellyfin and Plex.

[Quick Start](#quick-start) · [Roadmap](#project-goals-and-roadmap) · [User Guide](docs/usage.md) · [Automation Guide](docs/automation.md) · [Issues](https://github.com/yywyao/anime-115/issues)

## Release status

This branch is preparing the first public release. The release requires an end-to-end transfer to 115 and download from 115 to a VPS, managed storage acceptance, and a review of software and data distribution rights. See [CHANGELOG.md](CHANGELOG.md) and the [release licensing review](docs/release-licensing.md).

## Features

| Feature | Description |
| --- | --- |
| Anime catalog | Seasonal browsing, title search, and Bangumi and TMDB metadata synchronization |
| Automated subscriptions | Multi-source RSS from Mikan Project, Anime Garden, Nyaa and ACG.RIP; aggregated subscriptions, global preferences, calendar, missing-episode collection and archiving |
| Release management | Batch magnet import, cross-source deduplication, quality scoring, release selection and version upgrades |
| Media organization | Season and episode validation, batch completeness checks, customizable naming and directory templates, and external subtitle matching |
| Library management | Three storage targets: 115 Cloud, VPS and STRM; independent inventory tracking, automated ingestion and link repair |
| Media server integration | Automatic library refresh for Emby, Jellyfin and Plex, with optional NFO metadata |
| Storage and scheduling | Managed directory scanning, media reconciliation and registration, VPS traffic quotas, disk thresholds, bandwidth limits and download schedules |
| Media inspection | Optional FFprobe inspection of local video, audio and subtitle tracks |
| System maintenance | Incremental updates, version rollback and optional notifications |

## Project Goals and Roadmap

Anime115 aims to become a self-hosted media management platform tailored to Chinese-speaking anime enthusiasts, bringing discovery, cross-platform personal collections, automated subscriptions, multi-provider cloud storage and media libraries together while keeping deployment straightforward, data under user control and resource consumption manageable.

The following work is planned or in development. These features have not all been merged into the public default branch or validated in production.

- [ ] **Account system:** extend the existing local account system with improved account management, permissions and personal settings.
- [ ] **Bangumi integration:** personal access token binding, collection and tracking synchronization, improved Chinese metadata and rating displays.
- [ ] **Multi-platform account integration:** add AniList and MyAnimeList (MAL) authentication and account linking alongside Bangumi, allowing users to connect multiple external accounts to a single local account.
- [ ] **Cross-platform synchronization:** synchronize anime collections, watchlists, tracking status and episode progress across connected Bangumi, AniList and MyAnimeList accounts, with configurable synchronization preferences and conflict handling.
- [ ] **Multi-cloud storage:** extend support beyond 115 Cloud to additional cloud storage providers through a modular integration layer, with provider-specific authentication, storage management and compatible media library workflows.
- [ ] **Web interface:** refine the home page hero, background gradients, title details, release selection, responsive interactions and visual consistency.
- [ ] **Release selection:** improve multi-source aggregation, especially Mikan Project and Anime Garden, with filtering, selection, cloud transfers, VPS downloads and STRM ingestion.
- [ ] **Metadata and artwork:** improve season/episode mapping, episode thumbnails, season-specific posters and backdrops; evaluate AniList as a supplementary artwork source.
- [ ] **Performance:** improve local catalog data, persistent image caching, background synchronization and home page loading, reducing reliance on live external API requests.
- [ ] **Personal tracking:** refine the release calendar, personal collections, automation toggles and relevant external links.
- [ ] **Reliability and security:** strengthen security review, automated regression testing and end-to-end validation with real 115 Cloud, VPS, STRM and media players.

The roadmap describes development goals rather than released functionality. Implementation and release order may change.

## Quick Start

**Requirements:** Git, Python 3.12+, Docker, Docker Compose v2, and an available 115 account with a supported third-party client cookie for cloud downloading.

```bash
git clone https://github.com/yywyao/anime-115.git
cd anime-115
python3 tools/start.py
```

The startup script initializes private configuration and starts Anime115, AList and Sonarr while preserving existing settings.

Default address: **http://127.0.0.1:8788**

For remote deployments, use SSH port forwarding:

```bash
ssh -L 8788:127.0.0.1:8788 user@server
```

For public access, an HTTPS reverse proxy is recommended. See the [Caddy configuration example](deploy/Caddyfile.example). Set `MIKAN_SECURE_COOKIE=1` in `.env`, then run `docker compose up -d`. AList and Sonarr are accessible only on the internal container network by default.

### Initial Setup

1. Create an administrator account using `MIKAN_SETUP_TOKEN` from your private `.env` file.
2. Verify your 115 cookie in Settings and save the cloud transfer directory.
3. Configure TMDB API access, media servers and download limits as needed.

The [deployment guide](docs/usage.md#受管文件服务) describes the OpenList profile and how to use one file service at a time. Administrators may enable the AniList ranking with `MIKAN_ANILIST_ENABLED=1` where their use is authorized under the [AniList API terms](https://docs.anilist.co/guide/terms-of-use).

## Workflow

```mermaid
flowchart LR
    A["Anime catalog / RSS / Magnets"] --> B["Filtering, quality scoring and deduplication"]
    B --> C["115 Cloud download"]
    C --> D["Validation and organization"]
    D --> E["115 media library"]
    E --> F["VPS file ingestion"]
    E --> G["STRM ingestion"]
    F --> H["NFO / Library refresh"]
    G --> H
    H --> I["Emby / Jellyfin / Plex"]
```

Existing cloud files can be reused for VPS downloads or STRM ingestion without another cloud transfer.

## Media Library

| Storage target | Description |
| --- | --- |
| 115 Cloud | Cloud video and subtitle files organized by series |
| VPS | Physical media files under `runtime/app/library/<root-directory>/` |
| STRM | Cloud playback links under `runtime/app/library/.strm/`; video files remain in 115 Cloud |

Example of the default series directory:

```text
Media root/
└── Series Name/
    └── Season 01/
        ├── Series Name - S01E01 [Group] [CHS-JP] [1080p].mkv
        └── Series Name - S01E02-E03 [Group] [CHS-JP] [1080p].mkv
```

Choose independent 115 and VPS roots in Settings. Rules can select administrator-approved locations. Anime115 uses the confirmed Chinese parent-series title and episode numbering for both storage targets. Missing subtitle or quality information is omitted from filenames. A Compose deployment can bind an existing host media directory through `MIKAN_LIBRARY_HOST_PATH`.

STRM playback is proxied through the application and AList and still consumes server traffic. Playback links can be revoked and should be kept secure. Compatibility with actual players must be verified in the deployment environment.

## Download and Storage Management

Under **Settings → VPS Limits**, configure traffic quotas, reset times, time zones, disk thresholds, bandwidth limits, concurrency and download schedules. VPS downloads remain queued when limits are reached and resume when conditions permit. 115 Cloud transfers operate independently.

VPS downloads and STRM proxy playback are metered separately. FFprobe can optionally be installed in the Docker image for media track inspection.

New installations initialize the catalog from enabled providers. The packaged application excludes the historical offline snapshot. The administrator's diagnostics report includes mapping initialization status and the next retry time. Existing private installations can retain their local snapshots. Managed Sonarr scans already downloaded files in place.

See the [Automation Guide](docs/automation.md) for detailed configuration.

## Updates and Maintenance

Check for and apply incremental updates under **Settings → System Updates**. Automatic application of updates is disabled by default. Update base images, dependent services and Compose configuration using:

```bash
git pull --ff-only
python tools/configure.py
docker compose up -d --build
```

Before updating, back up `runtime/app` and your private `.env`, including the database and its associated encryption keys. After directory migration, only versions compatible with the current storage layout can be restored.

When upgrading from an older updater that required a bundled `seed/catalog.sqlite`, use the deployment update above. If the running version is an installed update snapshot, use `MIKAN_BOOT_BUNDLED=1 docker compose up -d --build` for the first deployment. The supervisor verifies the active snapshot, takes a database backup, and tests the bundled version before switching. After verification, rerun `docker compose up -d` to clear the migration setting. To retain a legally held offline snapshot across image changes, copy the local seed files to `runtime/app/private-catalog/` and grant read access to the application user before replacing the old image. OpenList administrators can set `OPENLIST_MOUNT_SUFFIX` before the first binding to customize this instance's reserved mount path. Existing bindings keep their paths.

## Documentation and Support

The detailed guides are currently available in Chinese.

- [Usage and maintenance guide](docs/usage.md)
- [Subscriptions, media libraries and notifications](docs/automation.md)
- [Environment variable configuration](.env.example)
- [Catalog data sources and attribution](NOTICE-Catalog-Data.md)
- [Seanime frontend source and licenses](seanime-web/NOTICE.md)
- [GitHub Issues](https://github.com/yywyao/anime-115/issues)

## Acknowledgments

[Mikan Project](https://mikanani.me/) · [AList](https://github.com/AlistGo/alist) · [Bangumi](https://bangumi.tv/) · [TMDB](https://www.themoviedb.org/) · [Sonarr](https://sonarr.tv/) · [AutoBangumi](https://www.autobangumi.org/) · [Shoko](https://shokoanime.com/)

This project uses TMDB data but is not endorsed or certified by TMDB. See the [catalog data notice](NOTICE-Catalog-Data.md) and [React license notice](NOTICE-React-MIT.txt) for third-party licensing and attribution.

Please follow applicable service terms and process only resources you are authorized to use. Cloud downloading depends on account permissions, quotas and third-party service availability.

## License

Anime115 project-authored source is licensed under [GPL-3.0-only](LICENSE). The Seanime-derived frontend retains its upstream copyright notices and license. Third-party data, artwork, fonts and separate service images retain their own terms. See the [frontend notice](seanime-web/NOTICE.md) and [release licensing review](docs/release-licensing.md).
