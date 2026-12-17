# anime115 服务端（v2.7）

anime115 门户的自有后端：FastAPI 单进程同时提供 Web 页面、账号系统、REST 接口、Bangumi 集成与后台转存引擎。

## 目录结构

```
server/
  Dockerfile            自有镜像（python:3.14-slim@digest，非 root uid 1000，pip --require-hashes）
  requirements.in       直接依赖（人工维护）
  requirements.txt      pip-compile 生成的带 sha256 锁文件（--generate-hashes）
  pytest.ini            pytest 配置（pythonpath=.）
  manage.py             账号/会话管理（宿主机直接运行）
  tests/                单元测试（urlguard / naming / auth / bangumi / engine）
  anime115/
    paths.py            所有路径的唯一来源（环境变量可覆盖）
    runtime.py          Settings（settings.json）+ Ctx
    store.py            FileKV（kv.json，0600 原子写）
    auth.py             账号（bcrypt cost 12）+ 会话（token sha256，30 天滑动续期）
    urlguard.py         URL 白名单 / 公网 IP 校验 / 逐跳重定向校验（防 SSRF）
    rss.py              RSS 解析（复用 urlguard.safe_get 与 naming.season_from_title）
    bangumi.py          Bangumi OAuth / 收藏 / 评分 / 五状态动作 / 自动追番（2.2）
    server.py           FastAPI 应用：/api/v1/auth/*、业务路由、SPA 静态（/docs 等 JSON 404）
    service/
      engine.py         转存 / 改名 / 订阅 / 发现 / 目录缓存 / RSS 解析缓存 / 通知触发
      router.py         业务 REST 路由（/api/v1/anime115/*）
      bangumi_router.py Bangumi 业务路由（/api/v1/anime115/bangumi/*）
      clients.py        Pan115 / PanClient（alist、openlist）
      naming.py         文件名解析与规范化（含中文季标 / 集范围）
      maintenance.py    内置更新状态、GitHub 版本检查与更新助手请求队列
      feedback.py       日志反馈脱敏与 GitHub Issue 报告
      bencode.py        .torrent → 磁力链
    logbuf.py           最近告警/错误环形缓冲（供反馈摘要使用）
      notify.py         Telegram 通知（配置存 kv.notify_cfg）
```

## 环境变量（均有默认值）

| 变量 | 默认 | 说明 |
|---|---|---|
| `ANIME115_STATE_DIR` | `/data/state` | 运行状态目录 |
| `ANIME115_WEB_DIR` | `/data/web` | 前端静态产物 |
| `ANIME115_SERVICES_FILE` | `/data/secrets/services.json` | 外部服务凭据（只读） |
| `ANIME115_ACCOUNT_DIR` | `<STATE_DIR>/app` | kv.json / users.json / sessions.json / settings.json / bangumi.json |
| `ANIME115_SETTINGS_FILE` | `<ACCOUNT_DIR>/settings.json` | 应用设置（缺省即默认值） |
| `ANIME115_BANGUMI_CLIENT_ID` | 无（回退读取 `bangumi.json.oauth.client_id`） | Bangumi OAuth App ID（部署侧配置，UI/接口不再展示与修改） |
| `ANIME115_BANGUMI_CLIENT_SECRET` | 无（回退读取 `bangumi.json.oauth.client_secret`） | Bangumi App Secret（部署侧配置，0600 环境文件） |
| `ANIME115_BANGUMI_REDIRECT_URI` | 无（回退读取 `bangumi.json.oauth.redirect_uri`） | 回调地址，如 `https://<域名>/api/v1/auth/bangumi/callback` |
| `ANIME115_RSS_HOSTS` | 空（默认仅 `mikanani.me`） | 追加允许抓取的 RSS 主机名（逗号分隔，含子域） |

## 接口前缀

