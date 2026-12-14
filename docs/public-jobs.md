# Local candidate and public maintenance

Use Python 3.12 or later and install requirements.txt. For an isolated native test in PowerShell, unpack the local archive to a new directory, enter its mikan115 directory and use an empty writable data directory. Set MIKAN_SETUP_TOKEN privately through your environment before first launch. The bootstrap creates one administrator. There is no second-user registration. Leave optional keys unset for a no-key trial.

```powershell
$env:MIKAN_DATA_DIR = Join-Path $PWD 'local-test-data'
$env:MIKAN_HOST = '127.0.0.1'
$env:MIKAN_PORT = '18813'
python -m pip install -r requirements.txt
python run.py
```

Open http://127.0.0.1:18813/ and complete setup. A fresh database needs public metadata before cards appear. Configure the two existing destination folders separately in Settings. Confirm the selected 115 ID and test local write access. These choices apply to new tasks. Keep any cloud session in the private settings UI. Cloud transfers and media import require the configured storage services.

## Background jobs

The app runs daily public updates, artwork batches and both public preview workers with MIKAN_CATALOG_AUTO_UPDATE=1. Use the following CLI **with the server stopped** on that initialized volume. The worker lock prevents competing owners. The CLI starts no private queue. Stop with Ctrl+C. The pause flag applies to resource previews. Existing successful snapshots remain readable.

```powershell
python tools/public_jobs.py status
python tools/public_jobs.py pause
python tools/public_jobs.py resume
python tools/public_jobs.py run --only previews --seconds 120
python tools/public_jobs.py run --only catalog --seconds 300
python tools/fill_posters.py --data $env:MIKAN_DATA_DIR --years 2026 2025 2000
python tools/public_mapping.py --works works.json --candidates candidates.json --sidecar review.sqlite --limit 100
```

The last command ranks public candidates offline. Use public JSON arrays and repeat with --public-snapshot PUBLIC_URL=LOCAL_FILE for corroboration. Keep the review database separate. Never import guessed IDs or private tracking history. Artwork runs in paced batches with saved cursors and provider cooldowns. A zero daily budget means no daily ceiling. Each preview source has independent backoff. A verified RSS match can appear while history is incomplete. Six- or twelve-episode packages never count as exact singles. Selection still requires a live admission check.

Before upgrading, stop the process and snapshot the complete private data volume securely. Keep the previous code and volume together. Test on a copy, on a separate loopback port, with private queues disconnected. To roll back, stop the candidate and reopen the previous code with its matching snapshot. Never merge old jobs or cloud credentials into a test archive.

## 中文入口

本地试装请使用新目录和独立端口，首次仅初始化一位管理员。上面的命令分别用于查看状态、暂停或恢复公开资源预热、单独运行资源或目录更新、检查补图计划和离线比对公开映射。退出前台服务后再对同一数据卷运行维护命令。上游失败时保留旧资料，识别不明的磁力须先确认作品和季集。升级前停机备份完整私有卷，回滚使用配套旧程序和原卷快照。不要将数据卷交给他人。

## Exact public RSS previews

The Mikan and Anime Garden workers share a size-limited SQLite index. Garden uses [the official feed](https://github.com/yjl9903/AnimeGarden/blob/main/apps/server/src/feed/index.ts) with a positive Bangumi subject ID. Each record must contain the matching subject identifier and an explicit hash or magnet. A torrent URL is never a hash source. An incomplete feed can fall back to the normal subject query within the provider rate limit. Public rows never initiate transfers. Unmatched entries stay outside the collection. Examples of public filters are in the [provider README](https://github.com/yjl9903/AnimeGarden#readme).

For a local review, inspect the tarball SHA-256, extract to a separate folder, and follow the setup above. This build is for local testing only. Do not redistribute external data or artwork. The update manifest covers managed application files and the public maintenance scripts. The developer bundle requires the earlier local base objects and is unnecessary for a native installation.
