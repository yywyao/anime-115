# Anime115

**发现番剧，订阅新番，自动转存。**

简体中文 | [English](README.en.md)

[![Release](https://img.shields.io/github/v/release/yywyao/anime-115)](https://github.com/yywyao/anime-115/releases)
[![Stars](https://img.shields.io/github/stars/yywyao/anime-115)](https://github.com/yywyao/anime-115/stargazers)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

Anime115 是一款面向 NAS 和个人服务器的自托管动漫追番工具，集番剧发现、收藏管理、RSS 订阅与 115 网盘自动转存于一体。

## 功能特性

### 番剧发现

- 首页推荐、热门番剧、高分榜、搜索与关联作品。
- 季度新番与每周放送日历。
- 整合多来源元数据，提供中文简介与多语言图片。

### 自动追番

- 通过蜜柑计划 RSS 订阅番剧。
- 按字幕组、清晰度及正则规则筛选资源。
- 自动检查更新、任务去重、失败重试与断点恢复。

### 115 网盘

- 自动转存新集并管理目标目录。
- 外挂字幕同步与文件名规范化。
- Cookie 失效检测、暂停任务与恢复处理。

### Bangumi 集成

- OAuth 登录、收藏同步与评分。
- 支持五种收藏状态及自动追番操作。

### 个性化封面

- TMDB 中文、日文、英文及无语言图片候选，每种类型和语言最多保留 10 张。
- 支持固定排名、前 N 张随机、自选候选随机、单作品覆盖与全局方案。
- 横图与竖封面独立解析，缺失时按规则回退至其他图片来源。

### 使用体验

- 统一深色界面，适配桌面与移动端。
- 支持 PWA、本地图片缓存及离线应用壳。
- 内置运行状态、诊断反馈、版本检查与更新回退功能。

## 工作流程

```mermaid
flowchart LR
    A[发现番剧] --> B[订阅番剧]
    B --> C[RSS 检查]
    C --> D[资源筛选与去重]
    D --> E[115 网盘转存]
    E --> F[字幕整理]
```

## 数据来源

| 来源 | 用途 |
| --- | --- |
| [Bangumi](https://bgm.tv/) | 番剧元数据、收藏、评分 |
| [TMDB](https://www.themoviedb.org/) | 多语言海报与横图 |
| [AniList](https://anilist.co/) | 番剧数据与补充图片 |
| [蜜柑计划](https://mikanani.me/) | RSS 与番剧资源 |

## 快速部署

推荐使用 Docker Compose，适用于 Linux VPS、NAS 及支持 Docker 的 Windows 环境。

```bash
git clone https://github.com/yywyao/anime-115.git
cd anime-115/deploy
cp .env.example .env
chmod 600 .env
mkdir -p data/state/app data/secrets web
touch data/secrets/services.json
chmod 600 data/secrets/services.json
docker compose -f compose.example.yaml build web collector
docker compose -f compose.example.yaml up -d web collector
curl -sS http://127.0.0.1:7897/healthz
```

启动后访问 `http://服务器IP:7897`，完成管理员初始化。

在设置中配置 115 Cookie、可选的 TMDB API Key 和 Telegram 通知。Bangumi OAuth 应用凭据通过部署环境变量配置。未配置 TMDB Key 时仍可使用 Bangumi 图片。

前端构建、环境变量、HTTPS、升级、备份及回退的详细说明见 [部署文档](deploy/README.md)。

## 稳定性与安全

- 分数据源限流、并发控制、固定 UA、指数退避与熔断。
- 持久化缓存、请求去重、条件请求及过期数据兜底。
- 转存任务持久化，减少重复转存。
- 运行状态面板展示请求量、缓存命中率、错误与任务积压。

请妥善保管 Cookie、API Key、OAuth 密钥及数据库。公网部署建议使用 HTTPS 反向代理并限制管理接口访问。

## 技术栈

| 模块 | 技术 |
| --- | --- |
| 前端 | React · Vite · Tailwind CSS |
| 后端 | Python · FastAPI |
| 数据存储 | SQLite |
| 部署 | Docker Compose |

## 项目结构

```text
anime-115/
├── ab-ui/       # Web 前端
├── server/      # 后端服务
├── collector/   # 元数据采集器
├── deploy/      # 部署与运维
└── tools/       # 构建与测试工具
```

## 开发与测试

```bash
# 后端测试
cd server && python -m pytest tests -q

# 前端构建（从仓库根目录执行）
cd ab-ui && npm ci && npm run build
```

完整 CI 门禁：`bash tools/ci.sh`（Linux）或 `pwsh tools/ci.ps1`（Windows）。

## 更新与反馈

- [版本发布](https://github.com/yywyao/anime-115/releases)
- [更新日志](CHANGELOG.md)
- [问题反馈与功能建议](https://github.com/yywyao/anime-115/issues)

## 致谢

感谢 [AutoBangumi](https://github.com/EstrellaXD/Auto_Bangumi)、[Seanime](https://github.com/5rahim/seanime) 及各数据来源项目。

## 免责声明

本项目用于个人番剧订阅与媒体管理，不提供或托管影视资源。使用者应遵守相关法律法规及第三方服务条款。

如果 Anime115 对你有帮助，欢迎 Star 支持。
