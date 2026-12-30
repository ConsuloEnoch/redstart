import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises } from '@vue/test-utils'
import { useWorkbenchStore } from './workbench'
import { demoDocuments, emptyQuery } from '../domain/catalogue'
import type { ElectronApi, CatalogueResponse } from '../../electron/contracts'
import type { HitStatistics, QueryStatistics } from '../hitStatistics'

function summary(id:number,count:number):HitStatistics {return {docId:id,documentUuid:`d${id}`,documentRevision:1,libraryUuid:'l',count,terms:[{text:'北京',count}],paragraphs:count,pages:[1],matches:true}}
function response(key='q',ready:Record<string,HitStatistics>={},pending=false):CatalogueResponse {
  const statistics:QueryStatistics={epoch:'e',queryKey:key,documents:[{id:1,uuid:'d1',revision:1},{id:2,uuid:'d2',revision:1}],ready,complete:Object.keys(ready).length===2,limited:false,totalOccurrences:null}
  return {generation:'g',rows:pending?[]:demoDocuments.slice(0,2).map((doc,index)=>({...doc,id:index+1,uuid:`d${index+1}`,readerRevision:1})),ids:pending?[]:[1,2],total:pending?0:2,totalHits:pending?0:2,
    hits:pending?{}:{'1':{pages:[1],labels:{},snippet:'北京',segments:[]},'2':{pages:[1],labels:{},snippet:'北京',segments:[]}},publication:[],types:[],tags:[],...(pending?{analysisPending:statistics}:{statistics})}
}
function largeResponse(total: number): CatalogueResponse {
  const page = response()
  const ids = Array.from({ length: total }, (_, index) => index + 1)
  const limited = total > 4096
  const documents = limited ? [] : ids.map(id => ({ id, uuid: 'd' + id, revision: 1 }))
  const ready = Object.fromEntries(documents.slice(1).map(({ id }) => [id, summary(id, 1)]))
  return {
    ...page, ids, total, totalHits: total,
    statistics: { ...page.statistics!, limited, documents, ready },
  }
}
let store:ReturnType<typeof useWorkbenchStore>
beforeEach(()=>{
  setActivePinia(createPinia())
  window.shiliao={catalogue:{query:vi.fn(async()=>response()),records:vi.fn()},reader:{request:vi.fn(async(_operation,params)=>summary(params.doc_id as number,(params.doc_id as number)*2)),cancel:vi.fn(async()=>({cancelled:true}))}} as unknown as ElectronApi
  store=useWorkbenchStore();store.enterContext(true,'g','synthetic')
})
afterEach(async()=>{store.stopStatistics();await flushPromises();delete window.shiliao;vi.restoreAllMocks()})

it('keeps 4097 page results uncounted and resumes counting after narrowing the same query', async () => {
  const query = vi.mocked(window.shiliao!.catalogue.query)
  const request = vi.mocked(window.shiliao!.reader!.request)
  query.mockResolvedValueOnce(largeResponse(4096)).mockResolvedValueOnce(largeResponse(4097))
  store.draft.keyword = '北京'
  store.applyDraft()
  await flushPromises()
  expect(store.statisticsState).toBe('ready')
  expect(store.statisticsCompleted).toBe(4096)
  expect(store.totalOccurrences).toBe(4097) // Two on the first page, one on each other page.
  expect(request).toHaveBeenCalledTimes(1)

  await store.refreshReal()
  expect(store.total).toBe(4097)
  expect(store.totalHits).toBe(4097)
  expect(store.hitMap.get(1)).toHaveLength(1)
  expect(store.statisticsState).toBe('limited')
  expect(store.statisticsError).toMatch(/4096.*范围/)
  expect(store.totalOccurrences).toBeNull()
  expect(store.occurrenceCount(1)).toBeNull()
  store.resumeStatistics()
  await flushPromises()
  expect(request).toHaveBeenCalledTimes(1)

  store.togglePage()
  store.scopeSelected()
  await flushPromises()
  expect(query.mock.calls.at(-1)![2]).toEqual([1, 2])
  expect(store.statisticsError).toBe('')
  expect(store.statisticsState).toBe('ready')
  expect(store.totalOccurrences).toBe(6)
  expect(request).toHaveBeenCalledTimes(3)
})

