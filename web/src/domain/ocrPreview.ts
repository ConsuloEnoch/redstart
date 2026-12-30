import type { OcrPreview, ProcessingSelection, TaskSnapshot } from '../../electron/contracts'

export async function findPendingOcr(
  generation: string, ids: number[], signal: AbortSignal, report: (done: number) => void,
) {
  const pending = window.shiliao?.catalogue.pendingOcr
  if (!pending) throw new Error('当前版本不支持待 OCR 筛选。')
  const result = { ids: [] as number[], pending: 0, failed: 0 }
  let epoch: string | undefined
  for (let start = 0; start < ids.length; start += 512) {
    signal.throwIfAborted()
    const part = ids.slice(start, start + 512)
    const item = await pending(generation, part)
    signal.throwIfAborted()
    if (item.generation !== generation || !item.epoch || epoch && epoch !== item.epoch) {
      throw new Error('核对期间资料库已改变，请重新筛选。')
    }
    const accepted = new Set(item.ids)
    const ordered = part.filter(id => accepted.has(id))
    if (ordered.length !== item.ids.length) throw new Error('待处理文献与当前结果不一致，请重新筛选。')
    epoch = item.epoch
    result.ids.push(...ordered)
    result.pending += item.pending_pages
    result.failed += item.failed_pages
    report(start + part.length)
  }
  return result
}

export async function previewOcr(
  generation: string, ids: number[], processing: ProcessingSelection,
  signal: AbortSignal, report: (checked: number) => void,
): Promise<OcrPreview> {
  const host = window.shiliao
  if (!host?.catalogue.previewOcr) throw new Error('当前版本不支持补 OCR 试算。')
  signal.throwIfAborted()
  const task = await host.catalogue.previewOcr(generation, ids, processing)
  const id = task.task_id
  if (!id || task.kind !== 'ocr-preview' || task.library_generation !== generation) {
    throw new Error('OCR 试算与当前资料库不一致。')
  }
  return new Promise((resolve, reject) => {
    let timer = 0
    let done = false
    let unsubscribe = () => {}
    function finish() {
      done = true
      signal.removeEventListener('abort', stop)
      window.clearTimeout(timer)
      unsubscribe()
    }
    function stop() {
      finish()
      void host!.tasks.cancel(id!).catch(() => {})
      reject(new DOMException('已停止 OCR 试算', 'AbortError'))
    }
    function update(state: TaskSnapshot) {
      if (done || state.task_id !== id || state.library_generation !== generation || state.kind !== 'ocr-preview') return
      report(state.completed)
      if (state.state === 'done') {
        finish()
        const preview = state.result?.ocr_preview as OcrPreview | undefined
        if (!preview || preview.generation !== generation || !preview.token) {
          reject(new Error('试算结果已失效，请重新核对。'))
        } else resolve(preview)
      } else if (['failed', 'partial', 'cancelled'].includes(state.state)) {
        finish()
        reject(new Error(state.error || state.message || '试算未完成。'))
      }
    }
    async function poll() {
      if (done) return
      try {
        update(await host!.tasks.snapshot(id!))
        if (!done) timer = window.setTimeout(poll, 400)
      } catch (exc) {
        if (!done) {
          finish()
          reject(exc)
        }
      }
    }
    if (signal.aborted) return stop()
    signal.addEventListener('abort', stop, { once: true })
    unsubscribe = host.tasks.onChanged(update)
    update(task)
    if (!done) void poll()
  })
}
