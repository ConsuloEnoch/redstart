<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { AlertCircle, ChevronDown, CircleCheck, CircleHelp, CircleX, Plus, RefreshCw, X } from '@lucide/vue'
import { Alert, AlertDescription } from '@/components/ui/alert'
import {
  AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Field, FieldError, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import {
  Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectTrigger, SelectValue,
} from '@/components/ui/select'
import { Separator } from '@/components/ui/separator'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { Textarea } from '@/components/ui/textarea'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { useSettingsOverlay } from './useSettingsOverlay'
import {
  badgeClasses, groupModelPlatforms, savedServiceDimension, serviceRoleHint, serviceTestBadge,
} from './modelServiceStatus'
import type { ModelCapabilities, ModelService, ModelServiceInput, ModelServiceType, TaskSnapshot } from '../../electron/contracts'
import {
  bailianNativeEndpointFix, createServiceDraft, isBailianProtocol, modelCandidates, modelPlatforms, platformKey, providerLabel,
  protocolLabels, serviceInput, serviceTypeLabels, supportsBailianDirect, supportsMineruDirect, useModelStore,
} from '../stores/models'

const props = defineProps<{ task: TaskSnapshot; connected: boolean }>()
const emit = defineEmits<{ snapshot: [TaskSnapshot] }>()
const models = useModelStore()
interface EditorDraft extends ModelServiceInput {
  revision?: string; file_revision?: string; source_path?: string; key_set?: boolean
  credential_present?: boolean; capabilities?: ModelCapabilities; read_only?: boolean; paused?: boolean
}
type FieldErrorMap = Partial<Record<'platform' | 'model' | 'app_id' | 'base_url' | 'api_key' | 'budget', string>>

const draft = ref<EditorDraft>(createServiceDraft()), apiKey = ref(''), clearKey = ref(false)
const error = ref(''), message = ref(''), busy = ref(false)
const fieldErrors = ref<FieldErrorMap>({})
const inputLimit = ref('')
const compatibleEmbedding = computed(() => draft.value.type === 'embedding' && draft.value.protocol === 'openai-compatible')
const prefixFields = [
  { key: 'query_prefix', label: '查询指令前缀' },
  { key: 'document_prefix', label: '正文前缀' },
] as const
function prefixValue(key: 'query_prefix' | 'document_prefix') {
  const legacy = current.value?.legacy as { parameters?: Record<string, string> } | undefined
  return draft.value[key] ?? legacy?.parameters?.[key] ?? ''
}
const editorOpen = ref(false)
const discardOpen = ref(false)
const initialNewSnapshot = ref('')
const editorForm = ref<HTMLFormElement>()
const catalogue = ref<HTMLElement>()
const candidatePicker = ref<HTMLElement>()
const modelInput = computed(() => candidatePicker.value?.querySelector('input'))
const advanced = ref(false)
const removing = ref<ModelService>()
const filterType = ref<'all' | ModelServiceType>('all')
const searchQuery = ref('')
const overlay = useSettingsOverlay()
const typeChoices = [
  { id: 'ocr', label: '文档解析 / OCR' },
  { id: 'embedding', label: '向量模型' },
  { id: 'multimodal_embedding', label: '多模态向量' },
  { id: 'rerank', label: '重排模型' },
  { id: 'llm', label: '大语言模型（LLM）' },
] as const
const candidatesOpen = ref(false), candidateQuery = ref(''), activeCandidate = ref(-1)
const automaticBaseUrl = ref<string | null>(null)
const platformProviders: Record<string, string> = {
  'paddleocr-api': '百度 AI Studio', 'mineru-api': 'MinerU', dashscope: '阿里云百炼', 'dashscope-ocr': '阿里云百炼',
}
const officialParserUrls: Record<string, string> = {
  'paddleocr-api': 'https://paddleocr.aistudio-app.com',
  'mineru-api': 'https://mineru.net/api/v4',
}
let returnFocus: HTMLElement | null = null
const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value))
const blocked = computed(() => busy.value || !props.connected)
const formBlocked = computed(() => blocked.value || draft.value.read_only === true || draft.value.paused === true)
const services = computed(() => models.services.filter(service => !service.archived))
const filteredServices = computed(() => {
  const q = searchQuery.value.trim().toLocaleLowerCase()
  return services.value.filter(service => {
    if (filterType.value !== 'all' && service.type !== filterType.value) return false
    if (!q) return true
    const haystack = [service.model, service.name, service.provider, providerLabel(service.provider), serviceTypeLabels[service.type]]
      .filter(Boolean).join(' ').toLocaleLowerCase()
    return haystack.includes(q)
  })
})
const hasActiveFilters = computed(() => filterType.value !== 'all' || searchQuery.value.trim() !== '')
function clearFilters() {
  filterType.value = 'all'
  searchQuery.value = ''
}
const readOnly = computed(() => draft.value.read_only === true || draft.value.paused === true)
const hasSavedKey = computed(() => !!(draft.value.key_set || draft.value.credential_present))
const dialogTitle = computed(() => readOnly.value ? '查看模型' : draft.value.id ? '编辑模型' : '新增模型')
const platforms = computed(() => modelPlatforms(models.presets, draft.value.type))
const platformGroups = computed(() => groupModelPlatforms(models.presets, draft.value.type))
function editorPlatform(service: ModelServiceInput) {
  const key = platformKey(service)
  return platforms.value.has(key) ? key : service.protocol || ''
}
const platform = computed(() => editorPlatform(draft.value))
const platformPreset = computed(() => platforms.value.get(platform.value)?.preset)
const auxiliary = computed(() => ['multimodal_embedding', 'rerank'].includes(draft.value.type))
const presetHint = computed(() => {
  if (draft.value.protocol === 'deepseek-ocr') return '此接口用识别用途代替模型 ID。text_recognition 提取正文，rich_layout_recognition 保留版面标记。'
  if (platformPreset.value?.hint) return platformPreset.value.hint
  if (platformPreset.value?.provider === '火山方舟') return '请核对账号已开通的型号，也可填写控制台的 ep- 接入点 ID。'
  if (draft.value.protocol === 'openai-compatible' && draft.value.type === 'ocr' && /paddleocr-vl/i.test(draft.value.model))
    return '此服务逐页识别图片，不包含飞桨官方版面分析。多栏文档建议先检查阅读顺序。'
  return ''
})
const bailian = computed(() => isBailianProtocol(draft.value.protocol))
const candidates = computed(() => modelCandidates(models.presets, draft.value.type, platform.value, draft.value.region || 'cn-beijing'))
const matchingCandidates = computed(() => candidates.value.filter(model => model.toLocaleLowerCase().includes(candidateQuery.value.toLocaleLowerCase())))
const providerDisplay = computed(() => platformProviders[draft.value.protocol || ''] || platformPreset.value?.provider || '')
const current = computed(() => models.services.find(service => service.id === draft.value.id))
const changedPlatform = computed(() => !!current.value && editorPlatform(current.value) !== platform.value)
const replaceCredential = computed(() => {
  if (!hasSavedKey.value || !current.value) return false
  if (changedPlatform.value) return true
  try {
    return new URL(current.value.base_url).origin !== new URL(draft.value.base_url).origin
  } catch { return current.value.base_url !== draft.value.base_url }
})
const test = computed(() => {
  const saved = current.value
  if (!saved) return undefined
  const cached = models.tests[saved.id]
  if (cached?.revision === saved.revision) return cached.snapshot
  return undefined
})
function draftSubmission(model = draft.value.model) {
  const original = current.value
  const provider = original && !changedPlatform.value ? original.provider : providerDisplay.value || 'custom'
  const name = original && original.name !== original.model ? original.name : model
  const value = { ...draft.value, provider, model, name }
  if (value.type === 'embedding' && !bailian.value) {
    if (original?.model === model && !changedPlatform.value) value.capabilities = original.capabilities
    else if (platformPreset.value) {
      value.capabilities = models.presets.find(row => row.type === value.type &&
        platformKey(row) === platform.value && row.model === model)?.capabilities
    }
    if (compatibleEmbedding.value && inputLimit.value.trim()) {
      value.capabilities = { max_input_tokens: Number(inputLimit.value) }
    }
  }
  return value
}
const draftDirty = computed(() => !!current.value && (
  apiKey.value !== '' || clearKey.value ||
  JSON.stringify(serviceInput(draftSubmission())) !== JSON.stringify(serviceInput(current.value))
))
function currentNewSignature() {
  return JSON.stringify([draft.value.type, draft.value.protocol, draft.value.provider, draft.value.model,
    draft.value.base_url, draft.value.workspace_id || '', draft.value.region || '',
    draft.value.bailian_direct === true, draft.value.mineru_direct === true,
    inputLimit.value, draft.value.query_prefix, draft.value.document_prefix])
}
const isNewDirty = computed(() => !current.value && (
  apiKey.value !== '' || clearKey.value ||
  (Boolean(initialNewSnapshot.value) && currentNewSignature() !== initialNewSnapshot.value)
))
const editorDirty = computed(() => !readOnly.value && (current.value ? draftDirty.value : isNewDirty.value))