it('clears a previous limit notice for cached results and a genuine zero-hit query', async () => {
  const query = vi.mocked(window.shiliao!.catalogue.query)
  const limited = largeResponse(4097)
  const cached = response('q', { '1': summary(1, 2), '2': summary(2, 3) })
  const empty = { ...response(), ids: [], rows: [], total: 0, totalHits: 0, hits: {}, statistics: undefined }
  query.mockResolvedValueOnce(limited).mockResolvedValueOnce(cached)
    .mockResolvedValueOnce(limited).mockResolvedValueOnce(empty)
  store.draft.keyword = '北京'
  store.applyDraft()
  await flushPromises()
  expect(store.totalOccurrences).toBeNull()
  await store.refreshReal()
  expect(store.totalOccurrences).toBe(5)
  expect(store.statisticsError).toBe('')
  await store.refreshReal()
  expect(store.statisticsState).toBe('limited')
  store.draft.keyword = '没有的词'
  store.applyDraft()
  await flushPromises()
  expect(store.statisticsState).toBe('ready')
  expect(store.statisticsError).toBe('')
  expect(store.totalOccurrences).toBe(0)
  expect(window.shiliao!.reader!.request).not.toHaveBeenCalled()
})

it('does not publish paragraph preparation as a count for an earlier over-limit search', async () => {
  let fail!: (error: Error) => void
  vi.mocked(window.shiliao!.catalogue.query)
    .mockResolvedValueOnce(largeResponse(4097))
    .mockResolvedValueOnce(response('paragraph', {}, true))
    .mockImplementationOnce(() => new Promise((_, reject) => { fail = reject }))
  store.draft.keyword = '北京'
  store.applyDraft()
  await flushPromises()
  store.togglePage()
  store.draft.matchUnit = 'paragraph'
  store.scopeSelected()
  await flushPromises()
  expect(store.loading).toBe(true)
  expect(store.totalOccurrences).toBeNull()
  fail(new Error('确认同段检索结果失败'))
  await flushPromises()
  expect(store.validationError).toContain('同段')
  expect(store.total).toBe(4097)
  expect(store.totalHits).toBe(4097)
  expect(store.selectedCount).toBe(2)
  expect(store.statisticsState).toBe('limited')
  expect(store.statisticsError).toContain('4096')
  expect(store.totalOccurrences).toBeNull()
  expect(store.occurrenceCount(1)).toBeNull()
})

it('publishes fast results before counts and never replaces pending with zero',async()=>{
  let finish!:(value:HitStatistics)=>void
  vi.mocked(window.shiliao!.reader!.request).mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve}) as any)
  store.draft.keyword='北京';store.applyDraft();await flushPromises()
  expect(store.total).toBe(2)
  expect(store.occurrenceCount(1)).toBeNull()
  expect(store.statisticsState).toBe('running')
  finish(summary(1,3));await flushPromises()
  expect(store.occurrenceCount(1)).toBe(3)
  expect(store.occurrenceCount(2)).toBe(4)
  expect(store.totalOccurrences).toBe(7)
})

it('discards a late old-query analysis after a newer query',async()=>{
  let finish!:(value:HitStatistics)=>void
  vi.mocked(window.shiliao!.reader!.request).mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve}) as any)
  store.draft.keyword='北京';store.applyDraft();await flushPromises()
  vi.mocked(window.shiliao!.catalogue.query).mockResolvedValue(response('new',{'1':summary(1,8),'2':summary(2,9)}))
  store.draft.keyword='上海';store.applyDraft();await flushPromises()
  finish(summary(1,999));await flushPromises()
  expect(store.applied.keyword).toBe('上海')
  expect(store.occurrenceCount(1)).toBe(8)
  expect(store.totalOccurrences).toBe(17)
  expect(window.shiliao!.reader!.cancel).toHaveBeenCalled()
})

it('waits for complete statistics before applying paragraph results and keeps checks on sorting',async()=>{
  store.draft.keyword='北京';store.applyDraft();await flushPromises()
  store.toggleChecked(1)
  vi.mocked(window.shiliao!.catalogue.query).mockResolvedValueOnce(response('p',{},true)).mockResolvedValueOnce(response('p',{'1':summary(1,2),'2':summary(2,4)}))
  store.setSort('occurrences',true);await flushPromises()
  expect(store.preferences.sortKey).toBe('occurrences')
  expect(store.checkedIds.has(1)).toBe(true)
  expect(store.statisticsState).toBe('ready')
  expect(store.totalOccurrences).toBe(6)
})

it('keeps failed counts unknown and retries without clearing selected documents',async()=>{
  vi.mocked(window.shiliao!.reader!.request).mockRejectedValueOnce(new Error('统计读取失败'))
  store.draft.keyword='北京';store.applyDraft();await flushPromises()
  store.toggleChecked(1)
  expect(store.statisticsState).toBe('error')
  expect(store.occurrenceCount(1)).toBeNull()
  expect(store.totalOccurrences).toBeNull()
  await store.refreshReal();await flushPromises()
  expect(store.statisticsState).toBe('ready')
  expect(store.occurrenceCount(1)).toBe(2)
  expect(store.checkedIds.has(1)).toBe(true)
})

