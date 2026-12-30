import type { ImportAssignment, ImportSubmission, TaskSnapshot } from './contracts'
import type { LibraryApi } from './library-api'

type Host = Pick<LibraryApi, 'call'>
const windowSize = 128
export const largeSelection = (values: unknown) => Array.isArray(values) && values.length > windowSize

export function documentIds(ids: unknown): number[] {
  if (!Array.isArray(ids) || !ids.length || ids.length > 50_000 ||
    ids.some(id => !Number.isSafeInteger(id) || id < 1) || new Set(ids).size !== ids.length) {
    throw new Error('未受理，请选择 1 至 50000 篇不同的文献。')
  }
  return ids
}

// Only the large, direct workflow uses this wire representation. Resolve
// title and private source paths from the original granted plan on the host.
export function directRows(rows: ImportAssignment[]) {
  const body = rows[0]?.body_source
  if (!rows.length || rows.length > 50_000 || rows.some(row => !row ||
    Object.keys(row).some(key => !['id', 'title', 'body_source'].includes(key)) ||
    typeof row.id !== 'string' || !/^[a-f0-9]{32}$/.test(row.id) ||
    row.body_source !== body || (body !== undefined && !['text', 'ocr'].includes(body)))) {
    throw new Error('未受理，直接导入清单无效或超过 50000 篇。')
  }
  return { ids: rows.map(row => row.id), body_source: body }
}

export async function runAdmission(host: Host, params: Record<string, unknown>) {
  let task = await host.call<TaskSnapshot>('admission.start', params)
  const id = task.task_id
  for (;;) {
    if (!id || task.task_id !== id || task.kind !== 'admission' || task.library_generation !== params.generation) {
      throw new Error('文献受理回执与当前资料库不一致。')
    }
    if (task.state === 'done' && task.result) return task.result
    if (!['running', 'pending'].includes(task.state)) {
      throw new Error(task.error || task.message || '文献受理未完成，请核对回执。')
    }
    await new Promise(resolve => setTimeout(resolve, 180))
    task = await host.call<TaskSnapshot>('task.snapshot', { task_id: id })
  }
}

export async function receipt(host: Host, generation: string, submissionId: string) {
  const params = { generation, submission_id: submissionId }
  type Page = ImportSubmission & { receipt_offset: number; accepted_id_count?: number }
  const first = await host.call<Page | null>('import.submission-page', params)
  if (!first) return null
  if (first.receipt_offset !== 0 || first.submission_id !== submissionId) throw new Error('回执身份不一致。')
  const total = Math.max(first.accepted_id_count ?? first.accepted_count, first.rejected_count, first.skipped_count ?? 0)
  for (let offset = windowSize; offset < total; offset += windowSize) {
    const next = await host.call<Page>('import.submission-page', { ...params, offset })
    if (!next || next.receipt_offset !== offset || next.submission_id !== submissionId ||
        first.accepted_count !== next.accepted_count || first.rejected_count !== next.rejected_count) {
      throw new Error('受理回执已改变，请重新核对。')
    }
    first.accepted_ids.push(...next.accepted_ids)
    first.rejected.push(...next.rejected)
    first.skipped_ids?.push(...(next.skipped_ids ?? []))
  }
  if (first.accepted_ids.length < (first.accepted_id_count ?? first.accepted_count) ||
      first.rejected.length !== first.rejected_count ||
      (first.skipped_ids?.length ?? 0) !== (first.skipped_count ?? 0)) throw new Error('受理回执不完整，请重新核对。')
  return first
}

export async function submitLarge(host: Host, params: Record<string, unknown>) {
  const { receipt_id } = await runAdmission(host, params)
  if (!receipt_id || receipt_id !== params.submission_id) throw new Error('回执编号不一致。')
  const saved = await receipt(host, String(params.generation), receipt_id)
  if (!saved) throw new Error('回执暂不可用，请查询上次受理结果。')
  return saved
}
