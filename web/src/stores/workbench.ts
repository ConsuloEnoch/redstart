import { computed, ref } from 'vue'
import type { CatalogueSortProgress } from '../../electron/contracts'
import { defineStore } from 'pinia'
import { cloneQuery, columns, demoDocuments, emptyQuery, filterDocuments, hasTextQuery, hitsForDocument, querySummary,
  QueryValidationError, sortDocuments, validateQuery, queryTextTerms, demoOccurrenceCount, type DemoDocument, type CatalogueQuery, type SearchHit, type HitPreview, type SortKey } from '../domain/catalogue'
import { readHitAnalysis, readHitBatchSummary, unpackStatistics, type HitStatistics, type QueryStatistics } from '../hitStatistics'

const statisticsLimitMessage = '词次未统计。单次同段统计最多 4096 部文献，请缩小范围或圈定文献。'
const BATCH_SUMMARY_SIZE = 250

function advancesCatalogueRead(next: CatalogueSortProgress, previous: CatalogueSortProgress | undefined, limit: number) {
  const { stage = 'order', completed, total, epoch } = next
  if (stage !== 'order' && stage !== 'rows') return false
  if (!Number.isSafeInteger(completed) || !Number.isSafeInteger(total) || completed <= 0 ||
      total <= completed || total > (stage === 'rows' ? limit : 200000) || !epoch) return false
  if (!previous) return true
  if (previous.epoch !== epoch) return false
  const lastStage = previous.stage ?? 'order'
  if (lastStage !== stage) return lastStage === 'order' && stage === 'rows'
  return previous.total === total && completed > previous.completed
}

export interface WebPreferences {
  resultFontSize?: number; resultLineSpacing?: number
  version: 1; previewOpen: boolean; previewWidth: number; readerFontSize: number
  pageSize: 20 | 50 | 100; hiddenColumns: string[]; columnOrder: string[]
  columnWidths: Record<string, number>; sortKey: SortKey; descending: boolean
  sidebarCollapsed?: boolean; timelineOpen?: boolean; searchResultView?: 'groups' | 'table'
  resultSortKey?: 'relevance' | 'hits'; resultSortDescending?: boolean
  occurrenceSort?: boolean; occurrenceDescending?: boolean
  occurrenceColumnIndex?:number;occurrenceColumnWidth?:number;occurrenceColumnHidden?:boolean
  itemTimeSort?: boolean; itemTimeDescending?: boolean
  itemTimeColumnIndex?: number; itemTimeColumnWidth?: number; itemTimeColumnHidden?: boolean
}
const defaults = (): WebPreferences => ({ version: 1, previewOpen: false, previewWidth: 400, readerFontSize: 18, sidebarCollapsed: false, timelineOpen: true, searchResultView:'table', pageSize: 50,
  resultFontSize: 14, resultLineSpacing: 170,
  hiddenColumns: columns.filter((column) => !column.defaultVisible).map((column) => column.key),
  columnOrder: columns.map((column) => column.key), columnWidths: Object.fromEntries(columns.map((column) => [column.key, column.width])), sortKey: 'id', descending: false })

