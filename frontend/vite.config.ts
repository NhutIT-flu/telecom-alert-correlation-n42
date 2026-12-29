import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'

function readCookie(header: string | undefined, name: string): string | undefined {
  if (!header) return undefined
  for (const part of header.split(';')) {
    const [key, ...rest] = part.trim().split('=')
    if (key === name) return decodeURIComponent(rest.join('='))
  }
  return undefined
}

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const target = env.VITE_DEV_PROXY_TARGET || 'http://127.0.0.1:8000'
  const labOrigin = env.VITE_DEV_PROXY_ORIGIN || 'http://127.0.0.1:18081'

  return {
    plugins: [react()],
    server: {
      host: '127.0.0.1',
      proxy: {
        '/api': {
          target,
          changeOrigin: true,
          configure: (proxy) => {
            proxy.on('proxyReq', (proxyReq, req) => {
              const method = (req.method || 'GET').toUpperCase()
              if (method === 'GET' || method === 'HEAD' || method === 'OPTIONS') return
              proxyReq.setHeader('origin', labOrigin)
              const csrf = readCookie(req.headers.cookie, 'n42_csrf')
              if (!csrf) return
              if (!proxyReq.getHeader('x-csrf-token')) {
                proxyReq.setHeader('x-csrf-token', csrf)
              }
            })
          },
        },
      },
    },
  }
})