it('stops pending analysis without manufacturing zero and reports empty results as zero',async()=>{
  vi.mocked(window.shiliao!.reader!.request).mockImplementationOnce(()=>new Promise(()=>{}) as any)
  store.draft.keyword='北京';store.applyDraft();await flushPromises();store.stopStatistics();await flushPromises()
  expect(store.statisticsState).toBe('paused')
  expect(store.occurrenceCount(1)).toBeNull()
  const empty=response();empty.rows=[];empty.ids=[];empty.total=0;empty.totalHits=0;empty.hits={};delete empty.statistics
  vi.mocked(window.shiliao!.catalogue.query).mockResolvedValue(empty)
  store.draft.keyword='没有的词';store.applyDraft();await flushPromises()
  expect(store.total).toBe(0)
  expect(store.totalOccurrences).toBe(0)
})

it('fails a same-snapshot cache budget once and preserves the applied results',async()=>{
  store.draft.keyword='北京';store.applyDraft();await flushPromises();store.toggleChecked(1)
  const calls=vi.mocked(window.shiliao!.reader!.request).mock.calls.length
  vi.mocked(window.shiliao!.catalogue.query).mockResolvedValue(response('over-budget',{},true))
  store.setSort('occurrences',true);await flushPromises()
  expect(store.validationError).toContain('缓存预算')
  expect(vi.mocked(window.shiliao!.reader!.request).mock.calls.length-calls).toBe(2)
  expect(store.preferences.sortKey).toBe('id')
  expect(store.total).toBe(2)
  expect(store.checkedIds.has(1)).toBe(true)
})

it('uses separate occurrence preference extensions and preserves a readable legacy column set',async()=>{
  await store.setSort('occurrences',true)
  const saved=store.preferencePayload()
  expect(saved.sortKey).toBe('id')
  expect(saved.columnOrder).not.toContain('occurrences')
  expect(saved.occurrenceSort).toBe(true)
  store.hydratePreferences(saved)
  expect(store.preferences.sortKey).toBe('occurrences')
  expect(store.preferences.columnOrder).toContain('occurrences')
})

it('clears condition controls before a slow reset response and keeps the next submitted query',async()=>{
  store.draft.keyword='中华人民共和国';store.draft.conditions=[{id:'old',field:'fulltext',op:'contains',value:'北京'}]
  store.applyDraft();await flushPromises()
  let finish!:(value:CatalogueResponse)=>void
  vi.mocked(window.shiliao!.catalogue.query).mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve}))
  store.resetQuery()
  expect(store.draft.conditions).toEqual([])
  expect(store.draft.keyword).toBe('')
  store.draft.keyword='交通';store.applyDraft();await flushPromises()
  expect(vi.mocked(window.shiliao!.catalogue.query).mock.calls.at(-1)![1]).toMatchObject({keyword:'交通',conditions:[]})
  finish(response('cleared'));await flushPromises()
  expect(store.applied).toMatchObject({keyword:'交通',conditions:[]})
})

it('streams batch-summary counts above 4096 documents, supports pause/resume, and keeps total across page flips', async () => {
  const ids = Array.from({ length: 5000 }, (_, i) => i + 1)
  const batchResp: CatalogueResponse = {
    ...response('big'),
    ids,
    total: 5000,
    totalHits: 5000,
    statistics: {
      epoch: 'e', queryKey: 'big', batchMode: true, totalDocs: 5000, completedDocs: 0, completedOccurrences: 0,
      pendingIds: ids, documents: [], ready: {}, complete: false, limited: false, totalOccurrences: null,
    },
  }
  const page2Resp: CatalogueResponse = {
    ...response('big'),
    ids,
    total: 5000,
    totalHits: 5000,
    statistics: {
      epoch: 'e', queryKey: 'big', batchMode: true, totalDocs: 5000, completedDocs: 5000, completedOccurrences: 15000,
      pendingIds: [], documents: [], ready: { '1': summary(1, 3), '2': summary(2, 3) }, complete: true, limited: false, totalOccurrences: 15000,
    },
  }
  const query = vi.mocked(window.shiliao!.catalogue.query)
  const readerReq = vi.mocked(window.shiliao!.reader!.request)
  query.mockResolvedValueOnce(batchResp).mockResolvedValueOnce(page2Resp)
  readerReq.mockImplementation(async (_op, params: any) => {
    expect(params.operation).toBe('batch-summary')
    const counts = Object.fromEntries((params.doc_ids as number[]).map(id => [String(id), { count: 3, terms: [{ text: '共产党', count: 3 }] }]))
    return { epoch: 'e', queryKey: 'big', generation: 'g', counts }
  })

  store.draft.keyword = '共产党'
  store.applyDraft()
  await flushPromises()
  expect(store.statisticsState).toBe('ready')
  expect(store.statisticsCompleted).toBe(5000)
  expect(store.statisticsTotal).toBe(5000)
  expect(store.totalOccurrences).toBe(15000)
  expect(store.occurrenceCount(1)).toBe(3)
  expect(readerReq).toHaveBeenCalledTimes(20) // 5000 / 250 = 20 batch IPC calls, NOT 5000!

  // Flipping pages with bounded ready map preserves server-supplied global totalOccurrences
  store.setPage(1)
  await flushPromises()
  expect(store.statisticsState).toBe('ready')
  expect(store.totalOccurrences).toBe(15000)
})


