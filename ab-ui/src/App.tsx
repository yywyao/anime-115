import { createContext, lazy, Suspense, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { useViewPosition } from './useViewPosition'
import { Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { api } from './api'
import { invalidateCollectionsCache } from './collectionCache'
import LoginPage from './pages/LoginPage'
import DiscoverPage from './pages/DiscoverPage'
import CalendarPage from './pages/CalendarPage'
import RssPage from './pages/RssPage'
import TasksPage from './pages/TasksPage'
import SeriesPage from './pages/SeriesPage'
import LibraryPage from './pages/LibraryPage'
import MetaPage from './pages/MetaPage'
import CollectionPage from './pages/CollectionPage'
const RulesPage = lazy(() => import('./pages/RulesPage'))
const SettingsPage = lazy(() => import('./pages/SettingsPage'))
const StatusPage = lazy(() => import('./pages/StatusPage'))
import Sidebar from './components/Sidebar'
import MobileTabBar from './components/MobileTabBar'
import CookieBanner from './components/CookieBanner'
import { ToastHost, type ToastItem } from './components/Toast'

interface AuthState {
  authed: boolean
  checking: boolean
  login: (u: string, p: string) => Promise<void>
  logout: () => void
}

const AuthCtx = createContext<AuthState>({
  authed: false,
  checking: true,
  login: async () => {},
  logout: () => {},
})

export const useAuth = () => useContext(AuthCtx)

interface ToastCtx {
  push: (text: string, kind?: 'ok' | 'err' | 'info') => void
}
const ToastCtx = createContext<ToastCtx>({ push: () => {} })
export const useToast = () => useContext(ToastCtx)

export default function App() {
  const [authed, setAuthed] = useState(false)
  const [checking, setChecking] = useState(true)
  const [toasts, setToasts] = useState<ToastItem[]>([])
  const location = useLocation()
  const mainRef = useRef<HTMLElement>(null)

  useViewPosition(mainRef, authed)
  useEffect(() => {
    if ('scrollRestoration' in history) history.scrollRestoration = 'manual'
  }, [])
  useEffect(() => {
    if (!authed) return
    const run = () => {
      import('./pages/SettingsPage').catch(() => {})
      import('./pages/StatusPage').catch(() => {})
      import('./pages/RulesPage').catch(() => {})
    }
    const w = window as any
    const id = w.requestIdleCallback ? w.requestIdleCallback(run, { timeout: 2500 }) : window.setTimeout(run, 1200)
    return () => {
      if (w.cancelIdleCallback) w.cancelIdleCallback(id)
      else window.clearTimeout(id)
    }
  }, [authed])

  useEffect(() => {
    api
      .authSession()
      .then((s) => setAuthed(!!s?.authenticated))
      .catch(() => setAuthed(false))
      .finally(() => setChecking(false))
  }, [])

  const login = useCallback(async (u: string, p: string) => {
    await api.login(u, p)
    invalidateCollectionsCache()
    setAuthed(true)
  }, [])

  const logout = useCallback(() => {
    // 通知服务端作废会话（失败也照样退回登录页，避免卡住）
    api.logout().catch(() => {})
    invalidateCollectionsCache()
    setAuthed(false)
  }, [])

  const push = useCallback((text: string, kind: 'ok' | 'err' | 'info' = 'info') => {
    const id = Date.now() + Math.random()
    setToasts((t) => [...t, { id, text, kind }])
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), 5200)
  }, [])

  const authValue = useMemo(
    () => ({ authed, checking, login, logout }),
    [authed, checking, login, logout],
  )
  const toastValue = useMemo(() => ({ push }), [push])

  if (checking) {
    return (
      <div className="h-full grid place-items-center text-ink-400">
        <div className="flex flex-col items-center gap-3">
          <div className="h-8 w-8 rounded-full border-2 border-brand-500/30 border-t-brand-400 animate-spin" />
          <span className="text-sm">正在连接…</span>
        </div>
      </div>
    )
  }

  if (!authed) {
    return (
      <AuthCtx.Provider value={authValue}>
        <ToastCtx.Provider value={toastValue}>
          <LoginPage />
          <ToastHost items={toasts} />
        </ToastCtx.Provider>
      </AuthCtx.Provider>
    )
  }

  return (
    <AuthCtx.Provider value={authValue}>
      <ToastCtx.Provider value={toastValue}>
        <div className="relative h-full">
          {/* 侧栏 fixed 覆盖在内容左上，透明无分割：首页 / 发现页 hero 背景可以铺到侧栏下方 */}
          <div className="fixed inset-y-0 left-0 z-20 hidden w-[68px] md:flex">
            <Sidebar />
          </div>
          <main ref={mainRef} className="h-full min-w-0 overflow-y-auto pb-[calc(6.5rem+env(safe-area-inset-bottom))] md:pb-0 md:pl-[68px]">
            <Suspense fallback={null}>
            <Routes location={location} key={location.pathname}>
              <Route path="/" element={<Navigate to="/discover" replace />} />
              <Route path="/home" element={<Navigate to="/discover" replace />} />
              <Route path="/discover" element={<DiscoverPage />} />
              <Route path="/calendar" element={<CalendarPage />} />
              <Route path="/search" element={<LibraryPage />} />
              <Route path="/library" element={<Navigate to="/search" replace />} />
              <Route path="/meta/:bgm" element={<MetaPage />} />
              <Route path="/rss" element={<RssPage />} />
              <Route path="/tasks" element={<TasksPage />} />
              <Route path="/rules" element={<RulesPage />} />
              <Route path="/collection" element={<CollectionPage />} />
              <Route path="/transfers" element={<Navigate to="/tasks" replace />} />
              <Route path="/series/:id" element={<SeriesPage />} />
              <Route path="/status" element={<StatusPage />} />
              <Route path="/settings" element={<SettingsPage />} />
              <Route path="*" element={<Navigate to="/discover" replace />} />
            </Routes>
            </Suspense>
          </main>
          <MobileTabBar />
          <CookieBanner />
        </div>
        <ToastHost items={toasts} />
      </ToastCtx.Provider>
    </AuthCtx.Provider>
  )
}
