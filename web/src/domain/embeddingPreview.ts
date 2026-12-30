import type { EmbeddingPreview, ProcessingSelection } from '../../electron/contracts'

const totals = [
  'excluded_documents', 'source_files', 'eligible_pages', 'unavailable_pages', 'skipped_empty',
  'total_chunks', 'reused_chunks', 'pending_chunks', 'pending_characters', 'estimated_batches',
] as const

export function vectorPageError(value: string) {
  if (!value.trim()) return ''
  if (value.length > 4000 || value.split(',').some(part => {
    const pair = /^\s*([1-9]\d*)\s*(?:-\s*([1-9]\d*)\s*)?$/.exec(part)
    return !pair || !Number.isSafeInteger(Number(pair[2] ?? pair[1])) || Number(pair[1]) > Number(pair[2] ?? pair[1])
  })) return '请填写正整数页码或从小到大的范围，例如 2,4-6。'
  return ''
}

export async function previewEmbedding(
  generation: string,
  ids: number[],
  processing: ProcessingSelection,
  signal: AbortSignal,
  report: (completed: number) => void,
) {
  const preview = window.shiliao?.catalogue.previewEmbedding
  if (!preview) throw new Error('当前桌面版本不支持本地向量试算。')
  let sum: EmbeddingPreview | undefined
  for (let start = 0; start < ids.length; start += 64) {
    signal.throwIfAborted()
    const slice = ids.slice(start, start + 64)
    const item = await preview(generation, slice, processing)
    signal.throwIfAborted()
    if (item.generation !== generation || (sum && (sum.epoch !== item.epoch || sum.model !== item.model))) {
      throw new Error('资料库或向量配置已改变，请重新试算。')
    }
    if (!sum) sum = { ...item }
    else {
      for (const field of totals) sum[field] += item[field]
      for (const field of ['segmentation_pages', 'segmentation_characters'] as const) {
        if (item[field] !== undefined) sum[field] = (sum[field] ?? 0) + item[field]
      }
    }
    report(start + slice.length)
  }
  return sum
}
