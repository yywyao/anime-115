# Changelog

## 2.7.0 - 2026-12-17

### 新增
- 设置页新增「系统更新」面板：检查 GitHub Releases、查看更新说明、立即更新、回退上一版本与自动更新开关（默认关闭）。更新由宿主机更新助手执行：备份 app/web/collector/compose/旧镜像 → 下载 Release 发布包 → 构建重启 → 校验 `/healthz` 版本，失败自动回滚；备份默认保留最近 5 份。
- 设置页新增「帮助与反馈」：生成脱敏诊断报告（应用版本、浏览器/系统、近期前端错误、服务端告警摘要、采集器与更新状态），预览后可一键打开预填 GitHub Issue 页面，也支持复制/下载完整报告；自动隐藏密码、Cookie、Token、邮箱、域名、IP 与服务器路径。
- 新增 `deploy/update-helper.sh`、`deploy/rollback.sh`、`deploy/update.env.example` 与更新助手 systemd path/timer 模板；仓库增加 GitHub Issue 模板。

### 改进
- 搜索改为本地优先：后端按 `index.json` 的 mtime/size 缓存解析结果，本地命中充足时直接返回，不再每次等待 Bangumi 外部接口；外部结果使用 3 秒短超时并缓存成功/空结果，超时或失败仅返回本地结果。
- 前端搜索输入增加 280ms 防抖自动搜索，并取消过期请求，避免旧结果覆盖新输入；保留回车/按钮立即搜索与本地缓存。
- 生产 collector unit 显式设置状态/采集目录环境变量，修复路径默认值变化后的锁文件路径错误。

### 版本
- 后端/前端版本升级到 `2.7.0`，Service Worker 缓存升级为 `anime115-shell-v35`。

## 2.6.0 - 2026-12-17

### 新增
- 无 TMDB Key 也能完整自动运行：采集器会继续抓取 Bangumi 元数据、通过标题变体解析 BGM↔Mikan 映射、预热蜜柑 RSS/releases，并调用 AniList 获取评分与横幅/竖图兜底；设置页之后填入 TMDB Key 会自动升级为 TMDB 多语言图片。
- AniList 媒体缓存表（`anilist_media`）新增竖封面与横幅缓存；导出索引写入 `poster_anilist / backdrop_anilist / anilist_id`，后端图片代理白名单加入 `anilist.co`。
- 全新安装首轮入库按「用户 scope → 有 seed 映射的在播番 → 其它在播番 → 高 BGM ID」排序，避免先抓无映射的非日本短片。
- 无人值守部署模板：`deploy/update.sh`（备份、git pull、构建、健康检查、失败回滚）及每日 `deploy/systemd/anime115-update.{service,timer}`（默认不启用）。

### 修复
- 修复 `/discover` 缓存版本判断仍为 v4 导致每次重建；采集器导出索引后清除 discover 缓存，新装空状态可立即看到采集结果。
- 修复无 scope.json 时 `/collector` 的 `scope_count` 被覆盖为 0。
- 采集器 Dockerfile 移除固定 UID，创建 `/data/state`、`/data/collector`，避免全新挂载卷权限导致写入失败。
- 脱敏发布内容：移除个人部署路径、历史工具脚本与本地 requirements 路径注释。

### 版本
- 后端/前端版本升级到 `2.6.0`，Service Worker 缓存升级为 `anime115-shell-v34`。

## 2.5.0 - 2026-12-17

### 新增
- 设置页 TMDB 卡片新增「竖封面语言」「横图语言」选择（无语言/中文/日本語/English），保存后即时生效；横向图同样按语言分别保留，找不到对应语言自动回退。
- 首页与卡片竖封面优先使用所选语言的 TMDB 竖图，并增加 342/500/780 响应式 `srcSet`，改善高分屏清晰度；无 TMDB 映射时回退 Bangumi 封面。
- 采集器随仓库与发布包提供（`collector/`）：首次启动自动导入脱敏映射 seed（3,253 条 BGM↔Mikan、21,408 条 BGM↔TMDB），支持新番按标题自动解析映射；`deploy/compose.example.yaml` 新增 `collector` 服务，配置 TMDB Key 后自动采集图片/RSS。
- `tools/build_release.py` 纳入 `collector/`、脱敏 seed 与部署模板。

