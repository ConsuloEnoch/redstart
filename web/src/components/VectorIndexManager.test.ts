import { createPinia, setActivePinia } from 'pinia'
import { DOMWrapper, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { ElectronApi, VectorMaintenanceRequest } from '../../electron/contracts'
import { searchResult } from '../../e2e/vector-fixture'
import { useVectorSearchStore } from '../stores/vectorSearch'
import { useWorkbenchStore } from '../stores/workbench'
import VectorIndexManager from './VectorIndexManager.vue'

const original = window.shiliao
const generation = 'gen-1'
const candidate = {
  spaceId: 'new', modelId: 'embed', selected: false, available: true, mode: 'structured',
  size: 240, overlap: 30, activeChunks: 100, dimension: 64, reason: '',
}
const missing = {
  generation, spaceId: candidate.spaceId, action: 'status', state: 'missing', indexBytes: 0,
  units: 0, dimension: 0, freeBytes: 0, requiredBytes: 0, ready: false, verified: false,
}
const button = (label: string) => new DOMWrapper(
  Array.from(document.querySelectorAll('button')).find(el => el.textContent?.trim() === label)!,
)
const click = async (label: string) => { await button(label).trigger('click'); await flushPromises() }
let wrapper: ReturnType<typeof mount>
beforeEach(() => {
  setActivePinia(createPinia())
  useWorkbenchStore().enterContext(true, generation, 'D:/synthetic')
  useVectorSearchStore().resetForLibrary(generation)
})
afterEach(() => {
  wrapper?.unmount()
  window.shiliao = original
  vi.restoreAllMocks()
})

it('only changes an unbound library after confirmation and invalidates the previous result', async () => {
  const workbench = useWorkbenchStore()
  const refresh = vi.spyOn(workbench, 'refreshReal').mockResolvedValue(true)
  const vector = useVectorSearchStore()
  vector.lastResult = searchResult()
  const maintenance = vi.fn(async ({ action }: VectorMaintenanceRequest) => {
    if (action === 'status') return { ok: true, result: missing }
    const selected = action === 'select'
    return { ok: true, result: { generation, currentSpaceId: selected ? 'new' : null, spaces: [{ ...candidate, selected }] } }
  })
  window.shiliao = { vector: { maintenance } } as unknown as ElectronApi
  wrapper = mount(VectorIndexManager, { attachTo: document.body })
  await click('检索空间与索引')
  expect(maintenance.mock.calls.map(([request]) => request.action)).toEqual(['spaces', 'status'])
  expect(button('构建快速索引').attributes()).not.toHaveProperty('disabled')
  await click('切换到此空间')
  await click('取消')
  expect(maintenance).toHaveBeenCalledTimes(2)
  await click('切换到此空间')
  await click('确认切换')
  expect(maintenance.mock.calls[2][0]).toMatchObject({ generation, action: 'select', spaceId: 'new' })
  expect(maintenance.mock.calls[3][0]).toMatchObject({ action: 'status', spaceId: 'new' })
  expect(refresh).toHaveBeenCalledOnce()
  expect(vector.isStale).toBe(true)
  expect(document.body.textContent).toContain('已切换检索空间')
})

it('keeps the dialog open during a build and waits for the matching cancellation response', async () => {
  let finish!: (value: unknown) => void
  const cancel = vi.fn().mockResolvedValue({ cancelled: true })
  const maintenance = vi.fn(async ({ action }: VectorMaintenanceRequest) => {
    if (action === 'spaces') return { ok: true, result: { generation, currentSpaceId: null, spaces: [candidate] } }
    if (action === 'build') return new Promise(resolve => { finish = resolve })
    return { ok: true, result: missing }
  })
  window.shiliao = { vector: { maintenance, cancel } } as unknown as ElectronApi
  wrapper = mount(VectorIndexManager, { attachTo: document.body })
  await click('检索空间与索引')
  await click('构建快速索引')
  expect(button('关闭').attributes()).toHaveProperty('disabled')
  await click('停止操作')
  expect(cancel).toHaveBeenCalledWith(maintenance.mock.calls[2][0].requestId)
  expect(document.body.textContent).toContain('正在停止')
  finish({ ok: false, error: { code: 'cancelled', message: '已取消' } })
  await flushPromises()
  expect(document.body.textContent).toContain('已停止构建快速索引')
  expect(button('关闭').attributes()).not.toHaveProperty('disabled')
  expect(useVectorSearchStore().isStale).toBe(false)
})
