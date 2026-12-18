import { fileURLToPath, URL } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// MMCove 聊天端：开发期代理后端(MMCOVE_DEV_BACKEND,默认 :8809);生产构建产物直出后端 static/chat(base '/')
const backend = process.env.MMCOVE_DEV_BACKEND || 'http://localhost:8809'
export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
  },
  server: {
    port: 4008,
    host: true,
    proxy: {
      '/api': { target: backend, changeOrigin: true },
      '/v1': { target: backend, changeOrigin: true },
      '/flux-images': { target: backend, changeOrigin: true },
    },
  },
  build: {
    outDir: '../../mmcove-app/src/main/resources/static/chat',
    emptyOutDir: true,
  },
})
