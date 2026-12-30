<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  AlertTriangle,
  BookOpen,
  CheckCircle2,
  ChevronDown,
  ExternalLink,
  FileDown,
  Link2,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  Send,
  Unlink,
} from '@lucide/vue'
import { Alert, AlertDescription } from '@/components/ui/alert'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Field, FieldLabel } from '@/components/ui/field'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { Checkbox } from '@/components/ui/checkbox'
import type { DemoDocument } from '../domain/catalogue'
import { useLibraryStore } from '../stores/library'
import type {
  ZoteroBridgeStatus,
  ZoteroCandidateItem,
  ZoteroCommitResult,
  ZoteroCreatePreview,
  ZoteroDocumentLinkRow,
  ZoteroLibraryDescriptor,
  ZoteroUpdatePreview,
  ZoteroWordHandoffStatus,
} from '../../electron/contracts'

const props = defineProps<{ targets: DemoDocument[]; opener?: HTMLElement }>()
const emit = defineEmits<{ close: [] }>()

const library = useLibraryStore()
const generation = computed(() => library.value.generation)
const windowAvailable = Boolean(window.shiliao?.zotero)
const epoch = generation.value
const docIds = props.targets.map((doc) => doc.id)
const content = ref<HTMLElement>()
// A context-menu item can disappear before the lazy dialog finishes mounting.
const opener = props.opener ?? document.activeElement
let disposed = false
let searchRequest = 0
let pollRevision = 0
const current = () => !disposed && library.ready && generation.value === epoch
const failure = (exc: unknown) => (exc instanceof Error ? exc.message : String(exc))
function restoreFocus(event: Event) {
  if (generation.value === epoch && opener instanceof HTMLElement && opener !== document.body && opener.isConnected) {
    event.preventDefault()
    opener.focus({ preventScroll: true })
  }
}
function close() {
  if (!busy.value) emit('close')
}

type SubView = 'overview' | 'search' | 'create-preview' | 'update-preview'
const view = ref<SubView>('overview')

const loading = ref(false)
const busy = ref(false)
const error = ref('')
const notice = ref('')

const bridge = ref<ZoteroBridgeStatus | null>(null)
const rows = ref<ZoteroDocumentLinkRow[]>([])
const selectedLibraryKey = ref('user')

// Search & bind state
const searchDocId = ref<number | null>(null)
const searchQuery = ref('')
const searchLoading = ref(false)
const candidates = ref<ZoteroCandidateItem[]>([])

// Create preview state
const createFields = {
  title: '题名',
  author: '责任者（单字段核对）',
  date: '日期',
  publisher: '出版社',
  place: '出版地',
  ISBN: 'ISBN',
  archive: '馆藏机构',
  archiveLocation: '馆藏全宗',
  callNumber: '档号／索书号',
  extra: '附加信息',
} as const
const createPreview = ref<ZoteroCreatePreview | null>(null)
const createDrafts = ref<
  Record<
    number,
    {
      itemType: string
      title: string
      author: string
      publisher: string
      place: string
      date: string
      ISBN: string
      archive: string
      archiveLocation: string
      callNumber: string
      extra: string
    }
  >
>({})
const commitResult = ref<ZoteroCommitResult | null>(null)
const activeBatchRequestId = ref<string | null>(null)

// Update preview state
const updatePreview = ref<ZoteroUpdatePreview | null>(null)
const updateSelections = ref<Record<number, Record<string, boolean>>>({})

// Word handoff state
const handoff = ref<ZoteroWordHandoffStatus | null>(null)
let pollTimer = 0
let tickTimer = 0

const availableLibraries = computed<ZoteroLibraryDescriptor[]>(() => {
  const libs = bridge.value?.libraries ?? []
  return libs.length ? libs : [{ type: 'user', name: '我的文库', editable: true }]
})

const selectedLibrary = computed<ZoteroLibraryDescriptor>(() => {
  if (selectedLibraryKey.value.startsWith('group:')) {
    const gid = Number(selectedLibraryKey.value.slice('group:'.length))
    return (
      availableLibraries.value.find((lib) => lib.type === 'group' && lib.groupID === gid) ?? {
        type: 'group',
        groupID: gid,
      }
    )
  }
  return (
    availableLibraries.value.find((lib) => lib.type === 'user') ?? {
      type: 'user',
      name: '我的文库',
      editable: true,
    }
  )
})

const searchTitle = computed(() => rows.value.find((row) => row.docId === searchDocId.value)?.title)
const linkedRows = computed(() => rows.value.filter((row) => row.status === 'linked'))
const unlinkedRows = computed(() => rows.value.filter(
  row => row.status === 'unlinked' && !row.uncertainWrites?.some(entry => entry.operation === 'create'),
))
const canWrite = computed(() =>
  Boolean(current() && bridge.value?.connected && bridge.value.verified && bridge.value.writeEnabled),
)
const canCreate = computed(
  () => canWrite.value && selectedLibrary.value.editable !== false && !!unlinkedRows.value.length,
)
const selectedChanges = computed(() =>
  Object.values(updateSelections.value).reduce(
    (sum, fields) => sum + Object.values(fields).filter(Boolean).length,
    0,
  ),
)
const issued = ref(false)
const canSubmitCreate = computed(
  () =>
    canCreate.value &&
    !busy.value &&
    !issued.value &&
    createPreview.value?.items.some((item) => !item.alreadyLinked && !item.blockedReason) &&
    createPreview.value.items.every(
      (item) => item.alreadyLinked || item.blockedReason || createDrafts.value[item.docId]?.title.trim(),
    ),
)
const canPrepareWord = computed(() =>
  Boolean(
    bridge.value?.connected &&
    bridge.value?.verified &&
    bridge.value?.prefillEnabled &&
    current() &&
    rows.value.length > 0 &&
    rows.value.length === docIds.length &&
    rows.value.every((row) => row.status === 'linked'),
  ),
)

