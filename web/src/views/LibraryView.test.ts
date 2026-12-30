import { createPinia, setActivePinia } from 'pinia'
import { nextTick, ref } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import LibraryView from './LibraryView.vue'
import { useLibraryStore } from '../stores/library'
import { hostPanelContext } from '../hostContext'
import type { ElectronApi, TaskSnapshot } from '../../electron/contracts'

let wrapper: ReturnType<typeof mount> | undefined
beforeEach(() => {
  delete window.shiliao
  setActivePinia(createPinia())
  const library = useLibraryStore()
  library.value = { ...library.value, mode: 'ready', generation: 'g', name: '合成库', path: 'X:/synthetic', counts: { documents: 2 } }
  window.shiliao = { libraries: { upgrade: vi.fn() } } as unknown as ElectronApi
})
afterEach(() => { wrapper?.unmount(); wrapper = undefined; delete window.shiliao; vi.useRealTimers(); vi.restoreAllMocks() })

function render(task?: { value: TaskSnapshot }) {
  wrapper = mount(LibraryView, { global: { provide: { [hostPanelContext as symbol]: task && { task } } } })
  return wrapper
}

it('displays empty, small and large snapshots with binary units at the actual boundaries', async () => {
  const samples = [
    [0, '0 B'], [1, '1 B'], [1023, '1,023 B'], [1024, '1 KiB'], [19550, '19.1 KiB'],
    [1024 ** 2, '1 MiB'], [1024 ** 3, '1 GiB'], [1024 ** 4, '1 TiB'],
  ] as const
  const snapshots = samples.map(([bytes]) => ({
    relative: String(bytes), name: '样本' + bytes + '.zip', kind: '手动', modified: 0, bytes,
  }))
  Object.assign(window.shiliao!, {
    maintenance: { request: vi.fn().mockResolvedValue({ snapshots, count: snapshots.length, recovery: [] }) },
    tasks: { onChanged: () => () => {} },
  })
  const view = render()
  await flushPromises()
  expect(view.text()).not.toContain('命令行等价用法')
  expect(view.findAll('li:has([role="group"])')).toHaveLength(0)
  const toggle = view.findAll('button').find(item => item.text() === '展开列表')!
  expect(toggle.attributes('aria-expanded')).toBe('false')
  await toggle.trigger('click')
  await flushPromises()
  const items = view.findAll('li:has([role="group"])')
  expect(items).toHaveLength(samples.length)
  samples.forEach(([, label], index) => expect(items[index]!.get('p').text()).toContain('· ' + label))
})

it('offers clearly marked manual CLI help without implying working desktop maintenance', async () => {
  const view = render()
  expect(view.text()).toContain('完整性检查与完整备份恢复暂未接入桌面端')
  expect(view.text()).not.toMatch(/Web\s*[45]/)
  const help = view.findAll('.library-cli-help')
  expect(help).toHaveLength(2)
  for (const section of help) {
    const trigger = section.get('button')
    expect(trigger.attributes('aria-expanded')).toBe('false')
    await trigger.trigger('click')
    expect(trigger.attributes('aria-expanded')).toBe('true')
  }
  expect(help[0].text()).toContain('sk doctor <库>')
  expect(help[0].text()).toContain('不会运行检查')
  expect(help[1].text()).toContain('sk backup <库>')
  expect(help[1].text()).toContain('sk backup-verify <快照>')
  expect(help[1].text()).toContain('sk restore <库> <快照>')
  expect(help[1].text()).toContain('不会创建快照或执行恢复')
  expect(view.text()).toContain('数据库恢复快照不等于完整库备份')
  expect(window.shiliao!.libraries.upgrade).not.toHaveBeenCalled()
})

it('preserves the available explicit backup-and-upgrade action and its busy guard', async () => {
  const library = useLibraryStore()
  library.value.mode = 'needs_upgrade'; library.value.target_schema = 11
  const upgrade = vi.spyOn(library, 'upgrade').mockResolvedValue(undefined)
  const view = render()
  const button = view.findAll('button').find(item => item.text() === '确认备份并升级')!
  expect(button.attributes('disabled')).toBeUndefined()
  await button.trigger('click')
  expect(upgrade).toHaveBeenCalledTimes(1)
  library.active = true
  await view.vm.$nextTick()
  expect(button.attributes()).toHaveProperty('disabled')
})

