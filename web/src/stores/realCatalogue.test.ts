import{beforeEach,afterEach,expect,it,vi}from'vitest'
import{createPinia,setActivePinia}from'pinia'
import{flushPromises}from'@vue/test-utils'
import{useWorkbenchStore}from'./workbench'
import{usePanelStore}from'./panels'
import{emptyQuery,type CatalogueDocument}from'../domain/catalogue'
import type{ElectronApi,CatalogueResponse}from'../../electron/contracts'
const rows:CatalogueDocument[]=Array.from({length:55},(_,i)=>({id:i+1,title:`真实书目 ${i+1}`,author:'测试责任者',publisher:'自定义出版社',place:'南京',archive:'',identifier:'',isbn:'',type:'自定义类型',year:1930,pages:2,ocrDone:2,vectorDone:0,tag:'自定义标签',confirmed:false,body:'',searchPages:[]}))
const response=(offset=0,generation='g'):CatalogueResponse=>({generation,rows:rows.slice(offset,offset+50),total:55,ids:rows.map(row=>row.id),totalHits:1,hits:{'1':{pages:[2],labels:{'2':'乙二'},snippet:'真实鐵路正文',segments:[{text:'真实',hit:false},{text:'鐵路',hit:true},{text:'正文',hit:false}]}},publication:rows.map(row=>({year:row.year})),types:['自定义类型'],tags:['自定义标签']})
beforeEach(()=>{setActivePinia(createPinia());window.shiliao={catalogue:{query:vi.fn(async(_generation,_query,_scope,offset)=>response(offset)),records:vi.fn(async(generation,ids)=>({generation,rows:rows.filter(row=>ids.includes(row.id))})),page:vi.fn()}}as unknown as ElectronApi})
afterEach(()=>{delete window.shiliao;vi.restoreAllMocks()})
it('uses the same column schema, global totals and real metadata without synthetic fallback',async()=>{const store=useWorkbenchStore();store.enterContext(true,'g','D:/test');await store.refreshReal();expect(store.pageRows).toHaveLength(50);expect(store.total).toBe(55);expect(store.publicationDocuments).toHaveLength(55);expect(store.typeOptions).toEqual(['自定义类型']);expect(store.documentById(1)?.title).toBe('真实书目 1');expect(store.documentById(99)).toBeUndefined();expect(store.visibleColumns.map(column=>column.key)).toContain('publisher')})
it('preserves checks across pagination and explicitly loads all batch targets',async()=>{const store=useWorkbenchStore();store.enterContext(true,'g','D:/test');await store.refreshReal();store.toggleChecked(1);store.setPage(1);await flushPromises();store.toggleChecked(51);expect(store.selectedCount).toBe(2);await store.selectAllResults();expect(store.selectedCount).toBe(55);expect(store.batchTargets).toHaveLength(55);expect(store.pageCheckState).toBe('all')})
it('freezes selected scope and clears page checkbox after a successful query',async()=>{const store=useWorkbenchStore();store.enterContext(true,'g','D:/test');await store.refreshReal();store.togglePage();store.scopeSelected();await flushPromises();expect(window.shiliao!.catalogue.query).toHaveBeenLastCalledWith('g',emptyQuery(),rows.slice(0,50).map(row=>row.id),0,50,'id',false,true);expect(store.scopeIds?.size).toBe(50);expect(store.pageCheckState).toBe('none')})
it('ignores stale query responses and never applies failed edits',async()=>{let finish!:(value:CatalogueResponse)=>void;const store=useWorkbenchStore();store.enterContext(true,'g','D:/test');await store.refreshReal();vi.mocked(window.shiliao!.catalogue.query).mockImplementationOnce(()=>new Promise(resolve=>finish=resolve));store.draft.keyword='铁路';store.applyDraft();store.enterContext(true,'new','D:/other');finish(response());await flushPromises();expect(store.total).toBe(0);expect(store.applied.keyword).toBe('');store.draft.pubFrom='错误年';expect(store.applyDraft()).toBe(false);expect(store.validationError).toContain('出版年')})
it('opens independent real tabs in active groups and freezes genuine hit pages',async()=>{const store=useWorkbenchStore();store.enterContext(true,'g','D:/test');await store.refreshReal();const panels=usePanelStore();const first=panels.openDocument(1)!;const second=panels.openDocument(1)!;expect(first).not.toBe(second);expect(panels.allTabs[0].resourceKey).toBe('document:g:1');expect(panels.allTabs[0].state.libraryPath).toBe('D:/test');panels.openSearchHit(1,2,{...emptyQuery(),keyword:'铁路'});expect(panels.allTabs[1].state.searchContext).toMatchObject({pages:[2]});panels.openSource(1);expect(panels.allTabs.some(tab=>tab.kind==='source'&&tab.state.libraryPath==='D:/test')).toBe(true)})

