<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { ChevronDown, Settings2 } from '@lucide/vue'
import { Button } from './ui/button'
import { Checkbox } from './ui/checkbox'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from './ui/collapsible'
import { Field, FieldLabel } from './ui/field'
import { Input } from './ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from './ui/select'
import { Switch } from './ui/switch'
import type { EmbeddingBusinessConfig, IngestionConfig, ParserBusinessConfig, TextChunkingConfig } from '../../electron/contracts'
import { autoTextChunking, ingestionError } from '../domain/ingestion'
import { useSettingsOverlay } from './useSettingsOverlay'
import { providerLabel, useModelStore } from '../stores/models'

const props = withDefaults(defineProps<{ modelValue: IngestionConfig; disabled?: boolean; needsOcr?: boolean; initiallyExpanded?: boolean; scope?: 'all' | 'ocr' | 'embedding' }>(), { disabled: false, scope: 'all' })
const emit = defineEmits<{ 'update:modelValue': [IngestionConfig]; manage: [] }>()
const models = useModelStore()
const uid = useId()
const overlay = useSettingsOverlay()
const advanced = ref(false)
const parser = computed(() => models.services.find(service => service.id === props.modelValue.parser.model_id))
const embedding = computed(() => models.services.find(service => service.id === props.modelValue.embedding.model_id))
const parserOpen = ref(props.initiallyExpanded || props.scope === 'ocr')
const embeddingOpen = ref(props.initiallyExpanded || props.scope === 'embedding')
const parserError = computed(() => {
  if (!props.needsOcr && props.scope !== 'ocr' && !props.modelValue.parser.model_id) return ''
  return ingestionError({ ...props.modelValue, embedding: { ...props.modelValue.embedding, enabled: false } }, models.services)
})
const embeddingError = computed(() => ingestionError({ ...props.modelValue, parser: { ...props.modelValue.parser, enabled: false } }, models.services))
const parserSummary = computed(() => !props.modelValue.parser.enabled ? '已关闭' : !parser.value ? '未选择解析模型' :
  `${parser.value.model} · ${props.modelValue.parser.page_range ?? '全部页'}`)
const embeddingSummary = computed(() => !props.modelValue.embedding.enabled ? '已关闭' : !embedding.value ? '未选择向量模型' :
  `${embedding.value.model} · ${props.modelValue.embedding.dimension || '未定'} 维`)
// Library defaults can arrive before the cross-library service catalogue.
// Wait for it before treating a saved ID as missing and opening the panel.
const servicesReady = computed(() => models.loaded || Boolean(models.error) || models.services.length > 0)
watch(() => (props.needsOcr || props.scope === 'ocr' || props.modelValue.parser.model_id) &&
  (!props.modelValue.parser.model_id || servicesReady.value) && parserError.value,
  problem => { if (problem) parserOpen.value = true }, { immediate: true })
watch(() => (!props.modelValue.embedding.model_id || servicesReady.value) && embeddingError.value, problem => { if (problem) embeddingOpen.value = true }, { immediate: true })
const caps = computed(() => parser.value?.capabilities || {})
const dimensions = computed(() => embedding.value?.capabilities.supported_dimensions || [])
const auto = computed(() => autoTextChunking(props.scope === 'embedding'
  ? props.modelValue.embedding : { ...props.modelValue.embedding, max_input_tokens: null }, embedding.value))