function upgradingTask() {
  const library = useLibraryStore()
  library.value.mode = 'needs_upgrade'
  library.value.target_schema = 18
  return ref<TaskSnapshot>({
    task_id: 'upgrade', kind: 'upgrade', library_generation: 'g', state: 'running', sequence: 1,
    completed: 2, total: 10, message: '打包数据库并计算校验值',
    maintenance_detail: { completed: 3 * 1024 ** 3, total: 8 * 1024 ** 3, unit: 'bytes',
      elapsed: 96, eta_seconds: 484, step_eta_seconds: 115 },
  })
}

it('keeps step count, bytes and estimates separate and times long checks without inventing work', async () => {
  vi.useFakeTimers()
  const task = upgradingTask()
  const view = render(task)
  expect(view.get('[aria-label="升级进度"]').attributes('aria-valuenow')).toBe('20')
  expect(view.get('[aria-label="当前步骤进度"]').attributes('aria-valuenow')).toBe('37.5')
  expect(view.text()).toContain('3 GiB / 8 GiB')
  expect(view.text()).toContain('升级预计还需 8 分 4 秒')
  expect(view.text()).toContain('本步预计还需 1 分 55 秒')
  vi.advanceTimersByTime(3000)
  await nextTick()
  expect(view.text()).toContain('已用 1 分 39 秒')
  expect(view.text()).toContain('升级预计还需 8 分 1 秒')
  task.value = { ...task.value, message: '检查数据库完整性', completed: 5,
    maintenance_detail: { elapsed: 300, completed: 0, total: 0, unit: '', eta_seconds: 2 } }
  await nextTick()
  expect(view.text()).toContain('第 6 步 · 检查数据库完整性')
  expect(view.text()).not.toContain('本步预计还需')
  expect(view.find('[aria-label="当前步骤进度"]').exists()).toBe(false)
  vi.advanceTimersByTime(1500)
  task.value = { ...task.value, sequence: 3, maintenance_detail: { ...task.value.maintenance_detail! } }
  await nextTick()
  vi.advanceTimersByTime(1500)
  await nextTick()
  expect(view.text()).toContain('已用 5 分 3 秒')
  expect(view.text()).toContain('正在估算升级剩余时间')
  expect(view.get('[aria-label="升级进度"]').attributes('aria-valuenow')).toBe('50')
  expect(view.text()).not.toContain('还需 0 秒')
})

it('localizes item and index counts, hides stale events and never reports an extra step', async () => {
  const task = upgradingTask()
  const view = render(task)
  task.value.maintenance_detail = { completed: 2000, total: 0, unit: 'items', elapsed: 99 }
  await nextTick()
  expect(view.text()).toContain('已清点 2,000 件')
  expect(view.find('[aria-label="当前步骤进度"]').exists()).toBe(false)
  task.value.maintenance_detail = { completed: 3000, total: 5000, unit: 'items', elapsed: 100 }
  await nextTick()
  expect(view.text()).toContain('3,000 / 5,000 件')
  task.value.maintenance_detail = { completed: 2, total: 3, unit: 'indexes', elapsed: 101 }
  await nextTick()
  expect(view.text()).toContain('2 / 3 项索引')
  task.value = { ...task.value, state: 'done', completed: 10, message: '已完成' }
  await nextTick()
  expect(view.text()).toContain('已完成 10 / 10 步')
  expect(view.get('[aria-label="升级进度"]').attributes('aria-valuenow')).toBe('100')
  expect(view.text()).not.toMatch(/第 11 步|剩余时间|项索引/)
  useLibraryStore().value.generation = 'changed'
  await nextTick()
  expect(view.find('[aria-label="升级进度"]').exists()).toBe(false)
})

it.each(['failed', 'cancelled', 'stopping'] as const)('removes the countdown for %s without completing unfinished steps', async state => {
  const task = upgradingTask()
  const view = render(task)
  task.value = { ...task.value, state, message: '升级未完成' }
  await nextTick()
  expect(view.text()).not.toMatch(/预计还需|剩余时间/)
  expect(view.get('[aria-label="升级进度"]').attributes('aria-valuenow')).toBe('20')
  expect(view.find('[aria-label="当前步骤进度"]').exists()).toBe(false)
})
