import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { readerQueryClient } from '../readerData'
import { useWorkbenchStore } from '../stores/workbench'
import type { VectorPassage, VectorSpanLocation } from '../../electron/contracts'
import VectorInlinePreview from './VectorInlinePreview.vue'

const source = (pageNo: number, start: number, end: number): VectorSpanLocation => ({
  libraryUuid: 'library', documentUuid: 'document', docId: 5,
  pageUuid: 'page-' + pageNo, pageId: 100 + pageNo, pageNo, bookPageLabel: '第' + pageNo + '版',
  sourceFileId: null, textVersion: 'revision-' + pageNo, ranges: [{ start, end }],
})
const passage = (...spans: VectorSpanLocation[]): VectorPassage => ({
  granularity: 'chunk', chunkId: null, score: 0.9, text: '榜单摘录', snippet: '榜单摘录',
  pageNo: spans[0]?.pageNo ?? 1, pageNos: spans.map(s => s.pageNo), bookPageLabel: null, spans,
})
function page(number: number, text: string) {
  const length = Array.from(text).length
  return {
    ...source(number, 0, 1), generation: 'g', page: number, doc: { id: 5 }, status: 'done',
    segments: [{ text, hit: false }], totalChars: length, nextOffset: length,
  }
}
const request = vi.fn()
const cancel = vi.fn()
const original = window.shiliao
enableAutoUnmount(afterEach)
beforeEach(() => {
  setActivePinia(createPinia())
  request.mockReset()
  cancel.mockReset().mockResolvedValue({})
  window.shiliao = { reader: { request, cancel } } as any
})
afterEach(() => {
  readerQueryClient.clear()
  window.shiliao = original
  vi.restoreAllMocks()
})
const preview = (item: VectorPassage, open = true) => mount(VectorInlinePreview, {
  props: { passage: item, open, generation: 'g', stale: false },
})
const button = (wrapper: VueWrapper, label: string) => wrapper.findAll('button').find(b => b.text() === label)!

