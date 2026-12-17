import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 部署在根路径 `/`，产物使用相对 base，可放在任意子路径；路由为 HashRouter，无需服务端 rewrite。
// 开发代理默认转发本机后端，可通过环境变量 VITE_API_PROXY_TARGET 覆盖。
export default defineConfig({
  base: './',
  plugins: [react()],
  server: {
    port: 5188,
    proxy: {
      '/api': {
        target: process.env.VITE_API_PROXY_TARGET || 'http://127.0.0.1:7897',
        changeOrigin: true,
        secure: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    chunkSizeWarningLimit: 1200,
  },
})