const languages = computed(() => {
  const options = caps.value.languages || caps.value.supported_languages
  return options?.length ? options : [props.modelValue.parser.language || 'ch']
})
const languageLabels: Record<string, string> = { ch: '中文', en: '英文', chinese_cht: '繁体中文', auto: '自动' }
function setParser(value: Partial<ParserBusinessConfig>) { emit('update:modelValue', { ...props.modelValue, parser: { ...props.modelValue.parser, ...value } }) }
function setEmbedding(value: Partial<EmbeddingBusinessConfig>) {
  const current = props.modelValue.embedding
  const preserve = props.scope === 'embedding' && (!('model_id' in value) || value.model_id === current.model_id)
  emit('update:modelValue', {
    ...props.modelValue,
    embedding: { ...current, ...value, max_input_tokens: preserve ? current.max_input_tokens : null },
  })
}
function selectParser(value: unknown) {
  const id = value === 0 ? '' : String(value), service = models.services.find(item => item.id === id), current = service?.capabilities || {}
  const allowed = current.languages || current.supported_languages || ['ch']
  setParser({ model_id: value === 0 ? null : id, language: allowed.includes(props.modelValue.parser.language) ? props.modelValue.parser.language : allowed.includes('ch') ? 'ch' : allowed[0] || 'ch', enable_table: true, enable_formula: true, ocr_mode: (current.supported_ocr_modes || ['auto']).includes(props.modelValue.parser.ocr_mode) ? props.modelValue.parser.ocr_mode : 'auto' })
}
function selectEmbedding(value: unknown) {
  const id = value === 0 ? '' : String(value), current = models.services.find(item => item.id === id)?.capabilities || {}, supported = current.supported_dimensions || [], old = props.modelValue.embedding.dimension
  setEmbedding({ model_id: value === 0 ? null : id, dimension: old && supported.includes(old) ? old : current.default_dimension && supported.includes(current.default_dimension) ? current.default_dimension : supported[0] || null })
}
function textMode(value: unknown) {
  const mode = String(value) as TextChunkingConfig['mode'], prior = props.modelValue.embedding.text_chunking
  if (mode === 'structured') {
    setEmbedding({ text_chunking: { mode, size: 240, overlap: 30 } })
    return
  }
  setEmbedding({ text_chunking: mode === 'auto' ? auto.value : mode === 'balanced' ? { mode, size: 800, overlap: 100 } : { ...(prior.mode === 'auto' ? auto.value : prior), mode } })
}


const maximumPages = computed(() => caps.value.max_pages_per_request || caps.value.per_file_pages)
const chunk = computed(() => props.modelValue.embedding.text_chunking)
function setRequestMode(mode: unknown) {
  setParser({ request_chunking: mode === 'custom'
    ? { mode: 'custom', pages_per_chunk: caps.value.recommended_pages_per_request || 20 }
    : { mode: 'auto', pages_per_chunk: null } })
}
</script>

