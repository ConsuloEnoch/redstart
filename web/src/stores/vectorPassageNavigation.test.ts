import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { overlapBatch, passageResult, readyStatus, searchResult } from '../../e2e/vector-fixture'
import type { VectorPassage, VectorPassagesResponse, VectorResultEnvelope } from '../../electron/contracts'
import { useVectorSearchStore } from './vectorSearch'
import { useWorkbenchStore } from './workbench'

const best = searchResult().rows[0].bestPassage

function hit(n: number): VectorPassage {
  const span = { ...best.spans[0], ranges: [{ start: n * 10, end: n * 10 + 5 }] }
  return { ...best, chunkId: 'hit-' + n, score: 0.91 - n / 100, spans: [span], pageNos: [1] }
}

function batch(passages: VectorPassage[], offset = 0, hasMore = false): VectorResultEnvelope<VectorPassagesResponse> {
  return { ok: true, result: {
    generation: 'gen-1', queryId: 'q-1', docId: 99, granularity: 'chunk',
    total: hasMore ? 500 : offset + passages.length, offset, limit: 5, hasMore, stale: false, passages,
  } }
}

function pendingBatch() {
  let resolve!: (result: ReturnType<typeof batch>) => void
  const promise = new Promise<ReturnType<typeof batch>>(done => { resolve = done })
  return { promise, resolve }
}

