import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { defineComponent, h, nextTick, reactive, type Component } from 'vue'
import { emptyQuery } from '../../domain/catalogue'
import type { PanelTab } from '../../domain/panels'
import type { ReaderPage } from '../../readerData'

const mocks = vi.hoisted(() => ({
  library: null as any, workbench: null as any, panels: null as any,
  acquire: vi.fn(), call: vi.fn(), invalidate: vi.fn(), prefetch: vi.fn(), hits: vi.fn(), register: vi.fn(),
}))
vi.mock('../../stores/library', () => ({ useLibraryStore: () => mocks.library }))
vi.mock('../../stores/workbench', () => ({ useWorkbenchStore: () => mocks.workbench }))
vi.mock('../../stores/panels', () => ({ usePanelStore: () => mocks.panels }))
vi.mock('../../nativeViews', () => ({ suppressNativeViews: vi.fn() }))
vi.mock('./ReaderText.vue', () => ({ default: { name: 'ReaderText', template: '<div />' } }))
vi.mock('./ReaderPdf.vue', () => ({ default: { name: 'ReaderPdf', template: '<div />' } }))
vi.mock('./ReaderImage.vue', () => ({ default: { name: 'ReaderImage', template: '<div />' } }))
vi.mock('./ReaderNavigation.vue', () => ({ default: { name: 'ReaderNavigation', template: '<div />' } }))
vi.mock('../../readerData', () => ({
  acquireReaderPage: mocks.acquire, readerCall: mocks.call, invalidateReaderPages: mocks.invalidate,
  prefetchReaderPage: mocks.prefetch, readHitRanges: mocks.hits, registerReaderFlusher: mocks.register,
  readerError: (reason: any) => reason instanceof Error ? reason.message : String(reason),
}))

const TextStub = defineComponent({
  name: 'ReaderText', props: ['text', 'version', 'format', 'editable', 'annotations', 'highlights'],
  emits: ['change', 'annotations-change', 'selection'],
  setup(props, { emit, expose }) {
    expose({ getViewState: () => ({ scrollTop: 17 }), setViewState: vi.fn(), jumpTo: vi.fn(), getCursorOffset: () => 0, getSelection: () => undefined })
    return () => h('textarea', { 'data-test': 'reader-text', value: props.text, readonly: !props.editable,
      onInput: (event: Event) => emit('change', (event.target as HTMLTextAreaElement).value) })
  },
})
const MediaStub = defineComponent({
  props: { page: Number, linked: Boolean, url: String },
  emits: ['page-change'],
  setup(props, { expose, emit }) {
    expose({
      getViewState: () => ({}),
      stepPage: (delta: -1 | 1) => {
        if (props.linked) return false
        emit('page-change', (props.page ?? 1) + delta)
        return true
      },
    })
    return () => h('div', { 'data-test': 'media', 'data-linked': String(props.linked) }, String(props.page))
  },
})
const NavigationStub = defineComponent({ emits: ['dirty-change'], setup(_, { expose }) { expose({ requestClose: async () => true }); return () => h('aside') } })
const DialogStub = defineComponent({ props: ['open'], setup(props, { slots }) { return () => props.open ? h('div', { 'data-test': 'dialog' }, slots.default?.()) : null } })
const MenuStub = defineComponent({ emits: ['update:open'], setup(_, { slots }) { return () => h('div', slots.default?.()) } })
const MenuItemStub = defineComponent({ props: { disabled: Boolean }, emits: ['select'],
  setup(props, { slots }) { return () => h('button', { disabled: props.disabled }, slots.default?.()) } })
const menuStubs = { ContextMenu: MenuStub, ContextMenuItem: MenuItemStub, ContextMenuTrigger: true, ContextMenuContent: true }
const wrappers: VueWrapper[] = []
const version = (id: string) => id.repeat(64).slice(0, 64)

function deferred<T>() {
  let resolve!: (value: T) => void, reject!: (reason?: unknown) => void
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}
function page(number = 1, text = `正式第${number}页`, hash = version(String(number))): ReaderPage {
  return { text, meta: { generation: 'g1', page: number, pageId: number, pageUuid: `page-${number}`,
    documentUuid: 'doc-1', libraryUuid: 'library-1', textVersion: hash, textFormat: 'plain', sourceRefs: [],
    doc: { id: 1, title: '合成资料', pages: 3 } as any, label: null, status: 'done',
    segments: [{ text, hit: false }], totalChars: Array.from(text).length, nextOffset: Array.from(text).length } }
}
function tab(id = 'tab-1'): PanelTab {
  return reactive({ id, kind: 'document', resourceKey: 'document:g1:1', title: '合成资料', pinned: false,
    preview: false, dirty: false, stateVersion: 1, state: { docId: 1, page: 1, libraryPath: 'D:/synthetic-library',
      libraryGeneration: 'g1', readerMode: 'edit', document: { pages: 3 } } }) as PanelTab
}
function open(target = tab(), additionalStubs: Record<string, Component | boolean> = {}) {
  const wrapper = mount(ReaderSessionPanel, { props: { tab: target }, global: {
    stubs: { ReaderText: TextStub, ReaderPdf: MediaStub, ReaderImage: MediaStub, ReaderNavigation: NavigationStub,
      AlertDialog: DialogStub, AlertDialogContent: true, AlertDialogHeader: true, AlertDialogTitle: true,
      AlertDialogDescription: true, AlertDialogFooter: true, AlertDialogCancel: true,
      Dialog: DialogStub, DialogContent: true, DialogHeader: true, DialogTitle: true, DialogDescription: true,
      DialogFooter: true, TooltipProvider: true, Tooltip: true, TooltipTrigger: true, TooltipContent: true, ...additionalStubs },
    renderStubDefaultSlot: true,
  } })
  wrappers.push(wrapper)
  return { wrapper, tab: target }
}
function editor(wrapper: VueWrapper) { return wrapper.get('.reader-main-content textarea') }
function button(wrapper: VueWrapper, label: string) {
  const found = wrapper.findAll('button').find(item => item.text() === label)
  if (!found) throw new Error(`Missing button ${label}`)
  return found
}
function puts() { return mocks.call.mock.calls.filter(([operation]) => operation === 'draft-put').map(([, params]) => params) }
function commits() { return mocks.call.mock.calls.filter(([operation]) => operation === 'commit') }

