import { readdirSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';

// pdf.js needs its character maps and standard fonts to draw text in fonts a PDF does not embed
// (common for CJK); they ship with pdfjs-dist and go next to the page as pdfjs/cmaps and pdfjs/standard_fonts.
function pdfjsData(): Plugin {
  return {
    name: 'pdfjs-data',
    generateBundle() {
      for (const dir of ['cmaps', 'standard_fonts']) {
        const from = resolve(__dirname, 'node_modules/pdfjs-dist', dir);
        for (const name of readdirSync(from)) {
          this.emitFile({ type: 'asset', fileName: `pdfjs/${dir}/${name}`, source: readFileSync(resolve(from, name)) });
        }
      }
    },
  };
}

export default defineConfig({
  base: './',
  plugins: [react(), pdfjsData()],
  build: {
    outDir: '../plugin/kb-manager/frontend/dist',
    emptyOutDir: true,
    chunkSizeWarningLimit: 900,
  },
});
