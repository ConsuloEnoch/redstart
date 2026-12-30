import { cloneQuery, demoDocuments, demoMatchedBlocks, hitsForDocument, queryTextTerms, type CatalogueQuery } from './domain/catalogue'
import { readerCall } from './readerData'
import type { TextRange } from '../electron/reader-contracts'

export interface HitStatistics {
  epoch?:string; queryKey?:string
  termRefs?: Array<[number,number]>
  docId:number; documentUuid?:string; libraryUuid?:string; documentRevision?:number
  count:number; terms:Array<{text:string;count:number}>; paragraphs:number; pages:number[]; matches:boolean
}
export interface StatisticsDocument { id:number; uuid?:string; revision:number }
export interface QueryStatistics {
  epoch:string; queryKey:string; documents:StatisticsDocument[]; ready:Record<string,HitStatistics>
  complete:boolean; limited:boolean; totalOccurrences:number|null
  batchMode?:boolean; totalDocs?:number; completedDocs?:number; completedOccurrences?:number; pendingIds?:number[]
  pendingMask?:string; termTable?:string[]
}
export interface BatchSummaryResponse {
  epoch?:string; queryKey?:string; generation?:string
  termTable?:string[]
  counts:Record<string,Pick<HitStatistics,'count'|'terms'|'termRefs'>>
}

function resolveTerms(item: Pick<HitStatistics, 'terms'|'termRefs'>, table?: string[]) {
  if (!item.termRefs) return item.terms
  return item.termRefs.map(([index, count]) => {
    const text = table?.[index]
    if (typeof text !== 'string' || !Number.isSafeInteger(count) || count < 0) throw new Error('词次明细无效，请刷新检索。')
    return { text, count }
  })
}

export function unpackStatistics(state: QueryStatistics | undefined, ids: number[]) {
  if (!state?.batchMode) return state
  let pendingIds = state.pendingIds
  if (state.pendingMask !== undefined) {
    const mask = atob(state.pendingMask)
    if (mask.length !== Math.ceil(ids.length / 8)) throw new Error('词次范围已改变，请刷新检索。')
    pendingIds = ids.filter((_id, index) => mask.charCodeAt(index >> 3) & (1 << (index & 7)))
  }
  const ready = Object.fromEntries(Object.entries(state.ready).map(([id, item]) =>
    [id, { ...item, terms: resolveTerms(item, state.termTable) }]))
  if (!pendingIds || (state.completedDocs ?? Object.keys(ready).length) + pendingIds.length !== (state.totalDocs ?? ids.length)) {
    throw new Error('词次范围不完整，请刷新检索。')
  }
  return { ...state, ready, pendingIds }
}
export interface HitSection {
  id:string; pageNo:number; pageId:number; pageUuid?:string; label?:string|null; textVersion:string
  from:number; to:number; number:number; path:string[]; kind:string; count:number; terms:Record<string,number>
  range:TextRange; snippet:string; segments:Array<{text:string;hit:boolean}>
}
export interface SectionResponse extends HitStatistics { rows:HitSection[]; offset:number; nextOffset:number; total:number }
export interface OccurrenceResponse extends HitStatistics {rows:Array<{range:TextRange;term:string;index:number}>;offset:number;nextOffset:number;total:number;pageNo:number;pageId:number;pageUuid?:string;textVersion:string;unitId:string}
export interface HitJump {page:number;range:TextRange;textVersion:string;unitId:string;index:number}
export interface StatisticsTarget {
  generation:string; docId:number; documentUuid?:string; libraryUuid?:string; revision?:number; epoch?:string; pages?:number[]
}
let analysisTail:Promise<void>=Promise.resolve()
async function analysisSlot<T>(operation:()=>Promise<T>,signal?:AbortSignal):Promise<T> {
  const before=analysisTail
  let release!:()=>void
  analysisTail=new Promise<void>(resolve=>{release=resolve})
  try {
    await before
    if(signal?.aborted)throw new DOMException('词次读取已取消','AbortError')
    return await operation()
  } finally {release()}
}

