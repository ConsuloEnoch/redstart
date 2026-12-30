import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import type { ModelProfileError, ModelService, ModelServiceInput, ModelServicePreset, ModelServiceType, TaskSnapshot } from '../../electron/contracts'

export const providerLabels:Record<string,string> = { openai: 'OpenAI', paddleocr: '百度 AI Studio', mineru: 'MinerU', qwen: '阿里云百炼', 'qwen-ocr': '阿里云百炼', custom: '' }
export function providerLabel(provider:string) { return Object.hasOwn(providerLabels,provider) ? providerLabels[provider] : provider }
export const providerProtocols:Record<string,string> = { paddleocr: 'paddleocr-api', mineru: 'mineru-api', qwen: 'dashscope', custom: 'openai-compatible' }
export const protocolLabels:Record<string,string> = { 'openai-compatible':'OpenAI 兼容', 'paddleocr-api':'PaddleOCR 官方', 'mineru-api':'MinerU 官方', dashscope:'百炼原生', 'dashscope-ocr':'百炼原生' }
export const serviceTypeLabels:Record<ModelServiceType,string> = {
  ocr:'文档解析',embedding:'向量模型',llm:'大语言模型（LLM）',multimodal_embedding:'多模态向量',rerank:'重排模型',
}
export function isBailianProtocol(protocol?: string) {
  return protocol === 'dashscope' || protocol === 'dashscope-ocr'
}
// Many providers speak the same wire protocol. Only the editor needs a distinct
// platform key. Never send this key as a protocol or a saved service ID.
export function platformKey(row:Pick<ModelServiceInput,'protocol'|'provider'>) {
  return row.protocol === 'openai-compatible' && row.provider && row.provider !== 'custom'
    ? 'compatible:' + row.provider : row.protocol || 'openai-compatible'
}
export function modelPlatforms(presets:ModelServicePreset[], type:ModelServiceType) {
  const options = new Map<string, {label:string; preset?:ModelServicePreset}>()
  const native = type === 'ocr' ? ['openai-compatible','paddleocr-api','mineru-api','dashscope-ocr']
    : type === 'embedding' ? ['openai-compatible','dashscope'] : type === 'llm' ? ['openai-compatible'] : []
  for (const key of native) options.set(key, { label: protocolLabels[key]! })
  for (const row of presets) {
    if (row.type !== type || !row.model) continue
    const id = platformKey(row)
    if (options.get(id)?.preset) continue
    const provider = providerLabel(row.provider)
    const label = options.get(id)?.label || (id === 'compatible:阿里云百炼' ? '百炼兼容' : provider)
    options.set(id, {label, preset:row})
  }
  return options
}
export function modelCandidates(presets:ModelServicePreset[],type:ModelServiceType,platform:string,region='cn-beijing') {
  if (platform==='openai-compatible') return []
  return [...new Set(presets.filter(row=>row.type===type&&platformKey(row)===platform&&
    (!isBailianProtocol(row.protocol)||!row.region||row.region===region)).map(row=>row.model).filter(Boolean))]
}
export function serviceProtocol(value:Pick<ModelServiceInput,'provider'|'protocol'>) {
  return value.protocol || (Object.hasOwn(providerProtocols,value.provider) ? providerProtocols[value.provider] : 'openai-compatible')!
}
export function createServiceDraft(type: ModelServiceType = 'ocr'): ModelServiceInput {
  return { schema_version: 3, name: '', type, provider: 'openai', protocol: 'openai-compatible',
    model: '', base_url: '', enabled: true }
}
type DirectTarget = Pick<ModelServiceInput, 'type' | 'protocol' | 'base_url'>
export function supportsMineruDirect(service: DirectTarget) {
  if (service.type !== 'ocr' || service.protocol !== 'mineru-api') return false
  const match = /^https:\/\/mineru\.net(?::443)?(.*)$/i.exec(service.base_url)
  return !!match && ['', '/', '/api/v4', '/api/v4/'].includes(match[1]!)
}
export function supportsBailianDirect(service: DirectTarget) {
  if (!(service.type === 'embedding' && service.protocol === 'dashscope') &&
      !(service.type === 'ocr' && service.protocol === 'dashscope-ocr')) return false
  // Match the backend's allowlist on the literal input, before URL normalization.
  if (service.base_url.length > 4096 || /[\s\\?#\x00-\x1f\x7f]/.test(service.base_url)) return false
  const authority = /^https:\/\/([^/]+)/i.exec(service.base_url)?.[1]
  return !!authority && /^(?:dashscope(?:-intl)?|[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.(?:cn-beijing|ap-southeast-1)\.maas)\.aliyuncs\.com(?::443)?$/i.test(authority)
}
export function serviceInput(value: ModelServiceInput): ModelServiceInput {
  const clean: ModelServiceInput = { schema_version: 3, name: value.name, type: value.type, provider: value.provider,
    protocol: serviceProtocol(value), model: value.model, base_url: value.base_url, enabled: value.enabled }
  if (value.id) clean.id = value.id
  // Saved service revisions distinguish an explicit empty workspace from an omitted one.
  if (value.workspace_id || (value.id && (isBailianProtocol(clean.protocol) || clean.protocol === 'mineru-api') && value.workspace_id === ''))
    clean.workspace_id = value.workspace_id
  if (value.region) clean.region = value.region
  if (supportsBailianDirect(clean)) clean.bailian_direct = value.bailian_direct === true
  if (supportsMineruDirect(clean)) clean.mineru_direct = value.mineru_direct === true
  if (clean.type === 'embedding' && clean.protocol === 'openai-compatible') {
    if (typeof value.query_prefix === 'string') clean.query_prefix = value.query_prefix
    if (typeof value.document_prefix === 'string') clean.document_prefix = value.document_prefix
  }
  if ((clean.protocol === 'openai-compatible' || clean.type === 'embedding' && clean.protocol !== 'dashscope') &&
      value.capabilities?.max_input_tokens)
    clean.capabilities = { max_input_tokens: value.capabilities.max_input_tokens }
  return clean
}
export function bailianNativeEndpointFix(protocol:string|undefined,baseUrl:string):string|undefined {
  if(!isBailianProtocol(protocol))return
  try {
    const url=new URL(baseUrl),host=url.hostname.toLowerCase(),path=url.pathname.toLowerCase().replace(/\/+$/,'')
    const official=host==='maas.aliyuncs.com'||host.endsWith('.maas.aliyuncs.com')||/^dashscope(?:-[a-z0-9]+)*\.aliyuncs\.com$/.test(host)
    if(official&&(path==='/compatible-mode/v1'||path.startsWith('/compatible-mode/v1/')))return url.origin+'/api/v1'
  } catch { /* An incomplete draft URL is validated when saving. */ }
}

export const useModelStore = defineStore('model-services', () => {
  const services = ref<ModelService[]>([]), presets = ref<ModelServicePreset[]>([]), errors = ref<ModelProfileError[]>([])
  const editorId = ref(''), loaded = ref(false), error = ref('')
  const tests = ref<Record<string, { revision: string; snapshot: TaskSnapshot }>>({})
  const editor = computed(() => services.value.find(service => service.id === editorId.value))
  const ocrServices = computed(() => services.value.filter(service => service.type === 'ocr' && !service.archived))
  const embeddingServices = computed(() => services.value.filter(service => service.type === 'embedding' && !service.archived))
  const testEventSequences = new Map<string, number>()
  let request = 0
  function api() { if (!window.shiliao?.modelServices) throw new Error('模型服务接口尚未连接。'); return window.shiliao.modelServices }
  function accept(service: ModelService) {
    services.value = [...services.value.filter(item => item.id !== service.id), service]
  }
  async function reload() {
    const ticket = ++request
    try {
      const [catalogue, templates] = await Promise.all([api().list(), api().presets()])
      if (ticket !== request) return
      services.value = catalogue.services
      errors.value = catalogue.errors || []
      presets.value = catalogue.presets || templates
      loaded.value = true; error.value = ''
    } catch (exc) {
      if (ticket === request) { loaded.value = false; error.value = exc instanceof Error ? exc.message : String(exc) }
    }
  }
  async function save(value: ModelServiceInput, apiKey = '', revision?: string, clearKey = false) {
    const service = await api().save(serviceInput(value), apiKey, revision, clearKey)
    accept(service); return service
  }
  async function importConfig() {
    const result = await api().importConfig()
    if (result) { result.services.forEach(accept); errors.value = result.errors || [] }
    return result
  }
  async function archive(service: ModelService) {
    await api().archive(service.id, service.file_revision)
    services.value = services.value.filter(item => item.id !== service.id)
    if (editorId.value === service.id) editorId.value = ''
  }
  async function test(service: ModelService) {
    const snapshot = await api().test(service.id)
    const current=tests.value[service.id]
    if(!current||current.snapshot.task_id!==snapshot.task_id||current.snapshot.session_id!==snapshot.session_id||current.snapshot.sequence<=snapshot.sequence)
      tests.value[service.id] = { revision: service.revision, snapshot }
    return snapshot
  }
  function acceptTask(snapshot: TaskSnapshot) {
    if (!['model-test', 'service-test'].includes(snapshot.kind || '')) return
    const known = Object.entries(tests.value).find(([, item]) => item.snapshot.task_id === snapshot.task_id)
    const id = snapshot.result?.service_id || known?.[0]
    const revision = snapshot.result?.service_revision || known?.[1].revision
    if (typeof id !== 'string' || typeof revision !== 'string' || !snapshot.task_id) return
    const eventKey = `${snapshot.session_id || ''}:${snapshot.task_id}`
    if ((testEventSequences.get(eventKey) ?? -1) >= snapshot.sequence) return
    testEventSequences.set(eventKey, snapshot.sequence)
    const previous = tests.value[id]?.snapshot
    if (previous && previous.session_id === snapshot.session_id && previous.sequence > snapshot.sequence) return
    const saved=services.value.find(item=>item.id===id)
    if(saved&&saved.revision!==revision)return
    tests.value[id] = { revision, snapshot }
    const update = snapshot.result?.service
    if (update && update.id === id && update.revision === revision) {
      const existing = services.value.find(item => item.id === id)
      if (existing?.revision === revision && existing.name === update.name && existing.provider === update.provider &&
          existing.enabled === update.enabled && existing.archived === update.archived) {
        Object.assign(existing, { file_revision:update.file_revision, test:update.test,
          capabilities:update.capabilities, test_status:update.test_status })
      }
    }
  }
  function usable(service: ModelService | undefined, type?: ModelServiceType): service is ModelService {
    return !!service && service.enabled && !service.archived && service.paused !== true && service.read_only !== true && (!type || service.type === type)
  }
  return { services, presets, errors, error, loaded, editorId, editor, ocrServices, embeddingServices,
    tests, reload, accept, save, importConfig, archive, test, acceptTask, usable }
})
