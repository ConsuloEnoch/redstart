import { createPinia } from 'pinia'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Select } from './components/ui/select'
import App from './App.vue'
import{usePanelStore}from'./stores/panels'
import type { WebPreferences } from './stores/workbench'
import type { ElectronApi } from '../electron/contracts'
import { registerReaderFlusher } from './readerData'

const idle: TaskSnapshot = { task_id: null, state: 'idle', sequence: 0, completed: 0, total: 60, message: '测试' }
const preferences: WebPreferences = {
  version: 1,
  previewOpen: false,
  previewWidth: 420,
  readerFontSize: 17,
  pageSize: 50,
  columnOrder: ['checked', 'title', 'hits', 'hitPages', 'hitSnippet', 'author', 'publisher', 'place', 'type', 'year', 'pages', 'ocr', 'vector', 'tag', 'archive', 'identifier', 'isbn', 'id'],
  hiddenColumns: [],
  columnWidths: {},
  sortKey: 'id',
  descending: false,
}
let mounted: VueWrapper | null = null

function api(): ElectronApi {
  return {
    host:{bootstrap:vi.fn(async()=>({mode:'electron',connected:true,renderer:'electron-chromium',version:'0.5.0a3',trayReady:true,singleInstanceReady:true,protocol:1,error:''})),diagnostics:vi.fn(async()=>({})),reportReady:vi.fn(async()=>({accepted:true})),onChanged:()=>()=>{}},
    tasks:{start:vi.fn(async()=>({...idle,task_id:'one',state:'running',sequence:1})),snapshot:vi.fn(async()=>idle),cancel:vi.fn(async()=>({...idle,task_id:'one',state:'stopping',sequence:2})),onChanged:()=>()=>{}},
    workspace:{load:vi.fn(async()=>({values:{layout:null,preferences},warning:''})),save:vi.fn(async()=>({saved:true}))},nativeViews:{reportBounds:vi.fn(async()=>({accepted:0}))},
    libraries:{snapshot:vi.fn(async()=>({mode:'demo',generation:'test',path:null,name:'合成演示库',schema_version:null,target_schema:null,pending_migrations:[],counts:{},warnings:[]})),choose:vi.fn(),create:vi.fn(),open:vi.fn(),recent:vi.fn(async()=>[]),forgetRecent:vi.fn(async()=>({removed:true})),upgrade:vi.fn(),documents:vi.fn()},
    imports:{ocrStatus:vi.fn(async()=>({cpu_available:false,mode:'external',loaded:false,message:'文本直接入库可用'})),choose:vi.fn(),drop:vi.fn(),preflight:vi.fn(),plan:vi.fn(),estimate:vi.fn(),start:vi.fn(),resume:vi.fn(),history:vi.fn(),detail:vi.fn()},
    catalogue:{query:vi.fn(async()=>({generation:'real',rows:[],ids:[],total:0,totalHits:0,hits:{},publication:[],types:[],tags:[]})),records:vi.fn(async()=>({generation:'real',rows:[]})),page:vi.fn()},
  }
}

async function createWrapper(): Promise<VueWrapper> {
  mounted = mount(App, { attachTo: document.body, global: { plugins: [createPinia()] } })
  await flushPromises()
  return mounted
}

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  window.shiliao = api()
})
afterEach(() => { mounted?.unmount(); mounted = null; document.body.innerHTML = ''; delete window.shiliao;vi.useRealTimers();vi.unstubAllGlobals();vi.restoreAllMocks() })

