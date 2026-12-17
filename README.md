# anime115

自托管的番剧追番、115 转存、RSS 订阅与 Bangumi 收藏同步工具，提供发现页与每周新番放送日历。

- 服务端：`server/`（FastAPI 单进程，自带账号系统、转存引擎、外挂字幕同步改名、Bangumi 集成与 RSS 解析）
- 前端：`ab-ui/`（React + Vite + Tailwind，PWA / Service Worker）
- 采集器：`collector/`（独立元数据采集：Bangumi 元数据、TMDB 多语言竖/横图、蜜柑 RSS 预热；内附脱敏映射 seed 与新番自动映射）
- 部署模板：`deploy/`（Docker Compose 含 web + collector、环境变量示例、Caddy 反向代理示例）
- 发布门禁：`tools/ci.ps1` / `tools/ci.sh`（pytest → TypeScript 检查/构建 → Playwright 真实登录回归）
- 软件包构建：`python tools/build_release.py`（只打包可分发文件，排除测试临时文件、内部工作目录与本地缓存）
- 运行可靠性：统一出站网络层（固定 UA、分源限流/并发、退避与 `Retry-After`、请求去重、熔断与来源隔离）、SQLite 持久化请求缓存/负缓存/条件请求/过期兜底、图片本地缓存、持久化转存任务账本与失败队列、CK 失效暂停通知，以及内部「运行状态」页面（`/#/status`）

## 快速开始

```bash
cd deploy
cp .env.example .env          # 填写域名与 Bangumi OAuth 凭据（可选）
chmod 600 .env
mkdir -p data/state/app data/secrets web
touch data/secrets/services.json && chmod 600 data/secrets/services.json
docker compose -f compose.example.yaml build web collector
docker compose -f compose.example.yaml up -d web collector
curl -sS http://127.0.0.1:7897/healthz
```

首次启动 collector 会自动导入随包映射 seed，之后自动抓取新番元数据、蜜柑 RSS 与 AniList 兜底信息；未配置 TMDB Key 时使用 Bangumi 封面与 AniList 横幅，在设置页配置 TMDB Key 后自动升级为多语言 TMDB 图片。

设置页内置「系统更新」（GitHub Releases 检查、一键更新/回退/自动更新开关，需安装 `deploy/update-helper.sh` 宿主机助手，默认关闭自动更新）与「帮助与反馈」（自动脱敏诊断报告，一键打开预填 GitHub Issue 页面）。

前端构建产物需放入 `web/`（或把 `ab-ui/dist/` 复制为 `web/`），反向代理参考 `deploy/Caddyfile.example`。详细说明见 `deploy/README.md` 与 `server/README.md`。

## 环境变量（关键项）

| 变量 | 说明 |
|---|---|
| `ANIME115_STATE_DIR` | 容器内状态目录（默认 `/data/state`） |
| `ANIME115_WEB_DIR` | 容器内前端静态目录（默认 `/data/web`） |
| `ANIME115_ACCOUNT_DIR` | 账号与 KV 状态目录（默认 `/data/state/app`） |
| `ANIME115_SERVICES_FILE` | 外部服务凭据 JSON（默认 `/data/secrets/services.json`） |
| `ANIME115_BANGUMI_CLIENT_ID / CLIENT_SECRET / REDIRECT_URI` | Bangumi OAuth 应用凭据，部署时通过环境变量/密钥注入；设置页不再展示或修改 |
| `ANIME115_RSS_HOSTS` | 追加允许抓取的 RSS 主机名（逗号分隔，默认仅 `mikanani.me`） |
| `ANIME115_HTTP_UA` | 出站固定 UA，默认 `anime115/<version> (+https://github.com/yywyao/anime-115)` |
| `ANIME115_NET_<SOURCE>_QPS / _CONCURRENCY / _CACHE_TTL 等` | 分数据源覆盖限流、并发、超时、重试、熔断与缓存策略 |
| `ANIME115_POSTER_CACHE_MB` | 封面本地缓存上限（MB，默认 512，超出按 LRU 清理） |
| `ANIME115_TRANSFER_CONCURRENCY` | 115 转存并发数（默认 1） |

## 测试

```bash
# 后端单测
cd server && python -m pytest tests -q

# 前端类型检查 + 构建
cd ab-ui && npm run build

# 真实环境回归（需先启动服务）
export ANIME115_TEST_USER=admin ANIME115_TEST_PASS='<password>'
export ANIME115_BASE_URL=http://127.0.0.1:7897
cd ab-ui && npm run test:e2e
```

完整门禁：`pwsh tools/ci.ps1`（Windows）或 `bash tools/ci.sh`（Linux）。Playwright 登录态写入系统临时目录，不会写入源码包。