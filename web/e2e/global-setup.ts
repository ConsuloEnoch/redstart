import { createServer } from 'node:http'
import { readFile } from 'node:fs/promises'
import { extname, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'

const dist = fileURLToPath(new URL('../dist/', import.meta.url))
const mime: Record<string, string> = {
  '.css': 'text/css; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.wasm': 'application/wasm',
  '.ttf': 'font/ttf',
}

export default async function globalSetup() {
  const server = createServer(async (request, response) => {
    try {
      const pathname = decodeURIComponent(new URL(request.url ?? '/', 'http://127.0.0.1').pathname)
      const target = resolve(dist, pathname === '/' ? 'index.html' : pathname.slice(1))
      if (target !== resolve(dist, 'index.html') && !target.startsWith(`${resolve(dist)}${sep}`)) {
        response.writeHead(403).end(); return
      }
      const body = await readFile(target)
      response.writeHead(200, { 'Content-Type': mime[extname(target)] ?? 'application/octet-stream' }).end(body)
    } catch {
      response.writeHead(404).end()
    }
  })
  await new Promise<void>((resolveReady, reject) => {
    server.once('error', reject)
    server.listen(4174, '127.0.0.1', resolveReady)
  })
  return async () => new Promise<void>((resolveClosed, reject) => {
    server.close((error) => error ? reject(error) : resolveClosed())
  })
}
