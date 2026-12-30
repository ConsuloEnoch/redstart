import { createPinia, setActivePinia } from 'pinia'
import { DOMWrapper, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import TargetPreviewDialog from './TargetPreviewDialog.vue'
import { demoDocuments } from '../domain/catalogue'
import { useLibraryStore } from '../stores/library'
import type { DeletePreview, ElectronApi } from '../../electron/contracts'

let wrapper: ReturnType<typeof mount> | undefined
const targets = demoDocuments.slice(0, 2)
const proposal = (): DeletePreview => ({
  token: 'frozen-targets', keep_files: true, confirmation_required: true, draftCount: 0,
  rows: targets.map((doc, index) => ({ id: doc.id, title: '核对题名' + doc.id, page_count: index + 1 })), pages: 3,
})
async function show(kind: 'delete' | 'export' | 'cite' | 'tags' | 'more') {
  wrapper = mount(TargetPreviewDialog, { props: { kind, targets }, attachTo: document.body })
  await flushPromises()
  return new DOMWrapper(document.body.querySelector<HTMLElement>('[role="dialog"], [role="alertdialog"]')!)
}
beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  setActivePinia(createPinia())
  const library = useLibraryStore()
  library.value = { ...library.value, mode: 'ready', generation: 'g', path: 'X:/synthetic', counts: { documents: 2 } }
  window.shiliao = {
    catalogue: {
      deletePreview: vi.fn(async () => proposal()),
      deleteConfirm: vi.fn(async () => ({ deleted: 2, recovery_database: 'synthetic', library: library.value })),
      query: vi.fn(async () => ({ generation: 'g', rows: [], ids: [], total: 0, totalHits: 0, hits: {}, publication: [], types: [], tags: [] })),
    },
  } as unknown as ElectronApi
})
afterEach(() => { wrapper?.unmount(); wrapper = undefined; document.body.innerHTML = ''; delete window.shiliao; vi.unstubAllGlobals(); vi.restoreAllMocks() })

it.each([
  ['export', 'sk export <库> --doc <文献ID>', '不会创建导出文件'],
  ['cite', 'sk cite <库> <文献ID> --style gb', '不是可直接使用的学术引用'],
  ['tags', 'sk tag <库> add <文献ID> <标签>', '不会修改文献标签'],
] as const)('shows %s limits and manual CLI alternatives without executing a data operation', async (kind, command, limit) => {
  const dialog = await show(kind)
  const help = dialog.get('[aria-label="功能限制与 CLI 替代用法"]')
  expect(help.text()).toContain('暂未接入')
  expect(help.text()).toContain(limit)
  expect(help.text()).toContain('不会由此窗口执行')
  expect(help.findAll('code').map(item => item.text())).toContain(command)
  expect(dialog.findAll('.target-list > div')).toHaveLength(2)
  expect(dialog.findAll('button').some(button => button.text().includes('执行'))).toBe(false)
  expect(dialog.text()).not.toMatch(/Web\s*[45]/)
  expect(window.shiliao!.catalogue.deletePreview).not.toHaveBeenCalled()
  expect(window.shiliao!.catalogue.deleteConfirm).not.toHaveBeenCalled()
  await dialog.findAll('button').find(button => button.text() === '关闭说明')!.trigger('click')
  expect(wrapper!.emitted('close')).toEqual([[]])
})

it('keeps real deletion behind its existing preview and explicit confirmation', async () => {
  const dialog = await show('delete')
  const api = window.shiliao!.catalogue
  expect(api.deletePreview).toHaveBeenCalledWith('g', targets.map(doc => doc.id))
  expect(dialog.text()).toContain('核对题名1')
  expect(dialog.text()).toContain('共 3 页')
  const [originalFiles, review] = dialog.findAll('[role="checkbox"]')
  expect(originalFiles!.attributes('aria-checked')).toBe('true')
  expect(originalFiles!.attributes()).toHaveProperty('disabled')
  expect(dialog.text()).toContain('桌面端不提供彻底删除原件')
  const confirm = dialog.findAll('button').find(button => button.text() === '确认删除库记录')!
  expect(confirm.attributes()).toHaveProperty('disabled')
  await review!.trigger('click')
  expect(confirm.attributes('disabled')).toBeUndefined()
  await wrapper!.setProps({ targets: [demoDocuments[3]] })
  expect(dialog.findAll('.target-list > div')).toHaveLength(2)
  await confirm.trigger('click')
  await flushPromises()
  expect(api.deleteConfirm).toHaveBeenCalledExactlyOnceWith('g', 'frozen-targets', true)
  expect(wrapper!.emitted('close')).toEqual([[]])
})

it.each([
  ['missing document', { rows: proposal().rows.slice(0, 1) }],
  ['repeated document', { rows: [proposal().rows[0]!, proposal().rows[0]!] }],
  ['inconsistent page count', { pages: 99 }],
  ['uncommitted drafts', { draftCount: 1 }],
  ['missing original policy', { keep_files: false }],
  ['missing token', { token: '' }],
] as const)('blocks deletion when the preview reports %s', async (_, change) => {
  const api = window.shiliao!.catalogue
  vi.mocked(api.deletePreview!).mockResolvedValue({ ...proposal(), ...change } as DeletePreview)
  const dialog = await show('delete')
  expect(dialog.get('[role="alert"]').text()).toMatch(/不一致|未提交的草稿/)
  expect(dialog.findAll('[role="checkbox"]').at(-1)!.attributes()).toHaveProperty('disabled')
  expect(dialog.get('[data-variant="destructive"]').attributes()).toHaveProperty('disabled')
  expect(api.deleteConfirm).not.toHaveBeenCalled()
})

it('rejects a late preview from a different library', async () => {
  let finish!: (response: DeletePreview) => void
  const api = window.shiliao!.catalogue
  vi.mocked(api.deletePreview!).mockImplementation(() => new Promise(resolve => { finish = resolve }))
  const dialog = await show('delete')
  expect(dialog.text()).toContain('正在核对')
  useLibraryStore().value.generation = 'new'
  finish(proposal())
  await flushPromises()
  expect(dialog.text()).toContain('资料库已切换')
  expect(dialog.find('.target-list').exists()).toBe(false)
  expect(dialog.get('[data-variant="destructive"]').attributes()).toHaveProperty('disabled')
  expect(api.deleteConfirm).not.toHaveBeenCalled()
})

it('keeps selection inspection and demo deletion explicitly read only', async () => {
  const selection = await show('more')
  expect(selection.text()).toContain('只读预览当前固定目标')
  wrapper!.unmount()
  useLibraryStore().value.mode = 'demo'
  const dialog = await show('delete')
  expect(dialog.text()).toContain('当前为演示预览，不执行删除')
  expect(dialog.findAll('button').some(button => button.text() === '确认删除库记录')).toBe(false)
  expect(window.shiliao!.catalogue.deletePreview).not.toHaveBeenCalled()
  expect(window.shiliao!.catalogue.deleteConfirm).not.toHaveBeenCalled()
})
