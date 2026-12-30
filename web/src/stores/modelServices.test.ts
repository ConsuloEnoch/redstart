import { beforeEach, afterEach, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type { ElectronApi, ModelService, ModelServiceInput, TaskSnapshot } from '../../electron/contracts'
import { bailianNativeEndpointFix, supportsBailianDirect, supportsMineruDirect, useModelStore, createServiceDraft, providerLabel, serviceInput, modelCandidates } from './models'
import { useImportSessionStore } from './importSession'
import { useLibraryStore } from './library'

const service:ModelService={schema_version:3,id:'service-one',name:'服务一',type:'embedding',provider:'custom',protocol:'openai-compatible',model:'actual-vector',base_url:'https://example.invalid/v1',enabled:true,key_set:true,revision:'connection-one',file_revision:'file-one',capabilities:{max_input_tokens:512,supported_dimensions:[3],default_dimension:3}}
const snapshot:TaskSnapshot={task_id:'probe',state:'running',kind:'model-test',sequence:1,completed:0,total:0,message:'测试中'}
beforeEach(()=>{setActivePinia(createPinia());window.shiliao={modelServices:{list:vi.fn(async()=>({services:[structuredClone(service)],errors:[]})),presets:vi.fn(async()=>[]),save:vi.fn(async(value:ModelServiceInput)=>({...service,...value})),importConfig:vi.fn(async()=>({services:[{...service,id:'imported'}],errors:[]})),archive:vi.fn(async(id:string)=>({id,archived:true})),test:vi.fn(async()=>snapshot)}}as unknown as ElectronApi})
afterEach(()=>{delete window.shiliao})
it('loads a global catalogue without choosing business models or depending on the current library',async()=>{
 let release!:(value:{services:ModelService[];errors:[]})=>void
 vi.mocked(window.shiliao!.modelServices!.list).mockImplementationOnce(()=>new Promise(resolve=>{release=resolve}))
 const store=useModelStore(),session=useImportSessionStore();session.forLibrary('one');session.ingestion.embedding.model_id='chosen-vector'
 const load=store.reload();useLibraryStore().value.generation='another-library';release({services:[service],errors:[]});await load
 expect(store.services).toHaveLength(1);expect(store.editorId).toBe('');expect(session.ingestion.embedding.model_id).toBe('chosen-vector')
 expect(createServiceDraft().model).toBe('');expect(createServiceDraft().id).toBeUndefined()
 expect(createServiceDraft()).toMatchObject({provider:'openai',protocol:'openai-compatible',enabled:true})
})
it('keeps LLM services in the global catalogue and out of ingestion role choices',async()=>{
 const llm:ModelService={...service,id:'chat',type:'llm',model:'synthetic-chat',capabilities:{max_input_tokens:null}}
 vi.mocked(window.shiliao!.modelServices!.list).mockResolvedValueOnce({services:[service,llm],errors:[]})
 const store=useModelStore();await store.reload()
 expect(store.services).toHaveLength(2)
 expect(store.ocrServices).toHaveLength(0)
 expect(store.embeddingServices.map(item=>item.id)).toEqual([service.id])
 expect(modelCandidates([],'llm','openai-compatible')).toEqual([])
 expect(createServiceDraft('llm')).toMatchObject({type:'llm',model:'',base_url:'',protocol:'openai-compatible'})
 expect(store.usable(llm,'ocr')).toBe(false);expect(store.usable(llm,'embedding')).toBe(false)
})
it('preserves explicit protocols independently of provider names and supports older omitted protocols',()=>{
 expect(serviceInput({...service,provider:'qwen',protocol:'openai-compatible'}).protocol).toBe('openai-compatible')
 expect(serviceInput({...service,provider:'OpenAI',protocol:'dashscope'}).protocol).toBe('dashscope')
 expect(serviceInput({...service,provider:'paddleocr',protocol:undefined}).protocol).toBe('paddleocr-api')
 expect(serviceInput({...service,provider:'任意品牌',protocol:undefined}).protocol).toBe('openai-compatible')
 expect(providerLabel('qwen')).toBe('阿里云百炼');expect(providerLabel('任意品牌')).toBe('任意品牌')
 expect(providerLabel('constructor')).toBe('constructor')
 expect(providerLabel('custom')).toBe('');expect(providerLabel('paddleocr')).toBe('百度 AI Studio')
})
it('merges native model candidates by role, platform and region without adding compatible defaults',()=>{
 const base={id:'one',name:'One',type:'embedding' as const,provider:'任意品牌',protocol:'dashscope',model:'cn-model',base_url:'',region:'cn-beijing'}
 const presets=[base,{...base,id:'duplicate'},{...base,id:'sg',model:'sg-model',region:'ap-southeast-1'},{...base,id:'ocr',type:'ocr' as const,protocol:'paddleocr-api',model:'OCR',region:''}]
 expect(modelCandidates(presets,'embedding','dashscope','cn-beijing')).toEqual(['cn-model'])
 expect(modelCandidates(presets,'embedding','dashscope','ap-southeast-1')).toEqual(['sg-model'])
 expect(modelCandidates(presets,'ocr','paddleocr-api')).toEqual(['OCR'])
 expect(modelCandidates(presets,'embedding','openai-compatible')).toEqual([])
})
it('suggests native path corrections only for known official Alibaba hosts',()=>{
 for(const host of ['workspace.cn-beijing.maas.aliyuncs.com','dashscope.aliyuncs.com','dashscope-intl.aliyuncs.com','dashscope-us.aliyuncs.com'])
  expect(bailianNativeEndpointFix('dashscope',`https://${host}/compatible-mode/v1/embeddings`)).toBe(`https://${host}/api/v1`)
 for(const host of ['proxy.invalid','maas.aliyuncs.com.evil.invalid','evil.dashscope.aliyuncs.com'])
  expect(bailianNativeEndpointFix('dashscope',`https://${host}/compatible-mode/v1`)).toBeUndefined()
 expect(bailianNativeEndpointFix('openai-compatible','https://dashscope.aliyuncs.com/compatible-mode/v1')).toBeUndefined()
 expect(bailianNativeEndpointFix('dashscope','https://dashscope.aliyuncs.com/api/v1')).toBeUndefined()
})
it('allows explicit direct connections only on official HTTPS DashScope embedding hosts', () => {
  const input = { ...service, protocol: 'dashscope', bailian_direct: true }
  const url = 'https://dashscope.aliyuncs.com'
  expect(serviceInput({ ...input, id: 'saved', base_url: url, workspace_id: '' }).workspace_id).toBe('')
  expect(serviceInput({ ...input, id: 'saved', base_url: url, workspace_id: undefined }).workspace_id).toBeUndefined()
  expect(serviceInput({ ...input, id: undefined, base_url: url, workspace_id: '' }).workspace_id).toBeUndefined()
  for (const base_url of [
    url, url + ':443/api/v1', 'https://dashscope-intl.aliyuncs.com/api/v1',
    'https://a.cn-beijing.maas.aliyuncs.com/api/v1',
    'https://Workspace-1.ap-southeast-1.maas.aliyuncs.com/api/v1',
    'https://' + 'a'.repeat(63) + '.cn-beijing.maas.aliyuncs.com/api/v1',
  ]) {
    expect(supportsBailianDirect({ ...input, base_url })).toBe(true)
    expect(serviceInput({ ...input, base_url }).bailian_direct).toBe(true)
    expect(serviceInput({ ...input, base_url, bailian_direct: undefined }).bailian_direct).toBe(false)
  }
  for (const base_url of [
    'http://dashscope.aliyuncs.com/api/v1', 'https://dashscope-us.aliyuncs.com', 'https://dashscope%2ealiyuncs.com',
    'https://user:pass@dashscope.aliyuncs.com', 'https://@dashscope.aliyuncs.com', 'https://x.maas.aliyuncs.com',
    'https://-abc.cn-beijing.maas.aliyuncs.com', 'https://demo-.cn-beijing.maas.aliyuncs.com',
    'https://' + 'b'.repeat(64) + '.cn-beijing.maas.aliyuncs.com', 'https://a.b.cn-beijing.maas.aliyuncs.com',
    'https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/api/v1', 'https://ws.us-west-1.maas.aliyuncs.com',
    url + '@example.invalid', url + '.', url + '.example.invalid', url + ':8443/api/v1', url + '?', url + '#',
    url + '/api/v1?token=test', url + '/#fragment', url + '/embedded space', url + '\\host', url + '\n',
    url + '/' + 'x'.repeat(4096),
  ]) {
    expect(supportsBailianDirect({ ...input, base_url }), base_url).toBe(false)
    expect(serviceInput({ ...input, base_url })).not.toHaveProperty('bailian_direct')
  }
  expect(serviceInput({ ...input, base_url: url, protocol: 'openai-compatible' })).not.toHaveProperty('bailian_direct')
  expect(serviceInput({ ...input, base_url: url, type: 'ocr' })).not.toHaveProperty('bailian_direct')
  expect(serviceInput({ ...input, base_url: url, type: 'llm' })).not.toHaveProperty('bailian_direct')
})
it('binds direct routing to the official target, role and protocol even after switching OCR platforms', () => {
  const ocr = { ...service, type: 'ocr' as const, protocol: 'mineru-api', mineru_direct: true, bailian_direct: true }
  const url = 'https://mineru.net'
  expect(serviceInput({ ...ocr, base_url: url, workspace_id: '' }).workspace_id).toBe('')
  expect(serviceInput({ ...ocr, base_url: url })).not.toHaveProperty('workspace_id')
  expect(serviceInput({ ...ocr, base_url: url, id: undefined, workspace_id: '' })).not.toHaveProperty('workspace_id')
  for (const base_url of [url, url + '/', url + ':443/api/v4', url + '/api/v4/', 'https://MINERU.NET/api/v4']) {
    const valid = { ...ocr, base_url }
    expect(supportsMineruDirect(valid)).toBe(true)
    expect(serviceInput(valid).mineru_direct).toBe(true)
    expect(serviceInput({ ...valid, mineru_direct: undefined }).mineru_direct).toBe(false)
    expect(serviceInput(valid)).not.toHaveProperty('bailian_direct')
  }
  for (const base_url of [
    'http://mineru.net', url + ':80', url + '.example.invalid', url + '.', 'https://u@mineru.net',
    'https://mineru.oss-cn-shanghai.aliyuncs.com', url + '/api/v4?', url + '#', url + '/api/v4#key',
    url + '/api/v4/../api/v4', url + '/api/v4///', url + '/API/V4', url + '\n',
  ]) {
    expect(supportsMineruDirect({ ...ocr, base_url }), base_url).toBe(false)
    expect(serviceInput({ ...ocr, base_url })).not.toHaveProperty('mineru_direct')
  }
  expect(supportsMineruDirect({ ...ocr, base_url: url, type: 'embedding' })).toBe(false)
  expect(supportsMineruDirect({ ...ocr, base_url: url, protocol: 'openai-compatible' })).toBe(false)
  const base_url = 'https://demo.cn-beijing.maas.aliyuncs.com/api/v1'
  const native = { ...ocr, protocol: 'dashscope-ocr', base_url }
  expect(serviceInput(native).bailian_direct).toBe(true)
  expect(serviceInput(native)).not.toHaveProperty('mineru_direct')
  expect(supportsBailianDirect({ ...native, type: 'embedding' })).toBe(false)
  expect(bailianNativeEndpointFix(native.protocol, 'https://demo.cn-beijing.maas.aliyuncs.com/compatible-mode/v1')).toBe(base_url)
})
it('sends only service fields and passes passwords outside the record',async()=>{
 const store=useModelStore();await store.reload()
 await store.save({...service,capabilities:{max_input_tokens:1024}} as ModelServiceInput,'synthetic-secret','file-one',false)
 const args=vi.mocked(window.shiliao!.modelServices!.save).mock.calls[0]!
 expect(args[0]).not.toHaveProperty('key_set');expect(args[0]).not.toHaveProperty('revision');expect(args[0]).not.toHaveProperty('file_revision')
 expect(args[0].capabilities).toEqual({max_input_tokens:1024});expect(args.slice(1)).toEqual(['synthetic-secret','file-one',false])
 expect(JSON.stringify(store.services)).not.toContain('synthetic-secret')
})
it('imports and archives services without changing references in a business draft',async()=>{
 const store=useModelStore(),session=useImportSessionStore();session.ingestion.embedding.model_id=service.id
 await store.reload();await store.importConfig();await store.archive(service)
 expect(store.services.map(item=>item.id)).toEqual(['imported']);expect(session.ingestion.embedding.model_id).toBe(service.id)
 expect(window.shiliao!.modelServices!.archive).toHaveBeenCalledWith(service.id,'file-one')
})
it('binds asynchronous tests to the submitted service revision and updates only returned public metadata',async()=>{
 const store=useModelStore();await store.reload();store.editorId=service.id;await store.test(service)
 const result={...snapshot,state:'done' as const,sequence:2,result:{service_id:service.id,service_revision:service.revision,actual_dim:3,service:{...service,file_revision:'file-after-test',test:{actual_dim:3}}}}
 store.acceptTask(result)
 expect(store.tests[service.id]?.revision).toBe(service.revision);expect(store.editor?.file_revision).toBe('file-after-test')
 expect(store.editorId).toBe(service.id)
})
it('does not replace an immediately completed test with its later arriving start response',async()=>{
 const store=useModelStore();await store.reload()
 let release!:(value:TaskSnapshot)=>void
 vi.mocked(window.shiliao!.modelServices!.test).mockImplementationOnce(()=>new Promise(resolve=>{release=resolve}))
 const pending=store.test(service)
 store.acceptTask({...snapshot,state:'done',sequence:2,result:{service_id:service.id,service_revision:service.revision,success:true}})
 release(snapshot);await pending
 expect(store.tests[service.id]?.snapshot.state).toBe('done')
})
it('does not replay a polled completed test over a later saved service',async()=>{
 const store=useModelStore();await store.reload();await store.test(service)
 const done={...snapshot,state:'done' as const,sequence:2,result:{service_id:service.id,service_revision:service.revision,service:{...service,file_revision:'tested-file'}}}
 store.acceptTask(done)
 vi.mocked(window.shiliao!.modelServices!.save).mockResolvedValueOnce({...service,name:'后来保存的名称',file_revision:'saved-after-test'})
 await store.save({...service,name:'后来保存的名称'},'', 'tested-file')
 for(let poll=0;poll<3;poll++)store.acceptTask({...done})
 expect(store.services[0]).toMatchObject({name:'后来保存的名称',file_revision:'saved-after-test'})
})
it('rejects an old test result after the connection revision changes and preserves same-revision test metadata',async()=>{
 const store=useModelStore();await store.reload();await store.test(service)
 const changed={...service,base_url:'https://new.invalid/v1',revision:'new-connection',file_revision:'new-file'}
 store.accept(changed)
 store.acceptTask({...snapshot,state:'done',sequence:2,result:{service_id:service.id,service_revision:service.revision,service:{...service,file_revision:'old-tested-file'}}})
 expect(store.services[0]).toMatchObject(changed)
 vi.mocked(window.shiliao!.modelServices!.test).mockResolvedValueOnce({...snapshot,task_id:'next-test',sequence:3})
 await store.test(changed)
 store.acceptTask({...snapshot,task_id:'next-test',state:'done',sequence:4,result:{service_id:service.id,service_revision:changed.revision,service:{...changed,file_revision:'new-tested-file',test:{actual_dim:3}}}})
 expect(store.services[0]).toMatchObject({revision:changed.revision,file_revision:'new-tested-file',test:{actual_dim:3}})
 store.acceptTask({...snapshot,state:'done',sequence:2,result:{service_id:service.id,service_revision:service.revision,service}})
 expect(store.tests[service.id]?.snapshot.task_id).toBe('next-test')
})
it('does not restore a removed service from an old test result',async()=>{
 const store=useModelStore();await store.reload();await store.test(service);await store.archive(service)
 store.acceptTask({...snapshot,state:'done',sequence:2,result:{service_id:service.id,service_revision:service.revision,service}})
 expect(store.services).toEqual([])
})
it('keeps a later rename or disable when an older completed test first arrives late',async()=>{
 const store=useModelStore();await store.reload();await store.test(service)
 store.accept({...service,name:'后来停用的服务',enabled:false,file_revision:'saved-after-completion'})
 store.acceptTask({...snapshot,state:'done',sequence:2,result:{service_id:service.id,service_revision:service.revision,service:{...service,file_revision:'older-test-result'}}})
 expect(store.services[0]).toMatchObject({name:'后来停用的服务',enabled:false,file_revision:'saved-after-completion'})
})
it('keeps a later provider edit when an older test with the same protocol revision arrives',async()=>{
 const store=useModelStore();await store.reload();await store.test(service)
 store.accept({...service,provider:'新服务商',file_revision:'brand-edited-file'})
 store.acceptTask({...snapshot,state:'done',sequence:2,result:{service_id:service.id,service_revision:service.revision,service:{...service,file_revision:'before-brand-edit'}}})
 expect(store.services[0]).toMatchObject({provider:'新服务商',file_revision:'brand-edited-file'})
})
it('ignores unbound legacy test results and disabled or paused services are not usable',async()=>{
 const store=useModelStore();store.acceptTask({...snapshot,task_id:'unknown',result:{profile_id:'legacy',embedding:{dim:3}}})
 expect(store.tests).toEqual({});expect(store.usable({...service,enabled:false})).toBe(false)
 expect(store.usable({...service,paused:true})).toBe(false);expect(store.usable(service,'ocr')).toBe(false)
})
