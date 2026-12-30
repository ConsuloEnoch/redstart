import { afterEach, expect, it, vi } from 'vitest'
import { workspaceAutosave } from './workspaceAutosave'

afterEach(() => vi.useRealTimers())

it('coalesces short bursts without serializing until the 500ms save boundary', async () => {
  vi.useFakeTimers()
  const save = vi.fn(async () => {}), failed = vi.fn(), autosave = workspaceAutosave(save, failed)
  for (let index = 0; index < 4; index++) { autosave.schedule(); await vi.advanceTimersByTimeAsync(100) }
  expect(save).not.toHaveBeenCalled()
  await vi.advanceTimersByTimeAsync(400)
  expect(save).toHaveBeenCalledOnce()
  expect(failed).not.toHaveBeenCalled()
  autosave.dispose()
})

it('writes at two seconds during continuous changes and flushes the final state', async () => {
  vi.useFakeTimers()
  let revision = 0
  const written: number[] = [], autosave = workspaceAutosave(async () => { written.push(revision) }, vi.fn())
  for (revision = 0; revision < 22; revision++) { autosave.schedule(); await vi.advanceTimersByTimeAsync(100) }
  expect(written).toHaveLength(1)
  expect(written[0]).toBe(19)
  await autosave.flush()
  expect(written.at(-1)).toBe(22)
  autosave.dispose()
})

it('preserves a failed latest save for an explicit shutdown retry', async () => {
  vi.useFakeTimers()
  const save = vi.fn<() => Promise<void>>().mockRejectedValueOnce(new Error('synthetic disk error')).mockResolvedValue(undefined)
  const failed = vi.fn(), autosave = workspaceAutosave(save, failed)
  autosave.schedule()
  await vi.advanceTimersByTimeAsync(500)
  expect(failed).toHaveBeenCalledOnce()
  await autosave.flush()
  expect(save).toHaveBeenCalledTimes(2)
  autosave.dispose()
})
