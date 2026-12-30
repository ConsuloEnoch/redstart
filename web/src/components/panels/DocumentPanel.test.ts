import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { nextTick, reactive } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import DocumentPanel from './DocumentPanel.vue'
import { demoDocuments, emptyQuery, type CatalogueDocument } from '../../domain/catalogue'
import type { PanelTab } from '../../domain/panels'
import { useLibraryStore } from '../../stores/library'
import { useWorkbenchStore } from '../../stores/workbench'
import type { ElectronApi, PageResponse } from '../../../electron/contracts'

const generation = 'reader-generation', libraryPath = 'D:/synthetic-reader'
const canonical = (fields: Partial<CatalogueDocument> = {}): CatalogueDocument => ({ ...structuredClone(demoDocuments[0]!), id: 77, pages: 4, title: '原题名', author: '原责任者', publisher: '原出版者', ...fields })
const pageResponse = (fields: Partial<PageResponse> = {}): PageResponse => ({ generation, doc: canonical(), page: 4, label: '十二', status: 'done', segments: [{ text: '首行\n', hit: false }, { text: '铁路', hit: true }, { text: `\n${'NoSpaces'.repeat(160)}\n末行`, hit: false }], totalChars: 10, nextOffset: 10, textVersion: 'text-v1', ...fields })
let wrapper: VueWrapper | undefined
let tab: PanelTab
let readPage: ReturnType<typeof vi.fn>
beforeEach(() => {
  setActivePinia(createPinia())
  useLibraryStore().value = { mode: 'ready', generation, path: libraryPath, name: '合成阅读库', schema_version: 11, target_schema: 11, pending_migrations: [], counts: {}, warnings: [] }
  readPage = vi.fn(async () => pageResponse())
  window.shiliao = { catalogue: { page: readPage } } as unknown as ElectronApi
  useWorkbenchStore().enterContext(true, generation, libraryPath)
  tab = reactive({ id: 'reader-tab', kind: 'document', title: '原题名', resourceKey: 'document:reader-generation:77', pinned: false, dirty: false, stateVersion: 1, state: { docId: 77, page: 4, libraryGeneration: generation, libraryPath, document: canonical(), scrollTop: 240, scrollLeft: 0, searchContext: { version: 1, query: { ...emptyQuery(), keyword: '铁路' }, pages: [1, 4] }, hitNavigator: { open: false, collapsed: false } } })
})
afterEach(() => { wrapper?.unmount(); wrapper = undefined; delete window.shiliao; vi.restoreAllMocks() })
async function open() { wrapper = mount(DocumentPanel, { props: { tab }, attachTo: document.body }); await flushPromises(); await nextTick() }

