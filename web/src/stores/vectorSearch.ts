import { computed, ref, watch } from 'vue'
import { defineStore } from 'pinia'
import type {
  VectorDocumentHit,
  VectorErrorPayload,
  VectorFilters,
  VectorPassage,
  VectorPassageTarget,
  VectorRankBy,
  VectorSearchMode,
  VectorSearchResponse,
  VectorStatusProgress,
  VectorStatusResponse,
} from '../../electron/contracts'
import { useWorkbenchStore } from './workbench'
import { useModelStore } from './models'

export type CatalogueSearchMode = 'normal' | 'vector'

export interface ExpandedRowState {
  open: boolean
  loading: boolean
  error: string
  total: number
  hasMore: boolean
  stale: boolean
  passages: VectorPassage[]
  position?: number
  nextOffset?: number
}

// Document batches include the first hit again. Identical text or a shared
// source page alone does not identify a chunk.
function isBestPassage(passage: VectorPassage, best: VectorPassage) {
  if (best.chunkId || passage.chunkId) return best.chunkId === passage.chunkId
  return best.granularity === 'page' && passage.granularity === 'page' && best.pageNo === passage.pageNo
}

export const vectorTextFields = {
  title: '题名', author: '责任者', archive: '馆藏', identifier: '档号', publisher: '出版者', pub_place: '出版地',
} as const
export const vectorTextKeys = Object.keys(vectorTextFields) as (keyof typeof vectorTextFields)[]
export type VectorChipKey = keyof typeof vectorTextFields | 'docType' | 'tag' | 'isbn' | 'pubYear' | 'unknownYearOnly' | 'itemTime' | 'pageTime' | 'confirmedOnly' | 'customConditions'

function copyFilters(value: VectorFilters): VectorFilters {
  const result = { ...value }
  if (value.customConditions) result.customConditions = value.customConditions.map(rule => ({ ...rule }))
  return result
}

export const emptyVectorFilters = (): VectorFilters => ({
  docType: '',
  tag: '',
  isbn: '',
  pubFrom: '',
  pubTo: '',
  unknownYearOnly: false,
  itemTimeFrom: '',
  itemTimeTo: '',
  timeFrom: '',
  timeTo: '',
  confirmedOnly: false,
})

export function formatVectorScopeSummary(scope: number[] | null, f: VectorFilters): string {
  const parts: string[] = []
  if (scope !== null) parts.push(`圈定 ${scope.length} 部`)
  for (const key of vectorTextKeys) if (f[key]) parts.push(vectorTextFields[key] + '：' + f[key])
  if (f.customConditions?.length) parts.push('著录字段 ' + f.customConditions.length + ' 项')
  if (f.docType) parts.push(`类型：${f.docType}`)
  if (f.tag) parts.push(`标签：${f.tag}`)
  if (f.isbn) parts.push(`ISBN：${f.isbn}`)
  if (f.unknownYearOnly) parts.push('出版年：时间不详')
  else if (f.pubFrom || f.pubTo) parts.push(`出版年：${f.pubFrom || '…'}–${f.pubTo || '…'}`)
  if (f.itemTimeFrom || f.itemTimeTo) parts.push(`条目时间：${f.itemTimeFrom || '…'}–${f.itemTimeTo || '…'}`)
  if (f.timeFrom || f.timeTo) parts.push(`页面年代：${f.timeFrom || '…'}–${f.timeTo || '…'}`)
  if (f.confirmedOnly) parts.push('仅已确认')
  return parts.length ? parts.join(' · ') : '全部文献'
}

function filterFingerprint(scope: number[] | null, f: VectorFilters): string {
  return JSON.stringify({ scope: scope === null ? null : [...scope].sort((a, b) => a - b), f })
}

