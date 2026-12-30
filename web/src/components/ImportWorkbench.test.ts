import {createPinia,setActivePinia} from 'pinia'
import {flushPromises,mount} from '@vue/test-utils'
import {afterEach,beforeEach,describe,expect,it,vi} from 'vitest'
import { Select } from './ui/select'
import ImportWorkbench from './ImportWorkbench.vue'
import{useLibraryStore}from'../stores/library'
import{useImportSessionStore}from'../stores/importSession'
import type{ElectronApi,ImportPlan,TaskSnapshot,ModelService,ImportEstimate,PathGrant}from'../../electron/contracts'
import{defaultIngestion}from'../domain/ingestion'
import{useModelStore}from'../stores/models'
import{useWorkbenchStore}from'../stores/workbench'
const parserService:ModelService={schema_version:3,id:'ocr-service',name:'解析服务',type:'ocr',provider:'mineru',protocol:'mineru-api',model:'vlm',base_url:'https://ocr.invalid/api/v4',enabled:true,revision:'ocr-revision',file_revision:'ocr-file',capabilities:{supports_ocr_mode:true,supported_ocr_modes:['auto','force'],supports_language:true,languages:['ch','en'],supports_table:true,supports_formula:true,recommended_pages_per_request:20,max_pages_per_request:200}}
const vectorService:ModelService={schema_version:3,id:'vector-service',name:'向量服务',type:'embedding',provider:'qwen',protocol:'dashscope',model:'text-embedding-v4',base_url:'https://vectors.invalid/api/v1',enabled:true,revision:'vector-revision',file_revision:'vector-file',capabilities:{supported_dimensions:[1024,512],default_dimension:1024,max_input_tokens:8192}}
const idle:TaskSnapshot={task_id:null,state:'idle',sequence:0,total:0,completed:0,message:'待命',session_id:'epoch'}
const preview:ImportPlan={id:'plan',generation:'g',files:2,duplicate:0,unsupported:0,new_bytes:20,total_units:2,offset:0,units:[{id:'u1',title:'原题',existing_title:false,files:1,pages:2,bytes:20,duplicate:0,unsupported:0,needs_ocr:true,formats:['.pdf'],errors:[]},{id:'u2',title:'坏项',existing_title:false,files:1,pages:0,bytes:0,duplicate:0,unsupported:1,needs_ocr:false,formats:['.xyz'],errors:[]}]}
const task:TaskSnapshot={...idle,task_id:'p',state:'done',kind:'preflight',library_generation:'g',sequence:2,result:{plan:preview}}
let wrapper:ReturnType<typeof mount>|undefined
beforeEach(()=>{vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });setActivePinia(createPinia());useLibraryStore().value={mode:'ready',generation:'g',path:'X:/synthetic',name:'演示真实库',schema_version:9,target_schema:9,pending_migrations:[],counts:{},warnings:[]};window.shiliao={imports:{history:vi.fn(async()=>({generation:'g',total:0,rows:[]})),plan:vi.fn(async()=>({...preview,offset:50,units:[{...preview.units[0],id:'u3',title:'下一页'}]})),start:vi.fn(async()=>({...idle,state:'running',task_id:'import',sequence:3,kind:'ingest',library_generation:'g'})),resume:vi.fn(),choose:vi.fn(async()=>[{id:'grant',name:'new.txt',displayPath:'X:/new.txt',kind:'file'}]),preflight:vi.fn()},tasks:{cancel:vi.fn(async()=>({...idle,state:'cancelled'}))}}as unknown as ElectronApi;vi.spyOn(window,'confirm').mockReturnValue(true)})
afterEach(()=>{wrapper?.unmount();wrapper=undefined;delete window.shiliao;vi.unstubAllGlobals();vi.restoreAllMocks()})
beforeEach(()=>{
 vi.useFakeTimers()
 window.shiliao!.imports.drop=vi.fn(async():Promise<PathGrant[]>=>[{id:'drop-grant',name:'拖入.txt',displayPath:'X:/拖入.txt',kind:'file'}])
 window.shiliao!.imports.estimate=vi.fn(async(id:string,generation:string,assignments:Array<{id:string;title:string}>,engine):Promise<ImportEstimate>=>({generation,plan_id:id,engine,files:assignments.length,documents:new Set(assignments.map(item=>item.title)).size,pages:assignments.length*2,rows:assignments.map(item=>({id:item.id,pages:2,min_seconds:1,max_seconds:5})),min_seconds:1,max_seconds:5,calibrated:false,warnings:['未校准'],blocked:null}))
 const config=defaultIngestion();config.parser.model_id=parserService.id
 window.shiliao!.imports.defaults=vi.fn(async()=>({generation:'g',config:structuredClone(config)}))
 window.shiliao!.modelServices={list:vi.fn(async()=>({services:[structuredClone(parserService),structuredClone(vectorService)],errors:[]})),presets:vi.fn(async()=>[])}as unknown as NonNullable<ElectronApi['modelServices']>
})
afterEach(()=>vi.useRealTimers())
async function settleEstimate(){await vi.advanceTimersByTimeAsync(200);await flushPromises()}
const button=(name:string)=>wrapper!.findAll('button').find(item=>item.text().includes(name))!
beforeEach(()=>{window.shiliao!.nativeViews={reportBounds:vi.fn(async()=>({accepted:0}))}})
function picker(label: string) {
  return wrapper!.findAllComponents(Select).find(item => item.find('[aria-label="' + label + '"]').exists())!
}
async function choose(label: string, value: string) {
  picker(label).vm.$emit('update:modelValue', value)
  await flushPromises()
}
async function setRole(label: string, enabled: boolean) {
  const toggle = wrapper!.get('[aria-label="' + label + '"]')
  if (toggle.attributes('aria-checked') !== String(enabled)) await toggle.trigger('click')
  expect(toggle.attributes('aria-checked')).toBe(String(enabled))
}
describe('real import workbench',()=>{
 it('imports plain text with the default OCR toggle and no model or cloud authorization',async()=>{
  vi.mocked(window.shiliao!.imports.defaults!).mockResolvedValueOnce({generation:'g',config:defaultIngestion()})
  vi.mocked(window.shiliao!.modelServices!.list).mockResolvedValueOnce({services:[],errors:[]})
  const textPlan={...preview,units:[{...preview.units[0]!,needs_ocr:false,formats:['.txt']}]}
  wrapper=mount(ImportWorkbench,{props:{task:{...task,result:{plan:textPlan}},connected:true}});await settleEstimate()
  expect(wrapper.get('[aria-label="是否进行OCR"]').attributes('aria-checked')).toBe('true')
  expect(wrapper.find('[aria-label="授权本次云端处理"]').exists()).toBe(false)
  expect(wrapper.text()).not.toContain('请选择有效且已启用的 OCR')
  expect(button('确认导入').attributes()).not.toHaveProperty('disabled')
  await button('确认导入').trigger('click');await flushPromises()
  expect(window.shiliao!.imports.start).toHaveBeenCalledWith('plan','g',[{id:'u1',title:'原题'}],'profile',expect.objectContaining({service_revisions:{},remote_confirmed:true,ingestion:expect.objectContaining({parser:expect.objectContaining({enabled:true,model_id:null})})}))
 })
 it('allows source preflight before configuring a model and still blocks a PDF without OCR service',async()=>{
  vi.mocked(window.shiliao!.imports.defaults!).mockResolvedValueOnce({generation:'g',config:defaultIngestion()})
  vi.mocked(window.shiliao!.modelServices!.list).mockResolvedValueOnce({services:[],errors:[]})
  wrapper=mount(ImportWorkbench,{props:{task:idle,connected:true}});await flushPromises();await button('选择文件').trigger('click');await flushPromises()
  expect(button('开始预检').attributes()).not.toHaveProperty('disabled')
  expect(wrapper.text()).not.toContain('请选择有效且已启用的 OCR')
  vi.mocked(window.shiliao!.imports.preflight).mockResolvedValue(task);window.shiliao!.tasks.snapshot=vi.fn(async()=>task)
  await button('开始预检').trigger('click');await settleEstimate()
  expect(window.shiliao!.imports.preflight).toHaveBeenCalledWith(['grant'],'g')
  expect(wrapper.text()).toContain('请选择有效且已启用的 OCR')
  expect(button('确认导入').attributes()).toHaveProperty('disabled')
 })
 it('uses authoritative selected-source OCR needs and describes only embeddings for direct text',async()=>{
  const originalEstimate=window.shiliao!.imports.estimate
  window.shiliao!.imports.estimate=vi.fn(async(...args:Parameters<typeof originalEstimate>)=>{
   const value=await originalEstimate(...args);return {...value,rows:value.rows.map(row=>({...row,needs_ocr:false}))}
  })
  wrapper=mount(ImportWorkbench,{props:{task,connected:true}});await flushPromises()
  await setRole('是否向量化', true);await choose('向量模型', vectorService.id)
  await settleEstimate()
  expect(wrapper.get('.remote-processing-note').text()).toContain('正文文本块')
  expect(wrapper.get('.remote-processing-note').text()).not.toContain(parserService.base_url)
  expect(wrapper.text()).not.toContain('原文件上传可能包含其他页')
  await button('确认导入').trigger('click');await flushPromises()
  expect(vi.mocked(window.shiliao!.imports.start).mock.calls[0]![4]?.service_revisions).toEqual({'vector-service':'vector-revision'})
 })
 it('keeps pending-library OCR validation separate from a new plain-text batch',async()=>{
  useLibraryStore().value.counts.pending_ocr_pages=3
  vi.mocked(window.shiliao!.imports.defaults!).mockResolvedValueOnce({generation:'g',config:defaultIngestion()})
  const textPlan={...preview,units:[{...preview.units[0]!,needs_ocr:false,formats:['.txt']}]}
  wrapper=mount(ImportWorkbench,{props:{task:{...task,result:{plan:textPlan}},connected:true}});await settleEstimate()
  expect(button('确认导入').attributes()).not.toHaveProperty('disabled')
  expect(wrapper.text()).not.toContain('按当前业务设置处理未完成页')
 })
 it('uses only eligible checked units and frozen edited titles',async()=>{wrapper=mount(ImportWorkbench,{props:{task,connected:true}});await flushPromises();expect(wrapper.text()).toContain('已选 1 部');expect(wrapper.get('[role="checkbox"][aria-label="导入 坏项"]').attributes()).toHaveProperty('disabled');await wrapper.get('input[aria-label="入库题名 原题"]').setValue('用户归并题名');await settleEstimate();await button('确认导入').trigger('click');await flushPromises();expect(window.shiliao!.imports.start).toHaveBeenCalledWith('plan','g',[{id:'u1',title:'用户归并题名'}],'profile',expect.objectContaining({ingestion:expect.any(Object),service_revisions:{'ocr-service':'ocr-revision'},remote_confirmed:true}));expect(wrapper.emitted('snapshot')).toHaveLength(1)})
 it('preserves checks across plan pages and does not silently select the next page',async()=>{wrapper=mount(ImportWorkbench,{props:{task:{...task,result:{plan:{...preview,total_units:51}}},connected:true}});await flushPromises();await wrapper.get('input[aria-label="入库题名 原题"]').setValue('更名');await button('下一页').trigger('click');await flushPromises();expect(wrapper.text()).toContain('已选 1 部');await wrapper.get('thead [role="checkbox"]').trigger('click');await settleEstimate();await button('确认导入').trigger('click');await flushPromises();expect(window.shiliao!.imports.start).toHaveBeenCalledWith('plan','g',[{id:'u1',title:'更名'},{id:'u3',title:'下一页'}],'profile',expect.objectContaining({ingestion:expect.any(Object),service_revisions:{'ocr-service':'ocr-revision'},remote_confirmed:true}))})
 it('combines source and plan into one preparation card without presenting preflight as an import task',async()=>{wrapper=mount(ImportWorkbench,{props:{task,connected:true}});await settleEstimate();expect(wrapper.findAll('.import-layout>[data-slot="card"]')).toHaveLength(2);expect(wrapper.get('.import-prepare h2').text()).toBe('导入清单');expect(wrapper.find('.import-prepare .import-plan table').exists()).toBe(true);expect(wrapper.find('.import-left').exists()).toBe(false);expect(wrapper.find('.real-task').exists()).toBe(false);expect(wrapper.find('.import-upload-zone').exists()).toBe(false);expect(wrapper.text()).toContain('1 秒–5 秒');expect(wrapper.text()).toContain('未校准')})
 it('accepts external files through the narrow drop API and invalidates the plan',async()=>{wrapper=mount(ImportWorkbench,{props:{task,connected:true}});const file=new File(['合成正文'],'拖入.txt');await wrapper.get('.import-flow').trigger('drop',{dataTransfer:{files:[file],types:['Files']}});await flushPromises();expect(window.shiliao!.imports.drop).toHaveBeenCalledWith([file]);expect(wrapper.get('.source-list').text()).toContain('拖入.txt');expect(wrapper.find('.import-plan table').exists()).toBe(false);expect(window.shiliao!.imports.start).not.toHaveBeenCalled()})
 it('blocks import on an unconfigured OCR estimate rather than pretending a duration',async()=>{vi.mocked(window.shiliao!.imports.estimate).mockResolvedValue({generation:'g',plan_id:'plan',engine:'text',files:1,documents:1,pages:1,rows:[],min_seconds:null,max_seconds:null,calibrated:false,warnings:[],blocked:'视觉模型待配置'});wrapper=mount(ImportWorkbench,{props:{task,connected:true}});await settleEstimate();expect(wrapper.text()).toContain('视觉模型待配置');expect(button('确认导入').attributes()).toHaveProperty('disabled')})
 it('source changes invalidate a completed plan and polling cannot resurrect it',async()=>{wrapper=mount(ImportWorkbench,{props:{task,connected:true}});await flushPromises();await button('选择文件').trigger('click');await flushPromises();expect(wrapper.find('.import-plan table').exists()).toBe(false);await wrapper.setProps({task:{...task,sequence:task.sequence+1}});expect(wrapper.find('.import-plan table').exists()).toBe(false)})
 it('allows preparing another batch while progress remains compact and failure counts visible',async()=>{useLibraryStore().active=true;wrapper=mount(ImportWorkbench,{props:{task:{...task,kind:'ingest',state:'partial',job_id:2,failed_pages:3,result:{files_in:2,failed:0}},connected:true}});await flushPromises();expect(wrapper.text()).toContain('部分完成');expect(wrapper.text()).toContain('失败 3 页');expect(button('选择文件').attributes()).not.toHaveProperty('disabled');expect(wrapper.find('pre').exists()).toBe(false)})
 it('does not apply a preflight from a different library generation',async()=>{wrapper=mount(ImportWorkbench,{props:{task:{...task,library_generation:'old'},connected:true}});await flushPromises();expect(wrapper.find('.import-plan table').exists()).toBe(false)})
 it('has only the page header checkbox and red icon source removal',async()=>{wrapper=mount(ImportWorkbench,{props:{task,connected:true}});await settleEstimate();expect(wrapper.text()).not.toContain('选择全部可用项');const header=wrapper.get('thead [role="checkbox"]');expect(header.attributes('aria-checked')).toBe('true');await header.trigger('click');expect(wrapper.text()).toContain('已选 0 部');await button('选择文件').trigger('click');await flushPromises();expect(wrapper.get('button[aria-label="移除 new.txt"]').classes()).toContain('remove-source');expect(wrapper.get('button[aria-label="移除 new.txt"]').text()).toBe('')})
 it('navigation preserves edited titles and checks without re-applying an old completed preflight',async()=>{wrapper=mount(ImportWorkbench,{props:{task,connected:true}});await flushPromises();await wrapper.get('input[aria-label="入库题名 原题"]').setValue('保留的草稿');wrapper.unmount();wrapper=mount(ImportWorkbench,{props:{task:{...task},connected:true}});await flushPromises();expect((wrapper.get('input[aria-label="入库题名 原题"]').element as HTMLInputElement).value).toBe('保留的草稿');expect(wrapper.text()).toContain('已选 1 部')})
 it('uses the source list before preflight and collapses it beside the resulting plan',async()=>{
  wrapper=mount(ImportWorkbench,{props:{task:idle,connected:true}});await button('选择文件').trigger('click');await flushPromises()
  expect(wrapper.get('.source-name').text()).toBe('new.txt');expect(wrapper.get('.source-path').text()).toBe('X:/');expect(wrapper.get('.source-path').attributes('title')).toBe('X:/new.txt')
  expect(wrapper.find('.import-sources-toggle').exists()).toBe(false);expect(wrapper.find('.import-plan').exists()).toBe(false)
  vi.mocked(window.shiliao!.imports.preflight).mockResolvedValue(task);window.shiliao!.tasks.snapshot=vi.fn(async()=>task)
  await button('开始预检').trigger('click');await settleEstimate()
  expect(window.shiliao!.imports.preflight).toHaveBeenCalledWith(['grant'],'g');expect(wrapper.get('.import-sources-toggle button').attributes('aria-expanded')).toBe('false');expect(wrapper.get('.import-sources-toggle button').text()).toContain('管理来源（1）');expect(wrapper.find('.import-plan table').exists()).toBe(true)
  await wrapper.get('input[aria-label="入库题名 原题"]').setValue('来源展开不改变题名')
  await wrapper.get('.import-sources-toggle button').trigger('click');await flushPromises()
  expect((wrapper.get('input[aria-label="入库题名 原题"]').element as HTMLInputElement).value).toBe('来源展开不改变题名')
  await wrapper.get('button[aria-label="移除 new.txt"]').trigger('click');await flushPromises()
  expect(wrapper.find('.import-plan').exists()).toBe(false);expect(wrapper.find('.source-list').exists()).toBe(false);expect(button('确认导入').attributes()).toHaveProperty('disabled')
 })
 it('retains full names and paths for long sources and invalidates the plan on clearing them',async()=>{
  const session=useImportSessionStore();session.forLibrary('g');const name=`${'无空格超长文献名称'.repeat(20)}.pdf`;const displayPath=`D:\\Download\\${name}`
  session.sources=[{id:'long',name,displayPath,kind:'file'}];wrapper=mount(ImportWorkbench,{props:{task,connected:true}});await flushPromises()
  await wrapper.get('.import-sources-toggle button').trigger('click');await flushPromises()
  expect(wrapper.get('.source-name').text()).toBe(name);expect(wrapper.get('.source-name').attributes('title')).toBe(name);expect(wrapper.get('.source-path').attributes('title')).toBe(displayPath)
  await wrapper.get('button[aria-label="移除全部来源"]').trigger('click');await flushPromises();await wrapper.setProps({task:{...task,sequence:3}})
  expect(wrapper.find('.import-plan').exists()).toBe(false);expect(session.sources).toEqual([]);expect(session.selected).toEqual({})
 })
 it('shows an empty preflight result without a phantom pagination range',async()=>{
  wrapper=mount(ImportWorkbench,{props:{task:{...task,result:{plan:{...preview,files:0,total_units:0,units:[]}}},connected:true}});await settleEstimate()
  expect(wrapper.text()).toContain('没有可导入的文献');expect(wrapper.find('.import-plan .pagination').exists()).toBe(false);expect(button('确认导入').attributes()).toHaveProperty('disabled')
 })
 it('keeps connection editing in settings and sends two independent service references with business parameters',async()=>{
  wrapper=mount(ImportWorkbench,{props:{task,connected:true}});await flushPromises()
  expect(wrapper.findAll('.import-sidebar>[data-slot="card"]')).toHaveLength(2)
  expect(wrapper.find('input[aria-label="服务API Key"]').exists()).toBe(false)
  expect(wrapper.find('input[aria-label="visionBase URL"]').exists()).toBe(false)
  await setRole('是否向量化', true)
  await choose('向量模型', vectorService.id)
  await choose('处理范围', 'custom');await wrapper.get('input[aria-label="原文件页码"]').setValue('2,4-6')
  await button('高级 OCR 设置').trigger('click')
  await flushPromises()
  await choose('调用分片', 'custom');await wrapper.get('input[aria-label="每片页数"]').setValue('20')
  await choose('文本切块', 'custom');await wrapper.get('input[aria-label="文本切块大小"]').setValue('500');await wrapper.get('input[aria-label="文本重叠大小"]').setValue('50')
  expect(wrapper.get('[aria-label="业务向量维度"]').element.closest('details')).toBeNull()
  await settleEstimate();await button('确认导入').trigger('click');await flushPromises()
  const processing=vi.mocked(window.shiliao!.imports.start).mock.calls[0]![4]!
  expect(processing.service_revisions).toEqual({'ocr-service':'ocr-revision','vector-service':'vector-revision'})
  expect(processing.ingestion?.parser).toMatchObject({model_id:parserService.id,page_range:'2,4-6',request_chunking:{mode:'custom',pages_per_chunk:20}})
  expect(processing.ingestion?.embedding).toMatchObject({model_id:vectorService.id,dimension:1024,text_chunking:{mode:'custom',size:500,overlap:50}})
  expect(JSON.stringify(processing)).not.toContain('base_url');expect(JSON.stringify(processing)).not.toContain('api_key')
 })
 it('retains sources, titles, service choices and business parameters across a visit to settings',async()=>{
  const session=useImportSessionStore();session.forLibrary('g');session.sources=[{id:'source',name:'来源.txt',displayPath:'D:/来源.txt',kind:'file'}]
  wrapper=mount(ImportWorkbench,{props:{task,connected:true}});await flushPromises()
  await wrapper.get('input[aria-label="入库题名 原题"]').setValue('保留题名')
  await setRole('是否向量化', true);await choose('向量模型', vectorService.id)
  await button('去设置管理模型服务').trigger('click');expect(useWorkbenchStore().activeNav).toBe('settings')
  wrapper.unmount();wrapper=mount(ImportWorkbench,{props:{task,connected:true}});await flushPromises()
  expect(session.sources[0]?.id).toBe('source');expect(session.selected.u1).toBe('保留题名');expect(session.ingestion.embedding.model_id).toBe(vectorService.id)
  expect(window.shiliao!.imports.defaults).toHaveBeenCalledTimes(1)
 })
 it('never picks the first saved model and only all-off settings use the source-only path',async()=>{
  vi.mocked(window.shiliao!.imports.defaults!).mockResolvedValueOnce({generation:'g',config:defaultIngestion()})
  wrapper=mount(ImportWorkbench,{props:{task,connected:true}});await flushPromises()
  expect(picker('解析模型').props('modelValue')).toBe(0)
  expect(useImportSessionStore().ingestion.parser.model_id).toBeNull()
  expect(button('确认导入').attributes()).toHaveProperty('disabled')
  await setRole('是否进行OCR', false);await settleEstimate();await button('确认导入').trigger('click');await flushPromises()
  const call=vi.mocked(window.shiliao!.imports.start).mock.calls[0]!
  expect(call[3]).toBe('store');expect(call[4]?.ingestion?.parser.enabled).toBe(false);expect(call[4]?.ingestion?.embedding.enabled).toBe(false)
 })
 it('submits the latest service revision directly and preserves an unavailable selected ID',async()=>{
  wrapper=mount(ImportWorkbench,{props:{task,connected:true}});await settleEstimate()
  expect(wrapper.find('input[aria-label="授权本次云端处理"]').exists()).toBe(false)
  expect(wrapper.text()).not.toContain('本地 PDF 切块')
  useModelStore().accept({...parserService,revision:'changed-endpoint'})
  await settleEstimate();expect(button('确认导入').attributes()).not.toHaveProperty('disabled')
  expect(window.confirm).not.toHaveBeenCalled()
  const latest=useImportSessionStore().ingestion;latest.embedding.max_input_tokens=12
  await settleEstimate();expect(button('确认导入').attributes()).not.toHaveProperty('disabled')
  useModelStore().services=useModelStore().services.filter(service=>service.id!==parserService.id);await flushPromises()
  expect(useImportSessionStore().ingestion.parser.model_id).toBe(parserService.id)
  expect(wrapper.text()).toContain('原模型不可用，请选择已保存模型');expect(button('确认导入').attributes()).toHaveProperty('disabled')
 })
 it('starts OCR and embedding from the explicit import click without another authorization or hidden legacy budget',async()=>{
  wrapper=mount(ImportWorkbench,{props:{task,connected:true}});await flushPromises()
  await setRole('是否向量化', true);await choose('向量模型', vectorService.id)
  useImportSessionStore().ingestion.embedding.max_input_tokens=256
  await settleEstimate()
  expect(wrapper.find('[aria-label="本次输入预算（tokens）"]').exists()).toBe(false)
  expect(wrapper.find('[aria-label="授权本次云端处理"]').exists()).toBe(false)
  await button('确认导入').trigger('click');await flushPromises()
  expect(window.confirm).not.toHaveBeenCalled()
  expect(vi.mocked(window.shiliao!.imports.start).mock.calls[0]![4]).toMatchObject({remote_confirmed:true,ingestion:{embedding:{max_input_tokens:null,text_chunking:{mode:'auto',size:800,overlap:100}}}})
 })
 it('keeps unfinished-page processing in the task card instead of a whole-library resume action',async()=>{
  useLibraryStore().value.counts.pending_ocr_pages=2
  wrapper=mount(ImportWorkbench,{props:{task,connected:true}});await settleEstimate()
  expect(wrapper.text()).not.toContain('按当前业务设置处理未完成页')
  expect(wrapper.find('.task-progress-list').exists()).toBe(true)
  expect(window.confirm).not.toHaveBeenCalled()
  expect(window.shiliao!.imports.resume).not.toHaveBeenCalled()
 })
})