it('a later invalid grouped query keeps applied results and checks despite an older response', async () => {
  const store = useWorkbenchStore(); store.enterContext(true, 'g', 'D:/test'); await store.refreshReal()
  store.toggleChecked(1)
  const originalRows = store.pageRows
  let finish!: (value: CatalogueResponse) => void
  vi.mocked(window.shiliao!.catalogue.query).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  store.draft.keyword = '(铁路 OR 教育)'; expect(store.applyDraft()).toBe(true)
  store.draft.keyword = '(铁路 OR)'; expect(store.applyDraft()).toBe(false)
  const calls = vi.mocked(window.shiliao!.catalogue.query).mock.calls.length
  finish(response()); await flushPromises()
  expect(store.pageRows).toBe(originalRows)
  expect(store.applied.keyword).toBe('')
  expect(store.draft.keyword).toBe('(铁路 OR)')
  expect([...store.checkedIds]).toEqual([1])
  expect(store.validationField).toBe('keyword')
  expect(store.loading).toBe(false)
  expect(window.shiliao!.catalogue.query).toHaveBeenCalledTimes(calls)
})

function delayResponse<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: Error) => void
  const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail })
  return { promise, resolve, reject }
}

it.each(['clear', 'row', 'header'])('lets a later %s action supersede select-all before its next batch', async action => {
  const store = useWorkbenchStore()
  store.enterContext(true, 'g', 'D:/synthetic')
  const ids = Array.from({ length: 120 }, (_, i) => i + 1)
  vi.mocked(window.shiliao!.catalogue.query).mockResolvedValueOnce({ ...response(), ids, total: ids.length })
  await store.refreshReal()
  const records = vi.mocked(window.shiliao!.catalogue.records)
  const deferred = delayResponse<Awaited<ReturnType<typeof records>>>()
  records.mockReturnValueOnce(deferred.promise)
  store.toggleChecked(1, 0)
  const pending = store.selectAllResults()
  if (action === 'clear') store.clearSelection()
  if (action === 'row') store.toggleChecked(3, 2)
  if (action === 'header') store.togglePage()
  const expected = [...store.checkedIds]
  deferred.resolve({ generation: 'g', rows })
  await pending
  expect(records).toHaveBeenCalledTimes(1)
  expect([...store.checkedIds]).toEqual(expected)
  expect(store.batchTargets.map(doc => doc.id)).toEqual(expected)
  expect(store.selectionLoading).toBe(false)
})

it('ignores a superseded all-results error while the replacement is still loading', async () => {
  const store = useWorkbenchStore()
  store.enterContext(true, 'g', 'D:/synthetic')
  await store.refreshReal()
  const records = vi.mocked(window.shiliao!.catalogue.records)
  const first = delayResponse<Awaited<ReturnType<typeof records>>>()
  const second = delayResponse<Awaited<ReturnType<typeof records>>>()
  records.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise)
  const previous = store.selectAllResults()
  store.toggleChecked(1)
  const latest = store.selectAllResults()
  first.reject(new Error('过期请求'))
  await previous
  expect(store.validationError).toBe('')
  expect(store.selectionLoading).toBe(true)
  second.resolve({ generation: 'g', rows })
  await latest
  expect(store.selectedCount).toBe(55)
  expect(store.selectionLoading).toBe(false)
})

it('does not fill missing all-results records from the previously loaded cache', async () => {
  const store = useWorkbenchStore()
  store.enterContext(true, 'g', 'D:/synthetic')
  await store.refreshReal()
  store.toggleChecked(5)
  vi.mocked(window.shiliao!.catalogue.records).mockResolvedValueOnce({ generation: 'g', rows: rows.slice(1) })
  await store.selectAllResults()
  expect([...store.checkedIds]).toEqual([5])
  expect(store.validationError).toContain('刷新')
})

