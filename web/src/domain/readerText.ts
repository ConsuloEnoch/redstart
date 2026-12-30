import type { ReaderAnnotation, ReaderSelection, TextRange } from '../../electron/reader-contracts'

/** Persisted ranges count Unicode code points; DOM and CodeMirror use UTF-16. */
export function textOffsetIndex(text: string) {
  // Only surrogate pairs change the relation between the two offsets.
  const pairs: number[] = []
  const supplementary = /[\uD800-\uDBFF][\uDC00-\uDFFF]/g
  for (let match = supplementary.exec(text); match; match = supplementary.exec(text)) {
    pairs.push(match.index)
  }
  const length = text.length - pairs.length
  const countBefore = (target: number, codePoints: boolean) => {
    let left = 0, right = pairs.length
    while (left < right) {
      const middle = (left + right) >>> 1
      const offset = pairs[middle]! - (codePoints ? middle : 0)
      if (offset < target) left = middle + 1
      else right = middle
    }
    return left
  }
  return {
    length,
    toUtf16(position: number) {
      const target = Math.max(0, Math.min(length, Math.trunc(position)))
      return target + countBefore(target, true) || 0
    },
    toCodePoint(position: number) {
      const target = Math.max(0, Math.min(text.length, Math.trunc(position)))
      return target - countBefore(target, false) || 0
    },
  }
}

export function normalizeTextRanges(ranges: readonly TextRange[], length = Number.MAX_SAFE_INTEGER): TextRange[] {
  const result: TextRange[] = []
  const sorted = ranges.map(({ start, end }) => ({
    start: Math.max(0, Math.min(length, Math.trunc(start))),
    end: Math.max(0, Math.min(length, Math.trunc(end))),
  })).filter(range => Number.isFinite(range.start) && Number.isFinite(range.end) && range.end > range.start)
    .sort((a, b) => a.start - b.start || a.end - b.end)
  for (const range of sorted) {
    const previous = result[result.length - 1]
    if (previous && previous.end >= range.start) previous.end = Math.max(previous.end, range.end)
    else result.push({ ...range })
  }
  return result
}

export function readerSelection(text: string, ranges: readonly TextRange[], displayExact?: string): ReaderSelection {
  if (!ranges.length) return { ranges: [], exact: '', displayExact, prefix: '', suffix: '' }
  const index = textOffsetIndex(text)
  const normalized = normalizeTextRanges(ranges, index.length)
  const first = normalized[0], last = normalized[normalized.length - 1]
  const slice = (start: number, end: number) => text.slice(index.toUtf16(start), index.toUtf16(end))
  return {
    ranges: normalized,
    exact: normalized.map(range => slice(range.start, range.end)).join(''),
    displayExact,
    prefix: first ? slice(Math.max(0, first.start - 24), first.start) : '',
    suffix: last ? slice(last.end, Math.min(index.length, last.end + 24)) : '',
  }
}

export const readerAnnotationClasses = (kind: string, color?: string): string => {
  const alias: Record<string, string> = { yellow: 'warning', green: 'success', blue: 'info', pink: 'destructive', purple: 'info' }
  const palette = alias[color ?? ''] ?? (['warning', 'info', 'success', 'destructive'].includes(color ?? '') ? color : 'warning')
  return `reader-annotation reader-annotation-${kind === 'underline' ? 'underline' : kind === 'note' ? 'note' : 'highlight'} reader-color-${palette}`
}

export function readerMarkMatches(mark: ReaderAnnotation, kind: ReaderAnnotation['kind'], ranges: readonly TextRange[], note = '') {
  return !mark.deleted && mark.status === 'resolved' && mark.kind === kind &&
    JSON.stringify(normalizeTextRanges(mark.ranges)) === JSON.stringify(normalizeTextRanges(ranges)) &&
    (kind !== 'note' || mark.note === note)
}

export interface ReaderPreviewAnchor {
  offset: number
  within: number
}

export interface ReaderTextViewState {
  mode: 'source' | 'preview'
  scrollTop: number
  scrollLeft: number
  previewScrollTop: number
  previewAnchor?: ReaderPreviewAnchor
  selection: { anchor: number; head: number }
  preserveLines: boolean
}
