import type { VectorPassage, VectorSpanLocation } from '../../electron/contracts'
import type { ReaderPage } from '../readerData'
import { normalizeTextRanges, textOffsetIndex } from './readerText'

export const previewStep = 200

export class PreviewSourceChanged extends Error {
  constructor() {
    super('无法核实原文位置或正文版本，请重新检索。')
  }
}

export function previewKey(passage: VectorPassage) {
  return JSON.stringify([passage.chunkId, passage.granularity, passage.spans.map(span => [
    span.libraryUuid, span.documentUuid, span.docId, span.pageUuid, span.pageId,
    span.pageNo, span.textVersion, span.ranges,
  ])])
}

// Several adjacent spans can refer to distinct ranges on one source page.
export function previewSources(passage: VectorPassage) {
  const first = passage.spans[0]
  if (!first) throw new PreviewSourceChanged()
  const sources: VectorSpanLocation[] = []
  for (const span of passage.spans) {
    if (!span.libraryUuid || !span.documentUuid || !span.pageUuid || !span.textVersion ||
        span.libraryUuid !== first.libraryUuid || span.documentUuid !== first.documentUuid ||
        span.docId !== first.docId || (!span.ranges.length && passage.granularity !== 'page')) {
      throw new PreviewSourceChanged()
    }
    const prior = sources.at(-1)
    if (prior?.pageUuid === span.pageUuid) {
      if (prior.pageId !== span.pageId || prior.pageNo !== span.pageNo || prior.textVersion !== span.textVersion) {
        throw new PreviewSourceChanged()
      }
      prior.ranges.push(...span.ranges)
    } else sources.push({ ...span, ranges: [...span.ranges] })
  }
  return sources
}

export function preparePreviewPage(generation: string, source: VectorSpanLocation, { meta, text }: ReaderPage) {
  if (meta.generation !== generation || meta.libraryUuid !== source.libraryUuid ||
      meta.doc.id !== source.docId || meta.documentUuid !== source.documentUuid ||
      meta.page !== source.pageNo || meta.pageId !== source.pageId || meta.pageUuid !== source.pageUuid ||
      meta.textVersion !== source.textVersion) throw new PreviewSourceChanged()

  const index = textOffsetIndex(text)
  // Never let range normalization silently clamp invalid evidence to a page edge.
  if (!index.length || meta.totalChars !== index.length || source.ranges.some(({ start, end }) =>
    !Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 0 || end > index.length || start >= end)) {
    throw new PreviewSourceChanged()
  }
  const ranges = normalizeTextRanges(source.ranges)
  const label = source.bookPageLabel
    ? `${source.bookPageLabel}（扫描 ${source.pageNo}）` : `扫描第 ${source.pageNo} 页`
  const slice = (start: number, end: number) => text.slice(index.toUtf16(start), index.toUtf16(end))
  return {
    label, ranges, length: index.length, slice,
    // An old page-level hit has no exact range. Start at the top without highlighting.
    start: ranges[0]?.start ?? 0,
    end: ranges.at(-1)?.end ?? 0,
  }
}

export type PreviewPage = ReturnType<typeof preparePreviewPage>

export function previewSegments(page: PreviewPage, before: number, after: number) {
  const segments: { text: string; hit: boolean }[] = []
  let cursor = Math.max(0, page.start - before)
  for (const range of page.ranges) {
    if (cursor < range.start) segments.push({ text: page.slice(cursor, range.start), hit: false })
    segments.push({ text: page.slice(range.start, range.end), hit: true })
    cursor = range.end
  }
  const stop = Math.min(page.length, page.end + after)
  if (cursor < stop) segments.push({ text: page.slice(cursor, stop), hit: false })
  return segments
}
