<script setup lang="ts">
import { Button } from '@/components/ui/button'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useId, watch } from 'vue'
import { Checkbox } from '@/components/ui/checkbox'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Field, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { suppressNativeViews } from '../nativeViews'
import { ChevronDown, FileUp, RefreshCw, Plus } from '@lucide/vue'
import type { ProcessingModel, ProcessingProfile, ProcessingRole, TaskSnapshot } from '../../electron/contracts'
import { createCloudModel, createCloudProfile, rolePaused, useModelStore } from '../stores/legacyModels'
import { useImportSessionStore } from '../stores/importSession'
import { useLibraryStore } from '../stores/library'

const props = defineProps<{ task: TaskSnapshot; disabled: boolean }>()
const emit = defineEmits<{ close: []; snapshot: [TaskSnapshot] }>()
const models = useModelStore(),
  session = useImportSessionStore(),
  library = useLibraryStore()
const roles: ProcessingRole[] = ['vision', 'embedding']
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value))
const draft = ref<ProcessingProfile>(createCloudProfile()),
  isNew = ref(true)
const keys = ref({ vision: '', embedding: '' }),
  clearKeys = ref({ vision: false, embedding: false })
const busy = ref(false),
  error = ref(''),
  reloading = ref(false)
const disabledRoles: Partial<Record<ProcessingRole, ProcessingModel>> = {}
const testProfileId = computed(() =>
  typeof props.task.result?.profile_id === 'string' ? props.task.result.profile_id : '',
)
const testMatchesDraft = computed(
  () => props.task.kind === 'model-test' && !!testProfileId.value && testProfileId.value === draft.value.id,
)
const testedEmbedding = computed(() => (testMatchesDraft.value ? props.task.result?.embedding : undefined))
const unboundTestLabel = computed(() =>
  ['done', 'failed', 'partial', 'cancelled'].includes(props.task.state)
    ? '旧测试信息（配置未知，未关联当前表单）'
    : '测试进度（尚未返回配置标识）',
)
const basic: Record<ProcessingRole, string[]> = {
  vision: ['name', 'provider', 'base_url', 'api_key', 'model', 'timeout', 'retries', 'concurrency'],
  embedding: ['provider', 'api_key', 'base_url', 'model', 'dim'],
}
const labels: Record<string, string> = {
  name: '配置名称',
  provider: '服务商',
  base_url: 'Base URL',
  api_key: 'API Key',
  model: '模型',
  timeout: '超时（秒）',
  retries: '额外重试次数',
  concurrency: '请求并发',
  dim: '向量维度',
  key_env: '密钥环境变量',
  max_tokens: '模型输入上限（tokens）',
  batch_size: '每次请求最多分块数',
  query_prefix: '查询文本前缀',
  document_prefix: '文档文本前缀',
  model_revision: '模型版本',
  render_dpi: 'PDF渲染DPI',
  chunk_pages: 'PDF每块最多页数',
  chunk_mb: 'PDF每块最多大小（MB）',
  temperature: '采样温度',
}
const numeric = new Set([
  'timeout',
  'retries',
  'concurrency',
  'dim',
  'max_tokens',
  'batch_size',
  'render_dpi',
  'chunk_pages',
  'chunk_mb',
  'temperature',
])
const limits: Record<string, { min: number; max?: number }> = {
  timeout: { min: 1, max: 600 },
  retries: { min: 0, max: 3 },
  concurrency: { min: 1, max: 32 },
  dim: { min: 1, max: 8192 },
  max_tokens: { min: 32, max: 32768 },
  batch_size: { min: 1, max: 64 },
  render_dpi: { min: 72, max: 400 },
  chunk_pages: { min: 1, max: 200 },
  chunk_mb: { min: 1, max: 200 },
  temperature: { min: 0, max: 2 },
}
watch(
  () => models.current,
  (profile) => {
    if (reloading.value) return
    if (profile) {
      draft.value = clone(profile)
      isNew.value = false
    } else if (!isNew.value) {
      draft.value = createCloudProfile()
      isNew.value = true
    }
    resetSecrets()
    for (const role of roles) delete disabledRoles[role]
  },
  { immediate: true },
)

