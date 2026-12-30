import type { EmbeddingBusinessConfig, IngestionConfig, ModelService, TextChunkingConfig } from '../../electron/contracts'

export function modelInputLimit(service:ModelService|undefined) { return service?.capabilities.max_input_tokens ?? 512 }
export function embeddingInputBudget(config:EmbeddingBusinessConfig, service:ModelService|undefined) { return config.max_input_tokens ?? modelInputLimit(service) }
export function documentPrefixBytes(service:ModelService|undefined) {
  const prefix=service?.document_prefix ?? (service?.legacy as {parameters?:{document_prefix?:unknown}}|undefined)?.parameters?.document_prefix
  return typeof prefix==='string' ? new TextEncoder().encode(prefix).length : 0
}
export function autoTextChunking(config:EmbeddingBusinessConfig, service:ModelService|undefined):TextChunkingConfig {
  const size=Math.min(800,Math.max(1,Math.floor((embeddingInputBudget(config,service)-documentPrefixBytes(service)-16)/4)))
  return {mode:'auto',size,overlap:Math.min(100,Math.floor(size/8))}
}
export function ingestionForSubmission(config:IngestionConfig,services:ModelService[], useIndexBudget = false):IngestionConfig {
  // New GUI operations use the model capability. Existing accepted job snapshots
  // keep their frozen budgets in the backend and never pass through this helper.
  const embedding={...config.embedding,max_input_tokens:useIndexBudget ? config.embedding.max_input_tokens : null},service=services.find(item=>item.id===embedding.model_id)
  // A saved index may include an assisted segmenter's internal fingerprint.
  // Only the explicitly chosen service and one-shot consent can authorize a new request.
  const { mode, size, overlap } = embedding.text_chunking
  return {...config,parser:{...config.parser},embedding:{...embedding,
    text_chunking:mode==='auto'?autoTextChunking(embedding,service):{mode, size, overlap}}}
}

export function defaultIngestion(): IngestionConfig {
  return {
    parser: { enabled: true, model_id: null, ocr_mode: 'auto', language: 'ch', enable_table: true,
      enable_formula: true, page_range: null, request_chunking: { mode: 'auto', pages_per_chunk: null } },
    embedding: { enabled: false, model_id: null, dimension: null, max_input_tokens: null, text_chunking: { mode: 'auto', size: 124, overlap: 15 } },
  }
}
export function ingestionRevisions(config: IngestionConfig, services: ModelService[]) {
  const ids = [config.parser.enabled && config.parser.model_id, config.embedding.enabled && config.embedding.model_id]
  return Object.fromEntries(services.filter(service => ids.includes(service.id)).map(service => [service.id, service.revision]))
}
export function ingestionError(config: IngestionConfig, services: ModelService[]) {
  for (const [type, role] of [['ocr', config.parser], ['embedding', config.embedding]] as const) {
    if (!role.enabled) continue
    const service = services.find(item => item.id === role.model_id)
    if (!service || service.type !== type || !service.enabled || service.archived)
      return type === 'ocr' ? '请选择有效且已启用的 OCR / 解析模型。' : '请选择有效且已启用的向量模型。'
    if(type==='ocr'&&config.parser.request_chunking.mode==='custom'){
      const maximum=service.capabilities.max_pages_per_request||service.capabilities.per_file_pages
      if(maximum&&Number(config.parser.request_chunking.pages_per_chunk)>maximum)return '每片页数不可超过所选模型的 '+maximum+' 页限制。'
    }
    if (type === 'embedding' && (!config.embedding.dimension ||
        !service.capabilities.supported_dimensions?.includes(config.embedding.dimension))) return '所选向量维度尚未确认或不受当前模型支持，请先测试服务并选择有效维度。'
    if (type === 'embedding') {
      const budget=config.embedding.max_input_tokens
      if (budget!=null&&(!Number.isInteger(budget)||budget<32||budget>128000||budget>modelInputLimit(service))) return `本次输入预算须为 32–${Math.min(128000,modelInputLimit(service))} 的整数，不能超过模型能力上限。`
      if (embeddingInputBudget(config.embedding,service)<documentPrefixBytes(service)+20) return '本次输入预算不足以容纳模型前缀与安全余量。'
    }
  }
  if(config.parser.enabled&&config.parser.page_range!==null&&!config.parser.page_range.trim())return '请填写指定原文件页码。'
  if(config.parser.enabled&&config.parser.page_range!==null&&!/^[1-9]\d*(?:-[1-9]\d*)?(?:,[1-9]\d*(?:-[1-9]\d*)?)*$/.test(config.parser.page_range.replace(/\s/g,'')))return '原文件页码格式应为 2,4-6。'
  if (config.parser.enabled && config.parser.request_chunking.mode === 'custom' &&
      (!Number.isInteger(config.parser.request_chunking.pages_per_chunk) || Number(config.parser.request_chunking.pages_per_chunk) < 1)) return '每片页数必须是正整数。'
  const chunk = config.embedding.text_chunking
  if (config.embedding.enabled && (chunk.mode==='custom' || chunk.mode==='structured') && (!Number.isInteger(chunk.size) || chunk.size < 1 || chunk.size > 100000 || !Number.isInteger(chunk.overlap) || chunk.overlap < 0 || chunk.overlap >= chunk.size))
    return '文本切块大小须为 1 至 100000 的整数，重叠大小须非负且小于切块大小。'
  return ''
}
