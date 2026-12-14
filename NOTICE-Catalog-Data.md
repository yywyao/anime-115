# 公开目录来源

本地目录和缓存保留在用户自己的安装中。v0.1.0 的 Docker 镜像和便携发行包不内置目录快照、供应商元数据导出或图片数据；首次浏览从应用启用的数据源按需读取并写入本地缓存。上游不可用时，新安装不会有离线目录可读，已缓存目录仍保留。

下列记录说明应用来源和归属，不表示每个来源都允许再分发。具体字段、API 响应、图片和标识必须分别遵循上游许可及服务条款。仓库历史中已公开的旧快照不会因本次发行排除而从 Git 历史消失。

- [bangumi-data](https://github.com/bangumi-data/bangumi-data)：标题、译名、播出日期与明确的跨站链接，数据采用 CC BY 4.0。保留该来源署名。
- [open-ani/bangumi-tmdb](https://github.com/open-ani/bangumi-tmdb)：Bangumi 条目到 TMDB 作品、季或特定剧集的关联，数据采用 CC BY 4.0。内置特定剧集补全使用版本 `b866d1a4fbb1c140daa82f2b13ac86abad04c3ae`。目录更新按来源提交和 SHA-256 校验 `episodes.json`，保留映射来源与校验状态。未经在线核验的关联需要一致的播出日期和已确认的作品 ID。
- [Fribb/anime-lists](https://github.com/Fribb/anime-lists)：AniList、MAL、AniDB 与 TMDB 等来源的 ID 对照。该项目聚合 Anime-Lists 和 anime-offline-database；原始数据及各来源的许可与署名要求以相应项目为准。本项目保留来源记录，不将其重新标注为自有数据。
- [蜜柑计划](https://mikanani.me/)：公开季度、作品 ID、字幕组信息、Bangumi 链接及原始封面。
- [TMDB](https://www.themoviedb.org/)：已有资料和使用 TMDB API 取得的元数据与图片。This product uses the TMDB API but is not endorsed or certified by TMDB.
- [Anime Garden](https://animes.garden/)：按已确认的 Bangumi 作品编号查询资源及 RSS。资源名称及素材的权利归各自权利人。
- [TMDB 每日 ID 导出](https://developer.themoviedb.org/docs/daily-id-exports)：`seed/tmdb-original-titles.json` 来自 2026-11-27 的官方电影和电视剧导出，仅保留本目录已有的、媒体类型和 TMDB ID 一致的原名。没有译名时可离线使用原名。
- `seed/bangumi-zh-hans.json` 仅包含 bangumi-data 中与现有 Bangumi ID 明确对应的唯一简中名称。`seed/tmdb-japanese-posters.json` 记录经人工确认的 [《名侦探光之美少女！》TMDB 日文竖版海报](https://image.tmdb.org/t/p/original/zuPQ9R5x17EM6xEA37TLRkL2BGD.jpg)。
- `seed/tmdb-japanese-logos.json` 恢复原目录中已按 TMDB ID、媒体类型和图内日文核验的 Logo。后续素材通过 TMDB 的图片语言标签自动选取。Bangumi 原封面和中文简介从 [公开作品 API](https://bangumi.github.io/api/) 按明确的条目 ID 获取。

目录关联以可核验的来源记录为依据。新安装可直接读取 Bangumi 公开目录、关键词检索和剧集排期。竖版优先使用按官方授权接口取得的同季 TMDB 图片，然后尝试已启用的 AniList，最后尝试确切 Bangumi 条目的官方封面。Bangumi 条目封面只以带条目 ID 的 URL 引用保存，浏览器从 Bangumi CDN 请求。普通封面限定竖版，背景缺图时保留现有空位。图片作品及标识权利归各自权利人，Bangumi 条目图按 [Bangumi 版权声明及开发者使用协议](https://bgm.tv/about/copyright) 使用，发行包不包含图片。AniList 仅在部署者确认符合 [AniList 使用条款](https://anilist.gitbook.io/anilist-apiv2-docs/docs/guide/terms-of-use) 后启用。上游失败时保留已缓存资料并退避重试。

图片缓存使用 [Pillow](https://github.com/python-pillow/Pillow/blob/13.0.0/LICENSE) 检查下载图像是否可以解码。Pillow 采用 MIT-CMU 许可，已安装的发行包随其依赖元数据提供许可证。

当前已排除公开镜像、便携发行包和更新清单的离线数据种子。第三方标识图片的再分发权仍需单独确认；在完成审查前不得创建公开版本或容器镜像。
