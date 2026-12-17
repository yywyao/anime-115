# anime115 元数据采集器

独立于 Web 服务的后台采集进程：按 `state/scope.json` 与放送日历增量采集 Bangumi 元数据、TMDB 竖/横图（保留语言标签）、蜜柑 RSS 与 releases 索引。

## 自动能力

- 不配置 TMDB Key 也能自动运行：仍会抓 Bangumi 元数据、解析 BGM↔Mikan 映射、预热蜜柑 RSS，并调用 AniList 取评分与横幅/封面兜底图（仅缺少 TMDB 多语言图片，不再发出无效 TMDB 请求）。
- 首次启动自动创建采集数据库（`ANIME115_COLLECTOR_DB`），并从随包 `seed/mapping.json.gz` 导入公开的 BGM↔Mikan / BGM↔TMDB ID 映射（约 3,253 / 21,408 条，无任何账号、Cookie、收藏或密钥）。
- 每隔 10 分钟运行一轮：刷新放送日历、为新增 scope/在播条目抓取元数据与 TMDB 图片、生成 `state/releases/<bgm>.json` 与 RSS 缓存。
- 新番不在 seed 中时用 Bangumi + AniList 标题变体解析 Mikan/TMDB（不覆盖人工锁定映射）；设置页填入 TMDB Key 后自动升级为 TMDB 多语言图片。
- 图片优先级：TMDB 所选语言 → TMDB 其它语言 → 无 TMDB 时横图用 AniList 横幅、竖图用 BGM 封面（缺失时 AniList 竖图）。

## 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `ANIME115_STATE_DIR` | `/data/state` | 与 web 共享的状态目录 |
| `ANIME115_COLLECTOR_DIR` | `/data/collector` | 采集器工作目录（锁文件） |
| `ANIME115_COLLECTOR_DB` | `<COLLECTOR_DIR>/index.sqlite` | 采集数据库 |
| `TMDB_KEY_FILE` | `<STATE_DIR>/tmdb` | 设置页保存的 TMDB Key |
| `ANIME115_MAPPING_SEED` | `./seed/mapping.json.gz` | 映射 seed 路径 |

## 运行方式

- **Docker Compose（推荐）**：`deploy/compose.example.yaml` 内置 `collector` 服务，与 `web` 共享 `data/state` 与 `data/collector` 卷，启动后自动循环运行。
- **裸机 systemd**：复制 `systemd/anime115-collector.{service,timer}` 到 `/etc/systemd/system/`，按实际路径调整后：
  ```bash
  systemctl daemon-reload
  systemctl enable --now anime115-collector.timer
  systemctl status anime115-collector.timer
  ```
- **手动单轮**：`python3 collector_v2.py run --seconds 240`；重建索引：`python3 collector_v2.py reindex`。

状态写入 `state/meta/collector-status.json`（`last_run/finished_at/ok/errors/scope/exported/initial/polled/refreshed/meta_files`），可直接排查是否在递增。