it('resumes the original batch cursor and sum if the occurrence-sort requery fails', async () => {
  const ids = Array.from({ length: 500 }, (_, i) => i + 1)
  function batch(cached: number, sorting: boolean): CatalogueResponse {
    const state = { epoch: 'e', queryKey: 'q', batchMode: true, totalDocs: 500,
      completedDocs: cached, completedOccurrences: cached * 3, pendingIds: ids.slice(cached),
      documents: [], ready: {}, complete: false, limited: false, totalOccurrences: null }
    const page = response()
    if (sorting) return { ...page, statistics: undefined, analysisPending: state }
    return { ...page, ids, total: 500, totalHits: 500, statistics: state }
  }
  vi.mocked(window.shiliao!.catalogue.query)
    .mockResolvedValueOnce(batch(0, false)).mockResolvedValueOnce(batch(250, true))
    .mockRejectedValueOnce(new Error('排序重查失败'))
  let requests = 0
  vi.mocked(window.shiliao!.reader!.request).mockImplementation(async (_op, params) => {
    if (++requests === 2) return new Promise(() => {})
    return { epoch: 'e', queryKey: 'q', generation: 'g',
      counts: Object.fromEntries((params.doc_ids as number[]).map(id => [id, summary(id, 3)])) }
  })
  store.draft.keyword = '北京'
  store.applyDraft()
  await flushPromises()
  expect(store.statisticsCompleted).toBe(250)
  store.stopStatistics()
  await flushPromises()
  store.setSort('occurrences', true)
  await flushPromises()
  expect(store.statisticsState).toBe('paused')
  expect(store.statisticsCompleted).toBe(250)
  expect(store.preferences.sortKey).toBe('id')
  store.resumeStatistics()
  await flushPromises()
  expect(store.statisticsState).toBe('ready')
  expect(store.statisticsCompleted).toBe(500)
  expect(store.totalOccurrences).toBe(1500)
})

it('decodes pending positions, shared term names and cached totals without re-counting other rows', async () => {
  const base = response()
  const state: QueryStatistics = {
    ...base.statistics!, batchMode: true, documents: [], pendingMask: btoa(String.fromCharCode(2)),
    totalDocs: 2, completedDocs: 1, completedOccurrences: 3, ready: { '1': summary(1, 3) },
  }
  vi.mocked(window.shiliao!.catalogue.query).mockResolvedValueOnce({ ...base, statistics: state })
  const request = vi.mocked(window.shiliao!.reader!.request)
  request.mockResolvedValueOnce({ epoch: 'e', generation: 'g', queryKey: 'q',
    termTable: ['北京'], counts: { '2': { count: 8, terms: [], termRefs: [[0, 8]] } } })
  store.draft.keyword = '北京'
  store.applyDraft()
  await flushPromises()
  expect(request.mock.calls[0]![1].doc_ids).toEqual([2])
  expect(store.totalOccurrences).toBe(11)
  expect(store.occurrenceDescription(2)).toContain('北京：8次')
})

it('does not report a missing batch item as zero or complete', async () => {
  const page = response()
  vi.mocked(window.shiliao!.catalogue.query).mockResolvedValueOnce({
    ...page, statistics: { ...page.statistics!, batchMode: true, pendingIds: [1, 2], totalDocs: 2 },
  })
  vi.mocked(window.shiliao!.reader!.request).mockResolvedValueOnce({ counts: { '1': summary(1, 5) } })
  store.draft.keyword = '北京'
  store.applyDraft()
  await flushPromises()
  expect(store.statisticsState).toBe('error')
  expect(store.totalOccurrences).toBeNull()
  expect(store.occurrenceCount(2)).toBeNull()
})