export const useWorkbenchStore = defineStore('workbench', () => {
  const activeNav = ref<'catalogue' | 'documents' | 'library' | 'settings'>('catalogue')
  const draft = ref<CatalogueQuery>(emptyQuery()); const applied = ref<CatalogueQuery>(emptyQuery())
  const scopeIds = ref<Set<number> | null>(null); const checkedIds = ref(new Set<number>())
  const activeId = ref<number | null>(window.shiliao?null:1)
  const real=ref(Boolean(window.shiliao)),generation=ref(''),libraryPath=ref(''),loading=ref(false),selectionLoading=ref(false)
  const records=ref<Record<number,DemoDocument>>({}),resultIds=ref<number[]>([]),realTotal=ref(0),realTotalHits=ref(0)
  const realPublication=ref<Array<{year:number|null;count?:number}>>([]),realHits=ref(new Map<number,SearchHit[]>()),realTypes=ref<string[]>([]),realTags=ref<string[]>([])
  const editionOccurrences=ref<number|null>(null)
  const realPreviews = ref(new Map<number, HitPreview[]>())
  const hitStatistics=ref(new Map<number,HitStatistics>())
  const serverTotalOccurrences=ref<number|null>(null)
  const statisticsState=ref<'idle'|'running'|'ready'|'paused'|'error'|'limited'|'unsupported'>('idle')
  const statisticsError=ref(''),statisticsCompleted=ref(0),statisticsTotal=ref(0)
  let statisticsIdentity='',statisticsSerial=0,statisticsAbort:AbortController|undefined,lastStatistics:QueryStatistics|undefined
  let resumeBatch: { ids: number[]; cursor: number; sum: number; completed: number } | undefined
  const sortProgress = ref<(CatalogueSortProgress & { key: SortKey }) | null>(null)
  const catalogueError = ref('')
  const pageSizeError = ref('')
  let failedPageSize: WebPreferences['pageSize'] | undefined
  let selectionSerial = 0
  function cancelSelectAll() {
    selectionSerial++
    selectionLoading.value = false
  }
  let receivedCatalogue = false
  let restoreAppliedStatistics: (() => void) | undefined
  function stopStatistics() {
    statisticsSerial++
    statisticsAbort?.abort()
    statisticsAbort = undefined
    if (restoreAppliedStatistics) restoreAppliedStatistics()
    else if (statisticsState.value === 'running') statisticsState.value = 'paused'
  }
  function resetStatistics(status: 'idle' | 'ready' | 'limited' | 'unsupported') {
    hitStatistics.value = new Map()
    serverTotalOccurrences.value = null
    lastStatistics = undefined
    resumeBatch = undefined
    statisticsIdentity = ''
    statisticsCompleted.value = statisticsTotal.value = 0
    statisticsState.value = status
    statisticsError.value = status === 'limited' ? statisticsLimitMessage : ''
  }
  async function fillStatistics(state:QueryStatistics,query:CatalogueQuery,values:Map<number,HitStatistics>,publish:boolean) {
    stopStatistics()
    const serial=++statisticsSerial,controller=new AbortController();statisticsAbort=controller
    if (!publish) {
      // A pending filter or sort borrows the progress display. Its counts
      // belong to a candidate query until the host confirms the result.
      const status = statisticsState.value, error = statisticsError.value
      const completed = statisticsCompleted.value, total = statisticsTotal.value
      const prevServerTotal = serverTotalOccurrences.value
      restoreAppliedStatistics = () => {
        statisticsState.value = status
        statisticsError.value = error
        statisticsCompleted.value = completed
        statisticsTotal.value = total
        serverTotalOccurrences.value = prevServerTotal
        restoreAppliedStatistics = undefined
      }
    }
    statisticsState.value='running';statisticsError.value=''
    for(const [id,value] of Object.entries(state.ready))values.set(Number(id),value)
    if (state.batchMode && Array.isArray(state.pendingIds)) {
      const total = state.totalDocs ?? (Object.keys(state.ready).length + state.pendingIds.length)
      statisticsTotal.value = total
      let completed = state.completedDocs ?? Object.keys(state.ready).length
      let runningTotal = state.completedOccurrences ?? [...values.values()].reduce((sum, item) => sum + item.count, 0)
      statisticsCompleted.value = completed
      const visible = new Set(pageRows.value.map(doc => doc.id))
      // Only published work owns the resumable cursor. A speculative sort
      // must leave this cursor and its matching sum untouched on failure.
      const queue = [
        ...state.pendingIds.filter(id => visible.has(id)),
        ...state.pendingIds.filter(id => !visible.has(id)).sort((a, b) => a - b),
      ]
      if (publish) resumeBatch = { ids: queue, cursor: 0, sum: runningTotal, completed }
      try {
        for (let offset = 0; offset < queue.length; offset += BATCH_SUMMARY_SIZE) {
          if (serial !== statisticsSerial || controller.signal.aborted) return false
          const chunk = queue.slice(offset, offset + BATCH_SUMMARY_SIZE)
          const batch = await readHitBatchSummary({
            generation: generation.value, epoch: state.epoch, queryKey: state.queryKey,
          }, query, chunk, controller.signal)
          if (serial !== statisticsSerial) return false
          let changed = false
          for (const id of chunk) {
            const item = batch.counts[String(id)]!
            if (publish && visible.has(id)) {
              const doc = documentById(id)
              values.set(id, {
                docId: id, documentRevision: doc?.readerRevision, documentUuid: doc?.uuid,
                count: item.count, terms: item.terms, paragraphs: 0, pages: [], matches: true,
              })
              changed = true
            }
            runningTotal += item.count
            completed += 1
          }
          statisticsCompleted.value = completed
          if (publish) resumeBatch = { ids: queue, cursor: offset + chunk.length, sum: runningTotal, completed }
          if (changed) hitStatistics.value = new Map(values)
        }
        if (completed !== total) throw new Error('词次统计尚未完成，请刷新检索。')
        if (publish) {
          resumeBatch = undefined
          serverTotalOccurrences.value = runningTotal
          statisticsState.value = 'ready'
        }
        return true
      } catch (error) {
        if (serial !== statisticsSerial || controller.signal.aborted) return false
        if (!publish) throw error
        statisticsError.value = error instanceof Error ? error.message : String(error)
        statisticsState.value = 'error'
        if (/更新|改变|失效/.test(statisticsError.value)) {
          values.clear(); hitStatistics.value = new Map(); serverTotalOccurrences.value = null
        }
        return false
      } finally {
        if (serial === statisticsSerial) {
          statisticsAbort = undefined
          restoreAppliedStatistics?.()
        }
      }
    }
    statisticsTotal.value=state.documents.length
    statisticsCompleted.value=state.documents.filter(doc=>values.has(doc.id)).length
    const visible=new Set(pageRows.value.map(doc=>doc.id))
    const ordered=[...state.documents].sort((a,b)=>Number(visible.has(b.id))-Number(visible.has(a.id)))
    try {
      for(const doc of ordered) {
        if(serial!==statisticsSerial||controller.signal.aborted)return false
        if(values.has(doc.id))continue
        const result=await readHitAnalysis({generation:generation.value,docId:doc.id,documentUuid:doc.uuid,revision:doc.revision,epoch:state.epoch},query,'summary',0,controller.signal)
        if(serial!==statisticsSerial)return false
        values.set(doc.id,result);statisticsCompleted.value++
        if(publish)hitStatistics.value=new Map(values)
      }
      if (publish) statisticsState.value='ready'
      return true
    } catch(error) {
      if(serial!==statisticsSerial||controller.signal.aborted)return false
      if (!publish) throw error
      statisticsError.value=error instanceof Error?error.message:String(error);statisticsState.value='error'
      if(/更新|改变|失效/.test(statisticsError.value)){values.clear();hitStatistics.value=new Map()}
      return false
    } finally {
      if (serial === statisticsSerial) {
        statisticsAbort = undefined
        restoreAppliedStatistics?.()
      }
    }
  }
  function acceptStatistics(state:QueryStatistics|undefined,query:CatalogueQuery,prepared?:Map<number,HitStatistics>) {
    // Over budget, the host deliberately omits all targets. An empty list is not a finished count.
    if (state?.limited) return resetStatistics('limited')
    if (!state && (realTotal.value === 0 || !queryTextTerms(query).length)) return resetStatistics('ready')
    if (!state || !window.shiliao?.reader) return resetStatistics('unsupported')
    statisticsError.value = ''
    const identity=`${generation.value}:${state.epoch}:${state.queryKey}`
    const values = state.batchMode ? new Map<number, HitStatistics>() :
      prepared ?? (identity === statisticsIdentity ? new Map(hitStatistics.value) : new Map<number, HitStatistics>())
    Object.entries(state.ready).forEach(([id,value])=>values.set(Number(id),value))
    if (state.batchMode && Array.isArray(state.pendingIds)) {
      statisticsIdentity=identity;lastStatistics=state;hitStatistics.value=values
      const total = state.totalDocs ?? (Object.keys(state.ready).length + state.pendingIds.length)
      const completed = state.completedDocs ?? Object.keys(state.ready).length
      statisticsCompleted.value = completed
      statisticsTotal.value = total
      resumeBatch = undefined
      if (state.complete || state.pendingIds.length === 0) {
        serverTotalOccurrences.value = state.totalOccurrences ?? state.completedOccurrences ?? [...values.values()].reduce((sum, item) => sum + item.count, 0)
        statisticsState.value = 'ready'
        return
      }
      serverTotalOccurrences.value = null
      void fillStatistics(state, cloneQuery(query), values, true)
      return
    }
    serverTotalOccurrences.value = null
    const eligible=new Set(state.documents.map(doc=>doc.id))
    for(const id of values.keys())if(!eligible.has(id))values.delete(id)
    statisticsIdentity=identity;lastStatistics=state;hitStatistics.value=values
    statisticsCompleted.value=state.documents.filter(doc=>values.has(doc.id)).length;statisticsTotal.value=state.documents.length
    if(state.complete||statisticsCompleted.value===statisticsTotal.value){statisticsState.value='ready';return}
    void fillStatistics(state,cloneQuery(query),values,true)
  }
  function resumeStatistics(){
    if(!lastStatistics)return
    if (lastStatistics.batchMode) {
      if (!resumeBatch) return
      const { ids, cursor, sum, completed } = resumeBatch
      const resumed: QueryStatistics = {
        ...lastStatistics, completedDocs: completed, completedOccurrences: sum, pendingIds: ids.slice(cursor), ready: {},
      }
      void fillStatistics(resumed,cloneQuery(applied.value),new Map(hitStatistics.value),true)
      return
    }
    void fillStatistics(lastStatistics,cloneQuery(applied.value),new Map(hitStatistics.value),true)
  }
  const totalOccurrences=computed(()=>!real.value?results.value.reduce((sum,doc)=>sum+demoOccurrenceCount(doc,applied.value),0)
    :applied.value.textSource && applied.value.textSource!=='adopted'?editionOccurrences.value
      :statisticsState.value==='ready'?(serverTotalOccurrences.value??[...hitStatistics.value.values()].reduce((sum,value)=>sum+value.count,0)):null)
  function occurrenceCount(id:number):number|null {
    if(applied.value.textSource && applied.value.textSource!=='adopted')return results.value.find(doc=>doc.id===id)?.highestOccurrences??documentById(id)?.highestOccurrences??0
    if(!queryTextTerms(applied.value).length)return 0
    if(!real.value){const doc=documentById(id);return doc?demoOccurrenceCount(doc,applied.value):0}
    return hitStatistics.value.get(id)?.count??null
  }
  function occurrenceDescription(id:number):string {
    const value=hitStatistics.value.get(id)
    return value?value.terms.map(term=>`${term.text}：${term.count}次`).join('；'):'按完整正向检索词统计；相邻重复分别计数，多词合计不代表AND组合数。'
  }
  let requestSerial=0
  const advancedOpen = ref(false); const validationError = ref(''); const validationField = ref('')
  const queryRevision = ref(0); const pageIndex = ref(0); const preferences = ref<WebPreferences>(defaults())
  const results = ref<DemoDocument[]>(window.shiliao?[]:sortDocuments(filterDocuments(applied.value, scopeIds.value), 'id', false))
  const selectionAnchor = ref<number | null>(null); const lastSelectionMessage = ref(''); const messageSequence = ref(0)

  const pageSize = computed(() => preferences.value.pageSize)
  const resultTextStyle = computed(() => {
    const fontSize = preferences.value.resultFontSize ?? 14
    const lineHeight = Math.round(fontSize * (preferences.value.resultLineSpacing ?? 170) / 100)
    return { fontSize: fontSize + 'px', lineHeight: lineHeight + 'px' }
  })
  const total=computed(()=>real.value?realTotal.value:results.value.length)
  const pageCount = computed(() => Math.max(1, Math.ceil(total.value / pageSize.value)))
  const pageRows = computed(() => real.value?results.value:results.value.slice(pageIndex.value * pageSize.value, (pageIndex.value + 1) * pageSize.value))
  const selectedCount = computed(() => checkedIds.value.size)
  const checkedOnPage = computed(() => pageRows.value.filter((doc) => checkedIds.value.has(doc.id)).length)
  const pageCheckState = computed<'none' | 'some' | 'all'>(() => !checkedOnPage.value ? 'none' : checkedOnPage.value === pageRows.value.length ? 'all' : 'some')
  const documentById=(id:number)=>real.value?records.value[id]:demoDocuments.find(doc=>doc.id===id)
  const activeDocument = computed(() => activeId.value===null?null:documentById(activeId.value)??null)
  const appliedChips = computed(() => {
    const chips = querySummary(applied.value)
    for (const [index, condition] of (applied.value.customConditions ?? []).entries()) {
      const field = customFields.value.find(item => item.id === condition.fieldId)
      const value = condition.op === 'range'
        ? [condition.min || '不限', condition.max || '不限'].join(' – ')
        : field?.options.find(item => item.id === condition.value)?.name ?? condition.value
      const op = { contains: '包含', prefix: '开头', eq: '等于', range: '区间' }[condition.op]
      chips.push({ key: 'custom:' + index, label: (field?.name ?? '失效字段') + ' · ' + op + ' ' + value })
    }
    return chips
  })
  const textSearchActive = computed(() => hasTextQuery(applied.value))
  const publicationDocuments = computed(() => real.value?realPublication.value:filterDocuments({ ...applied.value, pubFrom: '', pubTo: '', unknownYearOnly: false }, scopeIds.value))
  const hitMap = computed(() => real.value?realHits.value:new Map<number,SearchHit[]>(results.value.map((doc)=>[doc.id,hitsForDocument(doc,applied.value)])))
  const hitPreviews = computed(() => real.value ? realPreviews.value : new Map<number, HitPreview[]>(results.value.map(doc => [doc.id, hitsForDocument(doc, applied.value).slice(0, 3)])))
  const totalHits=computed(()=>real.value?realTotalHits.value:[...hitMap.value.values()].reduce((sum,hits)=>sum+hits.length,0))
  const typeOptions=computed(()=>real.value?realTypes.value:[...new Set(demoDocuments.map(doc=>doc.type))])
  const tagOptions=computed(()=>real.value?realTags.value:[...new Set(demoDocuments.map(doc=>doc.tag))])
  const draftDirty = computed(() => JSON.stringify(draft.value) !== JSON.stringify(applied.value))
  const customFields = ref<import('../catalogueAdmin').CatalogueField[]>([])
  const hiddenCustom = ref<string[]>([])
  function installFields(fields:import('../catalogueAdmin').CatalogueField[]) {
    customFields.value = fields
    const sort = preferences.value.sortKey
    if (sort.startsWith('custom.') && !fields.some(f => f.active && 'custom.' + f.id === sort)) {
      preferences.value.sortKey = 'id'
      preferences.value.descending = false
    }
    try {hiddenCustom.value=JSON.parse(localStorage.getItem('catalogue-fields:'+libraryPath.value) || '[]')} catch {hiddenCustom.value=[]}
  }
  function resetCustomColumns() {
    hiddenCustom.value = []
    if (customFields.value.length) localStorage.removeItem('catalogue-fields:' + libraryPath.value)
  }
  function toggleCustom(id:string) {
    hiddenCustom.value=hiddenCustom.value.includes(id)?hiddenCustom.value.filter(x=>x!==id):[...hiddenCustom.value,id]
    localStorage.setItem('catalogue-fields:'+libraryPath.value,JSON.stringify(hiddenCustom.value))
  }
  const visibleColumns = computed(() => [...preferences.value.columnOrder.map((key) => columns.find((column) => column.key === key))
    .filter((column): column is typeof columns[number] => Boolean(column) && !preferences.value.hiddenColumns.includes(column!.key) && (!column!.textOnly || textSearchActive.value)),
    ...customFields.value.filter(f=>f.active&&!hiddenCustom.value.includes(f.id)).map(f=>({key:'custom.'+f.id,label:f.name,width:120,minWidth:80,defaultVisible:true,sortKey:('custom.'+f.id) as SortKey}))])
  const batchTargets = computed(() => real.value?[...checkedIds.value].map(id=>records.value[id]).filter(Boolean):demoDocuments.filter((doc) => checkedIds.value.has(doc.id)))

  function registerRecords(rows:DemoDocument[]){for(const row of rows)records.value[row.id]=row}
  function enterContext(isReal:boolean,nextGeneration:string,path:string){
    if(real.value===isReal&&generation.value===nextGeneration)return false
    stopStatistics();resetStatistics('idle')
    sortProgress.value = null
    catalogueError.value = ''
    pageSizeError.value = ''
    failedPageSize = undefined
    cancelSelectAll()
    receivedCatalogue = false
    customFields.value=[];hiddenCustom.value=[]
    editionOccurrences.value=null
    for (const key of Object.keys(preferences.value.columnWidths)) {
      if (key.startsWith('custom.')) delete preferences.value.columnWidths[key]
    }
    if(preferences.value.sortKey.startsWith('custom.'))commitSort('id', false)
    requestSerial++;real.value=isReal;generation.value=nextGeneration;libraryPath.value=path;loading.value=false
    draft.value=emptyQuery();applied.value=emptyQuery();scopeIds.value=null;checkedIds.value=new Set();selectionAnchor.value=null;pageIndex.value=0;activeId.value=null
    records.value={};resultIds.value=[];realTotal.value=0;realTotalHits.value=0;realHits.value=new Map();realPreviews.value=new Map();realPublication.value=[];validationError.value='';validationField.value='';queryRevision.value++
    results.value=isReal?[]:sortDocuments(filterDocuments(applied.value,null),preferences.value.sortKey,preferences.value.descending)
    if(!isReal)activeId.value=results.value[0]?.id??null
    return true
  }
  function commitSort(key: SortKey, descending: boolean) {
    const state = preferences.value
    state.sortKey = key
    state.descending = descending
    state.resultSortKey = key === 'relevance' || key === 'hits' ? key : undefined
    state.resultSortDescending = state.resultSortKey ? descending : undefined
  }
  function stopSort() {
    if (!sortProgress.value) return
    requestSerial++
    stopStatistics()
    if (!receivedCatalogue) catalogueError.value = '已停止读取。原有排序设置已保留。'
    sortProgress.value = null
    loading.value = false
  }
  async function fetchReal(next=cloneQuery(applied.value),scope=scopeIds.value,index=pageIndex.value,newQuery=false,preserveDraft=false,
    { sortKey = preferences.value.sortKey, descending = preferences.value.descending, pageSize: requestedSize }:
      Partial<Pick<WebPreferences, 'sortKey' | 'descending' | 'pageSize'>> = {}) {
    if (!window.shiliao?.catalogue || !generation.value) return false
    const api = window.shiliao.catalogue
    cancelSelectAll()
    failedPageSize = undefined
    pageSizeError.value = ''
    stopStatistics()
    const ticket = ++requestSerial, epoch = generation.value, draftAtStart = JSON.stringify(draft.value)
    const ids = scope === null ? null : [...scope]
    const limit = requestedSize ?? pageSize.value
    const current = () => ticket === requestSerial && epoch === generation.value
    loading.value = true
    validationError.value = catalogueError.value = ''
    sortProgress.value = null
    async function readOrderedPage() {
      let previous: CatalogueSortProgress | undefined
      while (true) {
        const page = await api.query(epoch, next, ids, index * limit, limit, sortKey, descending, true)
        if (!current() || page.generation !== epoch || !page.sortPending) return page
        if (!advancesCatalogueRead(page.sortPending, previous, limit)) {
          throw new Error('排序进度已失效，请刷新全目后重试。')
        }
        previous = page.sortPending
        sortProgress.value = { ...previous, key: sortKey }
      }
    }
    try{
      let response = await readOrderedPage()
      let prepared:Map<number,HitStatistics>|undefined
      for(let attempt=0;response.analysisPending&&attempt<3;attempt++) {
        if(ticket!==requestSerial||epoch!==generation.value)return false
        const pending=unpackStatistics(response.analysisPending, response.ids)!
        if (pending.limited) throw new Error(statisticsLimitMessage)
        prepared=new Map()
        if(!await fillStatistics(pending,next,prepared,false))throw new Error('词次统计已取消，原结果保留。')
        if(ticket!==requestSerial||epoch!==generation.value)return false
        response = await readOrderedPage()
        const attempted = new Set(pending.pendingIds)
        if(response.analysisPending?.epoch===pending.epoch&&response.analysisPending.queryKey===pending.queryKey
          &&(response.analysisPending.batchMode
            ?(response.analysisPending.pendingIds??[]).every(id=>attempted.has(id))
            :response.analysisPending.documents.every(doc=>prepared!.has(doc.id))))
          throw new Error('完整统计超过缓存预算，请圈定文献范围后重试；原结果保留。')
      }
      if(response.analysisPending)throw new Error('统计期间资料持续更新，请稍后刷新检索。')
      if(ticket!==requestSerial||epoch!==generation.value||response.generation!==epoch)return false
      const statistics = unpackStatistics(response.statistics, response.ids)
      // Publish only a completed, current order. Autosave must never pick up a
      // sort that failed, was stopped, or is still checking earlier batches.
      commitSort(sortKey, descending)
      if (requestedSize !== undefined) preferences.value.pageSize = requestedSize
      receivedCatalogue = true
      const oldCount=checkedIds.value.size;results.value=response.rows;registerRecords(response.rows);resultIds.value=response.ids;realTotal.value=response.total;realTotalHits.value=response.totalHits;editionOccurrences.value=response.editionOccurrences??null
      realPublication.value=response.publication;realTypes.value=response.types;realTags.value=response.tags
      realPreviews.value = new Map(Object.entries(response.hits).map(([id, item]) => [Number(id), item.previews ?? (item.pages.length ? [{ pageNo:item.pages[0], label:item.labels[String(item.pages[0])], snippet:item.snippet, segments:item.segments }] : [])]))
      realHits.value=new Map(Object.entries(response.hits).map(([id,item])=>[Number(id),item.pages.map(pageNo=>{
        const preview = realPreviews.value.get(Number(id))?.find(value => value.pageNo === pageNo)
        return {pageNo,text:'',snippet:preview?.snippet??'',segments:preview?.segments,label:item.labels[String(pageNo)]}
      })]))
      applied.value=cloneQuery(next);if(!preserveDraft&&JSON.stringify(draft.value)===draftAtStart)draft.value=cloneQuery(next);scopeIds.value=scope===null?null:new Set(scope);pageIndex.value=index;selectionAnchor.value=null;validationField.value=''
      if(newQuery){checkedIds.value=new Set();queryRevision.value++;activeId.value=response.rows[0]?.id??null;lastSelectionMessage.value=oldCount?`新查询已应用；原 ${oldCount} 部勾选已清空。`:'查询已应用。';messageSequence.value++}
      else if(activeId.value===null||!response.ids.includes(activeId.value))activeId.value=response.rows[0]?.id??null
      acceptStatistics(statistics,next,prepared)
      return true
    } catch (error) {
      if (current()) {
        const message = error instanceof Error ? error.message : String(error)
        const reason = message.includes('sidecar 请求超时：catalogue.query')
          ? '全目查询超时。可重试，或到库管理检查大库索引。' : message
        if (requestedSize !== undefined) {
          failedPageSize = requestedSize
          pageSizeError.value = `每页仍显示 ${pageSize.value} 部。未能改为 ${requestedSize} 部。${reason}`
        } else if (!receivedCatalogue && !newQuery) catalogueError.value = reason
        else validationError.value = reason
        validationField.value = ''
      }
      return false
    } finally {
      if (current()) {
        loading.value = false
        sortProgress.value = null
      }
    }
  }
  const refreshReal=()=>fetchReal(cloneQuery(applied.value),scopeIds.value,pageIndex.value,false,true)

  function execute(next: CatalogueQuery, nextScope: Set<number> | null | undefined = undefined): boolean {
    const candidateScope = nextScope === undefined ? scopeIds.value : nextScope
    try {
      validateQuery(next)
      if(real.value){void fetchReal(cloneQuery(next),candidateScope,0,true);return true}
      const sorted = sortDocuments(filterDocuments(next, candidateScope), preferences.value.sortKey, preferences.value.descending, next)
      const oldCount = checkedIds.value.size
      applied.value = cloneQuery(next); draft.value = cloneQuery(next); scopeIds.value = candidateScope === null ? null : new Set(candidateScope)
      results.value = sorted; checkedIds.value = new Set(); pageIndex.value = 0; selectionAnchor.value = null
      validationError.value = ''; validationField.value = ''; queryRevision.value += 1
      lastSelectionMessage.value = oldCount ? `新查询已应用；原 ${oldCount} 部勾选已清空。` : '查询已应用。'
      messageSequence.value += 1
      return true
    } catch (error) {
      // A later invalid submission still supersedes an earlier pending query.
      // Keep the applied results/checks and do not let that response erase it.
      cancelSelectAll()
      requestSerial++;stopStatistics(); loading.value = false; sortProgress.value = null
      validationError.value = error instanceof Error ? error.message : String(error)
      validationField.value = error instanceof QueryValidationError ? error.field : ''
      return false
    }
  }
  const applyDraft = () => execute(cloneQuery(draft.value))
  async function applyCustomConditions(conditions: NonNullable<CatalogueQuery['customConditions']>) {
    const next = cloneQuery(draft.value)
    next.customConditions = conditions.map(condition => ({ ...condition }))
    try {
      validateQuery(next)
    } catch (error) {
      validationError.value = error instanceof Error ? error.message : String(error)
      return false
    }
    return fetchReal(next, scopeIds.value, 0, true)
  }
  function clearAdvanced() { const next = cloneQuery(applied.value); delete next.customConditions; delete next.textSource; Object.assign(next, { conditions: [], pubFrom: '', pubTo: '', itemTimeFrom: '', itemTimeTo: '', unknownYearOnly: false, isbn: '', docType: '', tag: '', timeFrom: '', timeTo: '', confirmedOnly: false }); execute(next) }
  function refinePublication(patch: Pick<CatalogueQuery, 'pubFrom' | 'pubTo' | 'unknownYearOnly'>) {
    const editing = cloneQuery(draft.value)
    if(real.value){draft.value={...editing,...patch};void fetchReal({...cloneQuery(applied.value),...patch},scopeIds.value,0,true,true);return}
    if (execute({ ...cloneQuery(applied.value), ...patch })) draft.value = { ...editing, ...patch }
  }
  function setPublicationRange(from: string, to: string) { refinePublication({ pubFrom: from, pubTo: to, unknownYearOnly: false }) }
  function setUnknownYearOnly(only: boolean) { refinePublication({ pubFrom: applied.value.pubFrom, pubTo: applied.value.pubTo, unknownYearOnly: only }) }
  const resetQuery = () => {const next=emptyQuery();draft.value=cloneQuery(next);return execute(next)}
  function removeChip(key: string) {
    const next = cloneQuery(applied.value)
    if (key === 'keyword') next.keyword = ''
    else if(key==='textSource')next.textSource='adopted'
    else if (key.startsWith('custom:')) next.customConditions = next.customConditions?.filter((_, i) => i !== Number(key.slice(7)))
    else if(key==='matchUnit')next.matchUnit='page'
    else if (key.startsWith('condition:')) next.conditions = next.conditions.filter((condition) => condition.id !== key.split(':')[1])
    else if (key === 'pubYear') { next.pubFrom = ''; next.pubTo = '' }
    else if (key === 'itemTime') { next.itemTimeFrom = ''; next.itemTimeTo = '' }
    else if (key === 'pageTime') { next.timeFrom = ''; next.timeTo = '' }
    else if (key === 'confirmedOnly') next.confirmedOnly = false
    else if (key === 'unknownYearOnly') next.unknownYearOnly = false
    else if (key === 'isbn' || key === 'docType' || key === 'tag') next[key] = ''
    execute(next)
  }
  const cancelScope = () => execute(cloneQuery(applied.value), null)
  function scopeSelected() { if (!checkedIds.value.size) { validationError.value = '请先勾选要圈定的文献。'; return false } return execute(cloneQuery(draft.value), new Set(checkedIds.value)) }
  function toggleChecked(id: number, pageRow?: number, shift = false) {
    cancelSelectAll()
    const next = new Set(checkedIds.value)
    if (shift && selectionAnchor.value !== null && pageRow !== undefined) { const [start, end] = [selectionAnchor.value, pageRow].sort((a, b) => a - b); pageRows.value.slice(start, end + 1).forEach((doc) => next.add(doc.id)) }
    else { next.has(id) ? next.delete(id) : next.add(id); if (pageRow !== undefined) selectionAnchor.value = pageRow }
    checkedIds.value = next
  }
  function togglePage() {
    cancelSelectAll()
    const next = new Set(checkedIds.value)
    const check = pageCheckState.value !== 'all'
    pageRows.value.forEach(doc => check ? next.add(doc.id) : next.delete(doc.id))
    checkedIds.value = next
  }
  async function selectAllResults() {
    if (!real.value) {
      checkedIds.value = new Set(results.value.map(doc => doc.id))
      selectionAnchor.value = null
      return
    }
    if (!window.shiliao || loading.value || selectionLoading.value) return
    const epoch = generation.value
    const ticket = ++selectionSerial
    const current = () => ticket === selectionSerial && epoch === generation.value
    const ids = [...resultIds.value]
    selectionLoading.value = true
    try {
      for (let offset = 0; offset < ids.length; offset += 100) {
        const batch = ids.slice(offset, offset + 100)
        const response = await window.shiliao.catalogue.records(epoch, batch)
        if (!current()) return
        const received = new Set(response.rows.map(row => row.id))
        if (response.generation !== epoch || batch.some(id => !received.has(id))) {
          throw new Error('部分文献已变化，请刷新全目后重新选择。')
        }
        registerRecords(response.rows)
      }
      checkedIds.value = new Set(ids)
      selectionAnchor.value = null
    } catch (error) {
      if (current()) validationError.value = error instanceof Error ? error.message : String(error)
    } finally {
      if (current()) selectionLoading.value = false
    }
  }
  function clearSelection() {
    cancelSelectAll()
    checkedIds.value = new Set()
    selectionAnchor.value = null
  }
  function setPage(index: number) { const target=Math.max(0, Math.min(pageCount.value - 1,index));if(real.value){void fetchReal(cloneQuery(applied.value),scopeIds.value,target,false,true);return}pageIndex.value=target;selectionAnchor.value=null }
  function setPageSize(size: WebPreferences['pageSize']) {
    if (real.value && generation.value) {
      return fetchReal(cloneQuery(applied.value), scopeIds.value, 0, false, true, { pageSize: size })
    }
    preferences.value.pageSize = size
    pageIndex.value = 0
    selectionAnchor.value = null
  }
  function retryPageSize() {
    if (failedPageSize !== undefined) return setPageSize(failedPageSize)
  }
  function setSort(key: SortKey, descending = key === 'hits' || key === 'occurrences') {
    if (real.value) {
      return fetchReal(cloneQuery(applied.value), scopeIds.value, pageIndex.value, false, true, { sortKey: key, descending })
    }
    commitSort(key, descending)
    results.value = sortDocuments(results.value, key, descending, applied.value)
    return true
  }
  function sortBy(key: SortKey) { setSort(key, preferences.value.sortKey === key ? !preferences.value.descending : key === 'hits'||key==='occurrences') }
  function activate(id: number) { activeId.value = id }
  function updateColumnWidth(key: string, width: number) { const column = visibleColumns.value.find(item => item.key === key) ?? columns.find(item => item.key === key); if (column) preferences.value.columnWidths[key] = Math.max(column.minWidth, Math.min(600, Math.round(width))) }
  function toggleColumn(key: string) { if (key === 'checked' || key === 'title') return; const hidden = new Set(preferences.value.hiddenColumns); hidden.has(key) ? hidden.delete(key) : hidden.add(key); preferences.value.hiddenColumns = [...hidden] }
  function moveColumn(key: string, direction: -1 | 1) { const order = [...preferences.value.columnOrder]; const index = order.indexOf(key); const target = index + direction; if (index <= 0 || target <= 0 || target >= order.length) return; [order[index], order[target]] = [order[target], order[index]]; preferences.value.columnOrder = order }
  function hydratePreferences(saved: Partial<WebPreferences>) {
    // Early workspaces stored just the panel/sidebar flags. An absent or
    // malformed column list must not prevent the independent layout loading.
    const base = defaults()
    const known = new Set(base.columnOrder)
    const keys = (values: string[] | undefined, fallback: string[]) =>
      Array.isArray(values) ? [...new Set(values.filter(key => known.has(key)))] : fallback
    const order = keys(saved.columnOrder, base.columnOrder)
    for (const key of base.columnOrder) {
      if (key !== 'occurrences' && key !== 'itemTime' && !order.includes(key)) order.push(key)
    }
    const widths = { ...base.columnWidths }
    for (const [key, width] of Object.entries(saved.columnWidths ?? {})) {
      if (known.has(key) && Number.isFinite(width) && width >= 40 && width <= 600) widths[key] = width
    }
    const valid = (n: number | undefined, min: number, max: number, fallback: number) =>
      typeof n === 'number' && Number.isInteger(n) && n >= min && n <= max ? n : fallback
    const knownSort = typeof saved.sortKey === 'string' && (saved.sortKey === 'relevance' || columns.some(c => c.sortKey === saved.sortKey))
    const input: WebPreferences = { ...base, ...saved, version: 1,
      columnOrder: order, hiddenColumns: keys(saved.hiddenColumns, base.hiddenColumns),
      columnWidths: widths, pageSize: saved.pageSize === 20 || saved.pageSize === 100 ? saved.pageSize : 50,
      sortKey: knownSort && saved.sortKey ? saved.sortKey : base.sortKey,
      descending: knownSort && saved.descending === true,
      resultFontSize: valid(saved.resultFontSize, 12, 22, 14),
      resultLineSpacing: valid(saved.resultLineSpacing, 130, 240, 170) }
    const resultSort = input.resultSortKey === 'relevance' || input.resultSortKey === 'hits' ? input.resultSortKey : undefined
    if(!order.includes('occurrences'))order.splice(Number.isInteger(input.occurrenceColumnIndex)?Math.max(1,Math.min(order.length,input.occurrenceColumnIndex!)):Math.max(2,order.indexOf('hits')+1),0,'occurrences')
    if(!order.includes('itemTime'))order.splice(Number.isInteger(input.itemTimeColumnIndex)?Math.max(1,Math.min(order.length,input.itemTimeColumnIndex!)):(order.indexOf('year')>=0?order.indexOf('year')+1:order.length),0,'itemTime')
    const hidden=[...input.hiddenColumns.filter(key=>key!=='occurrences'&&key!=='itemTime'),...((input.occurrenceColumnHidden??input.hiddenColumns.includes('occurrences'))?['occurrences']:[]),...((input.itemTimeColumnHidden??input.hiddenColumns.includes('itemTime'))?['itemTime']:[])]
    preferences.value = { ...input, hiddenColumns: hidden, searchResultView: 'table', previewOpen: false,
      sortKey: input.itemTimeSort === true ? 'itemTime' : input.occurrenceSort === true ? 'occurrences' : resultSort ?? input.sortKey,
      descending: input.itemTimeSort === true ? input.itemTimeDescending === true
        : input.occurrenceSort === true ? input.occurrenceDescending === true
          : resultSort ? input.resultSortDescending === true : input.descending,
      columnWidths: { ...widths,
        occurrences: valid(input.occurrenceColumnWidth, 96, 600, widths.occurrences),
        itemTime: valid(input.itemTimeColumnWidth, 88, 600, widths.itemTime),
      },
    }
    if(!real.value)results.value = sortDocuments(filterDocuments(applied.value, scopeIds.value), preferences.value.sortKey, preferences.value.descending, applied.value)
  }
  function preferencePayload(): WebPreferences {
    const resultSort = preferences.value.sortKey === 'relevance' || preferences.value.sortKey === 'hits' ? preferences.value.sortKey : undefined
    const occurrenceSort=preferences.value.sortKey==='occurrences'
    const itemTimeSort=preferences.value.sortKey==='itemTime'
    const widths={...preferences.value.columnWidths};delete widths.occurrences;delete widths.itemTime
    for (const key of Object.keys(widths)) {
      if (key.startsWith('custom.')) delete widths[key]
    }
    return { ...preferences.value, occurrenceSort,occurrenceColumnIndex:preferences.value.columnOrder.indexOf('occurrences'),occurrenceColumnWidth:preferences.value.columnWidths.occurrences,occurrenceColumnHidden:preferences.value.hiddenColumns.includes('occurrences'),occurrenceDescending:occurrenceSort?preferences.value.descending:undefined,
      itemTimeSort,itemTimeColumnIndex:preferences.value.columnOrder.indexOf('itemTime'),itemTimeColumnWidth:preferences.value.columnWidths.itemTime,itemTimeColumnHidden:preferences.value.hiddenColumns.includes('itemTime'),itemTimeDescending:itemTimeSort?preferences.value.descending:undefined,
      searchResultView:'table', previewOpen:false, sortKey:resultSort||occurrenceSort||itemTimeSort||preferences.value.sortKey.startsWith('custom.')?'id':preferences.value.sortKey, descending:resultSort||occurrenceSort||itemTimeSort||preferences.value.sortKey.startsWith('custom.')?false:preferences.value.descending,
      resultSortKey:resultSort, resultSortDescending:resultSort?preferences.value.descending:undefined,
      hiddenColumns: preferences.value.hiddenColumns.filter(key=>key!=='occurrences'&&key!=='itemTime'), columnOrder: preferences.value.columnOrder.filter(key=>key!=='occurrences'&&key!=='itemTime'), columnWidths: widths }
  }

  return { customFields,hiddenCustom,installFields,toggleCustom,resetCustomColumns,real,generation,libraryPath,loading,selectionLoading,total,totalHits,typeOptions,tagOptions,documentById,registerRecords,enterContext,refreshReal,activeNav, draft, applied, scopeIds, checkedIds, activeId,
    advancedOpen, validationError, validationField, queryRevision, pageIndex, preferences, resultTextStyle, results, pageRows,
    pageSize, pageCount, selectedCount, checkedOnPage, pageCheckState, activeDocument,
    appliedChips, textSearchActive, publicationDocuments, hitMap, hitPreviews, draftDirty, visibleColumns, batchTargets, lastSelectionMessage, messageSequence, applyDraft, applyCustomConditions, clearAdvanced, resetQuery, setPublicationRange, setUnknownYearOnly,
    resultIds, scopeOcr: (ids: number[]) => fetchReal(cloneQuery(applied.value), new Set(ids), 0, true, true),
    removeChip, cancelScope, scopeSelected, focusDocument: (id:number) => execute(emptyQuery(),new Set([id])), toggleChecked, togglePage, selectAllResults, clearSelection, setPage,
    setPageSize, pageSizeError, retryPageSize, sortBy, setSort, stopSort, sortProgress, catalogueError, activate,
    hitStatistics,statisticsState,statisticsError,statisticsCompleted,statisticsTotal,totalOccurrences,occurrenceCount,occurrenceDescription,stopStatistics,resumeStatistics,
    updateColumnWidth, toggleColumn, moveColumn, hydratePreferences, preferencePayload }
})
