# Anime115

[本地试装、增量任务与回滚](docs/public-jobs.md)

[English](README.md) · 简体中文

面向 115 网盘的自托管动漫自动化媒体管理工具，支持多源 RSS 追番、云端转存、资源整理、VPS 实体入库与 STRM 云端媒体库，并可联动 Emby、Jellyfin 和 Plex。

[快速开始](#快速开始) · [使用指南](docs/usage.md) · [自动化配置](docs/automation.md) · [问题反馈](https://github.com/yywyao/anime-115/issues)

## 发布状态

当前分支正在准备首版公开发布。发布须完成真实 115 转存、从 115 下载到 VPS、受管存储服务验收，以及软件和数据再分发审查。详见[变更记录](CHANGELOG.md)和[发布许可审查](docs/release-licensing.md)。

## 功能特性

| 功能 | 说明 |
| --- | --- |
| 动漫目录 | 季度浏览、作品检索、Bangumi 评分、收藏和播出月历，支持 TMDB 补充资料 |
| 自动追番 | 蜜柑计划与 Anime Garden 订阅，支持聚合、全局偏好、自动补集、版本升级及归档 |
| 资源管理 | 组合筛选、分组批量选择、多磁力导入、跨来源去重及资源质量评分 |
| 自动整理 | 季集校对、合集完整性检查、自定义命名与目录模板、外挂字幕匹配 |
| 媒体库入库 | 115、VPS、STRM 三种存储目标，独立库存、自动入库及链接修复 |
| 媒体服务 | Emby、Jellyfin、Plex 自动刷新及可选 NFO 元数据 |
| 存储与调度 | 受管目录扫描、媒体对账与关联登记、VPS 流量配额、磁盘阈值、限速及下载时段 |
| 媒体检测 | 可选 FFprobe 检测本地视频、音频及字幕轨道 |
| 系统维护 | 增量更新、版本回滚及可选通知 |

## 快速开始

**环境要求：** Git、Python 3.12+、Docker、Docker Compose v2，以及可用的 115 账号和受支持的第三方客户端 Cookie（云下载功能）。

```bash
git clone https://github.com/yywyao/anime-115.git
cd anime-115
python3 tools/start.py
```

启动脚本自动初始化私有配置并启动 Anime115、AList 和 Sonarr，保留已有配置。

默认访问地址：**http://127.0.0.1:8788**

远程部署可通过 SSH 转发访问：

```bash
ssh -L 8788:127.0.0.1:8788 user@server
```

公网访问建议使用 HTTPS 反向代理，参考 [Caddy 配置](deploy/Caddyfile.example)。在 `.env` 中设置 `MIKAN_SECURE_COOKIE=1` 后执行 `docker compose up -d`。AList 和 Sonarr 默认仅在容器内部网络提供服务。

### 初始化

1. 使用私有 `.env` 中的 `MIKAN_SETUP_TOKEN` 创建管理员账号。
2. 在设置中验证 115 Cookie 并保存转存目录。
3. 按需配置 TMDB API、媒体服务器及下载限制。

[部署指南](docs/usage.md#受管文件服务)提供 OpenList 的配置和单独启动方式。符合 [AniList API 使用条款](https://docs.anilist.co/guide/terms-of-use)时，可通过 `MIKAN_ANILIST_ENABLED=1` 开启首页 AniList 榜单。

「首页」和「发现」均可浏览公开目录，无需先关联资源。登录后，首页还可查看正在追番、今日更新和最近入库。详情页支持按页查看剧集，侧边栏的「追番」集中管理作品规则、RSS 订阅、归档及全局偏好。TMDB API 为可选设置，已有目录和已缓存的素材可直接浏览。

## 工作流程

```mermaid
flowchart LR
    A["动漫目录 / RSS / 磁力"] --> B["筛选、质量评分与去重"]
    B --> C["115 云下载"]
    C --> D["校验与自动整理"]
    D --> E["115 媒体库"]
    E --> F["VPS 实体入库"]
    E --> G["STRM 入库"]
    F --> H["NFO / 媒体库刷新"]
    G --> H
    H --> I["Emby / Jellyfin / Plex"]
```

已有云端文件可复用于 VPS 下载或 STRM 入库，无需重复转存。

## 媒体库

| 存储目标 | 说明 |
| --- | --- |
| 115 | 云端视频文件及字幕，按系列归档 |
| VPS | 实体媒体文件，位于 `runtime/app/library/根目录名/` |
| STRM | 云端播放链接，位于 `runtime/app/library/.strm/`，视频保留在 115 |

默认系列目录示例：

```text
媒体库根目录/
└── 系列名/
    └── Season 01/
        ├── 系列名 - S01E01 [字幕组] [CHS-JP] [1080p].mkv
        └── 系列名 - S01E02-E03 [字幕组] [CHS-JP] [1080p].mkv
```

在设置中独立选择 115 和 VPS 的媒体库根目录。自动下载规则可选择管理员批准的目录。两个存储位置共用经核验的中文系列名和季集编号，未知字段从文件名中省略。Compose 部署可通过 `MIKAN_LIBRARY_HOST_PATH` 挂载宿主机上已有的媒体目录。

STRM 播放通过应用及 AList 代理，仍会消耗服务器流量。播放链接可撤销，应妥善保护。真实播放器兼容性需在部署环境验证。

## 下载与存储管理

在「设置 → VPS 限制」配置流量配额、重置时间、时区、磁盘阈值、限速、并发及下载时段。达到限制时 VPS 下载保留在队列，条件恢复后继续。115 云端转存独立运行。

VPS 下载与 STRM 代理播放分别计量。使用媒体轨道检测时，可按需为 Docker 镜像安装 FFprobe。

新安装从已启用的数据来源初始化目录。安装包不附带历史离线快照，已有私人安装可保留本地快照。管理员可在诊断报告中查看映射初始化状态及下次重试时间。受管 Sonarr 就地扫描已下载的文件。

详细配置见 [自动化指南](docs/automation.md)。

## 更新与维护

在「设置 → 系统更新」检查并应用增量更新，自动应用默认关闭。基础镜像、依赖服务及 Compose 配置通过以下命令更新：

```bash
git pull --ff-only
python tools/configure.py
docker compose up -d --build
```

更新前备份 `runtime/app` 与私有 `.env`，保留数据库及配套加密密钥。目录迁移后仅支持恢复兼容当前存储布局的版本。

旧版更新器要求内置 `seed/catalog.sqlite`。从该版本升级时，请使用上述部署更新方式。若当前运行的是内置更新安装的快照，首次部署执行 `MIKAN_BOOT_BUNDLED=1 docker compose up -d --build`。守护进程会验证旧快照、备份数据库并检查新版本启动状态，之后才切换。确认成功后再运行 `docker compose up -d` 以清除迁移开关。如需在替换镜像后继续使用有权保留的离线快照，先将本地种子文件复制至 `runtime/app/private-catalog/`，并给应用运行用户读取权限。OpenList 管理员可以在首次绑定前设置 `OPENLIST_MOUNT_SUFFIX`，为本实例的专用挂载路径添加后缀。既有绑定沿用原路径。

## 文档与支持

- [使用与维护指南](docs/usage.md)
- [追番、媒体库与通知](docs/automation.md)
- [Seanime 移植前端与许可](docs/seanime-web.md)
- [环境变量配置](.env.example)
- [目录数据来源与署名](NOTICE-Catalog-Data.md)
- [GitHub Issues](https://github.com/yywyao/anime-115/issues)

## 致谢

[蜜柑计划](https://mikanani.me/) · [AList](https://github.com/AlistGo/alist) · [Bangumi](https://bangumi.tv/) · [TMDB](https://www.themoviedb.org/) · [Sonarr](https://sonarr.tv/) · [AutoBangumi](https://www.autobangumi.org/) · [Shoko](https://shokoanime.com/)

本项目使用 TMDB 数据，但未经 TMDB 认可或认证。第三方许可及署名见 [数据声明](NOTICE-Catalog-Data.md) 与 [React 许可声明](NOTICE-React-MIT.txt)。

请遵守相关服务条款，仅处理有权使用的资源。云下载能力取决于账号权限、配额及第三方服务可用性。

## 许可证

Anime115 自有源码采用 [GPL-3.0-only](LICENSE)。源自 Seanime 的前端保留上游版权声明及许可证。第三方数据、图片、字体和独立服务镜像继续适用各自条款。详见[前端许可声明](seanime-web/NOTICE.md)和[发布许可审查](docs/release-licensing.md)。
