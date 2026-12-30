import { afterEach, expect, it, vi } from 'vitest'
import { emptyQuery } from './domain/catalogue'
import { readHitPreviews } from './searchResults'
import { reactive } from 'vue'

const call = vi.hoisted(() => vi.fn())
vi.mock('./readerData', () => ({ readerCall: call }))
afterEach(() => { vi.resetAllMocks(); delete window.shiliao })

it('binds preview requests to the library, document and explicit page addresses', async () => {
  window.shiliao = { reader: {} } as typeof window.shiliao
  const target = { generation: 'generation-a', docId: 7, documentUuid: 'doc-a', libraryUuid: 'library-a' }
  const query = { ...emptyQuery(), keyword: '南京' }
  const rows = [{ pageNo: 12, snippet: '南京的原文片段' }]
  call.mockResolvedValue({ docId: 7, documentUuid: 'doc-a', libraryUuid: 'library-a', rows })
  expect(await readHitPreviews(target, query, [12])).toEqual(rows)
  expect(call).toHaveBeenCalledWith('hit-pages', { generation: 'generation-a', doc_id: 7,
    document_uuid: 'doc-a', library_uuid: 'library-a', query, pages: [12] })
  for (const changed of [{ docId: 8 }, { documentUuid: 'doc-b' }, { libraryUuid: 'library-b' }]) {
    call.mockResolvedValue({ docId: 7, documentUuid: 'doc-a', libraryUuid: 'library-a', rows, ...changed })
    await expect(readHitPreviews(target, query, [12])).rejects.toThrow('所属文献已改变')
  }
  call.mockResolvedValue({ docId: 7, documentUuid: 'doc-a', libraryUuid: 'library-a', rows: [{ pageNo: 13, snippet: '范围外' }] })
  await expect(readHitPreviews(target, query, [12])).rejects.toThrow('范围外页面')
})

it('sends cloneable snapshots when query conditions and page addresses come from Vue state', async () => {
  window.shiliao = { reader: {} } as typeof window.shiliao
  const query = reactive({ ...emptyQuery(), keyword: '上海', conditions: [{ id:'a', field:'fulltext' as const, op:'contains' as const, value:'计划经济', junction:'AND' as const }] })
  const pages = reactive([5, 10])
  call.mockImplementation(async (_operation, payload) => {
    const snapshot = structuredClone(payload)
    expect(snapshot.query).toEqual(query)
    expect(snapshot.pages).toEqual([5, 10])
    query.keyword = '之后的新草稿'
    expect(snapshot.query.keyword).toBe('上海')
    return { docId:1, documentUuid:'d', libraryUuid:'l', rows:[{pageNo:5,snippet:'上海'}] }
  })
  await expect(readHitPreviews({generation:'g',docId:1,documentUuid:'d',libraryUuid:'l'},query,pages)).resolves.toEqual([{pageNo:5,snippet:'上海'}])
})
