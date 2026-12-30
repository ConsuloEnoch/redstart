import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it } from 'vitest'
import type { IngestionConfig, ModelService } from '../../electron/contracts'
import { defaultIngestion } from '../domain/ingestion'
import { useModelStore } from '../stores/models'
import { Select } from './ui/select'
import ModernIngestionSettings from './ModernIngestionSettings.vue'

let wrapper: ReturnType<typeof mount> | undefined

beforeEach(() => {
  setActivePinia(createPinia())
  useModelStore().services = [
    {
      id: 'parser', name: 'Synthetic parser', type: 'ocr', provider: 'custom',
      protocol: 'openai-compatible', model: 'synthetic-vision', base_url: 'https://example.invalid/v1',
      enabled: true, revision: 'parser-one', file_revision: 'parser-one',
      capabilities: { supports_ocr_mode: true, supported_ocr_modes: ['auto', 'force'], supports_language: true, languages: ['ch', 'en'] },
    },
    {
      id: 'vector', name: 'Synthetic vector', type: 'embedding', provider: 'custom',
      protocol: 'openai-compatible', model: 'synthetic-embedding', base_url: 'https://example.invalid/v1',
      enabled: true, revision: 'vector-one', file_revision: 'vector-one',
      capabilities: { supported_dimensions: [3], default_dimension: 3, max_input_tokens: 512 },
    },
  ] satisfies ModelService[]
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
})

function configured(): IngestionConfig {
  const config = defaultIngestion()
  config.parser.model_id = 'parser'
  config.parser.page_range = '2-3'
  config.parser.request_chunking = { mode: 'custom', pages_per_chunk: 7 }
  config.embedding.enabled = true
  config.embedding.model_id = 'vector'
  config.embedding.dimension = 3
  config.embedding.text_chunking = { mode: 'custom', size: 400, overlap: 50 }
  return config
}

function render(scope: 'all' | 'ocr' | 'embedding' = 'all') {
  let config = configured()
  wrapper = mount(ModernIngestionSettings, {
    props: {
      modelValue: config,
      scope,
      'onUpdate:modelValue': (value: IngestionConfig) => {
        config = value
        void wrapper!.setProps({ modelValue: value })
      },
    },
  })
  return { get config() { return config } }
}

it('starts both enabled settings collapsed and expands each independently without changing business configuration', async () => {
  const draft = render()
  const original = structuredClone(draft.config)
  const parser = wrapper!.get('[aria-label="OCR / 文档解析设置"]')
  const embedding = wrapper!.get('[aria-label="向量化设置"]')
  expect(parser.attributes('aria-expanded')).toBe('false')
  expect(embedding.attributes('aria-expanded')).toBe('false')
  expect(wrapper!.text()).toContain('2-3')
  expect(wrapper!.text()).toContain('synthetic-embedding · 3 维')
  expect(wrapper!.get('[aria-label="是否进行OCR"]').attributes('aria-checked')).toBe('true')
  expect(wrapper!.get('[aria-label="是否向量化"]').attributes('aria-checked')).toBe('true')
  expect(wrapper!.find('[aria-label="解析模型"]').exists()).toBe(false)
  expect(wrapper!.find('[aria-label="向量模型"]').exists()).toBe(false)

  await parser.trigger('click')
  expect(parser.attributes('aria-expanded')).toBe('true')
  expect(embedding.attributes('aria-expanded')).toBe('false')
  expect(wrapper!.find('[aria-label="解析模型"]').exists()).toBe(true)
  expect(wrapper!.find('[aria-label="向量模型"]').exists()).toBe(false)
  expect(wrapper!.find('[aria-label="表格识别"]').exists()).toBe(false)

  await embedding.trigger('click')
  expect(wrapper!.find('[aria-label="业务向量维度"]').exists()).toBe(true)
  expect(wrapper!.emitted('update:modelValue')).toBeUndefined()
  expect(draft.config).toEqual(original)
})

it('keeps business switches independent from expansion and retains the parameters while disabling and re-enabling', async () => {
  const draft = render()
  const parserBefore = structuredClone(draft.config.parser)
  await wrapper!.get('[aria-label="是否进行OCR"]').trigger('click')
  expect(draft.config.parser).toEqual({ ...parserBefore, enabled: false })
  expect(wrapper!.get('[aria-label="OCR / 文档解析设置"]').attributes('aria-expanded')).toBe('false')
  await wrapper!.get('[aria-label="OCR / 文档解析设置"]').trigger('click')
  expect(wrapper!.find('[aria-label="解析模型"]').exists()).toBe(false)
  await wrapper!.get('[aria-label="是否进行OCR"]').trigger('click')
  expect(draft.config.parser).toEqual(parserBefore)
  expect(wrapper!.find('[aria-label="解析模型"]').exists()).toBe(true)

  await wrapper!.get('[aria-label="是否向量化"]').trigger('click')
  expect(draft.config.embedding.enabled).toBe(false)
  expect(wrapper!.get('[aria-label="向量化设置"]').attributes('aria-expanded')).toBe('false')
  expect(draft.config.embedding).toMatchObject({ model_id: 'vector', dimension: 3, text_chunking: { mode: 'custom', size: 400, overlap: 50 } })
})

