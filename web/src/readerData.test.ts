import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(yes => { resolve = yes })
  return { promise, resolve }
}
const response = (generation: string, number = 1) => ({ generation, page: number,
  doc: { id: 1, pages: 10 }, textVersion: 'a'.repeat(64), pageId: number, pageUuid: `page-${number}`,
  documentUuid: 'doc', libraryUuid: 'library', textFormat: 'plain',
  segments: [{ text: `合成第${number}页`, hit: false }], totalChars: 5, nextOffset: 5 })

let data: typeof import('./readerData')
let request: ReturnType<typeof vi.fn>, cancel: ReturnType<typeof vi.fn>
const leases: Array<{ release(): void }> = []

beforeEach(async () => {
  vi.resetModules()
  request = vi.fn(); cancel = vi.fn().mockResolvedValue({ cancelled: true })
  vi.stubGlobal('shiliao', { reader: { request, cancel } })
  data = await import('./readerData')
})
afterEach(async () => {
  for (const lease of leases.splice(0)) lease.release()
  data.readerQueryClient.clear()
  await flushPromises()
  vi.unstubAllGlobals()
})
function acquire(generation = 'g1', number = 1) {
  const lease = data.acquireReaderPage({ generation, docId: 1, page: number })
  lease.promise.catch(() => {})
  leases.push(lease)
  return lease
}

