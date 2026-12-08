// Standalone preview of the bundled plugin on a stand-in Swarm page with stand-in services.
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

const here = path.dirname(fileURLToPath(import.meta.url));

export default defineConfig({
  root: here,
  plugins: [react()],
  resolve: { alias: { '@': path.join(here, 'fakeHost') } },
  server: { port: 5381, strictPort: true, fs: { allow: [path.resolve(here, '..')] } },
});