describe('VectorInlinePreview', () => {
  it('lazily shares a page, highlights code points and remembers both directions per hit', async () => {
    const first = passage(source(1, 420, 423)), second = passage(source(1, 800, 801))
    request.mockResolvedValue(page(1, '前'.repeat(419) + '𠮷甲𠀀乙' + '后'.repeat(420)))
    const row = preview(first, false)
    expect(request).not.toHaveBeenCalled()
    useWorkbenchStore().preferences.resultFontSize = 18
    await row.setProps({ open: true })
    const other = preview(second)
    await flushPromises()
    expect(request).toHaveBeenCalledTimes(1)
    expect(request.mock.calls[0][0]).toBe('page')
    expect(row.get('mark').text()).toBe('甲𠀀乙')
    expect(row.get('p').text()).toBe('前'.repeat(199) + '𠮷甲𠀀乙' + '后'.repeat(200))
    expect(row.get('p').element.style.fontSize).toBe('18px')
    expect(other.get('mark').text()).toBe('后')
    const before = other.get('p').text()
    await button(row, '向前多读').trigger('click')
    await button(row, '向后多读').trigger('click')
    const expanded = row.get('p').text()
    expect(Array.from(expanded)).toHaveLength(803)
    expect(other.get('p').text()).toBe(before)
    await row.setProps({ passage: second })
    await flushPromises()
    expect(row.get('p').text()).toBe(before)
    await row.setProps({ passage: first })
    await flushPromises()
    expect(row.get('p').text()).toBe(expanded)
    await button(row, '向前多读').trigger('click')
    await button(row, '向后多读').trigger('click')
    expect(row.text()).toContain('已到本页开头')
    expect(row.text()).toContain('已到本页末尾')
    expect(request).toHaveBeenCalledTimes(1)
  })

  it('reads only the cited pages in source order, showing the outer context and each distinct interval', async () => {
    request.mockImplementation((_op, params) => page(params.page, params.page === 2 ? '前甲、乙' : '丙后'))
    const row = preview(passage(source(2, 1, 2), source(2, 3, 4), source(3, 0, 1)))
    await flushPromises()
    expect(request.mock.calls.map(call => call[1].page)).toEqual([2, 3])
    expect(row.findAll('mark').map(m => m.text())).toEqual(['甲', '乙', '丙'])
    expect(row.findAll('p').map(p => p.text())).toEqual(['前甲、乙', '丙后'])
    expect(row.text()).toContain('第2版（扫描 2）')
    expect(row.text()).toContain('第3版（扫描 3）')
    expect(row.findAll('button')).toHaveLength(0)
  })

  it('anchors upward reading in the scroll owner and isolates row shortcuts and double-clicks', async () => {
    request.mockResolvedValue(page(1, '前'.repeat(601) + '证' + '后'.repeat(600)))
    const host = document.createElement('div')
    host.style.overflowY = 'auto'
    Object.defineProperties(host, { clientHeight: { value: 200 }, scrollHeight: { value: 1200 } })
    host.scrollTop = 80
    const openRow = vi.fn()
    host.addEventListener('keydown', openRow)
    host.addEventListener('dblclick', openRow)
    const row = mount(VectorInlinePreview, { attachTo: host, props: {
      passage: passage(source(1, 601, 602)), open: true, generation: 'g', stale: false,
    } })
    await flushPromises()
    vi.spyOn(row.get('mark').element, 'getBoundingClientRect')
      .mockReturnValueOnce({ top: 100 } as DOMRect)
      .mockReturnValue({ top: 164 } as DOMRect)
    await button(row, '向前多读').trigger('click')
    await flushPromises()
    expect(host.scrollTop).toBe(144)
    for (const b of row.findAll('button')) {
      await b.trigger('keydown', { key: 'Enter' })
      await b.trigger('keydown', { key: ' ' })
      await b.trigger('dblclick')
    }
    expect(openRow).not.toHaveBeenCalled()
    await row.get('mark').trigger('dblclick')
    expect(openRow).toHaveBeenCalledOnce()
  })

  it('starts page-level results at the top without fabricating an exact match', async () => {
    const legacy = passage({ ...source(1, 0, 1), ranges: [] })
    legacy.granularity = 'page'
    request.mockResolvedValue(page(1, '页'.repeat(241)))
    const row = preview(legacy)
    await flushPromises()
    expect(row.text()).toContain('页级相似')
    expect(row.find('mark').exists()).toBe(false)
    expect(row.get('p').text()).toHaveLength(200)
    await button(row, '向后多读').trigger('click')
    expect(row.get('p').text()).toHaveLength(241)
    expect(row.text()).toContain('已到本页末尾')
  })

  it.each([{ pageUuid: 'replaced' }, { libraryUuid: 'unrelated' }, { textVersion: 'new' }, { pageId: 900 }])(
    'rejects an inconsistent source %o without leaking its text', async patch => {
      request.mockResolvedValue({ ...page(1, '已变更'), ...patch })
      const row = preview(passage(source(1, 1, 3)))
      await flushPromises()
      expect(row.text()).toContain('榜单摘录')
      expect(row.text()).toContain('重新检索')
      expect(row.text()).not.toContain('已变更')
      expect(row.find('mark').exists()).toBe(false)
    },
  )

  it('rejects missing and out-of-bounds ranges without clipping or guessing', async () => {
    request.mockResolvedValue(page(1, '原文'))
    const row = preview(passage())
    await flushPromises()
    expect(request).not.toHaveBeenCalled()
    expect(row.text()).toContain('重新检索')
    await row.setProps({ passage: passage(source(1, 1, 3)) })
    await flushPromises()
    expect(row.find('mark').exists()).toBe(false)
    expect(row.text()).toContain('重新检索')
  })

  it('preserves the excerpt on failure and drops all evidence on invalidation', async () => {
    request.mockRejectedValueOnce(new Error('offline')).mockResolvedValue(page(1, '乙'))
    const row = preview(passage(source(1, 0, 1)))
    await flushPromises()
    expect(row.text()).toContain('榜单摘录')
    await button(row, '重试读取原文').trigger('click')
    await flushPromises()
    expect(row.get('mark').text()).toBe('乙')
    await row.setProps({ stale: true })
    expect(row.find('mark').exists()).toBe(false)
    expect(row.text()).toContain('结果已过期')
    expect(request).toHaveBeenCalledTimes(2)
  })

  it('releases collapsed previews and ignores late responses after switching the target', async () => {
    let finish!: (result: unknown) => void
    request.mockImplementationOnce(() => new Promise(resolve => { finish = resolve })).mockResolvedValue(page(2, '新'))
    const row = preview(passage(source(1, 0, 1)))
    await flushPromises()
    await row.setProps({ open: false })
    expect(row.find('[data-vector-preview]').exists()).toBe(false)
    expect(cancel).toHaveBeenCalledOnce()
    await row.setProps({ open: true, passage: passage(source(2, 0, 1)) })
    await flushPromises()
    finish(page(1, '旧'))
    await flushPromises()
    expect(row.get('mark').text()).toBe('新')
  })
})