export const useVectorSearchStore = defineStore('vectorSearch', () => {
  const mode = ref<CatalogueSearchMode>('normal')
  const queryDraft = ref('')
  const rankBy = ref<VectorRankBy>('document')
  const searchMode = ref<VectorSearchMode>('exact')
  const retrieval = ref<'vector' | 'hybrid'>('vector')
  const lexicalQuery = ref('')
  const rerankServiceId = ref('')
  const rerankLimit = ref<20 | 50>(20)
  const allowRerank = ref(false)
  const models = useModelStore()
  const rerankServices = computed(() => models.services.filter(s => s.type === 'rerank' && s.enabled &&
    !s.archived && !s.paused && !s.read_only && s.revision))
  const reranker = computed(() => rerankServices.value.find(s => s.id === rerankServiceId.value))
  const filters = ref<VectorFilters>(emptyVectorFilters())
  const scopeIds = ref<number[] | null>(null)
  const ignoredNormalConditions = ref(false)
  const limit = ref<10 | 20 | 50>(20)
  const status = ref<VectorStatusResponse | null>(null)
  const statusLoading = ref(false)
  const statusProgress = ref<{ completed: number; total: number } | null>(null)
  const earlyTarget = ref<NonNullable<VectorStatusProgress['queryBinding']> & {
    generation: string; filterKey: string; state: 'ready'; reason: ''
  } | null>(null)
  const statusStopped = ref(false)
  const coverageFilterKey = ref('')
  const filterDraftHint = ref('')
  const searching = ref(false)
  const activeRequestId = ref<string | null>(null)
  const statusError = ref<VectorErrorPayload | null>(null)
  const requestError = ref<VectorErrorPayload | null>(null)
  const error = computed(() => statusError.value ?? requestError.value)
  const lastResult = ref<VectorSearchResponse | null>(null)
  const lastResultScopeSummary = ref('')
  const lastResultFilterKey = ref('')
  const lastResultOptionsKey = ref('')
  const activeRowKey = ref<number | string | null>(null)
  const expandedRows = ref<Record<VectorPassageTarget, ExpandedRowState>>({})
  const staleNotice = ref(false)
  const boundGeneration = ref('')

  let statusSerial = 0
  let searchSerial = 0
  let filterDebounceTimer: ReturnType<typeof setTimeout> | undefined
  let filterRefreshPending = false
  const passageRequests = new Map<VectorPassageTarget, symbol>()

  function clearFilterDebounce() {
    if (filterDebounceTimer !== undefined) {
      clearTimeout(filterDebounceTimer)
      filterDebounceTimer = undefined
    }
    filterRefreshPending = false
  }

  function validateDraftFilters(f: VectorFilters): string {
    const checkYear = (val: string, label: string) => {
      const trimmed = val.trim()
      if (!trimmed) return ''
      if (!/^[0-9]{1,4}$/.test(trimmed) || Number(trimmed) < 1) return `${label}请输入 1–9999 年。`
      return ''
    }
    if (!f.unknownYearOnly) {
      const pfErr = checkYear(f.pubFrom, '出版年')
      if (pfErr) return pfErr
      const ptErr = checkYear(f.pubTo, '出版年')
      if (ptErr) return ptErr
      if (f.pubFrom.trim() && f.pubTo.trim() && Number(f.pubFrom) > Number(f.pubTo)) {
        return '出版年起止年份无效，起始年不能大于结束年。'
      }
    }
    const tfErr = checkYear(f.timeFrom, '页面年代')
    if (tfErr) return tfErr
    const ttErr = checkYear(f.timeTo, '页面年代')
    if (ttErr) return ttErr
    if (f.timeFrom.trim() && f.timeTo.trim() && Number(f.timeFrom) > Number(f.timeTo)) {
      return '页面年代起止年份无效，起始年不能大于结束年。'
    }
    const itf = (f.itemTimeFrom || '').trim()
    const itt = (f.itemTimeTo || '').trim()
    if (itf && itt && /^\d{1,4}$/.test(itf) && /^\d{1,4}$/.test(itt) && Number(itf) > Number(itt)) {
      return '条目时间起始不能晚于结束。'
    }
    const compactIsbn = f.isbn.trim().replace(/[-\s]/g, '')
    if (compactIsbn && !/^(?:[0-9]{13}|[0-9]{9}[0-9Xx])$/.test(compactIsbn)) {
      return '请输入完整的 10 位或 13 位 ISBN。'
    }
    return ''
  }

  const hasResult = computed(() => Boolean(lastResult.value && lastResult.value.rows.length > 0))
  const isStale = computed(() => staleNotice.value || Boolean(lastResult.value?.stale))
  // The displayed ranking belongs to the last completed query, independently of the form.
  const resultRankBy = computed(() => lastResult.value?.rankBy ?? 'document')
  const rows = computed(() => (lastResult.value?.rows ?? []).map(hit => {
    const target = hit.groupId ?? hit.docId
    const expanded = expandedRows.value[target]
    const documentRow = resultRankBy.value === 'document'
    const position = expanded?.position ?? 1
    const loaded = expanded?.passages.length || 1
    // The backend count can include invalid candidates until the last batch.
    const more = expanded?.hasMore ?? (hit.passageCount > 1)
    const canMove = documentRow && !isStale.value && !expanded?.loading
    return {
      hit, key: hit.hitId ?? hit.docId, target, expanded,
      canExpand: documentRow || hit.passageCount > 1,
      passage: documentRow && expanded?.passages[position - 1] || hit.bestPassage,
      position,
      total: documentRow && !more && !expanded?.stale ? loaded : null,
      canPrevious: canMove && position > 1,
      canNext: canMove && (position < loaded || more),
    }
  }))
  const coverage = computed(() => status.value?.coverage ?? null)
  const currentFilterKey = computed(() => filterFingerprint(scopeIds.value, filters.value))
  const queryTarget = computed(() => status.value ??
    (earlyTarget.value?.filterKey === currentFilterKey.value ? earlyTarget.value : null))
  const serviceInfo = computed(() => queryTarget.value?.service ?? null)
  const fulltextOnly = computed(() => rankBy.value === 'passage' && retrieval.value === 'hybrid' &&
    queryTarget.value?.state === 'no_vectors_in_scope' && !!queryTarget.value.spaceId && !!serviceInfo.value?.serviceId)
  const wantsRerank = computed(() => rankBy.value === 'passage' && !!rerankServiceId.value &&
    !fulltextOnly.value && scopeIds.value?.length !== 0)
  const authorized = computed(() => !wantsRerank.value || Boolean(allowRerank.value && reranker.value))
  const optionsKey = computed(() => JSON.stringify([rankBy.value, searchMode.value, retrieval.value,
    lexicalQuery.value, rerankServiceId.value, reranker.value?.revision, rerankLimit.value]))
  watch([mode, queryDraft, currentFilterKey, optionsKey, fulltextOnly], () => { allowRerank.value = false }, { flush: 'sync' })
  const supplementReady = computed(() => !statusLoading.value && !filterDraftHint.value
    && !!status.value && coverageFilterKey.value === currentFilterKey.value)
  const filtersDifferFromLastResult = computed(() =>
    Boolean(lastResult.value && lastResultFilterKey.value && currentFilterKey.value !== lastResultFilterKey.value),
  )
  // Compare with the submitted choices, not the mode actually used after a fallback or local rescan.
  const optionsDifferFromLastResult = computed(() => {
    if (!lastResult.value) return false
    if (queryDraft.value.trim() !== lastResult.value.query) return true
    return rankBy.value === 'passage' && resultRankBy.value === 'passage' &&
      !!lastResultOptionsKey.value && optionsKey.value !== lastResultOptionsKey.value
  })
  const canSubmit = computed(() => {
    const workbench = useWorkbenchStore()
    return Boolean(
      workbench.real &&
      workbench.generation &&
      !searching.value && authorized.value &&
      queryTarget.value &&
      queryTarget.value.generation === workbench.generation &&
      (queryTarget.value.state === 'ready' || fulltextOnly.value || scopeIds.value?.length === 0),
    )
  })

  function syncFromNormalApplied() {
    const workbench = useWorkbenchStore()
    const applied = workbench.applied
    filters.value = {
      docType: applied.docType || '',
      tag: applied.tag || '',
      isbn: applied.isbn || '',
      pubFrom: applied.pubFrom || '',
      pubTo: applied.pubTo || '',
      unknownYearOnly: Boolean(applied.unknownYearOnly),
      itemTimeFrom: applied.itemTimeFrom || '',
      itemTimeTo: applied.itemTimeTo || '',
      timeFrom: applied.timeFrom || '',
      timeTo: applied.timeTo || '',
      confirmedOnly: Boolean(applied.confirmedOnly),
    }
    scopeIds.value = workbench.scopeIds === null ? null : [...workbench.scopeIds]
    ignoredNormalConditions.value = Boolean(
      applied.keyword.trim() || applied.conditions.length || applied.customConditions?.length ||
      (applied.textSource && applied.textSource !== 'adopted'),
    )
  }

  function resetForLibrary(generation: string) {
    if (boundGeneration.value === generation) return
    if (activeRequestId.value && window.shiliao?.vector) {
      void window.shiliao.vector.cancel(activeRequestId.value).catch(() => {})
    }
    boundGeneration.value = generation
    clearFilterDebounce()
    filterDraftHint.value = ''
    statusSerial++
    searchSerial++
    passageRequests.clear()
    activeRequestId.value = null
    searching.value = false
    statusLoading.value = false
    statusProgress.value = null
    earlyTarget.value = null
    statusStopped.value = false
    status.value = null
    statusError.value = null
    requestError.value = null
    queryDraft.value = ''
    rankBy.value = 'document'
    searchMode.value = 'exact'
    retrieval.value = 'vector'
    lexicalQuery.value = ''
    rerankServiceId.value = ''
    rerankLimit.value = 20
    allowRerank.value = false
    lastResult.value = null
    lastResultScopeSummary.value = ''
    lastResultFilterKey.value = ''
    lastResultOptionsKey.value = ''
    activeRowKey.value = null
    expandedRows.value = {}
    staleNotice.value = false
    filters.value = emptyVectorFilters()
    scopeIds.value = null
    ignoredNormalConditions.value = false
  }

  function markLibraryChanged(generation: string) {
    if (generation !== boundGeneration.value) return
    allowRerank.value = false
    if (lastResult.value) staleNotice.value = true
    // The catalogue refreshes on mount. A background import should not start
    // a new full coverage scan on every reader-change poll while it is hidden.
    if (mode.value === 'vector' && useWorkbenchStore().activeNav === 'catalogue') void refreshStatus()
  }

  function refreshStatus() {
    return readStatus()
  }

  async function readStatus(onReady?: () => void) {
    clearFilterDebounce()
    const workbench = useWorkbenchStore()
    const serial = ++statusSerial
    status.value = null
    earlyTarget.value = null
    statusProgress.value = null
    statusStopped.value = false
    statusError.value = null
    filterDraftHint.value = ''
    if (!workbench.real || !workbench.generation || !window.shiliao?.vector) {
      statusLoading.value = false
      return null
    }
    const epoch = workbench.generation
    statusLoading.value = true
    try {
      const api = window.shiliao.vector
      const query = copyFilters(filters.value)
      const requestedKey = currentFilterKey.value
      const scope = scopeIds.value === null ? null : [...scopeIds.value]
      let cursor: string | undefined
      while (serial === statusSerial && epoch === workbench.generation) {
        const envelope = api.statusPage
          ? await api.statusPage(epoch, query, scope, cursor)
          : await api.status(epoch, query, scope)
        if (serial !== statusSerial || epoch !== workbench.generation) return null
        if (!envelope.ok) {
          statusError.value = envelope.error
          return null
        }
        if (envelope.result.generation !== epoch) return null
        if ('coverageProgress' in envelope.result) {
          const { completed, total } = envelope.result.coverageProgress
          if (!envelope.result.cursor || completed <= (statusProgress.value?.completed ?? 0) || completed >= total) {
            throw new Error('核对进度异常，请刷新向量状态。')
          }
          statusProgress.value = { completed, total }
          const binding = envelope.result.queryBinding
          earlyTarget.value = binding?.spaceId && binding.service?.serviceId && binding.service.revision
            ? { ...binding, generation: epoch, filterKey: requestedKey, state: 'ready', reason: '' } : null
          if (earlyTarget.value) {
            if (requestError.value?.code === 'service_not_ready') requestError.value = null
            onReady?.()
          }
          cursor = envelope.result.cursor
          continue
        }
        coverageFilterKey.value = requestedKey
        status.value = envelope.result
        if (requestError.value?.code === 'service_mismatch' || requestError.value?.code === 'service_not_ready') requestError.value = null
        return envelope.result
      }
      return null
    } catch (exc) {
      if (serial === statusSerial && epoch === workbench.generation) {
        statusError.value = { code: 'internal_error', message: exc instanceof Error ? exc.message : String(exc), retryable: true }
      }
      return null
    } finally {
      if (serial === statusSerial) {
        earlyTarget.value = null
        statusLoading.value = false
        statusProgress.value = null
      }
    }
  }

  function stopStatus() {
    clearFilterDebounce()
    statusSerial++
    statusStopped.value = statusLoading.value
    earlyTarget.value = null
    statusLoading.value = false
    statusProgress.value = null
  }

  function setMode(next: CatalogueSearchMode) {
    if (mode.value === next) return
    mode.value = next
    if (next === 'vector') {
      syncFromNormalApplied()
      requestError.value = null
      void refreshStatus()
    } else stopStatus()
  }

  function clearScope() {
    scopeIds.value = null
    void refreshStatus()
  }

  function removeFilter(key: VectorChipKey) {
    const next = { ...filters.value }
    if (key === 'pubYear') { next.pubFrom = ''; next.pubTo = '' }
    else if (key === 'itemTime') { next.itemTimeFrom = ''; next.itemTimeTo = '' }
    else if (key === 'pageTime') { next.timeFrom = ''; next.timeTo = '' }
    else if (key === 'unknownYearOnly') next.unknownYearOnly = false
    else if (key === 'confirmedOnly') next.confirmedOnly = false
    else if (key === 'customConditions') delete next.customConditions
    else next[key] = ''
    filters.value = next
    void refreshStatus()
  }

  function updateFilters(patch: Partial<VectorFilters>, options: { debounce?: boolean } = {}) {
    filters.value = { ...filters.value, ...patch }
    const draftHint = validateDraftFilters(filters.value)
    if (draftHint) {
      clearFilterDebounce()
      // GUI-VECTOR-011: Keep the last valid status while typing incomplete ISBN/year filters.
      filterDraftHint.value = draftHint
      return
    }
    filterDraftHint.value = ''
    if (options.debounce) {
      if (filterDebounceTimer !== undefined) clearTimeout(filterDebounceTimer)
      filterRefreshPending = true
      filterDebounceTimer = setTimeout(() => {
        filterDebounceTimer = undefined
        filterRefreshPending = false
        void refreshStatus()
      }, 250)
      return
    }
    void refreshStatus()
  }

  async function cancelSearch() {
    const requestId = activeRequestId.value
    searchSerial++
    activeRequestId.value = null
    searching.value = false
    requestError.value = { code: 'cancelled', message: '已取消本次向量检索；保留原输入与上一次结果。', retryable: false }
    if (requestId && window.shiliao?.vector) {
      await window.shiliao.vector.cancel(requestId).catch(() => {})
    }
  }

  async function submitSearch(options: { reuseCache?: boolean; targetLimit?: 10 | 20 | 50; rescan?: VectorSearchMode } = {}): Promise<boolean> {
    const workbench = useWorkbenchStore()
    if (!workbench.real || !workbench.generation || !window.shiliao?.vector) {
      requestError.value = { code: 'demo_unsupported', message: '合成演示库不执行云端向量检索，请打开已建立索引的真实资料库。', retryable: false }
      return false
    }

    const local = Boolean(options.reuseCache || options.rescan)
    const sessionId = local ? lastResult.value?.queryId : undefined
    if (local && !sessionId) return false
    if (options.rescan && (options.reuseCache || resultRankBy.value !== 'passage' || isStale.value ||
      lastResult.value?.retrieval === 'fulltext' || searching.value)) return false
    const submittedRankBy = local ? resultRankBy.value : rankBy.value
    const queryText = local && lastResult.value ? lastResult.value.query : queryDraft.value.trim()
    if (!queryText) {
      requestError.value = { code: 'empty_query', message: '请输入要检索的自然语言问题。', retryable: false }
      return false
    }

    // GUI-VECTOR-001: Never submit a fresh remote query before local service status is loaded and ready.
    if (!local) {
      if (filterDraftHint.value) {
        requestError.value = { code: 'invalid_filter', message: filterDraftHint.value, retryable: false }
        return false
      }
      if (filterRefreshPending) {
        clearFilterDebounce()
        const requestedKey = currentFilterKey.value
        const selectedOptions = optionsKey.value
        const generation = workbench.generation
        const expectedSerial = statusSerial + 1
        // The first verified target can release this submit. The count
        // continues independently and must never trigger another request.
        await new Promise<void>(resolve => { void readStatus(resolve).finally(resolve) })
        if (expectedSerial !== statusSerial || generation !== workbench.generation ||
          requestedKey !== currentFilterKey.value || queryText !== queryDraft.value.trim() ||
          selectedOptions !== optionsKey.value) return false
      }
    }
    const currentStatus = queryTarget.value
    if (!local) {
      if (!currentStatus || currentStatus.generation !== workbench.generation) {
        requestError.value = { code: 'service_not_ready', message: '正在读取当前向量服务，请等待接收服务显示就绪后再检索。', retryable: false }
        if (!statusLoading.value) void refreshStatus()
        return false
      }
      if (currentStatus.state !== 'ready' && !fulltextOnly.value && scopeIds.value?.length !== 0) {
        requestError.value = { code: currentStatus.state, message: currentStatus.reason || '当前向量索引尚未就绪，未发送查询。', retryable: false }
        return false
      }
      if (!authorized.value) {
        requestError.value = { code: 'rerank_permission', message: '请单独确认本次重排的发送范围，或选择不重排。', retryable: false }
        return false
      }
    }

    // Supersede any in-flight search request cleanly.
    if (activeRequestId.value) {
      const oldId = activeRequestId.value
      activeRequestId.value = null
      void window.shiliao.vector.cancel(oldId).catch(() => {})
    }

    const serial = ++searchSerial
    const epoch = workbench.generation
    const requestId = `vec-${crypto.randomUUID()}`
    const requestedLimit = options.targetLimit ?? limit.value
    const submittedFilters = copyFilters(filters.value)
    const submittedScope = scopeIds.value === null ? null : [...scopeIds.value]
    const submittedOptionsKey = optionsKey.value
    const rerank = !local && wantsRerank.value && allowRerank.value ? reranker.value : undefined
    if (!options.reuseCache) allowRerank.value = false
    activeRequestId.value = requestId
    searching.value = true
    requestError.value = null

    try {
      const envelope = await window.shiliao.vector.search(options.rescan && sessionId ? {
        generation: epoch, requestId, limit: requestedLimit, rescanQueryId: sessionId, searchMode: options.rescan,
      } : {
        generation: epoch,
        requestId,
        query: queryText,
        rankBy: submittedRankBy,
        filters: submittedFilters,
        scope: submittedScope,
        limit: requestedLimit,
        ...(sessionId ? { reuseQueryId: sessionId } : {}),
        ...(!local && submittedRankBy === 'passage' ? {
          searchMode: searchMode.value, retrieval: retrieval.value,
          ...(retrieval.value === 'hybrid' && lexicalQuery.value.trim() ? { lexicalQuery: lexicalQuery.value.trim() } : {}),
          ...(rerank ? {
            rerankServiceId: rerank.id, rerankRevision: rerank.revision, allowRerank: true, rerankLimit: rerankLimit.value,
          } : {}),
        } : {}),
        ...(!local && currentStatus ? {
          expectedSpaceId: currentStatus.spaceId,
          expectedServiceId: currentStatus.service?.serviceId ?? null,
          expectedServiceRevision: currentStatus.service?.revision ?? null,
        } : {}),
      })
      if (serial !== searchSerial || epoch !== workbench.generation) return false
      if (!envelope.ok) {
        if (local && ['session_stale', 'session_expired'].includes(envelope.error.code)) {
          staleNotice.value = true
        }
        requestError.value = envelope.error.code === 'timeout'
          ? {
              code: 'timeout',
              message: options.rescan ? '本地重新排名超时。可再次选择本地检索方式，无需重新发送问题。' : options.reuseCache
                ? '读取本次检索缓存超时。可重新选择显示数量，不会再次发送问题。'
                : '向量检索等待超过 45 秒，已请求停止。可缩小文献范围后重试。重试会再次向模型发送问题。',
              retryable: !local && !rerank,
            }
          : local || rerank ? { ...envelope.error, retryable: false } : envelope.error
        if (envelope.error.code === 'service_mismatch' || envelope.error.code === 'service_disabled') {
          void refreshStatus()
        }
        return false
      }
      const result = envelope.result
      if (result.generation !== epoch) return false
      if ((result.rankBy ?? 'document') !== submittedRankBy ||
          (options.reuseCache && result.queryId !== sessionId) ||
          (submittedRankBy === 'passage' && result.rows.some(hit => !hit.hitId || !hit.groupId))) {
        requestError.value = { code: 'invalid_result', message: '返回结果与本次排名方式或检索会话不符，请重新检索。', retryable: false }
        return false
      }
      limit.value = requestedLimit
      lastResult.value = result
      staleNotice.value = Boolean(result.stale || (local && staleNotice.value))
      workbench.registerRecords(result.rows.map((row: VectorDocumentHit) => row.document))
      if (!local) {
        lastResultScopeSummary.value = formatVectorScopeSummary(submittedScope, submittedFilters)
        lastResultFilterKey.value = filterFingerprint(submittedScope, submittedFilters)
        lastResultOptionsKey.value = submittedOptionsKey
      }
      if (!options.reuseCache) {
        expandedRows.value = {}
        passageRequests.clear()
      }
      if (!options.reuseCache || !rows.value.some(row => row.key === activeRowKey.value)) {
        activeRowKey.value = rows.value[0]?.key ?? null
      }
      return true
    } catch (exc) {
      if (serial === searchSerial && epoch === workbench.generation) {
        requestError.value = { code: 'network_error', message: exc instanceof Error ? exc.message : String(exc), retryable: !local && !rerank }
      }
      return false
    } finally {
      if (serial === searchSerial) {
        searching.value = false
        if (activeRequestId.value === requestId) activeRequestId.value = null
      }
    }
  }

  function setLimit(nextLimit: 10 | 20 | 50) {
    if (limit.value === nextLimit) return
    if (lastResult.value && lastResult.value.queryId && !lastResult.value.emptyReason && !searching.value) {
      void submitSearch({ reuseCache: true, targetLimit: nextLimit })
      return
    }
    limit.value = nextLimit
  }

  async function movePassage(target: VectorPassageTarget, step: -1 | 1) {
    const row = rows.value.find(item => item.target === target)
    if (!row || !(step === 1 ? row.canNext : row.canPrevious)) return
    const position = row.position + step
    if (row.expanded && position <= row.expanded.passages.length) {
      row.expanded.position = position
      row.expanded.error = ''
      return
    }
    await loadPassages(target, false, true)
  }

  async function loadPassages(target: VectorPassageTarget, reset = false, advance = false) {
    const workbench = useWorkbenchStore()
    const current = lastResult.value
    if (!current || !current.queryId || !workbench.real || !window.shiliao?.vector) return
    const row = rows.value.find(item => item.target === target)
    if (!row?.canExpand || row.expanded?.loading || isStale.value) return
    const existing = row.expanded
    const offset = reset ? 0 : (existing?.nextOffset ?? existing?.passages.length ?? 0)
    const request = Symbol()
    passageRequests.set(target, request)
    const epoch = workbench.generation
    const queryId = current.queryId
    const pending = () => passageRequests.get(target) === request &&
      epoch === workbench.generation && lastResult.value?.queryId === queryId

    expandedRows.value = {
      ...expandedRows.value,
      [target]: {
        open: !advance,
        loading: true,
        error: '',
        total: existing?.total ?? 0,
        hasMore: existing?.hasMore ?? (row.hit.passageCount > 1),
        stale: existing?.stale ?? false,
        passages: reset ? [] : (existing?.passages ?? []),
        nextOffset: offset,
        position: reset ? 1 : row.position,
      },
    }

    try {
      const envelope = await window.shiliao.vector.passages(epoch, queryId, target, offset, 5)
      if (!pending()) return
      if (!envelope.ok) {
        const isStaleError = envelope.error.code === 'session_stale' || envelope.error.code === 'session_expired'
        if (isStaleError) staleNotice.value = true
        expandedRows.value = {
          ...expandedRows.value,
          [target]: {
            ...expandedRows.value[target],
            loading: false,
            stale: isStaleError || expandedRows.value[target].stale,
            hasMore: isStaleError ? false : expandedRows.value[target].hasMore,
            error: envelope.error.message,
          },
        }
        return
      }
      // CORE-VECTOR-003: Never append a stale batch onto an older snapshot's passage list.
      const batch = envelope.result
      if (batch.stale || isStale.value || (batch.generation && batch.generation !== epoch) ||
          batch.queryId !== queryId || batch.docId !== row.hit.docId ||
          batch.groupId !== row.hit.groupId) {
        staleNotice.value = true
        expandedRows.value = {
          ...expandedRows.value,
          [target]: {
            ...expandedRows.value[target],
            loading: false,
            stale: true,
            hasMore: false,
            error: '资料库正文或元数据已更新，请重新检索后再继续加载片段。',
          },
        }
        return
      }
      if ((batch.offset != null && batch.offset !== offset) || (batch.hasMore && !batch.passages.length)) {
        throw new Error('片段位置与本次请求不符，请重试。')
      }
      const state = expandedRows.value[target]
      const passages = [...state.passages]
      if (resultRankBy.value === 'document') {
        if (!passages.length) passages.push(row.hit.bestPassage)
        passages.push(...batch.passages.filter(p => !isBestPassage(p, row.hit.bestPassage)))
      } else {
        passages.push(...batch.passages)
      }
      expandedRows.value = {
        ...expandedRows.value,
        [target]: {
          open: state.open,
          loading: false,
          error: '',
          total: batch.total,
          hasMore: batch.hasMore,
          stale: false,
          passages,
          nextOffset: offset + batch.passages.length,
          position: advance && row.position < passages.length ? row.position + 1 : state.position,
        },
      }
      // A short first batch can contain only the already visible best hit.
      if (advance && !offset && batch.hasMore && passages.length === 1) {
        await loadPassages(target, false, true)
      }
    } catch (exc) {
      if (!pending()) return
      expandedRows.value = {
        ...expandedRows.value,
        [target]: {
          ...expandedRows.value[target],
          loading: false,
          error: exc instanceof Error ? exc.message : String(exc),
        },
      }
    }
  }

  function toggleExpand(target: VectorPassageTarget) {
    const existing = expandedRows.value[target]
    if (existing?.open) {
      expandedRows.value = { ...expandedRows.value, [target]: { ...existing, open: false } }
      return
    }
    if (existing && (existing.loading || (existing.passages.length > 0 && !existing.error))) {
      expandedRows.value = { ...expandedRows.value, [target]: { ...existing, open: true } }
      return
    }
    void loadPassages(target, true)
  }

  return {
    mode, queryDraft, filters, scopeIds, ignoredNormalConditions, limit, statusProgress, statusStopped, stopStatus, supplementReady,
    status, statusLoading, filterDraftHint, searching, activeRequestId, error, lastResult,
    lastResultScopeSummary, filtersDifferFromLastResult, optionsDifferFromLastResult, canSubmit,
    rankBy, resultRankBy, rows, activeRowKey, expandedRows, staleNotice, hasResult, serviceInfo, coverage, isStale,
    searchMode, retrieval, lexicalQuery, rerankServiceId, rerankLimit, allowRerank, rerankServices, reranker, fulltextOnly, wantsRerank,
    setMode, syncFromNormalApplied, resetForLibrary, markLibraryChanged,
    refreshStatus, clearScope, removeFilter, updateFilters,
    submitSearch, cancelSearch, setLimit, toggleExpand, loadPassages, movePassage,
  }
})
