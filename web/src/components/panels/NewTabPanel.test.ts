import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import type { CatalogueResponse, ElectronApi } from '../../../electron/contracts'
import { useLibraryStore } from '../../stores/library'
import NewTabPanel from './NewTabPanel.vue'

it('shows queued and pending requests as loading and retries failure without using stale results', async () => {
  vi.useFakeTimers()
  setActivePinia(createPinia())
  let finishOldRequest!: (value: CatalogueResponse) => void
  const query = vi.fn()
    .mockImplementationOnce(() => new Promise<CatalogueResponse>(resolve => { finishOldRequest = resolve }))
    .mockRejectedValueOnce(new Error('合成查询失败'))
    .mockResolvedValueOnce({ generation: 'current', rows: [], total: 0 })
  vi.stubGlobal('shiliao', { catalogue: { query } } as unknown as ElectronApi)
  useLibraryStore().accept({
    mode: 'ready', generation: 'current', path: 'D:/synthetic', name: '合成库',
    schema_version: 12, target_schema: 12, pending_migrations: [], counts: {}, warnings: [],
  })
  const wrapper = mount(NewTabPanel, {
    props: { tab: { id: 'start', kind: 'start', title: '新标签', resourceKey: 'start', pinned: false, dirty: false, stateVersion: 1, state: {} } },
  })
  try {
    expect(wrapper.get('[role="status"]').text()).toContain('正在读取')
    expect(wrapper.text()).not.toContain('没有匹配文献')
    expect(query).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(150)
    expect(query).toHaveBeenCalledOnce()
    await wrapper.get('input').setValue('新关键词')
    finishOldRequest({ generation: 'current', rows: [], total: 0, ids: [], totalHits: 0, hits: {}, publication: [], types: [], tags: [] })
    await flushPromises()
    expect(wrapper.get('[role="status"]').text()).toContain('正在读取')
    expect(wrapper.text()).not.toContain('没有匹配文献')
    await vi.advanceTimersByTimeAsync(150)
    expect(wrapper.get('[role="alert"]').text()).toContain('合成查询失败')
    expect(wrapper.text()).not.toContain('没有匹配文献')
    await wrapper.get('[role="alert"] button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('没有匹配文献')
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  } finally {
    wrapper.unmount()
    vi.unstubAllGlobals()
    vi.useRealTimers()
  }
})