const wordHint = computed(() => {
  if (loading.value || !library.ready || view.value !== 'overview' || canPrepareWord.value) return ''
  if (!bridge.value?.connected) return '连接 Zotero 加载项后才能准备引文。'
  if (!bridge.value.verified || !bridge.value.prefillEnabled) return '当前加载项尚未启用引文预填。'
  return '请先关联全部所选文献。'
})
const handoffStateLabel = computed(() => {
  const state = handoff.value?.state
  if (!state) return ''
  return (
    (
      {
        pending: '待插入（请在 Word 中点击添加／编辑引文）',
        prefilled: '已带入 Zotero 引用对话框',
        inserted: '已插入 Word 动态引文',
        canceled: '已取消（未插入引文）',
        superseded: '已被新的引文请求替代',
        revoked: '已撤回',
        expired: '已过期',
        pending_verify: '待核实（请检查 Word 文档与 Zotero 状态）',
      } as Record<string, string>
    )[state] || state
  )
})

const formattedRemaining = computed(() => {
  const secs = Math.max(0, handoff.value?.remainingSeconds ?? 0)
  const mins = Math.floor(secs / 60)
  const rem = secs % 60
  return `${String(mins).padStart(2, '0')}:${String(rem).padStart(2, '0')}`
})

function formatCreators(
  creators: Array<{ name?: string; lastName?: string; firstName?: string }> | undefined,
): string {
  if (!creators || !creators.length) return '无责任者'
  return creators
    .map((c) => c.name || [c.lastName, c.firstName].filter(Boolean).join(''))
    .filter(Boolean)
    .join('；')
}

function libraryOptionKey(lib: ZoteroLibraryDescriptor): string {
  return lib.type === 'group' ? `group:${lib.groupID}` : 'user'
}

function stopPolling() {
  pollRevision++
  window.clearInterval(pollTimer)
  window.clearInterval(tickTimer)
  pollTimer = 0
  tickTimer = 0
}

function startPolling(requestId: string) {
  stopPolling()
  const revision = pollRevision
  let inFlight = false
  pollTimer = window.setInterval(async () => {
    const api = window.shiliao?.zotero
    if (!api || inFlight || !current()) return
    inFlight = true
    const res = await api
      .wordStatus(requestId)
      .catch((exc) => {
        if (revision === pollRevision) error.value = failure(exc)
        return null
      })
      .finally(() => {
        inFlight = false
      })
    if (revision !== pollRevision || !current() || !res) return
    if (!res.ok) {
      error.value = res.error.message
      return
    }
    if (res.result.requestId !== requestId) return
    const prevTargets = handoff.value?.targets
    const prevInstruction = handoff.value?.instruction
    handoff.value = {
      ...res.result,
      targets: res.result.targets ?? prevTargets,
      instruction: res.result.instruction ?? prevInstruction,
    }
    if (
      ['inserted', 'canceled', 'superseded', 'revoked', 'expired', 'pending_verify'].includes(res.result.state)
    ) {
      stopPolling()
    }
  }, 1200)
  tickTimer = window.setInterval(() => {
    if (handoff.value && handoff.value.state === 'pending' && handoff.value.remainingSeconds > 0) {
      handoff.value = { ...handoff.value, remainingSeconds: Math.max(0, handoff.value.remainingSeconds - 1) }
    }
  }, 1000)
}

async function refreshAll() {
  const api = window.shiliao?.zotero
  if (!current() || loading.value) return
  if (!api) {
    error.value = '当前桌面端未提供 Zotero 书目接口。'
    return
  }
  loading.value = true
  error.value = ''
  try {
    const [statusRes, linksRes] = await Promise.all([api.status(), api.links(epoch, docIds)])
    if (!current()) return
    if (statusRes.ok) {
      bridge.value = statusRes.result
      if (!availableLibraries.value.some((lib) => libraryOptionKey(lib) === selectedLibraryKey.value))
        selectedLibraryKey.value = libraryOptionKey(availableLibraries.value[0]!)
      if (statusRes.result.pendingHandoff && !handoff.value) {
        handoff.value = statusRes.result.pendingHandoff
        if (['pending', 'prefilled'].includes(statusRes.result.pendingHandoff.state)) {
          startPolling(statusRes.result.pendingHandoff.requestId)
        }
      }
    } else {
      bridge.value = null
      error.value = statusRes.error.message
    }
    if (linksRes.ok) {
      const result = linksRes.result
      const ids = new Set(result.rows.map(row => row.docId))
      if (result.generation !== epoch || result.rows.length !== docIds.length || docIds.some(id => !ids.has(id)) ||
        (bridge.value?.connected && result.currentInstanceId && result.currentInstanceId !== bridge.value.instanceId)) {
        rows.value = []
        error.value = '目标文献或 Zotero 实例已变化，请刷新状态后重新核对。'
        return
      }
      rows.value = result.rows
    } else {
      rows.value = []
      error.value = linksRes.error.message
    }
  } catch (exc) {
    bridge.value = null
    rows.value = []
    error.value = failure(exc)
  } finally {
    loading.value = false
  }
}