describe('Electron synthetic workbench', () => {
  it('keeps task polling single-flight and waits two seconds after completion', async () => {
    vi.useFakeTimers({toFake:['setTimeout','clearTimeout','setInterval','clearInterval','Date']});vi.spyOn(document,'hidden','get').mockReturnValue(false)
    let complete!:(value:TaskSnapshot)=>void
    vi.mocked(window.shiliao!.tasks.snapshot).mockImplementationOnce(()=>new Promise(resolve=>{complete=resolve}))
    await createWrapper()
    expect(window.shiliao!.tasks.snapshot).toHaveBeenCalledOnce()
    await vi.advanceTimersByTimeAsync(10_000)
    expect(window.shiliao!.tasks.snapshot).toHaveBeenCalledOnce()
    complete(idle);await flushPromises()
    await vi.advanceTimersByTimeAsync(1999)
    expect(window.shiliao!.tasks.snapshot).toHaveBeenCalledOnce()
    await vi.advanceTimersByTimeAsync(1)
    expect(window.shiliao!.tasks.snapshot).toHaveBeenCalledTimes(2)
  })
  it('registers the close flush before bootstrap resolves', async () => {
    let callback!:(()=>Promise<void>)
    const reader={request:vi.fn(),cancel:vi.fn(),onFlushRequested:vi.fn((flush:()=>Promise<void>)=>{callback=flush;return()=>{}})}
    window.shiliao!.reader=reader as unknown as ElectronApi['reader']
    vi.mocked(window.shiliao!.host.bootstrap).mockImplementation(()=>new Promise(()=>{}))
    const flushed=vi.fn(async()=>{}),unregister=registerReaderFlusher('early-close',flushed)
    try{
      mounted=mount(App,{global:{plugins:[createPinia()],stubs:{PanelDock:true}}})
      expect(reader.onFlushRequested).toHaveBeenCalledOnce()
      await callback();expect(flushed).toHaveBeenCalledOnce()
    }finally{unregister()}
  })
  it('ignores the initial change token and publishes subsequent external page invalidation', async () => {
    vi.useFakeTimers({toFake:['setTimeout','clearTimeout','setInterval','clearInterval','Date']});vi.spyOn(document,'hidden','get').mockReturnValue(false)
    vi.mocked(window.shiliao!.libraries.snapshot).mockResolvedValue({mode:'ready',generation:'read-gen',path:'D:/synthetic',name:'Synthetic',schema_version:12,target_schema:12,pending_migrations:[],counts:{},warnings:[]})
    const request=vi.fn().mockResolvedValueOnce({generation:'read-gen',token:'one'}).mockResolvedValue({generation:'read-gen',token:'two'})
    window.shiliao!.reader={request,cancel:vi.fn(),onFlushRequested:()=>()=>{}} as unknown as ElectronApi['reader']
    const events:unknown[]=[];const accept=(event:Event)=>events.push((event as CustomEvent).detail)
    window.addEventListener('reader-external-change',accept)
    try{
      mounted=mount(App,{global:{plugins:[createPinia()],stubs:{PanelDock:true}}});await flushPromises()
      expect(request).toHaveBeenCalledOnce();expect(events).toEqual([])
      await vi.advanceTimersByTimeAsync(2000);await flushPromises()
      expect(events).toEqual([{generation:'read-gen'}])
    }finally{window.removeEventListener('reader-external-change',accept)}
  })
  it('real mode does not populate the welcome screen with synthetic documents',async()=>{
    vi.mocked(window.shiliao!.libraries.snapshot).mockResolvedValue({mode:'none',generation:'empty',path:null,name:'未打开资料库',schema_version:null,target_schema:null,pending_migrations:[],counts:{},warnings:[]})
    const wrapper=await createWrapper();expect(wrapper.find('.library-welcome').exists()).toBe(true);expect(wrapper.find('.library-welcome .page-header').exists()).toBe(false);expect(wrapper.find('tbody tr').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('铁路资料汇编（演示')
  })
  it('shows unavailable recent paths and removes only their record',async()=>{
    vi.mocked(window.shiliao!.libraries.snapshot).mockResolvedValue({mode:'none',generation:'empty',path:null,name:'未打开资料库',schema_version:null,target_schema:null,pending_migrations:[],counts:{},warnings:[]})
    vi.mocked(window.shiliao!.libraries.recent).mockResolvedValueOnce([{id:'missing',kind:'library',name:'失效验收库',displayPath:'D:/synthetic-missing',available:false,unavailableReason:'路径已失效'}]).mockResolvedValue([])
    const wrapper=await createWrapper();expect(wrapper.findAll('.welcome-action-card')).toHaveLength(2);expect(wrapper.get('.recent-library').attributes()).toHaveProperty('disabled');await wrapper.get('button[aria-label="移除最近记录 失效验收库"]').trigger('click');await flushPromises();expect(window.shiliao!.libraries.forgetRecent).toHaveBeenCalledWith('missing');expect(wrapper.find('.recent-library-row').exists()).toBe(false)
  })
  it('separates live import and actual task history into distinct subpages',async()=>{
    vi.mocked(window.shiliao!.libraries.snapshot).mockResolvedValue({mode:'ready',generation:'real',path:'D:/synthetic-test',name:'合成验收库',schema_version:9,target_schema:9,pending_migrations:[],counts:{documents:0},warnings:[]})
    vi.mocked(window.shiliao!.imports.history).mockResolvedValue({generation:'real',total:1,rows:[{id:7,kind:'ingest',status:'partial',engine:'text',created_at:'2026-10-06',done_items:2,skipped_items:0,failed_items:1}]})
    const wrapper = await createWrapper()
    await wrapper.findAll('.side-nav button')[1].trigger('click')
    await vi.dynamicImportSettled()
    await flushPromises()
    expect(wrapper.find('.import-workbench').exists()).toBe(true)
    expect(wrapper.find('.task-history-view').exists()).toBe(false)
    await wrapper.findAll('.management-tabs button')[1].trigger('click')
    await flushPromises()
    expect(wrapper.find('.import-workbench').exists()).toBe(false)
    expect(wrapper.get('.task-history-view').text()).toContain('#7')
    expect(wrapper.get('.task-history-view').text()).toContain('部分完成')
  })
  it('a new real-mode panel does not expose synthetic reading resources',async()=>{
    vi.mocked(window.shiliao!.libraries.snapshot).mockResolvedValue({mode:'ready',generation:'real',path:'D:/synthetic-test',name:'合成验收库',schema_version:9,target_schema:9,pending_migrations:[],counts:{documents:0},warnings:[]})
    vi.mocked(window.shiliao!.libraries.documents).mockResolvedValue({total:0,rows:[]});vi.mocked(window.shiliao!.imports.history).mockResolvedValue({generation:'real',total:0,rows:[]})
    const wrapper = await createWrapper()
    await wrapper.findAll('.side-nav button')[1].trigger('click')
    await vi.dynamicImportSettled()
    await flushPromises()
    usePanelStore().openNewTab()
    await flushPromises()
    await wrapper.get('button[aria-label="新建标签页"]').trigger('click')
    expect(wrapper.get('.newtab-panel').text()).toContain('打开文献');expect(wrapper.find('.newtab-book').exists()).toBe(false);expect(wrapper.text()).not.toContain('铁路资料汇编（演示')
  })
  it('boots accepted navigation with the preview closed and loads preferences', async () => {
    const wrapper = await createWrapper()
    expect(wrapper.text()).toContain('全目')
    expect(wrapper.text()).toContain('文献管理')
    expect(wrapper.text()).toContain('库管理')
    expect(wrapper.get('button[aria-label="显示工作区"]').text()).toBe('')
    expect(wrapper.find('.panel-dock').exists()).toBe(false)
    expect(window.shiliao?.workspace.load).toHaveBeenCalledOnce()
  })

  it('keeps inline field conditions separate until the search is submitted', async () => {
    const wrapper = await createWrapper()
    const initialCount = wrapper.get('.pagination').text()
    await wrapper.get('.add-condition').trigger('click')
    const field = wrapper.findAllComponents(Select).find(item => item.find('[aria-label="第 2 行字段"]').exists())!
    field.vm.$emit('update:modelValue', 'title')
    await flushPromises()
    await wrapper.get('input[aria-label="第 2 行题名关键词"]').setValue('铁路')
    expect(wrapper.get('.draft-inline').text()).toContain('尚未应用')
    expect(wrapper.get('.pagination').text()).toBe(initialCount)
    await wrapper.get('.search-builder').trigger('submit')
    expect(wrapper.text()).toContain('题名包含 铁路')
    expect(wrapper.get('.pagination').text()).not.toBe(initialCount)
  })

  it('rejects an invalid year without replacing the current results', async () => {
    const wrapper = await createWrapper()
    const initialCount = wrapper.get('.pagination').text()
    await wrapper.get('.filter-toggle').trigger('click')
    await wrapper.findAll('input[inputmode="numeric"]')[0].setValue('十九三零')
    await wrapper.get('.search-builder').trigger('submit')
    expect(wrapper.get('[role="alert"]').text()).toContain('出版年')
    expect(wrapper.get('.pagination').text()).toBe(initialCount)
  })

  it('keeps current row, checked rows, and preview as separate states', async () => {
    const wrapper = await createWrapper()
    const rows = wrapper.findAll('tbody tr')
    await rows[2].trigger('click')
    expect(rows[2].classes()).toContain('current')
    expect(wrapper.find('.batch-bar').exists()).toBe(false)
    await rows[2].get('[role="checkbox"]').trigger('click')
    expect(wrapper.text()).toContain('已选 1 部')
    await wrapper.get('.preview-toggle').trigger('click')
    expect(wrapper.find('.panel-dock').exists()).toBe(true)
    expect(wrapper.find('.document-panel').exists()).toBe(true)
    await wrapper.get('button[aria-label="收起工作区"]').trigger('click')
    await rows[3].trigger('click')
    expect(wrapper.find('.panel-dock').exists()).toBe(false)
    expect(wrapper.text()).toContain('已选 1 部')
  })

  it('resets the current-page checkbox visually and behaviorally after a new query', async () => {
    const wrapper = await createWrapper()
    let header = wrapper.get('[role="checkbox"][aria-label="选择当前页"]')
    await header.trigger('click')
    expect(header.attributes('aria-checked')).toBe('true')
    expect(wrapper.get('.batch-bar strong').text()).toBe('已选 50 部，本页 50 部')
    expect(wrapper.findAll('tbody [role="checkbox"][aria-checked="true"] [data-slot="checkbox-indicator"]')).toHaveLength(50)

    await wrapper.get('input[aria-label="全文检索式"]').setValue('铁路')
    await wrapper.get('.search-builder').trigger('submit')
    header = wrapper.get('[role="checkbox"][aria-label="选择当前页"]')
    expect(header.attributes('aria-checked')).toBe('false')
    expect(wrapper.find('.batch-bar').exists()).toBe(false)

    await header.trigger('click')
    expect(header.attributes('aria-checked')).toBe('true')
    expect(wrapper.get('.batch-bar strong').text()).toBe('已选 31 部，本页 31 部')
    expect(wrapper.findAll('tbody [role="checkbox"][aria-checked="true"] [data-slot="checkbox-indicator"]')).toHaveLength(31)
    await header.trigger('click')
    expect(header.attributes('aria-checked')).toBe('false')
    expect(wrapper.findAll('tbody [data-slot="checkbox-indicator"]')).toHaveLength(0)
    expect(wrapper.find('.batch-bar').exists()).toBe(false)
  })

  it('freezes a delete target snapshot and defaults to retaining disk files', async () => {
    const wrapper = await createWrapper()
    const rows = wrapper.findAll('tbody tr')
    await rows[0].get('[role="checkbox"]').trigger('click')
    await wrapper.findAll('.batch-bar button').find((button) => button.text().includes('删除'))!.trigger('click')
    await flushPromises()
    const dialog = document.querySelector('[role="dialog"]')!
    expect(dialog.querySelector('.dialog-summary')?.textContent).toContain('已固定 1 部文献')
    expect(dialog.querySelector('.keep-files [role="checkbox"]')?.getAttribute('aria-checked')).toBe('true')
  })

  it('starts only the synthetic Python-host task', async () => {
    const wrapper = await createWrapper()
    await wrapper.findAll('.side-nav button')[1].trigger('click')
    await vi.dynamicImportSettled()
    const start = wrapper.findAll('button').find((button) => button.text().includes('启动合成任务'))
    expect(start).toBeDefined()
    await start!.trigger('click')
    await flushPromises()
    expect(window.shiliao?.tasks.start).toHaveBeenCalledOnce()
    expect(wrapper.text()).toContain('运行中')
  })
})
