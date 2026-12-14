import { AppLayout, AppLayoutContent, AppLayoutSidebar, AppSidebarProvider, AppSidebarTrigger } from '@/components/ui/app-layout'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { TextInput } from '@/components/ui/text-input'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useRouter, useLocation } from '@tanstack/react-router'
import { Component, createContext, lazy, Suspense, useContext, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { LuArrowLeft } from 'react-icons/lu'
import { api, clearCsrf, post } from './api.js'
import { useBrowseData } from './browse-data'
import { MainSidebar } from './navigation/main-sidebar'
import { MobileDock } from './navigation/mobile-dock'
import { EmptyState, Notice, Skeleton } from './ui.jsx'

const catalogue = (key: keyof typeof import('./catalogue')) => lazy(async () => {
  const module = await import('./catalogue')
  return { default: module[key] as React.ComponentType<any> }
})
const operations = (key: keyof typeof import('./operations.jsx')) => lazy(async () => {
  const module = await import('./operations.jsx')
  return { default: module[key] as React.ComponentType<any> }
})
const Home = lazy(() => import('./discover').then(module => ({ default: module.SeanimeHomeScreen })))
const Discover = lazy(() => import('./discover').then(module => ({ default: module.SeanimeDiscoverPage })))
const Search = catalogue('Search')
const Detail = lazy(() => import('./detail/detail-page').then(module => ({ default: module.DetailPage })))
const Person = catalogue('Person')
const Calendar = operations('Calendar')
const Following = operations('Following')
const AutoDownloader = lazy(() => import('./business/auto-downloader.jsx').then(module => ({ default: module.AutoDownloaderPage })))
const MyLists = lazy(() => import('./collection/collections').then(module => ({ default: module.MyLists })))
const Library = lazy(() => import('./library-view').then(module => ({ default: module.LibraryView })))
const Tasks = operations('Transfers')
const Settings = operations('Settings')
const Admin = operations('Admin')

type User = { id: number; username: string; is_admin: boolean }
type Session = { authenticated: boolean; user?: User | null }
type Go = (to: string, options?: { replace?: boolean }) => void
type Auth = { user: User | null; loading: boolean; error: string; accept: (session: Session) => void; refresh: () => void }

function BrowseRoute({ user, home }: { user: User | null; home?: boolean }) {
  const data = useBrowseData(home ? user?.id : undefined, undefined, { includeAdjacent: !home })
  return home ? <Home data={data} user={user} /> : <Discover data={data} />
}

const authKey = ['local-account']
const AuthContext = createContext<Auth | null>(null)
export function AuthProvider({ children }: { children: ReactNode }) {
  const client = useQueryClient()
  const session = useQuery({ queryKey: authKey, queryFn: ({ signal }) => api('/auth/me', { signal }) as Promise<Session> })
  function accept(next: Session) {
    client.removeQueries({ predicate: query => query.queryKey[0] !== authKey[0] && query.queryKey[0] !== 'catalogue' })
    if (!next.authenticated) clearCsrf()
    client.setQueryData(authKey, next)
  }
  return <AuthContext.Provider value={{
    user: session.data?.user || null,
    loading: session.isPending,
    error: session.error?.message || '',
    accept,
    refresh: () => { void session.refetch() },
  }}>{children}</AuthContext.Provider>
}
function useAuth() {
  const auth = useContext(AuthContext)
  if (!auth) throw new Error('Local session provider is missing')
  return auth
}

function SignIn({ go }: { go: Go }) {
  const { accept } = useAuth()
  const config = useQuery({ queryKey: ['auth-config'], queryFn: ({ signal }) => api('/auth/config', { signal }) })
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || !config.data) return
    const values = new FormData(event.currentTarget)
    const username = values.get('username')
    const password = values.get('password')
    setBusy(true)
    setError('')
    try {
      if (config.data.setup_required) {
        await post('/auth/setup', { username, password, setup_token: values.get('token') })
        await config.refetch()
      }
      const result = await post('/auth/login', { username, password })
      accept(result)
      const next = new URLSearchParams(location.search).get('next') || '/home'
      go(next.startsWith('/') && !next.startsWith('//') ? next : '/home', { replace: true })
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return <div className="min-h-dvh grid place-items-center p-4">
    <Card className="w-full max-w-md space-y-5 p-6">
      <h1 className="text-2xl font-bold">{config.data?.setup_required ? '创建管理员' : '登录'}</h1>
      {config.isPending ? <Skeleton count={3} /> : config.error ? <>
        <Notice error={config.error.message} /><Button onClick={() => config.refetch()}>重试</Button>
      </> : <form className="space-y-4" onSubmit={submit}>
        <TextInput label="用户名" autoComplete="username" name="username" minLength={3} maxLength={40} required />
        <TextInput label="密码" autoComplete={config.data?.setup_required ? 'new-password' : 'current-password'} type="password" name="password" minLength={config.data?.setup_required ? 12 : undefined} required />
        {config.data?.setup_required && <TextInput label="初始化口令" type="password" name="token" autoComplete="off" required />}
        {error && <Notice error={error} />}
        <Button type="submit" disabled={busy}>{busy ? '处理中…' : config.data?.setup_required ? '创建账号' : '登录'}</Button>
      </form>}
    </Card>
  </div>
}

function getWorkId(path: string) {
  try { return decodeURIComponent(path.split('/')[2] || '') } catch { return '' }
}

class RouteBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() { return { failed: true } }
  render() {
    return this.state.failed
      ? <EmptyState title="页面加载失败" icon="error"><Button onClick={() => window.location.reload()}>重试</Button></EmptyState>
      : this.props.children
  }
}

