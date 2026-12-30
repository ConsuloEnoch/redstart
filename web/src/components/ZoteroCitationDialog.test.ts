import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { DOMWrapper, mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ZoteroCitationDialog from './ZoteroCitationDialog.vue'
import { useLibraryStore } from '../stores/library'
import type { DemoDocument } from '../domain/catalogue'

const sampleDoc: DemoDocument = {
  id: 1,
  title: '江南市镇史料汇编',
  author: '张明远',
  year: 1986,
  pubYear: 1986,
  dateDisplay: '1986',
  docType: '图书',
  publisher: '中华书局',
  pubPlace: '北京',
  isbn: '978-7-101-00001-0',
  archive: '',
  sourceArchive: '',
  sourceCollection: '',
  identifier: '',
  pages: 10,
  ocrDone: 10,
  vectorDone: 0,
  tags: [],
}

describe('ZoteroCitationDialog', () => {
  beforeEach(() => {
    vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
    setActivePinia(createPinia())
    const lib = useLibraryStore()
    lib.accept({
      mode: 'ready',
      generation: 'gen-test-1',
      path: 'D:/synthetic/lib',
      name: '合成库',
      schema_version: 13,
      target_schema: 13,
      pending_migrations: [],
      counts: { documents: 1, files: 1, pages: 10 },
      warnings: [],
    })
  })

  afterEach(() => {
    delete (window as any).shiliao
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('identifies the bridge and offers local exports when Zotero is offline', async () => {
    ;(window as any).shiliao = {
      zotero: {
        status: vi.fn().mockResolvedValue({ ok: true, result: { connected: false, libraries: [], error: null } }),
        links: vi.fn().mockResolvedValue({ ok: true, result: {
          generation: 'gen-test-1',
          rows: [{ ...sampleDoc, docId: 1, status: 'unlinked', link: null, uncertainWrites: [] }],
        } }),
      },
    }
    const wrapper = mount(ZoteroCitationDialog, { attachTo: document.body, props: { targets: [sampleDoc] } })
    await flushPromises()
    const dialog = new DOMWrapper(document.querySelector<HTMLElement>('[role="dialog"]')!)
    expect(dialog.text()).toContain('「水渠桥接」加载项')
    expect(dialog.text()).toContain('BibTeX 或 CSL JSON')
    wrapper.unmount()
  })

  it('shows connected status, prepares Word citation, and revokes cleanly', async () => {
    const wordPrepare = vi.fn().mockResolvedValue({
      ok: true,
      result: {
        requestId: 'req-word-1234',
        state: 'pending',
        remainingSeconds: 600,
        instruction: '请切换到 Word 点击 Add/Edit Citation。',
        targets: [{ docId: 1, title: '江南市镇史料汇编', key: 'BOOK1234', library: { type: 'user' } }],
      },
    })
    const wordRevoke = vi.fn().mockResolvedValue({
      ok: true,
      result: { requestId: 'req-word-1234', revoked: true, state: 'revoked' },
    })

    ;(window as any).shiliao = {
      zotero: {
        status: vi.fn().mockResolvedValue({
          ok: true,
          result: {
            connected: true,
            schema: 1,
            pluginVersion: '0.1.0',
            zoteroVersion: '10.0.8',
            verified: true,
            writeEnabled: true,
            prefillEnabled: true,
            instanceId: 'inst-1',
            libraries: [{ type: 'user', name: '我的文库', editable: true }],
            pendingHandoff: null,
            error: null,
            errorCode: null,
          },
        }),
        links: vi.fn().mockResolvedValue({
          ok: true,
          result: {
            generation: 'gen-test-1',
            currentInstanceId: 'inst-1',
            rows: [{
              docId: 1,
              documentUuid: 'uuid-1',
              title: '江南市镇史料汇编',
              author: '张明远',
              pubYear: 1986,
              dateDisplay: '1986',
              docType: '图书',
              publisher: '中华书局',
              pubPlace: '北京',
              isbn: '978-7-101-00001-0',
              sourceArchive: '',
              sourceCollection: '',
              identifier: '',
              status: 'linked',
              reviewReason: null,
              link: {
                documentUuid: 'uuid-1',
                instanceId: 'inst-1',
                library: { type: 'user', groupID: null },
                itemKey: 'BOOK1234',
                itemType: 'book',
                lastDateModified: '2026-11-27 10:00:00',
                lastSnapshot: {},
                managedFields: ['title'],
                status: 'linked',
                createdAt: '',
                updatedAt: '',
              },
              uncertainWrites: [],
            }],
          },
        }),
        wordPrepare,
        wordStatus: vi.fn().mockResolvedValue({ ok: true, result: { requestId: 'req-word-1234', state: 'pending', remainingSeconds: 598 } }),
        wordRevoke,
      },
    }

    const wrapper = mount(ZoteroCitationDialog, { attachTo: document.body, props: { targets: [sampleDoc] } })
    await flushPromises()
    const dialog = new DOMWrapper(document.querySelector<HTMLElement>('[role="dialog"]')!)

    expect(dialog.text()).toContain('已连接 Zotero 10.0.8')
    expect(dialog.text()).toContain('已关联 BOOK1234')

    const prepareBtn = dialog.findAll('button').find(b => b.text().includes('准备 Word 引文'))
    expect(prepareBtn?.attributes('disabled')).toBeUndefined()
    await prepareBtn!.trigger('click')
    await flushPromises()

    expect(wordPrepare).toHaveBeenCalledWith('gen-test-1', [1], 600)
    expect(dialog.text()).toContain('待插入')

    const revokeBtn = dialog.findAll('button').find(b => b.text().includes('撤回请求'))
    await revokeBtn!.trigger('click')
    await flushPromises()

    expect(wordRevoke).toHaveBeenCalledWith('req-word-1234')
    expect(dialog.text()).toContain('已撤回')
    wrapper.unmount()
  })

  it('disables write and Word prepare when Zotero version is unverified', async () => {
    ;(window as any).shiliao = {
      zotero: {
        status: vi.fn().mockResolvedValue({
          ok: true,
          result: {
            connected: true,
            schema: 1,
            pluginVersion: '0.1.0',
            zoteroVersion: '99.0.0',
            verified: false,
            writeEnabled: true,
            prefillEnabled: false,
            instanceId: 'inst-1',
            libraries: [{ type: 'user', name: '我的文库', editable: true }],
            pendingHandoff: null,
            error: null,
            errorCode: null,
          },
        }),
        links: vi.fn().mockResolvedValue({
          ok: true,
          result: {
            generation: 'gen-test-1',
            currentInstanceId: 'inst-1',
            rows: [{
              docId: 1,
              documentUuid: 'uuid-1',
              title: '江南市镇史料汇编',
              author: '张明远',
              pubYear: 1986,
              dateDisplay: '1986',
              docType: '图书',
              publisher: '中华书局',
              pubPlace: '北京',
              isbn: '',
              sourceArchive: '',
              sourceCollection: '',
              identifier: '',
              status: 'linked',
              reviewReason: null,
              link: null,
              uncertainWrites: [],
            }],
          },
        }),
      },
    }

    const wrapper = mount(ZoteroCitationDialog, { attachTo: document.body, props: { targets: [sampleDoc] } })
    await flushPromises()
    const dialog = new DOMWrapper(document.querySelector<HTMLElement>('[role="dialog"]')!)

    expect(dialog.text()).toContain('Zotero 版本未验证（只读）')
    const prepareBtn = dialog.findAll('button').find(b => b.text().includes('准备 Word 引文'))
    const createBtn = dialog.findAll('button').find(b => b.text().includes('预览并新建条目'))
    expect(prepareBtn?.attributes('disabled')).toBeDefined()
    expect(createBtn?.attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })
})