it('publishes page size with the new rows only after a successful first page', async () => {
  const store = useWorkbenchStore()
  store.enterContext(true, 'g', 'D:/synthetic')
  await store.refreshReal()
  store.setPage(1)
  await flushPromises()
  store.toggleChecked(55)
  store.draft.keyword = '未提交'
  const pending = delayResponse<CatalogueResponse>()
  const api = vi.mocked(window.shiliao!.catalogue.query)
  api.mockReturnValueOnce(pending.promise)
  const reading = store.setPageSize(100)
  expect(store.preferencePayload().pageSize).toBe(50)
  pending.reject(new Error('读取第 1 页失败'))
  await reading
  expect(store.pageIndex).toBe(1)
  expect(store.pageCount).toBe(2)
  expect(store.pageRows[0]!.id).toBe(51)
  expect(store.preferencePayload().pageSize).toBe(50)
  expect(store.pageSizeError).toContain('读取第 1 页失败')
  api.mockResolvedValueOnce({ ...response(), rows })
  await store.setPageSize(100)
  expect([store.pageIndex, store.pageCount, store.pageRows.length]).toEqual([0, 1, 55])
  expect(store.preferencePayload().pageSize).toBe(100)
  expect(store.pageSizeError).toBe('')
  expect(store.draft.keyword).toBe('未提交')
  expect([...store.checkedIds]).toEqual([55])
})

it('does not persist a requested page size after cancellation, supersession or switching libraries', async () => {
  const store = useWorkbenchStore()
  store.enterContext(true, 'g', 'D:/synthetic')
  await store.refreshReal()
  const api = vi.mocked(window.shiliao!.catalogue.query)
  for (const action of ['stop', 'replace', 'switch']) {
    const pending = delayResponse<CatalogueResponse>()
    api.mockResolvedValueOnce(pendingSort(10)).mockReturnValueOnce(pending.promise)
    const reading = store.setPageSize(20)
    await flushPromises()
    if (action === 'stop') store.stopSort()
    if (action === 'replace') await store.refreshReal()
    if (action === 'switch') store.enterContext(true, 'new', 'D:/other')
    pending.resolve({ ...response(), rows: rows.slice(0, 20) })
    await reading
    expect(store.preferencePayload().pageSize).toBe(50)
    expect(store.loading).toBe(false)
  }
})

it('round-trips both sort directions and requests the saved order on the first read', async () => {
  const store = useWorkbenchStore()
  const query = vi.mocked(window.shiliao!.catalogue.query)
  const keys = ['id','title','author','publisher','place','type','year','itemTime','pages','ocr','vector','tag','hits','relevance','occurrences'] as const
  for (const sortKey of keys) {
    for (const descending of [true, false]) {
      store.hydratePreferences({ sortKey, descending, pageSize:100 })
      const saved = store.preferencePayload()
      store.hydratePreferences(saved)
      const epoch = sortKey + '-' + descending
      store.enterContext(true, epoch, 'D:/synthetic')
      query.mockResolvedValueOnce(response(0, epoch))
      expect(await store.refreshReal()).toBe(true)
      expect(query).toHaveBeenLastCalledWith(epoch, emptyQuery(), null, 0, 100, sortKey, descending, true)
    }
  }
  store.hydratePreferences({ sortKey:'custom.abc', descending:true })
  expect(store.preferences).toMatchObject({ sortKey:'id', descending:false })
  store.hydratePreferences({ sortKey:'ocr', descending:true, itemTimeSort:'false' as unknown as boolean })
  expect(store.preferences).toMatchObject({ sortKey:'ocr', descending:true })
})

const pendingSort = (completed:number, epoch='s1') => ({
  ...response(), rows:[], ids:[], total:0, sortPending:{ completed, total:55, epoch },
})