const testCancelled = computed(() => test.value?.state === 'cancelled' || test.value?.result?.cancelled === true || /^ProcessingCancelled(?::|$)/.test(test.value?.error || ''))
const testInconclusive = computed(() => test.value?.result?.inconclusive === true)
const isLlm = computed(() => draft.value.type === 'llm')
const recoveryPending = computed(() => draft.value.type === 'ocr' && !draftDirty.value && (
  test.value?.result?.pending_recovery === true ||
  (!test.value && current.value?.test?.tested_revision === current.value?.revision && current.value?.test?.pending_recovery === true)
))
const cannotPoll = computed(() => recoveryPending.value &&
  !['paddleocr-api', 'mineru-api', 'llamaparse', 'baidu-cloud-ocr'].includes(draft.value.protocol || ''))
const inconclusiveLabel = computed(() => cannotPoll.value ? '提交状态待核对' : recoveryPending.value ? '测试未完成，待恢复' : '测试未完成，可重新测试')
const inconclusiveTitle = computed(() => cannotPoll.value ? '此接口无法查询上次提交，请先在服务平台核对。' : recoveryPending.value
  ? '网络或服务暂时未能完成测试，尚不能确认模型不可用。再次测试优先恢复已有记录，提交状态不明时不重复发送。'
  : '连接测试未完成，尚不能确认模型不可用。手动重新测试会发送新的合成请求。')
const testSummary = computed(() => testCancelled.value ? '测试已取消' : testInconclusive.value ? inconclusiveLabel.value : test.value?.state === 'failed' || test.value?.state === 'partial' || test.value?.result?.success === false ? '测试失败' : test.value?.state === 'done' ? '测试通过' : '测试中')
const testError = computed(() => testSummary.value === '测试失败' || testInconclusive.value ? (test.value?.error || test.value?.result?.error || '') : null)
const keyStatus = computed(() => {
  const state = (value: 'untested' | 'testing' | 'valid' | 'invalid' | 'dirty' | 'cancelled' | 'inconclusive', label: string, title: string) => ({
    value, label: `API Key 状态：${label}`, title, color: value === 'valid' ? 'green' : value === 'invalid' ? 'red' : 'yellow',
  })
  if (!current.value) return state('untested', '未测试', '保存并测试当前配置后，才会显示连接可用状态。')
  if (draftDirty.value) return state('dirty', '配置已修改，需重新测试', '存在未保存修改；旧的测试结果不代表当前输入配置可用。')
  if (readOnly.value || !current.value.enabled) return state('untested', '未测试', '此服务已暂停或停用，不能作为当前可用服务。')
  if (test.value) {
    if (testCancelled.value) return state('cancelled', '测试已取消', '合成连接测试已取消，尚未完成可用性验证。')
    if (test.value.result?.configuration_changed) return state('dirty', '配置已修改，需重新测试', '测试期间服务配置发生变化，请刷新后重新测试。')
    if (['pending', 'running', 'pausing', 'paused', 'stopping'].includes(test.value.state)) return state('testing', '测试中', '当前保存配置正在进行合成连接测试。')
    if (testInconclusive.value) return state('inconclusive', testSummary.value, inconclusiveTitle.value)
    if (testSummary.value === '测试失败') return state('invalid', '测试失败', '当前保存配置的合成连接测试失败，请查看下方原因。')
    if (test.value.state === 'done') return state('valid', '测试通过', '当前保存配置的合成连接测试已通过。')
  }
  const recorded = current.value.test
  if (recorded?.tested_revision === current.value.revision) {
    if (recorded.cancelled === true) return state('cancelled', '测试已取消', '上次合成连接测试已取消，尚未完成可用性验证。')
    if (recorded.inconclusive === true) return state('inconclusive', inconclusiveLabel.value, inconclusiveTitle.value)
    if (recorded.success === true) return state('valid', '测试通过', '当前保存配置已有匹配修订的成功连接测试。')
    if (recorded.success === false) return state('invalid', '测试失败', '当前保存配置上次连接测试失败，请重新测试。')
  }
  return state('untested', '未测试', '当前保存配置尚无匹配修订的成功连接测试。')
})
const endpointFix = computed(() => bailianNativeEndpointFix(draft.value.protocol, draft.value.base_url))
const directField = computed(() => supportsMineruDirect(draft.value) ? 'mineru_direct'
  : supportsBailianDirect(draft.value) ? 'bailian_direct' : undefined)