export function Application() {
  const location = useLocation()
  const router = useRouter()
  const auth = useAuth()
  const go: Go = (to, opts) => {
    if (to.startsWith('/') && !to.startsWith('//') && !to.includes('\\')) void router.navigate({ to, replace: opts?.replace })
  }
  const path = ({ '/': '/home', '/files': '/requests', '/transfers': '/requests', '/schedule': '/calendar' } as Record<string, string>)[location.pathname] || location.pathname
  const { user } = auth
  if (path === '/login' || path === '/setup') return <SignIn go={go} />
  const browse = path === '/home' || path === '/discover'
  const detailRoute = path.startsWith('/detail/') || path.startsWith('/library/')

  const guarded = ['/following', '/auto-downloader', '/collections', '/library', '/requests', '/settings', '/admin'].includes(path)
  let content: ReactNode
  if (guarded && auth.loading) content = <Skeleton />
  else if (guarded && auth.error) content = <><Notice error={auth.error} /><Button onClick={auth.refresh}>重试</Button></>
  else if (guarded && !user) content = <EmptyState title="请先登录"><Button onClick={() => go('/login?next=' + encodeURIComponent(path))}>登录</Button></EmptyState>
  else if (browse) content = <BrowseRoute user={user} home={path === '/home'} />
  else if (path === '/search') content = <Search go={go} query={new URLSearchParams(location.searchStr).get('q') || ''} searchParams={location.searchStr} />
  else if (path.startsWith('/detail/') || path.startsWith('/library/')) content = <Detail key={path} id={getWorkId(path)} go={go} user={user} />
  else if (path.startsWith('/person/')) content = <Person id={getWorkId(path)} go={go} />
  else if (path === '/calendar') content = <Calendar go={go} user={user} searchParams={location.searchStr} />
  else if (path === '/following') content = <Following go={go} user={user} />
  else if (path === '/auto-downloader') content = <AutoDownloader go={go} user={user} />
  else if (path === '/collections' && user) content = <MyLists user={user} />
  else if (path === '/library' && user) content = <Library user={user} go={go} />
  else if (path === '/requests') content = <Tasks go={go} user={user} />
  else if (path === '/settings') content = <Settings go={go} user={user} />
  else if (path === '/admin') content = user?.is_admin ? <Admin go={go} user={user} /> : <EmptyState title="需要管理员权限" icon="error" />
  else content = <EmptyState title="页面不存在"><Button onClick={() => go('/home')}>返回首页</Button></EmptyState>
  async function logout() {
    await post('/auth/logout')
    auth.accept({ authenticated: false })
    go('/home')
  }
  return <AppSidebarProvider><AppLayout withSidebar sidebarSize="slim">
    <AppLayoutSidebar><MainSidebar path={path} user={user} onNavigate={go} onLogout={logout} /></AppLayoutSidebar>
    <AppLayout className="relative min-w-0 min-h-dvh">
      <div className={'w-full h-[calc(5rem+env(safe-area-inset-top))] pt-[env(safe-area-inset-top)] flex items-center lg:hidden ' + (browse ? 'absolute top-0 left-0 z-20 pointer-events-none' : 'relative')} data-top-navbar>
        <div className="relative z-10 px-4 w-full flex flex-row md:items-center" data-top-navbar-content-container>
          {detailRoute && <button type="button" aria-label="返回上一页" className="grid min-h-11 min-w-11 place-items-center rounded-[--radius] text-[--foreground] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[--ring]"
            onClick={() => router.history.canGoBack() ? router.history.back() : go('/home', { replace: true })}>
            <LuArrowLeft aria-hidden="true" className="size-6" />
          </button>}
          <AppSidebarTrigger className="pointer-events-auto min-h-11 min-w-11" />
        </div>
      </div>
      <AppLayoutContent key={path} id="app-content" data-mobile-route-content className={'w-full min-w-0 ' + (detailRoute ? '' : 'pb-[calc(5.75rem+env(safe-area-inset-bottom))] lg:pb-0')}>
        <RouteBoundary key={path}><Suspense fallback={<Skeleton poster />}>{content}</Suspense></RouteBoundary>
      </AppLayoutContent>
      {!detailRoute && <MobileDock path={path} search={location.searchStr} />}
    </AppLayout>
  </AppLayout></AppSidebarProvider>
}
