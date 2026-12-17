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

## 4. 内置更新、回退与自动更新

应用设置页内置「系统更新」面板：检查 GitHub Releases、显示更新说明、一键更新、回退上一版本与自动更新开关（默认关闭）。Web 容器不挂载 Docker socket，实际更新由宿主机更新助手脚本执行：

```bash
# 1) 安装脚本与配置（按实际路径修改配置）
install -d /opt/anime115-update
install -m 0755 deploy/update.sh deploy/rollback.sh deploy/update-helper.sh /opt/anime115-update/
install -m 0600 deploy/update.env.example /etc/anime115-update.env
mkdir -p /data/state/update && chown 1000:1000 /data/state/update

# 2) 安装 systemd 请求监听与每日自动更新检查
cp deploy/systemd/anime115-update-helper.service deploy/systemd/anime115-update-helper.path \
   deploy/systemd/anime115-update-auto.service deploy/systemd/anime115-update-auto.timer /etc/systemd/system/
# 若 ANIME115_UPDATE_STATE_DIR 不是 /data/state/update，请同步修改 .path 中的 PathChanged/PathExists
systemctl daemon-reload
systemctl enable --now anime115-update-helper.path anime115-update-auto.timer
```

- 手动触发更新：设置页点击「立即更新」，Web 写入 `state/update/request.json`，`anime115-update-helper.path` 立即拉起助手；脚本下载 GitHub Release 发布包，备份 app/web/collector/compose/旧镜像，构建并启动，校验 `/healthz` 版本，失败自动回滚。
- 回退：设置页点击「回退上一版本」，助手执行 `rollback.sh` 恢复最近一次更新备份并重启 Web。
- 自动更新：设置页开启开关后写入 `state/update/prefs.json`；每日 `anime115-update-auto.timer` 触发 `update-helper.sh --auto`，仅当 GitHub 最新版本高于当前版本时更新，失败自动回滚。默认关闭。
- 备份默认保留最近 5 份于 `ANIME115_BACKUP_DIR`。`deploy/update.sh` 也可通过环境变量 `ANIME115_RELEASE_FILE=/path/to/anime115-3.0.0.tar.gz` 使用本地发布包。
- 需要宿主机安装 `docker`、`python3`、`curl`、`tar`。

`bangumi.json`、`kv.json`、`users.json`、`sessions.json`、`services.json` 含敏感凭据，请保持 0600 且不要提交到代码仓库或公开分享。

## 5. 账号与密码

- 管理员初始密码仅在首次初始化时设置；登录后可在「设置 → 账号安全」凭原密码修改密码。
- 修改密码会注销其他设备的会话，当前设备保持登录。
- 重置密码（宿主机）：见 `server/README.md` 的 `manage.py user set ... --force`，会同时清空全部会话。