const directLabel = computed(() => directField.value === 'mineru_direct' ? 'MinerU 直连（Windows）' : '百炼直连（Windows）')
function setDirect(enabled: boolean) {
  if (directField.value) draft.value[directField.value] = enabled
}
const directChecking = ref(false)
const directResult = ref<{ ok: boolean; message: string }>()
let directRequest = 0
function resetDirectCheck() {
  directRequest++
  directChecking.value = false
  directResult.value = undefined
}
watch([editorOpen, () => draft.value, () => draft.value.base_url, () => draft.value.protocol,
  () => draft.value.bailian_direct, () => draft.value.mineru_direct, () => draft.value.type], () => {
  resetDirectCheck()
  if (directField.value !== 'bailian_direct' && draft.value.bailian_direct) delete draft.value.bailian_direct
  if (directField.value !== 'mineru_direct' && draft.value.mineru_direct) delete draft.value.mineru_direct
}, { flush: 'sync' })
async function checkDirect() {
  const field = directField.value
  if (!editorOpen.value || formBlocked.value || directChecking.value || !field || !draft.value[field]) return
  const api = window.shiliao?.modelServices
  const check = field === 'mineru_direct' ? api?.checkMineruDirect : api?.checkBailianDirect
  const request = ++directRequest
  directChecking.value = true
  directResult.value = undefined
  try {
    const result = check ? await check(draft.value.base_url) : { ok: false, message: '当前桌面版本不支持验证直连。' }
    if (request === directRequest) directResult.value = result
  } catch {
    if (request === directRequest) directResult.value = { ok: false, message: '未能验证直连。请检查网络后重试。' }
  } finally {
    if (request === directRequest) directChecking.value = false
  }
}
function fixNativeEndpoint() {
  if (endpointFix.value) {
    draft.value.base_url = endpointFix.value
    automaticBaseUrl.value = null
    delete fieldErrors.value.base_url
  }
}
const actualDim = computed(() => test.value?.result?.actual_dim ?? test.value?.result?.embedding?.actual_dim ??
  (current.value?.test?.tested_revision === current.value?.revision ? current.value?.test?.actual_dim : undefined))
function resetSecrets() { apiKey.value = ''; clearKey.value = false }
function clearFieldError(key: keyof FieldErrorMap) {
  if (fieldErrors.value[key]) {
    const next = { ...fieldErrors.value }
    delete next[key]
    fieldErrors.value = next
  }
}
function closeCandidates() { candidatesOpen.value = false; activeCandidate.value = -1; candidateQuery.value = '' }
function toggleCandidates() {
  if (candidatesOpen.value) closeCandidates()
  else { candidateQuery.value = ''; activeCandidate.value = -1; candidatesOpen.value = candidates.value.length > 0 }
  modelInput.value?.focus()
}
function chooseCandidate(model: string) {
  draft.value.model = model
  clearFieldError('model')
  closeCandidates()
  modelInput.value?.focus()
}
function modelTyped(value: string | number) {
  draft.value.model = String(value)
  clearFieldError('model')
  candidateQuery.value = draft.value.model
  activeCandidate.value = -1
  candidatesOpen.value = matchingCandidates.value.length > 0
}
function modelKey(event: KeyboardEvent) {
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    if (!candidates.value.length) return
    event.preventDefault()
    if (!candidatesOpen.value) {
      candidateQuery.value = ''
      candidatesOpen.value = true
      activeCandidate.value = event.key === 'ArrowDown' ? 0 : matchingCandidates.value.length - 1
    } else {
      const count = matchingCandidates.value.length
      activeCandidate.value = activeCandidate.value < 0
        ? (event.key === 'ArrowDown' ? 0 : count - 1)
        : (activeCandidate.value + (event.key === 'ArrowDown' ? 1 : -1) + count) % count
    }
    modelInput.value?.focus()
    void nextTick(() => editorForm.value?.querySelector(`#model-candidate-${activeCandidate.value}`)?.scrollIntoView?.({ block: 'nearest' }))
  } else if (event.key === 'Enter' && candidatesOpen.value && activeCandidate.value >= 0) {
    event.preventDefault()
    chooseCandidate(matchingCandidates.value[activeCandidate.value]!)
  } else if (event.key === 'Enter' && candidatesOpen.value) {
    event.preventDefault()
    closeCandidates()
  } else if (event.key === 'Tab') closeCandidates()
}
function outsideCandidates(event: PointerEvent) {
  if (candidatesOpen.value && event.target instanceof Node && !candidatePicker.value?.contains(event.target)) closeCandidates()
}
function candidateFocusOut(event: FocusEvent) {
  if (!(event.relatedTarget instanceof Node) || !candidatePicker.value?.contains(event.relatedTarget)) closeCandidates()
}
function newDraft(type: ModelServiceType = 'ocr', resetBaseline = false) {
  inputLimit.value = ''
  closeCandidates()
  models.editorId = ''
  draft.value = { ...createServiceDraft(type), provider: '' }
  if (auxiliary.value) draft.value.protocol = ''
  automaticBaseUrl.value = null
  fieldErrors.value = {}
  error.value = ''; message.value = ''; resetSecrets()
  if (resetBaseline) initialNewSnapshot.value = currentNewSignature()
}
function openDialog() {
  returnFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null
  advanced.value = false
  discardOpen.value = false
  fieldErrors.value = {}
  editorOpen.value = true
}
function startNew() { newDraft('ocr', true); openDialog() }
function edit(id: string) { models.editorId = id; loadEditor(id); openDialog() }
function restoreFocus() {
  void nextTick(() => {
    const fallback = catalogue.value?.querySelector<HTMLButtonElement>('[aria-label="新增模型"], button')
    const target = returnFocus?.isConnected && !returnFocus.matches(':disabled') ? returnFocus : fallback
    target?.focus()
  })
}
function closeEditor() {
  closeCandidates()
  discardOpen.value = false
  editorOpen.value = false
  fieldErrors.value = {}
  resetSecrets()
  error.value = ''
}
function requestClose() {
  if (busy.value) return
  if (editorDirty.value) {
    discardOpen.value = true
    return
  }
  closeEditor()
}
function loadEditor(id: string) {
  inputLimit.value = ''
  closeCandidates()
  const service = models.services.find(item => item.id === id)
  if (service) {
    draft.value = clone(service)
    initialNewSnapshot.value = ''
    automaticBaseUrl.value = bailian.value && service.base_url === dashscopeUrl() ? service.base_url : null
    fieldErrors.value = {}
    error.value = ''; message.value = ''; resetSecrets()
  }
}
function focusEditor() {
  const first = editorForm.value?.querySelector<HTMLElement>('[role="combobox"]:not(:disabled)')
  ;(first ?? editorForm.value?.querySelector<HTMLElement>('[aria-label="关闭模型配置"]'))?.focus()
}
function editorEscape(event: KeyboardEvent) {
  event.preventDefault()
  if (candidatesOpen.value) {
    closeCandidates()
    modelInput.value?.focus()
  } else requestClose()
}
watch(editorOpen, open => overlay('model-service-dialog', open), { flush: 'sync' })
watch(discardOpen, open => overlay('model-discard', open), { flush: 'sync' })
watch(removing, target => overlay('model-remove', !!target), { flush: 'sync' })
watch(() => models.editor?.file_revision, () => {
  const service = models.editor
  if (service && service.id === draft.value.id && service.revision === draft.value.revision) draft.value.file_revision = service.file_revision
})
watch(() => props.task, task => models.acceptTask(task), { immediate: true })
watch(candidates, closeCandidates)
function changeType(value: unknown) {
  if (!draft.value.id && value !== draft.value.type) newDraft(value as ModelServiceType)
}
function dashscopeUrl() {
  return `https://${draft.value.workspace_id?.trim() || '{WorkspaceId}'}.${draft.value.region || 'cn-beijing'}.maas.aliyuncs.com/api/v1`
}
function changeProtocol(value: unknown) {
  if (typeof value !== 'string' || value === platform.value || !platforms.value.has(value)) return
  const template = platforms.value.get(value)?.preset
  const protocol = template?.protocol || value
  closeCandidates()
  resetSecrets()
  fieldErrors.value = {}
  error.value = ''; message.value = ''
  draft.value.protocol = protocol
  draft.value.provider = platformProviders[protocol] || template?.provider || ''
  draft.value.workspace_id = ''; draft.value.region = bailian.value ? 'cn-beijing' : ''
  draft.value.base_url = bailian.value ? dashscopeUrl() : officialParserUrls[protocol] || template?.base_url || ''
  automaticBaseUrl.value = protocol === 'openai-compatible' ? null : draft.value.base_url
  draft.value.model = candidates.value[0] || ''
  draft.value.capabilities = undefined
  inputLimit.value = ''
  delete draft.value.query_prefix
  delete draft.value.document_prefix
}
function changeWorkspaceOrRegion(value: string | number, field: 'workspace_id' | 'region') {
  const wasAutomatic = automaticBaseUrl.value !== null && draft.value.base_url === automaticBaseUrl.value
  draft.value[field] = String(value)
  if (wasAutomatic && bailian.value) {
    draft.value.base_url = dashscopeUrl()
    automaticBaseUrl.value = draft.value.base_url
    clearFieldError('base_url')
  }
}
async function guard(action: () => Promise<unknown>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  message.value = ''
  try {
    await action()
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    busy.value = false
  }
}
function validateForm(): { model: string } | null {
  const next: FieldErrorMap = {}
  if (draft.value.read_only || draft.value.paused) {
    error.value = '本地或旧协议模型已暂停，仅可查看。'
    return null
  }
  if (!platforms.value.has(platform.value)) next.platform = '请选择与模型类型匹配的模型平台。'
  if (replaceCredential.value && !clearKey.value && !apiKey.value) {
    next.api_key = '平台或地址已更换，请填写新密钥，或在下方勾选移除原密钥。'
  }
  const model = draft.value.model.trim()
  if (compatibleEmbedding.value) {
    const limit = draftSubmission(model).capabilities?.max_input_tokens ?? 512
    if (!Number.isInteger(limit) || limit < 32 || limit > 128000) next.budget = '输入上限应为 32 至 128000 的整数。'
    else if (prefixFields.some(field => new TextEncoder().encode(prefixValue(field.key)).length + 20 > limit))
      next.budget = '输入上限需容纳前缀、正文和安全余量，请核对上限或缩短前缀。'
  }
  if (!model) next.model = '请填写模型名称（接口使用的模型 ID）。'
  if (draft.value.protocol === 'textin-ocr' && !draft.value.workspace_id?.trim()) next.app_id = '请填写 TextIn App ID。'
  if (!draft.value.base_url && (draft.value.protocol === 'openai-compatible' || (bailian.value && !draft.value.workspace_id))) {
    next.base_url = '请填写 Base URL；百炼原生协议也可填写 Workspace ID。'
  } else if (/[{}]/.test(draft.value.base_url)) {
    next.base_url = '请填写 Workspace ID，或将 Base URL 模板改为实际地址。'
  }
  if (clearKey.value && apiKey.value) next.api_key = '填写新密钥与清除密钥不能同时进行。'
  fieldErrors.value = next
  if (Object.keys(next).length) return null
  return { model }
}
async function save(testAfter = false) {
  if (formBlocked.value) return
  error.value = message.value = ''
  const validated = validateForm()
  if (!validated) {
    await nextTick()
    editorForm.value?.querySelector<HTMLElement>('[aria-invalid="true"]:not(:disabled)')?.focus()
    return
  }
  await guard(async () => {
    const saved = await models.save(draftSubmission(validated.model), apiKey.value, draft.value.file_revision, clearKey.value)
    models.editorId = saved.id
    draft.value = clone(saved)
    inputLimit.value = ''
    initialNewSnapshot.value = ''
    resetSecrets()
    fieldErrors.value = {}
    message.value = isLlm.value ? 'LLM 服务已保存。辅助切分需在补向量化时单独授权。' : '模型服务已保存。入库业务中的模型选择保持不变。'
    if (testAfter) {
      emit('snapshot', await models.test(saved))
      message.value = '模型服务已保存，合成连接测试已提交。'
    } else closeEditor()
  })
}
async function testSaved(service: ModelService) {
  edit(service.id)
  await guard(async () => {
    emit('snapshot', await models.test(service))
    message.value = '合成连接测试已提交。'
  })
}
function askArchive(service: ModelService) {
  returnFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null
  error.value = ''
  removing.value = clone(service)
}
async function archive() {
  const service = removing.value
  if (!service || blocked.value) return
  await guard(async () => {
    await models.archive(service)
    message.value = '模型服务已删除。'
    removing.value = undefined
  })
}
function closeArchive() {
  if (busy.value) return
  removing.value = undefined
  error.value = ''
}
async function reload() { await guard(() => models.reload()) }

