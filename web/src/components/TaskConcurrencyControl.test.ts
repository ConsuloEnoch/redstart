import { createPinia,setActivePinia } from 'pinia'
import { mount,flushPromises } from '@vue/test-utils'
import { beforeEach,afterEach,expect,it,vi } from 'vitest'
import type { ElectronApi,TaskConcurrencySettings } from '../../electron/contracts'
import { Select, SelectItem } from './ui/select'
import TaskConcurrencyControl from './TaskConcurrencyControl.vue'
import { useTaskPreferencesStore } from '../stores/taskPreferences'

const defaults:TaskConcurrencySettings={mode:'auto',limit:3,automatic_limit:3,configured_limit:null,running_count:2,pending_count:1}
let wrapper:ReturnType<typeof mount>|undefined
beforeEach(()=>{
  setActivePinia(createPinia())
  window.shiliao={tasks:{concurrency:vi.fn(async()=>({...defaults})),setConcurrency:vi.fn(async(value)=>({...defaults,...value,configured_limit:value.mode==='manual'?value.limit:null,limit:value.mode==='manual'?value.limit:3})),cancel:vi.fn()}} as unknown as ElectronApi
})
afterEach(()=>{wrapper?.unmount();wrapper=undefined;delete window.shiliao;vi.restoreAllMocks()})
it('loads user concurrency once across view mounts and changes the next-task limit without cancelling running work',async()=>{
  wrapper=mount(TaskConcurrencyControl);await flushPromises()
  expect(wrapper.findAllComponents(SelectItem).map(option=>option.text())).toEqual(['自动','1 篇','2 篇','3 篇','4 篇'])
  wrapper.getComponent(Select).vm.$emit('update:modelValue','1');await flushPromises()
  expect(window.shiliao!.tasks.setConcurrency).toHaveBeenCalledWith({mode:'manual',limit:1})
  expect(wrapper.emitted('changed')?.[0]?.[0]).toMatchObject({mode:'manual',limit:1,running_count:2})
  expect(window.shiliao!.tasks.cancel).not.toHaveBeenCalled()
  expect(wrapper.text()).toContain('降低并发不打断正在运行')
  wrapper.unmount();wrapper=mount(TaskConcurrencyControl);await flushPromises()
  expect(window.shiliao!.tasks.concurrency).toHaveBeenCalledTimes(1)
  expect(wrapper.getComponent(Select).props('modelValue')).toBe('1')
  wrapper.getComponent(Select).vm.$emit('update:modelValue','auto');await flushPromises()
  expect(window.shiliao!.tasks.setConcurrency).toHaveBeenLastCalledWith({mode:'auto'})
})
it('keeps the saved setting when persistence fails and reports the error inline',async()=>{
  vi.mocked(window.shiliao!.tasks.setConcurrency!).mockRejectedValue(new Error('偏好保存失败'))
  wrapper=mount(TaskConcurrencyControl);await flushPromises()
  wrapper.getComponent(Select).vm.$emit('update:modelValue','4');await flushPromises()
  expect(wrapper.getComponent(Select).props('modelValue')).toBe('auto')
  expect(useTaskPreferencesStore().settings?.mode).toBe('auto')
  expect(wrapper.get('[role="alert"]').text()).toBe('偏好保存失败')
})
