# Anime115 云端开发交接

记录日期 2026-12-02。开发分支为 **dev/cloud-handoff**，取自本地 **ui/seanime-port** 的 **11bd2d5f88ed81741a23a12b52d6ca8e048a2bfe**。程序版本为 **060f148fa0591409fd723af9e20928f377c1d0bd**，更新清单覆盖 195 个受管文件。当前分支用于开发交接。发布和生产变更按独立流程验收。远端 main 在交接前为 d48630a，与本地开发线的共同祖先为 f67a935。后续整合前先检查双方差异。

## 架构和目录

| 目录或文件 | 职责 |
| --- | --- |
| run.py、mikan115/supervisor.py、mikan115/server.py | Python 启动与进程监护、页面和 API、会话与权限 |
| mikan115/catalog.py、catalog_sync.py、public_presentation.py、metadata.py | 本地公开目录、联网增量刷新、来源身份与作品、季度和单集投影 |
| mikan115/artwork_cache.py、store.py | 图片持久化、审核、淘汰和重试，以及 SQLite 运行状态 |
| mikan115/resource_finder.py、inventory.py、batch.py | 双源检索、资源缓存、BTIH 去重、库存和任务编排 |
| seanime-web/src/anime115/、seanime-web/src/components/ | Seanime v3.10.5 衍生 React/TypeScript 界面、业务交互和共享组件 |
| templates/index.html、static/seanime/ | Rsbuild 产出，由 Python 服务同源提供 |
| seed/ | 已跟踪的公开目录种子、来源映射和程序更新清单。catalog.sqlite 是目录种子 |
| tests/、tools/、deploy/、compose.yaml | 回归用例、初始化和打包工具、Linux 容器与服务配置 |

## 原始任务与需求

本轮要移除发现页截图中的「动漫 / 日历」选项栏，并独立接管第三阶段。以稳定基准 7efef3f、初始程序 3043092、初始清单 165a076、后续提交和已确认设计为参照。要求保留已有代码、用户数据与旧版业务，审查功能回退、测试断言、并发、安全、缓存和性能。发现页及详情页需保持 Seanime Hero、局部遮罩和自然渐变，悬停卡片使用顶端约 16:9 横图，保留延迟、边缘避让和关闭。浏览器验收要求 390、768、1440、1920 像素，以及佐藤同学、愚者之夜、赛博朋克：边缘行者 2、名侦探光之美少女！、尖帽子的魔法工坊和海贼王。

资料职责为 Bangumi 提供名称、简介、类别、评分、关系、角色、声优及个人收藏。TMDB 提供海报、横图、日文 Logo 及剧照，open-ani 辅助季集映射。按已核验无字、可信无字候选、适用的日文或其他关联素材和占位顺序选择。禁止把空语言当作审核通过，禁止用 Bangumi 作品封面或裁切竖图充作横图，禁止跨作品、季、集借图。固定样本需从全体分母统计缺图并区分来源、映射、网络和缓存原因。

手动资源窗口要求默认空选，支持单选、多选、全选、取消全选、分组和筛选，随选统计集数。提供 115、VPS、STRM 三个目标，保留 RSS、自动追新和指定字幕组。手动窗口移除补缺、洗版、全集三模式，自动化仍可按规则补集和更新版本。单集卡片主体直接打开资源抽屉，全集包显示覆盖范围。双源为蜜柑和 Anime Garden，BTIH 去重，合并请求，先显示列表再核对库存，普通选择保持零额外请求，提交时复核身份、冲突和库存。

工程要求覆盖旧设置和业务迁移、Linux Docker 冷启和重启、增量升级、失败恢复与回滚、账号和文件保留、代理和缓存防护、上线许可。时间目标为季度冷读小于 2 秒、热读小于 500ms，常规页面热开争取小于 1 秒，资源抽屉热开接近 100ms，普通筛选和选择小于 100ms。公开分发前需分别核对 Seanime GPL、依赖、字体、数据、图片以及聚合目录和种子目录的再分发条件。

## 26 项当前状态

