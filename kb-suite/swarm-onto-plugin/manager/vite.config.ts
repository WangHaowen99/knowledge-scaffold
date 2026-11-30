import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Swarm serves the page under /api/application-plugins/kb-onto/assets/, so asset
// URLs must be relative. The mock backend (?mock=1) is a separate chunk that only
// that mode loads.
export default defineConfig({
  base: './',
  plugins: [react()],
  build: { outDir: 'dist', emptyOutDir: true },
});
