# anime115 元数据采集器（v3）

独立于 Web 服务的后台采集进程：按 `state/scope.json` 与放送日历增量采集 Bangumi 元数据、TMDB 四语言竖/横图（无语言、中文、日文、英文）、蜜柑 RSS 与 releases 索引。

## 图片精选规则

- 每个语言桶独立精选，互不跨语言覆盖；最终导出 `poster_langs` / `backdrop_langs` 与 `poster_choices` / `backdrop_choices`（每语言前 10 张候选），详情 JSON 含完整 `cover_choices` 与全部候选 `images`：
  1. 方向/宽高比：竖图优先 portrait，横图优先 landscape；
  2. TMDB 票数 `vote_count` 降序；
  3. 分辨率面积 `width*height` 降序；
  4. 平均分 `vote_average` 降序；
  5. 路径升序稳定兜底。
- 支持旧采集库无损导入（映射、元数据、图片候选、简介缓存与旧 `meta`），图片请求仅合并新候选，缺失语言不删除旧路径；升级前可用独立 staging 目录 `rebuild` 全量重导出，校验通过后再切换。
- 无 TMDB Key 时不会清空已有语言图片；用户后续在设置页填入 Key 后，下一轮 `run` 会自动分批补抓并重新精选；缺少 TMDB 图的作品自动补 AniList 海报/横幅，仍缺失时前端海报兜底 BGM 封面。
- 运维补齐命令：`python3 collector_v3.py catchup --seconds 600`（批量检查中文简介、刷新图片并按需补 AniList 图）；`reindex` 可仅重导出索引。

## 历史自动能力

- 不配置 TMDB Key 也能自动运行：仍会抓 Bangumi 元数据、解析 BGM↔Mikan 映射、预热蜜柑 RSS，并调用 AniList 取评分与横幅/封面兜底图。
- 首次启动自动创建采集数据库（`ANIME115_COLLECTOR_DB`），并从随包 `seed/mapping.json.gz` 导入公开的 BGM↔Mikan / BGM↔TMDB ID 映射（约 3,253 / 21,408 条，无任何账号、Cookie、收藏或密钥）。
- 每隔 10 分钟运行一轮：刷新放送日历、为新增 scope/在播条目抓取元数据与 TMDB 图片、生成 `state/releases/<bgm>.json` 与 RSS 缓存。
- 新番不在 seed 中时用 Bangumi + AniList 标题变体解析 Mikan/TMDB（不覆盖人工锁定映射）；设置页填入 TMDB Key 后自动升级为 TMDB 多语言图片。

## 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `ANIME115_STATE_DIR` | `/data/state` | 与 web 共享的状态目录 |
| `ANIME115_COLLECTOR_DIR` | `/data/collector` | 采集器工作目录（锁文件） |
| `ANIME115_COLLECTOR_DB` | `<COLLECTOR_DIR>/index.sqlite` | 采集数据库 |
| `ANIME115_META_DIR` | `<STATE_DIR>/meta` | 元数据 JSON 输出目录（staging 时可指向独立目录） |
| `ANIME115_LEGACY_DB` | 无 | 可选，旧采集库路径（用于无损导入映射/路径/元数据/简介缓存） |
| `ANIME115_LEGACY_META_DIR` | 无 | 可选，旧 meta 目录（staging 导入时复制保留未重建条目） |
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
- **手动单轮**：`python3 collector_v3.py run --seconds 240`；重建索引：`python3 collector_v3.py reindex`。
- **Staging 全量重建**：设置 `ANIME115_META_DIR`、`ANIME115_COLLECTOR_DB`、`ANIME115_LEGACY_DB`、`ANIME115_LEGACY_META_DIR` 后运行 `python3 collector_v3.py rebuild --seconds 86400`；完成后原子替换 `state/meta` 与数据库。

状态写入 `state/meta/collector-status.json`（`last_run/finished_at/ok/errors/scope/exported/initial/polled/refreshed/meta_files`），可直接排查是否在递增。