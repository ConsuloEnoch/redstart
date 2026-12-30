import { expect, it } from 'vitest'
import type { ModelService } from '../../electron/contracts'
import { autoTextChunking, defaultIngestion, ingestionError, ingestionForSubmission } from './ingestion'

const service:ModelService={id:'vector',schema_version:3,name:'Vector',type:'embedding',provider:'任意服务商',protocol:'openai-compatible',model:'actual-vector',base_url:'https://example.invalid/v1',enabled:true,revision:'one',file_revision:'file-one',capabilities:{max_input_tokens:512,supported_dimensions:[3],default_dimension:3}}
function configured(){const config=defaultIngestion();config.parser.enabled=false;Object.assign(config.embedding,{enabled:true,model_id:service.id,dimension:3});return config}

it('defaults to automatic chunking and derives previews from budget and UTF-8 prefixes',()=>{
 const config=configured()
 expect(config.embedding).toMatchObject({max_input_tokens:null,text_chunking:{mode:'auto',size:124,overlap:15}})
 expect(autoTextChunking(config.embedding,service)).toEqual({mode:'auto',size:124,overlap:15})
 config.embedding.max_input_tokens=256
 const prefixed={...service,legacy:{parameters:{document_prefix:'前缀'}}}
 expect(autoTextChunking(config.embedding,prefixed)).toEqual({mode:'auto',size:58,overlap:7})
 expect(autoTextChunking({...config.embedding,max_input_tokens:null},{...service,capabilities:{...service.capabilities,max_input_tokens:8192}})).toEqual({mode:'auto',size:800,overlap:100})
})
it('uses automatic GUI budgets without mutating the legacy draft and preserves explicit chunk modes',()=>{
 const config=configured();config.embedding.max_input_tokens=256
 const ready=ingestionForSubmission(config,[service])
 expect(ready.embedding.max_input_tokens).toBeNull()
 expect(config.embedding.max_input_tokens).toBe(256)
 expect(ready.embedding.text_chunking).toEqual({mode:'auto',size:124,overlap:15})
 expect(config.embedding.text_chunking).toEqual({mode:'auto',size:124,overlap:15})
 for(const mode of ['balanced','custom'] as const){config.embedding.text_chunking={mode,size:800,overlap:100};expect(ingestionForSubmission(config,[service]).embedding.text_chunking).toEqual({mode,size:800,overlap:100})}
})
it('validates the per-run input budget against the model cap and required prefix allowance',()=>{
 const config=configured()
 expect(ingestionError(config,[service])).toBe('')
 for(const value of [0,31,513,128001,64.5]){config.embedding.max_input_tokens=value;expect(ingestionError(config,[service])).toContain('本次输入预算')}
 config.embedding.max_input_tokens=32
 expect(ingestionError(config,[service])).toBe('')
 expect(ingestionError(config,[{...service,legacy:{parameters:{document_prefix:'1234567890123'}}}])).toContain('前缀与安全余量')
 config.embedding.max_input_tokens=null;expect(ingestionError(config,[service])).toBe('')
})
