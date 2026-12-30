import { createPinia,setActivePinia } from 'pinia'
import { DOMWrapper, mount,flushPromises } from '@vue/test-utils'
import { beforeEach,afterEach,expect,it,vi } from 'vitest'
import type { ElectronApi,IngestionConfig,ModelService,PendingImportJob,TaskSnapshot } from '../../electron/contracts'
import { defaultIngestion } from '../domain/ingestion'
import { useModelStore } from '../stores/models'
import TaskRecoveryList from './TaskRecoveryList.vue'

const issue:PendingImportJob={job_id:7,lineage_id:7,kind:'ingest',title:'合成未完成任务',status:'partial',created_at:'2026-10-17',interrupted:true,retryable:true,file_count:2,summary:'两个原件，第 2–8 页',service_summary:['解析模型 A','向量模型 B'],unknown_pages:2,unknown_requests:1,missing_pages:4,content_error_pages:1,transport_error_pages:1,last_error:'正文未完成',issues:[{stage:'ocr',message:'正文质量校验未通过',pages:1},{stage:'upload',message:'上传连接中断',pages:1}]}
const vector:ModelService={schema_version:3,id:'vector',name:'向量B',model:'vector-id',type:'embedding',provider:'custom',protocol:'openai-compatible',base_url:'https://example.invalid/v1',enabled:true,revision:'vector-rev',file_revision:'file',capabilities:{max_input_tokens:512,supported_dimensions:[3],default_dimension:3}}
const accepted:TaskSnapshot={task_id:'accepted',session_id:'current',library_generation:'g',job_id:8,kind:'ingest',state:'pending',sequence:3,completed:0,total:0,message:'已受理'}
let wrapper:ReturnType<typeof mount>|undefined,jobs:PendingImportJob[],config:IngestionConfig
function deferred<T>(){let resolve!:(value:T)=>void;const promise=new Promise<T>(done=>resolve=done);return{promise,resolve}}
beforeEach(()=>{
  setActivePinia(createPinia());useModelStore().services=[vector]
  config=defaultIngestion();config.parser.enabled=false;Object.assign(config.embedding,{enabled:true,model_id:vector.id,dimension:3})
  jobs=[structuredClone(issue)]
  window.shiliao={nativeViews:{reportBounds:vi.fn(async()=>({accepted:0}))},imports:{pending:vi.fn(async(generation,offset=0)=>({generation,total:jobs.length,offset,rows:structuredClone(jobs)})),retry:vi.fn(async()=>{jobs=[];return accepted}),dismiss:vi.fn(async(_generation,id)=>{jobs=[];return{dismissed:true,job_id:id}})}} as unknown as ElectronApi
})
afterEach(()=>{wrapper?.unmount();wrapper=undefined;delete window.shiliao;vi.restoreAllMocks()})
function render(){wrapper=mount(TaskRecoveryList,{props:{generation:'g',ingestion:config},attachTo:document.body});return wrapper}
const screen = () => new DOMWrapper(document.body)
const button=(text:string)=>screen().findAll('button').find(node=>node.text()===text)!

