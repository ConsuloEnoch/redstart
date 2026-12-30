import { expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { reactive } from 'vue'
import { emptyQuery } from '../../domain/catalogue'
import type { PanelTab } from '../../domain/panels'
import DockedHitNavigator from './DockedHitNavigator.vue'
import { PanelLeftOpen, PanelLeftClose, PanelTopOpen } from '@lucide/vue'

function open() {
  const tab = reactive({ id: 't', kind: 'document', title: '合成文献', state: {
    searchContext: { version: 1, query: { ...emptyQuery(), keyword: '南京' }, pages: [1, 7, 276] },
    hitNavigator: { open: true, collapsed: false, dockedExpanded: false },
  } }) as unknown as PanelTab
  return { tab, wrapper: mount(DockedHitNavigator, { props: { tab, page: 7, generation: 'g', docId: 1,
    documentUuid: 'd', visible: true }, global: { stubs: { HitSectionList:true } } }) }
}

it('keeps a compact summary and a single section list with placement-aware controls', async () => {
  const { wrapper, tab } = open()
  expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
  expect(wrapper.text()).toContain('本书 3 个命中页')
  expect(wrapper.text()).not.toContain('本页高亮')
  expect(wrapper.text()).not.toContain('页码列表')
  expect(wrapper.findComponent(PanelTopOpen).exists()).toBe(true)
  await wrapper.setProps({sideAvailable:true})
  expect(wrapper.findComponent(PanelLeftOpen).exists()).toBe(true)
  await wrapper.get('[aria-label="展开命中段落列表"]').trigger('click')
  expect((tab.state.hitNavigator as any).dockedExpanded).toBe(true)
  expect(wrapper.attributes('data-expanded')).toBe('true')
  expect(wrapper.findComponent(PanelLeftClose).exists()).toBe(true)
  wrapper.unmount()
})

it('hides the whole navigation without discarding the expansion state or query snapshot', async () => {
  const { wrapper, tab } = open()
  await wrapper.setProps({ dirty: true })
  await wrapper.get('[aria-label="展开命中段落列表"]').trigger('click')
  await wrapper.get('[aria-label="隐藏检索导航"]').trigger('click')
  expect((tab.state.hitNavigator as any).open).toBe(false)
  expect((tab.state.hitNavigator as any).dockedExpanded).toBe(true)
  expect(wrapper.emitted('hide')).toHaveLength(1)
  expect(wrapper.getComponent({name:'HitSectionList'}).props('visible')).toBe(false)
  expect(wrapper.text()).toContain('全文：南京')
  expect((tab.state.searchContext as any).query.keyword).toBe('南京')
  wrapper.unmount()
})
