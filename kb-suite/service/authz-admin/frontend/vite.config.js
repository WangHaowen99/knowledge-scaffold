import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

export default defineConfig({
  base: './',
  plugins: [react()],
  server: {
    proxy: {
      '/api': 'http://127.0.0.1:5200',
      '/healthz': 'http://127.0.0.1:5200',
    },
  },
  build: {
    rollupOptions: {
      input: { personal: 'index.html', enterprise: 'enterprise.html' },
    },
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: false,
  },
});
