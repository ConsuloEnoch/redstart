import { beforeEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { cloneQuery, columns, demoDocuments, emptyQuery, filterDocuments, hitsForDocument, QueryValidationError, sortDocuments } from './catalogue'
import { useWorkbenchStore } from '../stores/workbench'
import { publicationDistribution } from './timeline'

beforeEach(() => setActivePinia(createPinia()))

describe('synthetic catalogue domain', () => {
  it('keeps fields and does not collapse empty scope into full library', () => {
    expect(columns.map((column) => column.key)).toEqual(['checked','title','hits','occurrences','hitPages','hitSnippet','author','publisher','place','type','year','itemTime','pages','ocr','vector','tag','archive','identifier','isbn','id'])
    expect(filterDocuments(emptyQuery(), null)).toHaveLength(123)
    expect(filterDocuments(emptyQuery(), new Set())).toHaveLength(0)
  })
  it('intersects keyword, metadata, year and fixed range', () => {
    const query=emptyQuery(); query.keyword='铁路'; query.conditions=[{id:'one',field:'place',op:'eq',value:'上海'}]; query.pubFrom='1930'; query.pubTo='1938'
    const rows=filterDocuments(query,new Set(demoDocuments.filter((doc)=>doc.id<100).map((doc)=>doc.id)))
    expect(rows.length).toBeGreaterThan(0); expect(rows.every((doc)=>doc.place==='上海'&&doc.year>=1930&&doc.year<=1938&&doc.body.includes('铁路'))).toBe(true)
  })
  it('supports every field operation and rejects invalid input', () => {
    for (const op of ['contains','not','eq','prefix'] as const) { const query=emptyQuery(); query.conditions=[{id:op,field:'archive',op,value:op==='eq'?'演示馆藏 1':op==='not'?'不存在':'演示'}]; expect(filterDocuments(query,null).length).toBeGreaterThan(0) }
    const invalid=emptyQuery(); invalid.pubFrom='1940'; invalid.pubTo='1930'; expect(()=>filterDocuments(invalid,null)).toThrow(QueryValidationError)
  })
  it('parses operators directly in the search expression', () => {
    const query=emptyQuery(); query.keyword='铁路 NEAR/2 建设'
    expect(filterDocuments(query,null).length).toBeGreaterThan(0)
    query.keyword='铁路 NEAR/2 地方经济'
    expect(filterDocuments(query,null)).toHaveLength(0)
    query.keyword='铁路 AND 地方经济'; expect(filterDocuments(query,null).length).toBeGreaterThan(0)
    query.keyword='铁路 OR 教育'; expect(filterDocuments(query,null).length).toBeGreaterThan(31)
  })
  it('supports full-text as an advanced field and returns page-level hits', () => { const query=emptyQuery();query.conditions=[{id:'full',field:'fulltext',op:'contains',value:'人物活动'}];const rows=filterDocuments(query,null);expect(rows).toHaveLength(123);expect(rows[0].searchPages.some((page)=>page.text.includes('人物活动'))).toBe(true) })
  it('derives variable hit counts from every synthetic page instead of a fixed sample',()=>{const query=emptyQuery();query.keyword='铁路 AND 地方经济';const rows=filterDocuments(query,null);expect(hitsForDocument(rows[0],query)).toHaveLength(21);expect(hitsForDocument(rows[1],query)).toHaveLength(45)})
  it('sorts the whole result with stable id tie-breaker', () => {
    const rows=sortDocuments(demoDocuments.slice(0,40),'year',true); expect(rows[0].year).toBeGreaterThanOrEqual(rows.at(-1)!.year)
  })
  it('combines metadata and page text with AND/NOT precedence over OR', () => {
    const query = emptyQuery(); query.keywordField = 'title'; query.keyword = '铁路'
    query.conditions = [{id:'b', field:'title', op:'contains', value:'教育', junction:'OR'}, {id:'c', field:'place', op:'eq', value:'上海', junction:'AND'}]
    const rows = filterDocuments(query, null)
    expect(rows.map((doc) => doc.id)).toEqual(demoDocuments.filter((doc) => doc.title.includes('铁路') || doc.title.includes('教育') && doc.place === '上海').map((doc) => doc.id))
    query.conditions[0].junction = 'AND'
    expect(filterDocuments(query, null)).toHaveLength(0)
  })
  it('NOT fulltext excludes a document even when some other pages lack the term', () => {
    const query = emptyQuery(); query.conditions = [{id:'exclude', field:'fulltext', op:'contains', value:'铁路', junction:'NOT'}]
    const rows = filterDocuments(query, null)
    expect(rows).toHaveLength(92)
    expect(rows.every((doc) => doc.searchPages.every((page) => !page.text.includes('铁路')))).toBe(true)
    query.conditions[0] = {id:'exclude', field:'fulltext', op:'not', value:'铁路'}
    expect(filterDocuments(query, null)).toHaveLength(92)
  })
  it('keeps positive text hits distinct from metadata-only OR matches', () => {
    const query = emptyQuery(); query.keywordField = 'title'; query.keyword = '教育'
    query.conditions = [{id:'text', field:'fulltext', op:'contains', value:'铁路', junction:'OR'}]
    const rows = filterDocuments(query, null)
    expect(rows).toHaveLength(62)
    expect(hitsForDocument(rows.find((doc) => doc.title.includes('教育'))!, query)).toHaveLength(0)
    expect(hitsForDocument(rows.find((doc) => doc.title.includes('铁路'))!, query)).not.toHaveLength(0)
  })
  it('excludes unknown years from numeric ranges and counts them separately', () => {
    const query = emptyQuery(); query.pubFrom = '1930'; query.pubTo = '1938'
    expect(filterDocuments(query, null).every((doc) => doc.year !== null && doc.year >= 1930 && doc.year <= 1938)).toBe(true)
    query.unknownYearOnly = true
    expect(filterDocuments(query, null)).toHaveLength(6)
    expect(filterDocuments(query, null).every((doc) => doc.year === null)).toBe(true)
    expect(publicationDistribution([{year:1930},{year:1932},{year:1932},{year:null}])).toEqual({min:1930,max:1932,peak:2,unknown:1,buckets:[{year:1930,count:1},{year:1931,count:0},{year:1932,count:2}]})
    expect(publicationDistribution([]).buckets).toHaveLength(0)
  })
  it('keeps publication year separate from the year recorded on a matching page', () => {
    const query = emptyQuery(); query.timeFrom = '1910'; query.timeTo = '1910'; query.keyword = '铁路'
    const [doc] = filterDocuments(query, new Set([1]))
    expect(doc.year).toBe(1920)
    expect(hitsForDocument(doc, query).every((page) => page.recordedYear === 1910)).toBe(true)
    query.pubFrom = '1930'
    expect(filterDocuments(query, new Set([1]))).toHaveLength(0)
  })
})

describe('workbench session semantics', () => {
  it('keeps checked row, active row and fixed scope independent', () => {
    const store=useWorkbenchStore(); store.toggleChecked(1,0); store.activate(2); store.activate(3)
    expect([...store.checkedIds]).toEqual([1]); expect(store.activeId).toBe(3); expect(store.scopeIds).toBeNull()
  })
  it('keeps selection across pages and sorting, but clears after successful query', () => {
    const store=useWorkbenchStore(); store.togglePage(); expect(store.selectedCount).toBe(50); store.setPage(1); store.togglePage(); expect(store.selectedCount).toBe(100); store.sortBy('title'); expect(store.selectedCount).toBe(100)
    store.draft.keyword='铁路'; expect(store.applyDraft()).toBe(true); expect(store.selectedCount).toBe(0); expect(store.lastSelectionMessage).toContain('100')
  })
  it('preserves results, scope and selection when validation fails', () => {
    const store=useWorkbenchStore(); store.toggleChecked(1,0); const before=store.results; const revision=store.queryRevision
    store.draft.pubFrom='bad'; expect(store.applyDraft()).toBe(false); expect(store.results).toBe(before); expect([...store.checkedIds]).toEqual([1]); expect(store.scopeIds).toBeNull(); expect(store.queryRevision).toBe(revision)
  })
  it('uses immutable scope snapshot and returns zero for empty intersection', () => {
    const store=useWorkbenchStore(); store.toggleChecked(1,0); store.toggleChecked(3,2); expect(store.scopeSelected()).toBe(true); expect([...store.scopeIds!]).toEqual([1,3]); expect(store.selectedCount).toBe(0)
    store.toggleChecked(2,1); expect([...store.scopeIds!]).toEqual([1,3]); store.draft.keyword='教育'; store.applyDraft(); expect(store.results).toHaveLength(0)
  })
  it('clears only advanced fields and preserves keyword and scope', () => {
    const store=useWorkbenchStore(); const query=cloneQuery(store.draft); query.keyword='铁路'; query.pubFrom='1920'; query.tag='铁路'; store.draft=query; store.toggleChecked(1,0); store.toggleChecked(5,4); store.scopeSelected(); store.clearAdvanced()
    expect(store.applied.keyword).toBe('铁路'); expect(store.applied.pubFrom).toBe(''); expect(store.scopeIds).not.toBeNull()
  })
  it('refines publication years without collapsing the facet or overwriting unrelated drafts', () => {
    const store = useWorkbenchStore(); store.draft.keyword = '铁路'; store.applyDraft()
    const facetIds = store.publicationDocuments.map((doc) => doc.id)
    store.draft.keyword = '教育'; store.toggleChecked(1, 0)
    store.setPublicationRange('1930', '1938')
    expect(store.applied.keyword).toBe('铁路'); expect(store.draft.keyword).toBe('教育')
    expect(store.publicationDocuments.map((doc) => doc.id)).toEqual(facetIds)
    expect(store.results.every((doc) => doc.year !== null && doc.year >= 1930 && doc.year <= 1938)).toBe(true)
    expect(store.selectedCount).toBe(0); expect(store.pageCheckState).toBe('none')
  })
  it('timeline respects fixed scope and unknown-only can be reset', () => {
    const store = useWorkbenchStore(); store.toggleChecked(118, 0); store.scopeSelected()
    store.setUnknownYearOnly(true)
    expect(store.results.map((doc) => doc.id)).toEqual([118])
    expect(publicationDistribution(store.publicationDocuments).unknown).toBe(1)
    store.setPublicationRange('1920', '1949')
    expect(store.results).toHaveLength(0)
    expect(store.scopeIds?.size).toBe(1)
    store.setPublicationRange('', '')
    expect(store.results.map((doc) => doc.id)).toEqual([118])
  })
})


it('combines compact publication buckets with legacy single-year rows', () => {
  const result = publicationDistribution([{ year: 1935, count: 24999 }, { year: 1935 }, { year: null, count: 37 }])
  expect(result.peak).toBe(25000)
  expect(result.buckets).toEqual([{ year: 1935, count: 25000 }])
  expect(result.unknown).toBe(37)
})
