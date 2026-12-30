import { QueryClient } from '@tanstack/vue-query'
import { cloneQuery, emptyQuery, type CatalogueQuery } from './domain/catalogue'
import type { ReaderPageResponse, ReaderOperation, TextRange } from '../electron/reader-contracts'

export const readerQueryClient = new QueryClient({ defaultOptions: { queries: {
  networkMode: 'always', retry: false, staleTime: 30_000, gcTime: 300_000,
  refetchOnWindowFocus: false, refetchOnReconnect: false,
} } })

export function readerCall<T = any>(operation: ReaderOperation, params: Record<string, unknown>, requestId?: string): Promise<T> {
  if (!window.shiliao?.reader) return Promise.reject(new Error('当前宿主尚未提供新版阅览接口。'))
  return window.shiliao.reader.request<T>(operation, params, requestId)
}
export function readerError(reason: unknown): string {
  const value = reason instanceof Error ? reason.message : String(reason)
  return value.replace(/^Error invoking remote method '[^']+':\s*(?:Error:\s*)?/, '').replace(/^Error:\s*/, '')
}

export interface PageTarget { generation: string; docId: number; page: number; documentUuid?: string }
export interface ReaderPage { meta: ReaderPageResponse; text: string }
const users = new Map<string, number>()
let activePrefetch: { target: string; lease: { release(): void } } | undefined
let queuedPrefetch: PageTarget | undefined
const snapshotBytes = new WeakMap<ReaderPage, number>()
function bytesOf(value: ReaderPage) {
  const previous = snapshotBytes.get(value)
  if (previous !== undefined) return previous
  const bytes = new TextEncoder().encode(value.text).byteLength
  snapshotBytes.set(value, bytes)
  return bytes
}
let running = 0
const waiting: Array<{ run: () => void; signal: AbortSignal; reject: (error: Error) => void; priority: boolean }> = []
const abortError = () => new DOMException('已切换阅览目标', 'AbortError')
const keyOf = (target: PageTarget) => ['reader-page', target.generation, target.docId, target.page, target.documentUuid || ''] as const
const keyString = (target: PageTarget) => JSON.stringify(keyOf(target))
const metadataPublications = new Map<string, { revision: number; uuid?: string; title: string; pages: number }>()
const publicationKey = (generation: string, docId: number) => `${generation}:${docId}`
export function publishReaderMetadata(generation: string, document: { id: number; uuid?: string; title: string; pages: number }) {
  const key = publicationKey(generation, document.id), previous = metadataPublications.get(key)
  const publication = { revision: (previous?.revision || 0) + 1, uuid: document.uuid, title: document.title, pages: document.pages }
  metadataPublications.set(key, publication)
  while (metadataPublications.size > 512) metadataPublications.delete(metadataPublications.keys().next().value!)
  readerQueryClient.setQueriesData<ReaderPage>({ queryKey: ['reader-page', generation, document.id] }, data => !data || (document.uuid && data.meta.documentUuid !== document.uuid) ? data : ({
    text: data.text, meta: { ...data.meta, doc: { ...data.meta.doc, title: publication.title, pages: publication.pages } },
  }))
}

function drain() {
  while (running < 2 && waiting.length) {
    const item = waiting.shift()!
    if (item.signal.aborted) { item.reject(abortError()); continue }
    item.run()
  }
}
function scheduled<T>(operation: () => Promise<T>, signal: AbortSignal, priority: boolean): Promise<T> {
  return new Promise((resolve, reject) => {
    const item = { signal, reject, priority, run: () => {
      running += 1
      operation().then(resolve, reject).finally(() => { running -= 1; drain() })
    } }
    if (priority) waiting.splice(waiting.findIndex(entry => !entry.priority) < 0 ? waiting.length : waiting.findIndex(entry => !entry.priority), 0, item)
    else waiting.push(item)
    signal.addEventListener('abort', () => {
      const index = waiting.indexOf(item)
      if (index >= 0) { waiting.splice(index, 1); reject(abortError()) }
    }, { once: true })
    drain()
  })
}

