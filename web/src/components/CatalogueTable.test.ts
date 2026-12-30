import { afterEach, beforeEach, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { mount, type VueWrapper } from '@vue/test-utils'
import { useWorkbenchStore } from '../stores/workbench'
import CatalogueTable from './CatalogueTable.vue'
import CatalogueHitPages from './CatalogueHitPages.vue'

let wrapper: VueWrapper
beforeEach(() => { setActivePinia(createPinia()); const store=useWorkbenchStore();store.draft.keyword='铁路';store.applyDraft();wrapper=mount(CatalogueTable) })
afterEach(() => wrapper.unmount())

it('sorts hit-page counts from the table header, with most hits first and a reversible direction', async () => {
  const store=useWorkbenchStore()
  const sort=wrapper.findAll('thead button').find(button=>button.text()==='命中页数')!
  await sort.trigger('click')
  expect(store.preferences).toMatchObject({sortKey:'hits',descending:true})
  expect(wrapper.get('th[aria-sort="descending"]').text()).toContain('命中页数')
  const counts=store.pageRows.map(doc=>store.hitMap.get(doc.id)!.length)
  expect(counts).toEqual([...counts].sort((a,b)=>b-a))
  await sort.trigger('click')
  expect(wrapper.get('th[aria-sort="ascending"]').text()).toContain('命中页数')
})

it('keeps cross-page selection and scope while sorting the same result set', async () => {
  const store=useWorkbenchStore();store.setPageSize(20);await wrapper.vm.$nextTick()
  const firstId=store.pageRows[0].id
  await wrapper.get('tbody tr [role=checkbox]').trigger('click')
  store.setPage(1);await wrapper.vm.$nextTick()
  const otherId=store.pageRows[0].id
  await wrapper.get('tbody tr [role=checkbox]').trigger('click')
  store.sortBy('hits')
  expect(new Set(store.checkedIds)).toEqual(new Set([firstId,otherId]))
  store.scopeSelected()
  expect(new Set(store.results.map(doc=>doc.id))).toEqual(new Set([firstId,otherId]))
})

it('keeps scan-page links independent of row opening', async () => {
  const button=wrapper.get('tbody tr .hit-pages button')
  await button.trigger('click')
  expect(wrapper.emitted('openHit')?.[0]).toEqual([1,1])
  expect(wrapper.emitted('expand')).toBeUndefined()
})

it('opens the actual last page from a long hit strip and keeps one keyboard entry', async () => {
  const hits = Array.from({ length: 2000 }, (_, i) => ({
    pageNo: i + 1, label: i === 1999 ? '末卷' : undefined, text: '', snippet: '',
  }))
  const strip = mount(CatalogueHitPages, { props: { hits } })
  try {
    const first = strip.get('button[tabindex="0"]')
    await first.trigger('keydown', { key: 'End' })
    const last = strip.get('[data-hit-index="1999"]')
    expect(last.attributes('aria-label')).toBe('打开原书 末卷 · 扫描 2000')
    expect(strip.findAll('button[tabindex="0"]')).toHaveLength(1)
    expect(strip.findAll('button').length).toBeLessThan(20)
    await last.trigger('click')
    expect(strip.emitted('open')).toEqual([[2000]])
    await last.trigger('keydown', { key: 'Home' })
    expect(strip.get('button[tabindex="0"]').attributes('data-hit-index')).toBe('0')
  } finally {
    strip.unmount()
  }
})

it('migrates obsolete group preferences to tables and retains compatible sort extensions', () => {
  const store=useWorkbenchStore();store.setSort('hits',true)
  const saved={...store.preferencePayload(),searchResultView:'groups' as const}
  expect(saved).toMatchObject({sortKey:'id',descending:false,resultSortKey:'hits',resultSortDescending:true})
  store.hydratePreferences(saved)
  expect(store.preferences).toMatchObject({sortKey:'hits',descending:true,searchResultView:'table'})
  expect(store.preferencePayload().searchResultView).toBe('table')
})

it('restores partial early preferences without losing panel flags or duplicating columns', () => {
  const store = useWorkbenchStore()
  const original = store.visibleColumns.map(c => c.key)
  store.hydratePreferences({ version: 1, sidebarCollapsed: true, timelineOpen: false })
  expect(store.preferences).toMatchObject({ sidebarCollapsed: true, timelineOpen: false, pageSize: 50, sortKey: 'id' })
  expect(store.visibleColumns.map(c => c.key)).toEqual(original)
  store.hydratePreferences({ columnOrder: ['title', 'title', 'unknown'], hiddenColumns: ['unknown'],
    columnWidths: { title: 268, publisher: -50 }, resultFontSize: 99 })
  expect(store.preferences.columnOrder[0]).toBe('title')
  expect(new Set(store.preferences.columnOrder).size).toBe(store.preferences.columnOrder.length)
  expect(store.preferences.columnWidths.title).toBe(268)
  expect(store.preferences.columnWidths.publisher).toBeGreaterThan(0)
  expect(store.preferencePayload().resultFontSize).toBe(14)
})
