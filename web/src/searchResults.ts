import { cloneQuery, demoDocuments, hitsForDocument, queryTextTerms, type CatalogueQuery, type HitPreview } from './domain/catalogue'
import { readerCall } from './readerData'

export interface PreviewTarget { generation: string; docId: number; documentUuid?: string; libraryUuid?: string }
export async function readHitPreviews(target: PreviewTarget, query: CatalogueQuery, pages: number[]): Promise<HitPreview[]> {
  if (!pages.length) return []
  if (!window.shiliao) {
    const doc = demoDocuments.find(value => value.id === target.docId)
    return doc ? hitsForDocument(doc, query).filter(hit => pages.includes(hit.pageNo)).map(hit => ({ ...hit, segments: previewSegments(hit, query) })) : []
  }
  if (!window.shiliao.reader) throw new Error('当前宿主暂不支持逐页片段预览，可打开命中页阅读全文。')
  const response = await readerCall<{ docId: number; documentUuid: string; libraryUuid: string; rows: HitPreview[] }>('hit-pages', {
    generation: target.generation, doc_id: target.docId, document_uuid: target.documentUuid,
    library_uuid: target.libraryUuid, query: cloneQuery(query), pages: [...pages],
  })
  if (response.docId !== target.docId || target.documentUuid && response.documentUuid !== target.documentUuid
    || target.libraryUuid && response.libraryUuid !== target.libraryUuid || !Array.isArray(response.rows))
    throw new Error('片段所属文献已改变，请重新检索。')
  if (response.rows.some(row => !pages.includes(row.pageNo))) throw new Error('片段响应包含范围外页面。')
  return response.rows
}

export function previewSegments(value: HitPreview, query: CatalogueQuery): Array<{ text: string; hit: boolean }> {
  if (value.segments) return value.segments
  const text = value.snippet, lower = text.toLocaleLowerCase('zh-CN')
  const ranges: Array<[number, number]> = []
  for (const term of queryTextTerms(query)) {
    const needle = term.toLocaleLowerCase('zh-CN')
    for (let start = 0; needle && start < text.length;) {
      const position = lower.indexOf(needle, start)
      if (position < 0) break
      ranges.push([position, position + term.length]); start = position + Math.max(1, term.length)
    }
  }
  const merged: Array<[number, number]> = []
  for (const [start, end] of ranges.sort((a, b) => a[0] - b[0] || a[1] - b[1])) {
    if (merged.length && start <= merged.at(-1)![1]) merged.at(-1)![1] = Math.max(end, merged.at(-1)![1])
    else merged.push([start, end])
  }
  const out: Array<{ text: string; hit: boolean }> = []
  let cursor = 0
  for (const [start, end] of merged) { if (start > cursor) out.push({ text: text.slice(cursor, start), hit: false }); out.push({ text: text.slice(start, end), hit: true }); cursor = end }
  if (cursor < text.length) out.push({ text: text.slice(cursor), hit: false })
  return out
}

export function pageCaption(page: number, label?: string | null): string {
  return label ? `原书 ${label} · 扫描 ${page}` : `扫描 ${page}`
}
