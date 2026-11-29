import { AppLayout, AppLayoutContent, AppLayoutHeader, AppLayoutSidebar, AppSidebar, AppSidebarProvider, AppSidebarTrigger, useAppSidebarContext } from '@/components/ui/app-layout'
import { VerticalMenu } from '@/components/ui/vertical-menu'
import { Button, IconButton } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { PageHeader } from '@/components/ui/page-header'
import { TextInput } from '@/components/ui/text-input'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useRouter, useLocation } from '@tanstack/react-router'
import { useTheme } from 'next-themes'
import { Component, createContext, lazy, Suspense, useContext, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { AiFillHome } from 'react-icons/ai'
import { BiCalendar, BiChevronLeft, BiChevronRight, BiCompass, BiLibrary, BiListUl, BiLogOut, BiMoviePlay, BiSearch, BiUserCircle } from 'react-icons/bi'
import { FaCloudDownloadAlt, FaCog } from 'react-icons/fa'
import { api, clearCsrf, post } from './api.js'
import { EmptyState, Modal, Notice, Skeleton } from './ui.jsx'

const catalogue = (key: keyof typeof import('./catalogue')) => lazy(async () => {
  const module = await import('./catalogue')
  return { default: module[key] as React.ComponentType<any> }
})
const operations = (key: keyof typeof import('./operations.jsx')) => lazy(async () => {
  const module = await import('./operations.jsx')
  return { default: module[key] as React.ComponentType<any> }
})
const Home = catalogue('HomeScreen')
const Discover = catalogue('Discover')
const Search = catalogue('Search')
const Detail = catalogue('Detail')
const Person = catalogue('Person')
const Calendar = operations('Calendar')
const Library = lazy(() => import('./library-view').then(module => ({ default: module.LibraryView })))
const Following = operations('Following')
const Tasks = operations('Transfers')
const Settings = operations('Settings')
const Admin = operations('Admin')

type User = { id: number; username: string; is_admin: boolean }
type Session = { authenticated: boolean; user?: User | null }
type Go = (to: string, options?: { replace?: boolean }) => void
type Auth = { user: User | null; loading: boolean; error: string; accept: (session: Session) => void; refresh: () => void }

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

const nav = [
  ['/home', '首页', AiFillHome, false], ['/discover', '发现', BiCompass, false],
  ['/calendar', '日历', BiCalendar, false], ['/library', '媒体库', BiLibrary, true],
  ['/following', '追番', BiListUl, true], ['/requests', '任务', FaCloudDownloadAlt, true],
  ['/settings', '设置', FaCog, true],
] as const

function MainSidebar({ path, go }: { path: string; go: Go }) {
  const { user } = useAuth()
  const ctx = useAppSidebarContext()
  const [expanded, setExpanded] = useState(false)
  const collapsed = !ctx.isBelowBreakpoint && !expanded
  const items = nav.filter(([, , , guarded]) => !guarded || user).map(([href, name, iconType]) => ({
    name, iconType, href, isCurrent: path === href || (href === '/home' && path === '/'), isSidebar: true,
  }))
  return <AppSidebar
    aria-label="侧边栏"
    mobileDrawerProps={{ title: '导航' }}
    className={'group/main-sidebar h-full flex flex-col justify-between w-full overflow-x-hidden overflow-y-auto transition-[width] duration-300 ' +
      (expanded && !ctx.isBelowBreakpoint ? 'w-[260px] bg-[--background] rounded-tr-xl rounded-br-xl border-r border-[--border]' : '')}
    onMouseEnter={() => { if (!ctx.isBelowBreakpoint) setExpanded(true) }}
    onMouseLeave={() => setExpanded(false)}
  >
    <div className="space-y-3 py-4">
      <div className={'flex items-center gap-2 h-10 px-4 ' + (collapsed ? 'justify-center' : '')}>
        <button className="font-bold text-[--foreground]" onClick={() => go('/home')} aria-label="Anime115 首页">
          {collapsed ? <BiMoviePlay className="text-xl" aria-hidden="true" /> : 'Anime115'}
        </button>
      </div>
      <VerticalMenu aria-label="主导航" items={items} collapsed={collapsed} isSidebar
        className="px-2"
        onAnyItemClick={() => { if (ctx.open) ctx.setOpen(false) }} />
    </div>
    <div className="flex w-full gap-2 flex-col px-4 shrink-0 pb-2">
      <IconButton icon={collapsed ? <BiChevronRight /> : <BiChevronLeft />} intent="gray-basic"
        aria-label={collapsed ? '展开侧边栏' : '折叠侧边栏'} onClick={() => setExpanded(!expanded)} />
    </div>
  </AppSidebar>
}

function Toolbar({ go }: { go: Go }) {
  const { user, accept } = useAuth()
  const { theme, setTheme } = useTheme()
  const [account, setAccount] = useState(false)
  const [error, setError] = useState('')

  function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const q = String(new FormData(event.currentTarget).get('q') || '').trim()
    go(q ? '/search?q=' + encodeURIComponent(q) : '/search')
  }

  async function logout() {
    try {
      await post('/auth/logout')
      accept({ authenticated: false })
      setAccount(false)
      go('/home')
    } catch (e) {
      setError((e as Error).message)
    }
  }
  return <AppLayoutHeader className="flex min-h-14 gap-3 items-center justify-between px-4 lg:px-8">
    <AppSidebarTrigger className="lg:hidden" />
    <form role="search" className="flex gap-2 items-center min-w-0 w-full max-w-sm" onSubmit={search}>
      <TextInput name="q" type="search" size="sm" aria-label="全站搜索" placeholder="搜索动漫" leftIcon={<BiSearch aria-hidden="true" />} />
    </form>
    <div className="flex gap-2 items-center">
      {user ? <IconButton aria-label="主题与账号" icon={<BiUserCircle />} intent="gray-basic" onClick={() => setAccount(true)} />
        : <><Button size="sm" intent="gray-basic" onClick={() => setAccount(true)}>外观</Button><Button size="sm" onClick={() => go('/login')}>登录</Button></>}
    </div>
    {account && <Modal title={user?.username || '外观'} close={() => setAccount(false)}>
      <div role="group" aria-label="主题" className="flex flex-wrap gap-2">
        {([['system', '跟随系统'], ['light', '浅色'], ['dark', '深色']] as const).map(([name, label]) =>
          <Button key={name} intent={theme === name ? 'primary' : 'gray-subtle'} onClick={() => setTheme(name)} aria-pressed={theme === name}>{label}</Button>)}
      </div>
      {error && <Notice error={error} />}
      {user && <div className="flex gap-2">
        <Button intent="gray-subtle" onClick={() => { setAccount(false); go('/settings') }}>设置</Button>
        <Button intent="gray-subtle" leftIcon={<BiLogOut />} onClick={logout}>退出</Button>
      </div>}
    </Modal>}
  </AppLayoutHeader>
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
  const path = ({ '/': '/home', '/files': '/library', '/transfers': '/requests', '/schedule': '/calendar' } as Record<string, string>)[location.pathname] || location.pathname
  const { user } = auth
  if (path === '/login' || path === '/setup') return <SignIn go={go} />

  const guarded = ['/following', '/library', '/requests', '/settings', '/admin'].includes(path)
  let content: ReactNode
  if (guarded && auth.loading) content = <Skeleton />
  else if (guarded && auth.error) content = <><Notice error={auth.error} /><Button onClick={auth.refresh}>重试</Button></>
  else if (guarded && !user) content = <EmptyState title="请先登录"><Button onClick={() => go('/login?next=' + encodeURIComponent(path))}>登录</Button></EmptyState>
  else if (path === '/home') content = <Home go={go} user={user} />
  else if (path === '/discover') content = <Discover go={go} />
  else if (path === '/search') content = <Search go={go} query={new URLSearchParams(location.searchStr).get('q') || ''} />
  else if (path.startsWith('/detail/') || path.startsWith('/library/')) content = <Detail id={getWorkId(path)} go={go} />
  else if (path.startsWith('/person/')) content = <Person id={getWorkId(path)} go={go} />
  else if (path === '/calendar') content = <Calendar go={go} user={user} />
  else if (path === '/library' && user) content = <Library go={go} user={user} />
  else if (path === '/following') content = <Following go={go} user={user} />
  else if (path === '/requests') content = <Tasks go={go} user={user} />
  else if (path === '/settings') content = <Settings go={go} user={user} />
  else if (path === '/admin') content = user?.is_admin ? <Admin go={go} user={user} /> : <EmptyState title="需要管理员权限" icon="error" />
  else content = <EmptyState title="页面不存在"><Button onClick={() => go('/home')}>返回首页</Button></EmptyState>
  return <AppSidebarProvider><AppLayout withSidebar sidebarSize="slim">
    <AppLayoutSidebar><MainSidebar path={path} go={go} /></AppLayoutSidebar>
    <AppLayout className="min-w-0 min-h-dvh">
      <Toolbar go={go} />
      <AppLayoutContent id="app-content" className="w-full min-w-0 px-4 py-3 lg:px-8">
        <RouteBoundary key={path}><Suspense fallback={<Skeleton poster />}>{content}</Suspense></RouteBoundary>
      </AppLayoutContent>
    </AppLayout>
  </AppLayout></AppSidebarProvider>
}
