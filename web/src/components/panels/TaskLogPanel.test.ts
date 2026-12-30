import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import type { TaskSnapshot } from '../../../electron/contracts'
import type { PanelTab } from '../../domain/panels'
import TaskLogPanel from './TaskLogPanel.vue'

const running: TaskSnapshot = {
  task_id: 'first', session_id: 'session', state: 'running',
  sequence: 1, total: 10, completed: 3, message: '正在处理合成文献',
}
let wrapper: VueWrapper
let push: (data: TaskSnapshot) => void
const unsubscribe = vi.fn()

function open(snapshot: () => Promise<TaskSnapshot>, cancel = vi.fn(), taskId = 'current') {
  const tab: PanelTab = {
    id: 'task', kind: 'taskLog', title: '任务 #7', resourceKey: 'task:' + taskId,
    pinned: true, dirty: false, stateVersion: 1, state: { taskId },
  }
  vi.stubGlobal('shiliao', {
    tasks: {
      snapshot, cancel,
      onChanged: (callback: typeof push) => {
        push = callback
        return unsubscribe
      },
    },
  })
  wrapper = mount(TaskLogPanel, { props: { tab } })
  return tab
}

afterEach(() => {
  wrapper.unmount()
  expect(unsubscribe).toHaveBeenCalledOnce()
  unsubscribe.mockClear()
  vi.unstubAllGlobals()
})

it('区分读取、错误和空闲，不把待确定总数显示为正在处理', async () => {
  open(async () => { throw Error('记录不存在') })
  expect(wrapper.text()).toContain('正在读取任务进程')
  await flushPromises()
  expect(wrapper.get('[role=alert]').text()).toContain('任务历史')
  push({ ...running, state: 'idle', task_id: null, completed: 0, total: 0 })
  await flushPromises()
  expect(wrapper.get('[role=status]').text()).toBe('当前没有运行中的任务。')
  expect(wrapper.find('[role=progressbar], [role=alert], button').exists()).toBe(false)
})

it('固定任务忽略其他任务和过期状态，停止等待期间不可重复操作', async () => {
  let finish!: (snapshot: TaskSnapshot) => void
  const cancel = vi.fn(() => new Promise<TaskSnapshot>(resolve => { finish = resolve }))
  const tab = open(async () => running, cancel, 'first')
  await flushPromises()
  expect(tab.title).toBe('任务 #7')
  expect(wrapper.get('[role=progressbar]').attributes('aria-valuenow')).toBe('30')
  push({ ...running, task_id: 'other', completed: 10, sequence: 8 })
  push({ ...running, completed: 1, sequence: 0 })
  await wrapper.get('button').trigger('click')
  expect(wrapper.get('button').attributes('disabled')).toBeDefined()
  expect(wrapper.get('[role=status]').text()).toContain('3 / 10 · 运行中')
  await wrapper.get('button').trigger('click')
  expect(cancel).toHaveBeenCalledExactlyOnceWith('first')
  finish({ ...running, state: 'cancelled', sequence: 2 })
  await flushPromises()
  expect(wrapper.text()).toContain('已取消')
  expect(wrapper.find('button').exists()).toBe(false)
})

it('旧任务停止的迟到回执不能覆盖新的当前任务', async () => {
  let finish!: (snapshot: TaskSnapshot) => void
  open(async () => running, vi.fn(() => new Promise<TaskSnapshot>(resolve => { finish = resolve })))
  await flushPromises()
  await wrapper.get('button').trigger('click')
  push({ ...running, task_id: 'second', session_id: 'new', message: '新任务', total: 0 })
  finish({ ...running, sequence: 100, state: 'cancelled' })
  await flushPromises()
  expect(wrapper.text()).toContain('新任务')
  expect(wrapper.text()).not.toContain('已取消')
  expect(wrapper.get('[role=progressbar]').attributes('aria-valuenow')).toBeUndefined()
  expect(wrapper.get('button').attributes('disabled')).toBeUndefined()
})

it('停止失败的原因保留到重试或任务结束', async () => {
  open(async () => running, vi.fn().mockRejectedValue(Error('停止请求未受理')))
  await flushPromises()
  await wrapper.get('button').trigger('click')
  await flushPromises()
  push({ ...running, sequence: 2, completed: 6 })
  await flushPromises()
  expect(wrapper.get('[role=alert]').text()).toBe('停止请求未受理')
  expect(wrapper.get('button').attributes('disabled')).toBeUndefined()
  push({ ...running, state: 'done', sequence: 3, completed: 10 })
  await flushPromises()
  expect(wrapper.find('[role=alert]').exists()).toBe(false)
  expect(wrapper.text()).toContain('已完成')
})