- 主前缀：`/api/v1/anime115/*`（`/api/v1/auth/*` 为账号与 Bangumi OAuth 接口）
- 发现/放送日历：`GET /api/v1/anime115/discover` 返回 hero / today / season / top / related 及按周一到周日分组的 `week`（7 项，每项 `{weekday, items}`）、`airing_total`；`week` 不要求 `has_res=true`，用于放送日历展示全部在播番剧
- 账号：`POST /api/v1/auth/login`、`POST /api/v1/auth/logout`、`GET /api/v1/auth/me`、`POST /api/v1/auth/password`（凭原密码改密，成功后保留当前会话并注销其他设备会话）
- 兼容别名：`/api/v1/plugins/anime115/*`（同一 router 再挂一次，下个版本移除）
- 旧书签：`/api/v1/plugins/anime115/web/app/*` → 301 到 `/?<query>`（保留 `#hash`）
- Bangumi 业务路由：`GET /api/v1/anime115/bangumi/account`、`POST /unbind`、`POST /settings`、`GET /collections`、`GET /collections/{bgm}`、`POST /collections`、`POST /sync`（`POST /bangumi/config` 已于 2.2 下线，返回 404）
- Telegram 通知：`GET /api/v1/anime115/notify`、`POST /notify/test`（仅预览）、`POST /notify/test-send`（按当前配置真实发送一条测试消息）、`POST /notify/config`；`notify_sent` 去重窗口 6 小时（兼容旧格式，最多保留 200 条）
- Bangumi OAuth：`GET /api/v1/auth/bangumi/status`、`GET /api/v1/auth/bangumi/start?mode=bind|login`、`GET /api/v1/auth/bangumi/callback`
- 应用文档：`/docs`、`/redoc`、`/openapi.json` 返回 JSON 404（Caddy 层与应用层均已关闭）

## 构建与运行（VPS）

```bash
# 构建镜像（Dockerfile 固定基础镜像 digest，pip install --require-hashes）
docker build -t anime115-web:2.6 server
# 启动（compose 管理，见 /opt/anime115/compose.yaml 的 web 服务）
docker compose -f /opt/anime115/compose.yaml up -d web
# 本地验证
curl -sS http://127.0.0.1:7897/healthz
```

## 测试

```bash
cd server
python -m pytest tests -q          # 53 passed（urlguard / naming / auth / bangumi / engine / notify）
# 前端类型检查 + 构建 + Playwright 真实登录回归（需环境变量 ANIME115_TEST_USER / ANIME115_TEST_PASS）
bash ../tools/ci.sh                # Windows: pwsh ../tools/ci.ps1；跳过 E2E: ANIME115_SKIP_E2E=1
# 发布包（只含公开代码/构建产物/测试/模板，排除测试态与内部文档）
python ../tools/build_release.py
```

## 发布部署模板

仓库根目录 `deploy/` 提供 `compose.example.yaml`、`.env.example`、`Caddyfile.example` 与 `README.md`；`.env` 中配置 `ANIME115_BANGUMI_CLIENT_ID/SECRET/REDIRECT_URI`（通过 compose environment 注入容器）、`ANIME115_DOMAIN` 与路径。线上 compose 使用 `/opt/anime115/bangumi.env`（0600，root 所有）通过 `env_file` 注入，备份脚本已包含该文件与本机 `.env`。

## 账号管理

```bash
export ANIME115_ACCOUNT_DIR=/data/state/app
python3 server/manage.py user list
python3 server/manage.py user set admin '<新密码>'            # 已有账号时拒绝覆盖
python3 server/manage.py user set admin '<新密码>' --force    # 覆盖并清空全部会话
python3 server/manage.py session clear
# 日常修改密码也可在网页「设置 → 账号安全」完成（需原密码；保留当前设备、注销其他设备）
```

## 宿主机协作文件（容器内 /data/state）

- `panel`：当前面板（alist/openlist），宿主机 `anime115-panel.path` → `apply-panel.sh` 停/起另一个容器
- `cleanup`：清 CK 时触发宿主机 `cleanup-ck.sh` 清掉另一个面板里的 115 存储
- `meta/`、`releases/`、`rss/`、`cache/`、`posters/`：采集器产物与本地缓存（`cache/rss-<sha1>.xml` 为 RSS 解析缓存）