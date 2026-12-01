import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
const target = process.env.AEROWEAVER_UI_BACKEND || 'http://127.0.0.1:5001'
const proxy = {
  '/api': { target, changeOrigin: true },
  '/socket.io': { target, ws: true, changeOrigin: true },
  '/reports': { target, changeOrigin: true },
}
export default defineConfig({
  plugins: [react()],
  server: { host: '127.0.0.1', port: 5002, strictPort: true, proxy },
  preview: { host: '127.0.0.1', port: 5002, strictPort: true, proxy },
})