export async function readHitAnalysis<T extends HitStatistics = HitStatistics>(target:StatisticsTarget,query:CatalogueQuery,
  operation:'summary'|'sections'|'occurrences'='summary',offset=0,signal?:AbortSignal,unitId?:string,limit=20):Promise<T> {
  if(signal?.aborted)throw new DOMException('词次读取已取消','AbortError')
  if(!window.shiliao) return demoAnalysis(target.docId,query,operation,offset,unitId,limit) as T
  if(!window.shiliao.reader)throw new Error('当前宿主暂不支持词次和段落定位。')
  const requestId=crypto.randomUUID()
  let rejectAbort:(()=>void)|undefined,started=false
  const cancel=()=>{if(started)void window.shiliao?.reader?.cancel(requestId).catch(()=>{});rejectAbort?.()}
  signal?.addEventListener('abort',cancel,{once:true})
  try {
    const payload={generation:target.generation,doc_id:target.docId,
      document_uuid:target.documentUuid,library_uuid:target.libraryUuid,document_revision:target.revision,epoch:target.epoch,
      pages:target.pages?[...target.pages]:undefined,query:cloneQuery(query),operation,offset,limit,unit_id:unitId}
    const response=await analysisSlot(()=>new Promise<T>((resolve,reject)=>{
      rejectAbort=()=>reject(new DOMException('词次读取已取消','AbortError'))
      if(signal?.aborted){rejectAbort();return}
      started=true
      readerCall<T>('hit-analysis',payload,requestId).then(resolve,reject)
    }),signal)
    if(signal?.aborted)throw new DOMException('词次读取已取消','AbortError')
    if(response.docId!==target.docId||target.documentUuid&&response.documentUuid!==target.documentUuid
      ||target.libraryUuid&&response.libraryUuid!==target.libraryUuid||target.revision!==undefined&&response.documentRevision!==target.revision
      ||!Number.isSafeInteger(response.count)||response.count<0)
      throw new Error('词次所属资料或响应已改变，请刷新检索。')
    return response
  } finally {signal?.removeEventListener('abort',cancel)}
}

export async function readHitBatchSummary(
  target:{generation:string;epoch?:string;queryKey?:string},
  query:CatalogueQuery,
  docIds:number[],
  signal?:AbortSignal,
):Promise<BatchSummaryResponse> {
  if(signal?.aborted)throw new DOMException('词次读取已取消','AbortError')
  if(!window.shiliao?.reader)throw new Error('当前宿主暂不支持词次和段落定位。')
  const requestId=crypto.randomUUID()
  let rejectAbort:(()=>void)|undefined,started=false
  const cancel=()=>{if(started)void window.shiliao?.reader?.cancel(requestId).catch(()=>{});rejectAbort?.()}
  signal?.addEventListener('abort',cancel,{once:true})
  try {
    const payload={generation:target.generation,epoch:target.epoch,query:cloneQuery(query),operation:'batch-summary',doc_ids:[...docIds]}
    const response=await analysisSlot(()=>new Promise<BatchSummaryResponse>((resolve,reject)=>{
      rejectAbort=()=>reject(new DOMException('词次读取已取消','AbortError'))
      if(signal?.aborted){rejectAbort();return}
      started=true
      readerCall<BatchSummaryResponse>('hit-analysis',payload,requestId).then(resolve,reject)
    }),signal)
    if(signal?.aborted)throw new DOMException('词次读取已取消','AbortError')
    if(!response||typeof response.counts!=='object'||response.counts===null)
      throw new Error('批量词次响应格式无效，请刷新检索。')
    if ((response.epoch !== undefined && response.epoch !== target.epoch) ||
        (response.generation !== undefined && response.generation !== target.generation) ||
        (response.queryKey !== undefined && target.queryKey !== undefined && response.queryKey !== target.queryKey)) {
      throw new Error('词次快照已改变，请刷新检索。')
    }
    for (const id of docIds) {
      const item = response.counts[String(id)]
      if (!item || !Number.isSafeInteger(item.count) || item.count < 0) throw new Error('批量词次响应不完整，请刷新检索。')
      item.terms = resolveTerms(item, response.termTable)
    }
    return response
  } finally {signal?.removeEventListener('abort',cancel)}
}

