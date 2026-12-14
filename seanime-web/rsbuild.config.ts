// Adapted for Anime115 on 2026-11-30 from Seanime v3.10.5 (GPL-3.0).
import { defineConfig } from '@rsbuild/core'
import { pluginReact } from '@rsbuild/plugin-react'
import path from 'node:path'

export default defineConfig({
  plugins: [pluginReact()],
  source: { entry: { index: './src/main.tsx' } },
  resolve: { alias: { '@': path.resolve(__dirname, 'src') } },
  output: {
    assetPrefix: '/static/seanime/',
    distPath: { root: 'dist' },
    sourceMap: false,
    dataUriLimit: { font: 0 },
    legalComments: 'inline',
  },
  html: { template: './index.html', title: 'Anime115' },
  server: { host: '127.0.0.1', port: 18974 },
})
