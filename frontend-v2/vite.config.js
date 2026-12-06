import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
const proxy = {
  '/api': { target: 'http://127.0.0.1:5001', changeOrigin: true },
  '/socket.io': { target: 'http://127.0.0.1:5001', ws: true, changeOrigin: true },
  '/reports': { target: 'http://127.0.0.1:5001', changeOrigin: true },
}
export default defineConfig({
  plugins: [react()],
  server: { host: '127.0.0.1', port: 5002, strictPort: true, proxy },
  preview: { host: '127.0.0.1', port: 5002, strictPort: true, proxy },
})