export function demoAnalysis(docId:number,query:CatalogueQuery,operation:'summary'|'sections'|'occurrences'='summary',offset=0,unitId?:string,limit=20):HitStatistics|SectionResponse|OccurrenceResponse {
  const doc=demoDocuments.find(item=>item.id===docId)
  const terms=queryTextTerms(query)
  const totals=new Map(terms.map(text=>[text,0]))
  const rows:HitSection[]=[]
  for(const page of doc?hitsForDocument(doc,query):[]) {
    for(const [number,block] of demoMatchedBlocks(doc!,query,page).entries()) {
      const counts:Record<string,number>={};let first=-1,firstLength=0
      for(const term of terms) {
        const needle=term.toLocaleLowerCase('zh-CN'),text=block.text.toLocaleLowerCase('zh-CN')
        let index=0,count=0
        while(needle&&(index=text.indexOf(needle,index))>=0){if(first<0||index<first){first=index;firstLength=term.length}count++;index+=needle.length}
        counts[term]=count;totals.set(term,(totals.get(term)||0)+count)
      }
      const count=Object.values(counts).reduce((sum,value)=>sum+value,0)
      if(count) {
        const from=Array.from(page.text.slice(0,block.from)).length,start=from+Array.from(block.text.slice(0,first)).length
        const left=Math.max(0,first-32),right=Math.min(block.text.length,first+112),snippet=block.text.slice(left,right).replace(/\n/gu,' ')
        rows.push({id:`demo-${page.pageNo}-${block.from}`,pageNo:page.pageNo,pageId:page.pageNo,textVersion:'demo',from,to:from+Array.from(block.text).length,
          number:number+1,path:block.path,kind:'paragraph',count,terms:counts,range:{start,end:start+Array.from(block.text.slice(first,first+firstLength)).length},snippet,segments:[{text:snippet,hit:false}]})
      }
    }
  }
  const summary:HitStatistics={docId,count:[...totals.values()].reduce((sum,value)=>sum+value,0),terms:[...totals].map(([text,count])=>({text,count})),
    paragraphs:rows.length,pages:[...new Set(rows.map(row=>row.pageNo))],matches:Boolean(doc)}
  if(operation==='occurrences') {
    const unit=rows.find(row=>row.id===unitId),page=unit&&doc?.searchPages.find(item=>item.pageNo===unit.pageNo)
    if(!unit||!page)throw new Error('命中段落已改变。')
    const text=Array.from(page.text).slice(unit.from,unit.to).join(''),values:Array<{range:TextRange;term:string;index:number}>=[]
    for(const term of terms)for(let at=0;term&&(at=text.toLocaleLowerCase('zh-CN').indexOf(term.toLocaleLowerCase('zh-CN'),at))>=0;at+=term.length) {
      const start=unit.from+Array.from(text.slice(0,at)).length
      values.push({range:{start,end:start+Array.from(term).length},term,index:0})
    }
    values.sort((a,b)=>a.range.start-b.range.start||a.range.end-b.range.end).forEach((value,index)=>{value.index=index})
    return {...summary,rows:values.slice(offset,offset+20),offset,nextOffset:Math.min(values.length,offset+20),total:values.length,pageNo:unit.pageNo,pageId:unit.pageId,textVersion:'demo',unitId:unit.id}
  }
  return operation==='summary'?summary:{...summary,rows:rows.slice(offset,offset+limit),offset,nextOffset:Math.min(rows.length,offset+limit),total:rows.length}
}
