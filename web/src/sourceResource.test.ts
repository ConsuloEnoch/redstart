// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { mkdtemp, rm, stat, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { SourceGrantCache, sourceResponse } from '../electron/source-resource'

let folder: string, file: string
beforeEach(async () => { folder = await mkdtemp(path.join(tmpdir(), 'reader-resource-')); file = path.join(folder, 'original.pdf'); await writeFile(file, '0123456789') })
afterEach(async () => {
  const resolved = path.resolve(folder)
  if (!resolved.startsWith(path.resolve(tmpdir(), 'reader-resource-'))) throw new Error('Unexpected temporary resource directory')
  await rm(resolved, { recursive: true, force: true })
})
describe('authorized original streaming', () => {
  it('reuses an immutable original URL across tabs but never across changed identities', () => {
    const grants = new SourceGrantCache(2)
    const original = { path: file, generation: 'generation-1', format: '.pdf', size: 10, mtimeMs: 1, digest: 'original' }
    const token = grants.authorize(original)
    expect(grants.authorize({ ...original })).toBe(token)
    const changed = grants.authorize({ ...original, mtimeMs: 2, digest: 'changed' })
    expect(changed).not.toBe(token)
    expect(grants.authorize({ ...original, generation: 'generation-2' })).not.toBe(token)
    expect(grants.get(token)).toBeUndefined()
    grants.clear()
    expect(grants.get(changed)).toBeUndefined()
    expect(grants.authorize(original)).not.toBe(token)
  })
  it('serves bounded and suffix byte ranges without sending the whole file', async () => {
    const result = await sourceResponse(file, '.pdf', new Request('app://renderer/source', { headers: { Range: 'bytes=2-5' } }))
    expect(result.status).toBe(206); expect(result.headers.get('Content-Range')).toBe('bytes 2-5/10'); expect(await result.text()).toBe('2345')
    const suffix = await sourceResponse(file, '.pdf', new Request('app://renderer/source', { headers: { Range: 'bytes=-3' } }))
    expect(await suffix.text()).toBe('789')
  })
  it('rejects invalid, multi-part and out-of-bounds ranges', async () => {
    for (const Range of ['bytes=20-', 'bytes=1-2,4-5', 'bytes=-0', 'bytes=8-3', 'garbage']) {
      const result = await sourceResponse(file, '.pdf', new Request('app://renderer/source', { headers: { Range } }))
      expect(result.status).toBe(416); expect(result.headers.get('Content-Range')).toBe('bytes */10')
    }
  })
  it('supports metadata-only HEAD and rejects executable formats', async () => {
    const head = await sourceResponse(file, '.pdf', new Request('app://renderer/source', { method: 'HEAD' }))
    expect(head.headers.get('Content-Length')).toBe('10'); expect(await head.text()).toBe('')
    expect((await sourceResponse(file, '.exe', new Request('app://renderer/source'))).status).toBe(415)
  })

  it('does not splice ranges after the authorized original has changed', async () => {
    const original = await stat(file), identity = { size: original.size, mtimeMs: original.mtimeMs, digest: 'synthetic-hash' }
    const result = await sourceResponse(file, '.pdf', new Request('app://renderer/source', { headers: { Range: 'bytes=2-5' } }), identity)
    expect(result.headers.get('ETag')).toBe('"synthetic-hash"'); await result.text()
    await writeFile(file, 'changed-original')
    const changed = await sourceResponse(file, '.pdf', new Request('app://renderer/source', { headers: { Range: 'bytes=6-9' } }), identity)
    expect(changed.status).toBe(409)
  })
})
