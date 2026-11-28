import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 开发期：前端 5173，后端 8000，/api 自动转发到后端，避免跨域麻烦。
// 演示期：npm run build 后由 FastAPI 在 8000 端口托管 dist。
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    host: '127.0.0.1',
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: false,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
  },
})