async function readPage(target: PageTarget, signal: AbortSignal): Promise<ReaderPage> {
  const publicationBefore = metadataPublications.get(publicationKey(target.generation, target.docId))?.revision || 0
  let offset = 0, version: string | undefined, meta: ReaderPageResponse | undefined
  const chunks: string[] = []
  do {
    if (signal.aborted) throw abortError()
    const requestId = crypto.randomUUID()
    const cancel = () => { void window.shiliao?.reader?.cancel(requestId).catch(() => {}) }
    signal.addEventListener('abort', cancel, { once: true })
    let result: ReaderPageResponse
    try {
      result = await readerCall<ReaderPageResponse>('page', { generation: target.generation,
        doc_id: target.docId, page: target.page, query: emptyQuery(), offset, version }, requestId)
    } finally { signal.removeEventListener('abort', cancel) }
    if (signal.aborted) throw abortError()
    if (result.generation !== target.generation || result.doc.id !== target.docId || result.page !== target.page || (target.documentUuid && result.documentUuid !== target.documentUuid) || (version && version !== result.textVersion)
      || (meta && (meta.pageUuid !== result.pageUuid || meta.documentUuid !== result.documentUuid || meta.libraryUuid !== result.libraryUuid || meta.totalChars !== result.totalChars))) throw new Error('正文版本或阅览目标已改变，请重新载入。')
    if (result.nextOffset <= offset && result.totalChars > offset) throw new Error('正文读取未前进，已停止以避免重复请求。')
    chunks.push(result.segments.map(segment => segment.text).join(''))
    meta = result; version = result.textVersion; offset = result.nextOffset
  } while (offset < meta.totalChars)
  const publication = metadataPublications.get(publicationKey(target.generation, target.docId))
  if (publication && publication.revision !== publicationBefore && (!publication.uuid || publication.uuid === meta.documentUuid)) {
    meta = { ...meta, doc: { ...meta.doc, title: publication.title, pages: publication.pages } }
  }
  return { meta, text: chunks.join('') }
}

function trimCache() {
  const queries = readerQueryClient.getQueryCache().findAll({ queryKey: ['reader-page'] })
    .filter(query => query.state.data).sort((a, b) => a.state.dataUpdatedAt - b.state.dataUpdatedAt)
  let bytes = queries.reduce((sum, query) => sum + bytesOf(query.state.data as ReaderPage), 0)
  let count = queries.length
  for (const query of queries) {
    if (count <= 100 && bytes <= 64 * 1024 * 1024) break
    // Views retain their own immutable snapshot; removing a cache entry does not alter a draft.
    bytes -= bytesOf(query.state.data as ReaderPage); count -= 1
    readerQueryClient.removeQueries({ queryKey: query.queryKey, exact: true })
  }
}

export function acquireReaderPage(target: PageTarget, priority = true) {
  const key = keyOf(target), id = keyString(target)
  users.set(id, (users.get(id) || 0) + 1)
  if (priority && activePrefetch) {
    const background = activePrefetch
    activePrefetch = undefined; queuedPrefetch = undefined
    // Retain this foreground user first: promotion of the same page must not cancel it.
    background.lease.release()
  }
  let released = false
  const promise = readerQueryClient.fetchQuery<ReaderPage>({ queryKey: key,
    queryFn: ({ signal }) => scheduled(() => readPage(target, signal), signal, priority),
  }).then(result => { trimCache(); return result })
  return { promise, release() {
    if (released) return
    released = true
    const remaining = (users.get(id) || 1) - 1
    if (remaining) users.set(id, remaining)
    else { users.delete(id); void readerQueryClient.cancelQueries({ queryKey: key, exact: true }) }
  } }
}