<template>
  <div class="ingestion-options import-modern grid min-w-0 gap-6 text-sm leading-6">
    <Collapsible v-if="scope !== 'embedding'" v-model:open="parserOpen" as="section" class="ingestion-parser min-w-0">
      <div class="role-heading">
        <CollapsibleTrigger as-child>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            class="group min-w-0 justify-start px-0 font-semibold"
            aria-label="OCR / 文档解析设置"
          >
            <ChevronDown class="size-4 transition-transform group-data-[state=open]:rotate-180 motion-reduce:transition-none" aria-hidden="true" />
            OCR / 文档解析
          </Button>
        </CollapsibleTrigger>
        <component
          :is="initiallyExpanded ? Checkbox : Switch"
          :model-value="modelValue.parser.enabled"
          :disabled="disabled || scope === 'ocr'"
          aria-label="是否进行OCR"
          @update:model-value="setParser({ enabled: $event === true })"
        />
      </div>
      <p v-if="!parserOpen || !modelValue.parser.enabled || !parser" class="text-xs" :class="parserError ? 'text-warning' : 'text-muted-foreground'">
        {{ parserSummary }}
      </p>
      <p v-if="scope === 'all'" class="text-xs leading-6 text-muted-foreground">
        <template v-if="!modelValue.parser.enabled">仍在本机读取 PDF 文字层，扫描页留待补识别。</template>
        <template v-else-if="modelValue.parser.ocr_mode === 'force'">强制 OCR 会将选定页交给解析服务，包括已有文字的页面。</template>
        <template v-else>优先读取 PDF 文字层，仅将缺少可靠正文的选定页交给解析服务。</template>
      </p>
      <CollapsibleContent>
        <div v-if="modelValue.parser.enabled" class="business-fields mt-4 grid min-w-0 gap-4">
          <Field class="min-w-0">
            <FieldLabel :for="'parser-service-' + uid">解析模型</FieldLabel>
            <Select
              :model-value="modelValue.parser.model_id || 0"
              :disabled="disabled"
              @update:model-value="selectParser"
              @update:open="overlay('parser-service', $event)"
            >
              <SelectTrigger
                :id="'parser-service-' + uid"
                aria-label="解析模型"
                :aria-describedby="parserError ? 'parser-error-' + uid : undefined"
                class="w-full min-w-0"
              ><SelectValue /></SelectTrigger>
              <SelectContent class="import-modern max-w-[min(28rem,calc(100vw-2rem))]">
                <SelectItem :value="0">请选择解析模型</SelectItem>
                <SelectItem
                  v-if="modelValue.parser.model_id && !models.ocrServices.some(service => service.id === modelValue.parser.model_id)"
                  :value="modelValue.parser.model_id"
                  disabled
                >原模型不可用，请选择已保存模型</SelectItem>
                <SelectItem v-for="service in models.ocrServices" :key="service.id" :value="service.id" :disabled="!service.enabled" class="break-all">
                  {{ service.model }}{{ providerLabel(service.provider) ? ' · ' + providerLabel(service.provider) : '' }}{{ service.enabled ? '' : '（已停用）' }}
                </SelectItem>
              </SelectContent>
            </Select>
            <p v-if="parserError" :id="'parser-error-' + uid" class="text-xs text-warning" role="alert">{{ parserError }}</p>
          </Field>
          <div class="paired-fields">
            <Field class="min-w-0">
              <FieldLabel :for="'parser-mode-' + uid">OCR 模式</FieldLabel>
              <Select
                :model-value="modelValue.parser.ocr_mode"
                :disabled="disabled || !caps.supports_ocr_mode"
                @update:model-value="setParser({ ocr_mode: String($event) as ParserBusinessConfig['ocr_mode'] })"
                @update:open="overlay('parser-mode', $event)"
              >
                <SelectTrigger :id="'parser-mode-' + uid" class="w-full" aria-label="OCR模式"><SelectValue /></SelectTrigger>
                <SelectContent class="import-modern">
                  <SelectItem value="auto">自动</SelectItem>
                  <SelectItem value="force" :disabled="!caps.supported_ocr_modes?.includes('force')">强制 OCR</SelectItem>
                  <SelectItem value="off" :disabled="!caps.supported_ocr_modes?.includes('off')">不启用 OCR</SelectItem>
                </SelectContent>
              </Select>
            </Field>
            <Field class="min-w-0">
              <FieldLabel :for="'parser-language-' + uid">文档语言</FieldLabel>
              <Select
                :model-value="modelValue.parser.language"
                :disabled="disabled || !caps.supports_language"
                @update:model-value="setParser({ language: String($event) })"
                @update:open="overlay('parser-language', $event)"
              >
                <SelectTrigger :id="'parser-language-' + uid" class="w-full" aria-label="文档语言">
                  <SelectValue>{{ parser && !caps.supports_language ? '由服务自动识别' : languageLabels[modelValue.parser.language] || modelValue.parser.language }}</SelectValue>
                </SelectTrigger>
                <SelectContent class="import-modern">
                  <SelectItem v-for="language in languages" :key="language" :value="language">
                    {{ parser && !caps.supports_language ? '由服务自动识别' : languageLabels[language] || language }}
                  </SelectItem>
                </SelectContent>
              </Select>
            </Field>
          </div>
          <Field class="min-w-0">
            <FieldLabel :for="'parser-range-' + uid">处理范围</FieldLabel>
            <Select
              :model-value="modelValue.parser.page_range === null ? 'all' : 'custom'"
              :disabled="disabled"
              @update:model-value="setParser({ page_range: $event === 'all' ? null : '' })"
              @update:open="overlay('parser-range', $event)"
            >
              <SelectTrigger :id="'parser-range-' + uid" class="w-full" aria-label="处理范围"><SelectValue /></SelectTrigger>
              <SelectContent class="import-modern">
                <SelectItem value="all">全部页面</SelectItem>
                <SelectItem value="custom">指定页面</SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <Field v-if="modelValue.parser.page_range !== null" class="min-w-0">
            <FieldLabel :for="'parser-pages-' + uid">原文件页码</FieldLabel>
            <Input
              :id="'parser-pages-' + uid"
              :model-value="modelValue.parser.page_range"
              :disabled="disabled"
              placeholder="2,4-6"
              aria-label="原文件页码"
              @update:model-value="setParser({ page_range: String($event) })"
            />
            <p class="text-xs text-muted-foreground">各原件分别从第 1 页计数，向量化沿用选定范围。</p>
          </Field>
          <Collapsible v-model:open="advanced" class="min-w-0">
            <CollapsibleTrigger as-child>
              <Button type="button" size="sm" variant="ghost" class="justify-start px-0">
                <ChevronDown class="size-4" :class="{ 'rotate-180': advanced }" aria-hidden="true" />
                高级 OCR 设置
              </Button>
            </CollapsibleTrigger>
            <CollapsibleContent class="advanced-business grid min-w-0 gap-4 pt-4">
              <div class="flex flex-wrap gap-4">
                <label class="flex items-center gap-2">
                  <Checkbox
                    :model-value="modelValue.parser.enable_table"
                    :disabled="disabled || !caps.supports_table"
                    aria-label="表格识别"
                    @update:model-value="setParser({ enable_table: $event === true })"
                  />表格识别
                </label>
                <label class="flex items-center gap-2">
                  <Checkbox
                    :model-value="modelValue.parser.enable_formula"
                    :disabled="disabled || !caps.supports_formula"
                    aria-label="公式识别"
                    @update:model-value="setParser({ enable_formula: $event === true })"
                  />公式识别
                </label>
              </div>
              <p v-if="parser && (!caps.supports_table || !caps.supports_formula)" class="text-xs text-muted-foreground">
                此服务对{{ !caps.supports_table ? '表格' : '' }}{{ !caps.supports_table && !caps.supports_formula ? '／' : '' }}{{ !caps.supports_formula ? '公式' : '' }}识别不提供独立开关，使用服务内置行为。
              </p>
              <Field class="min-w-0">
                <FieldLabel :for="'parser-chunk-' + uid">解析调用分片</FieldLabel>
                <Select
                  :model-value="modelValue.parser.request_chunking.mode"
                  :disabled="disabled"
                  @update:model-value="setRequestMode"
                  @update:open="overlay('parser-chunk', $event)"
                >
                  <SelectTrigger :id="'parser-chunk-' + uid" class="w-full" aria-label="调用分片"><SelectValue /></SelectTrigger>
                  <SelectContent class="import-modern">
                    <SelectItem value="auto">自动</SelectItem>
                    <SelectItem value="custom">自定义</SelectItem>
                  </SelectContent>
                </Select>
                <p v-if="parser?.protocol === 'paddleocr-api'" class="text-xs text-muted-foreground">
                  页数为上限。多页 PDF 分片控制在 8 MiB 内，单页按服务上限处理。
                </p>
                <p v-else class="text-xs text-muted-foreground">{{ maximumPages === 1 ? '此服务逐页识别，请选择自动或每片 1 页。' : '按服务页数和大小限制拆片，不重叠页面。' }}</p>
              </Field>
              <Field v-if="modelValue.parser.request_chunking.mode === 'custom'" class="min-w-0">
                <FieldLabel :for="'parser-count-' + uid">每片页数</FieldLabel>
                <Input
                  :id="'parser-count-' + uid"
                  type="number"
                  min="1"
                  :max="maximumPages"
                  :model-value="modelValue.parser.request_chunking.pages_per_chunk ?? ''"
                  :disabled="disabled"
                  aria-label="每片页数"
                  @update:model-value="setParser({ request_chunking: { mode: 'custom', pages_per_chunk: Number($event) || null } })"
                />
              </Field>
            </CollapsibleContent>
          </Collapsible>
        </div>
      </CollapsibleContent>
    </Collapsible>

    <Collapsible
      v-if="scope !== 'ocr'"
      v-model:open="embeddingOpen"
      as="section"
      class="ingestion-embedding min-w-0"
      :class="{ 'border-t border-border pt-6': scope === 'all' }"
    >
      <div class="role-heading">
        <CollapsibleTrigger as-child>
          <Button type="button" variant="ghost" size="sm" class="group justify-start px-0 font-semibold" aria-label="向量化设置">
            <ChevronDown class="size-4 transition-transform group-data-[state=open]:rotate-180 motion-reduce:transition-none" aria-hidden="true" />
            向量化
          </Button>
        </CollapsibleTrigger>
        <component
          :is="initiallyExpanded ? Checkbox : Switch"
          :model-value="modelValue.embedding.enabled"
          :disabled="disabled || scope === 'embedding'"
          aria-label="是否向量化"
          @update:model-value="setEmbedding({ enabled: $event === true })"
        />
      </div>
      <p v-if="!embeddingOpen || !modelValue.embedding.enabled || !embedding" class="text-xs" :class="embeddingError ? 'text-warning' : 'text-muted-foreground'">
        {{ embeddingSummary }}
      </p>
      <CollapsibleContent>
        <div v-if="modelValue.embedding.enabled" class="business-fields mt-4 grid min-w-0 gap-4">
          <Field class="min-w-0">
            <FieldLabel :for="'vector-service-' + uid">向量模型</FieldLabel>
            <Select
              :model-value="modelValue.embedding.model_id || 0"
              :disabled="disabled"
              @update:model-value="selectEmbedding"
              @update:open="overlay('vector-service', $event)"
            >
              <SelectTrigger
                :id="'vector-service-' + uid"
                class="w-full min-w-0"
                aria-label="向量模型"
                :aria-describedby="embeddingError ? 'embedding-error-' + uid : undefined"
              ><SelectValue /></SelectTrigger>
              <SelectContent class="import-modern max-w-[min(28rem,calc(100vw-2rem))]">
                <SelectItem :value="0">请选择向量模型</SelectItem>
                <SelectItem
                  v-if="modelValue.embedding.model_id && !models.embeddingServices.some(service => service.id === modelValue.embedding.model_id)"
                  :value="modelValue.embedding.model_id"
                  disabled
                >原模型不可用，请选择已保存模型</SelectItem>
                <SelectItem v-for="service in models.embeddingServices" :key="service.id" :value="service.id" :disabled="!service.enabled" class="break-all">
                  {{ service.model }}{{ providerLabel(service.provider) ? ' · ' + providerLabel(service.provider) : '' }}{{ service.enabled ? '' : '（已停用）' }}
                </SelectItem>
              </SelectContent>
            </Select>
            <p v-if="embeddingError" :id="'embedding-error-' + uid" class="text-xs text-warning" role="alert">{{ embeddingError }}</p>
          </Field>
          <div class="paired-fields">
            <Field class="min-w-0">
              <FieldLabel :for="'vector-dimension-' + uid">向量维度</FieldLabel>
              <Select
                :model-value="String(modelValue.embedding.dimension || 'none')"
                :disabled="disabled || !dimensions.length"
                @update:model-value="setEmbedding({ dimension: Number($event) || null })"
                @update:open="overlay('vector-dimension', $event)"
              >
                <SelectTrigger :id="'vector-dimension-' + uid" class="w-full" aria-label="业务向量维度"><SelectValue /></SelectTrigger>
                <SelectContent class="import-modern">
                  <SelectItem value="none">请选择维度</SelectItem>
                  <SelectItem v-if="modelValue.embedding.dimension && !dimensions.includes(modelValue.embedding.dimension)" :value="String(modelValue.embedding.dimension)" disabled>原维度已不受支持</SelectItem>
                  <SelectItem v-for="dimension in dimensions" :key="dimension" :value="String(dimension)">{{ dimension }}</SelectItem>
                </SelectContent>
              </Select>
              <p v-if="!dimensions.length" class="text-xs text-muted-foreground">请在设置页测试模型，确认实际维度。</p>
            </Field>
            <Field class="min-w-0">
              <FieldLabel :for="'vector-chunk-' + uid">文本切块</FieldLabel>
              <Select
                :model-value="chunk.mode"
                :disabled="disabled"
                @update:model-value="textMode"
                @update:open="overlay('vector-chunk', $event)"
              >
                <SelectTrigger :id="'vector-chunk-' + uid" class="w-full" aria-label="文本切块"><SelectValue /></SelectTrigger>
                <SelectContent class="import-modern">
                  <SelectItem value="auto">自动</SelectItem>
                  <SelectItem value="balanced">均衡（800 / 100）</SelectItem>
                  <SelectItem value="structured">按结构细分</SelectItem>
                  <SelectItem value="custom">自定义</SelectItem>
                </SelectContent>
              </Select>
            </Field>
          </div>
          <p v-if="chunk.mode === 'structured'" class="text-xs text-muted-foreground">
            优先按段落和版面线索切分。结构不清或段落过长时，采用下方窗口和重叠大小。细分不修改正文。
            <template v-if="scope === 'all'">新建的细分空间需在向量检索中手动切换。</template>
          </p>
          <div v-if="chunk.mode === 'custom' || chunk.mode === 'structured'" class="paired-fields">
            <Field v-for="part in (['size', 'overlap'] as const)" :key="part" class="min-w-0">
              <FieldLabel :for="part + uid">{{ part === 'size' ? '切块大小（字符）' : '重叠大小（字符）' }}</FieldLabel>
              <Input
                :id="part + uid"
                type="number"
                :min="part === 'size' ? 1 : 0"
                :model-value="chunk[part]"
                :disabled="disabled"
                :aria-label="part === 'size' ? '文本切块大小' : '文本重叠大小'"
                @update:model-value="setEmbedding({ text_chunking: { ...chunk, [part]: Number($event) } })"
              />
            </Field>
          </div>
          <p v-else class="text-xs text-muted-foreground" aria-label="文本切块预览">
            {{ chunk.mode === 'auto' ? '自动预览' : '均衡设置' }}：切块 {{ chunk.mode === 'auto' ? auto.size : 800 }} 字符，重叠 {{ chunk.mode === 'auto' ? auto.overlap : 100 }} 字符。
          </p>
          <p class="text-xs text-muted-foreground">
            按模型输入能力安全拆分，不截断正文。{{ chunk.mode === 'structured' ? '按页细分，保留原页定位。' : '仅连续选中页可以跨页切块。' }}
          </p>
          <p v-if="embedding && !embeddingError" class="text-xs leading-6 wrap-anywhere text-muted-foreground">
            向量服务 {{ embedding.name }} 只接收所选范围内的正文。空白页和未识别页不发送。
            <template v-if="scope === 'all'">向量生成中断后，已入库正文保留，可从任务历史继续。</template>
          </p>
        </div>
      </CollapsibleContent>
    </Collapsible>
    <Button type="button" variant="link" class="manage-services max-w-full justify-start whitespace-normal px-0" @click="emit('manage')">
      <Settings2 class="size-4" aria-hidden="true" />去设置管理模型服务
    </Button>
  </div>
</template>

<style scoped>
.ingestion-options { container: ingestion / inline-size; overflow-wrap: anywhere; }
.role-heading { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
.paired-fields { display: grid; grid-template-columns: minmax(0, 1fr); gap: 16px; align-items: start; }
@container ingestion (min-width: 640px) {
  .paired-fields { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
