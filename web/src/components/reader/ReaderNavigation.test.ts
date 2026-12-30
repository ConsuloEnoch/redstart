import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { nextTick } from 'vue'
import ReaderNavigation from './ReaderNavigation.vue'

const mocks = vi.hoisted(() => ({ call: vi.fn(), suppress: vi.fn() }))
vi.mock('../../readerData', () => ({ readerCall: mocks.call, readerError: (reason: any) => reason instanceof Error ? reason.message : String(reason) }))
vi.mock('../../nativeViews', () => ({ suppressNativeViews: mocks.suppress }))
const row = (id: number, title = '同名章节', parentId: number | null = null) => ({ id, title, parentId, order: id * 10, kind: 'outline', pageNo: id, pageId: id, level: parentId ? 2 : 1, pageLabel: null })
let rows = [row(1), row(2, '同名章节', 1)]
let labels: Array<{ scanPageNo: number; label: string }> = []
let wrapper: VueWrapper | undefined
const props = { generation: 'synthetic-generation', docId: 4, pageId: 8, pageNo: 3, totalPages: 20, annotations: [], text: '# 真标题\n\n```md\n# 代码中的标题\n```', format: 'markdown' as const }
async function open(extra = {}) {
  wrapper = mount(ReaderNavigation, { props: { ...props, ...extra }, attachTo: document.body })
  await flushPromises()
  return wrapper
}
function button(label: string) {
  const found = [...document.querySelectorAll<HTMLButtonElement>('button')].find(item => item.textContent?.trim() === label)
  expect(found, `button ${label}`).toBeTruthy()
  return found!
}
async function click(label: string) { button(label).click(); await flushPromises() }
async function input(selector: string, value: string) {
  const field = document.querySelector<HTMLInputElement>(selector)!
  field.value = value
  field.dispatchEvent(new Event('input', { bubbles: true }))
  await flushPromises()
}
async function openNumbering() {
  await click('编号操作')
  const item = [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find(element => element.textContent?.trim() === '连续编号…')!
  item.click()
  await flushPromises()
}
async function selectTab(label: string) {
  button(label).dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0 }))
  button(label).click(); await flushPromises()
}
async function selectEntryMenu(selector: string, label: string, keyboard = false) {
  const entry = wrapper!.get(selector)
  if (keyboard) {
    ;(entry.element as HTMLElement).focus()
    await entry.trigger('keydown', { key: 'F10', shiftKey: true })
  } else await entry.trigger('contextmenu', { button: 2 })
  await flushPromises()
  const item = [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')]
    .find((element) => element.textContent?.trim() === label)
  expect(item, `menu item ${label}`).toBeTruthy()
  item!.click()
  await flushPromises()
}
beforeEach(() => {
  rows = [row(1), row(2, '同名章节', 1)]
  labels = []
  mocks.call.mockReset(); mocks.suppress.mockReset()
  mocks.call.mockImplementation(async (operation: string, params: Record<string, any>) => {
    if (operation === 'outline-list') return { rows: rows.slice(params.offset, params.offset + params.limit), total: rows.length, offset: params.offset, nextOffset: Math.min(rows.length, params.offset + params.limit) }
    if (operation === 'labels-list') return { rows: labels, total: labels.length, offset: 0, nextOffset: labels.length }
    if (operation === 'labels-set') {
      labels = [...labels.filter(row => row.scanPageNo !== params.scan_page_no), { scanPageNo: params.scan_page_no, label: params.label }]
      return { saved: true }
    }
    if (operation === 'labels-preview') {
      const row = { scanPageNo: 3, oldLabel: null, newLabel: '9', skipped: false, action: 'add' }
      return { token: 'synthetic-token', rows: [row], samples: [row, { ...row, scanPageNo: 120, newLabel: '126' }],
        total: 120, updates: 120, added: 120, replaced: 0, unchanged: 0, conflicts: 0, offset: params.offset, nextOffset: params.offset + 50 }
    }
    return { saved: true, removed: 1 }
  })
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} unobserve() {} })
})
afterEach(() => { wrapper?.unmount(); wrapper = undefined; document.body.replaceChildren(); vi.unstubAllGlobals() })

