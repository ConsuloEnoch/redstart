import { createReadStream, promises as fs } from 'node:fs'
import { Readable } from 'node:stream'
import { randomUUID } from 'node:crypto'

export interface SourceGrant {
  path: string; generation: string; format: string; size: number; mtimeMs: number; digest: string
}

/** One capability per immutable file identity, shared by tabs in this generation. */
export class SourceGrantCache {
  private grants = new Map<string, SourceGrant>()
  private identities = new Map<string, string>()
  constructor(private readonly limit = 8192) {}
  private identity(grant: SourceGrant) {
    return JSON.stringify([grant.generation, grant.path, grant.format, grant.size, grant.mtimeMs, grant.digest])
  }
  authorize(grant: SourceGrant): string {
    const key = this.identity(grant), existing = this.identities.get(key)
    if (existing && this.grants.has(existing)) {
      const current = this.grants.get(existing)!
      this.grants.delete(existing); this.grants.set(existing, current)
      return existing
    }
    const token = randomUUID()
    this.grants.set(token, { ...grant }); this.identities.set(key, token)
    while (this.grants.size > this.limit) {
      const oldest = this.grants.keys().next().value!
      this.identities.delete(this.identity(this.grants.get(oldest)!)); this.grants.delete(oldest)
    }
    return token
  }
  get(token: string) { return this.grants.get(token) }
  clear() { this.grants.clear(); this.identities.clear() }
}

/** Serve an already-authorized immutable original without buffering it in IPC. */
export async function sourceResponse(file: string, format: string, request: Request,
  identity?: { size: number; mtimeMs: number; digest: string }, track?: (stream: ReturnType<typeof createReadStream>) => boolean): Promise<Response> {
  const types: Record<string, string> = {
    '.pdf': 'application/pdf', '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
    '.txt': 'text/plain; charset=utf-8', '.md': 'text/plain; charset=utf-8',
  }
  if (!types[format]) return new Response('此格式暂无内置预览。', { status: 415 })
  const stat = await fs.stat(file), size = stat.size
  if (identity && (size !== identity.size || stat.mtimeMs !== identity.mtimeMs)) return new Response('原件已改变，请重新选择并核对。', { status: 409 })
  const headers = new Headers({ 'Content-Type': types[format], 'Accept-Ranges': 'bytes',
    'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'private, no-cache',
    'Content-Security-Policy': "default-src 'none'; frame-ancestors app://renderer" })
  const etag = identity?.digest ? `"${identity.digest}"` : undefined
  if (etag) headers.set('ETag', etag)
  let start = 0, end = size - 1, status = 200
  const ifRange = request.headers.get('If-Range')
  const range = ifRange && ifRange !== etag ? null : request.headers.get('Range')
  if (range) {
    const match = /^bytes=(\d*)-(\d*)$/.exec(range)
    if (match && (match[1] || match[2])) {
      if (!match[1]) start = Math.max(0, size - Number(match[2]))
      else { start = Number(match[1]); if (match[2]) end = Math.min(end, Number(match[2])) }
    } else start = -1
    if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 0 || start >= size || end < start) {
      headers.set('Content-Range', `bytes */${size}`)
      return new Response(null, { status: 416, headers })
    }
    status = 206
    headers.set('Content-Range', `bytes ${start}-${end}/${size}`)
  }
  headers.set('Content-Length', String(Math.max(0, end - start + 1)))
  if (request.method === 'HEAD' || size === 0) return new Response(null, { status, headers })
  const stream = createReadStream(file, { start, end })
  if(track && !track(stream)){
    stream.destroy()
    return new Response('Expired',{status:410})
  }
  request.signal.addEventListener('abort', abort, { once: true })
  stream.once('close', () => request.signal.removeEventListener('abort', abort))
  function abort() { stream.destroy() }
  return new Response(Readable.toWeb(stream) as ReadableStream, { status, headers })
}