it('keeps the last successful order and checks while a sort is pending, stopped or rejected', async () => {
  const store = useWorkbenchStore()
  const query = vi.mocked(window.shiliao!.catalogue.query)
  store.enterContext(true,'g','D:/synthetic')
  await store.setSort('hits', true)
  store.toggleChecked(1)
  const before = store.pageRows
  const saved = store.preferencePayload()
  let finish!: (page:CatalogueResponse)=>void
  query.mockResolvedValueOnce(pendingSort(10)).mockImplementationOnce(()=>new Promise(resolve=>{ finish = resolve }))
  const pending = store.setSort('vector', true)
  await flushPromises()
  expect(store.sortProgress).toMatchObject({ key:'vector', completed:10, total:55 })
  expect(store.preferencePayload()).toEqual(saved)
  expect(store.pageRows).toBe(before)
  store.stopSort()
  finish(response())
  expect(await pending).toBe(false)
  expect(store.sortProgress).toBeNull()
  expect(store.loading).toBe(false)
  query.mockResolvedValueOnce(pendingSort(10)).mockResolvedValueOnce(pendingSort(11, 's2'))
  expect(await store.setSort('ocr')).toBe(false)
  expect(store.validationError).toContain('排序进度已失效')
  query.mockResolvedValueOnce(pendingSort(10)).mockResolvedValueOnce(pendingSort(10))
  expect(await store.setSort('ocr')).toBe(false)
  expect(store.pageRows).toBe(before)
  expect(store.preferencePayload()).toEqual(saved)
  expect([...store.checkedIds]).toEqual([1])
})

it('shows a failed first read separately, and commits ID recovery only after it succeeds', async () => {
  const store = useWorkbenchStore()
  const query = vi.mocked(window.shiliao!.catalogue.query)
  store.hydratePreferences({sortKey:'ocr',descending:true})
  store.enterContext(true,'g','D:/synthetic')
  query.mockRejectedValueOnce(new Error("Error invoking remote method 'catalogue:query': Error: sidecar 请求超时：catalogue.query"))
  expect(await store.refreshReal()).toBe(false)
  expect(store.catalogueError).toContain('全目查询超时')
  expect(store.catalogueError).not.toContain('sidecar')
  expect(store.preferencePayload()).toMatchObject({sortKey:'ocr',descending:true})
  const retry = store.setSort('id',false)
  expect(store.preferencePayload()).toMatchObject({sortKey:'ocr',descending:true})
  expect(await retry).toBe(true)
  expect(store.catalogueError).toBe('')
  expect(store.preferencePayload()).toMatchObject({sortKey:'id',descending:false})
})

it('prevents an older startup batch from replacing an ID recovery or a new library', async () => {
  const store = useWorkbenchStore()
  const query = vi.mocked(window.shiliao!.catalogue.query)
  store.hydratePreferences({sortKey:'ocr',descending:true})
  store.enterContext(true,'g','D:/synthetic')
  let finish!: (page:CatalogueResponse)=>void
  query.mockResolvedValueOnce(pendingSort(10)).mockImplementationOnce(()=>new Promise(resolve=>{ finish = resolve }))
  const startup = store.refreshReal()
  await flushPromises()
  expect(store.loading).toBe(true)
  expect(await store.setSort('id', false)).toBe(true)
  finish(pendingSort(20))
  expect(await startup).toBe(false)
  expect(store.sortProgress).toBeNull()
  expect(store.preferences.sortKey).toBe('id')
  expect(store.total).toBe(55)
  query.mockResolvedValueOnce(pendingSort(10)).mockImplementationOnce(()=>new Promise(resolve=>{ finish = resolve }))
  const old = store.setSort('vector',true)
  await flushPromises()
  store.enterContext(true,'new','D:/other')
  finish(response())
  expect(await old).toBe(false)
  expect(store.preferencePayload()).toMatchObject({sortKey:'id',descending:false})
  expect(store.sortProgress).toBeNull()
  expect(store.total).toBe(0)
})

