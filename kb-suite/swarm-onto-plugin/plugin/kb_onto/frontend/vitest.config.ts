// Unit tests of the bundled plugin; host modules ('@/…') resolve to the preview's stand-ins.
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vitest/config';

const here = path.dirname(fileURLToPath(import.meta.url));

export default defineConfig({
  resolve: { alias: { '@': path.join(here, 'dev', 'fakeHost') } },
  test: { include: ['tests/**/*.test.{ts,tsx}'], environment: 'node' },
});