const blocked = computed(() => props.disabled || busy.value)
const editable = (role: ProcessingRole) => !rolePaused(draft.value, role)
const hasCloud = computed(() => roles.some((role) => !!draft.value[role] && editable(role)))
const allPaused = computed(() => roles.some((role) => !!draft.value[role]) && !hasCloud.value)
const canSave = computed(() => !blocked.value && !!window.shiliao?.models && hasCloud.value)
function resetSecrets() {
  keys.value = { vision: '', embedding: '' }
  clearKeys.value = { vision: false, embedding: false }
}
function newProfile() {
  draft.value = createCloudProfile()
  isNew.value = true
  error.value = ''
  resetSecrets()
  for (const role of roles) delete disabledRoles[role]
}
const reason = 'model-profile-' + useId()
onMounted(() => suppressNativeViews(true, reason))
onBeforeUnmount(() => suppressNativeViews(false, reason))

function chooseProfile(id: string) {
  if (id === 'new') newProfile()
  else {
    const profile = models.profiles.find((item) => `profile:${item.id}` === id)
    if (profile) {
      draft.value = clone(profile)
      isNew.value = false
      resetSecrets()
      error.value = ''
      for (const role of roles) delete disabledRoles[role]
    }
  }
}
function fieldName(field: string) {
  return field.replace(/^options\./, '')
}
function label(field: string) {
  return labels[fieldName(field)] || fieldName(field)
}
function ariaField(role: ProcessingRole, field: string) {
  if (field === 'api_key') return role + '密钥'
  if (field === 'dim') return '向量维度'
  return role + label(field)
}
function value(role: ProcessingRole, field: string): unknown {
  if (field === 'name') return draft.value.name
  const model = draft.value[role]
  return field.startsWith('options.') ? model?.options?.[fieldName(field)] : model?.[field]
}
function text(value: unknown) {
  return value === undefined || value === null ? '' : String(value)
}
function setField(role: ProcessingRole, field: string, raw: string | number) {
  const input = String(raw)
  if (field === 'name') {
    draft.value.name = input
    return
  }
  const model = draft.value[role]
  if (!model || !editable(role)) return
  const target = field.startsWith('options.') ? (model.options ||= {}) : model
  const name = fieldName(field)
  if (input === '') delete target[name]
  else target[name] = numeric.has(name) ? Number(input) : input
}
function fieldDisabled(role: ProcessingRole, field: string) {
  return blocked.value || (field === 'name' ? !hasCloud.value : !draft.value[role] || !editable(role))
}
function keyPlaceholder(role: ProcessingRole) {
  if (clearKeys.value[role]) return '保存后清除密钥'
  return draft.value.key_set?.[role] || draft.value[role]?.key_ref || draft.value[role]?.key_env
    ? '已保存；留空保留原密钥'
    : '填写 API Key；也可在高级设置指定环境变量'
}
function clearKey(role: ProcessingRole, checked: boolean) {
  clearKeys.value[role] = checked
  if (clearKeys.value[role]) keys.value[role] = ''
}
function enableRole(role: ProcessingRole, enabled: boolean) {
  if (!editable(role)) return
  if (enabled) draft.value[role] = disabledRoles[role] ? clone(disabledRoles[role]!) : createCloudModel(role)
  else {
    if (draft.value[role]) disabledRoles[role] = clone(draft.value[role]!)
    delete draft.value[role]
    keys.value[role] = ''
    clearKeys.value[role] = false
    if (role === 'embedding') draft.value.vectorize = false
  }
}
function advancedFields(role: ProcessingRole) {
  const fields =
    role === 'vision'
      ? ['key_env', 'render_dpi', 'chunk_pages', 'chunk_mb', 'model_revision']
      : [
          'key_env',
          'timeout',
          'retries',
          'concurrency',
          'max_tokens',
          'batch_size',
          'query_prefix',
          'document_prefix',
          'model_revision',
        ]
  const adapter = draft.value[role]?.adapter
  const options = adapter ? models.descriptors[adapter]?.options || [] : []
  return [
    ...fields,
    ...options.filter((name) => ['temperature', 'max_tokens'].includes(name)).map((name) => 'options.' + name),
  ]
}
function emptyRole(role: ProcessingRole, model: ProcessingModel) {
  return (
    ![model.provider, model.base_url, model.model, model.key_ref, model.key_env, keys.value[role]].some(
      (item) => !!text(item).trim(),
    ) &&
    (role !== 'embedding' || model.dim === undefined)
  )
}
function validateRole(role: ProcessingRole, model: ProcessingModel) {
  const title = role === 'vision' ? 'OCR' : '向量化'
  for (const field of ['provider', 'base_url', 'model'])
    if (!text(model[field]).trim()) throw new Error(title + '请填写' + label(field) + '。')
  if (role === 'vision' && !draft.value.name.trim()) throw new Error('OCR 请填写配置名称。')
  if (
    role === 'embedding' &&
    (!Number.isInteger(model.dim) || Number(model.dim) < 1 || Number(model.dim) > 8192)
  )
    throw new Error('请填写模型实际向量维度（1–8192）。')
  if (clearKeys.value[role] && keys.value[role]) throw new Error('清除密钥与填写新密钥不能同时进行。')
}
async function guard(action: () => Promise<unknown>) {
  if (blocked.value) return
  busy.value = true
  error.value = ''
  try {
    await action()
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    busy.value = false
  }
}
async function save(use = false) {
  if (!window.shiliao?.models) return null
  if (allPaused.value) throw new Error('此配置已暂停，请新增云端配置。')
  const clean = clone(draft.value)
  for (const role of roles) {
    const model = clean[role]
    if (!model || !editable(role)) continue
    if (emptyRole(role, model)) delete clean[role]
    else validateRole(role, model)
  }
  const activeRoles = roles.filter((role) => !!clean[role] && editable(role))
  if (!activeRoles.length) throw new Error('请先填写 OCR 或向量化的云端配置。')
  if (clean.vectorize && !clean.embedding) throw new Error('正文向量化需要配置向量化模型。')
  if (!clean.name.trim())
    clean.name =
      [clean.embedding?.provider, clean.embedding?.model].filter(Boolean).join(' / ').slice(0, 100) ||
      '云端向量配置'
  for (const key of [
    'revision',
    'file_revision',
    'source_path',
    'remote',
    'role_remote',
    'role_paused',
    'paused',
    'key_set',
    'available',
    'message',
    'profile_metadata',
  ])
    delete clean[key]
  const activeKeys = Object.fromEntries(activeRoles.map((role) => [role, keys.value[role]]))
  const clear = activeRoles.filter((role) => clearKeys.value[role])
  const saved = await window.shiliao.models.save(
    clean,
    activeKeys,
    isNew.value ? undefined : draft.value.file_revision,
    clear,
  )
  models.accept(saved, use)
  draft.value = clone(saved)
  isNew.value = false
  if (use && library.ready) await window.shiliao.models.select(library.value.generation, saved.id)
  resetSecrets()
  return saved
}
async function saveAndUse() {
  await guard(async () => {
    if (await save(true)) {
      session.engine = 'profile'
      emit('close')
    }
  })
}
async function test(role: ProcessingRole) {
  await guard(async () => {
    if (!draft.value[role] || !editable(role) || emptyRole(role, draft.value[role]!))
      throw new Error('请先填写要测试的云端模型。')
    const saved = await save()
    if (!saved) return
    emit('snapshot', await window.shiliao!.models!.test(saved.id, role))
  })
}
async function importConfig() {
  await guard(async () => {
    const profile = await window.shiliao!.models!.importConfig()
    if (profile) {
      models.accept(profile, false)
      draft.value = clone(profile)
      isNew.value = false
      resetSecrets()
      for (const role of roles) delete disabledRoles[role]
    }
  })
}
async function reload() {
  const previewId = draft.value.id,
    wasNew = isNew.value
  const activeId = session.profileId,
    generation = library.value.generation
  await guard(async () => {
    reloading.value = true
    try {
      await models.reload()
      if (generation !== library.value.generation) return
      session.profileId = activeId
      await nextTick()
      if (!models.loaded || wasNew) return
      const refreshed = models.profiles.find((profile) => profile.id === previewId)
      resetSecrets()
      for (const role of roles) delete disabledRoles[role]
      if (!refreshed) {
        draft.value = createCloudProfile()
        isNew.value = true
        throw new Error('预览配置 ' + previewId + ' 已不存在或无法读取，已切换到新的云端草稿。')
      }
      draft.value = clone(refreshed)
      isNew.value = false
    } finally {
      reloading.value = false
    }
  })
}
</script>

