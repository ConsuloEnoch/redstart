import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { nextTick, reactive } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import SourcePanel from './SourcePanel.vue'
import type { PanelTab } from '../../domain/panels'
import { useLibraryStore } from '../../stores/library'
import type { ElectronApi, SourceResource } from '../../../electron/contracts'

const rawText = `原始首行\n${'UnbrokenSource'.repeat(150)}\n末行\n`
const file = (format: string, id = 12): SourceResource => ({ file_id: id, document_id: 77, title: '合成文献', name: `合成原件${format}`, format, bytes: 3000, generation: 'reader-generation', url: `app://synthetic-source/${id}` })
let wrapper: VueWrapper | undefined
let tab: PanelTab
let fetchText: ReturnType<typeof vi.fn>
beforeEach(() => {
  setActivePinia(createPinia())
  useLibraryStore().value = { mode: 'ready', generation: 'reader-generation', path: 'D:/synthetic-reader', name: '合成原件库', schema_version: 11, target_schema: 11, pending_migrations: [], counts: {}, warnings: [] }
  window.shiliao = { catalogue: { sources: vi.fn(async () => ({ total: 1, offset: 0, rows: [file('.txt')] })) } } as unknown as ElectronApi
  fetchText = vi.fn(async () => ({ ok: true, text: async () => rawText }))
  vi.stubGlobal('fetch', fetchText)
  tab = reactive({ id: 'source-tab', kind: 'source', title: '原件', resourceKey: 'source:reader-generation:77', pinned: false, dirty: false, stateVersion: 1, state: { docId: 77, fileId: 12, page: 4, libraryGeneration: 'reader-generation', libraryPath: 'D:/synthetic-reader', scrollTop: 126, scrollLeft: 0 } })
})
afterEach(() => { wrapper?.unmount(); wrapper = undefined; delete window.shiliao; vi.unstubAllGlobals(); vi.restoreAllMocks() })
async function open() { wrapper = mount(SourcePanel, { props: { tab }, attachTo: document.body }); await flushPromises() }

