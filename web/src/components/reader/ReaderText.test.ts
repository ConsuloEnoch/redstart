import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { EditorView } from '@codemirror/view'
import { redo, undo } from '@codemirror/commands'
import { nextTick } from 'vue'
import type { ReaderAnnotation } from '../../../electron/reader-contracts'
import ReaderText from './ReaderText.vue'

class FakeMarkdownWorker {
  static instances: FakeMarkdownWorker[] = []
  onmessage?: (event: MessageEvent) => void
  postMessage = vi.fn()
  terminate = vi.fn()
  constructor() { FakeMarkdownWorker.instances.push(this) }
  reply(result: unknown) {
    const request = this.postMessage.mock.calls.at(-1)?.[0]
    this.onmessage?.({ data: { id: request.id, result } } as MessageEvent)
  }
}

const wrappers: VueWrapper[] = []
const annotation = (fields: Partial<ReaderAnnotation> = {}): ReaderAnnotation => ({
  id: 'synthetic-mark', pageId: 1, textVersion: 'v1', kind: 'highlight', note: '', status: 'resolved',
  ranges: [{ start: 1, end: 3 }], exact: '𠀀乙', prefix: '甲', suffix: '丙', ...fields,
})
function open(text = '甲𠀀乙丙', extra: Record<string, unknown> = {}) {
  const wrapper = mount(ReaderText, { props: { text, version: 'v1', format: 'plain', editable: true, annotations: [], ...extra }, attachTo: document.body })
  wrappers.push(wrapper)
  return wrapper
}
function editor(wrapper: VueWrapper) { return EditorView.findFromDOM(wrapper.get('.cm-editor').element as HTMLElement)! }
beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  Range.prototype.getClientRects ??= () => [] as unknown as DOMRectList
  Range.prototype.getBoundingClientRect ??= () => new DOMRect()
})
afterEach(() => {
  for (const wrapper of wrappers.splice(0)) wrapper.unmount()
  FakeMarkdownWorker.instances = []
  document.getSelection()?.removeAllRanges()
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('ReaderText controlled editor', () => {
  it('updates accessibility and shows the source editor when entering proofreading from preview', async () => {
    const wrapper = open('**合成正文**', { format: 'markdown', editable: false })
    await nextTick()
    expect(editor(wrapper).contentDOM.getAttribute('aria-label')).toBe('正文源码阅读')
    await wrapper.setProps({ editable: true }); await nextTick()
    expect(editor(wrapper).contentDOM.getAttribute('contenteditable')).toBe('true')
    expect(editor(wrapper).contentDOM.getAttribute('aria-label')).toBe('正文校对编辑器')
    expect(wrapper.get('.reader-editor-host').attributes('style')).not.toContain('display: none')
  })
  it('emits draft annotation changes before text and tracks code-point ranges through edits', async () => {
    const order: string[] = []
    const wrapper = open('甲𠀀乙丙', { annotations: [annotation()], 'onAnnotations-change': () => order.push('annotations'), onChange: () => order.push('text') })
    const view = editor(wrapper)
    view.dispatch({ changes: { from: 0, insert: '序' } })
    expect(order).toEqual(['annotations', 'text'])
    expect((wrapper.emitted('annotations-change')!.at(-1)![0] as ReaderAnnotation[])[0]).toMatchObject({ ranges: [{ start: 2, end: 4 }], exact: '𠀀乙', status: 'resolved' })
    view.dispatch({ changes: { from: 2, to: 4 } })
    expect((wrapper.emitted('annotations-change')!.at(-1)![0] as ReaderAnnotation[])[0]).toMatchObject({ ranges: [{ start: 2, end: 3 }], exact: '𠀀乙', status: 'needs_review' })
    view.dispatch({ changes: { from: 2, to: 3 } })
    expect((wrapper.emitted('annotations-change')!.at(-1)![0] as ReaderAnnotation[])[0]).toMatchObject({ ranges: [], exact: '𠀀乙', status: 'orphaned' })
    await nextTick()
  })

  it('applies controlled text without echo and keeps separate editor instances isolated', async () => {
    const first = open('甲'), second = open('乙')
    editor(first).dispatch({ changes: { from: 1, insert: '丙' } })
    expect(editor(second).state.doc.toString()).toBe('乙')
    expect(first.emitted('change')).toEqual([['甲丙']])
    await first.setProps({ text: '服务器新正文', version: 'v2' })
    expect(editor(first).state.doc.toString()).toBe('服务器新正文')
    expect(first.emitted('change')).toHaveLength(1)
  })

  it('restores deleted annotation anchors with text undo and redo', async () => {
    const wrapper = open('甲𠀀乙丙', { annotations: [annotation()] })
    const view = editor(wrapper)
    view.dispatch({ changes: { from: 1, to: 4 }, userEvent: 'delete' })
    expect((wrapper.emitted('annotations-change')!.at(-1)![0] as ReaderAnnotation[])[0]!.status).toBe('orphaned')
    expect(undo(view)).toBe(true)
    expect((wrapper.emitted('annotations-change')!.at(-1)![0] as ReaderAnnotation[])[0]).toMatchObject({ ranges: [{ start: 1, end: 3 }], exact: '𠀀乙', status: 'resolved' })
    expect(redo(view)).toBe(true)
    expect((wrapper.emitted('annotations-change')!.at(-1)![0] as ReaderAnnotation[])[0]!.status).toBe('orphaned')
    await nextTick()
  })

  it('allows read-only source selections with code-point anchors and independent view state', async () => {
    const wrapper = open('甲𠀀乙丙', { editable: false })
    expect(editor(wrapper).contentDOM.getAttribute('contenteditable')).toBe('false')
    editor(wrapper).dispatch({ selection: { anchor: 1, head: 3 } })
    expect(wrapper.emitted('selection')!.at(-1)![0]).toMatchObject({ ranges: [{ start: 1, end: 2 }], exact: '𠀀' })
    const api = wrapper.vm as unknown as { getViewState(): { selection: { anchor: number; head: number } }; flush(): string }
    expect(api.getViewState().selection).toEqual({ anchor: 1, head: 2 })
    expect(api.flush()).toBe('甲𠀀乙丙')
  })

  it('maps preview selections back to the same source anchors and paints marks in both views', async () => {
    const wrapper = open('**甲&amp;𠀀**', {
      editable: false, format: 'markdown', annotations: [annotation({ ranges: [{ start: 3, end: 8 }], exact: '&amp;' })],
    })
    await nextTick()
    const article = wrapper.get('.reader-markdown-preview')
    expect(article.find('.reader-annotation').text()).toBe('&')
    const marked = article.get('.reader-annotation').element.firstChild!
    const range = document.createRange()
    range.setStart(marked, 0); range.setEnd(marked, 1)
    document.getSelection()!.removeAllRanges(); document.getSelection()!.addRange(range)
    await article.trigger('mouseup')
    expect(wrapper.emitted('selection')!.at(-1)![0]).toMatchObject({ ranges: [{ start: 3, end: 8 }], exact: '&amp;', displayExact: '&' })
    const sourceButton = wrapper.findAll('button').find(button => button.text() === 'Markdown 源码')!
    await sourceButton.trigger('click')
    expect(wrapper.find('.cm-content .reader-annotation').exists()).toBe(true)
    editor(wrapper).dispatch({ selection: { anchor: 2, head: 10 } })
    expect(wrapper.emitted('selection')!.at(-1)![0]).toMatchObject({ exact: '甲&amp;𠀀', displayExact: '甲&𠀀' })
  })

  it('opens large Markdown as full source and removes background preview work when hidden or closed', async () => {
    vi.stubGlobal('Worker', FakeMarkdownWorker)
    vi.spyOn(Element.prototype, 'clientWidth', 'get').mockReturnValue(640)
    vi.spyOn(Element.prototype, 'clientHeight', 'get').mockReturnValue(480)
    const source = '正文行\n'.repeat(18_000)
    const wrapper = open(source, { format: 'markdown', editable: false })
    expect(editor(wrapper).state.doc.length).toBe(source.length)
    expect(FakeMarkdownWorker.instances).toHaveLength(0)
    await wrapper.get('button:last-of-type').trigger('click')
    const first = FakeMarkdownWorker.instances[0]!
    expect(first.postMessage.mock.calls[1]?.[0]).toMatchObject({ task: 'windowIndex' })
    expect(wrapper.text()).toContain('正在生成排版预览')
    first.reply([{ id: 0, from: 0, to: source.length, estimate: 64, characters: source.length, lines: 18_000 }])
    await flushPromises()
    expect(first.postMessage.mock.calls[2]?.[0]).toMatchObject({ task: 'windowBlocks', input: { ids: [0] } })
    first.reply([{ id: 0, html: '<p>排版完成</p>', unmappedLeaves: 0 }])
    await flushPromises()
    expect(wrapper.get('.reader-markdown-preview').text()).toBe('排版完成')
    await wrapper.setProps({ active: false })
    expect(first.terminate).toHaveBeenCalledOnce()
    expect(wrapper.find('.reader-markdown-preview').exists()).toBe(false)
    await wrapper.setProps({ active: true })
    const second = FakeMarkdownWorker.instances[1]!
    wrappers.splice(wrappers.indexOf(wrapper), 1)
    wrapper.unmount()
    expect(second.terminate).toHaveBeenCalledOnce()
  })

  it('ignores stale large Markdown selections while reusing the current source worker', async () => {
    vi.stubGlobal('Worker', FakeMarkdownWorker)
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const wrapper = open('甲乙丙\n'.repeat(18_000), { format: 'markdown' })
    const view = editor(wrapper)
    view.dispatch({ selection: { anchor: 0, head: 2 } })
    await vi.advanceTimersByTimeAsync(80)
    const first = FakeMarkdownWorker.instances[0]!
    expect(first.postMessage.mock.calls[1]?.[0]).toMatchObject({ task: 'sourceSelection' })
    view.dispatch({ selection: { anchor: 2 } })
    expect(first.terminate).not.toHaveBeenCalled()
    first.reply({ ranges: [{ start: 0, end: 2 }], exact: '甲乙', prefix: '', suffix: '' })
    await flushPromises()
    expect(wrapper.emitted('selection')).toBeUndefined()
    view.dispatch({ selection: { anchor: 1, head: 3 } })
    await vi.advanceTimersByTimeAsync(80)
    expect(FakeMarkdownWorker.instances).toHaveLength(1)
    expect(first.postMessage.mock.calls[2]?.[0]).toMatchObject({ task: 'sourceSelection', input: { ranges: [{ start: 1, end: 3 }] } })
    first.reply({ ranges: [{ start: 1, end: 3 }], exact: '乙丙', prefix: '甲', suffix: '\n' })
    await flushPromises()
    expect(wrapper.emitted('selection')?.at(-1)?.[0]).toMatchObject({ exact: '乙丙' })
    await wrapper.setProps({ active: false })
    expect(first.terminate).toHaveBeenCalledOnce()
  })
})
