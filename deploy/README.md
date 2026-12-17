# anime115 部署说明（发布模板）

本目录是面向自托管部署的干净模板，不包含任何真实域名、密钥或状态数据。

## 1. 准备目录与配置

```bash
cd deploy
cp .env.example .env
chmod 600 .env
mkdir -p data/state/app data/secrets web
touch data/secrets/services.json
chmod 600 data/secrets/services.json

# 构建前端产物（在仓库根目录执行）
cd ../ab-ui && npm ci && npm run build
cp -a dist/. ../deploy/web/
cd ../deploy
```

## 2. 启动服务

```bash
docker compose -f compose.example.yaml build web
docker compose -f compose.example.yaml up -d web
curl -sS http://127.0.0.1:7897/healthz
```

首次启动且状态目录为空时，打开首页完成管理员初始化。115 Cookie、TMDB Key、Telegram 通知在设置页配置；Bangumi OAuth 应用凭据只通过 `.env` 中的 `ANIME115_BANGUMI_CLIENT_*` / `ANIME115_BANGUMI_REDIRECT_URI` 提供（设置页不再展示/修改），回调地址填：

```
https://<你的域名>/api/v1/auth/bangumi/callback
```

反向代理可参考 `Caddyfile.example`，设置环境变量 `ANIME115_DOMAIN` 后加载；如使用其他反代，请保留相同的安全响应头（CSP/HSTS/X-Frame-Options 等）。`/docs`、`/redoc`、`/openapi.json` 固定返回 JSON 404。

## 3. 元数据采集器

`docker compose -f compose.example.yaml up -d` 会同时启动 `collector`：首次启动自动导入随包脱敏映射 seed，之后每 10 分钟刷新放送日历、为 scope/在播/新番抓取元数据、TMDB 图片与蜜柑 RSS。设置页配置 TMDB Key 后自动开始图片采集，无需手动复制数据库。

## 4. 升级与回滚

升级前备份（至少备份 `data/state`、`data/secrets` 与 `web/`），替换代码/前端产物后：

```bash
docker compose -f compose.example.yaml build web
docker compose -f compose.example.yaml up -d web
curl -sS http://127.0.0.1:7897/healthz
```

无人值守升级可使用 `deploy/update.sh`（先 `bash deploy/update.sh --dry-run` 检查）：自动备份、git pull --ff-only、构建启动、`/healthz` 检查，失败时恢复备份；`deploy/systemd/` 提供每日 timer 模板，默认不自动启用。

回滚：切回旧镜像或旧代码目录重新 `up -d web`，并恢复对应备份的 `state/` 与 `web/`。`bangumi.json`、`kv.json`、`users.json`、`sessions.json`、`services.json` 含敏感凭据，请保持 0600 且不要提交到代码仓库或公开分享。

## 5. 账号与密码

- 管理员初始密码仅在首次初始化时设置；登录后可在「设置 → 账号安全」凭原密码修改密码。
- 修改密码会注销其他设备的会话，当前设备保持登录。
- 重置密码（宿主机）：见 `server/README.md` 的 `manage.py user set ... --force`，会同时清空全部会话。