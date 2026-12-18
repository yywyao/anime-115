import { authApi } from './api/auth'
import { setupApi } from './api/setup'
import { configApi } from './api/config'
import { coverApi } from './api/cover'
import { updateApi } from './api/update'
import { feedbackApi } from './api/feedback'
import { catalogApi } from './api/catalog'
import { tasksApi } from './api/tasks'
import { subsApi } from './api/subs'
import { rulesApi } from './api/rules'
import { notifyApi } from './api/notify'
import { bangumiApi } from './api/bangumi'

export { posterSrc, tmdbSrc, artSrc } from './api/media'

/** 统一 API 门面：实现按域拆分在 ./api/*，调用方仍 `import { api } from '../api'`。 */
export const api = {
  ...authApi,
  ...setupApi,
  ...configApi,
  ...coverApi,
  ...updateApi,
  ...feedbackApi,
  ...catalogApi,
  ...tasksApi,
  ...subsApi,
  ...rulesApi,
  ...notifyApi,
  ...bangumiApi,
}