export async function prefetchReaderPage(target: PageTarget) {
  if (activePrefetch) { queuedPrefetch = target; return }
  const lease = acquireReaderPage(target, false)
  const job = { target: keyString(target), lease }
  activePrefetch = job
  try { await lease.promise } catch { /* Opportunistic prefetch never becomes a visible error. */ }
  finally {
    lease.release()
    if (activePrefetch === job) {
      activePrefetch = undefined
      const next = queuedPrefetch; queuedPrefetch = undefined
      if (next && keyString(next) !== job.target) void prefetchReaderPage(next)
    }
  }
}

export function invalidateReaderPages(generation: string, docId?: number, page?: number) {
  return readerQueryClient.invalidateQueries({ predicate: query => query.queryKey[0] === 'reader-page'
    && query.queryKey[1] === generation && (docId === undefined || query.queryKey[2] === docId)
    && (page === undefined || query.queryKey[3] === page) })
}

export async function readHitRanges(target: PageTarget, query: CatalogueQuery, version: string, signal: AbortSignal,options?:{pages?:number[];onLimit?:(shown:number,total:number)=>void}): Promise<TextRange[]> {
  if (!query.keyword && !query.conditions?.some(condition => condition.value?.trim())) return []
  const ranges: TextRange[] = []
  if(query.matchUnit==='paragraph') {
    if(options?.pages&&!options.pages.includes(target.page))return []
    let offset=0,total=0
    do {
      if(signal.aborted)throw abortError()
      const requestId=crypto.randomUUID(),cancel=()=>{void window.shiliao?.reader?.cancel(requestId).catch(()=>{})}
      signal.addEventListener('abort',cancel,{once:true})
      try {
        const result=await scheduled(()=>readerCall<{rows:TextRange[];nextOffset:number;total:number;textVersion:string}>('hit-analysis',{
          generation:target.generation,doc_id:target.docId,document_uuid:target.documentUuid,query:cloneQuery(query),pages:[target.page],operation:'ranges',version,offset,limit:1000},requestId),signal,true)
        if(result.textVersion!==version)throw new Error('命中正文版本已改变。')
        ranges.push(...result.rows);total=result.total
        if(result.nextOffset<=offset&&offset<total)throw new Error('同段命中读取未前进。')
        offset=result.nextOffset
      } finally {signal.removeEventListener('abort',cancel)}
    } while(offset<total&&ranges.length<5000)
    if(offset<total)options?.onLimit?.(ranges.length,total)
    return ranges
  }
  let offset = 0, total = 0
  do {
    if (signal.aborted) throw abortError()
    const requestId = crypto.randomUUID(), cancel = () => { void window.shiliao?.reader?.cancel(requestId).catch(() => {}) }
    signal.addEventListener('abort', cancel, { once: true })
    let result: ReaderPageResponse
    try { result = await scheduled(() => readerCall<ReaderPageResponse>('page', {
      generation: target.generation, doc_id: target.docId, page: target.page, query, offset, version,
    }, requestId), signal, true) } finally { signal.removeEventListener('abort', cancel) }
    if (result.textVersion !== version) throw new Error('命中正文版本已改变。')
    let position = offset
    for (const segment of result.segments) {
      const length = Array.from(segment.text).length
      if (segment.hit) ranges.push({ start: position, end: position + length })
      position += length
    }
    total = result.totalChars
    if (result.nextOffset <= offset && total > offset) throw new Error('命中读取未前进。')
    offset = result.nextOffset
  } while (offset < total)
  return ranges
}

const flushers = new Map<string, () => Promise<void>>()
export function registerReaderFlusher(id: string, flush: () => Promise<void>) {
  flushers.set(id, flush)
  return () => flushers.delete(id)
}
export async function flushReaderDrafts(ids?: readonly string[]) {
  const selected = ids ? ids.flatMap(id => { const flush = flushers.get(id); return flush ? [flush] : [] }) : [...flushers.values()]
  await Promise.all(selected.map(flush => flush()))
}