describe('read-only text source layout', () => {
  it.each(['.txt', '.md'])('wraps %s by default and toggles original lines without rewriting or refetching the source', async format => {
    vi.mocked(window.shiliao!.catalogue.sources!).mockResolvedValue({ total: 1, offset: 0, rows: [file(format)] })
    await open()
    expect(wrapper!.get('pre').element.textContent).toBe(rawText)
    const toggle = wrapper!.get('[aria-label="保留原行"]')
    expect(toggle.attributes('aria-pressed')).toBe('false')
    const body = wrapper!.get('.source-actual-content').element as HTMLElement
    body.scrollTop = 244
    await wrapper!.get('.source-actual-content').trigger('scroll')
    await toggle.trigger('click'); await nextTick()
    expect(tab.state.preserveLines).toBe(true)
    expect(toggle.attributes('aria-pressed')).toBe('true')
    expect(wrapper!.get('pre').classes()).toContain('preserve-lines')
    await toggle.trigger('click'); await nextTick()
    expect(wrapper!.get('pre').element.textContent).toBe(rawText)
    expect(tab.state.scrollTop).toBe(244)
    expect(tab.state.page).toBe(4)
    expect(tab.state.fileId).toBe(12)
    expect(fetchText).toHaveBeenCalledTimes(1)
    expect(fetchText).toHaveBeenCalledWith('app://synthetic-source/12')
  })

  it('restores original-line mode and saved source scroll on remount', async () => {
    tab.state.preserveLines = true
    tab.state.scrollLeft = 45
    await open()
    const body = wrapper!.get('.source-actual-content').element as HTMLElement
    expect(body.scrollTop).toBe(126)
    expect(body.scrollLeft).toBe(45)
    expect(wrapper!.get('[aria-label="保留原行"]').attributes('aria-pressed')).toBe('true')
  })

  it('ignores temporary zero scroll while reloading the same file and restores the saved position', async () => {
    let resolveRead!: (value: { ok: boolean; text: () => Promise<string> }) => void
    fetchText.mockImplementationOnce(() => new Promise(resolve => { resolveRead = resolve }))
    tab.state.preserveLines = true
    tab.state.scrollLeft = 45
    await open()
    const body = wrapper!.get('.source-actual-content').element as HTMLElement
    body.scrollTop = 0
    body.scrollLeft = 0
    await wrapper!.get('.source-actual-content').trigger('scroll')
    expect(tab.state.scrollTop).toBe(126)
    expect(tab.state.scrollLeft).toBe(45)
    resolveRead({ ok: true, text: async () => rawText })
    await flushPromises()
    expect(body.scrollTop).toBe(126)
    expect(body.scrollLeft).toBe(45)
    body.scrollTop = 188
    await wrapper!.get('.source-actual-content').trigger('scroll')
    expect(tab.state.scrollTop).toBe(188)
  })

  it('retains the saved position when unmounted before a source read finishes', async () => {
    let resolveRead!: (value: { ok: boolean; text: () => Promise<string> }) => void
    fetchText.mockImplementationOnce(() => new Promise(resolve => { resolveRead = resolve }))
    await open()
    const body = wrapper!.get('.source-actual-content').element as HTMLElement
    body.scrollTop = 0
    await wrapper!.get('.source-actual-content').trigger('scroll')
    const saved = JSON.parse(JSON.stringify(tab.state))
    wrapper!.unmount(); wrapper = undefined
    resolveRead({ ok: true, text: async () => rawText })
    await flushPromises()
    expect(tab.state).toEqual(saved)
    expect(tab.state.scrollTop).toBe(126)
  })

  it('ignores a previous-library response and scroll events after the active library changes', async () => {
    let resolveRead!: (value: { ok: boolean; text: () => Promise<string> }) => void
    fetchText.mockImplementationOnce(() => new Promise(resolve => { resolveRead = resolve }))
    await open()
    const saved = JSON.parse(JSON.stringify(tab.state))
    const library = useLibraryStore()
    library.value = { ...library.value, generation: 'another-generation', path: 'D:/another-synthetic' }
    await nextTick()
    const body = wrapper!.get('.source-actual-content').element as HTMLElement
    body.scrollTop = 0
    await wrapper!.get('.source-actual-content').trigger('scroll')
    resolveRead({ ok: true, text: async () => '旧库迟到正文' })
    await flushPromises()
    expect(tab.state).toEqual(saved)
    expect(wrapper!.get('pre').element.textContent).toBe('')
    expect(wrapper!.get('.error-text').text()).toContain('请先打开该原件所属')
  })

  it('does not add text wrapping controls or fetch a PDF preview as text', async () => {
    vi.mocked(window.shiliao!.catalogue.sources!).mockResolvedValue({ total: 1, offset: 0, rows: [file('.pdf')] })
    await open()
    expect(wrapper!.find('[aria-label="保留原行"]').exists()).toBe(false)
    expect(wrapper!.get('iframe').attributes('src')).toBe('app://synthetic-source/12')
    expect(fetchText).not.toHaveBeenCalled()
  })

  it('keeps the current source when an earlier text request arrives late', async () => {
    let resolveOld!: (value: { ok: boolean; text: () => Promise<string> }) => void
    fetchText.mockReset().mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve }))
      .mockResolvedValueOnce({ ok: true, text: async () => '最新原件\n正文' })
    vi.mocked(window.shiliao!.catalogue.sources!).mockResolvedValue({ total: 2, offset: 0, rows: [file('.txt'), file('.md', 13)] })
    wrapper = mount(SourcePanel, { props: { tab }, attachTo: document.body })
    await flushPromises()
    await wrapper!.findAll('.source-panel-choices button')[1]!.trigger('click')
    await flushPromises()
    expect(tab.state.scrollTop).toBe(0)
    expect(tab.state.scrollLeft).toBe(0)
    const body = wrapper!.get('.source-actual-content').element as HTMLElement
    body.scrollTop = 77
    await wrapper!.get('.source-actual-content').trigger('scroll')
    resolveOld({ ok: true, text: async () => '过期原件' })
    await flushPromises()
    expect(wrapper!.get('pre').element.textContent).toBe('最新原件\n正文')
    expect(tab.state.fileId).toBe(13)
    expect(tab.state.scrollTop).toBe(77)
  })
})
