import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { DOMWrapper, flushPromises, mount } from '@vue/test-utils'
import type { ElectronApi } from '../../electron/contracts'
import { demoDocuments } from '../domain/catalogue'
import { useLibraryStore } from '../stores/library'
import { useWorkbenchStore } from '../stores/workbench'
import CatalogueTable from './CatalogueTable.vue'
import CatalogueTools from './CatalogueTools.vue'
import EditionWorkspace from './EditionWorkspace.vue'

vi.mock('./reader/ReaderPdf.vue', () => ({ default: { template: '<div />' } }))

const mounted: ReturnType<typeof mount>[] = []
const original = window.shiliao

beforeEach(() => {
  setActivePinia(createPinia())
  const library = useLibraryStore()
  library.value = { ...library.value, generation: 'g1', mode: 'ready', path: 'D:/synthetic' }
  useWorkbenchStore().enterContext(true, 'g1', 'D:/synthetic')
})

afterEach(() => {
  mounted.splice(0).forEach(wrapper => wrapper.unmount())
  window.shiliao = original
  vi.restoreAllMocks()
})

it('keeps custom columns and manual edition hits on the modern catalogue table', async () => {
  const store = useWorkbenchStore()
  const hit = { version: 'v1', name: '手录稿', adopted: false, hitPages: 3, count: 4, firstPage: 'p1', revision: 'r1' }
  const doc = {
    ...demoDocuments[0], uuid: 'document', customValues: { test: { display: '民国' } },
    highestPages: 3, highestOccurrences: 4, versionHits: [hit],
  }
  store.installFields([{ id: 'test', name: '年代', active: true, revision: 1, kind: 'text', options: [] }])
  store.applied.keyword = '铁路'
  store.applied.textSource = 'manual'
  store.results = [doc]
  const wrapper = mount(CatalogueTable)
  mounted.push(wrapper)
  expect(wrapper.text()).toContain('民国')
  expect(wrapper.get('.hit-total').text()).toBe('3')
  expect(wrapper.get('.occurrence-total').text()).toBe('4')
  await wrapper.get('[aria-label="分版命中"] button').trigger('click')
  expect(wrapper.emitted('edition')?.[0]).toEqual([doc, hit])
  expect(wrapper.emitted('expand')).toBeUndefined()
  store.updateColumnWidth('custom.test', 180)
  expect(store.preferences.columnWidths['custom.test']).toBe(180)
  expect(store.preferencePayload().columnWidths['custom.test']).toBeUndefined()
  store.enterContext(true, 'g2', 'D:/other-synthetic')
  expect(store.visibleColumns.some(c => c.key.startsWith('custom.'))).toBe(false)
})

it('reports field list timeouts separately and retries only the read', async () => {
  const request = vi.fn().mockRejectedValueOnce(new Error('sidecar 请求超时：catalogue.admin'))
    .mockResolvedValue({ labels:{title:'题名'}, fields:[], nextOffset:null })
  window.shiliao = { cataloguing:{ request } } as unknown as ElectronApi
  const wrapper = mount(CatalogueTools)
  mounted.push(wrapper)
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toBe('著录字段读取超时。')
  await wrapper.findAll('button').find(b => b.text()==='重试读取字段')!.trigger('click')
  await flushPromises()
  expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  expect(request.mock.calls.map(args=>args[1])).toEqual(['fields','fields'])
})

it('preserves the open catalogue form during same-library refresh and guards unsaved input', async () => {
  const request = vi.fn().mockResolvedValue({ labels: { title: '题名' }, fields: [], nextOffset: null })
  window.shiliao = { cataloguing: { request } } as unknown as ElectronApi
  const screen = new DOMWrapper(document.body)
  const wrapper = mount(CatalogueTools, { attachTo: document.body })
  mounted.push(wrapper)
  await flushPromises()
  await wrapper.findAll('button').find(b => b.text() === '新建条目')!.trigger('click')
  await flushPromises()
  await screen.get('#entry-title').setValue('合成题名')
  const library = useLibraryStore()
  library.value = { ...library.value, counts: { documents: 2 } }
  await flushPromises()
  expect((screen.get('#entry-title').element as HTMLInputElement).value).toBe('合成题名')
  await screen.get('[aria-label="关闭弹窗"]').trigger('click')
  await flushPromises()
  expect(screen.get('[role="alertdialog"]').text()).toContain('放弃题录修改')
  expect(request.mock.calls.every(args => args[1] === 'fields')).toBe(true)
})

it('opens the matching edition revision and maps code point ranges to the text control', async () => {
  const p = { pageUuid: 'p1', pageNo: 1, head: 'r1', revisionId: 'r1', text: '𠮷版本', source: null, notes: [], links: [] }
  const request = vi.fn(async (_generation: string, operation: string) => {
    if (operation === 'edition-list') return {
      files: [], jobs: [], versions: [{ version_uuid: 'v1', kind: 'manual', is_adopted: 1, name: '手录稿', pages: 1 }],
    }
    if (operation === 'edition-pages') return { rows: [p], total: 1 }
    if (operation === 'edition-read') return p
    if (operation === 'edition-revisions') return { rows: [] }
    throw new Error('unexpected edition request')
  })
  window.shiliao = { cataloguing: { request } } as unknown as ElectronApi
  const wrapper = mount(EditionWorkspace, { attachTo: document.body, props: {
    document: { id: 1, uuid: 'doc', title: '合成题录' },
    location: { versionUuid: 'v1', pageUuid: 'p1', revisionId: 'r1', highlight: { from: 1, to: 3 } },
  } })
  mounted.push(wrapper)
  await flushPromises()
  const editor = document.querySelector<HTMLTextAreaElement>('#edition-content')!
  expect(editor.value).toBe('𠮷版本')
  expect(editor.value.slice(editor.selectionStart, editor.selectionEnd)).toBe('版本')
  expect(request).toHaveBeenCalledWith('g1', 'edition-read', expect.objectContaining({ page: 'p1', revision: 'r1', version: 'v1' }))
})