onMounted(async () => {
  document.addEventListener('pointerdown', outsideCandidates)
  await models.reload()
})
onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', outsideCandidates)
  resetDirectCheck()
  resetSecrets()
})
</script>

<template>
  <TooltipProvider :delay-duration="300">
    <section ref="catalogue" class="model-services import-modern min-w-0" aria-label="模型服务管理">
      <article class="service-catalogue min-w-0 overflow-hidden rounded-lg border border-border bg-card">
        <header class="service-heading flex flex-wrap items-center justify-between gap-4 p-6">
          <div class="grid min-w-0 gap-2">
            <h2 class="flex items-center gap-2 text-base font-semibold">
              已保存模型
              <Badge variant="secondary" class="h-6 px-2 py-0 tabular-nums">{{ services.length }}</Badge>
            </h2>
            <p class="text-sm leading-6 text-muted-foreground">所有资料库共用这些连接。每个库分别选择入库模型和参数。</p>
          </div>
          <div class="flex items-center gap-2">
            <Tooltip>
              <TooltipTrigger as-child>
                <Button type="button" variant="outline" size="icon" aria-label="刷新" title="刷新" :disabled="blocked" @click="reload">
                  <RefreshCw class="size-4" aria-hidden="true" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>刷新模型服务</TooltipContent>
            </Tooltip>
            <Button type="button" aria-label="新增模型" :disabled="blocked" @click="startNew">
              <Plus class="size-4" aria-hidden="true" />新增模型
            </Button>
          </div>
        </header>

        <div
          v-if="services.length"
          class="service-filters flex flex-wrap items-center gap-2 border-t border-border px-6 py-4"
        >
          <Select v-model="filterType" @update:open="overlay('service-filter-type', $event)">
            <SelectTrigger class="w-44 max-w-full" aria-label="按类型筛选模型">
              <SelectValue />
            </SelectTrigger>
            <SelectContent class="import-modern">
              <SelectItem value="all">全部类型</SelectItem>
              <SelectItem v-for="type in typeChoices" :key="type.id" :value="type.id">{{ type.label }}</SelectItem>
            </SelectContent>
          </Select>
          <div class="relative min-w-0 flex-1 basis-56">
            <Input
              v-model="searchQuery"
              aria-label="搜索模型服务"
              placeholder="搜索模型名或服务商"
              class="w-full"
            />
          </div>
          <Button v-if="hasActiveFilters && filteredServices.length" type="button" size="sm" variant="ghost" @click="clearFilters">清空筛选</Button>
          <span v-if="hasActiveFilters" class="text-xs text-muted-foreground tabular-nums">
            匹配 {{ filteredServices.length }} / {{ services.length }}
          </span>
        </div>

        <div v-if="!editorOpen && !removing" class="service-feedback">
          <p v-if="!connected" class="px-6 pb-4 text-sm text-warning" role="status">连接桌面服务后可管理模型。</p>
          <p v-else-if="error || models.error" class="px-6 pb-4 text-sm text-destructive" role="alert">{{ error || models.error }}</p>
          <p v-if="message" class="px-6 pb-4 text-sm" role="status">{{ message }}</p>
          <p v-for="item in models.errors" :key="item.source_path" class="px-6 pb-4 text-sm text-destructive" role="alert">
            {{ item.source_path }} · {{ item.message }}
          </p>
        </div>

        <Table v-if="filteredServices.length" class="service-table table-fixed text-left" :container-attrs="{ class: 'service-table-scroll' }">
          <TableHeader class="service-columns bg-muted">
            <TableRow>
              <TableHead class="pl-6">模型</TableHead>
              <TableHead class="w-36">模型类型</TableHead>
              <TableHead class="w-28">服务商</TableHead>
              <TableHead class="w-24">状态</TableHead>
              <TableHead class="w-52 pr-6 text-right">操作</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            <TableRow v-for="service in filteredServices" :key="service.id" class="service-row">
              <TableCell class="service-name pl-6 font-medium">
                <span class="block break-all">{{ service.model }}</span>
                <div class="flex flex-wrap gap-2 pt-2">
                  <Badge v-if="serviceRoleHint(service.type)" variant="outline" class="h-6 px-2 py-0 text-xs text-muted-foreground">
                    {{ serviceRoleHint(service.type) }}
                  </Badge>
                  <Badge v-if="service.bailian_direct || service.mineru_direct" variant="outline" class="h-6 border-accent bg-info-soft px-2 py-0 text-xs text-info">
                    直连
                  </Badge>
                  <Badge
                    v-if="savedServiceDimension(service, models.tests[service.id]) !== undefined"
                    variant="secondary"
                    class="h-6 px-2 py-0 text-xs tabular-nums"
                  >{{ savedServiceDimension(service, models.tests[service.id]) }} 维</Badge>
                </div>
              </TableCell>
              <TableCell class="service-kind text-muted-foreground">{{ serviceTypeLabels[service.type] }}</TableCell>
              <TableCell class="service-provider text-muted-foreground">{{ providerLabel(service.provider) || '—' }}</TableCell>
              <TableCell class="service-status">
                <Badge
                  variant="outline"
                  class="h-6 px-2 py-0"
                  :class="badgeClasses(serviceTestBadge(service, models.tests[service.id]).tone)"
                  :title="serviceTestBadge(service, models.tests[service.id]).detail"
                >{{ serviceTestBadge(service, models.tests[service.id]).label }}</Badge>
              </TableCell>
              <TableCell class="service-actions pr-6">
                <div class="flex flex-wrap justify-end gap-2">
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    :disabled="blocked"
                    :aria-label="'编辑 ' + service.model"
                    @click="edit(service.id)"
                  >{{ service.read_only || service.paused ? '查看' : '编辑' }}</Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    :disabled="blocked || service.read_only === true || service.paused === true"
                    :aria-label="'测试 ' + service.model"
                    @click="testSaved(service)"
                  >测试</Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    class="text-destructive hover:bg-destructive-soft hover:text-destructive"
                    :disabled="blocked"
                    :aria-label="'删除 ' + service.model"
                    @click="askArchive(service)"
                  >删除</Button>
                </div>
              </TableCell>
            </TableRow>
          </TableBody>
        </Table>
        <div v-else-if="services.length && hasActiveFilters" class="grid justify-items-center gap-2 border-t border-border p-6 text-center">
          <p class="text-sm font-medium">没有匹配的模型服务</p>
          <p class="text-sm text-muted-foreground">调整筛选类型或关键词后再试。</p>
          <Button type="button" size="sm" variant="outline" @click="clearFilters">清空筛选</Button>
        </div>
        <div v-else-if="connected && !models.error" class="grid justify-items-center gap-2 border-t border-border p-6 text-center">
          <p class="text-sm font-medium">{{ models.loaded ? '暂无模型服务' : '正在读取模型服务…' }}</p>
          <p v-if="models.loaded" class="text-sm text-muted-foreground">点击「新增模型」添加文档解析、向量或大语言模型。</p>
        </div>
      </article>

      <Dialog :open="editorOpen" @update:open="!$event && requestClose()">
        <DialogContent
          class="import-modern service-editor model-service-dialog flex max-w-2xl flex-col gap-0 overflow-hidden p-0"
          :aria-label="dialogTitle"
          :show-close-button="false"
          @open-auto-focus.prevent="focusEditor"
          @close-auto-focus.prevent="restoreFocus"
          @pointer-down-outside.prevent
          @escape-key-down="editorEscape"
        >
          <form ref="editorForm" class="editor-form flex min-h-0 min-w-0 flex-col" @submit.prevent="save()">
            <DialogHeader class="shrink-0 gap-2 border-b border-border px-6 py-4">
              <div class="flex items-center justify-between gap-4">
                <div class="flex flex-wrap items-center gap-2">
                  <DialogTitle>{{ dialogTitle }}</DialogTitle>
                  <Badge v-if="editorDirty" variant="outline" class="h-6 border-warning/30 bg-warning-soft px-2 py-0 text-warning">
                    未保存修改
                  </Badge>
                </div>
                <Tooltip>
                  <TooltipTrigger as-child>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-sm"
                      aria-label="关闭模型配置"
                      title="关闭模型配置"
                      :disabled="busy"
                      @click="requestClose"
                    ><X class="size-4" aria-hidden="true" /></Button>
                  </TooltipTrigger>
                  <TooltipContent>关闭模型配置</TooltipContent>
                </Tooltip>
              </div>
              <DialogDescription>
                {{ readOnly ? '本地或旧协议模型已暂停，此处仅保留查看。' : '连接由所有资料库共用，保存不会更改当前资料库的入库选择。' }}
              </DialogDescription>
            </DialogHeader>
            <div class="editor-scroll min-h-0 overflow-y-auto overscroll-contain p-6">
              <div class="grid min-w-0 gap-6">
                <div class="service-fields grid min-w-0 items-start gap-4">
                  <p class="col-span-full m-0 text-xs font-medium text-muted-foreground">模型与平台</p>
                  <Field class="min-w-0">
                    <FieldLabel for="service-type">模型类型</FieldLabel>
                    <Select
                      :model-value="draft.type"
                      :disabled="formBlocked || !!draft.id"
                      @update:model-value="changeType"
                      @update:open="overlay('model-type', $event)"
                    >
                      <SelectTrigger id="service-type" aria-label="模型类型" class="w-full"><SelectValue /></SelectTrigger>
                      <SelectContent class="import-modern">
                        <SelectItem v-for="type in typeChoices" :key="type.id" :value="type.id">{{ type.label }}</SelectItem>
                      </SelectContent>
                    </Select>
                  </Field>
                  <Field class="min-w-0" :data-invalid="Boolean(fieldErrors.platform)">
                    <FieldLabel for="service-protocol">模型平台</FieldLabel>
                    <Select
                      :model-value="platform || undefined"
                      :disabled="formBlocked"
                      @update:model-value="changeProtocol"
                      @update:open="overlay('model-protocol', $event)"
                    >
                      <SelectTrigger
                        id="service-protocol"
                        class="w-full"
                        aria-label="模型平台"
                        :aria-invalid="Boolean(fieldErrors.platform)"
                        :aria-describedby="fieldErrors.platform ? 'service-platform-error' : undefined"
                      ><SelectValue placeholder="选择服务平台" /></SelectTrigger>
                      <SelectContent class="import-modern">
                        <SelectItem v-if="draft.protocol && !platforms.has(platform)" :value="draft.protocol" disabled>
                          {{ protocolLabels[draft.protocol] || draft.protocol }}
                        </SelectItem>
                        <SelectGroup v-for="group in platformGroups" :key="group.key">
                          <SelectLabel>{{ group.label }}</SelectLabel>
                          <SelectItem v-for="option in group.options" :key="option.id" :value="option.id">{{ option.label }}</SelectItem>
                        </SelectGroup>
                      </SelectContent>
                    </Select>
                    <FieldError v-if="fieldErrors.platform" id="service-platform-error">{{ fieldErrors.platform }}</FieldError>
                  </Field>

                  <Field class="min-w-0" :data-invalid="Boolean(fieldErrors.model)">
                    <FieldLabel for="service-model">模型名称</FieldLabel>
                    <div ref="candidatePicker" class="model-name-picker relative min-w-0" @focusout="candidateFocusOut">
                      <div class="flex min-w-0 gap-2">
                        <Input
                          id="service-model"
                          :model-value="draft.model"
                          role="combobox"
                          aria-label="模型名称"
                          aria-autocomplete="list"
                          aria-controls="model-service-candidates"
                          :aria-expanded="candidatesOpen"
                          :aria-invalid="Boolean(fieldErrors.model)"
                          :aria-describedby="fieldErrors.model ? 'service-model-error' : undefined"
                          :aria-activedescendant="candidatesOpen && activeCandidate >= 0 ? 'model-candidate-' + activeCandidate : undefined"
                          autocomplete="off"
                          placeholder="填写模型 ID"
                          :disabled="formBlocked"
                          @update:model-value="modelTyped"
                          @keydown="modelKey"
                        />
                        <Tooltip>
                          <TooltipTrigger as-child>
                            <Button
                              type="button"
                              size="icon"
                              variant="outline"
                              class="candidate-toggle"
                              aria-label="选择模型候选"
                              title="选择模型候选"
                              aria-controls="model-service-candidates"
                              :aria-expanded="candidatesOpen"
                              :disabled="formBlocked || !candidates.length"
                              @mousedown.prevent
                              @click="toggleCandidates"
                              @keydown="modelKey"
                            ><ChevronDown class="size-4" aria-hidden="true" /></Button>
                          </TooltipTrigger>
                          <TooltipContent>选择模型候选</TooltipContent>
                        </Tooltip>
                      </div>
                      <div
                        v-if="candidatesOpen"
                        id="model-service-candidates"
                        class="model-candidates absolute left-0 right-0 top-full z-20 mt-2 grid max-h-40 min-w-0 gap-2 overflow-y-auto rounded-md border border-border bg-popover p-2 shadow-md"
                        role="listbox"
                        aria-label="模型候选"
                      >
                        <Button
                          v-for="(model, index) in matchingCandidates"
                          :id="'model-candidate-' + index"
                          :key="model"
                          type="button"
                          variant="ghost"
                          size="sm"
                          tabindex="-1"
                          role="option"
                          class="min-w-0 justify-start text-left aria-selected:bg-accent aria-selected:text-accent-foreground"
                          :aria-selected="index === activeCandidate"
                          @mousemove="activeCandidate = index"
                          @mousedown.prevent
                          @click="chooseCandidate(model)"
                        ><span class="truncate" :title="model">{{ model }}</span></Button>
                      </div>
                    </div>
                    <FieldError v-if="fieldErrors.model" id="service-model-error">{{ fieldErrors.model }}</FieldError>
                  </Field>
                  <Field class="min-w-0">
                    <FieldLabel for="service-provider">服务商</FieldLabel>
                    <Input
                      id="service-provider"
                      :model-value="providerDisplay"
                      aria-label="服务提供商"
                      placeholder="自定义服务"
                      readonly
                      class="bg-muted text-muted-foreground"
                      :disabled="formBlocked"
                    />
                  </Field>
                  <p v-if="presetHint" class="col-span-full m-0 text-xs leading-6 text-muted-foreground">
                    {{ presetHint }}
                  </p>
                  <p v-if="draft.type === 'rerank'" class="col-span-full m-0 text-xs leading-6 text-muted-foreground">
                    按片段检索时可选择重排。仅在单独授权后发送本次查询和候选原文，连接测试使用合成文本。
                  </p>
                  <p v-else-if="auxiliary" class="col-span-full m-0 text-xs leading-6 text-muted-foreground">
                    {{ serviceTypeLabels[draft.type] }}仅提供配置和合成文本连接测试，暂不参与入库和检索。
                  </p>
                  <p v-if="isLlm" class="col-span-full m-0 text-xs leading-6 text-muted-foreground">
                    本页仅提供连接配置与测试。测试发送固定合成短消息，不读取资料库正文。补向量化时可另行授权 AI 辅助切分。
                  </p>
                </div>

                <div v-if="compatibleEmbedding" class="service-fields grid min-w-0 items-start gap-4">
                  <Field class="min-w-0" :data-invalid="Boolean(fieldErrors.budget)">
                    <FieldLabel for="service-input-limit">模型输入上限</FieldLabel>
                    <Input
                      id="service-input-limit"
                      v-model="inputLimit"
                      inputmode="numeric"
                      maxlength="6"
                      :placeholder="'当前 ' + (draftSubmission().capabilities?.max_input_tokens ?? 512)"
                      :disabled="formBlocked"
                      :aria-invalid="Boolean(fieldErrors.budget)"
                      :aria-describedby="fieldErrors.budget ? 'service-input-error' : undefined"
                      @update:model-value="clearFieldError('budget')"
                    />
                    <FieldError v-if="fieldErrors.budget" id="service-input-error">{{ fieldErrors.budget }}</FieldError>
                  </Field>
                  <p class="m-0 text-xs leading-6 text-muted-foreground">请按服务实际能力填写。留空沿用已保存值或平台预设，未知模型按 512 处理。</p>
                  <Field v-for="field in prefixFields" :key="field.key" class="min-w-0">
                    <FieldLabel :for="'service-' + field.key">{{ field.label }}</FieldLabel>
                    <Textarea
                      :id="'service-' + field.key"
                      :model-value="prefixValue(field.key)"
                      placeholder="可选，保留空格和换行"
                      maxlength="4096"
                      :disabled="formBlocked"
                      @update:model-value="draft[field.key] = String($event)"
                    />
                  </Field>
                  <p class="col-span-full m-0 text-xs leading-6 text-muted-foreground">
                    查询和正文分别使用各自的前缀。改动前缀或输入上限后，请重新测试并补建对应的向量索引。
                  </p>
                </div>

                <Separator />

                <div class="service-fields grid min-w-0 items-start gap-4">
                  <p class="col-span-full m-0 text-xs font-medium text-muted-foreground">接口与网络</p>
                  <Field class="col-span-full min-w-0" :data-invalid="Boolean(fieldErrors.base_url)">
                    <FieldLabel for="service-url">Base URL</FieldLabel>
                    <Input
                      id="service-url"
                      v-model="draft.base_url"
                      aria-label="服务Base URL"
                      :aria-invalid="Boolean(fieldErrors.base_url)"
                      :aria-describedby="fieldErrors.base_url ? 'service-url-error' : undefined"
                      :disabled="formBlocked"
                      @input="automaticBaseUrl = null; clearFieldError('base_url')"
                    />
                    <FieldError v-if="fieldErrors.base_url" id="service-url-error">{{ fieldErrors.base_url }}</FieldError>
                  </Field>
                  <div v-if="endpointFix" class="endpoint-advisory col-span-full grid gap-2 rounded-md bg-warning-soft p-4 text-sm text-warning" role="note">
                    <p class="m-0">当前百炼原生平台使用了官方 OpenAI 兼容路径，接口格式与地址不匹配，可能返回 404。请改用同一主机的 /api/v1 地址。</p>
                    <Button type="button" size="sm" variant="outline" class="justify-self-start" :disabled="formBlocked" @click="fixNativeEndpoint">改为百炼原生地址</Button>
                    <p class="m-0">点击只修改当前输入，保存后生效，不会自动更换服务。</p>
                  </div>
                  <Field v-if="draft.protocol === 'textin-ocr'" class="col-span-full min-w-0" :data-invalid="Boolean(fieldErrors.app_id)">
                    <FieldLabel for="service-app-id">App ID</FieldLabel>
                    <Input
                      id="service-app-id"
                      v-model="draft.workspace_id"
                      aria-label="TextIn App ID"
                      :aria-invalid="Boolean(fieldErrors.app_id)"
                      :aria-describedby="fieldErrors.app_id ? 'service-app-id-error' : undefined"
                      :disabled="formBlocked"
                      @input="clearFieldError('app_id')"
                    />
                    <FieldError v-if="fieldErrors.app_id" id="service-app-id-error">{{ fieldErrors.app_id }}</FieldError>
                  </Field>
                  <template v-if="bailian">
                    <Field class="min-w-0">
                      <FieldLabel for="service-workspace">Workspace ID</FieldLabel>
                      <Input
                        id="service-workspace"
                        :model-value="draft.workspace_id || ''"
                        aria-label="服务Workspace ID"
                        :disabled="formBlocked"
                        @update:model-value="changeWorkspaceOrRegion($event, 'workspace_id')"
                      />
                    </Field>
                    <Field class="min-w-0">
                      <FieldLabel for="service-region">Region</FieldLabel>
                      <Input
                        id="service-region"
                        :model-value="draft.region || ''"
                        aria-label="服务Region"
                        :disabled="formBlocked"
                        @update:model-value="changeWorkspaceOrRegion($event, 'region')"
                      />
                    </Field>
                    <p class="col-span-full m-0 text-xs leading-6 text-muted-foreground">
                      请填写 Workspace ID 以生成实际地址，或手动修改 Base URL。不能直接保存含 {WorkspaceId} 的模板。
                      <template v-if="draft.protocol === 'dashscope-ocr'">百炼 OCR 会逐页发送图片。北京支持两种候选模型，新加坡仅支持 qwen-vl-ocr。</template>
                    </p>
                  </template>
                  <div v-if="directField" class="col-span-full grid min-w-0 gap-2 text-sm">
                    <div class="flex min-w-0 flex-wrap items-center justify-between gap-2">
                      <label class="flex items-center gap-2 font-medium">
                        <Checkbox
                          :aria-label="directLabel"
                          aria-describedby="service-direct-help"
                          :model-value="draft[directField] === true"
                          :disabled="formBlocked"
                          @update:model-value="setDirect($event === true)"
                        />
                        {{ directLabel }}
                      </label>
                      <Button
                        v-if="draft[directField]"
                        type="button"
                        variant="outline"
                        size="sm"
                        :disabled="formBlocked || directChecking"
                        :aria-busy="directChecking"
                        @click="checkDirect"
                      >{{ directChecking ? '正在验证…' : '验证直连' }}</Button>
                    </div>
                    <p id="service-direct-help" class="m-0 text-xs leading-6 text-muted-foreground">
                      默认沿用系统代理。直连通过阿里公共 DNS 解析服务域名，经实体网卡连接原主机。
                      <template v-if="draft.type === 'embedding'">仅切换连接方式无需更换模型或重新向量化。</template>
                      <template v-else-if="directField === 'mineru_direct'">直连适用于任务提交、文件上传、状态查询和结果下载。</template>
                    </p>
                    <p v-if="draft[directField]" class="m-0 text-xs leading-6 text-muted-foreground">
                      验证直连只检查{{ directField === 'mineru_direct' ? '接口与上传主机的' : '' }} TLS 握手，不发送密钥或正文。保存后此服务的请求才使用直连。
                    </p>
                    <p v-if="directResult" :role="directResult.ok ? 'status' : 'alert'" class="m-0 text-xs leading-6 wrap-anywhere"
                      :class="directResult.ok ? 'text-success' : 'text-destructive'">{{ directResult.message }}</p>
                  </div>
                </div>

                <Separator />

                <div class="service-fields grid min-w-0 items-start gap-4">
                  <p class="col-span-full m-0 text-xs font-medium text-muted-foreground">凭据与测试</p>
                  <Field class="col-span-full min-w-0" :data-invalid="Boolean(fieldErrors.api_key)">
                    <FieldLabel for="service-key">{{ draft.protocol === 'textin-ocr' ? 'Secret Code' : 'API Key / Token' }}</FieldLabel>
                    <div class="api-key-field flex min-w-0 flex-wrap items-center gap-2">
                      <Input
                        id="service-key"
                        class="min-w-0 flex-1 basis-48"
                        v-model="apiKey"
                        type="password"
                        autocomplete="new-password"
                        aria-label="服务API Key"
                        :aria-invalid="Boolean(fieldErrors.api_key)"
                        :aria-describedby="fieldErrors.api_key ? 'service-key-error' : undefined"
                        :disabled="formBlocked || clearKey"
                        :placeholder="replaceCredential ? '填写新平台的密钥' : hasSavedKey ? '已保存；留空保留' : '填写密钥或Token'"
                        @input="clearFieldError('api_key')"
                      />
                      <span
                        class="api-key-status flex items-center gap-2 text-xs leading-6"
                        :class="{
                          'status-green text-success': keyStatus.color === 'green',
                          'status-yellow text-warning': keyStatus.color === 'yellow',
                          'status-red text-destructive': keyStatus.color === 'red',
                        }"
                        role="img"
                        :aria-label="keyStatus.label"
                        :title="keyStatus.title"
                        :data-state="keyStatus.value"
                      >
                        <component
                          :is="keyStatus.color === 'green' ? CircleCheck : keyStatus.color === 'red' ? CircleX : CircleHelp"
                          class="size-4"
                          aria-hidden="true"
                        />
                        {{ keyStatus.label.replace('API Key 状态：', '') }}
                      </span>
                    </div>
                    <FieldError v-if="fieldErrors.api_key" id="service-key-error">{{ fieldErrors.api_key }}</FieldError>
                  </Field>

                  <div v-if="replaceCredential" class="col-span-full grid gap-2 rounded-md border border-warning/30 bg-warning-soft p-4 text-xs leading-6 text-warning">
                    <p class="m-0">原密钥不会转交新平台或新主机。请填写新密钥，或在下方勾选移除原密钥。</p>
                    <label class="flex items-center gap-2 text-sm text-foreground">
                      <Checkbox
                        aria-label="移除已保存的 API Key"
                        :model-value="clearKey"
                        :disabled="formBlocked"
                        @update:model-value="clearKey = $event === true; if (clearKey) apiKey = ''; clearFieldError('api_key')"
                      />
                      移除已保存的 API Key
                    </label>
                  </div>

                  <Collapsible v-model:open="advanced" class="col-span-full min-w-0">
                    <CollapsibleTrigger as-child>
                      <Button type="button" variant="ghost" size="sm" class="px-0">
                        <ChevronDown class="size-4" :class="{ 'rotate-180': advanced }" aria-hidden="true" />
                        高级连接信息
                      </Button>
                    </CollapsibleTrigger>
                    <CollapsibleContent class="grid gap-2 pt-2 text-xs leading-6 text-muted-foreground">
                      <template v-if="hasSavedKey && !replaceCredential">
                        <label class="flex items-center gap-2 text-sm text-foreground">
                          <Checkbox
                            aria-label="移除已保存的 API Key"
                            :model-value="clearKey"
                            :disabled="formBlocked"
                            @update:model-value="clearKey = $event === true; if (clearKey) apiKey = ''; clearFieldError('api_key')"
                          />
                          移除已保存的 API Key
                        </label>
                        <p class="m-0">勾选并保存后移除；留空保留原密钥</p>
                      </template>
                      <p v-if="draft.type === 'embedding'" class="m-0">实际测得维度：{{ actualDim ?? '尚未测试' }}</p>
                      <p v-if="draft.id" class="m-0">ID：{{ draft.id }}</p>
                      <p v-if="draft.source_path" class="m-0 break-all">{{ draft.source_path }}</p>
                      <p v-if="!draft.id" class="m-0">保存后可查看服务 ID 和配置文件位置。</p>
                    </CollapsibleContent>
                  </Collapsible>
                  <p v-if="draftDirty && test" class="col-span-full m-0 text-xs text-muted-foreground">有未保存修改；下方测试结果仅对应已保存配置。</p>
                  <p v-if="test" class="service-test-state col-span-full m-0 rounded-md bg-muted p-4 text-sm" aria-live="polite">
                    已保存配置测试：{{ testSummary }}
                    <span v-if="actualDim != null"> · 实际维度：{{ actualDim }}</span>
                    <span v-if="testError" class="service-test-error block" :class="testInconclusive ? 'test-inconclusive text-warning' : 'error-text text-destructive'">{{ testError }}</span>
                  </p>
                  <p v-if="cannotPoll" class="col-span-full m-0 text-xs leading-6 text-muted-foreground">此接口无法查询上次提交，程序不会自动重发。请先在平台核对，再决定是否另建连接测试。</p>
                  <p v-else-if="recoveryPending" class="col-span-full m-0 text-xs text-muted-foreground">再次测试将优先恢复已有合成记录，提交状态不明时不会重复发送。</p>
                </div>
              </div>
            </div>
            <DialogFooter class="shrink-0 flex-wrap gap-2 border-t border-border px-6 py-4">
              <Alert v-if="error" variant="destructive" class="w-full p-2">
                <AlertCircle class="size-4" aria-hidden="true" />
                <AlertDescription class="max-h-24 overflow-auto break-words text-sm">{{ error }}</AlertDescription>
              </Alert>
              <p v-if="message" class="m-0 w-full text-xs text-muted-foreground" role="status">{{ message }}</p>
              <Button type="button" variant="outline" :disabled="busy" @click="requestClose">{{ readOnly ? '关闭' : '取消' }}</Button>
              <template v-if="!readOnly">
                <Button type="button" variant="secondary" :disabled="formBlocked || cannotPoll" @click="save(true)">
                  {{ recoveryPending && !cannotPoll ? '保存并恢复测试' : '保存并测试' }}
                </Button>
                <Button type="submit" :disabled="formBlocked" :aria-busy="busy">保存修改</Button>
              </template>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <AlertDialog :open="discardOpen" @update:open="!$event && (discardOpen = false)">
        <AlertDialogContent class="import-modern">
          <AlertDialogHeader>
            <AlertDialogTitle>放弃未保存的修改？</AlertDialogTitle>
            <AlertDialogDescription>关闭后未保存的模型配置与本次输入的密钥将被清除。</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>继续编辑</AlertDialogCancel>
            <Button type="button" variant="destructive" @click="closeEditor">放弃修改</Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <AlertDialog :open="!!removing" @update:open="!$event && closeArchive()">
        <AlertDialogContent class="import-modern" @close-auto-focus.prevent="restoreFocus">
          <AlertDialogHeader>
            <AlertDialogTitle>删除模型服务？</AlertDialogTitle>
            <AlertDialogDescription class="break-all">
              删除「{{ removing?.model }}」后，引用它的业务设置将提示失效。已提交任务和已保存成果都会保留。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <p v-if="error" class="text-sm text-destructive" role="alert">{{ error }}</p>
          <AlertDialogFooter>
            <AlertDialogCancel :disabled="busy">取消</AlertDialogCancel>
            <Button type="button" variant="destructive" :disabled="blocked" @click="archive">确认删除</Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </section>
  </TooltipProvider>