describe('vector document passage navigation', () => {
  const original = window.shiliao
  const passages = vi.fn()
  const search = vi.fn()
  beforeEach(() => {
    setActivePinia(createPinia())
    window.shiliao = { vector: { passages: passages.mockReset(), search: search.mockReset() } } as any
    useWorkbenchStore().enterContext(true, 'gen-1', 'D:/synthetic')
    const vector = useVectorSearchStore()
    vector.resetForLibrary('gen-1')
    vector.lastResult = searchResult()
  })
  afterEach(() => { window.shiliao = original })

  it('pages by raw offsets, remembers the current passage, and confirms the total only at the end', async () => {
    const vector = useVectorSearchStore()
    const move = (step: 1 | -1) => vector.movePassage(99, step)
    passages.mockResolvedValueOnce(batch([best, hit(2), hit(3), hit(4), hit(5)], 0, true))
      .mockResolvedValueOnce(batch([hit(6)], 5))
    expect(vector.rows[0]).toMatchObject({ position: 1, total: null, passage: best, canPrevious: false, canNext: true })
    await move(-1)
    expect(passages).not.toHaveBeenCalled()
    vector.rankBy = 'passage' // The unsubmitted form must not change the current result.
    await move(1)
    expect(vector.rows[0]).toMatchObject({ position: 2, total: null, passage: hit(2), hit: { rank: 1, bestPassage: best } })
    for (const step of [-1, 1, 1, 1, 1] as const) await move(step)
    expect(passages).toHaveBeenCalledExactlyOnceWith('gen-1', 'q-1', 99, 0, 5)
    expect(vector.rows[0]).toMatchObject({ position: 5, total: null, canNext: true })
    await move(1)
    expect(passages).toHaveBeenLastCalledWith('gen-1', 'q-1', 99, 5, 5)
    expect(vector.rows[0]).toMatchObject({ position: 6, total: 6, passage: hit(6), canNext: false })
    await move(1)
    await move(-1)
    expect(passages).toHaveBeenCalledTimes(2)
    expect(search).not.toHaveBeenCalled()
    expect(vector.rows[0]).toMatchObject({ position: 5, total: 6, passage: hit(5) })
    search.mockResolvedValueOnce({ ok: true, result: searchResult('上海铁路融资', 50) })
    await vector.submitSearch({ reuseCache: true, targetLimit: 50 })
    expect(vector.rows[0]).toMatchObject({ position: 5, passage: hit(5) })
  })

  it('handles batches containing only the primary hit and exhausted invalid candidates', async () => {
    const vector = useVectorSearchStore()
    passages.mockResolvedValueOnce(batch([best], 0, true)).mockResolvedValueOnce(batch([], 1))
    await vector.movePassage(99, 1)
    expect(passages).toHaveBeenLastCalledWith('gen-1', 'q-1', 99, 1, 5)
    expect(vector.rows[0]).toMatchObject({ passage: best, position: 1, total: 1, canNext: false, canPrevious: false })
    await vector.movePassage(99, 1)
    expect(passages).toHaveBeenCalledTimes(2)
  })

  it('keeps distinct legacy pages when neither passage has a chunk ID', async () => {
    const vector = useVectorSearchStore()
    const legacyPage = (pageNo: number): VectorPassage => ({
      ...best, granularity: 'page', chunkId: null, pageNo, pageNos: [pageNo],
      spans: [{ ...best.spans[pageNo - 1], ranges: [] }],
    })
    const row = vector.lastResult!.rows[0]
    row.bestPassage = legacyPage(1)
    row.granularity = 'page'
    passages.mockResolvedValueOnce(batch([legacyPage(1), legacyPage(2)]))
    await vector.movePassage(99, 1)
    expect(vector.rows[0]).toMatchObject({ position: 2, total: 2, passage: legacyPage(2) })
  })

  it('retains the visible passage on failure and retries the same raw offset', async () => {
    const vector = useVectorSearchStore()
    passages.mockResolvedValueOnce(batch([best, hit(2)], 0, true))
      .mockRejectedValueOnce(new Error('资料暂时不可用'))
      .mockResolvedValueOnce(batch([hit(3)], 2))
    await vector.movePassage(99, 1)
    await vector.movePassage(99, 1)
    expect(vector.rows[0]).toMatchObject({ position: 2, passage: hit(2), canNext: true, expanded: { error: '资料暂时不可用' } })
    await vector.movePassage(99, 1)
    expect(passages.mock.calls.map(call => call[3])).toEqual([0, 2, 2])
    expect(vector.rows[0]).toMatchObject({ position: 3, total: 3, passage: hit(3), expanded: { error: '' } })
  })

  it('allows one in-flight step and drops a late response after the library changes', async () => {
    const vector = useVectorSearchStore()
    const deferred = pendingBatch()
    passages.mockReturnValueOnce(deferred.promise)
    const pending = vector.movePassage(99, 1)
    await vector.movePassage(99, 1)
    expect(passages).toHaveBeenCalledTimes(1)
    expect(vector.rows[0]).toMatchObject({ position: 1, canNext: false, expanded: { loading: true } })
    vector.resetForLibrary('gen-2')
    deferred.resolve(batch([best, hit(2)]))
    await pending
    expect(vector.expandedRows).toEqual({})
    expect(vector.lastResult).toBeNull()
  })

  it('does not mix stale results, even when the request succeeded', async () => {
    const vector = useVectorSearchStore()
    const deferred = pendingBatch()
    passages.mockReturnValueOnce(deferred.promise)
    const pending = vector.movePassage(99, 1)
    vector.staleNotice = true
    deferred.resolve(batch([best, hit(2)]))
    await pending
    expect(vector.rows[0]).toMatchObject({ passage: best, position: 1, total: null, canNext: false, expanded: { stale: true } })
  })

  it('discards late batches after a new search even if the synthetic host recycles its query ID', async () => {
    const vector = useVectorSearchStore()
    const deferred = pendingBatch()
    passages.mockReturnValueOnce(deferred.promise).mockResolvedValueOnce(batch([best, hit(3)]))
    const pending = vector.movePassage(99, 1)
    vector.status = readyStatus()
    vector.queryDraft = '交通'
    search.mockResolvedValueOnce({ ok: true, result: searchResult('交通') })
    expect(await vector.submitSearch()).toBe(true)
    await vector.movePassage(99, 1)
    deferred.resolve(batch([best, hit(2)]))
    await pending
    expect(vector.rows[0]).toMatchObject({ position: 2, passage: hit(3) })
  })

  it('leaves the representative and overlap members independent in a passage ranking', async () => {
    const vector = useVectorSearchStore()
    const result = passageResult()
    vector.lastResult = result
    passages.mockResolvedValueOnce({ ok: true, result: overlapBatch(result) })
    await vector.movePassage('group-0', 1)
    expect(passages).not.toHaveBeenCalled()
    await vector.loadPassages('group-0')
    expect(vector.rows[0]).toMatchObject({
      passage: result.rows[0].bestPassage, canPrevious: false, canNext: false,
      expanded: { passages: overlapBatch(result).passages },
    })
  })
})
