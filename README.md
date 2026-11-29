# Mikan115

面向 115 网盘的自托管动漫自动化管理工具，集成多源 RSS、115 云下载、AList 与 Sonarr，支持自动追番、资源整理及云端与 VPS 媒体库管理。

[快速开始](#快速开始) · [使用指南](docs/usage.md) · [问题反馈](https://github.com/yywyao/anime-115/issues)

## 功能特性

| 功能 | 说明 |
| --- | --- |
| 动漫目录 | 季度浏览、作品搜索及 Bangumi、TMDB 元数据同步 |
| 自动追番 | 多源 RSS、蜜柑聚合订阅、全局偏好、番剧日历及归档 |
| 资源管理 | 字幕组、字幕版本、分辨率、集数与关键词筛选，支持批量磁力导入和跨来源去重 |
| 云端与服务器入库 | 115 云下载、VPS 下载、独立库存、缺集补全及版本升级 |
| 自动文件整理 | TMDB 中文系列名、季集校对、连续多集及合集校验、自定义命名模板 |
| 媒体服务 | 可选 Emby、Jellyfin、Plex 刷新，支持 NFO 和独立 STRM 入库 |
| 存储管理 | 云端与 VPS 共用自定义目录名称，支持目录迁移与冲突保护 |
| 系统维护 | 本地账号、凭据加密、增量更新、脱敏诊断及可选通知 |

## 快速开始

**环境要求：** Git、Python 3.12+、Docker、Docker Compose v2。云下载需可用的 115 账号及受支持的第三方客户端 Cookie。

```bash
git clone https://github.com/yywyao/anime-115.git
cd anime-115
python3 tools/start.py
```

启动脚本自动初始化配置并启动 Mikan115、AList 和 Sonarr，已有配置将保留。

默认访问地址：**http://127.0.0.1:8788**

远程部署可通过 SSH 转发访问：

```bash
ssh -L 8788:127.0.0.1:8788 user@server
```

公网访问建议使用 HTTPS 反向代理，参考 [Caddy 配置](deploy/Caddyfile.example)。在 `.env` 中设置 `MIKAN_SECURE_COOKIE=1` 后执行 `docker compose up -d`。AList 和 Sonarr 默认仅在容器内部网络提供服务。

### 初始化

1. 使用私有 `.env` 中的 `MIKAN_SETUP_TOKEN` 创建管理员账号。
2. 在设置中验证 115 Cookie 并保存转存目录。
3. 按需配置 TMDB API 或自定义 AList、Sonarr 服务。

## 工作流程

```mermaid
flowchart LR
    A["动漫目录 / RSS / 磁力"] --> B["筛选与去重"]
    B --> C["115 云下载"]
    C --> D["校验与整理"]
    D --> E["115 网盘"]
    E --> F["AList"]
    F --> G["本地设备"]
    F --> H["VPS 媒体库"]
```

115 与 VPS 分别维护库存。已有云端资源可直接复用于 VPS 入库。

## 媒体库

```text
anime/
└── 系列名/
    ├── 系列名 - S01E01 [字幕组] [简日] [1080p].mkv
    └── 系列名 - S01E02-E03 [字幕组] [简日] [1080p].mkv
```

115 与 VPS 共用自定义根目录名称，默认 `anime`；VPS 文件位于 `runtime/app/library/根目录名/`。支持旧目录迁移、连续多集命名与合集完整性检查。未配置 TMDB API 时，可使用已确认的本地元数据完成符合条件的文件整理。

详见 [存储目录与迁移](docs/usage.md#存储目录与迁移) 和 [云端文件命名](docs/usage.md#云端文件命名)。

## 更新与维护

在「设置 → 系统更新」检查并应用增量更新，自动应用默认关闭。基础镜像、依赖服务及 Compose 配置通过以下命令更新：

```bash
git pull --ff-only
docker compose up -d --build
```

更新前备份 `runtime/app` 与私有 `.env`，数据库及配套加密密钥须一并保留。目录迁移后仅支持恢复兼容当前存储布局的版本。

## 文档与支持

- [使用与维护指南](docs/usage.md)
- [追番、媒体库与通知](docs/automation.md)
- [环境变量配置](.env.example)
- [目录数据来源与署名](NOTICE-Catalog-Data.md)
- [GitHub Issues](https://github.com/yywyao/anime-115/issues)

管理员可在「日志与反馈」查看、导出诊断信息，并预览脱敏报告后前往 GitHub 提交问题。

## 致谢

[蜜柑计划](https://mikanani.me/) · [AList](https://github.com/AlistGo/alist) · [Bangumi](https://bangumi.tv/) · [TMDB](https://www.themoviedb.org/) · [Sonarr](https://sonarr.tv/) · [AutoBangumi](https://www.autobangumi.org/)

本项目使用 TMDB 数据，但未经 TMDB 认可或认证。第三方许可及署名见 [数据声明](NOTICE-Catalog-Data.md) 与 [React 许可声明](NOTICE-React-MIT.txt)。

请遵守相关服务条款，仅处理有权使用的资源。云下载能力取决于账号权限、配额及第三方服务可用性。
