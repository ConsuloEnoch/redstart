import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { expect, it } from 'vitest'
import type { IngestionConfig, ModelService } from '../../electron/contracts'
import { Select } from './ui/select'
import IngestionSettings from './IngestionSettings.vue'
import { defaultIngestion } from '../domain/ingestion'
import { useModelStore } from '../stores/models'

function picker(wrapper: VueWrapper, name: string) {
  return wrapper.findAllComponents(Select).find(select => select.find('[aria-label="' + name + '"]').exists())!
}

async function choose(wrapper: VueWrapper, name: string, value: string) {
  picker(wrapper, name).vm.$emit('update:modelValue', value)
  await flushPromises()
}

it('uses the built-in table and formula behavior when the service has no separate switches', async () => {
  setActivePinia(createPinia())
  useModelStore().services = [{ id: 'paddle-vl', name: 'Paddle VL', type: 'ocr', provider: 'paddleocr',
    protocol: 'paddleocr-api', model: 'PaddleOCR-VL', base_url: 'https://example.invalid',
    enabled: true, revision: 'one', file_revision: 'file-one',
    capabilities: { supports_table: false, supports_formula: false, supported_ocr_modes: ['auto'], supports_language:false, languages:[] } }]
  const config = defaultIngestion()
  config.parser.enable_table = false
  config.parser.enable_formula = false
  const wrapper = mount(IngestionSettings, { props: { modelValue: config } })
  await choose(wrapper, '解析模型', 'paddle-vl')
  const updated = wrapper.emitted('update:modelValue')![0]![0] as typeof config
  expect(updated.parser).toMatchObject({ enable_table: true, enable_formula: true })
  await wrapper.setProps({ modelValue: updated })
  await wrapper.findAll('button').find(item => item.text() === '高级 OCR 设置')!.trigger('click')
  await flushPromises()
  expect(wrapper.get('[aria-label="表格识别"]').attributes()).toHaveProperty('disabled')
  expect(wrapper.get('[aria-label="公式识别"]').attributes()).toHaveProperty('disabled')
  expect(wrapper.text()).toContain('不提供独立开关，使用服务内置行为')
  expect(picker(wrapper, '文档语言').props('modelValue')).toBe('ch')
  expect(wrapper.get('[aria-label="文档语言"]').text()).toContain('由服务自动识别')
  wrapper.unmount()
})

it('shows dimension in the main form and automatic model-safe chunks without a budget editor',async()=>{
 setActivePinia(createPinia())
 const vector:ModelService={id:'vector',schema_version:3,name:'Alias',type:'embedding',provider:'自有平台',protocol:'openai-compatible',model:'actual-vector',base_url:'https://example.invalid/v1',enabled:true,revision:'one',file_revision:'one',capabilities:{supported_dimensions:[3],default_dimension:3,max_input_tokens:512}}
 useModelStore().services=[vector]
 let config=defaultIngestion();config.embedding.enabled=true;config.embedding.model_id=vector.id;config.embedding.dimension=3
 const wrapper=mount(IngestionSettings,{props:{modelValue:config,'onUpdate:modelValue':(value:IngestionConfig)=>{config=value;void wrapper.setProps({modelValue:value})}}})
 await flushPromises()
 expect(wrapper.get('[aria-label="业务向量维度"]').element.closest('details')).toBeNull()
 expect(wrapper.get('[aria-label="向量模型"]').text()).toContain('actual-vector · 自有平台')
 expect(wrapper.find('[aria-label="文本切块大小"]').exists()).toBe(false)
 expect(wrapper.get('[aria-label="文本切块预览"]').text()).toContain('切块 124 字符，重叠 15 字符')
 expect(wrapper.find('[aria-label="本次输入预算（tokens）"]').exists()).toBe(false)
 expect(wrapper.text()).not.toContain('本次有效预算')
 config.embedding.max_input_tokens=256;await wrapper.setProps({modelValue:{...config,embedding:{...config.embedding}}})
 expect(wrapper.get('[aria-label="文本切块预览"]').text()).toContain('切块 124 字符，重叠 15 字符')
 await choose(wrapper, '文本切块', 'custom')
 expect(config.embedding.max_input_tokens).toBeNull()
 expect(wrapper.find('[aria-label="文本切块预览"]').exists()).toBe(false)
 await wrapper.get('[aria-label="文本切块大小"]').setValue('200');await wrapper.get('[aria-label="文本重叠大小"]').setValue('20')
 expect(config.embedding.text_chunking).toEqual({mode:'custom',size:200,overlap:20})
 await choose(wrapper, '文本切块', 'balanced')
 expect(wrapper.find('[aria-label="文本切块大小"]').exists()).toBe(false)
 expect(config.embedding.text_chunking).toEqual({mode:'balanced',size:800,overlap:100})
 wrapper.unmount()
})

it('preserves a missing saved reference and asks for a valid service without selecting a replacement',async()=>{
 setActivePinia(createPinia())
 const config=defaultIngestion();config.parser.model_id='missing-old-service'
 const wrapper=mount(IngestionSettings,{props:{modelValue:config}})
 await flushPromises()
 expect(picker(wrapper, '解析模型').props('modelValue')).toBe('missing-old-service')
 expect(wrapper.get('[aria-label="解析模型"]').text()).toContain('原模型不可用，请选择已保存模型')
 expect(wrapper.emitted('update:modelValue')).toBeUndefined()
 wrapper.unmount()
})
it('does not append an empty provider separator for internal compatible placeholders',async()=>{
 setActivePinia(createPinia())
 useModelStore().services=[{id:'compatible',schema_version:3,name:'Alias',model:'manual-model',type:'embedding',provider:'custom',protocol:'openai-compatible',base_url:'https://example.invalid',enabled:true,revision:'one',file_revision:'one',capabilities:{}}]
 const config=defaultIngestion();config.embedding.enabled=true;config.embedding.model_id='compatible'
 const wrapper=mount(IngestionSettings,{props:{modelValue:config}})
 await flushPromises()
 expect(wrapper.get('[aria-label="向量模型"]').text()).toBe('manual-model')
 wrapper.unmount()
})
