import { defineConfig } from 'vite'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
const source=readFileSync(fileURLToPath(new URL('../src/version.py',import.meta.url)),'utf8')
const version=source.match(/__version__\s*=\s*["']([^"']+)["']/)?.[1]
if(!version)throw new Error('Cannot read app version')
// Match the initial native window to the renderer before the first paint.
const theme = readFileSync(fileURLToPath(new URL('./src/theme.css', import.meta.url)), 'utf8')
const background = theme.match(/^\s*--background:\s*(#[a-f\d]{6});/im)?.[1]
if (!background) throw new Error('Cannot read --background from src/theme.css')
export default defineConfig({
  define: { __APP_VERSION__: JSON.stringify(version), __APP_BACKGROUND__: JSON.stringify(background) },
  build: { sourcemap: false, minify: false, rollupOptions: { external: ['electron'] } },
})
