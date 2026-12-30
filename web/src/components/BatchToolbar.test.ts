import { createPinia, setActivePinia } from 'pinia'
import { mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it } from 'vitest'
import BatchToolbar from './BatchToolbar.vue'
import { useWorkbenchStore } from '../stores/workbench'

let wrapper: ReturnType<typeof mount> | undefined
beforeEach(() => {
  delete window.shiliao
  setActivePinia(createPinia())
  useWorkbenchStore().checkedIds = new Set([1, 2])
})
afterEach(() => { wrapper?.unmount(); wrapper = undefined })

it('labels unsupported operations before opening their target and CLI explanations', async () => {
  wrapper = mount(BatchToolbar)
  for (const [label, kind] of [['导出正文', 'export'], ['编辑标签', 'tags']]) {
    const button = wrapper.findAll('button').find(item => item.text() === `${label}（暂未接入）`)!
    expect(button.attributes('title')).toContain('CLI 替代用法')
    await button.trigger('click')
    expect(wrapper.emitted('open')?.at(-1)).toEqual([kind])
  }
  const citeButton = wrapper.findAll('button').find(item => item.text() === '引用')!
  expect(citeButton.attributes('title')).toContain('Zotero')
  await citeButton.trigger('click')
  expect(wrapper.emitted('open')?.at(-1)).toEqual(['cite'])
  expect(wrapper.emitted('action')).toBeUndefined()
})

it('preserves available operations and identifies the selection preview as read only', async () => {
  wrapper = mount(BatchToolbar)
  await wrapper.findAll('button').find(item => item.text() === '查看目标（只读预览）')!.trigger('click')
  expect(wrapper.emitted('open')?.at(-1)).toEqual(['more'])
  const remove = wrapper.findAll('button').find(item => item.text() === '删除')!
  expect(remove.attributes('disabled')).toBeUndefined()
  await remove.trigger('click')
  expect(wrapper.emitted('open')?.at(-1)).toEqual(['delete'])
  await wrapper.findAll('button').find(item => item.text() === '批量 OCR')!.trigger('click')
  expect(wrapper.emitted('action')).toEqual([['ocr']])
  await wrapper.findAll('button').find(item => item.text() === '清空选择')!.trigger('click')
  expect(useWorkbenchStore().selectedCount).toBe(0)
})
