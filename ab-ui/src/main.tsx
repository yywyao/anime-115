import React from 'react'
import ReactDOM from 'react-dom/client'
import { HashRouter } from 'react-router-dom'
import App from './App'
import './index.css'
import './errorLog'

// Old tabs may reference a lazy chunk from the previous release. Only retry once per minute.
window.addEventListener('vite:preloadError', (event) => {
  const stamp = 'anime115:preload-retry'
  if (!navigator.onLine || Date.now() - Number(sessionStorage.getItem(stamp)) < 60000) return
  sessionStorage.setItem(stamp, String(Date.now()))
  event.preventDefault()
  location.reload()
})

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <HashRouter>
      <App />
    </HashRouter>
  </React.StrictMode>,
)

// PWA：静默注册 Service Worker（只缓存应用壳，见 public/sw.js）；顺手清掉旧子路径作用域遗留的注册
if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    const rootScope = new URL('./', window.location.href).pathname
    navigator.serviceWorker
      .getRegistrations()
      .then((regs) => {
        for (const reg of regs) {
          try {
            if (new URL(reg.scope).pathname !== rootScope) reg.unregister().catch(() => {})
          } catch {
            /* 忽略非法 scope */
          }
        }
      })
      .catch(() => {})
    navigator.serviceWorker.register('./sw.js', { scope: './' }).catch(() => {})
  })
}