async function openSearch(row: ZoteroDocumentLinkRow) {
  searchDocId.value = row.docId
  searchQuery.value = row.title
  candidates.value = []
  error.value = ''
  notice.value = ''
  view.value = 'search'
  await runSearch()
}

function clearSearch() {
  searchRequest++
  candidates.value = []
  searchLoading.value = false
}
watch([selectedLibraryKey, searchQuery, searchDocId], clearSearch, { flush: 'sync' })

async function runSearch() {
  const api = window.shiliao?.zotero
  const docId = searchDocId.value
  if (!api || docId === null || !current() || busy.value || view.value !== 'search') return
  clearSearch()
  const ticket = searchRequest
  const destination = { ...selectedLibrary.value }
  searchLoading.value = true
  error.value = ''
  try {
    const res = await api.search(epoch, docId, destination, searchQuery.value)
    if (ticket !== searchRequest || !current()) return
    if (!res.ok) {
      error.value = res.error.message
      return
    }
    if (
      res.result.docId !== docId ||
      res.result.instanceId !== bridge.value?.instanceId ||
      libraryOptionKey(res.result.library) !== libraryOptionKey(destination)
    ) {
      error.value = '书目来源已变化，请返回列表刷新后再查找。'
      return
    }
    candidates.value = res.result.candidates
  } catch (exc) {
    if (ticket === searchRequest && current()) error.value = failure(exc)
  } finally {
    if (ticket === searchRequest) searchLoading.value = false
  }
}

async function bindCandidate(itemKey: string) {
  const api = window.shiliao?.zotero
  if (
    !api ||
    !current() ||
    busy.value ||
    searchDocId.value === null ||
    !candidates.value.some((item) => item.key === itemKey && !item.alreadyBound)
  )
    return
  busy.value = true
  error.value = ''
  try {
    const res = await api.bind(epoch, searchDocId.value, { ...selectedLibrary.value }, itemKey)
    if (!res.ok) {
      error.value = res.error.message
      return
    }
    notice.value = `已绑定条目 ${itemKey}（仅保存关系，未改写双方书目）。`
    view.value = 'overview'
    await refreshAll()
  } catch (exc) {
    error.value = failure(exc)
  } finally {
    busy.value = false
  }
}

async function openCreatePreview(targetIds?: number[]) {
  const api = window.shiliao?.zotero
  if (!api || busy.value || !canCreate.value) return
  const ids = targetIds ?? unlinkedRows.value.map((r) => r.docId)
  busy.value = true
  error.value = ''
  notice.value = ''
  commitResult.value = null
  try {
    const res = await api.previewCreate(epoch, ids, { ...selectedLibrary.value })
    if (!res.ok) {
      error.value = res.error.message
      return
    }
    if (
      !current() ||
      res.result.generation !== epoch ||
      res.result.instanceId !== bridge.value?.instanceId ||
      libraryOptionKey(res.result.library) !== selectedLibraryKey.value
    ) {
      error.value = '目标库已变化，请重新核对。'
      return
    }
    issued.value = false
    createPreview.value = res.result
    const drafts: typeof createDrafts.value = {}
    for (const item of res.result.items) {
      drafts[item.docId] = {
        itemType: item.itemType,
        title: item.fields.title ?? '',
        author: formatCreators(item.creators) === '无责任者' ? '' : formatCreators(item.creators),
        publisher: item.fields.publisher ?? '',
        place: item.fields.place ?? '',
        date: item.fields.date ?? '',
        ISBN: item.fields.ISBN ?? '',
        archive: item.fields.archive ?? '',
        archiveLocation: item.fields.archiveLocation ?? '',
        callNumber: item.fields.callNumber ?? '',
        extra: item.fields.extra ?? '',
      }
    }
    createDrafts.value = drafts
    view.value = 'create-preview'
  } catch (exc) {
    error.value = failure(exc)
  } finally {
    busy.value = false
  }
}

async function confirmCreate() {
  const api = window.shiliao?.zotero
  if (!api || !createPreview.value || !canSubmitCreate.value) return
  issued.value = true
  busy.value = true
  error.value = ''
  commitResult.value = null
  const reqId = `zcreate-${Date.now().toString(36)}`
  activeBatchRequestId.value = reqId
  try {
    const overrides: Record<string, unknown> = {}
    for (const item of createPreview.value.items) {
      if (item.alreadyLinked || item.blockedReason) continue
      const d = createDrafts.value[item.docId]
      if (!d) continue
      const { itemType, author, ...draftFields } = d
      const fields: Record<string, string> = { ...item.fields }
      for (const [key, value] of Object.entries(draftFields)) {
        if (value) fields[key] = value
        else delete fields[key]
      }
      if (itemType !== 'book') delete fields.ISBN
      // Omit untouched creator overrides to preserve names, order and creator roles.
      const original = item.creators.length ? formatCreators(item.creators) : ''
      const creators = author.trim() ? [{ creatorType: 'author', name: author.trim() }] : []
      overrides[String(item.docId)] = { itemType, fields, ...(author !== original ? { creators } : {}) }
    }
    const res = await api.commitCreate(epoch, createPreview.value.previewToken, overrides, reqId)
    if (!res.ok) {
      error.value = res.error.message
      return
    }
    commitResult.value = res.result
    await refreshAll()
  } catch (exc) {
    error.value = failure(exc)
  } finally {
    busy.value = false
    activeBatchRequestId.value = null
  }
}