describe('reader data request ownership and scheduling', () => {
  it('shows the actionable backend reason without Electron IPC wrappers', () => {
    expect(data.readerError(new Error("Error invoking remote method 'reader:request': Error: 文献已改变，请重新打开。"))).toBe('文献已改变，请重新打开。')
  })
  it('never reuses a deleted document cache for a new UUID with the same numeric ID', async () => {
    request.mockImplementation((_operation, params) => Promise.resolve({ ...response('g1'), documentUuid: request.mock.calls.length === 1 ? 'old-doc' : 'new-doc' }))
    const old = data.acquireReaderPage({ generation: 'g1', docId: 1, page: 1, documentUuid: 'old-doc' }); leases.push(old)
    await expect(old.promise).resolves.toMatchObject({ meta: { documentUuid: 'old-doc' } })
    const replacement = data.acquireReaderPage({ generation: 'g1', docId: 1, page: 1, documentUuid: 'new-doc' }); leases.push(replacement)
    await expect(replacement.promise).resolves.toMatchObject({ meta: { documentUuid: 'new-doc' } })
    expect(request).toHaveBeenCalledTimes(2)
  })

  it('publishes canonical metadata immutably without rereading the body', async () => {
    request.mockResolvedValue({ ...response('g1'), doc: { id: 1, title: '旧题名', pages: 10 } })
    const first = await acquire().promise
    data.publishReaderMetadata('g1', { id: 1, uuid: 'doc', title: '已保存题名', pages: 10 })
    expect(first.meta.doc.title).toBe('旧题名')
    expect((await acquire().promise).meta.doc.title).toBe('已保存题名')
    expect(request).toHaveBeenCalledTimes(1)
  })

  it('does not let a late page summary undo a newer metadata publication', async () => {
    const pending = deferred<any>()
    request.mockReturnValue(pending.promise)
    const first = acquire(); await flushPromises()
    data.publishReaderMetadata('g1', { id: 1, uuid: 'doc', title: '新题名', pages: 10 })
    pending.resolve({ ...response('g1'), doc: { id: 1, title: '迟到的旧题名', pages: 10 } })
    expect((await first.promise).meta.doc.title).toBe('新题名')
  })
  it('limits neighbor prefetch to one job and gives an explicit navigation the free slot', async () => {
    const pending = deferred<any>()
    request.mockImplementation((_operation, params) => params.page === 2 ? pending.promise : Promise.resolve(response('g1', params.page)))
    const background = data.prefetchReaderPage({ generation: 'g1', docId: 1, page: 2 })
    void data.prefetchReaderPage({ generation: 'g1', docId: 1, page: 1 })
    await flushPromises()
    expect(request).toHaveBeenCalledTimes(1)
    const foreground = acquire('g1', 3)
    await expect(foreground.promise).resolves.toMatchObject({ meta: { page: 3 } })
    expect(cancel).toHaveBeenCalledTimes(1)
    pending.resolve(response('g1', 2)); await background; await flushPromises()
    expect(request.mock.calls.some(([, params]) => params.page === 1)).toBe(false)
  })
  it('deduplicates same-page reads while keeping cache generations separate', async () => {
    const pending = deferred<any>()
    request.mockReturnValue(pending.promise)
    const first = acquire(), second = acquire()
    await flushPromises()
    expect(request).toHaveBeenCalledTimes(1)
    pending.resolve(response('g1'))
    expect((await first.promise).text).toBe((await second.promise).text)
    request.mockImplementation((_operation, params) => Promise.resolve(response(params.generation)))
    const nextLibrary = acquire('g2')
    await nextLibrary.promise
    expect(request).toHaveBeenCalledTimes(2)
    expect(request.mock.calls[1]![1].generation).toBe('g2')
  })

  it('only cancels an in-flight backend read when its last consumer releases it', async () => {
    const pending = deferred<any>()
    request.mockReturnValue(pending.promise)
    const first = acquire(), second = acquire()
    await flushPromises()
    first.release(); await flushPromises()
    expect(cancel).not.toHaveBeenCalled()
    second.release(); await flushPromises()
    expect(cancel).toHaveBeenCalledTimes(1)
    pending.resolve(response('g1'))
    await flushPromises()
  })

  it('runs no more than two backend requests concurrently and drains waiting navigation', async () => {
    const pending = new Map<number, ReturnType<typeof deferred<any>>>()
    let active = 0, peak = 0
    request.mockImplementation((_operation, params) => {
      const waiting = deferred<any>(); pending.set(params.page, waiting)
      active += 1; peak = Math.max(peak, active)
      return waiting.promise.finally(() => { active -= 1 })
    })
    const pages = [1, 2, 3, 4].map(number => acquire('g1', number))
    await flushPromises()
    expect(request).toHaveBeenCalledTimes(2)
    pending.get(1)!.resolve(response('g1', 1)); await flushPromises()
    expect(request).toHaveBeenCalledTimes(3)
    pending.get(2)!.resolve(response('g1', 2)); await flushPromises()
    expect(request).toHaveBeenCalledTimes(4)
    pending.get(3)!.resolve(response('g1', 3)); pending.get(4)!.resolve(response('g1', 4))
    await Promise.all(pages.map(lease => lease.promise))
    expect(peak).toBe(2)
  })

  it('does not send a waiting page that is cancelled before obtaining a request slot', async () => {
    const pending = new Map<number, ReturnType<typeof deferred<any>>>()
    request.mockImplementation((_operation, params) => {
      const waiting = deferred<any>(); pending.set(params.page, waiting); return waiting.promise
    })
    const first = acquire('g1', 1), second = acquire('g1', 2), abandoned = acquire('g1', 3)
    await flushPromises()
    abandoned.release(); await flushPromises()
    pending.get(1)!.resolve(response('g1', 1)); pending.get(2)!.resolve(response('g1', 2))
    await Promise.all([first.promise, second.promise]); await flushPromises()
    expect(request.mock.calls.map(call => call[1].page)).toEqual([1, 2])
  })

  it('rejects page chunks from different formal text versions', async () => {
    request.mockResolvedValueOnce({ ...response('g1'), segments: [{ text: '首块', hit: false }], totalChars: 4, nextOffset: 2 })
      .mockResolvedValueOnce({ ...response('g1'), textVersion: 'b'.repeat(64), segments: [{ text: '次块', hit: false }], totalChars: 4, nextOffset: 4 })
    await expect(acquire().promise).rejects.toThrow('正文版本或阅览目标已改变')
  })

  it('rejects a response for another document even if generation and page number match', async () => {
    request.mockResolvedValue({ ...response('g1'), doc: { id: 2, pages: 10 } })
    await expect(acquire().promise).rejects.toThrow('阅览目标已改变')
  })
})
