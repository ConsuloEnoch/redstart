import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import tailwindcss from '@tailwindcss/vite'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { readerNotices } from './readerNotices.ts'
import { designGuard } from './designGuard.ts'
import { rendererChunks } from './rendererChunks.ts'
const source=readFileSync(fileURLToPath(new URL('../src/version.py',import.meta.url)),'utf8')
const version=source.match(/__version__\s*=\s*["']([^"']+)["']/)?.[1]
if(!version)throw new Error('Cannot read app version')
export default defineConfig({
  base: './',
  define: { __APP_VERSION__: JSON.stringify(version) },
  plugins: [designGuard(), vue(), tailwindcss(), readerNotices()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
      // The Markdown worker needs the decoder that reads the entity table.
      'decode-named-character-reference': fileURLToPath(import.meta.resolve('decode-named-character-reference')),
    },
  },
  build: {
    rolldownOptions: { input: ['index.html', 'help.html'], output: { codeSplitting: rendererChunks } },
  },
  server: { host: '127.0.0.1', strictPort: true, fs: { allow: [fileURLToPath(new URL('..', import.meta.url))] } },
})