it('continues the same page, scope and direction until a full global order arrives', async () => {
  const store = useWorkbenchStore()
  const query = vi.mocked(window.shiliao!.catalogue.query)
  store.enterContext(true,'g','D:/synthetic')
  store.hydratePreferences({sortKey:'ocr',descending:true,pageSize:50})
  query.mockResolvedValueOnce(pendingSort(10)).mockResolvedValueOnce(pendingSort(45)).mockResolvedValueOnce(response())
  expect(await store.refreshReal()).toBe(true)
  expect(query).toHaveBeenCalledTimes(3)
  expect(query.mock.calls.every(args => args[3]===0 && args[4]===50 && args[5]==='ocr' && args[6])).toBe(true)
  expect(store.sortProgress).toBeNull()
  expect(store.pageRows).toHaveLength(50)
  expect(store.total).toBe(55)
  await store.setSort('custom.abc',true)
  expect(store.preferencePayload()).toMatchObject({sortKey:'id',descending:false})
  store.enterContext(true,'new','D:/other')
  expect(store.preferences).toMatchObject({sortKey:'id',descending:false})
})

it('can advance from ordering to first page checks, but cannot regress or accept a stale phase', async () => {
  const store = useWorkbenchStore()
  const query = vi.mocked(window.shiliao!.catalogue.query)
  store.enterContext(true,'g','D:/synthetic')
  const details = { ...pendingSort(5), sortPending:{ stage:'rows' as const, completed:5, total:50, epoch:'s1' } }
  query.mockResolvedValueOnce(pendingSort(45)).mockResolvedValueOnce(details).mockResolvedValueOnce(response())
  expect(await store.setSort('ocr', true)).toBe(true)
  expect(store.pageRows).toHaveLength(50)
  query.mockResolvedValueOnce(details).mockResolvedValueOnce(pendingSort(15))
  expect(await store.setSort('vector')).toBe(false)
  expect(store.validationError).toContain('排序进度已失效')
  expect(store.preferences).toMatchObject({sortKey:'ocr',descending:true})
  expect(store.pageRows).toHaveLength(50)
})

it('can stop initial status hydration without losing the ability to retry', async () => {
  const store = useWorkbenchStore()
  const query = vi.mocked(window.shiliao!.catalogue.query)
  store.enterContext(true,'g','D:/synthetic')
  let finish!: (page:CatalogueResponse)=>void
  query.mockResolvedValueOnce({ ...pendingSort(3), sortPending:{ stage:'rows', completed:3, total:50, epoch:'s1' } })
    .mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve}))
  const reading = store.refreshReal()
  await flushPromises()
  expect(store.sortProgress?.stage).toBe('rows')
  store.stopSort()
  finish(response())
  expect(await reading).toBe(false)
  expect(store.catalogueError).toContain('已停止读取')
  expect(await store.refreshReal()).toBe(true)
  expect(store.catalogueError).toBe('')
  expect(store.total).toBe(55)
})

it('a successful group query preserves newer unsent draft edits', async () => {
  const store = useWorkbenchStore(); store.enterContext(true, 'g', 'D:/test'); await store.refreshReal()
  let finish!: (value: CatalogueResponse) => void
  vi.mocked(window.shiliao!.catalogue.query).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  store.draft.keyword = '(铁路 OR 教育)'; store.applyDraft()
  store.draft.keyword = '(铁路 OR 经济) AND 上海'
  finish(response()); await flushPromises()
  expect(store.applied.keyword).toBe('(铁路 OR 教育)')
  expect(store.draft.keyword).toBe('(铁路 OR 经济) AND 上海')
  expect(store.draftDirty).toBe(true)
})

it('late pagination cannot replace a newer grouped query or its frozen scope', async () => {
  const store = useWorkbenchStore(); store.enterContext(true, 'g', 'D:/test'); await store.refreshReal()
  let oldPage!: (value: CatalogueResponse) => void
  vi.mocked(window.shiliao!.catalogue.query).mockImplementationOnce(() => new Promise(resolve => { oldPage = resolve }))
  store.toggleChecked(1); store.toggleChecked(51); store.setPage(1)
  store.draft.keyword = '(铁路 OR 教育) AND 上海'
  store.draft.timeFrom = '1937'; store.draft.timeTo = '1945'
  store.scopeSelected(); await flushPromises()
  oldPage(response(50)); await flushPromises()
  expect(store.pageIndex).toBe(0)
  expect(store.applied.keyword).toBe('(铁路 OR 教育) AND 上海')
  expect(store.applied.timeFrom).toBe('1937')
  expect([...store.scopeIds!]).toEqual([1, 51])
  expect(store.selectedCount).toBe(0)
  expect(store.pageRows[0].id).toBe(1)
})
