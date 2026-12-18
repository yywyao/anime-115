export type HelpTopic =
  | 'account115'
  | 'storage'
  | 'tmdb'
  | 'posterCache'
  | 'coverManager'
  | 'systemUpdate'
  | 'notify'
  | 'bangumi'
  | 'rss'
  | 'rules'
  | 'tasks'
  | 'collection'

export interface HelpContent {
  title: string
  intro: string
  bullets: string[]
  tip?: string
  action?: { label: string; to: string }
}

export const HELP_TOPIC_ORDER: HelpTopic[] = [
  'account115',
  'tmdb',
  'coverManager',
  'posterCache',
  'bangumi',
  'collection',
  'rss',
  'rules',
  'tasks',
  'storage',
  'notify',
  'systemUpdate',
]

export const HELP_CONTENT: Record<HelpTopic, HelpContent> = {
  account115: {
    title: '115 账号',
    intro: '这里保存用于 115 网盘转存的凭据和番剧保存根目录。',
    bullets: [
      '115 Cookie 只保存在服务端状态目录，用于提交转存任务；Cookie 失效后需要重新粘贴并保存。',
      '番剧根目录支持多级路径，例如 anime 或 anime/番剧，转存后的文件会整理到该目录下。',
      '保存 Cookie 后会自动执行一次存储配置；如已保存但未自动配置，可点击「重新配置」。',
    ],
    tip: '如果提示 Cookie 失效，请先在浏览器重新登录 115 获取新的 Cookie。',
    action: { label: '前往配置', to: '/settings?tab=account' },
  },
  storage: {
    title: '存储面板',
    intro: '选择 AList 或 OpenList 作为 115 网盘和下载器的中转面板，两者二选一。',
    bullets: [
      '切换后会使用上方 115 Cookie 自动生成面板配置，并显示挂载状态。',
      '如果面板显示未连接，可先确认 Cookie 与番剧根目录已保存，再点击「重新配置」。',
    ],
  },
  tmdb: {
    title: 'TMDB 图片',
    intro: 'TMDB 用于补充多语言的竖封面、横图和中文简介；不配置也可以正常使用。',
    bullets: [
      '支持 32 位 API Key 或 v4 读取令牌，保存前会联网校验格式和有效性。',
      '首次填写 Key 时默认使用「日文竖封面 + 无字横图」；之后可在下方分别修改竖封面和横图语言并保存。',
      '未配置 TMDB 或缺少图片时：竖封面回退 AniList / Bangumi，横图使用 AniList 同尺寸图或中性占位。',
      '图片解析顺序：单作品替换 → TMDB 候选 → AniList → BGM（仅竖封面）。',
    ],
    tip: '想启用随机封面，可在「封面管理与方案」顶部打开快捷开关；横图无字候选最多，竖图日文多图率最高。',
    action: { label: '查看封面管理', to: '/settings?tab=images' },
  },
  posterCache: {
    title: '封面缓存',
    intro: '封面会先下载到服务器本地缓存再发给浏览器，这里管理缓存占用的磁盘空间。',
    bullets: [
      '空间上限填 0 表示不限制，或填写 64–20480 MB 的整数；保存上限后立即生效。',
      '超过上限时按最久未使用顺序淘汰图片，直到占用降到上限的 80%。',
      '服务启动后和每天会自动清理过期的失败缓存（.neg）与超过 1 小时的临时文件。',
      '「清空缓存」只删除可重新下载的封面图片，不会影响收藏、订阅、方案和元数据。',
    ],
    tip: '如果封面缓存快速增长，可先设置 512–2048 MB 的上限，再按需手动点击「立即清理」。',
  },
  coverManager: {
    title: '封面管理与方案',
    intro: '统一设置竖封面与横图的选择策略、单作品替换和整套方案。',
    bullets: [
      '顶部「随机封面」：竖封面按当前语言前 3 张随机，横图按当前语言前 10 张随机，开关立即生效。',
      '随机按作品稳定分配，同一作品在各页面显示一致；只有 1 张候选图的作品不会变化。',
      '按同类型（竖封面/横图）+ 同语言分组，不按尺寸分桶；当前语言有候选但数量不足时只在当前语言内选择，不跨语言切换补齐。',
      '只有当前语言没有任何候选时才回退：无语言（无字）按无字 → TMDB 日文 → 中文 → AniList → BGM；其他语言按自身 → 无字 → 日文 → 中文 → AniList → BGM。',
      '下方高级区域可按语言精细设置「固定第 N 张」「前 N 张随机」或「自选多张随机」，修改后点「应用全部作品」。',
      '「收藏页使用 TMDB 封面」开启后，收藏卡片会按当前 TMDB 语言与随机策略显示，缺失时回退 AniList / BGM。',
      '「单作品替换」可按作品名搜索并点选某张封面或横图，优先级高于全局策略；「方案管理」可保存/切换多套配置。',
    ],
    tip: '先用顶部快捷开关即可；需要排除某些候选图时再用自选多张随机。',
  },
  systemUpdate: {
    title: '系统更新',
    intro: '查看当前版本、检查 GitHub Release 并升级或回退。',
    bullets: [
      '「立即更新」需要宿主机更新助手已连接；更新前会自动备份，健康检查失败会自动回滚。',
      '「回退上一版本」可恢复上一份备份的服务端与前端文件，期间页面会短暂不可用。',
      '自动更新默认关闭：开启后每天检查一次，有新版本时自动升级，失败会自动回滚。',
      '若提示 GitHub 当前不可用，通常是网络限制或匿名 API 限流，不影响搜索、详情和收藏等核心功能。',
    ],
    tip: '不确定新版本是否稳定时保持自动更新关闭，手动确认后再更新。',
  },
  notify: {
    title: 'Telegram 通知',
    intro: '配置 Telegram 机器人后，转存完成、失败或新集放送时可发送消息提醒。',
    bullets: [
      '填写 Bot Token 与 Chat ID 后保存；可先生成预览确认内容，再发送一条测试消息验证连接。',
      '通知配置只保存在服务端，不会返回给浏览器；清除配置后不再发送。',
    ],
  },
  bangumi: {
    title: 'Bangumi 绑定',
    intro: '绑定 Bangumi 账号后可同步收藏列表，并在发现页直接查看收藏状态和评分。',
    bullets: [
      '点击「绑定 Bangumi 账号」会跳转到 Bangumi 授权页面，授权后自动返回。',
      '同步设置决定收藏状态变化时是否自动订阅/取消追番；可按需调整同步方向与范围。',
      '如果当前部署未配置 Bangumi 应用凭据，将无法绑定，需要部署侧配置环境变量后重启服务。',
    ],
  },
  rss: {
    title: 'RSS 管理',
    intro: '订阅 Mikan RSS 后，后台会定时检查新集并生成转存任务。',
    bullets: [
      '点击「新增」粘贴 Mikan RSS 地址并提交；也可以从发现页作品详情直接订阅。',
      '订阅列表可按全部、追新中、已完结、已暂停筛选；可编辑集数范围、重新匹配或移除订阅。',
      '停止某个订阅使用「暂停/停用」，不会删除已有转存任务和收藏。',
    ],
    tip: '如果当前 115 Cookie 失效，页面会显示提示，转存任务也会失败，请先到设置更新 Cookie。',
    action: { label: '前往 RSS 管理', to: '/rss' },
  },
  rules: {
    title: '订阅规则',
    intro: '规则决定订阅时优先选择哪个字幕组、分辨率、字幕类型和种子。',
    bullets: [
      '按规则列表顺序匹配标题正则，命中后使用该规则的字幕组、分辨率与字幕类型偏好。',
      '没有命中任何规则时使用默认匹配策略；可新建多条规则分别处理不同字幕组或作品。',
      '每条规则可单独启用/停用；修改后只影响后续新集匹配，不会改动已生成的转存任务。',
    ],
  },
  tasks: {
    title: '转存任务',
    intro: '查看 115 转存队列、历史任务、失败任务和暂停任务。',
    bullets: [
      '任务状态包括待提交、下载中、改名中、已完成、失败、已取消等；页面每几秒自动刷新。',
      '失败任务可点击重试；失败常见原因是 115 Cookie 失效、目录权限或种子无可用资源。',
      '切换存储面板或修改根目录后，进行中的任务可能需要重新提交或改名。',
    ],
  },
  collection: {
    title: '我的收藏',
    intro: '绑定 Bangumi 后，这里显示想看、在看、看过、搁置、抛弃五个收藏列表。',
    bullets: [
      '可直接在卡片上修改收藏状态与评分，并同步回 Bangumi。',
      '收藏页的封面来源可在「设置 → 图片与元数据 → 封面管理与方案」中开启「收藏页使用 TMDB 封面」。',
      '开启后收藏卡片按当前 TMDB 语言和随机策略显示，缺失时回退 AniList / BGM。',
    ],
    action: { label: '前往封面设置', to: '/settings?tab=images' },
  },
}