async function openUpdatePreview(targetIds?: number[]) {
  const api = window.shiliao?.zotero
  if (!api || busy.value || !canWrite.value) return
  const ids = targetIds ?? linkedRows.value.map((r) => r.docId)
  if (!ids.length) return
  busy.value = true
  error.value = ''
  notice.value = ''
  commitResult.value = null
  try {
    const res = await api.previewUpdate(epoch, ids)
    if (!res.ok) {
      error.value = res.error.message
      return
    }
    if (!current() || res.result.generation !== epoch || res.result.instanceId !== bridge.value?.instanceId) {
      error.value = '书目来源已变化，请重新预览。'
      return
    }
    issued.value = false
    updatePreview.value = res.result
    const sel: Record<number, Record<string, boolean>> = {}
    for (const item of res.result.items) {
      sel[item.docId] = {}
      for (const diff of item.diffs) {
        sel[item.docId][diff.field] = diff.selected
      }
    }
    updateSelections.value = sel
    view.value = 'update-preview'
  } catch (exc) {
    error.value = failure(exc)
  } finally {
    busy.value = false
  }
}

async function confirmUpdate() {
  const api = window.shiliao?.zotero
  if (!api || !updatePreview.value || !canWrite.value || !selectedChanges.value || issued.value || busy.value)
    return
  issued.value = true
  busy.value = true
  error.value = ''
  commitResult.value = null
  const reqId = `zupdate-${Date.now().toString(36)}`
  activeBatchRequestId.value = reqId
  try {
    const selections: Record<string, string[]> = {}
    for (const item of updatePreview.value.items) {
      const map = updateSelections.value[item.docId] ?? {}
      selections[String(item.docId)] = Object.entries(map)
        .filter(([, checked]) => checked)
        .map(([field]) => field)
    }
    const res = await api.commitUpdate(epoch, updatePreview.value.previewToken, selections, reqId)
    if (!res.ok) {
      error.value = res.error.message
      return
    }
    commitResult.value = res.result
    await refreshAll()
  } catch (exc) {
    error.value = failure(exc)
  } finally {
    busy.value = false
    activeBatchRequestId.value = null
  }
}

async function cancelBatch() {
  const api = window.shiliao?.zotero
  if (!api || !activeBatchRequestId.value) return
  try {
    const result = await api.cancel(activeBatchRequestId.value)
    notice.value = result.cancelled ? '已请求停止余下操作。' : '操作已结束，请核对执行结果。'
  } catch (exc) {
    error.value = failure(exc)
  }
}

async function openInZotero(docId: number) {
  const api = window.shiliao?.zotero
  if (!api || !current() || busy.value) return
  error.value = ''
  try {
    const res = await api.open(epoch, docId)
    if (!res.ok) error.value = res.error.message
    else notice.value = `已在 Zotero 中定位条目 ${res.result.itemKey}。`
  } catch (exc) {
    error.value = failure(exc)
  }
}

async function unlinkDocs(ids: number[]) {
  const api = window.shiliao?.zotero
  if (!api || busy.value || !current()) return
  busy.value = true
  error.value = ''
  try {
    const res = await api.unlink(epoch, ids)
    if (!res.ok) {
      error.value = res.error.message
      return
    }
    notice.value = `已解除 ${res.result.removed} 条本地关联（Zotero 条目保留未删）。`
    await refreshAll()
  } catch (exc) {
    error.value = failure(exc)
  } finally {
    busy.value = false
  }
}

async function reconcileWrite(requestId: string) {
  const api = window.shiliao?.zotero
  if (!api || busy.value || !current()) return
  busy.value = true
  error.value = ''
  try {
    const res = await api.reconcile(epoch, requestId)
    if (!res.ok) {
      error.value = res.error.message
      return
    }
    notice.value = res.result.message
    await refreshAll()
  } catch (exc) {
    error.value = failure(exc)
  } finally {
    busy.value = false
  }
}

async function prepareWord() {
  const api = window.shiliao?.zotero
  if (!api || busy.value || !current()) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    if (!canPrepareWord.value) return
    const res = await api.wordPrepare(epoch, docIds, 600)
    if (!res.ok) {
      error.value = res.error.message
      return
    }
    if (!current()) return
    handoff.value = res.result
    startPolling(res.result.requestId)
  } catch (exc) {
    error.value = failure(exc)
  } finally {
    busy.value = false
  }
}

async function revokeWord() {
  const api = window.shiliao?.zotero
  if (!api || !handoff.value || !current() || busy.value) return
  busy.value = true
  error.value = ''
  try {
    const res = await api.wordRevoke(handoff.value.requestId)
    if (!res.ok) {
      error.value = res.error.message
      return
    }
    stopPolling()
    handoff.value = {
      ...handoff.value,
      state: res.result.state as ZoteroWordHandoffStatus['state'],
      remainingSeconds: 0,
    }
  } catch (exc) {
    error.value = failure(exc)
  } finally {
    busy.value = false
  }
}