it('preserves edited range and text chunking across collapse without emitting another update', async () => {
  const draft = render()
  await wrapper!.get('[aria-label="OCR / 文档解析设置"]').trigger('click')
  await wrapper!.get('[aria-label="原文件页码"]').setValue('4,6-8')
  await wrapper!.get('[aria-label="向量化设置"]').trigger('click')
  await wrapper!.get('[aria-label="文本切块大小"]').setValue('350')
  await wrapper!.get('[aria-label="文本重叠大小"]').setValue('25')
  const updates = wrapper!.emitted('update:modelValue')!.length

  await wrapper!.get('[aria-label="OCR / 文档解析设置"]').trigger('click')
  await wrapper!.get('[aria-label="向量化设置"]').trigger('click')
  await flushPromises()
  await wrapper!.get('[aria-label="OCR / 文档解析设置"]').trigger('click')
  await wrapper!.get('[aria-label="向量化设置"]').trigger('click')
  expect(wrapper!.get('[aria-label="原文件页码"]').element).toHaveProperty('value', '4,6-8')
  expect(wrapper!.get('[aria-label="文本切块大小"]').element).toHaveProperty('value', '350')
  expect(wrapper!.get('[aria-label="文本重叠大小"]').element).toHaveProperty('value', '25')
  expect(draft.config.parser.request_chunking).toEqual({ mode: 'custom', pages_per_chunk: 7 })
  expect(draft.config.embedding).toMatchObject({ dimension: 3, text_chunking: { mode: 'custom', size: 350, overlap: 25 } })
  expect(wrapper!.emitted('update:modelValue')).toHaveLength(updates)
})

it('offers Bailian OCR in the parser role and enforces its one-page limit without changing the selection range', async () => {
  const models = useModelStore()
  models.services.push({
    ...models.services[0]!, id: 'bailian-ocr', model: 'qwen3.5-ocr', protocol: 'dashscope-ocr', provider: '阿里云百炼',
    capabilities: { supported_ocr_modes: ['auto'], recommended_pages_per_request: 1, max_pages_per_request: 1 },
  })
  const draft = render('ocr')
  const picker = (label: string) => wrapper!.findAllComponents(Select).find(item => item.find('[aria-label="' + label + '"]').exists())!
  picker('解析模型').vm.$emit('update:modelValue', 'bailian-ocr')
  await flushPromises()
  expect(draft.config.parser.model_id).toBe('bailian-ocr')
  expect(wrapper!.get('[role="alert"]').text()).toContain('1 页限制')
  expect(wrapper!.get('[aria-label="OCR模式"]').attributes('disabled')).toBeDefined()
  expect(wrapper!.get('[aria-label="文档语言"]').attributes('disabled')).toBeDefined()
  await wrapper!.findAll('button').find(item => item.text() === '高级 OCR 设置')!.trigger('click')
  expect(wrapper!.get('[aria-label="每片页数"]').attributes('max')).toBe('1')
  expect(wrapper!.get('[aria-label="表格识别"]').attributes('disabled')).toBeDefined()
  expect(wrapper!.get('[aria-label="公式识别"]').attributes('disabled')).toBeDefined()
  picker('调用分片').vm.$emit('update:modelValue', 'auto')
  await flushPromises()
  expect(wrapper!.find('[role="alert"]').exists()).toBe(false)
  picker('调用分片').vm.$emit('update:modelValue', 'custom')
  await flushPromises()
  expect(draft.config.parser.request_chunking).toEqual({ mode: 'custom', pages_per_chunk: 1 })
  expect(draft.config.parser.page_range).toBe('2-3')
  expect(draft.config.embedding.model_id).toBe('vector')
})

it.each(['ocr', 'embedding'] as const)('keeps the scoped %s configuration reachable and its required switch locked', async scope => {
  render(scope)
  const parserScope = scope === 'ocr'
  const trigger = wrapper!.get(`[aria-label="${parserScope ? 'OCR / 文档解析设置' : '向量化设置'}"]`)
  expect(trigger.attributes('aria-expanded')).toBe('true')
  expect(wrapper!.get(`[aria-label="${parserScope ? '是否进行OCR' : '是否向量化'}"]`).attributes('disabled')).toBeDefined()
  expect(wrapper!.find(`[aria-label="${parserScope ? '解析模型' : '向量模型'}"]`).exists()).toBe(true)
  expect(wrapper!.find(`[aria-label="${parserScope ? '向量化设置' : 'OCR / 文档解析设置'}"]`).exists()).toBe(false)
  expect(wrapper!.emitted('update:modelValue')).toBeUndefined()
})
