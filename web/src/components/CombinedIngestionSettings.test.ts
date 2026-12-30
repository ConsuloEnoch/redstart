import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { expect, it } from 'vitest'
import type { IngestionConfig, ModelService } from '../../electron/contracts'
import { defaultIngestion, ingestionError, ingestionForSubmission, ingestionRevisions } from '../domain/ingestion'
import { useModelStore } from '../stores/models'
import ModernIngestionSettings from './ModernIngestionSettings.vue'
import { Select } from './ui/select'

it('keeps Paddle request pages separate from structural passage windows in the same submission', async () => {
  setActivePinia(createPinia())
  const models = useModelStore()
  const parser: ModelService = {
    schema_version: 3, id: 'pdf', name: '合成解析', type: 'ocr', provider: 'paddleocr',
    model: 'PaddleOCR-VL-1.6', protocol: 'paddleocr-api', base_url: 'https://example.invalid',
    enabled: true, revision: 'ocr-rev', file_revision: 'ocr-file',
    capabilities: { max_pages_per_request: 20, recommended_pages_per_request: 20 },
  }
  models.services = [parser, {
    ...parser, id: 'text', name: '合成向量', type: 'embedding', provider: 'custom',
    model: 'fixture-embedding', protocol: 'openai-compatible', revision: 'vector-rev',
    capabilities: { supported_dimensions: [1024], max_input_tokens: 2048 },
  }]
  let config = defaultIngestion()
  Object.assign(config.parser, { model_id: 'pdf', page_range: '2,4-6' })
  Object.assign(config.embedding, { model_id: 'text', enabled: true, dimension: 1024 })
  const form = mount(ModernIngestionSettings, {
    props: {
      modelValue: config, initiallyExpanded: true,
      'onUpdate:modelValue': (next: IngestionConfig) => {
        config = next
        void form.setProps({ modelValue: next })
      },
    },
  })
  const choose = async (label: string, value: string) => {
    const selector = form.findAllComponents(Select).find(item => item.find('[aria-label="' + label + '"]').exists())!
    selector.vm.$emit('update:modelValue', value)
    await flushPromises()
  }
  try {
    await form.findAll('button').find(item => item.text() === '高级 OCR 设置')!.trigger('click')
    await choose('调用分片', 'custom')
    await form.get('[aria-label="每片页数"]').setValue('11')
    expect(form.text()).toContain('多页 PDF 分片控制在 8 MiB 内')
    const selectedOcr = structuredClone(config.parser)
    await choose('文本切块', 'structured')
    expect(config.embedding.text_chunking).toEqual({ mode: 'structured', size: 240, overlap: 30 })
    await form.get('[aria-label="文本切块大小"]').setValue('160')
    await form.get('[aria-label="文本重叠大小"]').setValue('16')
    expect(config.parser).toEqual(selectedOcr)
    await form.get('[aria-label="每片页数"]').setValue('21')
    expect(ingestionError(config, models.services)).toContain('20 页限制')
    await form.get('[aria-label="每片页数"]').setValue('6')
    await form.get('[aria-label="原文件页码"]').setValue('3-9')
    const ready = ingestionForSubmission(config, models.services)
    expect(ingestionError(ready, models.services)).toBe('')
    expect(ready.parser).toMatchObject({
      enabled: true, model_id: 'pdf', page_range: '3-9', request_chunking: { mode: 'custom', pages_per_chunk: 6 },
    })
    expect(ready.embedding).toMatchObject({
      enabled: true, model_id: 'text', dimension: 1024, text_chunking: { mode: 'structured', size: 160, overlap: 16 },
    })
    expect(ingestionRevisions(ready, models.services)).toEqual({ pdf: 'ocr-rev', text: 'vector-rev' })
    expect(form.find('[aria-label="授权本次 AI 辅助切分"]').exists()).toBe(false)
  } finally {
    form.unmount()
  }
})