### 改进
- 桌面端详情页横图改为固定置顶背景，向下滚动仍可见；底部由主色渐变层平滑过渡，图片下方不足区域由过渡层填满。
- 关联推荐改为多部 Hero 作品关系轮流合并，并限制同一作品系列最多 2 条，不再被单一作品占满。
- 放送日历仅保留日本动画，过滤国产与欧美动画，并同步「今日放送」口径。
- 高分榜改为按 AniList 评分排序（无 AniList 评分时回退 BGM 评分）。
- RSS 管理页增加 30 秒订阅缓存与 60 秒状态缓存，快速切回不重复请求；页面隐藏暂停轮询，增删改与手动检查后主动刷新。
- 清理旧版历史遗留注释、采集器 UA 与发布包中的无关痕迹；发布包凭据与域名/IP 扫描 0 命中。

### 版本
- 后端/前端版本统一升级到 `2.5.0`，Service Worker 缓存升级为 `anime115-shell-v33`。

## 2.4.0 - 2026-12-17

### 新增
- 桌面端番剧卡片悬浮弹层底部新增 Bangumi 五状态收藏快捷切换（想看 / 在看 / 看过 / 搁置 / 抛弃），已收藏条目可直接切换状态，重复点击当前状态不提交请求；同一页面多张卡片与详情页收藏状态通过缓存和事件保持同步。
- 移动端不渲染悬浮收藏条，保持点击卡片进入详情页的原有交互；详情页完整收藏条与评分面板不变。

### 说明
- Bangumi API v0 不提供删除条目收藏接口，本版本只支持五状态互斥切换，不提供「取消收藏」。
- 版本统一升级到 `2.4.0`，Service Worker 缓存名升级为 `anime115-shell-v32`。

## 2.3.0 - 2026-12-17

### 新增
- 新增「放送日历」页面（`/calendar`）：按周一至周日查看在播番剧，显示每日数量、今天高亮、单日卡片网格，复用现有 `BgmCard` 与响应式视觉规范。
- 桌面侧栏新增「放送日历」入口，移动端「更多」抽屉新增入口，发现页「今日放送」增加「放送日历」跳转入口。
- `/api/v1/anime115/discover` 新增 7 天 `week` 分组与 `airing_total`；放送日历包含暂无蜜柑映射的在播新番，既有 hero / today / season / top / related 口径保持不变。

### 其他
- 版本统一升级到 `2.3.0`，Service Worker 缓存名升级为 `anime115-shell-v31`。

## 2.2.0 - 2026-12-17

### 新增
- 设置页新增「账号安全」修改密码：凭原密码修改，成功后注销其他设备会话、当前设备保持登录。
- Telegram 设置新增「发送测试消息」，可真实发送测试通知；通知去重改为 6 小时时间窗（兼容旧记录）。
- 新增发布部署模板 `deploy/`（Compose / 环境变量 / Caddy 示例）与发布包构建脚本 `tools/build_release.py`。

### 安全与质量
- Bangumi OAuth 凭据改由部署侧环境变量提供（兼容回退旧 `bangumi.json.oauth`）；下线 `/bangumi/config` 接口与设置页应用配置区。
- RSS 抓取统一走白名单与公网 IP 校验（`urlguard.py`），禁用自动重定向并逐跳检查，防 SSRF。
- 订阅锁缩小临界区，网络请求不再持锁；修复并发订阅阻塞与更新丢失。
- 依赖升级后 `npm audit` 0 漏洞、`pip-audit` 0 漏洞；Dockerfile 固定基础镜像 digest，Python 依赖启用 sha256 哈希锁定。
- 新增自动追番回退（搜索 RSS / 待追番列表）、中文季标与集范围解析修复、RSS 解析缓存（秒级返回）、browse 目录 45s 缓存、收藏页搜索/排序/分页。
- 前端 TypeScript 检查 0 错误并接入构建门禁；新增 pytest 单元测试与 Playwright 真实登录 + 视觉回归基线。
- Caddy 增加 CSP 安全头；`/docs`、`/redoc`、`/openapi.json` 返回 JSON 404。