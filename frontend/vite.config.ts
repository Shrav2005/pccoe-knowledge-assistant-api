import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

// In development the API runs separately; requests to /api are proxied to it.
const apiTarget = process.env.VITE_API_TARGET ?? 'http://127.0.0.1:8800';

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: { proxy: { '/api': { target: apiTarget, changeOrigin: false } } },
  build: { chunkSizeWarningLimit: 900 },
});