it('restores per-library problem tasks without replaying and shows OCR causes beside missing-page counts',async()=>{
  render();await flushPromises()
  expect(wrapper!.text()).toContain('4 页正文尚未就绪')
  expect(wrapper!.text()).toContain('2 页提交结果未确认')
  expect(wrapper!.text()).toContain('正文质量校验未通过')
  expect(wrapper!.text()).toContain('上传连接中断')
  expect(wrapper!.text()).toContain('正文未完成')
  expect(window.shiliao!.imports.retry).not.toHaveBeenCalled()
  expect(wrapper!.emitted('ready')?.at(-1)).toEqual([true])
  wrapper!.unmount();render();await flushPromises()
  expect(wrapper!.text()).toContain('合成未完成任务')
  expect(window.shiliao!.imports.retry).not.toHaveBeenCalled()
})
it('defaults retry to the original snapshot and never opts into a new uncertain submission',async()=>{
  render();await flushPromises();await button('重新处理').trigger('click');await flushPromises()
  expect(screen().get('[role="radio"][aria-label="沿用原任务的模型与业务设置"]').attributes('aria-checked')).toBe('true')
  expect(screen().get('[aria-label="重新提交状态不明的分片"]').attributes('aria-checked')).toBe('false')
  await button('确认重新处理').trigger('click');await flushPromises()
  expect(window.shiliao!.imports.retry).toHaveBeenCalledWith('g',7,{mode:'snapshot',remote_confirmed:true})
  expect(wrapper!.emitted('snapshot')?.[0]?.[0]).toMatchObject({task_id:'accepted',job_id:8})
  expect(wrapper!.text()).not.toContain('合成未完成任务')
})
it('sends current selected business services with a scoped job reference and explicit unknown-submission choice',async()=>{
  render();await flushPromises();await button('重新处理').trigger('click');await flushPromises()
  await screen().get('[aria-label="采用当前导入设置"]').trigger('click')
  await screen().get('[aria-label="重新提交状态不明的分片"]').trigger('click')
  await button('确认重新处理').trigger('click');await flushPromises()
  const call=vi.mocked(window.shiliao!.imports.retry!).mock.calls[0]!
  expect(call[0]).toBe('g');expect(call[1]).toBe(7)
  expect(call[2]).toMatchObject({mode:'current',resubmit_unknown:true,remote_confirmed:true,service_revisions:{vector:'vector-rev'},ingestion:{embedding:{model_id:'vector',max_input_tokens:null}}})
  expect(JSON.stringify(call[2])).not.toContain('base_url');expect(JSON.stringify(call[2])).not.toContain('api_key')
})
it('closes the retry dialog without dismissing the persisted problem, and removes only an explicitly dismissed reminder',async()=>{
  render();await flushPromises();await button('重新处理').trigger('click');await flushPromises();await button('取消').trigger('click');await flushPromises()
  expect(screen().find('[role="dialog"]').exists()).toBe(false)
  expect(wrapper!.text()).toContain('合成未完成任务')
  expect(window.shiliao!.imports.dismiss).not.toHaveBeenCalled()
  await button('取消后续处理').trigger('click');await flushPromises()
  expect(window.shiliao!.imports.dismiss).toHaveBeenCalledWith('g',7)
  expect(window.shiliao!.imports.retry).not.toHaveBeenCalled()
  expect(wrapper!.text()).not.toContain('合成未完成任务')
})
it('offers no uncertain resubmission checkbox for ordinary failures and resets the choice when reopening',async()=>{
  jobs=[{...issue,unknown_pages:0,unknown_requests:0,transport_error_pages:0}]
  render();await flushPromises();await button('重新处理').trigger('click');await flushPromises()
  expect(screen().find('[aria-label="重新提交状态不明的分片"]').exists()).toBe(false)
  expect(wrapper!.text()).toContain('正文质量校验未通过')
})
it('ignores a recovered-list response from the previous library',async()=>{
  const old=deferred<{generation:string;total:number;offset:number;rows:PendingImportJob[]}>()
  vi.mocked(window.shiliao!.imports.pending!).mockImplementationOnce(()=>old.promise)
  render();await wrapper!.setProps({generation:'other'});await flushPromises()
  old.resolve({generation:'g',total:1,offset:0,rows:[{...issue,title:'旧库不可回写'}]});await flushPromises()
  expect(wrapper!.text()).not.toContain('旧库不可回写')
  expect(window.shiliao!.imports.pending).toHaveBeenLastCalledWith('other',0)
})
it('does not emit a late retry response into a newly selected library',async()=>{
  const pending=deferred<TaskSnapshot>();vi.mocked(window.shiliao!.imports.retry!).mockImplementationOnce(()=>pending.promise)
  render();await flushPromises();await button('重新处理').trigger('click');await flushPromises();await button('确认重新处理').trigger('click')
  await wrapper!.setProps({generation:'other'});await flushPromises();pending.resolve(accepted);await flushPromises()
  expect(wrapper!.emitted('snapshot')).toBeUndefined()
  expect(wrapper!.emitted('retired')).toBeUndefined()
})
