/** 封面偏好或自定义覆盖变化后，清理发现页与搜索结果的前端会话缓存。 */
export function invalidateCoverCaches(): void {
  try {
    sessionStorage.removeItem('anime115:discover:v5')
    const stale: string[] = []
    for (let i = 0; i < sessionStorage.length; i += 1) {
      const key = sessionStorage.key(i)
      if (key && key.startsWith('anime115:search:')) stale.push(key)
    }
    for (const key of stale) sessionStorage.removeItem(key)
  } catch {
    /* ignore */
  }
}