| # | 需求 | 状态和验收边界 |
| --- | --- | --- |
| 01 | 开发基础与架构 | 完成。Python 服务、React 前端、构建及本地预览已运行 |
| 02 | 数据来源及职责划分 | 实现。严格身份规则已回归，待刷新样本仍影响覆盖率 |
| 03 | 离线数据库与索引 | 完成。目录种子、SQLite 和固定样本已读 |
| 04 | 单集缩略图 | 部分验证。核对首 24 集分页，长篇全量未测 |
| 05 | 图片持久化缓存 | 实现。缓存审核、并发清理、按来源重试有回归 |
| 06 | 无字视觉素材 | 部分完成。候选优先级已实现，样本中审核确认覆盖为零 |
| 07 | 首页及发现页趋势 | 部分完成。Bangumi 与 TMDB 的现有展示保留，AniList 和 MAL 实时趋势未启用 |
| 08 | Hero 轮播与背景 | 已在浏览器检查。手机 Hero 与上游存在设计差异 |
| 09 | Bangumi 评分 | 已验证显示及佐藤样本的官方条目链接 |
| 10 | 搜索及分页 | 实现。各筛选和回退场景仍需逐项浏览器验收 |
| 11 | 月历 | 已验证独立侧栏入口、移动导航及无背景事件显示 |
| 12 | 作品详情页 | 已看六部样本首屏，佐藤样本另测画像滚动加载 |
| 13 | 元数据关联与外链 | 已复核规范 ID 和季度范围，覆盖不足仍显示缺失 |
| 14 | 悬停卡片 | 已验证 16:9、指针可移入、离开关闭和布局不位移 |
| 15 | Bangumi 绑定 | 入口和逻辑保留。真实授权需独立测试账号 |
| 16 | 收藏、评分、进度 | 已实现。真实账号写入、重读和撤销待测 |
| 17 | 我的收藏与追新 | 部分验证。隔离回归通过，实际账号流程待测 |
| 18 | 资源窗口 | 模拟环境已测。真实双源及三个目标写入待测 |
| 19 | 蜜柑与 Anime Garden | 已实现。去重与缓存回归覆盖，真实上游稳定性待测 |
| 20 | RSS 与追新 | 已有规则、归档和候选队列。长期运行及真实通知待测 |
| 21 | 登录初始化 | 本地自动化覆盖。最终候选 Docker 初始化与重启未验收 |
| 22 | 整体 UI/UX | 四尺寸发现页已验收。其余页面所有尺寸及登录状态的视觉矩阵未完成 |
| 23 | 性能和安全 | 防护及回归已补充。页面性能趋势和真实代理场景待复测 |
| 24 | 开发顺序和版本管理 | 原开发线和基准保留，交接分支包含本地修复历史 |
| 25 | 工程验收 | Windows 全量回归与构建通过。最终 Linux 构建、回滚及数据保留待补 |
| 26 | 许可和交付 | 私有候选用于内部验收，聚合数据的公开分发范围待确认 |

## 已改模块与关键行为

- **发现与详情**。seanime-web/src/anime115/discover/index.tsx 去掉内嵌切换。discover-page-header.tsx、discover-trending.tsx 与 media/ 下的组件保留 Hero、内容栏、局部渐变和悬停横图。detail/detail-page.tsx 采用共享 IntersectionObserver，等剧集查询布局稳定后再按视区加载人物图。日历无图事件产生的多余数字、导航关闭按钮的无障碍名称和详情 Bangumi 链接已修复。
- **目录和图片**。catalog.py、public_presentation.py、metadata.py 严格限定作品及季集。人物图按已确认的 Bangumi 角色或声优身份关联。artwork_cache.py 独立记住审核来源，清理时递增代次并拒绝旧任务回写，失败退避区分具体来源。受信图片域、连接地址、重定向、代理和路径均有校验。真实 Clash/TUN 场景仍待测。
- **资源和旧功能**。resource_finder.py、inventory.py、batch.py 与前端 business/resources.jsx 负责筛选、非阻塞库存和提交检查。自动追新保留补集和版本更新逻辑。旧 115、AList/Sonarr、磁力导入、改名、目录整理、库存、VPS、STRM、媒体服务、RSS、通知、更新及回滚有相应业务或入口。OpenList 专用入口与完整联调仍缺。浏览器打开设置页只能证明入口可达。
- **交付**。Dockerfile、.dockerignore、tools/package.py 限制构建和打包范围。模板和静态产物已提交，程序与清单独立提交。说明和许可证见 docs/seanime-web.md、seanime-web/NOTICE.md、NOTICE-Catalog-Data.md。

## 已通过的检查与遗留问题