</template>

<style scoped>
.editor-form {
  container-type: inline-size;
  container-name: editor-form;
}
.service-fields {
  grid-template-columns: minmax(0, 1fr);
}
@container editor-form (width >= 480px) {
  .service-fields {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
.service-catalogue {
  container-type: inline-size;
  container-name: service-catalogue;
}
@container service-catalogue (width < 720px) {
  .service-table,
  .service-table tbody {
    display: block;
    width: 100%;
  }
  .service-columns {
    display: none;
  }
  .service-row {
    display: grid;
    height: auto;
    min-height: 48px;
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 8px 16px;
    padding: 16px;
    align-items: start;
  }
  .service-row td {
    display: block;
    width: auto;
    padding: 0;
    min-width: 0;
    white-space: normal;
  }
  .service-name {
    grid-column: 1 / 2;
    grid-row: 1;
  }
  .service-status {
    grid-column: 2 / 3;
    grid-row: 1;
    justify-self: end;
  }
  .service-kind {
    grid-column: 1 / 2;
    grid-row: 2;
    font-size: 12px;
  }
  .service-provider {
    grid-column: 2 / 3;
    grid-row: 2;
    justify-self: end;
    font-size: 12px;
  }
  .service-actions {
    grid-column: 1 / -1;
    grid-row: 3;
    padding-top: 8px;
  }
  .service-actions > div {
    justify-content: flex-start;
  }
}
</style>