<template>
  <Dialog :open="true" @update:open="!$event && !busy && emit('close')">
    <DialogContent
      class="model-settings-dialog import-modern flex min-w-0 max-w-2xl flex-col"
      :show-close-button="!busy"
    >
      <DialogHeader class="shrink-0">
        <DialogTitle>导入设置</DialogTitle>
        <DialogDescription>管理旧版云端配置。测试会先保存配置，再向填写的地址发送合成样本。</DialogDescription>
      </DialogHeader>
      <div
        class="profile-body grid min-h-0 min-w-0 gap-6 overflow-y-auto wrap-anywhere p-2 -mx-2 text-sm leading-6"
      >
        <div v-if="models.errors.length" role="status" class="grid gap-2 text-destructive">
          <p v-for="problem in models.errors" :key="problem.source_path">
            {{ problem.source_path }} · {{ problem.message }}
          </p>
        </div>
        <div class="grid min-w-0 gap-4">
          <Field>
            <FieldLabel :for="reason + '-engine'">当前处理方式</FieldLabel>
            <Select v-model="session.engine" :disabled="blocked">
              <SelectTrigger :id="reason + '-engine'" class="w-full" aria-label="当前处理方式"
                ><SelectValue
              /></SelectTrigger>
              <SelectContent class="import-modern">
                <SelectItem value="profile">云端模型配置</SelectItem>
                <SelectItem value="store">仅入库、不 OCR</SelectItem>
                <SelectItem value="text">文本直接入库</SelectItem>
                <SelectItem v-if="session.engine === 'cpu'" value="cpu" disabled>本地模型已暂停</SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <Field>
            <FieldLabel :for="reason + '-profile'">模型配置</FieldLabel>
            <Select
              :model-value="isNew ? 'new' : 'profile:' + draft.id"
              :disabled="blocked"
              @update:model-value="(value) => chooseProfile(String(value))"
            >
              <SelectTrigger :id="reason + '-profile'" class="w-full" aria-label="模型配置"
                ><SelectValue
              /></SelectTrigger>
              <SelectContent class="import-modern">
                <SelectItem value="new">新配置草稿</SelectItem>
                <SelectItem
                  v-if="
                    session.profileId && !models.profiles.some((profile) => profile.id === session.profileId)
                  "
                  :value="'profile:' + session.profileId"
                  disabled
                  >当前引用无法读取</SelectItem
                >
                <SelectItem
                  v-for="profile in models.profiles"
                  :key="profile.id"
                  :value="'profile:' + profile.id"
                >
                  {{ profile.name
                  }}{{ roles.some((role) => rolePaused(profile, role)) ? '（含已暂停能力）' : '' }}
                </SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <div class="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" :disabled="blocked" @click="newProfile"
              ><Plus class="size-4" aria-hidden="true" />新增云端配置</Button
            >
            <Button size="sm" variant="outline" :disabled="blocked" @click="importConfig"
              ><FileUp class="size-4" aria-hidden="true" />读取配置文件…</Button
            >
            <Button size="sm" variant="outline" :disabled="blocked" @click="reload"
              ><RefreshCw class="size-4" aria-hidden="true" />重载配置</Button
            >
          </div>
        </div>
        <p v-if="allPaused" role="status" class="text-warning">
          本地模型已暂停，旧协议配置只读。请新增云端配置。
        </p>
        <section v-for="role in roles" :key="role" class="grid min-w-0 gap-4 border-t pt-4">
          <h3 class="text-base font-semibold leading-6">{{ role === 'vision' ? '云端 OCR' : '云端向量化' }}</h3>
          <p v-if="rolePaused(draft, role)" class="text-warning" role="status">
            此能力已暂停，原有配置保持只读。
          </p>
          <div class="profile-fields" :data-testid="role + '-basic'">
            <Field v-for="field in basic[role]" :key="field">
              <FieldLabel :for="reason + role + field">{{ label(field) }}</FieldLabel>
              <Input
                v-if="field === 'api_key'"
                :id="reason + role + field"
                v-model="keys[role]"
                type="password"
                autocomplete="new-password"
                :aria-label="ariaField(role, field)"
                :disabled="fieldDisabled(role, field) || clearKeys[role]"
                :placeholder="keyPlaceholder(role)"
              />
              <Input
                v-else
                :id="reason + role + field"
                :type="numeric.has(field) ? 'number' : 'text'"
                :model-value="text(value(role, field))"
                :min="limits[field]?.min"
                :max="limits[field]?.max"
                :aria-label="ariaField(role, field)"
                :disabled="fieldDisabled(role, field)"
                @update:model-value="setField(role, field, $event)"
              />
            </Field>
          </div>
          <p class="text-xs text-muted-foreground">API Key 留空保留已保存密钥。可在高级设置中明确清除。</p>
          <Collapsible v-slot="{ open }" :data-testid="role + '-advanced'">
            <CollapsibleTrigger as-child>
              <Button size="sm" variant="ghost"
                >高级设置<ChevronDown class="size-4" :class="{ 'rotate-180': open }" aria-hidden="true"
              /></Button>
            </CollapsibleTrigger>
            <CollapsibleContent class="grid min-w-0 gap-4 pt-4">
              <p>OpenAI Compatible 协议</p>
              <label class="flex items-center gap-2">
                <Checkbox
                  :model-value="!!draft[role]"
                  :disabled="blocked || !editable(role)"
                  :aria-label="role + '启用配置'"
                  @update:model-value="enableRole(role, $event === true)"
                />启用{{ role === 'vision' ? 'OCR' : '向量化' }}角色
              </label>
              <template v-if="draft[role] && editable(role)">
                <label class="flex items-center gap-2">
                  <Checkbox
                    :model-value="clearKeys[role]"
                    :disabled="blocked"
                    :aria-label="role + '清除密钥'"
                    @update:model-value="clearKey(role, $event === true)"
                  />保存时清除该角色密钥及密钥环境变量
                </label>
                <div class="profile-fields">
                  <Field v-for="field in advancedFields(role)" :key="field">
                    <FieldLabel :for="reason + role + field">{{ label(field) }}</FieldLabel>
                    <Input
                      :id="reason + role + field"
                      :type="numeric.has(fieldName(field)) ? 'number' : 'text'"
                      step="any"
                      :model-value="text(value(role, field))"
                      :min="limits[fieldName(field)]?.min"
                      :max="limits[fieldName(field)]?.max"
                      :aria-label="ariaField(role, field)"
                      :disabled="blocked || (field === 'key_env' && clearKeys[role])"
                      @update:model-value="setField(role, field, $event)"
                    />
                  </Field>
                </div>
                <label v-if="role === 'embedding'" class="flex items-center gap-2">
                  <Checkbox
                    v-model="draft.vectorize"
                    :disabled="blocked"
                    aria-label="正文成功入库后向量化（默认关闭）"
                  />正文成功入库后向量化（默认关闭）
                </label>
              </template>
            </CollapsibleContent>
          </Collapsible>
          <Button
            variant="outline"
            class="justify-self-start"
            :disabled="!canSave || !draft[role] || !editable(role) || library.active"
            @click="test(role)"
            >测试{{ role === 'vision' ? 'OCR' : '嵌入' }}（合成样本）</Button
          >
        </section>
        <Collapsible v-slot="{ open }" class="model-file-info border-t pt-4">
          <CollapsibleTrigger as-child>
            <Button size="sm" variant="ghost"
              >配置文件信息<ChevronDown class="size-4" :class="{ 'rotate-180': open }" aria-hidden="true"
            /></Button>
          </CollapsibleTrigger>
          <CollapsibleContent>
            <dl class="mt-4 grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-2">
              <dt>配置 ID</dt>
              <dd class="m-0">{{ draft.id }}</dd>
              <dt>配置文件</dt>
              <dd class="m-0">{{ draft.source_path || '保存后生成用户级 TOML 文件' }}</dd>
              <dt>配置规范</dt>
              <dd class="m-0">TOML · schema {{ draft.schema_version || 2 }}</dd>
              <template v-if="draft.file_revision">
                <dt>文件修订</dt>
                <dd class="m-0">
                  <code>{{ draft.file_revision }}</code>
                </dd>
              </template>
            </dl>
          </CollapsibleContent>
        </Collapsible>
        <p v-if="testMatchesDraft" role="status" class="model-test-state rounded-lg bg-info-soft p-4">
          <strong>上次已保存配置测试（{{ testProfileId }}）</strong> {{ task.message }}
          <span v-if="task.state === 'done' && task.result?.synthetic_only"> · 合成样本协议通过</span>
          <span v-if="testedEmbedding">
            · 实际向量维度：{{ testedEmbedding.actual_dim ?? testedEmbedding.dim ?? '未返回' }} ·
            配置向量维度：{{
              testedEmbedding.configured_dim ??
              testedEmbedding.expected_dim ??
              testedEmbedding.expected ??
              '未返回'
            }}</span
          >
          <span v-if="task.error" class="text-destructive">{{ task.error }}</span>
        </p>
        <p v-else-if="task.kind === 'model-test' && !testProfileId" class="model-test-unbound">
          {{ unboundTestLabel }} · {{ task.title || task.message }}
        </p>
      </div>
      <DialogFooter class="shrink-0 flex-wrap">
        <p
          v-if="error || models.error"
          class="max-h-24 w-full overflow-y-auto wrap-anywhere text-sm text-destructive"
          role="alert"
        >
          {{ error || models.error }}
        </p>
        <Button variant="outline" :disabled="busy" @click="emit('close')">完成</Button>
        <Button :disabled="!canSave" @click="saveAndUse">保存并使用</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

<style scoped>
.profile-body {
  grid-template-columns: minmax(0, 1fr);
}
.profile-fields {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(240px, 100%), 1fr));
  gap: 16px;
}
</style>
