import { afterEach, expect, it, vi } from 'vitest'
import type { ElectronApi, TaskSnapshot } from '../../electron/contracts'
import { findPendingOcr, previewOcr } from './ocrPreview'

const original = window.shiliao
afterEach(() => { window.shiliao = original })

it('filters the whole fixed result in bounded calls and rejects mixed revisions', async () => {
  const ids = Array.from({ length: 1250 }, (_, i) => i + 1)
  const report = vi.fn()
  const pendingOcr = vi.fn(async (generation: string, part: number[]) => ({
    generation, ids: part.filter(n => n % 2 === 0), epoch: 'one', pending_pages: part.length, failed_pages: 2,
  }))
  window.shiliao = { catalogue: { pendingOcr } } as unknown as ElectronApi
  const result = await findPendingOcr('lib', ids, new AbortController().signal, report)
  expect(result.ids).toEqual(ids.filter(n => n % 2 === 0))
  expect(result.failed).toBe(6)
  expect(report.mock.calls.flat()).toEqual([512, 1024, 1250])
  pendingOcr.mockResolvedValueOnce({ generation: 'lib', ids: [], pending_pages: 0, failed_pages: 0, epoch: 'old' })
  await expect(findPendingOcr('lib', ids, new AbortController().signal, report)).rejects.toThrow('已改变')
})

it('cancelled filtering discards a late page and does not continue', async () => {
  const signal = new AbortController()
  const pendingOcr = vi.fn(async () => {
    signal.abort()
    return { generation: 'lib', ids: [1], epoch: 'one', pending_pages: 1, failed_pages: 1 }
  })
  window.shiliao = { catalogue: { pendingOcr } } as unknown as ElectronApi
  await expect(findPendingOcr('lib', Array(700).fill(1), signal.signal, vi.fn())).rejects.toMatchObject({ name: 'AbortError' })
  expect(pendingOcr).toHaveBeenCalledTimes(1)
})

it('stops only its own preview and discards unrelated events', async () => {
  const controller = new AbortController()
  const cancel = vi.fn(async () => ({}))
  const cleanup = vi.fn()
  const initial: TaskSnapshot = { task_id: 'ours', library_generation: 'lib', state: 'running', kind: 'ocr-preview',
    total: 4, completed: 1, sequence: 1, message: '' }
  const report = vi.fn()
  window.shiliao = {
    catalogue: { previewOcr: async () => initial },
    tasks: {
      cancel, snapshot: () => new Promise(() => {}),
      onChanged: (handler: (task: TaskSnapshot) => void) => {
        handler({ ...initial, task_id: 'wrong', state: 'done', completed: 4 })
        queueMicrotask(() => controller.abort())
        return cleanup
      },
    },
  } as unknown as ElectronApi
  await expect(previewOcr('lib', [1, 2, 3, 4], {}, controller.signal, report)).rejects.toMatchObject({ name: 'AbortError' })
  expect(cancel).toHaveBeenCalledWith('ours')
  expect(cleanup).toHaveBeenCalledTimes(1)
  expect(report.mock.calls.flat()).toEqual([1])
})
