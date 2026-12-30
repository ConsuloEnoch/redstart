import type {
  ImportAssignment, ImportEngine, ImportPlan, ImportReview, ImportReviewUnit, ProcessingSelection, TaskSnapshot,
} from '../../electron/contracts'
import type { ImportProblem } from '../stores/importSession'

export interface ImportBatch {
  planId: string
  generation: string
  engine: ImportEngine
  processing: ProcessingSelection
  sourceLabels?: Record<string, string>
}

export function waitForPlan(task: TaskSnapshot, generation: string, signal: AbortSignal) {
  const tasks = window.shiliao!.tasks
  return new Promise<ImportPlan>((resolve, reject) => {
    let timer = 0
    let unsubscribe = () => {}
    let finished = false
    function finish() {
      finished = true
      window.clearTimeout(timer)
      signal.removeEventListener('abort', cancel)
      unsubscribe()
    }
    function cancel() {
      finish()
      reject(new DOMException('已停止检查', 'AbortError'))
    }
    function accept(value: TaskSnapshot) {
      if (finished || value.task_id !== task.task_id || value.library_generation !== generation || value.kind !== 'preflight') return
      if (value.state === 'done' && value.result?.plan) {
        finish()
        resolve(value.result.plan)
      } else if (['done', 'failed', 'cancelled', 'partial'].includes(value.state)) {
        finish()
        reject(new Error(value.error || value.message || '文件检查未完成。'))
      }
    }
    async function poll() {
      try {
        const result = await tasks.snapshot(task.task_id!)
        if (finished) return
        accept(result)
        if (!finished) timer = window.setTimeout(poll, 300)
      } catch (error) {
        if (!finished) {
          finish()
          reject(error)
        }
      }
    }
    if (signal.aborted) return cancel()
    if (!task.task_id || task.kind !== 'preflight' || task.library_generation !== generation) {
      reject(new Error('文件检查与当前资料库不匹配。'))
      return
    }
    signal.addEventListener('abort', cancel, { once: true })
    accept(task)
    if (!finished) {
      unsubscribe = tasks.onChanged(accept)
      void poll()
    }
  })
}

export async function collectSources(plan: ImportPlan, generation: string, signal: AbortSignal) {
  if (plan.generation !== generation || plan.offset !== 0) throw new Error('资料库或来源已改变，请重新选择。')
  const excludedTotal = plan.excluded_total ?? 0
  if (!plan.total_units && !excludedTotal) throw new Error('未找到可导入的文件。')
  const maximum = window.shiliao!.imports.reviewPage ? 50_000 : 4096
  if (plan.total_units > maximum) throw new Error(`一次最多可导入 ${maximum} 篇文献，请分批选择。`)
  const units = [...plan.units]
  const excluded = [...(plan.excluded ?? [])]
  // Exclusions are paged alongside the candidates but never consume a slot in
  // the document limit. Either list can extend past the other's final page.
  while (units.length < plan.total_units || excluded.length < excludedTotal) {
    signal.throwIfAborted()
    const offset = Math.max(units.length, excluded.length)
    const next = await window.shiliao!.imports.plan(plan.id, generation, offset)
    if (!offset || next.id !== plan.id || next.generation !== generation || next.offset !== offset ||
        next.total_units !== plan.total_units || (next.excluded_total ?? 0) !== excludedTotal ||
        (units.length < plan.total_units && (units.length !== offset || !next.units.length)) ||
        (excluded.length < excludedTotal && (excluded.length !== offset || !next.excluded?.length))) {
      throw new Error('文件清单已改变，请重新选择。')
    }
    units.push(...next.units)
    excluded.push(...(next.excluded ?? []))
  }
  if (units.length !== plan.total_units || excluded.length !== excludedTotal ||
      new Set(units.map(unit => unit.id)).size !== units.length) {
    throw new Error('文件清单不完整，请重新选择。')
  }
  const sourceLabels = Object.fromEntries(units.filter(unit => unit.source_label).map(unit =>
    [unit.id, unit.source_label + (unit.files > 1 ? `（${unit.files} 件原件）` : '')],
  ))
  const problems: ImportProblem[] = excluded.length ? [{
    title: `已跳过 ${excluded.length} 项`,
    reason: excluded.map(row => `${row.path} · ${row.reason}`).join('\n'),
    excluded: excluded.length,
  }] : []
  return { rows: units.map(({ id, title }) => ({ id, title })), sourceLabels, problems }
}

export async function reviewSources(batch: ImportBatch, rows: ImportAssignment[], signal: AbortSignal) {
  const { planId, generation, engine, processing } = batch
  const review = window.shiliao!.imports.review!
  const reviewed = new Map<string, ImportReviewUnit>()
  let summary: ImportReview | undefined
  let revision = ''
  while (reviewed.size < rows.length) {
    signal.throwIfAborted()
    const result: ImportReview = revision && window.shiliao!.imports.reviewPage
      ? await window.shiliao!.imports.reviewPage(planId, generation, revision, reviewed.size)
      : await review(planId, generation, rows, engine, processing, reviewed.size)
    if (result.generation !== generation || result.plan_id !== planId || result.total !== rows.length || !result.revision ||
        result.offset !== reviewed.size || !result.units.length || (revision && result.revision !== revision)) {
      throw new Error('检查结果已变化，请重新选择资料。')
    }
    revision = result.revision
    summary ??= result
    for (const row of result.units) {
      if (reviewed.has(row.id)) throw new Error('收到重复的检查结果，请重新选择资料。')
      reviewed.set(row.id, row)
    }
  }
  const errors: ImportProblem[] = []
  const ready: ImportAssignment[] = []
  for (const row of rows) {
    const result = reviewed.get(row.id)
    if (!result) throw new Error('缺少部分文件的检查结果，请重新选择资料。')
    if (result.status === 'ready') {
      ready.push(row)
      continue
    }
    const duplicate = result.status === 'duplicate'
    errors.push({
      title: batch.sourceLabels?.[row.id] || row.title,
      reason: result.reasons.join(' ') || result.errors.join(' ') || (duplicate ? '原件已在库中' : '请检查来源文件。'),
      documentId: duplicate ? result.document_id ?? undefined : undefined,
      mixed: !duplicate && result.requires_body_source && !row.body_source ? row : undefined,
    })
  }
  if (!ready.length) return { errors }
  if (ready.length !== rows.length) {
    // A revision binds all assignments. Never admit a previously blocked item
    // just because its status changed while the ready subset was being sent.
    signal.throwIfAborted()
    const subset = await review(planId, generation, ready, engine, processing, 0)
    if (subset.plan_id !== planId || subset.generation !== generation || subset.total !== ready.length ||
        subset.ready_count !== ready.length || !subset.revision || subset.offset !== 0 ||
        subset.units.length !== Math.min(ready.length, 50) ||
        subset.units.some((row, index) => row.status !== 'ready' || row.id !== ready[index]?.id)) {
      throw new Error('检查结果已变化，请重新选择资料。')
    }
    revision = subset.revision
    summary = subset
  }
  const request = {
    ...batch, id: crypto.randomUUID().replace(/-/g, ''), revision, assignments: ready,
  }
  return { request, errors, usage: summary?.usage, space: summary?.space }
}