describe('document reading layout and metadata', () => {
  it('defaults to wrapping and preserves exact text, hits, page and scroll while toggling original lines', async () => {
    await open()
    const content = wrapper!.get('.reader-text'), original = content.element.textContent
    expect(original).toBe(pageResponse().segments.map(segment => segment.text).join(''))
    expect(wrapper!.get('mark').text()).toBe('铁路')
    const body = wrapper!.get('.document-text').element as HTMLElement
    body.scrollTop = 325
    await wrapper!.get('.document-text').trigger('scroll')
    const search = structuredClone(JSON.parse(JSON.stringify(tab.state.searchContext)))
    const toggle = wrapper!.get('[aria-label="保留原行"]')
    expect(toggle.attributes('aria-pressed')).toBe('false')
    await toggle.trigger('click'); await nextTick()
    expect(toggle.attributes('aria-pressed')).toBe('true')
    expect(tab.state.preserveLines).toBe(true)
    expect(wrapper!.get('.reader-text').classes()).toContain('preserve-lines')
    await toggle.trigger('click'); await nextTick()
    expect(toggle.attributes('aria-pressed')).toBe('false')
    expect(wrapper!.get('.reader-text').element.textContent).toBe(original)
    expect(wrapper!.get('mark').text()).toBe('铁路')
    expect(tab.state.page).toBe(4)
    expect(tab.state.scrollTop).toBe(325)
    expect(tab.state.searchContext).toEqual(search)
    expect(readPage).toHaveBeenCalledTimes(1)
  })

  it('retains original-line preference and scrolling when the same tab is remounted', async () => {
    tab.state.preserveLines = true
    tab.state.scrollLeft = 92
    await open()
    expect(wrapper!.get('[aria-label="保留原行"]').attributes('aria-pressed')).toBe('true')
    const body = wrapper!.get('.document-text').element as HTMLElement
    expect(body.scrollTop).toBe(240)
    expect(body.scrollLeft).toBe(92)
    wrapper!.unmount(); wrapper = undefined
    await open()
    expect(wrapper!.get('[aria-label="保留原行"]').attributes('aria-pressed')).toBe('true')
    expect((wrapper!.get('.document-text').element as HTMLElement).scrollTop).toBe(240)
  })

  it('updates loaded metadata from the canonical tab record without reloading or clearing reading state', async () => {
    await open()
    const body = wrapper!.get('.document-text').element as HTMLElement
    body.scrollTop = 366
    await wrapper!.get('.document-text').trigger('scroll')
    const search = JSON.parse(JSON.stringify(tab.state.searchContext))
    const published = canonical({ title: '保存后的新题名', author: '新责任者', publisher: '新出版者', year: 1954 })
    tab.state.document = published
    tab.state.metadataRevision = 1
    await nextTick()
    expect(wrapper!.get('.document-heading strong').text()).toBe('保存后的新题名')
    expect(wrapper!.get('.document-heading small').text()).toContain('新责任者 · 1954 · 新出版者')
    expect(wrapper!.get('.page-kicker').text()).toContain('扫描第 4 页')
    expect(wrapper!.get('mark').text()).toBe('铁路')
    expect(tab.state.page).toBe(4)
    expect(tab.state.scrollTop).toBe(366)
    expect(body.scrollTop).toBe(366)
    expect(tab.state.searchContext).toEqual(search)
    expect(readPage).toHaveBeenCalledTimes(1)
  })

  it('does not let a late page chunk overwrite metadata saved during the load', async () => {
    let resolveChunk!: (value: PageResponse) => void
    readPage.mockReset().mockResolvedValueOnce(pageResponse({ segments: [{ text: '铁路', hit: true }], totalChars: 20, nextOffset: 2 }))
      .mockImplementationOnce(() => new Promise<PageResponse>(resolve => { resolveChunk = resolve }))
    await open()
    expect(readPage).toHaveBeenCalledTimes(2)
    const published = canonical({ title: '加载期间保存的题名', author: '已保存责任者' })
    tab.state.document = published
    tab.state.metadataRevision = 1
    await nextTick()
    resolveChunk(pageResponse({ segments: [{ text: '\n后续正文', hit: false }], totalChars: 20, nextOffset: 20 }))
    await flushPromises()
    expect(wrapper!.get('.document-heading strong').text()).toBe(published.title)
    expect(wrapper!.get('.reader-text').element.textContent).toBe('铁路\n后续正文')
    expect((tab.state.document as CatalogueDocument).title).toBe(published.title)
    expect(useWorkbenchStore().documentById(77)?.title).toBe(published.title)
    expect(tab.title).toBe(published.title)
    expect(tab.state.page).toBe(4)
    expect(readPage).toHaveBeenCalledTimes(2)
  })

  it('ignores a mismatched document cache update', async () => {
    await open()
    tab.state.document = canonical({ id: 88, title: '另一文献' })
    tab.state.metadataRevision = 1
    await nextTick()
    expect(wrapper!.get('.document-heading strong').text()).toBe('原题名')
    expect(readPage).toHaveBeenCalledTimes(1)
  })
})