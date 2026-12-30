import { beforeEach, afterEach, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { DOMWrapper, mount, flushPromises } from '@vue/test-utils'
import type { ElectronApi, ModelService } from '../../electron/contracts'
import CatalogueActionDialog from './CatalogueActionDialog.vue'
import { defaultIngestion } from '../domain/ingestion'
import { useLibraryStore } from '../stores/library'
import { usePanelStore } from '../stores/panels'
import { useWorkbenchStore } from '../stores/workbench'
import { useDocumentManagementStore } from '../stores/documentManagement'
import { demoDocuments } from '../domain/catalogue'
import { DialogContent } from './ui/dialog'
import { Select } from './ui/select'
import * as nativeViews from '../nativeViews'

const mounted:ReturnType<typeof mount>[]=[]

const vector:ModelService={id:'vector',schema_version:3,name:'Alias',type:'embedding',provider:'自有平台',protocol:'openai-compatible',model:'vector-model',base_url:'https://example.invalid/v1',enabled:true,revision:'vector-revision',file_revision:'one',capabilities:{max_input_tokens:512,supported_dimensions:[3],default_dimension:3}}
beforeEach(()=>{
 setActivePinia(createPinia());useLibraryStore().value.generation='library-one'
 const config=defaultIngestion();Object.assign(config.embedding,{enabled:true,model_id:vector.id,dimension:3,max_input_tokens:256})
 window.shiliao={modelServices:{list:vi.fn(async()=>({services:[vector],errors:[]})),presets:vi.fn(async()=>[])},imports:{defaults:vi.fn(async()=>({generation:'library-one',config}))},catalogue:{process:vi.fn(async()=>({task_id:'embed',state:'running',sequence:1,completed:0,total:0,message:''}))}}as unknown as ElectronApi
})
afterEach(()=>{for(const wrapper of mounted.splice(0))wrapper.unmount();delete window.shiliao;vi.restoreAllMocks()})
it('starts catalogue embedding directly and automatically uses the model input capability',async()=>{
 useDocumentManagementStore().page='history'
 const wrapper=mount(CatalogueActionDialog,{props:{kind:'embed',ids:[7]},attachTo:document.body})
 mounted.push(wrapper)
 await flushPromises()
 const screen = new DOMWrapper(document.body)
 expect(screen.get('[role="dialog"]').text()).toContain('开始向量化')
 expect(screen.get('[aria-label="业务向量维度"]').element.closest('details')).toBeNull()
 expect(screen.get('[aria-label="文本切块预览"]').text()).toContain('切块 124 字符，重叠 15 字符')
 expect(screen.find('.remote-consent input').exists()).toBe(false)
 expect(screen.find('[aria-label="本次输入预算（tokens）"]').exists()).toBe(false)
 await screen.findAll('button').find(item=>item.text()==='开始向量化')!.trigger('click');await flushPromises()
 expect(window.shiliao!.catalogue.process).toHaveBeenCalledWith('library-one',[7],'embed',expect.objectContaining({remote_confirmed:true,service_revisions:{vector:'vector-revision'},ingestion:expect.objectContaining({parser:expect.objectContaining({enabled:false}),embedding:expect.objectContaining({enabled:true,model_id:'vector',dimension:3,max_input_tokens:null,text_chunking:{mode:'auto',size:124,overlap:15}})})}))
 expect(useDocumentManagementStore().page).toBe('import')
 expect(useWorkbenchStore().activeNav).toBe('documents')
})

function metadataApi(){
 const library=useLibraryStore(),store=useWorkbenchStore()
 library.value={...library.value,mode:'ready',generation:'library-one',path:'D:/synthetic/metadata'}
 store.enterContext(true,'library-one','D:/synthetic/metadata')
 const document={...demoDocuments[0],id:7,title:'旧题名',author:'旧责任者',publisher:'旧出版社',year:1920}
 store.registerRecords([document])
 const refresh=vi.spyOn(store,'refreshReal').mockResolvedValue(true)
 let saved:Record<string,string>={title:document.title,author:document.author,publisher:document.publisher,pub_year:'1920'}
 const metadata=vi.fn(async(_generation:string,_id:number,fields?:Record<string,string>)=>{
  if(fields){saved={...fields};return{updated:true}}
  return{...saved}
 })
 const records=vi.fn(async()=>({generation:'library-one',rows:[{...document,title:saved.title,author:saved.author,publisher:saved.publisher,year:Number(saved.pub_year)||null}]}))
 window.shiliao!.catalogue.metadata=metadata
 window.shiliao!.catalogue.records=records
 const suppression=vi.spyOn(nativeViews,'suppressNativeViews')
 return{metadata,records,document,refresh,suppression}
}
async function editor(){
 const wrapper=mount(CatalogueActionDialog,{props:{kind:'metadata',ids:[7]},attachTo:document.body});mounted.push(wrapper)
 await flushPromises();return wrapper
}
const input=(label='题名')=>new DOMWrapper(document.querySelector<HTMLInputElement>(`input[aria-label="元数据${label}"]`)!)
const control=(text:string)=>new DOMWrapper([...document.querySelectorAll('button')].find(button=>button.textContent?.trim()===text)!)
async function closeEditor(){await new DOMWrapper(document.querySelector('[aria-label="关闭弹窗"]')!).trigger('click');await flushPromises()}
function deferred<T>(){let resolve!:(value:T)=>void;const promise=new Promise<T>(done=>{resolve=done});return{promise,resolve}}

it('keeps the OCR trial local and does not reselect accepted or skipped document IDs after a rejection', async () => {
  const config = defaultIngestion()
  config.parser.model_id = 'scan'
  const service: ModelService = { ...vector, id: 'scan', type: 'ocr', model: 'synthetic-ocr', capabilities: {} }
  const api = window.shiliao!
  api.modelServices!.list = async () => ({ services: [service], errors: [] })
  api.imports.defaults = async () => ({ generation: 'library-one', config })
  api.tasks = { onChanged: () => () => {} } as unknown as ElectronApi['tasks']
  const preview = vi.fn().mockResolvedValue({
    task_id: 'trial', state: 'done', library_generation: 'library-one', kind: 'ocr-preview', completed: 3,
    result: { ocr_preview: { generation: 'library-one', token: 'single-use', eligible_documents: 1,
      target_pages: 8, planned: 8, local: 0, cached: 0, skipped_documents: 1, protected: 2, fragments: 2,
      excluded_documents: 1, excluded: [{ id: 8, reason: '无法读取' }], seconds: null } },
  })
  api.catalogue.previewOcr = preview
  const submit = vi.fn().mockResolvedValueOnce({ accepted_count: 1, accepted_ids: ['7'], skipped_ids: ['9'],
    rejected_count: 1, rejected: [{ id: '8', reason: '无法读取' }] })
    .mockResolvedValueOnce({ accepted_count: 0, accepted_ids: [], skipped_count: 1, skipped_ids: ['8'], rejected_count: 0 })
    .mockResolvedValueOnce({ accepted_count: 1, accepted_ids: ['8'], rejected_count: 0 })
  api.catalogue.submitProcess = submit
  const wrapper = mount(CatalogueActionDialog, { props: { kind: 'ocr', ids: [7, 8, 9] }, attachTo: document.body })
  mounted.push(wrapper)
  await flushPromises()
  await control('试算 OCR 用量').trigger('click')
  await flushPromises()
  expect(preview.mock.calls[0]![2]).not.toHaveProperty('remote_confirmed')
  expect(submit).not.toHaveBeenCalled()
  for (let i = 0; i < 3; i++) {
    await control('创建 1 个文献任务').trigger('click')
    await flushPromises()
  }
  expect(submit.mock.calls.map(args => args[1])).toEqual([[7, 8, 9], [8], [8]])
  expect(submit.mock.calls[0]![3]).toMatchObject({ remote_confirmed: true, ocr_preview_id: 'single-use' })
  expect(submit.mock.calls[1]![3]).not.toHaveProperty('ocr_preview_id')
})

it('previews the selected index, keeps its input budget, and submits only the checked pages', async () => {
  const config = defaultIngestion()
  window.shiliao!.imports.defaults = vi.fn(async () => ({
    generation: 'library-one', config, index_space_id: 'current',
    index_config: { model_id: vector.id, dimension: 3, max_input_tokens: 256,
      text_chunking: { mode: 'auto' as const, size: 60, overlap: 7 } },
  }))
  const preview = vi.fn(async (_generation: string, ids: number[]) => ({
    generation: 'library-one', epoch: 'snap', model: 'current', dim: 3, switches_index: false,
    excluded_documents: 0, source_files: ids.length, eligible_pages: ids.length * 2,
    unavailable_pages: 0, skipped_empty: 0, total_chunks: ids.length * 2,
    reused_chunks: ids.length, pending_chunks: ids.length, pending_characters: 50 * ids.length,
    estimated_batches: ids.length, batch_size: 10,
  }))
  const ids = Array.from({ length: 70 }, (_, i) => i + 1)
  const submit = vi.fn().mockResolvedValue({ accepted_count: 70, accepted_ids: ids.map(String), rejected_count: 0 })
  window.shiliao!.catalogue.previewEmbedding = preview
  window.shiliao!.catalogue.submitProcess = submit
  const wrapper = mount(CatalogueActionDialog, { props: { kind: 'embed', ids }, attachTo: document.body })
  mounted.push(wrapper)
  await flushPromises()
  const screen = new DOMWrapper(document.body)
  expect(screen.get('[aria-label="文本切块预览"]').text()).toContain('切块 60 字符，重叠 7 字符')
  const range = screen.get('input[aria-label="向量化原件页码范围"]')
  await range.setValue('2-1')
  expect(control('试算向量用量').attributes()).toHaveProperty('disabled')
  await range.setValue('1,3')
  await control('试算向量用量').trigger('click')
  await flushPromises()
  expect(preview.mock.calls.flatMap(args => args[1])).toEqual(ids)
  expect(preview).toHaveBeenCalledTimes(2)
  expect(preview).toHaveBeenCalledWith('library-one', ids.slice(0, 64),
    expect.objectContaining({ embedding_page_range: '1,3', service_revisions: { vector: vector.revision } }))
  expect(screen.text()).toContain('待生成 70 块')
  expect(submit).not.toHaveBeenCalled()
  await range.setValue('2')
  expect(screen.text()).not.toContain('待生成 70 块')
  await control('创建 70 个文献任务').trigger('click')
  await flushPromises()
  expect(submit.mock.calls[0]?.[3]).toMatchObject({
    embedding_page_range: '2', remote_confirmed: true,
    ingestion: { parser: { enabled: false }, embedding: { enabled: true, model_id: vector.id, max_input_tokens: 256 } },
  })
  expect(config.embedding.enabled).toBe(false)
})

it('closes unchanged metadata immediately and releases its own native-view suppression',async()=>{
 const api=metadataApi(),wrapper=await editor()
 await closeEditor()
 expect(wrapper.emitted('close')).toHaveLength(1)
 expect(document.querySelector('[role="alertdialog"]')).toBeNull()
 const reason=api.suppression.mock.calls.find(([open,reason])=>open&&reason?.startsWith('catalogue-action-'))![1]
 wrapper.unmount();expect(api.suppression).toHaveBeenCalledWith(false,reason)
 expect(api.metadata).toHaveBeenCalledTimes(1)
})

it('requires a separate one-shot AI grant on a fixed scope and keeps the segmentation estimate local', async () => {
  const service: ModelService = { ...vector, id: 'segment', type: 'llm', revision: 'llm-rev', model: 'segment-model' }
  const api = window.shiliao!
  const preview = vi.fn().mockResolvedValue({
    generation: 'library-one', epoch: 'revision', model: 'vector', dim: 3, eligible_pages: 1,
    reused_chunks: 0, pending_chunks: 2, pending_characters: 22, estimated_batches: 1,
    segmentation_pages: 1, segmentation_characters: 22, requires_selection: true,
  })
  const submit = vi.fn().mockResolvedValue({ accepted_count: 1, accepted_ids: ['7'], rejected_count: 0 })
  api.catalogue.previewEmbedding = preview
  api.catalogue.submitProcess = submit
  api.modelServices!.list = async () => ({ services: [vector, service], errors: [] })
  const wrapper = mount(CatalogueActionDialog, { props: { kind: 'embed', ids: [7] }, attachTo: document.body })
  mounted.push(wrapper)
  await flushPromises()
  const screen = new DOMWrapper(document.body)
  const choose = async (name: string, value: string) => {
    const select = wrapper.findAllComponents(Select).find(item => item.find('[aria-label="' + name + '"]').exists())!
    select.vm.$emit('update:modelValue', value)
    await flushPromises()
  }
  await choose('文本切块', 'structured')
  expect(screen.get('[aria-label="文本切块大小"]').element).toHaveProperty('value', '240')
  await choose('辅助切分服务', service.id)
  const consent = screen.get('[aria-label="授权本次 AI 辅助切分"]')
  expect(control('创建 1 个文献任务').attributes()).toHaveProperty('disabled')
  await consent.trigger('click')
  await screen.get('[aria-label="向量化原件页码范围"]').setValue('2')
  expect(consent.attributes('aria-checked')).toBe('false')
  await control('试算向量用量').trigger('click')
  await flushPromises()
  expect(preview.mock.calls[0][2]).toMatchObject({ embedding_page_range: '2', segment_model_id: service.id })
  expect(preview.mock.calls[0][2]).not.toHaveProperty('allow_segmentation')
  expect(screen.text()).toContain('预计辅助切分 1 页，22 字符')
  expect(screen.text()).toContain('新细分空间需手动切换')
  expect(submit).not.toHaveBeenCalled()
  await consent.trigger('click')
  await control('创建 1 个文献任务').trigger('click')
  await flushPromises()
  expect(submit.mock.calls[0][3]).toMatchObject({
    allow_segmentation: true, segment_model_id: service.id, embedding_page_range: '2', remote_confirmed: true,
    service_revisions: { vector: vector.revision, segment: service.revision },
    ingestion: { embedding: { text_chunking: { mode: 'structured', size: 240, overlap: 30 } } },
  })
})

it.each(['button','outside','escape'])('protects dirty metadata on %s close, continues editing and explicitly discards',async route=>{
 const api=metadataApi(),wrapper=await editor();await input().setValue('未保存题名')
 if(route==='button')await closeEditor()
 else wrapper.getComponent(DialogContent).vm.$emit(route==='outside'?'pointerDownOutside':'escapeKeyDown',new Event(route,{cancelable:true}))
 await flushPromises()
 expect(document.querySelector('[role="alertdialog"]')?.textContent).toContain('保存元数据修改？')
 expect(wrapper.emitted('close')).toBeUndefined()
 await control('继续编辑').trigger('click');await flushPromises()
 expect(input().element.value).toBe('未保存题名')
 expect(wrapper.emitted('close')).toBeUndefined()
 await closeEditor();await control('放弃修改').trigger('click');await flushPromises()
 expect(wrapper.emitted('close')).toHaveLength(1)
 expect(api.metadata).toHaveBeenCalledTimes(1)
})

it('treats editing back to the original value as unchanged',async()=>{
 metadataApi();const wrapper=await editor();await input().setValue('临时题名');await input().setValue('旧题名')
 await closeEditor();expect(wrapper.emitted('close')).toHaveLength(1)
})

it('retains every draft field when save from the close prompt fails',async()=>{
 const api=metadataApi(),wrapper=await editor()
 api.metadata.mockImplementation(async(_generation,_id,fields)=>{if(fields)throw new Error('合成保存失败');return{title:'旧题名'}})
 await input().setValue('保留题名');await input('责任者').setValue('保留责任者');await closeEditor()
 await control('保存并关闭').trigger('click');await flushPromises()
 expect(wrapper.emitted('close')).toBeUndefined()
 expect(document.querySelector('[role="alertdialog"]')?.textContent).toContain('合成保存失败')
 await control('继续编辑').trigger('click');await flushPromises()
 expect(input().element.value).toBe('保留题名');expect(input('责任者').element.value).toBe('保留责任者')
 expect(api.records).not.toHaveBeenCalled()
})

it('blocks repeated saves and all close paths while the metadata request is pending',async()=>{
 const api=metadataApi(),wrapper=await editor(),pending=deferred<{updated:boolean}>()
 api.metadata.mockImplementation(async(_generation,_id,fields)=>fields?pending.promise:{title:'旧题名'})
 await input().setValue('新题名')
 const save=control('保存元数据');save.element.click();save.element.click();await flushPromises()
 expect(api.metadata).toHaveBeenCalledTimes(2)
 expect(input().attributes()).toHaveProperty('disabled')
 await closeEditor();wrapper.getComponent(DialogContent).vm.$emit('escapeKeyDown',new Event('keydown',{cancelable:true}));await flushPromises()
 expect(wrapper.emitted('close')).toBeUndefined();expect(document.querySelector('[role="alertdialog"]')).toBeNull()
 pending.resolve({updated:true});await flushPromises();expect(wrapper.emitted('close')).toHaveLength(1)
})

it('publishes canonical metadata to every matching tab and keeps reader state snapshots unchanged',async()=>{
 const api=metadataApi(),panels=usePanelStore(),store=useWorkbenchStore()
 const first=panels.openDocument(7,4)!,second=panels.openDocument(7,2)!
 const foreign=panels.openDocument(7,1)!,otherGeneration=panels.openDocument(7,1)!
 const tabs=panels.allTabs,one=tabs.find(tab=>tab.id===first)!,two=tabs.find(tab=>tab.id===second)!
 const wrongPath=tabs.find(tab=>tab.id===foreign)!,wrongGeneration=tabs.find(tab=>tab.id===otherGeneration)!
 wrongPath.state.libraryPath='D:/synthetic/other';wrongGeneration.state.libraryGeneration='other-generation'
 Object.assign(one.state,{scrollTop:222,scrollLeft:17,searchContext:{version:1,query:{keyword:'铁路'},pages:[1,4]},hitNavigator:{open:true,collapsed:false}})
 const previous=JSON.parse(JSON.stringify(one.state));const oldDocument=one.state.document
 // A title change may remove this document from the current query entirely.
 api.refresh.mockImplementation(async()=>{store.registerRecords([{...api.document,title:'旧查询缓存'}]);return true})
 const wrapper=await editor();await wrapper.setProps({ids:[99]})
 await input().setValue('保存后的规范题名');await input('出版年').setValue('1930');await closeEditor()
 await control('保存并关闭').trigger('click');await flushPromises()
 expect(api.metadata).toHaveBeenLastCalledWith('library-one',7,expect.objectContaining({title:'保存后的规范题名',pub_year:'1930'}))
 expect(api.records).toHaveBeenCalledWith('library-one',[7])
 for(const tab of [one,two]){
  expect(tab.title).toBe('保存后的规范题名');expect(tab.state.document).toMatchObject({title:'保存后的规范题名',year:1930})
  expect(tab.state.metadataRevision).toBe(1)
 }
 expect(one.state.document).not.toBe(oldDocument)
 for(const key of ['page','scrollTop','scrollLeft','searchContext','hitNavigator'])expect(one.state[key]).toEqual(previous[key])
 expect(wrongPath.title).toBe('旧题名');expect(wrongGeneration.title).toBe('旧题名')
 expect(store.documentById(7)?.title).toBe('保存后的规范题名');expect(wrapper.emitted('close')).toHaveLength(1)
})

it('reports a failed catalogue refresh without losing input or blocking canonical reader metadata',async()=>{
 const api=metadataApi(),panels=usePanelStore(),tabId=panels.openDocument(7,3)!
 api.refresh.mockResolvedValue(false)
 const wrapper=await editor();await input().setValue('已保存但列表待刷新');await closeEditor()
 await control('保存并关闭').trigger('click');await flushPromises()
 expect(wrapper.emitted('close')).toBeUndefined();expect(input().element.value).toBe('已保存但列表待刷新')
 expect(document.querySelector('[role="alert"]')?.textContent).toContain('元数据已保存，但显示刷新未完成')
 expect(document.querySelector('[role="alert"]')?.textContent).toContain('全目列表刷新失败')
 expect(panels.allTabs.find(tab=>tab.id===tabId)?.state.document).toMatchObject({title:'已保存但列表待刷新'})
 api.refresh.mockResolvedValue(true)
 await control('重试刷新').trigger('click');await flushPromises()
 expect(api.metadata).toHaveBeenCalledTimes(2) // One read and one write; retry only refreshes.
 expect(wrapper.emitted('close')).toHaveLength(1)
})

it.each(['generation','unmount'])('ignores a late metadata response after %s',async route=>{
 const api=metadataApi(),panels=usePanelStore();const tabId=panels.openDocument(7,3)!
 const wrapper=await editor(),pending=deferred<{updated:boolean}>()
 api.metadata.mockImplementation(async(_generation,_id,fields)=>fields?pending.promise:{title:'旧题名'})
 await input().setValue('过期题名');await control('保存元数据').trigger('click')
 if(route==='generation')useLibraryStore().value={...useLibraryStore().value,generation:'other',path:'D:/synthetic/other'}
 else wrapper.unmount()
 pending.resolve({updated:true});await flushPromises()
 expect(api.records).not.toHaveBeenCalled();expect(api.refresh).not.toHaveBeenCalled()
 expect(panels.allTabs.find(tab=>tab.id===tabId)?.title).toBe('旧题名');expect(wrapper.emitted('close')).toBeUndefined()
})
