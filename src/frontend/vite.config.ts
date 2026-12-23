import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// 前端开发服务器把 /api 请求代理到 Python 后端（端口 8000 被其他服务占用，故用 8001）
// 注意：用 '/api/'（带斜杠）避免误伤前端模块 /api.ts
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api/': {
        target: 'http://127.0.0.1:8001',
        changeOrigin: true,
      },
    },
  },
});
