# Seanime 移植前端

Anime115 使用 Seanime v3.10.5 的 Discover、首页结构、详情标题区、侧栏、主题及交互组件。目录和媒体数据由 Anime115 提供。[前端来源声明](../seanime-web/NOTICE.md) · [Seanime v3.10.5](https://github.com/5rahim/seanime/releases/tag/v3.10.5)

「发现」和「搜索」可直接浏览。登录后可在首页查看追番及入库动态。详情页的作品资源入口浏览全剧资源，点击单集卡片可查看覆盖该集的单集与合集。日历时区和图片缓存可在「设置」中管理。

公开评分使用 Bangumi。没有 TMDB API 密钥时仍可浏览本地目录及已有素材。海报优先取已核验的日文素材，再尝试对应季度的 TMDB 和 Bangumi 海报。横版背景可回退到同一作品的 TMDB 横图。缺少可用候选时显示占位图。

## 构建与运行

```bash
cd seanime-web
npm ci
npm run typecheck
npm run build
cd ..
python run.py
```

构建将 HTML 入口写入 `templates/index.html`，并将静态资源写入 `static/seanime`。Python 服务按原路径提供页面和 API。Node.js 用于前端构建。

旧版更新器要求清单包含 `static/mikan115-ui.js` 和 `static/assets/mikan115-app.js`。这两个文件只保留兼容性注释。旧版页面、业务脚本和样式可随原版本快照回滚。

## 许可

Seanime 衍生前端保留 GPL-3.0 文本、来源和修改说明。Inter 字体采用 OFL，Embla 采用 MIT。Anime115 原有代码和素材的分发授权仍在核对。[许可证与署名](../seanime-web/NOTICE.md)