import ReaderSessionPanel from './ReaderSessionPanel.vue'

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  mocks.library = reactive({ ready: true, value: { generation: 'g1', mode: 'ready', path: 'D:/synthetic-library' } })
  mocks.workbench = reactive({ preferences: { readerFontSize: 18 }, registerRecords: vi.fn() })
  mocks.panels = { openSource: vi.fn(), openDocument: vi.fn(), allTabs: [] }
  mocks.acquire.mockReset().mockImplementation(({ page: number }) => ({ promise: Promise.resolve(page(number)), release: vi.fn() }))
  mocks.invalidate.mockReset().mockResolvedValue(undefined)
  mocks.prefetch.mockReset().mockResolvedValue(undefined)
  mocks.hits.mockReset().mockResolvedValue([])
  mocks.register.mockReset().mockReturnValue(vi.fn())
  mocks.call.mockReset().mockImplementation(async (operation, params) => {
    if (operation === 'annotations-list' || operation === 'draft-list') return { rows: [], total: 0 }
    if (operation === 'previous') return { available: false, text: '', nextOffset: 0, totalChars: 0 }
    if (operation === 'draft-put') return { saved: true, draftId: params.draft_id, seq: params.seq }
    if (operation === 'draft-discard') return { discarded: true }
    if (operation === 'commit') return { saved: true, textVersion: version('s'), text: '已保存',
      pageId: params.page_id, pageUuid: params.page_uuid, commitId: params.commit_id, previousAvailable: true, annotations: [] }
    throw new Error(`Unhandled synthetic operation ${operation}`)
  })
  vi.stubGlobal('shiliao', undefined)
})
afterEach(async () => {
  for (const wrapper of wrappers.splice(0)) wrapper.unmount()
  await flushPromises()
  vi.clearAllTimers(); vi.useRealTimers(); vi.unstubAllGlobals()
})