| 项目 | 结果与复核方法 |
| --- | --- |
| 基础构建 | Python AST 111 个文件，npm run typecheck，npm run build 与 Node 22/22 已通过。Rsbuild 仍提示一个 Tailwind 缓动类歧义，构建继续成功。重跑 npm run build 可看到该提示 |
| Python 全量 | Windows 当前程序运行 525 项，522 通过，3 跳过，用时 622.833 秒。包括 Windows 跳过的原生符号链接用例 |
| 浏览器 | 四尺寸发现页没有页面横向溢出或内嵌切换。测试独立日历、移动导航 Escape 和焦点恢复。六部作品详情有首屏证据。佐藤详情 32 个画像滚动前零请求，滚动后全部解码 |
| 图片覆盖 | 同一固定 100 部，100 个详情返回。TMDB 海报候选 84/93，横图 82/93，日文 Logo 77/100，已核验无字海报和横图均为 0。43 部显示 metadata_pending。角色图候选 1329/1533，声优图候选 1444/1447。每部最多取首 24 集，1168 集中 891 集有剧照候选，71 部有至少一张。候选与实际解码分别统计。新快照重测时保留作品 ID、缓存初始化、候选、HTTP 错误和解码状态 |
| 性能 | 中间版本 59626ee 的本地八次采样，首页与发现 appReady 中位数/P95 约 1045/1166ms 与 1527/1895ms。稳定基准约 773/1766ms 与 671/830ms，详情也有回退迹象。最终 060f148 尚缺同条件复测。用同一数据、Chrome、视口和缓存分别测候选及 7efef3f。模拟资源抽屉热开中位数 114ms，选择 34ms，普通选择新增请求 0 |
| 移动 Hero | 390 或 768 像素打开 /discover，可见移动 Hero。与 Seanime v3.10.5 同尺寸对照，先确认目标设计再调整 |
| Linux 与回滚 | Windows 主机无可用 Docker 环境。向已授权隔离 Linux 目录传输时 SSH 多次重置，最终候选未完成容器构建及全量回归。复跑需要单独的 Linux Docker 环境、空数据卷、稳定基准快照和仅供测试的账号 |
| 真实业务 | 测试账号验收仍需覆盖 Bangumi 同步、115/AList/OpenList/Sonarr、三个下载目标、媒体库联动与通知，并记录持久化、权限和错误恢复 |
| 分发 | Seanime 衍生部分保留 GPL-3.0、来源和修改声明，发行时应提供相应源码。聚合种子含多来源资料，公开数据再分发仍需逐来源核对。参见 [Seanime GPL](https://github.com/5rahim/seanime/blob/v3.10.5/LICENSE)、[TMDB API 约定](https://developer.themoviedb.org/docs/faq) 与 [Bangumi 版权声明](https://bgm.tv/about/copyright) |

## 云端环境与初始化

Git、Python 3.12+、Node.js 24 与 npm 可复现当前构建。容器验收使用 Linux、Docker 和 Compose v2。FFprobe 可选。使用专用云端工作区和空开发数据目录。依赖从 requirements.txt 和 seanime-web/package-lock.json 安装。

~~~bash
git switch dev/cloud-handoff
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
npm --prefix seanime-web ci
npm --prefix seanime-web run typecheck
npm --prefix seanime-web test
npm --prefix seanime-web run build
python -m unittest discover -s tests
~~~

本地启动时从安全配置注入 MIKAN_SETUP_TOKEN，并执行下列命令。首次打开浏览器创建本地测试管理员。公开目录可先匿名浏览。外部凭据按需在设置中填写，使用测试账号。

~~~bash
MIKAN_HOST=127.0.0.1 MIKAN_PORT=18982 MIKAN_DATA_DIR="$PWD/data" MIKAN_CATALOG_AUTO_UPDATE=0 python run.py
~~~

Docker 隔离环境在独立 checkout 运行 python3 tools/configure.py 生成私有 .env，然后运行 docker compose config -q、docker compose build 和 docker compose up -d 。使用新的运行目录及唯一 Compose 项目名，确认映射端口未占用。应用健康检查为 GET /api/health。

| 变量 | 用途 |
| --- | --- |
| MIKAN_SETUP_TOKEN、ALIST_PASSWORD | 安装令牌及自动服务凭据，由私有配置或秘密管理服务注入 |
| MIKAN_HOST、MIKAN_PORT、MIKAN_DATA_DIR | 绑定地址、端口及运行数据目录 |
| MIKAN_SECURE_COOKIE、MIKAN_URL | HTTPS Cookie 策略和蜜柑上游 |
| MIKAN_CATALOG_AUTO_UPDATE、MIKAN_RSS_INTERVAL、MIKAN_WORKER_INTERVAL | 目录自动更新和轮询控制 |
| APP_UID、APP_GID、TZ、MIKAN_INSTALL_FFPROBE | 容器权限、时区及可选媒体依赖 |
| ALIST_URL、ALIST_USERNAME、ALIST_TOKEN、ALIST_MANAGED | 可选 AList 连接与托管 |
| SONARR_URL、SONARR_API_VERSION、SONARR_MANAGED | Sonarr 连接与托管；自定义凭据通过设置保存 |

程序改动后先构建并提交受管资产，再用 python tools/build_update_manifest.py --revision <程序提交> 重建清单。当前交接文档提交直接继承原程序和清单。账号库、会话、图片缓存、私有日志、运行状态和凭据通过独立渠道管理。

## 下一阶段顺序与验收标准

1. 在隔离 Linux 环境运行最终候选 Docker 构建、初始化、重启、全量 Python 测试和原生符号链接保护。用稳定基准演练升级、失败恢复和回滚，核对配置、密钥、用户数据、会话、图片缓存、媒体文件和健康版本。
2. 固定 100 部作品，等元数据刷新收敛后继续统计海报、横图、Logo、人物、声优与完整剧集分页。按无上游素材、缺映射、请求失败、缓存失败和应用错误记录。只在身份核对通过后增加候选。
3. 复测冷热缓存、首屏、返回导航与请求瀑布。按中位数和 P95 对照上述目标。资源选择继续要求零额外上游请求。
4. 补齐四尺寸登录场景、收藏、设置、任务、资源抽屉及媒体库的实际浏览器检查。单集资源范围、默认空选、组合筛选、重复任务阻止、异常恢复与重启持久化都要验证。
5. 在有授权的测试账号上完成外部联调，确认第三方数据和字体等发行条件。端到端证据与许可核对均齐备后，再单独决定正式发布。
