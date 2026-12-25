import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// 前端开发服务器把 /api 请求代理到 Python 后端（8000 被其他程序占用，统一用 8002）
// 注意：用 '/api/'（带斜杠）避免误伤前端模块 /api.ts
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api/': {
        target: 'http://127.0.0.1:8002',
        changeOrigin: true,
      },
    },
  },
});
