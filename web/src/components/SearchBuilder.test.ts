import { afterEach, beforeEach, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { mount } from '@vue/test-utils'
import { Select, SelectItem } from '@/components/ui/select'
import { operatorLabels } from '../domain/catalogue'
import { useWorkbenchStore } from '../stores/workbench'
import SearchBuilder from './SearchBuilder.vue'

let wrapper: ReturnType<typeof mount>
function selectFor(label: string) {
  const select = wrapper.findAllComponents(Select).find(item =>
    item.find('[role="combobox"][aria-label="' + label + '"]').exists())
  if (!select) throw Error('未找到选择器 ' + label)
  return select
}
beforeEach(() => { setActivePinia(createPinia()); wrapper = mount(SearchBuilder) })
afterEach(() => wrapper.unmount())

it('uses one operation label source for the main row and every condition', async () => {
  await wrapper.get('.add-condition').trigger('click')
  for (const label of ['主检索匹配方式', '第 2 行匹配方式']) {
    const select = selectFor(label)
    expect(select.findAllComponents(SelectItem).map(option => option.text())).toEqual(['contains', 'eq', 'prefix', 'not'].map(op => operatorLabels[op as keyof typeof operatorLabels]))
    expect(select.text()).not.toContain('精确')
    select.vm.$emit('update:modelValue', 'eq')
  }
  const store = useWorkbenchStore()
  expect(store.draft.keywordOp).toBe('eq')
  expect(store.draft.conditions[0].op).toBe('eq')
})

it('submits groups on Enter/form submit and preserves results/checks on invalid input', async () => {
  const store = useWorkbenchStore()
  const input = wrapper.get('input[aria-label="全文检索式"]')
  await input.setValue('(铁路 OR 教育) AND 师资')
  expect(store.total).toBe(123)
  await wrapper.get('form').trigger('submit')
  expect(store.total).toBe(31)
  store.toggleChecked(store.results[0].id)
  const checks = [...store.checkedIds]
  await input.setValue('(铁路 OR)')
  await wrapper.get('form').trigger('submit')
  expect(store.total).toBe(31)
  expect([...store.checkedIds]).toEqual(checks)
  expect(store.applied.keyword).toBe('(铁路 OR 教育) AND 师资')
  expect(input.attributes('aria-invalid')).toBe('true')
  expect(input.attributes('aria-describedby')).toContain(wrapper.get('[role="alert"]').attributes('id'))
  expect(wrapper.find('#search-syntax-hint').exists()).toBe(false)
  expect(input.attributes('title')).toBeUndefined()
})

it('associates a negative condition syntax error with its own input', async () => {
  await wrapper.get('.add-condition').trigger('click')
  selectFor('第 2 行匹配方式').vm.$emit('update:modelValue', 'not')
  const input = wrapper.get('input[aria-label="第 2 行全文关键词"]')
  await input.setValue('铁路 NEAR/101 教育')
  await wrapper.get('form').trigger('submit')
  expect(wrapper.get('[role="alert"]').text()).toContain('1–100')
  expect(input.attributes('aria-invalid')).toBe('true')
  expect(wrapper.get('input[aria-label="全文检索式"]').attributes('aria-invalid')).toBe('false')
})

it('keeps compact Boolean queries and condition controls without syntax hint text', async () => {
  const store=useWorkbenchStore()
  await wrapper.get('input[aria-label="全文检索式"]').setValue('铁路AND地方经济')
  await wrapper.get('form').trigger('submit')
  expect(store.total).toBe(31)
  expect(wrapper.find('#search-syntax-hint').exists()).toBe(false)
  expect(wrapper.text()).not.toContain('NEAR/5')
  expect(wrapper.get('input[aria-label="全文检索式"]').attributes('aria-describedby')).toBeUndefined()
  await wrapper.get('.add-condition').trigger('click')
  expect(wrapper.find('input[aria-label="第 2 行全文关键词"]').exists()).toBe(true)
})
