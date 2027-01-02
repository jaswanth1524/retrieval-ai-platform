import { readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { availableParallelism } from 'node:os';
import { join, resolve } from 'node:path';
import { brotliCompressSync, constants, gzipSync } from 'node:zlib';
import react from '@vitejs/plugin-react';
import type { Plugin } from 'vite';
import { configDefaults, defineConfig } from 'vitest/config';

// Text assets get .br and .gz copies next to them, which api/static_files.py serves to
// browsers that accept them; the API compresses nothing at request time. Fonts and
// images are already compressed; index.html is tiny and must keep its ETag revalidation.
const PRECOMPRESS = /\.(js|css|svg|json)$/;
const PRECOMPRESS_MIN_BYTES = 1024;

function precompress(): Plugin {
  let assetsDir = '';
  return {
    name: 'docrag-precompress',
    apply: 'build',
    configResolved(config) {
      assetsDir = resolve(config.root, config.build.outDir, config.build.assetsDir);
    },
    closeBundle() {
      for (const name of readdirSync(assetsDir)) {
        if (!PRECOMPRESS.test(name)) continue;
        const path = join(assetsDir, name);
        const content = readFileSync(path);
        if (content.length < PRECOMPRESS_MIN_BYTES) continue;
        writeFileSync(
          `${path}.br`,
          brotliCompressSync(content, {
            params: { [constants.BROTLI_PARAM_QUALITY]: constants.BROTLI_MAX_QUALITY },
          }),
        );
        writeFileSync(`${path}.gz`, gzipSync(content, { level: 9 }));
      }
    },
  };
}

// The body font (Manrope, latin) is requested with the page, not once the stylesheet
// has been read: text otherwise drew in the fallback font and reflowed when it came.
// Build only: the file name carries a content hash, known once the bundle is written.
const PRELOAD_FONTS = /^manrope-latin-(?!ext-)[\w-]+\.woff2$/;

function preloadFonts(): Plugin {
  return {
    name: 'docrag-preload-fonts',
    apply: 'build',
    transformIndexHtml: {
      order: 'post',
      handler(_html, context) {
        const fonts = Object.keys(context.bundle ?? {}).filter((file) =>
          PRELOAD_FONTS.test(file.split('/').pop() ?? ''),
        );
        return fonts.map((file) => ({
          tag: 'link',
          attrs: { rel: 'preload', href: `/${file}`, as: 'font', type: 'font/woff2', crossorigin: '' },
          injectTo: 'head' as const,
        }));
      },
    },
  };
}

// The UI's Content-Security-Policy, as api/security_headers.py sends it. `vite preview`
// sends it too, so the e2e suite (whose fixture fails on any console error) runs the
// build under the real policy; tests/routes_http/test_http_security_headers.py keeps the two equal.
const CONTENT_SECURITY_POLICY =
  "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; " +
  "font-src 'self'; connect-src 'self'; frame-src blob:; object-src 'none'; " +
  "frame-ancestors 'self'; base-uri 'self'; form-action 'self'";

// Test files that need the real window: in a VM context a stream, an abort signal or
// `document` from outside it fails an `instanceof` or a redefinition. A new test that fails
// only in the suite with such an error belongs here.
const OWN_WINDOW_TESTS = [
  'tests/App.test.tsx',
  'tests/api/answerStream.test.ts',
  'tests/api/client.test.ts',
  'tests/components/ChatMessage.test.tsx',
  'tests/components/RootErrorBoundary.test.tsx',
  'tests/utils/folderFiles.test.ts',
];
// Playwright specs (npm run e2e) — a different runner.
const NOT_UNIT_TESTS = [...configDefaults.exclude, 'e2e/**'];

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), precompress(), preloadFonts()],
  build: {
    rollupOptions: {
      output: {
        // React changes far less often than app code; its own chunk keeps a returning
        // browser's cached copy valid across app-only deploys. Everything else is left
        // to Rollup, which puts the markdown renderer's packages in the lazy Markdown
        // chunk (only that chunk imports them) — a catch-all "vendor" chunk would be
        // loaded up front the moment any eagerly imported package landed in it.
        manualChunks(id) {
          if (/[\\/]node_modules[\\/](react|react-dom|scheduler)[\\/]/.test(id)) return 'react';
          return undefined;
        },
      },
    },
  },
  preview: {
    headers: { 'Content-Security-Policy': CONTENT_SECURITY_POLICY },
  },
  server: {
    port: 5173,
    proxy: {
      '/health': 'http://localhost:8000',
      '/config': 'http://localhost:8000',
      '/documents': 'http://localhost:8000',
      '/questions': 'http://localhost:8000',
      '/v1': 'http://localhost:8000',
      '/traces': 'http://localhost:8000',
      '/feedback': 'http://localhost:8000',
      // Without these the dev server answered with index.html: "Download a backup"
      // saved the app's HTML as the zip.
      '/export': 'http://localhost:8000',
      '/metrics': 'http://localhost:8000',
      '/access': 'http://localhost:8000',
      '/import': 'http://localhost:8000',
      '/search': 'http://localhost:8000',
      '/workspaces': 'http://localhost:8000',
      '/shares': 'http://localhost:8000',
      '/schedules': 'http://localhost:8000',
      '/chats': 'http://localhost:8000',
      '/admin': 'http://localhost:8000',
      '/backups': 'http://localhost:8000',
      '/watch': 'http://localhost:8000',
      '/query-log': 'http://localhost:8000',
      '/answer-cache': 'http://localhost:8000',
      '/extractions': 'http://localhost:8000',
      '/registers': 'http://localhost:8000',
    },
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./tests/setup.ts'],
    globals: true,
    exclude: NOT_UNIT_TESTS,
    // One worker per core took no less time and 1 GB more memory.
    maxWorkers: Math.min(6, availableParallelism()),
    // jsdom was loaded again for each of some 150 files, which took more CPU than the
    // tests: a VM context per file keeps them apart and loads it once per worker.
    projects: [
      {
        extends: true,
        test: {
          name: 'vm',
          pool: 'vmThreads',
          vmMemoryLimit: '512MB',
          exclude: [...NOT_UNIT_TESTS, ...OWN_WINDOW_TESTS],
        },
      },
      {
        extends: true,
        test: { name: 'own-window', pool: 'threads', include: OWN_WINDOW_TESTS },
      },
    ],
    // `npm run test:coverage` (CI and `make check`). The floors sit a little under what
    // the suite measured when they were set, so a change that drops tests is noticed.
    // Re-set for vitest 5's AST-based v8 counting (pass 41, owner-approved): the same
    // suite measured 83.5 / 76.2 / 77.5 / 85.9, where vitest 3 counted 88.1 / 85.3 /
    // 77.5 / 88.1 (and floors 86 / 84 / 75 / 86).
    coverage: {
      provider: 'v8',
      include: ['src/**/*.{ts,tsx}'],
      exclude: ['src/**/*.d.ts', 'src/main.tsx'],
      reporter: ['text-summary'],
      thresholds: { statements: 83, branches: 75, functions: 76, lines: 85 },
    },
  },
});