describe('ReaderSessionPanel formal text and recoverable drafts', () => {
  it('shows a saved page label while typing without navigating and ignores a late hint', async () => {
    const waiting = deferred<{ rows: Array<{ scanPageNo: number; label: string }> }>()
    mocks.call.mockImplementation(async (operation, params) => {
      if (operation === 'annotations-list' || operation === 'draft-list') return { rows: [], total: 0 }
      if (operation === 'previous') return { available: false }
      if (operation === 'labels-list') return params.scan_page_no === 2 ? waiting.promise : { rows: [{ scanPageNo: 3, label: '卷一·三' }] }
      return { saved: true }
    })
    const { wrapper, tab: target } = open(); await flushPromises()
    const input = wrapper.get('input[aria-label="扫描页序号"]').element as HTMLInputElement
    input.value = '2'; input.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    await vi.advanceTimersByTimeAsync(130)
    input.value = '3'; input.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    await vi.advanceTimersByTimeAsync(130); await flushPromises()
    expect(wrapper.get('[aria-label="扫描页对应的原书页码"]').text()).toBe('原书页 卷一·三')
    expect(target.state.page).toBe(1)
    expect(mocks.acquire).toHaveBeenCalledTimes(1)
    waiting.resolve({ rows: [{ scanPageNo: 2, label: '过期的第二页' }] }); await flushPromises()
    expect(wrapper.text()).not.toContain('过期的第二页')
  })

  it.each(['markdown', 'plain'] as const)('automatically pairs %s OCR with its scan and follows scan turns', async (format) => {
    vi.stubGlobal('shiliao', { catalogue: { sources: vi.fn(async () => ({ rows: [
      { file_id: 7, format: '.pdf', url: 'app://renderer/scans.pdf', digest: 'scan-hash' },
      { file_id: 8, format: '.md', url: 'app://renderer/body.md' },
    ], total: 2 })) } })
    mocks.acquire.mockImplementation(({ page: number }) => {
      const result = page(number)
      result.meta.textFormat = format
      result.meta.sourceRefs = format === 'markdown' ? [{ fileId: 8, sourcePageNo: number, role: 'body' }] : []
      return { promise: Promise.resolve(result), release: vi.fn() }
    })
    const originalCall = mocks.call.getMockImplementation()!
    mocks.call.mockImplementation(async (operation, params) => operation === 'source-alignment'
      ? { alignment: { fileId: 7, pageCount: 3, sourceHash: 'scan-hash' } }
      : originalCall(operation, params))
    const { wrapper } = open(); await flushPromises()
    expect(wrapper.get('[data-test="media"]').text()).toBe('1')
    expect(wrapper.text()).not.toContain('确认对应')
    expect(wrapper.text()).not.toContain('手动选择对应页')
    await button(wrapper, '下一页').trigger('click'); await flushPromises()
    expect(wrapper.get('[data-test="media"]').text()).toBe('2')
    expect(mocks.call.mock.calls.filter(([operation]) => operation === 'source-alignment')).toHaveLength(1)
    expect(mocks.call.mock.calls.filter(([operation]) => operation === 'source-map')).toHaveLength(0)
  })
  it('protects unsaved navigation edits even after the text draft has been persisted', async () => {
    const { wrapper, tab: target } = open(); await flushPromises()
    wrapper.findComponent(NavigationStub).vm.$emit('dirty-change', true); await nextTick()
    expect(target.dirty).toBe(true); expect(target.state.draftSafe).toBe(false)
    await editor(wrapper).setValue('正文自动草稿')
    await vi.advanceTimersByTimeAsync(550); await flushPromises()
    expect(target.dirty).toBe(true); expect(target.state.draftSafe).toBe(false)
    wrapper.findComponent(NavigationStub).vm.$emit('dirty-change', false); await nextTick()
    expect(target.dirty).toBe(true); expect(target.state.draftSafe).toBe(true)
  })
  it('keeps the same PDF instance while following nonmatching physical page numbers and hides an unmapped original', async () => {
    const sources = vi.fn(async () => ({ rows: [{ file_id: 7, format: '.pdf', url: 'app://renderer/synthetic.pdf' }], total: 1 }))
    vi.stubGlobal('shiliao', { catalogue: { sources } })
    mocks.acquire.mockImplementation(({ page: number }) => {
      const result = page(number)
      result.meta.sourceRefs = number === 3 ? [] : [{ fileId: 7, sourcePageNo: number + 5, role: 'body' }]
      return { promise: Promise.resolve(result), release: vi.fn() }
    })
    const { wrapper } = open(); await flushPromises()
    const original = wrapper.get('[data-test="media"]').element
    expect(original.textContent).toBe('6')
    expect(original.getAttribute('data-linked')).toBe('true')
    await editor(wrapper).setValue('本页草稿')
    await wrapper.get('[data-test="media"]').trigger('keydown', { key: 'ArrowRight' }); await flushPromises()
    expect(puts().at(-1)).toMatchObject({ page_id: 1, text: '本页草稿' })
    expect(wrapper.get('[data-test="media"]').element).toBe(original)
    expect(original.textContent).toBe('7')
    expect(sources).toHaveBeenCalledTimes(1)
    const caret = document.createElement('div')
    caret.setAttribute('contenteditable', 'true')
    wrapper.get('.reader-text-context').element.appendChild(caret)
    const arrow = new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true })
    caret.dispatchEvent(arrow)
    expect(arrow.defaultPrevented).toBe(false)
    expect(wrapper.get('[data-test="media"]').text()).toBe('7')

    caret.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', altKey: true, bubbles: true, cancelable: true }))
    await flushPromises()
    expect(wrapper.find('[data-test="media"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('待确认对应页')
  })

  it('routes standalone PDF arrows to the original without changing the scan page', async () => {
    const sources = vi.fn(async () => ({ rows: [{ file_id: 7, format: '.pdf', url: 'app://renderer/synthetic.pdf' }], total: 1 }))
    vi.stubGlobal('shiliao', { catalogue: { sources } })
    const target = tab()
    target.state.readerMode = 'source'
    const { wrapper } = open(target); await flushPromises()
    const original = wrapper.get('[data-test="media"]')
    expect(original.text()).toBe('1')
    await original.trigger('keydown', { key: 'ArrowRight' }); await flushPromises()
    expect(original.text()).toBe('2')
    expect(target.state.page).toBe(1)
    expect(mocks.acquire).toHaveBeenCalledTimes(1)
  })

  it('restores a Markdown original view for its own physical page and saves the latest position', async () => {
    vi.stubGlobal('shiliao', { catalogue: { sources: vi.fn(async () => ({ rows: [
      { file_id: 7, format: '.md', url: 'app://renderer/synthetic.md' },
    ], total: 1 })) } })
    const fetchOriginal = vi.fn(async () => new Response('原件第1页\f原件第2页'))
    vi.stubGlobal('fetch', fetchOriginal)
    const target = tab()
    Object.assign(target.state, { readerMode: 'source', sourceFileId: 7, sourcePageNo: 1,
      readerSourceTextState: { fileId: 7, page: 1, mode: 'preview', previewAnchor: { offset: 2, within: 0.4 } } })
    const { wrapper } = open(target); await flushPromises()
    const sourcePane = () => wrapper.get('.reader-source-pane')
    const sourceView = () => (sourcePane().findComponent(TextStub).vm as any).$.exposed
    expect(sourceView().setViewState).toHaveBeenCalledWith(expect.objectContaining({ previewAnchor: { offset: 2, within: 0.4 } }))
    sourceView().getViewState = () => ({ mode: 'preview', previewAnchor: { offset: 3, within: 0.6 } })

    await sourcePane().trigger('keydown', { key: 'ArrowRight' }); await flushPromises()
    expect((sourcePane().get('textarea').element as HTMLTextAreaElement).value).toBe('原件第2页')
    expect(sourceView().setViewState).not.toHaveBeenCalled()
    await sourcePane().trigger('keydown', { key: 'ArrowLeft' }); await flushPromises()
    expect(sourceView().setViewState).toHaveBeenCalledWith(expect.objectContaining({ previewAnchor: { offset: 3, within: 0.6 } }))
    sourceView().getViewState = () => ({ mode: 'preview', previewAnchor: { offset: 4, within: 0.5 } })
    await mocks.register.mock.calls[0]![1](); await flushPromises()
    expect(target.state.readerSourceTextState).toMatchObject({ fileId: 7, page: 1, previewAnchor: { offset: 4, within: 0.5 } })
    expect(fetchOriginal).toHaveBeenCalledTimes(1)
  })

  it('preserves a restored body anchor but reveals an explicit search hit in the same tab', async () => {
    const target = tab()
    const searchContext = { version: 1, query: { ...emptyQuery(), keyword: '正式' }, pages: [1] }
    Object.assign(target.state, { readerMode: 'text', searchContext,
      readerTextState: { mode: 'preview', previewAnchor: { offset: 2, within: 0.4 } } })
    mocks.hits.mockResolvedValue([{ start: 0, end: 2 }])
    const { wrapper } = open(target); await flushPromises()
    const view = (wrapper.findComponent(TextStub).vm as any).$.exposed
    expect(view.setViewState).toHaveBeenCalledWith(expect.objectContaining({ previewAnchor: { offset: 2, within: 0.4 } }))
    expect(view.jumpTo).not.toHaveBeenCalled()
    target.state.searchContext = { ...searchContext }
    await flushPromises()
    expect(view.jumpTo).toHaveBeenCalledExactlyOnceWith([{ start: 0, end: 2 }])
  })

  it('takes a pending Markdown selection for the open context menu and retains it after focus clears the range', async () => {
    const normal = mocks.call.getMockImplementation()!
    mocks.call.mockImplementation((operation, params) => operation === 'annotations-upsert'
      ? Promise.resolve({ saved: true, row: params.annotation }) : normal(operation, params))
    const target = tab()
    target.state.readerMode = 'text'
    const { wrapper } = open(target, { ContextMenu: MenuStub, ContextMenuItem: MenuItemStub,
      ContextMenuTrigger: true, ContextMenuContent: true })
    await flushPromises()
    await wrapper.get('.reader-text-context').trigger('contextmenu')
    wrapper.getComponent(MenuStub).vm.$emit('update:open', true)
    const highlight = wrapper.findAllComponents(MenuItemStub).find(item => item.text().startsWith('高亮'))!
    expect(highlight.props('disabled')).toBe(true)
    const selection = { ranges: [{ start: 0, end: 2 }], exact: '正式', prefix: '', suffix: '第1页' }
    wrapper.getComponent(TextStub).vm.$emit('selection', selection)
    await nextTick()
    expect(highlight.props('disabled')).toBe(false)
    wrapper.getComponent(TextStub).vm.$emit('selection', { ranges: [], exact: '', prefix: '', suffix: '' })
    await nextTick()
    expect(highlight.props('disabled')).toBe(false)
    highlight.vm.$emit('select')
    await flushPromises()
    expect(mocks.call).toHaveBeenCalledWith('annotations-upsert', expect.objectContaining({
      annotation: expect.objectContaining(selection),
    }))
  })

  it('reuses an identical draft mark and cancellation persists an empty mark list', async () => {
    const { wrapper } = open(tab(), menuStubs); await flushPromises()
    await editor(wrapper).setValue('草稿正文')
    wrapper.getComponent(TextStub).vm.$emit('selection', { ranges: [{ start: 0, end: 2 }], exact: '草稿', prefix: '', suffix: '正文' })
    await nextTick()
    await wrapper.get('.reader-text-context').trigger('contextmenu')
    const highlight = wrapper.findAllComponents(MenuItemStub).find(item => item.text().startsWith('高亮'))!
    highlight.vm.$emit('select'); await flushPromises()
    highlight.vm.$emit('select'); await flushPromises()
    expect(wrapper.getComponent(TextStub).props('annotations')).toHaveLength(1)
    const cancel = wrapper.findAllComponents(MenuItemStub).find(item => item.text() === '取消高亮')!
    cancel.vm.$emit('select'); await flushPromises()
    expect(wrapper.getComponent(TextStub).props('annotations')).toHaveLength(0)
    await vi.advanceTimersByTimeAsync(550); await flushPromises()
    expect(puts().at(-1).annotations).toEqual([])
    expect(mocks.call.mock.calls.some(([operation]) => operation === 'annotations-remove')).toBe(false)
  })

  it('retains a formal mark removal in a dirty text draft until commit', async () => {
    const mark = { id: 'formal-highlight', pageId: 1, textVersion: version('1'), kind: 'highlight',
      ranges: [{ start: 0, end: 2 }], exact: '正式', prefix: '', suffix: '第1页', note: '', status: 'resolved' }
    const normal = mocks.call.getMockImplementation()!
    mocks.call.mockImplementation((operation, params) => operation === 'annotations-list'
      ? Promise.resolve({ rows: [mark], total: 1, nextOffset: 1 }) : normal(operation, params))
    const { wrapper } = open(tab(), menuStubs); await flushPromises()
    await editor(wrapper).setValue('继续校对正文')
    const pointed = document.createElement('span')
    pointed.setAttribute('data-reader-annotation', mark.id)
    wrapper.get('.reader-text-context').element.appendChild(pointed)
    pointed.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true }))
    await nextTick()
    wrapper.findAllComponents(MenuItemStub).find(item => item.text() === '取消高亮')!.vm.$emit('select')
    await flushPromises()
    expect(wrapper.getComponent(TextStub).props('annotations')).toHaveLength(0)
    wrapper.getComponent(TextStub).vm.$emit('annotations-change', [mark])
    await nextTick()
    expect(wrapper.getComponent(TextStub).props('annotations')).toHaveLength(0)
    await vi.advanceTimersByTimeAsync(550); await flushPromises()
    expect(puts().at(-1).annotations).toEqual([{ ...mark, deleted: true }])
    expect(mocks.call.mock.calls.some(([operation]) => operation === 'annotations-remove')).toBe(false)
  })

  it('confirms note removal, keeps it on failure and deletes only the pointed note', async () => {
    const mark = { id: 'note-one', pageId: 1, textVersion: version('1'), kind: 'note',
      ranges: [{ start: 0, end: 2 }], exact: '正式', prefix: '', suffix: '第1页', note: '第一条备注', status: 'resolved' }
    const other = { ...mark, id: 'note-two', note: '第二条备注' }
    const normal = mocks.call.getMockImplementation()!
    let fail = true
    mocks.call.mockImplementation((operation, params) => {
      if (operation === 'annotations-list') return Promise.resolve({ rows: [mark, other], total: 2, nextOffset: 2 })
      if (operation === 'annotations-remove') return fail ? Promise.reject(new Error('合成写入失败')) : Promise.resolve({ removed: 1 })
      return normal(operation, params)
    })
    const target = tab(); target.state.readerMode = 'text'
    const { wrapper } = open(target, menuStubs); await flushPromises()
    const pointed = document.createElement('span')
    pointed.setAttribute('data-reader-annotation', mark.id)
    wrapper.get('.reader-text-context').element.appendChild(pointed)
    pointed.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true }))
    await nextTick()
    wrapper.findAllComponents(MenuItemStub).find(item => item.text() === '删除备注')!.vm.$emit('select')
    await flushPromises()
    expect(mocks.call.mock.calls.some(([operation]) => operation === 'annotations-remove')).toBe(false)
    await button(wrapper, '确认取消标记与备注').trigger('click'); await flushPromises()
    expect(wrapper.getComponent(TextStub).props('annotations')).toHaveLength(2)
    expect(wrapper.text()).toContain('合成写入失败')
    fail = false
    await button(wrapper, '确认取消标记与备注').trigger('click'); await flushPromises()
    expect(mocks.call).toHaveBeenCalledWith('annotations-remove', expect.objectContaining({ ids: ['note-one'], expected_version: version('1') }))
    expect(wrapper.getComponent(TextStub).props('annotations')).toEqual([other])
  })

  it('hides old content and write controls when the requested page fails', async () => {
    mocks.acquire.mockImplementation(({ page: number }) => ({ promise: number === 2 ? Promise.reject(new Error('合成正文页读取失败')) : Promise.resolve(page(number)), release: vi.fn() }))
    const { wrapper } = open(); await flushPromises()
    await button(wrapper, '下一页').trigger('click'); await flushPromises()
    expect(wrapper.text()).toContain('合成正文页读取失败')
    expect(wrapper.get('.reader-workspace-body').attributes('aria-hidden')).toBe('true')
    expect(wrapper.find('[aria-label="校对操作"]').exists()).toBe(false)
  })
  it('automatically persists a draft without submitting formal text', async () => {
    const { wrapper, tab: target } = open()
    await flushPromises()
    await editor(wrapper).setValue('逐字校对草稿𠮷')
    await vi.advanceTimersByTimeAsync(550); await flushPromises()
    expect(puts().at(-1)).toMatchObject({ page_id: 1, text: '逐字校对草稿𠮷', base_version: version('1'), complete: true })
    expect(commits()).toHaveLength(0)
    expect(target.dirty).toBe(true)
    expect(target.state.draftSafe).toBe(true)
    expect(wrapper.text()).toContain('草稿已保存，尚未提交正文')
  })

  it('does not overwrite the visible text position when closing from the original view', async () => {
    const { wrapper, tab: target } = open()
    await flushPromises()
    const exposed = (wrapper.findComponent(TextStub).vm as any).$.exposed
    exposed.getViewState = () => ({ scrollTop: 600, scrollLeft: 0, mode: 'source' })
    await button(wrapper, '原件').trigger('click'); await flushPromises()
    expect(target.state.readerTextState).toMatchObject({ scrollTop: 600 })
    exposed.getViewState = () => ({ scrollTop: 0, scrollLeft: 0, mode: 'source' })
    await mocks.register.mock.calls[0]![1](); await flushPromises()
    expect(target.state.readerTextState).toMatchObject({ scrollTop: 600 })
    await button(wrapper, '正文').trigger('click'); await flushPromises()
    expect(exposed.setViewState).toHaveBeenLastCalledWith(expect.objectContaining({ scrollTop: 600 }))
  })

  it('does not restore a reading preview mode over the proofreading source mode', async () => {
    const { wrapper } = open()
    await flushPromises()
    await button(wrapper, '正文').trigger('click'); await flushPromises()
    const exposed = (wrapper.findComponent(TextStub).vm as any).$.exposed
    exposed.getViewState = () => ({ mode: 'preview', previewScrollTop: 80 })
    await button(wrapper, '校对').trigger('click'); await flushPromises()
    expect(exposed.setViewState).toHaveBeenLastCalledWith(expect.objectContaining({ mode: 'source' }))
  })

  it('locks formal save during draft persistence and commits the exact snapshot clicked', async () => {
    const writing = deferred<{ saved: boolean }>()
    const normal = mocks.call.getMockImplementation()!
    mocks.call.mockImplementation((operation, params) => operation === 'draft-put' && params.seq === 1
      ? writing.promise : normal(operation, params))
    const { wrapper, tab: target } = open()
    await flushPromises()
    await editor(wrapper).setValue('甲本')
    const save = button(wrapper, '保存正文')
    void save.trigger('click')
    await save.trigger('click')
    await flushPromises()
    expect(save.attributes('disabled')).toBeDefined()
    expect(commits()).toHaveLength(0)
    await editor(wrapper).setValue('甲本续改')
    writing.resolve({ saved: true })
    await flushPromises()
    expect(commits()).toHaveLength(1)
    expect(commits()[0]![1]).toMatchObject({ draft_id: puts()[0].draft_id, seq: 1 })
    expect(puts().filter(item => item.seq === 1)).toHaveLength(1)
    expect(puts().at(-1)).toMatchObject({ text: '甲本续改', base_version: version('s') })
    expect(puts().at(-1).draft_id).not.toBe(puts()[0].draft_id)
    expect(target.dirty).toBe(true)
    expect(target.state.draftSafe).toBe(true)
    expect(wrapper.text()).not.toContain('草稿保存失败')
  })

  it('does not retry an unsubmitted snapshot after its draft failed to persist', async () => {
    const normal = mocks.call.getMockImplementation()!
    let blocked = true
    mocks.call.mockImplementation((op, params) => op === 'draft-put' && blocked
      ? Promise.reject(new Error('草稿存储暂不可用')) : normal(op, params))
    const { wrapper } = open()
    await flushPromises()
    await editor(wrapper).setValue('尚未提交')
    await button(wrapper, '保存正文').trigger('click')
    await flushPromises()
    expect(commits()).toHaveLength(0)
    expect(wrapper.text()).toContain('草稿存储暂不可用')
    blocked = false
    await editor(wrapper).setValue('重新编辑')
    await button(wrapper, '保存正文').trigger('click')
    await flushPromises()
    expect(commits()).toHaveLength(1)
    expect(commits()[0]![1]).toMatchObject({ draft_id: puts().at(-1).draft_id, seq: puts().at(-1).seq })
    expect(puts().at(-1).text).toBe('重新编辑')
    expect(wrapper.text()).not.toContain('草稿存储暂不可用')
  })

  it('shares the in-flight autosave and holds page navigation through the commit receipt', async () => {
    const writing = deferred<{ saved: boolean }>()
    const receipt = deferred<{ saved: boolean; textVersion: string }>()
    const normal = mocks.call.getMockImplementation()!
    mocks.call.mockImplementation((op, params) => {
      if (op === 'draft-put') return writing.promise
      if (op === 'commit') return receipt.promise
      return normal(op, params)
    })
    const { wrapper, tab: target } = open()
    await flushPromises()
    await editor(wrapper).setValue('自动保存中手动提交')
    await vi.advanceTimersByTimeAsync(550)
    await flushPromises()
    expect(puts()).toHaveLength(1)
    await button(wrapper, '保存正文').trigger('click')
    await button(wrapper, '下一页').trigger('click')
    writing.resolve({ saved: true })
    await flushPromises()
    expect(target.state.page).toBe(1)
    expect(puts()).toHaveLength(1)
    expect(commits()).toHaveLength(1)
    receipt.resolve({ saved: true, textVersion: version('s') })
    await flushPromises()
    expect(target.state.page).toBe(2)
    expect((editor(wrapper).element as HTMLTextAreaElement).value).toBe('正式第2页')
    expect(puts()).toHaveLength(1)
  })

  it('keeps input made while a manual commit is delayed and persists it under the new base version', async () => {
    const pending = deferred<any>()
    const normal = mocks.call.getMockImplementation()!
    mocks.call.mockImplementation((operation, params) => operation === 'commit' ? pending.promise : normal(operation, params))
    const { wrapper, tab: target } = open()
    await flushPromises(); await editor(wrapper).setValue('本次提交')
    await button(wrapper, '保存正文').trigger('click'); await flushPromises()
    expect(commits()).toHaveLength(1)
    await editor(wrapper).setValue('保存期间继续编辑')
    pending.resolve({ saved: true, textVersion: version('s'), pageId: 1, pageUuid: 'page-1', previousAvailable: true, annotations: [] })
    await flushPromises()
    expect((editor(wrapper).element as HTMLTextAreaElement).value).toBe('保存期间继续编辑')
    expect(target.dirty).toBe(true)
    expect(puts().at(-1)).toMatchObject({ text: '保存期间继续编辑', base_version: version('s') })
    expect(puts().at(-1).draft_id).not.toBe(puts()[0].draft_id)
  })

  it('reuses the same immutable commit after the server saved but its reply was lost', async () => {
    const normal = mocks.call.getMockImplementation()!
    let attempt = 0
    mocks.call.mockImplementation(async (operation, params) => {
      if (operation !== 'commit') return normal(operation, params)
      if (++attempt === 1) throw new Error('提交回执丢失')
      return { ...await normal(operation, params), replayed: true, commitTextVersion: version('s') }
    })
    const { wrapper } = open()
    await flushPromises(); await editor(wrapper).setValue('本次不可重复的正式提交')
    await button(wrapper, '保存正文').trigger('click'); await flushPromises()
    expect(wrapper.text()).toContain('提交回执丢失')
    const first = commits()[0]![1]
    await button(wrapper, '保存正文').trigger('click'); await flushPromises()
    expect(commits()).toHaveLength(2)
    expect(commits()[1]![1]).toMatchObject({ commit_id: first.commit_id, expected_version: first.expected_version, draft_id: first.draft_id, seq: first.seq })
    expect(wrapper.text()).toContain('正文已保存')
  })

  it.each([false, true])('requires explicit rebase when a replayed save has been superseded (continued=%s)', async continued => {
    const normal = mocks.call.getMockImplementation()!
    let attempt = 0
    mocks.call.mockImplementation(async (operation, params) => {
      if (operation !== 'commit') return normal(operation, params)
      if (++attempt === 1) throw new Error('提交回执丢失')
      if (attempt === 2) return {
        saved: true, replayed: true, commitTextVersion: version('a'), textVersion: version('b'), text: '另一标签保存的正文',
      }
      return normal(operation, params)
    })
    const { wrapper, tab: target } = open()
    await flushPromises()
    await editor(wrapper).setValue('首次提交')
    await button(wrapper, '保存正文').trigger('click')
    await flushPromises()
    const original = commits()[0]![1]
    if (continued) {
      await editor(wrapper).setValue('提交后续写')
      await vi.advanceTimersByTimeAsync(550)
      await flushPromises()
    }
    const savedDraft = puts().at(-1)
    const input = continued ? '提交后续写' : '首次提交'
    mocks.acquire.mockReturnValue({ promise: Promise.resolve(page(1, '另一标签保存的正文', version('b'))), release: vi.fn() })
    void button(wrapper, '保存正文').trigger('click')
    if (continued) await button(wrapper, '下一页').trigger('click')
    await flushPromises()
    expect(target.state.page).toBe(1)
    expect(commits()).toHaveLength(2)
    expect(commits()[1]![1]).toEqual(original)
    expect(wrapper.text()).toContain('正式正文已改变，草稿已保留')
    expect(wrapper.get('[data-test="dialog"] textarea').element).toHaveProperty('value', '另一标签保存的正文')
    expect(editor(wrapper).element).toHaveProperty('value', input)
    expect(puts().at(-1)).toMatchObject({ text: input, base_version: original.expected_version })
    expect(puts().at(-1).draft_id).not.toBe(original.draft_id)
    if (continued) expect(puts().at(-1).draft_id).toBe(savedDraft.draft_id)
    expect(target.dirty).toBe(true)
    expect(target.state.draftSafe).toBe(true)

    await button(wrapper, '已核对，采用此保存基准').trigger('click')
    await flushPromises()
    expect(commits()).toHaveLength(2)
    expect(puts().at(-1)).toMatchObject({ text: input, base_version: version('b') })
    await button(wrapper, '保存正文').trigger('click')
    await flushPromises()
    expect(commits()[2]![1]).toMatchObject({ expected_version: version('b'), draft_id: puts().at(-1).draft_id })
    expect(commits()[2]![1].commit_id).not.toBe(original.commit_id)
  })

  it('keeps later edits in a separate draft while retrying a missing formal receipt', async () => {
    const normal = mocks.call.getMockImplementation()!
    let first = true
    mocks.call.mockImplementation((operation, params) => {
      if (operation === 'commit' && first) { first = false; return Promise.reject(new Error('提交回执丢失')) }
      return normal(operation, params)
    })
    const { wrapper, tab: target } = open()
    await flushPromises(); await editor(wrapper).setValue('已经提交的版本')
    await button(wrapper, '保存正文').trigger('click'); await flushPromises()
    const firstRequest = commits()[0]![1]
    await editor(wrapper).setValue('回执丢失后继续输入')
    await vi.advanceTimersByTimeAsync(550); await flushPromises()
    expect(puts().at(-1).draft_id).not.toBe(firstRequest.draft_id)
    await button(wrapper, '保存正文').trigger('click'); await flushPromises()
    expect(commits()[1]![1].commit_id).toBe(firstRequest.commit_id)
    expect((editor(wrapper).element as HTMLTextAreaElement).value).toBe('回执丢失后继续输入')
    expect(target.dirty).toBe(true)
    expect(puts().at(-1)).toMatchObject({ text: '回执丢失后继续输入', base_version: version('s') })
  })

  it('retries a lost previous-version receipt with the same restore identity', async () => {
    const normal = mocks.call.getMockImplementation()!
    let first = true
    mocks.call.mockImplementation((operation, params) => {
      if (operation === 'previous') return Promise.resolve({ available: true, text: '上一份正文', textVersion: version('2'), nextOffset: 5, totalChars: 5 })
      if (operation === 'restore') {
        if (first) { first = false; return Promise.reject(new Error('恢复回执丢失')) }
        return Promise.resolve({ saved: true, textVersion: version('2'), pageId: 1, pageUuid: 'page-1', previousAvailable: true })
      }
      return normal(operation, params)
    })
    const { wrapper } = open()
    await flushPromises(); await button(wrapper, '上一版本').trigger('click'); await flushPromises()
    await button(wrapper, '恢复此版本').trigger('click'); await flushPromises()
    expect(wrapper.text()).toContain('恢复回执丢失')
    await button(wrapper, '恢复此版本').trigger('click'); await flushPromises()
    const restores = mocks.call.mock.calls.filter(([operation]) => operation === 'restore')
    expect(restores).toHaveLength(2)
    expect(restores[1]![1]).toEqual(restores[0]![1])
    expect(wrapper.text()).toContain('上一版本已恢复')
  })

  it('ignores a late page response after fast navigation selects another page', async () => {
    const first = deferred<ReaderPage>()
    mocks.acquire.mockImplementation(({ page: number }) => ({ promise: number === 1 ? first.promise : Promise.resolve(page(number)), release: vi.fn() }))
    const { wrapper, tab: target } = open()
    await flushPromises()
    target.state.page = 2; await nextTick(); await flushPromises()
    expect((editor(wrapper).element as HTMLTextAreaElement).value).toBe('正式第2页')
    first.resolve(page(1, '迟到的旧页'))
    await flushPromises()
    expect((editor(wrapper).element as HTMLTextAreaElement).value).toBe('正式第2页')
    expect(target.state.page).toBe(2)
  })

  it('does not navigate until the old page draft has durably saved', async () => {
    const pending = deferred<any>(), normal = mocks.call.getMockImplementation()!
    mocks.call.mockImplementation((operation, params) => operation === 'draft-put' ? pending.promise : normal(operation, params))
    const { wrapper, tab: target } = open()
    await flushPromises(); await editor(wrapper).setValue('离页前草稿')
    await button(wrapper, '下一页').trigger('click'); await flushPromises()
    expect(target.state.page).toBe(1)
    expect(mocks.acquire).toHaveBeenCalledTimes(1)
    pending.resolve({ saved: true })
    await flushPromises()
    expect(target.state.page).toBe(2)
    expect((editor(wrapper).element as HTMLTextAreaElement).value).toBe('正式第2页')
    expect(puts()[0]).toMatchObject({ page_id: 1, text: '离页前草稿' })
  })

  it('keeps the old page and its input if durable draft saving fails', async () => {
    const normal = mocks.call.getMockImplementation()!
    mocks.call.mockImplementation((operation, params) => operation === 'draft-put'
      ? Promise.reject(new Error('合成磁盘写入失败')) : normal(operation, params))
    const { wrapper, tab: target } = open(); await flushPromises()
    await editor(wrapper).setValue('持久化失败仍须保留')
    await button(wrapper, '下一页').trigger('click'); await flushPromises()
    expect(target.state.page).toBe(1)
    expect(target.dirty).toBe(true)
    expect(target.state.draftSafe).toBe(false)
    expect((editor(wrapper).element as HTMLTextAreaElement).value).toBe('持久化失败仍须保留')
    expect(mocks.acquire).toHaveBeenCalledTimes(1)
  })

  it('does not display a late response from the previous library generation', async () => {
    const old = deferred<ReaderPage>()
    mocks.acquire.mockImplementation(({ generation, page: number }) => {
      const fresh = page(number, '新开库周期正文'); fresh.meta.generation = generation
      return { promise: generation === 'g1' ? old.promise : Promise.resolve(fresh), release: vi.fn() }
    })
    const { wrapper } = open(); await flushPromises()
    mocks.library.value.generation = 'g2'; await nextTick(); await flushPromises()
    expect((editor(wrapper).element as HTMLTextAreaElement).value).toBe('新开库周期正文')
    old.resolve(page(1, '旧开库周期迟到正文')); await flushPromises()
    expect((editor(wrapper).element as HTMLTextAreaElement).value).toBe('新开库周期正文')
  })

  it('preserves the draft on a formal-version conflict', async () => {
    const normal = mocks.call.getMockImplementation()!
    mocks.call.mockImplementation((operation, params) => operation === 'commit'
      ? Promise.resolve({ saved: false, conflict: true, textVersion: version('n'), text: '别人已保存' }) : normal(operation, params))
    const { wrapper, tab: target } = open()
    await flushPromises(); await editor(wrapper).setValue('冲突也不能丢的草稿')
    mocks.acquire.mockReturnValue({ promise: Promise.resolve(page(1, '别人已保存', version('n'))), release: vi.fn() })
    await button(wrapper, '保存正文').trigger('click'); await flushPromises()
    expect(target.dirty).toBe(true)
    expect((editor(wrapper).element as HTMLTextAreaElement).value).toBe('冲突也不能丢的草稿')
    expect(wrapper.text()).toContain('正式正文已改变，草稿已保留')
    expect(puts().at(-1).text).toBe('冲突也不能丢的草稿')
  })

  it.each(['seq', 'baseVersion', 'pageUuid'])('rejects recovery when draft chunks change %s', async field => {
    const normal = mocks.call.getMockImplementation()!
    mocks.call.mockImplementation(async (operation, params) => {
      if (operation === 'draft-list') return { rows: [{ draftId: 'recovery', pageUuid: 'page-1', seq: 5, updatedAt: '合成日期' }], total: 1 }
      if (operation === 'draft-get') {
        const draft = { text: params.offset ? '新块' : '旧块', seq: 5, pageUuid: 'page-1', baseVersion: version('1') }
        if (params.offset) {
          if (field === 'seq') draft.seq = 6
          if (field === 'pageUuid') draft.pageUuid = 'another-page'
          if (field === 'baseVersion') draft.baseVersion = version('2')
        }
        return { draft, nextOffset: params.offset ? 4 : 2, totalChars: 4 }
      }
      return normal(operation, params)
    })
    const { wrapper } = open(); await flushPromises()
    await button(wrapper, '恢复 合成日期').trigger('click'); await flushPromises()
    expect(wrapper.text()).toContain('未拼接不同草稿')
    expect((editor(wrapper).element as HTMLTextAreaElement).value).toBe('正式第1页')
  })

  it.each([false, true])('never applies old hit offsets to corrected text (delayed=%s)', async delayed => {
    const target = tab()
    target.state.searchContext = { version: 1, query: { ...emptyQuery(), keyword: '正式' }, pages: [1] }
    const ranges = [{ start: 0, end: 2 }]
    const old = deferred<typeof ranges>()
    mocks.hits.mockImplementation(() => delayed ? old.promise : Promise.resolve(ranges))
    const { wrapper } = open(target)
    await flushPromises()
    const text = wrapper.findComponent(TextStub)
    expect(text.props('highlights')).toEqual(delayed ? [] : ranges)
    await editor(wrapper).setValue('新增文字。正式第1页')
    await button(wrapper, '保存正文').trigger('click')
    await flushPromises()
    old.resolve(ranges)
    await flushPromises()
    expect(commits()).toHaveLength(1)
    expect(text.props('highlights')).toEqual([])
    expect((editor(wrapper).element as HTMLTextAreaElement).value).toBe('新增文字。正式第1页')
  })

  it('keeps a shared query snapshot immutable when one tab commits', async () => {
    const shared = page(1)
    mocks.acquire.mockImplementation(() => ({ promise: Promise.resolve(shared), release: vi.fn() }))
    const first = open(tab('first')), second = open(tab('second'))
    await flushPromises(); await editor(first.wrapper).setValue('第一副本保存')
    await button(first.wrapper, '保存正文').trigger('click'); await flushPromises()
    expect(shared.meta.textVersion).toBe(version('1'))
    expect(shared.text).toBe('正式第1页')
    expect((editor(second.wrapper).element as HTMLTextAreaElement).value).toBe('正式第1页')
    expect(second.tab.dirty).toBe(false)
  })

  it('blocks vector span jump when pageUuid changes even with identical pageNo and textVersion (GUI-VECTOR-002)', async () => {
    const target = tab('vec-uuid')
    target.state.vectorLocation = {
      token: 'tok-old-uuid',
      libraryUuid: 'library-1',
      documentUuid: 'doc-1',
      pageUuid: 'replaced-old-page-1',
      page: 1,
      textVersion: version('1'),
      ranges: [{ start: 0, end: 2 }],
    }
    const { wrapper } = open(target)
    await flushPromises()
    const view = (wrapper.findComponent(TextStub).vm as any).$.exposed
    expect(view.jumpTo).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('出处页面已变化，请重新检索后定位。')

    // Interactive cross-page jump with mismatched pageUuid on page 2 is also blocked
    target.state.vectorLocation = {
      token: 'tok-page2-old-uuid',
      libraryUuid: 'library-1',
      documentUuid: 'doc-1',
      pageUuid: 'replaced-old-page-2',
      page: 2,
      textVersion: version('2'),
      ranges: [{ start: 0, end: 2 }],
    }
    await flushPromises()
    expect(target.state.page).toBe(2)
    expect(view.jumpTo).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('出处页面已变化，请重新检索后定位。')
  })

  it('keeps the vector destination visible when a background write is observed during the jump', async () => {
    const target = tab('vector-during-refresh')
    const { wrapper } = open(target)
    await flushPromises()
    const next = deferred<ReaderPage>(), previous = deferred<ReaderPage>()
    mocks.acquire.mockImplementation(({ page: number }) => ({
      promise: number === 2 ? next.promise : previous.promise, release: vi.fn(),
    }))
    target.state.vectorLocation = {
      token: 'jump-while-polling', libraryUuid: 'library-1', documentUuid: 'doc-1',
      pageUuid: 'page-2', page: 2, textVersion: version('2'), ranges: [{ start: 0, end: 2 }],
    }
    await flushPromises()
    expect(target.state.page).toBe(2)
    window.dispatchEvent(new CustomEvent('reader-external-change', { detail: { generation: 'g1' } }))
    window.dispatchEvent(new CustomEvent('reader-external-change', { detail: { generation: 'g1' } }))
    await flushPromises()
    next.resolve(page(2))
    await flushPromises()
    previous.resolve(page(1))
    await flushPromises()
    expect((editor(wrapper).element as HTMLTextAreaElement).value).toBe('正式第2页')
    expect(wrapper.find('.reader-target-loading').exists()).toBe(false)
    expect(target.state.pageUuid).toBe('page-2')
    expect(mocks.invalidate).toHaveBeenCalledWith('g1', 1, 2)
    expect(mocks.acquire.mock.calls.map(([target]) => target.page)).toEqual([1, 2, 2])
  })

  it('executes a cross-page vector jump that arrived while an earlier page was still loading (GUI-VECTOR-003)', async () => {
    const slowPage1 = deferred<ReaderPage>()
    mocks.acquire.mockImplementation(({ page: number }) => ({
      promise: number === 1 ? slowPage1.promise : Promise.resolve(page(number)),
      release: vi.fn(),
    }))
    const target = tab('vec-slow')
    const { wrapper } = open(target)
    await nextTick()

    // While page 1 is still loading, click a vector span on page 2
    target.state.vectorLocation = {
      token: 'tok-queued-page2',
      libraryUuid: 'library-1',
      documentUuid: 'doc-1',
      pageUuid: 'page-2',
      page: 2,
      textVersion: version('2'),
      ranges: [{ start: 1, end: 3 }],
    }
    await nextTick()

    // Resolve slow page 1 -> panel must immediately consume queued page 2 jump and highlight it
    slowPage1.resolve(page(1))
    await flushPromises()
    await nextTick()
    await flushPromises()
    expect(target.state.page).toBe(2)
    const view = (wrapper.findComponent(TextStub).vm as any).$.exposed
    expect(view.jumpTo).toHaveBeenCalledWith([{ start: 1, end: 3 }])
  })

  it('highlights vector ranges, switches source mode to text, and defers jump on hidden tab (GUI-VECTOR-011)', async () => {
    const target = tab('vec-highlight')
    target.state.readerMode = 'source'
    const wrapper = mount(ReaderSessionPanel, {
      props: { tab: target, visible: false },
      global: {
        stubs: { ReaderText: TextStub, ReaderPdf: MediaStub, ReaderImage: MediaStub, ReaderNavigation: NavigationStub,
          AlertDialog: DialogStub, AlertDialogContent: true, AlertDialogHeader: true, AlertDialogTitle: true,
          AlertDialogDescription: true, AlertDialogFooter: true, AlertDialogCancel: true,
          Dialog: DialogStub, DialogContent: true, DialogHeader: true, DialogTitle: true, DialogDescription: true,
          DialogFooter: true, TooltipProvider: true, Tooltip: true, TooltipTrigger: true, TooltipContent: true },
        renderStubDefaultSlot: true,
      },
    })
    wrappers.push(wrapper)
    // Make visible first so page loads in 'source' mode
    await wrapper.setProps({ visible: true })
    await flushPromises()
    expect(target.state.readerMode).toBe('source')

    // Hide tab, send vectorLocation on the same page -> must NOT consume while hidden
    await wrapper.setProps({ visible: false })
    target.state.vectorLocation = {
      token: 'tok-hidden-source',
      libraryUuid: 'library-1',
      documentUuid: 'doc-1',
      pageUuid: 'page-1',
      page: 1,
      textVersion: version('1'),
      ranges: [{ start: 0, end: 3 }],
    }
    await flushPromises()
    expect(target.state.vectorLocation).toBeTruthy()

    // Re-activate tab -> loads cleanly, switches 'source' -> 'text', passes highlights & jumps
    await wrapper.setProps({ visible: true })
    await flushPromises()
    await nextTick()
    await flushPromises()
    expect(target.state.readerMode).toBe('text')
    const textComp = wrapper.findComponent(TextStub)
    expect(textComp.props('highlights')).toEqual([{ start: 0, end: 3 }])
    expect((textComp.vm as any).$.exposed.jumpTo).toHaveBeenCalledWith([{ start: 0, end: 3 }])
  })
})