describe('ReaderNavigation explicit edits and targets', () => {
  it('loads every outline page and derives headings from Markdown syntax', async () => {
    rows = Array.from({ length: 101 }, (_, index) => row(index + 1, `章节${index + 1}`))
    await open()
    expect(mocks.call.mock.calls.filter(([operation]) => operation === 'outline-list').map(([, params]) => params.offset)).toEqual([0, 100])
    expect(wrapper!.findAll('[data-outline-id]')).toHaveLength(101)
    expect(wrapper!.text()).toContain('真标题')
    expect(wrapper!.text()).not.toContain('代码中的标题')
    await click('真标题')
    expect(wrapper!.emitted('navigate')!.at(-1)![0]).toEqual({ page: 3, ranges: [{ start: 2, end: 5 }] })
  })

  it('keeps duplicate titles separate and saves the chosen stable ID', async () => {
    await open()
    await selectEntryMenu('[data-outline-id="2"]', '编辑章节', true)
    const input = document.querySelector<HTMLInputElement>('[role="dialog"] input')!
    input.value = '修改第二条'; input.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick(); await click('保存条目')
    const write = mocks.call.mock.calls.find(([operation]) => operation === 'outline-upsert')!
    expect(write[1].row).toEqual({ id: 2, title: '修改第二条', page_no: 2, kind: 'outline' })
    expect(wrapper!.emitted('changed')).toContainEqual(['outline'])
  })

  it('keeps save as the only primary action when closing a modified chapter', async () => {
    await open()
    await selectEntryMenu('[data-outline-id="2"]', '编辑章节')
    await input('[role="dialog"] input', '未保存的章节名')
    await click('取消')
    const prompt = document.querySelector('[role="alertdialog"]')!
    expect(prompt.textContent).toContain('当前编辑有未保存修改')
    expect([...prompt.querySelectorAll('.bg-primary')]).toEqual([button('保存修改')])
    expect(button('放弃修改').classList.contains('border-input')).toBe(true)
    await click('继续编辑')
    expect(document.querySelector<HTMLInputElement>('[role="dialog"] input')?.value).toBe('未保存的章节名')
  })

  it('previews subtree deletion and never writes before explicit confirmation', async () => {
    await open()
    await selectEntryMenu('[data-outline-id="1"]', '删除章节')
    expect(document.querySelector('[role="alertdialog"]')!.textContent).toContain('共 2 条')
    expect(mocks.call.mock.calls.some(([operation]) => operation === 'outline-remove')).toBe(false)
    await click('确认删除')
    expect(mocks.call).toHaveBeenCalledWith('outline-remove', expect.objectContaining({ id: 1, doc_id: 4 }))
  })

  it('expands the current chapter path and uses the same sibling snapshots for keyboard and drop', async () => {
    rows.push(row(3, '第三章'))
    await open({ pageNo: 1 })
    const first = wrapper!.get('[data-outline-id="1"]')
    expect(first.attributes('aria-expanded')).toBe('false')
    expect(wrapper!.find('[data-outline-id="2"]').exists()).toBe(false)
    await first.trigger('keydown', { key: 'ArrowRight' })
    expect(first.attributes('aria-expanded')).toBe('true')
    await first.trigger('keydown', { key: 'ArrowLeft' })
    expect(first.attributes('aria-expanded')).toBe('false')
    await wrapper!.setProps({ pageNo: 2 })
    expect(wrapper!.get('[data-outline-id="2"]').attributes('aria-selected')).toBe('true')
    await first.trigger('keydown', { key: 'ArrowDown', altKey: true })
    await flushPromises()
    expect(mocks.call).toHaveBeenCalledWith('outline-move', expect.objectContaining({
      id: 1, parent_id: null, before_id: null, expected_source_parent_id: null,
      expected_source_ids: [1, 3], expected_target_ids: [1, 3],
    }))
    const dataTransfer = { effectAllowed: '', dropEffect: '', setData: vi.fn() }
    await wrapper!.get('[data-outline-id="3"]').trigger('dragstart', { dataTransfer })
    await first.trigger('dragover', { dataTransfer, clientY: -1 })
    expect(first.classes()).toContain('drop-before')
    await first.trigger('drop', { dataTransfer })
    await flushPromises()
    expect(mocks.call).toHaveBeenCalledWith('outline-move', expect.objectContaining({
      id: 3, parent_id: null, before_id: 1, expected_source_ids: [1, 3],
    }))
  })

  it('shows the saved original page beside a bookmark scan input without a query form', async () => {
    rows = [{ ...row(1, '旧子书签', 9), kind: 'bookmark' }]
    labels = [{ scanPageNo: 2, label: 'iv' }, { scanPageNo: 5, label: 'iv' }, { scanPageNo: 8, label: 'IV' }]
    await open(); await selectTab('书签')
    await selectEntryMenu('[data-bookmark-id="1"] button', '编辑书签')
    const dialog = document.querySelector('[role="dialog"]')!
    expect(dialog.textContent).not.toMatch(/稳定 ID|父级条目|顺序/)
    const scan = dialog.querySelector<HTMLInputElement>('input[id^="reader-outline-page-"]')!
    scan.value = '5'
    scan.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    expect(scan.parentElement!.textContent).toContain('原书页 iv')
    expect(dialog.textContent).not.toContain('查询扫描页')
    expect(dialog.querySelector('details')).toBeNull()
    expect(mocks.call.mock.calls.some(([operation]) => operation === 'outline-upsert')).toBe(false)
    await click('保存条目')
    expect(mocks.call).toHaveBeenCalledWith('outline-upsert', expect.objectContaining({
      row: { id: 1, kind: 'bookmark', title: '旧子书签', page_no: 5 },
    }))
  })

  it('binds paged label display and apply to the preview token', async () => {
    labels = [{ scanPageNo: 3, label: '9' }]
    await open(); await selectTab('页码')
    expect(wrapper!.find('input[id^="reader-first-"]').exists()).toBe(false)
    await openNumbering()
    expect(document.querySelector<HTMLInputElement>('input[id^="reader-first-"]')!.value).toBe('3')
    expect(document.querySelector<HTMLInputElement>('input[id^="reader-book-"]')!.value).toBe('9')
    await click('预览编号')
    expect(mocks.call.mock.calls.some(([operation]) => operation === 'labels-apply')).toBe(false)
    await click('展开完整明细')
    await click('下一批')
    expect(mocks.call).toHaveBeenCalledWith('labels-preview', expect.objectContaining({ token: 'synthetic-token', offset: 50, limit: 50 }))
    await click('确认保存 120 页')
    expect(mocks.call).toHaveBeenCalledWith('labels-apply', expect.objectContaining({ token: 'synthetic-token', generation: props.generation, doc_id: 4 }))
  })

  it('makes a fresh preview and keeps the requested scan range', async () => {
    labels = [{ scanPageNo: 3, label: '9' }]
    await open(); await selectTab('页码')
    await openNumbering()
    await input('input[id^="reader-first-"]', '2')
    ;(document.querySelector('[id^="reader-end-custom-"]') as HTMLElement).click()
    await flushPromises()
    await input('input[aria-label="结束扫描页"]', '9')
    await click('预览编号')
    expect(mocks.call).toHaveBeenCalledWith('labels-preview', expect.objectContaining({ from_scan_page: 2, to_scan_page: 9, offset: 0 }))
    await click('返回修改')
    await click('预览编号')
    const call = mocks.call.mock.calls.filter(([operation]) => operation === 'labels-preview').at(-1)!
    expect(call[1]).not.toHaveProperty('token')
    await input('input[id^="reader-book-"]', '20')
    expect(document.body.textContent).not.toContain('确认保存 120 页')
  })

  it('keeps the current scan and book input in one row and saves only changed values', async () => {
    labels = [{ scanPageNo: 3, label: '9' }]
    await open(); await selectTab('页码')
    const row = wrapper!.get('.reader-current-label')
    expect(row.text()).toContain('扫描 3 → 原书')
    expect((row.get('button').element as HTMLButtonElement).disabled).toBe(true)
    await row.get('input').setValue('10')
    await row.get('input').trigger('keydown', { key: 'Enter' })
    await row.get('input').trigger('blur')
    expect(wrapper!.get('.reader-current-status').text()).toBe('未保存')
    expect(mocks.call.mock.calls.some(([operation]) => operation === 'labels-set')).toBe(false)
    await row.get('button').trigger('click')
    await flushPromises()
    expect(mocks.call).toHaveBeenCalledWith('labels-set', expect.objectContaining({ scan_page_no: 3, label: '10' }))
    expect(wrapper!.get('.reader-current-status').text()).toBe('已保存')
  })

  it('retains the unsaved value and enables retry when the save button fails', async () => {
    labels = [{ scanPageNo: 3, label: '9' }]
    await open(); await selectTab('页码')
    const normal = mocks.call.getMockImplementation()!
    let fail = true
    mocks.call.mockImplementation((operation, params) => operation === 'labels-set' && fail
      ? Promise.reject(new Error('合成页码保存失败')) : normal(operation, params))
    const row = wrapper!.get('.reader-current-label')
    await row.get('input').setValue('10')
    await row.get('button').trigger('click'); await flushPromises()
    expect((row.get('input').element as HTMLInputElement).value).toBe('10')
    expect(wrapper!.get('.reader-current-status').text()).toBe('未保存')
    expect(labels[0]!.label).toBe('9')
    expect((row.get('button').element as HTMLButtonElement).disabled).toBe(false)
    fail = false
    await row.get('button').trigger('click'); await flushPromises()
    expect(labels[0]!.label).toBe('10')
    expect(wrapper!.get('.reader-current-status').text()).toBe('已保存')
  })

  it('does not use a late response for a new document and releases native view suppression', async () => {
    let resolveRows!: (value: unknown) => void
    const waiting = new Promise(resolve => { resolveRows = resolve })
    mocks.call.mockImplementation(async (operation: string, params: Record<string, any>) => {
      if (operation === 'outline-list' && params.doc_id === 4) return waiting
      return { rows: [], total: 0, offset: 0, nextOffset: 0 }
    })
    wrapper = mount(ReaderNavigation, { props, attachTo: document.body })
    await wrapper.setProps({ docId: 5 })
    resolveRows({ rows: [row(1, '过期标题')], total: 1, offset: 0, nextOffset: 1 })
    await flushPromises()
    expect(wrapper.text()).not.toContain('过期标题')
    await click('新增章节')
    const activeReason = mocks.suppress.mock.calls.find(([value]) => value === true)![1]
    wrapper.unmount(); wrapper = undefined
    expect(mocks.suppress).toHaveBeenCalledWith(false, activeReason)
  })

  it('discards unsaved page labels on navigation and restores only saved values', async () => {
    labels = [{ scanPageNo: 3, label: '9' }, { scanPageNo: 4, label: 'iv' }]
    await open(); await selectTab('页码')
    const field = () => wrapper!.get('input[id^="reader-label-"]')
    const api = wrapper!.vm as unknown as { hasUnsavedChanges(): boolean }
    await field().setValue('10')
    await selectTab('书签'); await selectTab('页码')
    expect((field().element as HTMLInputElement).value).toBe('10')
    await wrapper!.setProps({ pageNo: 4, pageId: 9 })
    expect((field().element as HTMLInputElement).value).toBe('iv')
    expect(api.hasUnsavedChanges()).toBe(false)
    await wrapper!.setProps({ pageNo: 3, pageId: 8 })
    expect((field().element as HTMLInputElement).value).toBe('9')
    expect(wrapper!.get('.reader-current-status').text()).toBe('已保存')
    expect(mocks.call.mock.calls.some(([operation]) => operation === 'labels-set')).toBe(false)
    await field().setValue('10')
    await click('保存'); await flushPromises()
    await wrapper!.setProps({ pageNo: 5, pageId: 10 })
    expect((field().element as HTMLInputElement).value).toBe('')
    await field().setValue('未保存')
    await wrapper!.setProps({ pageNo: 3, pageId: 8 })
    expect((field().element as HTMLInputElement).value).toBe('10')
    await wrapper!.setProps({ pageNo: 5, pageId: 10 })
    expect((field().element as HTMLInputElement).value).toBe('')
    expect(wrapper!.get('.reader-current-status').text()).toBe('尚未标注')
    expect(api.hasUnsavedChanges()).toBe(false)
  })

  it('asks before closing unsaved auxiliary edits on the current page', async () => {
    await open(); await selectTab('页码')
    await wrapper!.get('input[id^="reader-label-"]').setValue('十二')
    const api = wrapper!.vm as unknown as { requestClose(): Promise<boolean>; hasUnsavedChanges(): boolean }
    expect(api.hasUnsavedChanges()).toBe(true)
    const continuePromise = api.requestClose()
    await flushPromises(); await click('继续编辑')
    expect(await continuePromise).toBe(false)
    expect(api.hasUnsavedChanges()).toBe(true)
    const savePromise = api.requestClose()
    await flushPromises(); await click('保存修改')
    expect(await savePromise).toBe(true)
    expect(mocks.call).toHaveBeenCalledWith('labels-set', expect.objectContaining({ scan_page_no: 3, label: '十二' }))
    expect(api.hasUnsavedChanges()).toBe(false)
  })
})