async function exportBibFile(format: 'bibtex' | 'csl-json') {
  const api = window.shiliao?.zotero
  if (!api || busy.value || !current()) return
  busy.value = true
  error.value = ''
  try {
    const res = await api.exportFile(epoch, docIds, format)
    if (!res.ok) {
      error.value = res.error.message
      return
    }
    const label = format === 'csl-json' ? 'CSL JSON' : 'BibTeX'
    notice.value = `已导出 ${res.result.count} 部文献为 ${label}：${res.result.path}（导入 Zotero 后仍需在此查找绑定才能建立关联）。`
  } catch (exc) {
    error.value = failure(exc)
  } finally {
    busy.value = false
  }
}

function libraryName(lib: ZoteroLibraryDescriptor) {
  return lib.name || (lib.type === 'user' ? '我的文库' : `群组 #${lib.groupID}`)
}
const previewing = computed(() => view.value === 'create-preview' || view.value === 'update-preview')
const itemLabels: Record<string, string> = {
  book: '图书', manuscript: '手稿', journalArticle: '期刊文章', newspaperArticle: '报纸文章',
}
const diffLabels: Record<string, string> = { ...createFields, creators: '责任者', itemType: '条目类型' }
function back() {
  if (busy.value) return
  notice.value = ''
  error.value = ''
  view.value = 'overview'
}
function formatDiffValue(value: unknown): string {
  if (Array.isArray(value))
    return formatCreators(value as Array<{ name?: string; lastName?: string; firstName?: string }>)
  const str = String(value ?? '').trim()
  return str || '（空）'
}

watch(generation, () => {
  clearSearch()
  stopPolling()
  emit('close')
})
watch(view, async (next) => {
  if (next !== 'search') clearSearch()
  await nextTick()
  if (content.value) content.value.scrollTop = 0
  if (next === 'search') content.value?.querySelector('input')?.focus()
})

watch(commitResult, async result => {
  if (!result) return
  await nextTick()
  if (content.value) content.value.scrollTop = content.value.scrollHeight
})

onMounted(refreshAll)
onBeforeUnmount(() => {
  disposed = true
  clearSearch()
  stopPolling()
})
</script>

