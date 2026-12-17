# Anime115

简体中文 | [English](README.en.md)

Anime115 是一套面向 NAS 与个人服务器的自托管追番与媒体管理工具：集中管理 Bangumi 收藏、蜜柑计划 RSS、115 网盘转存、外挂字幕整理，并提供新番发现、放送日历与多来源元数据采集。

## 核心特性

- **追番与自动转存**：订阅蜜柑计划 RSS，按规则筛选字幕组与清晰度；支持任务队列、幂等去重、失败重试与断点恢复，避免重复转存同一集。
- **115 网盘集成**：保存 Cookie 后自动配置目录、转存新集并同步外挂字幕；支持字幕文件名规范化与重命名。
- **Bangumi 深度集成**：OAuth 登录、五种收藏状态、评分、收藏同步与自动追番动作；再次点击当前收藏状态可取消收藏。
- **多语言封面与元数据**：采集器从 Bangumi、TMDB、AniList 与蜜柑计划抓取元数据并自动映射；按中文、日文、英文、无语言分别保留票数/尺寸排名前 10 的封面与横图候选。
- **统一图片规则**：竖封面与横图各自同类型、同尺寸回退，不把横图裁切填充到竖图位；无语言顺序为无字 → 日文 → 中文；没有 TMDB 图时使用 AniList，仍缺失时海报回退 BGM 封面。
- **智能默认值**：首次安装未配置 TMDB Key 时默认使用 BGM 图片；首次填写 TMDB Key 后自动默认日文竖封面 + 无字横图，不覆盖已有自定义偏好。
- **封面管理与方案**：在设置页按竖封面/横图与语言选择固定第 1–10 张、前 N 张随机或自选多张随机并应用到全部作品；支持按作品名称搜索、候选缩略图与大图预览，以及单作品替换；当前配置可保存为方案并切换或删除。收藏页可选使用同一套 TMDB 封面解析（默认关闭，缺失时回退 AniList / BGM）。
- **设置分类与统一界面**：设置按账号与存储、图片与元数据、订阅与通知、系统与安全分区；桌面与移动端共享页面骨架、筛选胶囊、操作按钮、图标与弹窗交互。
- **发现、搜索与放送日历**：首页 Hero、卡片发现流、季度/每周新番日历、高分榜与关联推荐，过滤非日漫内容；桌面卡片悬浮层提供收藏快捷操作。
- **可靠出站请求层**：固定 UA、分数据源限流与并发控制、指数退避与 `Retry-After`、请求去重、超时、连接池、熔断与来源隔离；SQLite 持久化缓存、负缓存、条件请求、过期数据兜底与后台刷新。
- **内置运维能力**：运行状态面板（`/#/status`）展示请求量、缓存命中率、429/403、响应时间与任务积压；系统更新支持版本检查、自动/手动更新与回退；帮助与反馈可生成脱敏诊断信息并跳转 GitHub Issue。
- **响应式与 PWA**：桌面与移动端统一交互，支持 Service Worker 离线壳、深色界面与本地图片缓存。

## 部署

推荐使用 Docker Compose（Linux、NAS 或支持 Docker 的 Windows 环境）：

```bash
cd deploy
cp .env.example .env
chmod 600 .env
mkdir -p data/state/app data/secrets web
touch data/secrets/services.json && chmod 600 data/secrets/services.json
docker compose -f compose.example.yaml build web collector
docker compose -f compose.example.yaml up -d web collector
curl -sS http://127.0.0.1:7897/healthz
```

- 前端源码在 `ab-ui/`，构建后把 `ab-ui/dist/` 放到 `web/`（Compose 示例已包含构建步骤）。
- 反向代理与 HTTPS 参考 `deploy/Caddyfile.example`。
- 首次启动自动初始化管理员账号；登录后在设置页配置 115 Cookie、Bangumi 账号与可选的 TMDB Key。
- 采集器首次运行会导入随包映射种子，并自动补齐新番元数据、中文简介、RSS 预热与图片候选；未填写 TMDB Key 也可正常运行。
- 升级、备份、回退与宿主机更新助手见 [`deploy/README.md`](deploy/README.md)。

## 关键环境变量

| 变量 | 说明 |
|---|---|
| `ANIME115_STATE_DIR` | 状态目录（容器内默认 `/data/state`） |
| `ANIME115_WEB_DIR` | 前端静态目录（默认 `/data/web`） |
| `ANIME115_ACCOUNT_DIR` | 账号与 KV 状态目录（默认 `/data/state/app`） |
| `ANIME115_SERVICES_FILE` | 外部服务凭据 JSON（默认 `/data/secrets/services.json`） |
| `ANIME115_BANGUMI_CLIENT_ID / CLIENT_SECRET / REDIRECT_URI` | Bangumi OAuth 应用凭据，由环境变量或密钥注入 |
| `ANIME115_RSS_HOSTS` | 额外允许的 RSS 主机名，逗号分隔（默认仅 `mikanani.me`） |
| `ANIME115_HTTP_UA` | 出站固定 UA，默认 `anime115/<version> (+https://github.com/yywyao/anime-115)` |
| `ANIME115_NET_<SOURCE>_QPS / _CONCURRENCY / _CACHE_TTL` | 分数据源覆盖限流、并发、超时、重试、熔断与缓存策略 |
| `ANIME115_POSTER_CACHE_MB` | 图片本地缓存上限（MB，默认 512） |
| `ANIME115_TRANSFER_CONCURRENCY` | 115 转存并发数（默认 1） |

## 开发与测试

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

完整门禁：`pwsh tools/ci.ps1`（Windows）或 `bash tools/ci.sh`（Linux）。软件包由 `python tools/build_release.py` 生成，仅包含可分发源码、部署模板与文档，排除测试产物与内部工作目录。

## 项目结构

```text
server/      FastAPI 服务端（账号、转存、RSS、Bangumi、采集器状态与更新接口）
ab-ui/       React + Vite + Tailwind 前端（PWA）
collector/   独立采集器（Bangumi / TMDB / AniList / 蜜柑计划，可独立运行）
deploy/      Docker Compose、环境变量示例、反向代理与更新/回滚助手
tools/       发布包构建与 CI 门禁脚本
```

## 安全说明

- 不要提交 `.env`、`state/`、Cookie、TMDB Key、Bangumi 密钥或生产数据库。
- 建议通过 HTTPS 反向代理对外提供服务，限制管理接口访问范围并定期备份。
- 诊断反馈会先脱敏，提交 Issue 前仍请检查内容。