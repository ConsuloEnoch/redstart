import { defineConfig } from 'vitest/config'
import vue from '@vitejs/plugin-vue'
import tailwindcss from '@tailwindcss/vite'
import { readFileSync } from 'node:fs'
import { availableParallelism } from 'node:os'
import { fileURLToPath } from 'node:url'
import { readerNotices } from './readerNotices.ts'
import { designGuard } from './designGuard.ts'
import { rendererChunks } from './rendererChunks.ts'

const versionSource = readFileSync(fileURLToPath(new URL('../src/version.py', import.meta.url)), 'utf8')
const appVersion = versionSource.match(/__version__\s*=\s*["']([^"']+)["']/)?.[1]
if (!appVersion) throw new Error('Cannot read app version from src/version.py')

export default defineConfig({
  base: './',
  define: { __APP_VERSION__: JSON.stringify(appVersion) },
  plugins: [designGuard(), vue(), tailwindcss(), readerNotices()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
      // Vite's browser export uses document.createElement, which workers lack.
      'decode-named-character-reference': fileURLToPath(import.meta.resolve('decode-named-character-reference')),
    },
  },
  build: {
    rolldownOptions: { input: ['index.html', 'help.html'], output: { codeSplitting: rendererChunks } },
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: false,
    reportCompressedSize: false,
  },
  server: {
    host: '127.0.0.1',
    strictPort: true,
    fs: { allow: [fileURLToPath(new URL('..', import.meta.url))] },
  },
  test: {
    environment: 'jsdom',
    // Keep large jsdom workbenches from exhausting memory alongside Edge
    // and the desktop build. Leave test isolation and timeouts unchanged.
    maxWorkers: Math.max(1, Math.min(3, availableParallelism() - 1)),
    globals: true,
    setupFiles: ['./src/test-setup.ts'],
    include: ['src/**/*.test.ts'],
  },
})