<template>
  <Dialog :open="true" @update:open="!$event && close()">
    <DialogContent
      class="import-modern flex min-w-0 max-w-2xl flex-col"
      :show-close-button="!busy"
      @close-auto-focus="restoreFocus"
    >
      <DialogHeader class="shrink-0">
        <DialogTitle>Zotero 书目关联与 Word 引文</DialogTitle>
        <DialogDescription
          >已选 {{ docIds.length }} 部文献。仅交接书目信息，页码与前后缀在 Zotero
          引用框中填写。</DialogDescription
        >
      </DialogHeader>
      <div
        ref="content"
        class="citation-body grid scroll-py-4 min-h-0 min-w-0 content-start gap-4 overflow-y-auto overscroll-contain wrap-anywhere p-2 -mx-2 text-sm leading-6"
      >
        <p v-if="!library.ready" class="rounded-lg bg-muted p-4 text-muted-foreground">
          当前为演示模式，未打开真实资料库。请先打开真实资料库后再进行 Zotero 书目关联与 Word 引文操作。
        </p>
        <template v-else>
          <section v-if="!previewing" class="grid min-w-0 gap-2" aria-label="Zotero 连接状态">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex min-w-0 flex-wrap items-center gap-2">
                <Badge v-if="bridge?.connected" class="bg-success-soft text-success"
                  >已连接 Zotero {{ bridge.zoteroVersion }}</Badge
                >
                <Badge v-else variant="secondary">{{
                  loading ? '正在检查连接…' : '未连接 Zotero 加载项'
                }}</Badge>
                <Badge v-if="bridge?.connected && bridge.verified" variant="outline">版本已验证</Badge>
                <Badge v-else-if="bridge?.connected" class="bg-warning-soft text-warning"
                  >Zotero 版本未验证（只读）</Badge
                >
                <Badge v-if="bridge?.connected && !bridge.writeEnabled" variant="secondary"
                  >加载项写入已关闭</Badge
                >
              </div>
              <Button
                v-if="view === 'overview'"
                variant="ghost"
                size="sm"
                :disabled="loading || busy"
                @click="refreshAll"
              >
                <RefreshCw
                  class="size-4"
                  :class="{ 'motion-safe:animate-spin': loading }"
                  aria-hidden="true"
                />刷新状态
              </Button>
            </div>
            <p v-if="bridge && !bridge.connected" class="text-muted-foreground">
              {{ bridge.error || '请启动 Zotero 并检查「水渠桥接」加载项。也可以先导出 BibTeX 或 CSL JSON。' }}
            </p>
            <Field v-if="bridge?.connected">
              <FieldLabel for="citation-library">查找与新建的目标库</FieldLabel>
              <Select v-model="selectedLibraryKey" :disabled="loading || busy">
                <SelectTrigger id="citation-library" aria-label="Zotero 目标库" class="w-full min-w-0">
                  <SelectValue class="min-w-0 truncate" />
                </SelectTrigger>
                <SelectContent class="import-modern">
                  <SelectItem
                    v-for="lib in availableLibraries"
                    :key="libraryOptionKey(lib)"
                    :value="libraryOptionKey(lib)"
                  >
                    {{ libraryName(lib) }}{{ lib.editable === false ? '（只读）' : '' }}
                  </SelectItem>
                </SelectContent>
              </Select>
              <p v-if="selectedLibrary.editable === false" class="text-xs text-warning">
                当前目标库只读，仍可查找并绑定已有条目。
              </p>
            </Field>
          </section>

          <div v-if="loading && !rows.length" role="status" class="grid gap-2">
            正在读取书目关联…
            <Skeleton class="h-16 w-full" />
          </div>
          <div v-if="notice" class="flex min-w-0 items-start gap-2 rounded-lg bg-info-soft p-4" role="status">
            <CheckCircle2 class="size-4 shrink-0 text-info" aria-hidden="true" /><span>{{ notice }}</span>
          </div>
          <section
            v-if="handoff"
            aria-label="Word 引文交接状态"
            aria-live="polite"
            class="grid min-w-0 gap-2 rounded-lg bg-info-soft p-4"
          >
            <div class="flex flex-wrap items-center gap-2">
              <strong class="font-semibold">{{ handoffStateLabel }}</strong>
              <Badge v-if="handoff.state === 'pending'" variant="outline" class="tabular-nums"
                >剩余 {{ formattedRemaining }}</Badge
              >
              <Button
                v-if="handoff.state === 'pending'"
                variant="outline"
                size="sm"
                :disabled="busy"
                @click="revokeWord"
              >
                <RotateCcw class="size-4" aria-hidden="true" />撤回请求
              </Button>
            </div>
            <p v-if="handoff.instruction && ['pending', 'prefilled'].includes(handoff.state)">
              {{ handoff.instruction }}
            </p>
            <p v-if="handoff.state === 'pending_verify'" class="text-warning">
              请检查 Word 文档和 Zotero 状态。原书目关联已保留，不会自动重放插入。
            </p>
          </section>

          <template v-if="view === 'overview'">
            <div class="flex flex-wrap items-center gap-2">
              <Button
                variant="outline"
                size="sm"
                :disabled="!canCreate || busy || loading"
                @click="openCreatePreview()"
              >
                <Plus class="size-4" aria-hidden="true" />预览并新建条目
              </Button>
              <Button
                variant="outline"
                size="sm"
                :disabled="!canWrite || busy || loading || !linkedRows.length"
                @click="openUpdatePreview()"
              >
                <RefreshCw class="size-4" aria-hidden="true" />核对并更新书目
              </Button>
            </div>
            <div v-if="rows.length" class="grid min-w-0 divide-y border-y" role="list" aria-label="引用目标">
              <div v-for="row in rows" :key="row.docId" role="listitem" class="grid min-w-0 gap-2 py-4">
                <div class="flex flex-wrap items-center gap-2">
                  <strong class="font-semibold">{{ row.title }}</strong>
                  <Badge v-if="row.status === 'linked'" class="bg-info-soft text-info"
                    >已关联 {{ row.link?.itemKey }}</Badge
                  >
                  <Badge v-else-if="row.status === 'needs_review'" class="bg-warning-soft text-warning"
                    >待核对（实例变化）</Badge
                  >
                  <Badge v-else variant="secondary">未关联</Badge>
                </div>
                <p class="text-muted-foreground">
                  #{{ row.docId }} · {{ row.author || '佚名' }} ·
                  {{ row.dateDisplay || row.pubYear || '年份未填'
                  }}{{ row.sourceArchive ? ' · ' + row.sourceArchive : '' }}
                </p>
                <p v-if="row.reviewReason" class="text-warning">{{ row.reviewReason }}</p>
                <div class="flex flex-wrap gap-2">
                  <Button
                    variant="outline"
                    size="sm"
                    :disabled="!bridge?.connected || busy || loading"
                    @click="openSearch(row)"
                  >
                    <Search class="size-4" aria-hidden="true" />{{
                      row.status === 'linked' ? '更换绑定' : '查找绑定'
                    }}
                  </Button>
                  <Button
                    v-if="row.status === 'linked'"
                    variant="outline"
                    size="sm"
                    :disabled="!bridge?.connected || busy || loading"
                    @click="openInZotero(row.docId)"
                  >
                    <ExternalLink class="size-4" aria-hidden="true" />在 Zotero 中打开
                  </Button>
                  <Button
                    v-if="row.link"
                    variant="ghost"
                    size="sm"
                    :disabled="busy || loading"
                    @click="unlinkDocs([row.docId])"
                  >
                    <Unlink class="size-4" aria-hidden="true" />解除关联
                  </Button>
                </div>
                <div
                  v-for="unc in row.uncertainWrites"
                  :key="unc.requestId"
                  class="grid gap-2 rounded-lg bg-warning-soft p-4 text-warning"
                >
                  <p>
                    上次{{ unc.operation === 'create' ? '新建' : '更新' }}响应不明，请先核实预分配键
                    {{ unc.itemKey }}。
                  </p>
                  <Button
                    variant="outline"
                    size="sm"
                    class="justify-self-start"
                    :disabled="!bridge?.connected || busy || loading"
                    @click="reconcileWrite(unc.requestId)"
                    >核实预分配键</Button
                  >
                </div>
              </div>
            </div>
            <p v-else-if="!loading && !error" class="text-muted-foreground">
              没有读取到目标文献，请刷新状态或重新选择文献。
            </p>
            <section class="grid gap-2" aria-label="标准书目文件导出">
              <p class="text-muted-foreground">需要离线交接时可导出书目。导入 Zotero 后还需查找绑定。</p>
              <div class="flex flex-wrap gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  :disabled="busy || !windowAvailable"
                  @click="exportBibFile('csl-json')"
                >
                  <FileDown class="size-4" aria-hidden="true" />导出 CSL JSON
                </Button>
                <Button
                  variant="outline"
                  size="sm"
                  :disabled="busy || !windowAvailable"
                  @click="exportBibFile('bibtex')"
                >
                  <FileDown class="size-4" aria-hidden="true" />导出 BibTeX
                </Button>
              </div>
              <Collapsible v-slot="{ open }">
                <CollapsibleTrigger as-child>
                  <Button variant="ghost" size="sm">
                    查看 CLI 引用用法<ChevronDown class="size-4" :class="{ 'rotate-180': open }" aria-hidden="true" />
                  </Button>
                </CollapsibleTrigger>
                <CollapsibleContent class="grid gap-2 rounded-lg bg-muted p-4">
                  <p>批量生成纯文本引用暂未接入。下列命令仅供查看，不会由此窗口执行。</p>
                  <code class="font-mono">sk cite &lt;库&gt; &lt;文献ID&gt; --style gb</code>
                  <code class="font-mono">sk cite &lt;库&gt; &lt;文献ID&gt; --page &lt;扫描页&gt; --style gb</code>
                </CollapsibleContent>
              </Collapsible>
            </section>
          </template>

          <template v-else-if="view === 'search'">
            <form class="grid min-w-0 gap-2" @submit.prevent="runSearch">
              <label for="citation-query" class="font-medium"
                >查找并绑定已有 Zotero 条目 · {{ searchTitle }}</label
              >
              <div class="flex min-w-0 items-center gap-2">
                <Input
                  id="citation-query"
                  v-model="searchQuery"
                  aria-label="Zotero 搜索关键词"
                  placeholder="按题名、作者或年份搜索"
                  :disabled="busy"
                />
                <Button type="submit" :disabled="searchLoading || busy"
                  ><Search class="size-4" aria-hidden="true" />查找</Button
                >
              </div>
            </form>
            <p v-if="searchLoading" class="text-muted-foreground" role="status">正在查询 Zotero 候选书目…</p>
            <p v-else-if="!candidates.length && !error" class="text-muted-foreground">
              暂无匹配条目。请核对目标库和关键词，再点“查找”。
            </p>
            <div v-else class="divide-y">
              <div
                v-for="cand in candidates"
                :key="cand.key"
                class="flex flex-wrap items-center justify-between gap-4 py-4"
              >
                <div class="grid min-w-0 flex-1 gap-2">
                  <strong class="font-semibold">{{ cand.title || '（无题名）' }}</strong>
                  <p class="text-muted-foreground">
                    {{ formatCreators(cand.creators) }} · {{ cand.date || '日期未填' }} · {{ itemLabels[cand.itemType] || cand.itemType }} ·
                    {{ cand.key }}
                  </p>
                </div>
                <Button
                  size="sm"
                  variant="outline"
                  :disabled="busy || cand.alreadyBound"
                  @click="bindCandidate(cand.key)"
                >
                  <Link2 class="size-4" aria-hidden="true" />{{ cand.alreadyBound ? '已绑定' : '确认绑定' }}
                </Button>
              </div>
            </div>
          </template>

          <template v-else-if="view === 'create-preview' && createPreview">
            <h3 class="text-base font-semibold leading-6">预览并新建 Zotero 条目</h3>
            <p class="text-muted-foreground">
              将写入“{{ libraryName(createPreview.library) }}”。{{ createPreview.syncNotice }}
            </p>
            <section
              v-for="item in createPreview.items"
              :key="item.docId"
              class="grid min-w-0 gap-4 border-t pt-4"
            >
              <strong class="font-semibold">{{ item.title }}</strong>
              <p v-if="item.alreadyLinked">已关联 {{ item.existingItemKey }}，将跳过。</p>
              <p v-else-if="item.blockedReason" class="text-warning">{{ item.blockedReason }}</p>
              <template v-else-if="createDrafts[item.docId]">
                <p v-for="warning in item.warnings" :key="warning" class="text-warning">{{ warning }}</p>
                <Field>
                  <FieldLabel :for="'citation-type-' + item.docId">条目类型</FieldLabel>
                  <Select v-model="createDrafts[item.docId].itemType" :disabled="busy || issued">
                    <SelectTrigger
                      :id="'citation-type-' + item.docId"
                      class="w-full"
                      aria-label="Zotero 条目类型"
                      ><SelectValue
                    /></SelectTrigger>
                    <SelectContent class="import-modern">
                      <SelectItem
                        v-for="(label, code) in createPreview.itemTypeLabels"
                        :key="code"
                        :value="code"
                        >{{ label }}</SelectItem
                      >
                    </SelectContent>
                  </Select>
                </Field>
                <div class="citation-fields">
                  <template v-for="(label, field) in createFields" :key="field">
                    <Field
                      v-if="field !== 'ISBN' || createDrafts[item.docId].itemType === 'book'"
                      :class="{ 'col-span-full': field === 'title' || field === 'extra' }"
                    >
                      <FieldLabel :for="'citation-' + item.docId + field">{{ label }}</FieldLabel>
                      <Input
                        :id="'citation-' + item.docId + field"
                        v-model="createDrafts[item.docId][field]"
                        :disabled="busy || issued"
                      />
                    </Field>
                  </template>
                </div>
              </template>
            </section>
          </template>

          <template v-else-if="view === 'update-preview' && updatePreview">
            <h3 class="text-base font-semibold leading-6">核对字段差异并显式更新</h3>
            <p class="text-muted-foreground">{{ updatePreview.syncNotice }}</p>
            <section
              v-for="item in updatePreview.items"
              :key="item.docId"
              class="grid min-w-0 gap-2 border-t pt-4"
            >
              <div class="flex flex-wrap items-center gap-2">
                <strong class="font-semibold">{{ item.title }}</strong>
                <Badge v-if="item.status === 'ready'" variant="secondary">{{ item.diffs.length }} 处差异</Badge>
                <Badge v-else-if="item.status === 'up_to_date'" variant="outline">已一致</Badge>
                <p v-else class="text-warning">{{ item.message || item.status }}</p>
              </div>
              <p v-if="item.library" class="text-muted-foreground">
                {{ libraryName(item.library) }} · {{ item.itemKey }}
              </p>
              <p v-for="warning in item.warnings" :key="warning" class="text-warning">{{ warning }}</p>
              <label
                v-for="diff in item.diffs"
                :key="diff.field"
                class="flex items-start gap-2 rounded-lg border p-4"
              >
                <Checkbox
                  :model-value="!!updateSelections[item.docId]?.[diff.field]"
                  :disabled="busy || issued || item.status !== 'ready'"
                  :aria-label="`更新 ${item.title} 的${diffLabels[diff.field] || diff.field}`"
                  @update:model-value="
                    (value) => {
                      updateSelections[item.docId]![diff.field] = value === true
                    }
                  "
                />
                <span class="grid min-w-0 flex-1 gap-2">
                  <span class="flex flex-wrap items-center gap-2">
                    <strong class="font-semibold">{{ diffLabels[diff.field] || diff.field }}</strong>
                    <Badge v-if="diff.conflict" class="bg-warning-soft text-warning"
                      >外部已手改（默认保留）</Badge
                    >
                  </span>
                  <span class="text-muted-foreground"
                    >Zotero 现有值　{{ formatDiffValue(diff.zoteroValue) }}</span
                  >
                  <span>拟更新为　{{ formatDiffValue(diff.localValue) }}</span>
                </span>
              </label>
            </section>
          </template>
          <section v-if="previewing && commitResult" class="grid gap-2 rounded-lg bg-muted p-4" role="status">
            <strong class="font-semibold">{{ view === 'create-preview' ? '执行结果' : '更新结果' }}</strong>
            <p v-for="result in commitResult.results" :key="result.docId">
              {{ result.title }} · {{ result.message }}
            </p>
          </section>
        </template>
      </div>

      <DialogFooter class="shrink-0 flex-wrap border-t pt-4">
        <Alert v-if="error" variant="destructive" class="max-h-24 overflow-y-auto wrap-anywhere">
          <AlertTriangle aria-hidden="true" /><AlertDescription class="text-sm">{{ error }}</AlertDescription>
        </Alert>
        <p v-if="wordHint && !error" id="citation-hint" class="mr-auto self-center text-xs text-muted-foreground">
          {{ wordHint }}
        </p>
        <Button v-if="view !== 'overview'" variant="outline" :disabled="busy" @click="back">返回列表</Button>
        <Button v-else variant="outline" :disabled="busy" @click="close">关闭</Button>
        <Button
          v-if="view === 'overview' && library.ready"
          :aria-describedby="wordHint && !error ? 'citation-hint' : undefined"
          :disabled="!canPrepareWord || busy || loading"
          @click="prepareWord"
        >
          <Send class="size-4" aria-hidden="true" />准备 Word 引文
        </Button>
        <Button v-else-if="activeBatchRequestId" variant="destructive" @click="cancelBatch"
          >停止余下操作</Button
        >
        <Button
          v-else-if="view === 'create-preview' && !issued"
          :disabled="!canSubmitCreate"
          @click="confirmCreate"
        >
          <BookOpen class="size-4" aria-hidden="true" />确认写入 Zotero
        </Button>
        <Button
          v-else-if="view === 'update-preview' && !issued"
          :disabled="busy || !canWrite || !selectedChanges"
          @click="confirmUpdate"
          >确认更新所选字段</Button
        >
        <Button
          v-else-if="view === 'update-preview' && issued"
          :disabled="busy || !linkedRows.length"
          @click="openUpdatePreview()"
          >重新预览</Button
        >
        <Button
          v-else-if="view === 'create-preview' && issued && canCreate"
          :disabled="busy"
          @click="openCreatePreview()"
          >重新预览</Button
        >
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>

<style scoped>
.citation-body {
  grid-template-columns: minmax(0, 1fr);
}
.citation-fields {
  display: grid;
  gap: 16px;
  grid-template-columns: repeat(auto-fit, minmax(min(256px, 100%), 1fr));
}
</style>
