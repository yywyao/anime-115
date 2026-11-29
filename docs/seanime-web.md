# Seanime 移植前端

本地移植分支使用 Seanime v3.10.5 的应用布局、侧栏、主题、基础组件和媒体视图源码。上游提交与修改记录见 [前端来源声明](../seanime-web/NOTICE.md)。[Seanime v3.10.5](https://github.com/5rahim/seanime/releases/tag/v3.10.5)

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

## 许可

Seanime 的衍生前端保留 GPL-3.0 文本、来源和修改说明。随构建使用的 Inter 字体保留 OFL 许可。Anime115 原有代码和素材的分发授权仍在核对。本分支用于本地验证，原主分支及其发布入口保持可用。
