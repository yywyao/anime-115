import '@fontsource-variable/inter'
import '@fontsource-variable/noto-sans-sc'
import './app/globals.css'
import './anime115/compatibility.css'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createRootRoute, createRoute, createRouter, Outlet, RouterProvider } from '@tanstack/react-router'
import { ThemeProvider } from 'next-themes'
import { createRoot } from 'react-dom/client'
import { Application, AuthProvider } from './anime115/application'

const queryClient = new QueryClient({ defaultOptions: { queries: {
  retry: (count, error) => count < 1 && ![401, 403, 404].includes((error as { status?: number }).status || 0),
  staleTime: 30000,
} } })

const rootRoute = createRootRoute({
  component: () => <Outlet />,
  notFoundComponent: Application,
})

const paths = [
  '/', '/home', '/discover', '/search', '/detail/$id', '/library/$id', '/person/$id',
  '/calendar', '/schedule', '/library', '/files', '/following', '/collections', '/requests', '/transfers',
  '/settings', '/admin', '/login', '/setup',
]
const routeTree = rootRoute.addChildren(paths.map(path => createRoute({
  getParentRoute: () => rootRoute, path, component: Application,
})))

if (location.hash.startsWith('#/')) {
  const route = location.hash.slice(1)
  if (!route.startsWith('//') && !route.includes('\\')) history.replaceState(null, '', route)
}

const router = createRouter({ routeTree, scrollRestoration: true })
const root = document.getElementById('root')
if (root) createRoot(root).render(<ThemeProvider attribute="class" defaultTheme="dark" enableSystem storageKey="anime115.theme" scriptProps={{ type: 'application/json' }}>
  <QueryClientProvider client={queryClient}>
    <AuthProvider><RouterProvider router={router} /></AuthProvider>
  </QueryClientProvider>
</ThemeProvider>)
