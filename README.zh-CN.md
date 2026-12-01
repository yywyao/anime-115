# Anime115

[![English](https://img.shields.io/badge/Language-English-2563eb?style=flat-square)](README.md) · **简体中文**

面向 115 网盘的自托管动漫自动化媒体管理工具，支持多源 RSS 追番、云端转存、资源整理、VPS 实体入库与 STRM 云端媒体库，并可联动 Emby、Jellyfin 和 Plex。

[快速开始](#快速开始) · [使用指南](docs/usage.md) · [自动化配置](docs/automation.md) · [问题反馈](https://github.com/yywyao/anime-115/issues)

## 功能特性

| 功能 | 说明 |
| --- | --- |
| 动漫目录 | 季度浏览、作品检索及 Bangumi、TMDB 元数据同步 |
| 自动追番 | 蜜柑计划、动漫花园、Nyaa、ACG.RIP 多源 RSS，支持聚合订阅、全局偏好、日历、补集及归档 |
| 资源管理 | 批量磁力导入、跨来源去重、质量评分、资源优选及版本升级 |
| 自动整理 | 季集校对、合集完整性检查、自定义命名与目录模板、外挂字幕匹配 |
| 媒体库入库 | 115、VPS、STRM 三种存储目标，独立库存、自动入库及链接修复 |
| 媒体服务 | Emby、Jellyfin、Plex 自动刷新及可选 NFO 元数据 |
| 存储与调度 | 受管目录扫描、媒体对账与关联登记、VPS 流量配额、磁盘阈值、限速及下载时段 |
| 媒体检测 | 可选 FFprobe 检测本地视频、音频及字幕轨道 |
| 系统维护 | 增量更新、版本回滚及可选通知 |


## 项目目标与开发路线图

Anime115 希望逐步发展为面向中文动漫用户的自托管媒体管理平台，将作品发现、跨平台个人收藏、自动追番、多网盘存储和媒体库管理整合在同一个界面中，同时保持部署简单、数据可控和资源占用合理。

以下为当前开发方向，尚未全部合并至公开主分支或完成生产环境验收：

- [ ] 扩展现有本地账号体系，完善账号管理、权限及个人设置。
- [ ] 深化 Bangumi 集成：个人令牌绑定、收藏状态与追番记录同步，完善中文元数据及评分展示。
- [ ] 多平台账号集成：在 Bangumi 基础上扩展 AniList 与 MyAnimeList（MAL）的登录授权和账号绑定，支持同一本地账号同时连接多个外部平台账号。
- [ ] 跨平台同步：在已绑定的 Bangumi、AniList 和 MyAnimeList 账号之间同步动漫收藏、追番列表、观看状态及剧集进度，提供可配置的同步策略与冲突处理机制。
- [ ] 多网盘支持：在 115 网盘基础上逐步接入其他网盘服务，通过模块化适配实现各平台的身份验证、存储管理及兼容的媒体库工作流程。
- [ ] 重构与优化 Web 界面：首页横幅与渐变背景、作品详情、资源选择、响应式交互及视觉一致性。
- [ ] 完善资源选择与多源聚合，优化蜜柑计划和动漫花园资源的筛选、选择、转存、VPS 下载和 STRM 入库体验。
- [ ] 完善季集映射、剧集缩略图及季度级海报和背景图匹配；评估 AniList 作为补充图片来源。
- [ ] 优化本地目录数据、持久化图片缓存、后台同步及首页加载性能，减少对实时外部 API 的依赖。
- [ ] 完善追番日历、个人收藏、自动化开关及相关外部链接。
- [ ] 加强安全审查、自动化回归测试及真实 115、VPS、STRM 和媒体播放器联动验收。

路线图反映开发目标，不代表功能已正式发布；具体实现及发布顺序可能调整。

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
anime/
└── 系列名/
    ├── 系列名 - S01E01 [字幕组] [简日] [1080p].mkv
    └── 系列名 - S01E02-E03 [字幕组] [简日] [1080p].mkv
```

支持自定义目录、文件命名模板及已有资源登记。

STRM 播放通过应用及 AList 代理，仍会消耗服务器流量。播放链接可撤销，应妥善保护。真实播放器兼容性需在部署环境验证。

## 下载与存储管理

在「设置 → VPS 限制」配置流量配额、重置时间、时区、磁盘阈值、限速、并发及下载时段。达到限制时 VPS 下载保留在队列，条件恢复后继续。115 云端转存独立运行。

VPS 下载与 STRM 代理播放分别计量。使用媒体轨道检测时，可按需为 Docker 镜像安装 FFprobe。

详细配置见 [自动化指南](docs/automation.md)。

## 更新与维护

在「设置 → 系统更新」检查并应用增量更新，自动应用默认关闭。基础镜像、依赖服务及 Compose 配置通过以下命令更新：

```bash
git pull --ff-only
docker compose up -d --build
```

更新前备份 `runtime/app` 与私有 `.env`，保留数据库及配套加密密钥。目录迁移后仅支持恢复兼容当前存储布局的版本。

## 文档与支持

- [使用与维护指南](docs/usage.md)
- [追番、媒体库与通知](docs/automation.md)
- [环境变量配置](.env.example)
- [目录数据来源与署名](NOTICE-Catalog-Data.md)
- [GitHub Issues](https://github.com/yywyao/anime-115/issues)

## 致谢

[蜜柑计划](https://mikanani.me/) · [AList](https://github.com/AlistGo/alist) · [Bangumi](https://bangumi.tv/) · [TMDB](https://www.themoviedb.org/) · [Sonarr](https://sonarr.tv/) · [AutoBangumi](https://www.autobangumi.org/) · [Shoko](https://shokoanime.com/)

本项目使用 TMDB 数据，但未经 TMDB 认可或认证。第三方许可及署名见 [数据声明](NOTICE-Catalog-Data.md) 与 [React 许可声明](NOTICE-React-MIT.txt)。

请遵守相关服务条款，仅处理有权使用的资源。云下载能力取决于账号权限、配额及第三方服务可用性。
