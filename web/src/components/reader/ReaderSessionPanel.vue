<script setup lang="ts">
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  shallowRef,
  watch,
} from 'vue'
import {
  BookOpenText,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ClipboardCopy,
  FileImage,
  Highlighter,
  ListTree,
  MessageSquare,
  PencilLine,
  RotateCcw,
  Save,
  Search,
  Underline,
  WrapText,
  Trash2,
} from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { ContextMenu, ContextMenuContent, ContextMenuItem, ContextMenuSeparator, ContextMenuTrigger } from '@/components/ui/context-menu'
import { ResizableHandle, ResizablePanel, ResizablePanelGroup } from '@/components/ui/resizable'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Alert, AlertDescription } from '@/components/ui/alert'
import {
  AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import type { PanelTab } from '../../domain/panels'
import type { SourceResource } from '../../../electron/contracts'
import type {
  ReaderAnnotation,
  ReaderCommitResult,
  ReaderPageLabel,
  ReaderSelection,
  ReaderSourceAlignment,
  TextRange,
} from '../../../electron/reader-contracts'
import { useLibraryStore } from '../../stores/library'
import { useWorkbenchStore } from '../../stores/workbench'
import { readSearchContext, type HitNavigatorState } from '../../domain/hitNavigation'
import type { HitJump } from '../../hitStatistics'
import type { ReaderTextViewState } from '../../domain/readerText'
import { readerMarkMatches } from '../../domain/readerText'
import {
  acquireReaderPage,
  invalidateReaderPages,
  prefetchReaderPage,
  readHitRanges,
  readerCall,
  readerError,
  registerReaderFlusher,
  type ReaderPage,
} from '../../readerData'
import { suppressNativeViews } from '../../nativeViews'
import ReaderText from './ReaderText.vue'
import ReaderPdf from './ReaderPdf.vue'
import ReaderImage from './ReaderImage.vue'
import ReaderNavigation from './ReaderNavigation.vue'
import DockedHitNavigator from './DockedHitNavigator.vue'

const props = withDefaults(
  defineProps<{ tab: PanelTab; visible?: boolean }>(),
  { visible: true },
)
const library = useLibraryStore(),
  workbench = useWorkbenchStore()
const loaded = shallowRef<ReaderPage | null>(null),
  text = ref(''),
  committed = ref(''),
  baseVersion = ref('')
const annotations = ref<ReaderAnnotation[]>([]),
  baseAnnotations = shallowRef<ReaderAnnotation[]>([])
const visibleAnnotations = computed(() => annotations.value.filter(mark => !mark.deleted))
const markDirty = ref(false),
  loading = ref(false),
  error = ref(''),
  feedback = ref(''),
  saving = ref(false)
const readFailure = ref(false)
const metadataDirty = ref(false)
const draftId = ref(''),
  seq = ref(0),
  persistedSeq = ref(-1),
  draftStatus = ref(''),
  recoveries = ref<any[]>([])
const hits = ref<TextRange[]>([]),
  vectorHits = ref<TextRange[]>([]),
  selected = shallowRef<ReaderSelection>({
    ranges: [],
    exact: '',
    prefix: '',
    suffix: '',
  })
const hitIndex = ref(0), hitLocating = ref(false)
const hitNavigationToggle = ref<InstanceType<typeof Button> | null>(null)
const hitNavigationModel = computed(() => props.tab.state.hitNavigator as HitNavigatorState | undefined)
const hitNavigationHidden = computed(() => Boolean(readSearchContext(props.tab) && hitNavigationModel.value && !hitNavigationModel.value.open))
const currentHitStatistics=computed(()=>{
  const context=readSearchContext(props.tab),id=Number(props.tab.state.docId)
  if(!context||JSON.stringify(context.query)!==JSON.stringify(workbench.applied))return undefined
  const value=workbench.hitStatistics.get(id)
  return value&&context.documentRevision===value.documentRevision?value:undefined
})
function focusHitNavigationToggle() { void nextTick(() => (hitNavigationToggle.value?.$el as HTMLElement | undefined)?.focus({preventScroll:true})) }
function showHitNavigation() {
  if (hitNavigationModel.value) hitNavigationModel.value.open = true
  if (shortReader.value) showHitList.value = true
  void nextTick(() => sessionElement.value?.querySelector<HTMLElement>('.reader-search-dock button')?.focus({ preventScroll: true }))
}
const editor = ref<InstanceType<typeof ReaderText> | null>(null)
const sourceTextView = ref<InstanceType<typeof ReaderText> | null>(null)
const navigation = ref<InstanceType<typeof ReaderNavigation> | null>(null)
const pdfView = ref<InstanceType<typeof ReaderPdf> | null>(null),
  imageView = ref<InstanceType<typeof ReaderImage> | null>(null)
const mode = ref<'text' | 'edit' | 'source'>(
  (props.tab.state.readerMode as any) ||
    (props.tab.kind === 'source'
      ? 'source'
      : props.tab.kind === 'diff'
        ? 'edit'
        : 'text'),
)
const navigationOpen = ref(false),
  note = ref(''),
  sources = ref<SourceResource[]>([]),
  sourceId = ref<number | null>(null)
const sourcePage = ref(1),
  sourceText = ref(''),
  sourceTextPages = ref(0),
  sourceBusy = ref(false),
  sourceError = ref(''),
  mappingBusy = ref(false)
const sourcesReady = ref(false)
const sourcePositions = new Map<
  number,
  { page: number; pdf?: any; image?: any }
>()
interface SourceTextIdentity { fileId: number; page: number }
type SourceTextViewState = Omit<ReaderTextViewState, 'selection'> & SourceTextIdentity
const sourceTextPositions = new Map<string, SourceTextViewState>()
let renderedSourceText: SourceTextIdentity | undefined
const sourceTextKey = ({ fileId, page }: SourceTextIdentity) => `${fileId}:${page}`
const previousOpen = ref(false),
  previousText = ref(''),
  previousVersion = ref(''),
  previousAvailable = ref(false)
const conflictOpen = ref(false),
  currentFormal = ref(''),
  currentFormalVersion = ref('')
const discardOpen = ref(false)
const sessionElement = ref<HTMLElement | null>(null), readingElement = ref<HTMLElement | null>(null), hitLayoutElement = ref<HTMLElement | null>(null)
const sessionWidth = ref(800), readingWidth = ref(800), hitLayoutWidth = ref(0)
const sessionHeight = ref(600)
const shortReader = computed(() => sessionHeight.value < 288 && hitLayoutWidth.value < 800)
const compactTools = computed(() => sessionWidth.value < 560)
const iconNavigation = computed(() => sessionWidth.value < 392 || shortReader.value)
const hitPanel = ref<{ resize(size: number): void } | null>(null)
const hitNavigationAvailable = computed(() => loaded.value && mode.value !== 'source' && Boolean(readSearchContext(props.tab)) && hitNavigationModel.value?.open)
// In a short pane the navigation list and the page take turns using the reading
// area. Keep this transient choice separate from the tab's dock preferences.
const showHitList = ref(false)
const listOnly = computed(() => shortReader.value && hitNavigationAvailable.value && showHitList.value)
const showHitPane = computed(() => hitNavigationAvailable.value && (!shortReader.value || showHitList.value))
watch([shortReader, hitNavigationAvailable], ([short, available]) => {
  if (!short || !available) showHitList.value = false
})
function returnFromHits() {
  showHitList.value = false
  focusHitNavigationToggle()
}
const hitDockSide = computed(() => Boolean(hitNavigationAvailable.value && hitNavigationModel.value?.dockedExpanded && hitLayoutWidth.value >= 800))
const hitWidth = computed(() => Math.max(224, Math.min(640, Number(props.tab.state.readerHitWidth) || 240)))
function storeHitWidth(pixels: number) {
  if (hitDockSide.value && pixels >= 224 && pixels <= 640) props.tab.state.readerHitWidth = Math.round(pixels)
}
watch([hitDockSide, () => props.tab.id], async () => {
  if (!hitDockSide.value) return
  const preferred = hitWidth.value
  await nextTick()
  hitPanel.value?.resize(Math.min(preferred, hitLayoutWidth.value - 320))
})
const narrowNavigation = computed(() => sessionWidth.value < 640)
const proofDirection = computed(() => readingWidth.value < 640 ? 'vertical' : 'horizontal')
const proofVisible = ref(props.tab.state.readerProofSourceHidden !== true)
const proofDragging = ref(false)
const manualMapping = ref(false)
const proofPreferredFile = ref<number | null>(null)
const noteOpen = ref(false), noteSaving = ref(false), noteError = ref('')
const navigationToggle = ref<InstanceType<typeof Button> | null>(null)
const navigationDrawer = ref<HTMLElement | null>(null)
let sizeObserver: ResizeObserver | undefined
let restoreEditorFocus = false
function restoreKeyboardFocus() {
  if (!restoreEditorFocus) return
  restoreEditorFocus = false
  if (mode.value === 'edit' && document.activeElement === sessionElement.value)
    editor.value?.focus()
}
onMounted(() => {
  if (typeof ResizeObserver === 'undefined') return
  sizeObserver = new ResizeObserver(entries => {
    for (const entry of entries) {
      if (entry.contentRect.width <= 0) continue
      if (entry.target === sessionElement.value) {
        sessionWidth.value = entry.contentRect.width
        sessionHeight.value = entry.contentRect.height
      }
      if (entry.target === readingElement.value) readingWidth.value = entry.contentRect.width
      if (entry.target === hitLayoutElement.value) hitLayoutWidth.value = entry.contentRect.width
    }
  })
  if (sessionElement.value) sizeObserver.observe(sessionElement.value)
  if (readingElement.value) sizeObserver.observe(readingElement.value)
  if (hitLayoutElement.value) sizeObserver.observe(hitLayoutElement.value)
})
const dirty = computed(() => text.value !== committed.value || markDirty.value)
const noHits: TextRange[] = []
const displayedHits = computed(() => {
  if (text.value !== committed.value || loaded.value?.meta.textVersion !== baseVersion.value) return noHits
  return hits.value.length ? hits.value : vectorHits.value
})
const pageNo = computed(() => Math.max(1, Number(props.tab.state.page) || 1))
const expectedDocumentUuid = computed(() =>
  String(
    props.tab.state.documentUuid ||
      (props.tab.state.document as any)?.uuid ||
      '',
  ),
)
const matchesTarget = computed(() =>
  Boolean(
    loaded.value &&
      library.ready &&
      loaded.value.meta.generation === library.value.generation &&
      loaded.value.meta.doc.id === Number(props.tab.state.docId) &&
      loaded.value.meta.page === pageNo.value &&
      (!expectedDocumentUuid.value ||
        loaded.value.meta.documentUuid === expectedDocumentUuid.value),
  ),
)
const totalPages = computed(
  () =>
    loaded.value?.meta.doc.pages ||
    Number((props.tab.state.document as any)?.pages) ||
    1,
)
const currentItemTime = computed(() =>
  workbench.documentById?.(Number(props.tab.state.docId))?.itemTime ??
  (props.tab.state.document as { itemTime?: import('../../catalogueAdmin').ItemTime | null } | undefined)?.itemTime ??
  loaded.value?.meta.doc.itemTime ??
  null,
)
const itemTimeTooltip = computed(() => {
  const t = currentItemTime.value
  if (!t) return ''
  const cal = t.calendar === 'gregorian' ? '公历' : t.calendar === 'lunar' ? '阴历（仅年区间）' : '未明历法（仅年区间）'
  const span = t.startIso === t.endIso ? t.startIso : `${t.startIso} – ${t.endIso}`
  return `条目时间：${t.rawText}（${span}，${cal}），全篇多页多版本共用`
})
const source = computed(() =>
  sources.value.find((item) => item.file_id === sourceId.value),
)
const scanAlignment = shallowRef<ReaderSourceAlignment | null>(null)
const markdownBody = computed(() => loaded.value?.meta.textFormat === 'markdown')
const isScan = (file: SourceResource) => ['.pdf', '.png', '.jpg', '.jpeg'].includes(file.format)
const autoScan = computed(() => {
  const alignment = scanAlignment.value
  const file = sources.value.find(item => item.file_id === alignment?.fileId)
  return alignment && file && (!file.digest || file.digest === alignment.sourceHash) &&
    alignment.pageCount === totalPages.value && pageNo.value <= alignment.pageCount ? alignment : undefined
})
const matchingSource = computed(() =>
  loaded.value?.meta.sourceRefs?.find(
    (item) => item.fileId === sourceId.value && item.sourcePageNo !== null,
  ) ?? (autoScan.value?.fileId === sourceId.value
    ? { fileId: sourceId.value!, sourcePageNo: pageNo.value, role: 'comparison' } : undefined),
)
const proofMapping = computed(() => {
  const available = (loaded.value?.meta.sourceRefs || []).filter(
    row => row.sourcePageNo !== null && sources.value.some(file => file.file_id === row.fileId),
  )
  const unique = (rows: typeof available) => {
    const distinct = new Map(rows.map(row => [`${row.fileId}:${row.sourcePageNo}`, row]))
    return distinct.size === 1 ? distinct.values().next().value : undefined
  }
  const scanRefs = available.filter(row => sources.value.some(file => file.file_id === row.fileId && isScan(file)))
  if (markdownBody.value && sources.value.some(isScan)) {
    return unique(scanRefs.filter(row => row.fileId === (proofPreferredFile.value ?? sourceId.value)))
      || unique(scanRefs)
      || (autoScan.value ? { fileId: autoScan.value.fileId, sourcePageNo: pageNo.value, role: 'comparison' } : undefined)
  }
  return unique(available.filter(row => row.fileId === (proofPreferredFile.value ?? sourceId.value)))
    || unique(available.filter(row => row.role === 'body'))
    || unique(available)
    || (autoScan.value ? { fileId: autoScan.value.fileId, sourcePageNo: pageNo.value, role: 'body' } : undefined)
})
const showingSource = computed(() => mode.value === 'source' || (mode.value === 'edit' && proofVisible.value))
const linkedSource = computed(() => mode.value === 'edit' && !manualMapping.value)
const displayedSource = computed(() => linkedSource.value
  ? sources.value.find(file => file.file_id === proofMapping.value?.fileId)
  : source.value)
const displayedSourcePage = computed(() => linkedSource.value ? proofMapping.value?.sourcePageNo ?? 1 : sourcePage.value)
const proofSize = computed(() => Number(props.tab.state[proofDirection.value === 'horizontal'
  ? 'readerProofHorizontal' : 'readerProofVertical']) || 50)
const proofPanel = ref<{ resize(size: number): void } | null>(null)
let restoringSplit = false
watch(proofDirection, async () => {
  restoringSplit = true
  await nextTick()
  proofPanel.value?.resize(proofSize.value)
  restoringSplit = false
}, { flush: 'sync' })
function storeProofSize(size: number) {
  if (restoringSplit || mode.value !== 'edit' || !proofVisible.value) return
  props.tab.state[proofDirection.value === 'horizontal' ? 'readerProofHorizontal' : 'readerProofVertical'] = size
}
function storeNavigationSize(pixels: number) {
  if (!navigationOpen.value || narrowNavigation.value) return
  const width = Math.round(pixels)
  if (width >= 224 && width <= 480) props.tab.state.readerNavigationWidth = width
}
const fontSize = computed(() => workbench.preferences.readerFontSize || 18)
const scanInput = ref(String(pageNo.value))
const inputPage = computed(() => /^\d+$/.test(scanInput.value) ? Number(scanInput.value) : 0)
const labelRevision = ref(0)
const inputLabel = ref('')
let labelsDirty = false
let labelRefreshTimer: ReturnType<typeof setTimeout> | undefined
watch(pageNo, value => { scanInput.value = String(value) })
watch([scanInput, matchesTarget, () => props.visible, () => library.value.generation, labelRevision,
  () => loaded.value?.meta.documentUuid, () => loaded.value?.meta.label], (_, __, cleanup) => {
  inputLabel.value = ''
  if (!props.visible || !matchesTarget.value) return
  const number = inputPage.value
  if (!Number.isSafeInteger(number) || number < 1 || number > totalPages.value) return
  if (number === pageNo.value && !labelsDirty) {
    inputLabel.value = loaded.value?.meta.label ? '原书页 ' + loaded.value.meta.label : '原书页码未标注'
    return
  }
  const fixed = params(), key = `${fixed.generation}:${fixed.doc_id}:${fixed.document_uuid}`
  let active = true
  const timer = setTimeout(async () => {
    try {
      const result = await readerCall<{ rows: ReaderPageLabel[] }>('labels-list', { ...fixed, scan_page_no: number, limit: 1 })
      if (!active || key !== `${library.value.generation}:${props.tab.state.docId}:${expectedDocumentUuid.value}`) return
      const label = result.rows.find(row => row.scanPageNo === number)?.label
      inputLabel.value = label ? '原书页 ' + label : '原书页码未标注'
      if (number === pageNo.value && loaded.value) {
        labelsDirty = false
        loaded.value = { ...loaded.value, meta: { ...loaded.value.meta, label: label ?? null } }
      }
    } catch {
      if (active) inputLabel.value = '页码提示暂不可用'
    }
  }, 120)
  cleanup(() => { active = false; clearTimeout(timer) })
}, { immediate: true })
let ticket = 0,
  disposed = false,
  releasePage = () => {},
  hitAbort: AbortController | null = null
let draftTimer = 0,
  maxDraftTimer = 0,
  sourceTicket = 0,
  sourceListTicket = 0,
  ignoreChanges = false
let writes: Promise<void> = Promise.resolve(),
  commitPromise: Promise<void> | null = null
let writingDraft: { id: string; seq: number } | undefined
const local = new Map<
  string,
  {
    text: string
    base: string
    version: string
    marks: ReaderAnnotation[]
    markDirty: boolean
    id: string
    seq: number
    view: any
  }
>()
const overlayReason = `reader-dialog-${props.tab.id}`
const params = () => {
  const meta = loaded.value?.meta
  if (!meta) throw new Error('正文尚未就绪。')
  return {
    generation: meta.generation,
    doc_id: meta.doc.id,
    page_id: meta.pageId,
    page_uuid: meta.pageUuid,
    document_uuid: meta.documentUuid,
    library_uuid: meta.libraryUuid,
  }
}
const localKey = () =>
  loaded.value
    ? `${loaded.value.meta.libraryUuid}:${loaded.value.meta.pageUuid}`
    : ''
interface PendingCommit {
  target: ReturnType<typeof params>
  page: number
  expectedVersion: string
  commitId: string
  snapshot: { text: string; marks: ReaderAnnotation[]; id: string; seq: number }
}
const pendingCommits = new Map<string, PendingCommit>()
const pendingRestores = new Map<
  string,
  {
    target: ReturnType<typeof params>
    expectedVersion: string
    previousVersion: string
    commitId: string
  }
>()
function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value))
}
function message(exc: unknown) {
  return readerError(exc)
}
function protectTab() {
  props.tab.dirty = dirty.value || metadataDirty.value
  props.tab.state.draftSafe =
    !metadataDirty.value && (!dirty.value || persistedSeq.value === seq.value)
}
function metadataChanged(value: boolean) {
  metadataDirty.value = value
  protectTab()
}
function remember() {
  if (!loaded.value) return
  if (matchesTarget.value && mode.value !== 'source' && editor.value)
    props.tab.state.readerTextState = editor.value.getViewState()
  props.tab.state.readerMode = mode.value
  rememberSource()
  props.tab.state.sourceFileId = sourceId.value
  props.tab.state.sourcePageNo = sourcePage.value
  if (dirty.value)
    local.set(localKey(), {
      text: text.value,
      base: committed.value,
      version: baseVersion.value,
      marks: clone(annotations.value),
      markDirty: markDirty.value,
      id: draftId.value,
      seq: seq.value,
      view: matchesTarget.value ? props.tab.state.readerTextState : local.get(localKey())?.view,
    })
  else local.delete(localKey())
}
function draftChanged() {
  if (ignoreChanges) return
  const pending = pendingCommits.get(localKey())
  if (pending && draftId.value === pending.snapshot.id) {
    // The submitted snapshot must remain immutable until its receipt is known.
    draftId.value = crypto.randomUUID()
    persistedSeq.value = -1
  }
  seq.value += 1
  protectTab()
  if (!dirty.value) return
  draftStatus.value = '草稿尚未保存'
  window.clearTimeout(draftTimer)
  draftTimer = window.setTimeout(() => void flushDraft().catch(() => {}), 500)
  if (!maxDraftTimer)
    maxDraftTimer = window.setTimeout(() => {
      maxDraftTimer = 0
      void flushDraft().catch(() => {})
    }, 2000)
}
function textChanged(value: string) {
  text.value = value
  draftChanged()
}
function marksChanged(value: ReaderAnnotation[]) {
  const deleted = annotations.value.filter(mark => mark.deleted)
  const removedIds = new Set(deleted.map(mark => mark.id))
  annotations.value = [...value.filter(mark => !removedIds.has(mark.id)), ...deleted]
  markDirty.value = true
}
async function flushDraft() {
  // Page changes, autosave and closing a tab must wait for the whole save, including draft I/O.
  if (commitPromise) await commitPromise.catch(() => {})
  await persistDraft()
  if (commitPromise) {
    await commitPromise.catch(() => {})
    await persistDraft()
  }
}

async function persistDraft() {
  remember()
  window.clearTimeout(draftTimer)
  window.clearTimeout(maxDraftTimer)
  maxDraftTimer = 0
  if (!dirty.value || !loaded.value || persistedSeq.value === seq.value)
    return writes.catch(() => {})
  if (!draftId.value) draftId.value = crypto.randomUUID()
  if (writingDraft?.id === draftId.value && writingDraft.seq === seq.value) return writes
  const snapshot = {
    ...params(),
    draft_id: draftId.value,
    seq: seq.value,
    base_version: baseVersion.value,
    text: text.value,
    annotations: clone(annotations.value),
  }
  props.tab.state.readerDraftId = snapshot.draft_id
  props.tab.state.readerDraftPageUuid = loaded.value.meta.pageUuid
  const write = writes
    .catch(() => {})
    .then(async () => {
      const characters = Array.from(snapshot.text),
        size = 100_000
      let result: any
      for (
        let offset = 0;
        offset < Math.max(1, characters.length);
        offset += size
      ) {
        result = await readerCall('draft-put', {
          ...snapshot,
          text: characters.slice(offset, offset + size).join(''),
          offset,
          total_chars: characters.length,
          complete: offset + size >= characters.length,
        })
      }
      if (!result?.saved)
        throw new Error('这份草稿未持久保存，请重试；输入仍保留。')
      if (
        loaded.value?.meta.pageUuid === snapshot.page_uuid &&
        draftId.value === snapshot.draft_id &&
        seq.value === snapshot.seq
      ) {
        persistedSeq.value = snapshot.seq
        protectTab()
        draftStatus.value = '草稿已保存，尚未提交正文'
      }
    })
  writes = write
  writingDraft = { id: snapshot.draft_id, seq: snapshot.seq }
  try {
    await write
  } catch (exc) {
    error.value = message(exc)
    props.tab.state.draftSafe = false
    draftStatus.value = '草稿保存失败，输入仍在'
    throw exc
  } finally {
    if (writes === write) writingDraft = undefined
  }
}
const unregisterFlush = registerReaderFlusher(props.tab.id, async () => {
  if (navigation.value && !(await navigation.value.requestClose()))
    throw new Error('阅读辅助信息仍在编辑，请保存或放弃修改后再关闭。')
  await nextTick()
  await flushDraft()
  protectTab()
})

async function rows(operation: any, base: Record<string, unknown>) {
  const result: any[] = []
  let offset = 0
  do {
    const page = await readerCall(operation, { ...base, offset, limit: 100 })
    result.push(...(page.rows || []))
    offset += page.rows?.length || 0
    if (!page.rows?.length || offset >= page.total) break
  } while (!disposed)
  return result
}
async function auxiliary(current: number) {
  const target = params()
  const results = await Promise.allSettled([
    rows('annotations-list', target),
    readerCall('previous', target),
    rows('draft-list', target),
  ])
  if (current !== ticket || disposed) return
  const [marks, previous, drafts] = results
  if (marks.status === 'fulfilled' && !markDirty.value) {
    annotations.value = marks.value
    baseAnnotations.value = clone(marks.value)
  }
  if (previous.status === 'fulfilled')
    previousAvailable.value = previous.value.available
  if (drafts.status === 'fulfilled')
    recoveries.value = drafts.value.filter(
      (item) =>
        item.pageUuid === loaded.value?.meta.pageUuid &&
        item.draftId !== draftId.value,
    )
}
let revealedSearchContext = props.tab.state.searchContext
async function load() {
  const current = ++ticket
  loading.value = true
  try {
    await flushDraft()
  } catch {
    if (loaded.value) props.tab.state.page = loaded.value.meta.page
    loading.value = false
    return
  }
  if (current !== ticket || disposed) return
  if (!props.visible) {
    loading.value = false
    return
  }
  releasePage()
  hitAbort?.abort()
  selected.value = { ranges: [], exact: '', prefix: '', suffix: '' }
  noteSelection.value = null
  note.value = ''
  noteOpen.value = false
  noteError.value = ''
  hits.value = []
  vectorHits.value = []
  hitIndex.value = 0
  hitLocating.value = false
  if (
    !library.ready ||
    String(library.value.path || '')
      .replace(/\\/g, '/')
      .toLowerCase() !==
      String(props.tab.state.libraryPath || '')
        .replace(/\\/g, '/')
        .toLowerCase()
  ) {
    error.value = '请先明确打开此标签所属的资料库。'
    loading.value = false
    return
  }
  loading.value = true
  error.value = ''
  readFailure.value = false
  feedback.value = ''
  previousAvailable.value = false
  recoveries.value = []
  const target = {
    generation: library.value.generation,
    docId: Number(props.tab.state.docId),
    page: pageNo.value,
    documentUuid: expectedDocumentUuid.value || undefined,
  }
  const lease = acquireReaderPage(target)
  releasePage = lease.release
  try {
    const result = await lease.promise
    if (
      current !== ticket ||
      disposed ||
      library.value.generation !== target.generation
    )
      return
    ignoreChanges = true
    loaded.value = { meta: clone(result.meta), text: result.text }
    manualMapping.value = false
    text.value = committed.value = result.text
    baseVersion.value = result.meta.textVersion
    annotations.value = []
    baseAnnotations.value = []
    markDirty.value = false
    seq.value = 0
    persistedSeq.value = -1
    draftId.value = ''
    props.tab.title =
      props.tab.kind === 'source'
        ? `原件 · ${result.meta.doc.title}`
        : result.meta.doc.title
    Object.assign(props.tab.state, {
      libraryGeneration: target.generation,
      pageUuid: result.meta.pageUuid,
      documentUuid: result.meta.documentUuid,
      libraryUuid: result.meta.libraryUuid,
    })
    const remembered = local.get(localKey())
    if (remembered) {
      text.value = remembered.text
      committed.value = remembered.base
      baseVersion.value = remembered.version
      annotations.value = remembered.marks
      markDirty.value = remembered.markDirty
      draftId.value = remembered.id
      seq.value = remembered.seq
      props.tab.state.readerTextState = remembered.view
    }
    if (remembered) persistedSeq.value = remembered.seq
    protectTab()
    draftStatus.value = dirty.value ? '已恢复本标签草稿，尚未提交正文' : ''
    ignoreChanges = false
    if (showingSource.value) void loadSources()
    loading.value = false
    await nextTick()
    if (current !== ticket) return
    const savedTextView = props.tab.state.readerTextState as Partial<ReaderTextViewState> | undefined
    if (mode.value !== 'source' && savedTextView)
      editor.value?.setViewState({
        ...savedTextView,
        ...(mode.value === 'edit' ? { mode: 'source' as const } : {}),
      })
    restoreKeyboardFocus()
    void auxiliary(current)
    applyVectorLocationOnLoaded()
    const context = readSearchContext(props.tab)
    hitLocating.value = Boolean(context)
    if (context) {
      const searchState = props.tab.state.searchContext
      const restorePosition = savedTextView?.previewAnchor !== undefined ||
        Boolean(Number(savedTextView?.scrollTop) || Number(savedTextView?.previewScrollTop) || Number(props.tab.state.scrollTop))
      const controller = new AbortController()
      hitAbort = controller
      void readHitRanges(
        target,
        context.query,
        result.meta.textVersion,
        controller.signal,
        {pages:context.pages,onLimit:(shown,total)=>{if(current===ticket)feedback.value=`已显示前${shown}处高亮（本页共${total}词次），全部词次可在段落中逐处定位。`}},
      )
        .then((value) => {
          if (current === ticket && !controller.signal.aborted && baseVersion.value === result.meta.textVersion) {
            hits.value = value
            hitIndex.value = 0
            const precise=lastPreciseJump&&lastPreciseJump.generation===target.generation&&lastPreciseJump.documentId===props.tab.state.docId&&lastPreciseJump.page===target.page
            if (!precise && text.value === result.text && (searchState !== revealedSearchContext || !restorePosition) && value[0])
              editor.value?.jumpTo([value[0]])
            revealedSearchContext = searchState
          }
        })
        .catch((exc) => {
          if (current === ticket && !controller.signal.aborted && exc.name !== 'AbortError')
            feedback.value = '命中位置暂不可用，可重新载入正文。'
        })
        .finally(() => { if (current === ticket) hitLocating.value = false })
    }
    if (target.page < result.meta.doc.pages)
      void prefetchReaderPage({ ...target, page: target.page + 1 })
    if (target.page > 1)
      void prefetchReaderPage({ ...target, page: target.page - 1 })
  } catch (exc: any) {
    if (current === ticket && exc.name !== 'AbortError') {
      error.value = message(exc)
      readFailure.value = true
    }
  } finally {
    if (current === ticket) loading.value = false
    ignoreChanges = false
    if (current === ticket && loaded.value && props.tab.state.vectorLocation) {
      void applyVectorLocationInteractive()
    }
  }
}

async function navigate(
  target: {
    page: number
    ranges?: TextRange[]
    textVersion?: string
    libraryUuid?: string
    documentUuid?: string
    pageUuid?: string
  },
) {
  if (!loaded.value || !library.ready) return false
  const generation = library.value.generation, documentId = props.tab.state.docId
  const number = Math.max(
    1,
    Math.min(totalPages.value, Math.trunc(Number(target.page))),
  )
  if (!Number.isFinite(number)) return false
  try {
    await flushDraft()
  } catch {
    return false
  }
  // A save awaited by flushDraft may have opened a conflict for this page.
  if (conflictOpen.value || generation !== library.value.generation || documentId !== props.tab.state.docId || disposed) return false
  if (!target.ranges) {
    lastPreciseJump = undefined
    vectorHits.value = []
  }
  if (pageNo.value === number) {
    if ((target.libraryUuid || target.documentUuid || target.pageUuid) && !vectorIdentityMatches(target, loaded.value.meta)) {
      feedback.value = '出处页面已变化，请重新检索后定位。'
      return false
    }
    if(target.textVersion&&loaded.value.meta.textVersion!==target.textVersion){feedback.value='段落正文已更新，请重新检索后定位。';return false}
    if (target.ranges?.length) {
      if (mode.value === 'source') {
        mode.value = 'text'
        props.tab.state.readerMode = 'text'
        await nextTick()
      }
      if (!hits.value.length) vectorHits.value = clone(target.ranges)
      editor.value?.jumpTo(target.ranges)
    }
    return true
  }
  props.tab.state.page = number
  props.tab.state.scrollTop = 0
  props.tab.state.readerTextState = undefined
  if (target.ranges?.length || target.textVersion || target.libraryUuid || target.documentUuid || target.pageUuid) {
    pendingJump = {
      generation,
      documentId,
      page: number,
      ranges: target.ranges ?? [],
      textVersion: target.textVersion,
      libraryUuid: target.libraryUuid,
      documentUuid: target.documentUuid,
      pageUuid: target.pageUuid,
    }
  }
  return true
}
async function changeScanPage(event: Event) {
  const input = event.target as HTMLInputElement
  scanInput.value = input.value
  const submitted = input.value
  await navigate({ page: Number(input.value) })
  if (input.value === submitted) {
    scanInput.value = String(pageNo.value)
    input.value = scanInput.value
  }
}
let pendingJump: {
  generation: string
  documentId: unknown
  page: number
  ranges: TextRange[]
  textVersion?: string
  libraryUuid?: string
  documentUuid?: string
  pageUuid?: string
} | undefined
let lastPreciseJump:{generation:string;documentId:unknown;page:number}|undefined
let consumedVectorLocationToken = ''
type SessionVectorLocation = {
  token?: string
  page: number
  textVersion?: string
  ranges?: TextRange[]
  libraryUuid?: string
  documentUuid?: string
  pageUuid?: string
}
function vectorIdentityMatches(
  target: { libraryUuid?: string; documentUuid?: string; pageUuid?: string },
  meta: { libraryUuid?: string; documentUuid?: string; pageUuid?: string } | undefined,
): boolean {
  if (!meta) return false
  if (target.libraryUuid && meta.libraryUuid !== target.libraryUuid) return false
  if (target.documentUuid && meta.documentUuid !== target.documentUuid) return false
  if (target.pageUuid && meta.pageUuid !== target.pageUuid) return false
  return true
}
function applyVectorLocationOnLoaded() {
  const loc = props.tab.state.vectorLocation as SessionVectorLocation | undefined
  if (!loc?.token || loc.token === consumedVectorLocationToken || !loaded.value) return
  if (loc.page !== loaded.value.meta.page) {
    void applyVectorLocationInteractive()
    return
  }
  consumedVectorLocationToken = loc.token
  delete props.tab.state.vectorLocation
  if (dirty.value) {
    feedback.value = '正文未保存，保存后可精确定位片段。'
    return
  }
  if ((loc.libraryUuid || loc.documentUuid || loc.pageUuid) && !vectorIdentityMatches(loc, loaded.value.meta)) {
    feedback.value = '出处页面已变化，请重新检索后定位。'
    return
  }
  if (loc.textVersion && loaded.value.meta.textVersion !== loc.textVersion) {
    feedback.value = '正文已更新，请重新检索后定位。'
    return
  }
  if (loc.ranges?.length) {
    lastPreciseJump = { generation: library.value.generation, documentId: props.tab.state.docId, page: loc.page }
    if (mode.value === 'source') {
      mode.value = 'text'
      props.tab.state.readerMode = 'text'
    }
    if (!hits.value.length) vectorHits.value = clone(loc.ranges)
    void nextTick(() => editor.value?.jumpTo(loc.ranges!))
  }
}
async function applyVectorLocationInteractive() {
  const loc = props.tab.state.vectorLocation as SessionVectorLocation | undefined
  if (!loc?.token || loc.token === consumedVectorLocationToken || !loaded.value || loading.value) return
  consumedVectorLocationToken = loc.token
  delete props.tab.state.vectorLocation
  if (dirty.value && loc.page === pageNo.value) {
    feedback.value = '正文未保存，保存后可精确定位片段。'
    return
  }
  const precise = { generation: library.value.generation, documentId: props.tab.state.docId, page: loc.page }
  lastPreciseJump = precise
  const ok = await navigate({
    page: loc.page,
    ranges: loc.ranges?.length ? loc.ranges : undefined,
    textVersion: loc.textVersion,
    libraryUuid: loc.libraryUuid,
    documentUuid: loc.documentUuid,
    pageUuid: loc.pageUuid,
  })
  if (!ok && lastPreciseJump === precise) lastPreciseJump = undefined
}
watch(() => props.tab.state.vectorLocation, () => {
  // GUI-VECTOR-011: Wait until a reused background tab becomes visible so load() cannot reset the jump.
  if (props.visible && loaded.value && !loading.value) void applyVectorLocationInteractive()
})
watch(()=>props.tab.state.searchContext,()=>{lastPreciseJump=undefined; vectorHits.value=[]})
let drawerJump: { generation: string; documentId: unknown; page: number } | undefined
watch([matchesTarget, loading], ([matches, busy]) => {
  if (!matches || busy) return
  const jump = pendingJump, drawer = drawerJump
  pendingJump = undefined
  drawerJump = undefined
  const isCurrent = (target: NonNullable<typeof drawerJump>) =>
    target.generation === library.value.generation && target.documentId === props.tab.state.docId && target.page === pageNo.value
  if (jump && isCurrent(jump)) {
    if ((jump.libraryUuid || jump.documentUuid || jump.pageUuid) && !vectorIdentityMatches(jump, loaded.value?.meta)) {
      feedback.value = '出处页面已变化，请重新检索后定位。'
    } else if (jump.textVersion && jump.textVersion !== loaded.value?.meta.textVersion) {
      feedback.value = '段落正文已更新，请重新检索后定位。'
    } else if (jump.ranges.length) {
      if (mode.value === 'source') {
        mode.value = 'text'
        props.tab.state.readerMode = 'text'
      }
      if (!hits.value.length) vectorHits.value = clone(jump.ranges)
      void nextTick(() => editor.value?.jumpTo(jump.ranges))
    }
  }
  if (drawer && isCurrent(drawer) && narrowNavigation.value) closeDrawer()
}, { flush: 'post' })
async function navigateFromSidebar(target: { page: number; ranges?: TextRange[] }) {
  if (!await navigate(target) || !narrowNavigation.value) return
  if (matchesTarget.value && !loading.value) closeDrawer()
  else drawerJump = { generation: library.value.generation, documentId: props.tab.state.docId, page: pageNo.value }
}
function closeDrawer() {
  navigationOpen.value = false
  void nextTick(() => (navigationToggle.value?.$el as HTMLElement | undefined)?.focus())
}
async function toggleNavigation() {
  if (navigationOpen.value) { closeDrawer(); return }
  navigationOpen.value = true
  if (narrowNavigation.value) {
    await nextTick()
    navigationDrawer.value?.querySelector<HTMLElement>('button')?.focus()
  }
}
async function navigateSection(target:HitJump) {
  if(dirty.value&&target.page===pageNo.value){feedback.value='正文未保存，保存后可精确定位词次。';return}
  if (listOnly.value) {
    returnFromHits()
    await nextTick()
  }
  const precise={generation:library.value.generation,documentId:props.tab.state.docId,page:target.page}
  lastPreciseJump=precise
  if(!await navigate({page:target.page,ranges:[target.range],textVersion:target.textVersion})) {
    if(lastPreciseJump===precise)lastPreciseJump=undefined
  }
}
async function saveFormal() {
  if (saving.value || !dirty.value || !loaded.value || !matchesTarget.value || loading.value) return
  saving.value = true
  error.value = ''
  feedback.value = ''
  const initialSeq = seq.value
  try {
    commitPromise = commitFormal(loaded.value.meta.page)
    await commitPromise
  } catch (exc) {
    error.value = message(exc)
  } finally {
    commitPromise = null
    saving.value = false
    if (dirty.value && seq.value !== initialSeq) void flushDraft().catch(() => {})
  }
}

async function commitFormal(page: number) {
  const key = localKey()
  let pending = pendingCommits.get(key)
  if (!pending) {
    // Freeze before the first await. draftChanged() forks later edits onto another draft.
    if (!draftId.value) draftId.value = crypto.randomUUID()
    pending = {
      target: params(),
      page,
      expectedVersion: baseVersion.value,
      commitId: crypto.randomUUID(),
      snapshot: {
        text: text.value,
        marks: clone(annotations.value),
        id: draftId.value,
        seq: seq.value,
      },
    }
    pendingCommits.set(key, pending)
    try {
      await persistDraft()
    } catch (exc) {
      // Nothing was submitted. Only a lost commit receipt should pin the old version.
      pendingCommits.delete(key)
      throw exc
    }
  }
  const { target, page: targetPage, expectedVersion, commitId, snapshot } = pending
  if (disposed || key !== localKey() || target.generation !== library.value.generation) return
  const result = await readerCall<ReaderCommitResult>('commit', {
    ...target,
    expected_version: expectedVersion,
    commit_id: commitId,
    draft_id: snapshot.id,
    seq: snapshot.seq,
    annotations: snapshot.marks,
  })
  if (result.conflict) {
    pendingCommits.delete(key)
    await showConflict()
    return
  }
  if (!result.saved) throw new Error('正文未保存，草稿已保留。')
  pendingCommits.delete(key)
  if (result.textVersion !== expectedVersion) {
    // Search offsets are tied to the version read by this tab. Never paint
    // them onto rearranged text, even if the original read finishes late.
    hitAbort?.abort()
    hits.value = []
    vectorHits.value = []
    lastPreciseJump = undefined
  }
  if (result.replayed && result.commitTextVersion !== result.textVersion) {
    // A receipt identifies our original write, but the current page may already
    // belong to a later writer. Only an explicit rebase may adopt that version.
    if (draftId.value === snapshot.id) {
      draftId.value = crypto.randomUUID()
      persistedSeq.value = -1
      protectTab()
    }
    await persistDraft()
    await showConflict()
    return
  }
  let completeMarks = result.annotations || snapshot.marks
  if ((result.annotationsTotal || 0) > completeMarks.length)
    completeMarks = await rows('annotations-list', target)
  committed.value = snapshot.text
  baseVersion.value = result.textVersion
  if (loaded.value?.meta.pageUuid === target.page_uuid)
    loaded.value = {
      text: snapshot.text,
      meta: { ...loaded.value.meta, textVersion: result.textVersion },
    }
  previousAvailable.value = result.previousAvailable
  const unchanged =
    seq.value === snapshot.seq && text.value === snapshot.text
  baseAnnotations.value = clone(completeMarks)
  if (unchanged) {
    annotations.value = completeMarks
    markDirty.value = false
  } else {
    const publishedIds = new Set(completeMarks.map((mark) => mark.id))
    annotations.value = annotations.value.flatMap((mark) => {
      if (mark.deleted) {
        const current = completeMarks.find(item => item.id === mark.id)
        return current ? [{ ...current, deleted: true }] : []
      }
      if (mark.draftOnly && snapshot.marks.some(item => item.id === mark.id)) {
        const duplicate = completeMarks.find(item => readerMarkMatches(item, mark.kind, mark.ranges, mark.note))
        if (duplicate) {
          const merged = { ...mark, id: duplicate.id, textVersion: result.textVersion }
          delete merged.draftOnly
          return [merged]
        }
      }
      if (!publishedIds.has(mark.id) || !mark.draftOnly) return mark
      const published = { ...mark }
      delete published.draftOnly
      return published
    })
  }
  if (unchanged || draftId.value === snapshot.id) draftId.value = ''
  persistedSeq.value = -1
  protectTab()
  props.tab.state.readerDraftId = undefined
  if (unchanged) {
    local.delete(localKey())
    draftStatus.value = ''
    feedback.value =
      result.draftClosed === false
        ? '正文已保存，旧草稿清理尚未完成，可稍后处理。'
        : '正文已保存；相关向量需重新生成。'
  } else {
    seq.value += 1
    draftStatus.value = '保存期间的新修改保留为草稿'
  }
  await invalidateReaderPages(
    target.generation,
    Number(target.doc_id),
    targetPage,
  )
}
async function showConflict() {
  if (!loaded.value) return
  try {
    await invalidateReaderPages(
      loaded.value.meta.generation,
      loaded.value.meta.doc.id,
      loaded.value.meta.page,
    )
    const fresh = acquireReaderPage({
      generation: loaded.value.meta.generation,
      docId: loaded.value.meta.doc.id,
      page: loaded.value.meta.page,
      documentUuid: loaded.value.meta.documentUuid,
    })
    try {
      const value = await fresh.promise
      currentFormal.value = value.text
      currentFormalVersion.value = value.meta.textVersion
      conflictOpen.value = true
    } finally {
      fresh.release()
    }
  } catch (exc) {
    error.value = message(exc)
  }
}
async function rebaseDraft() {
  committed.value = currentFormal.value
  baseVersion.value = currentFormalVersion.value
  if (loaded.value)
    loaded.value = {
      text: currentFormal.value,
      meta: { ...loaded.value.meta, textVersion: currentFormalVersion.value },
    }
  conflictOpen.value = false
  seq.value += 1
  persistedSeq.value = -1
  props.tab.state.draftSafe = false
  await flushDraft()
}
async function recoverDraft(item: any) {
  try {
    if (dirty.value) await flushDraft()
    const target = params(),
      expectedSeq = item.seq,
      current = ticket
    let offset = 0,
      restored = '',
      result: any,
      marks: ReaderAnnotation[] | undefined
    let recoveredBase: string | undefined, recoveredTotal: number | undefined
    do {
      result = await readerCall('draft-get', {
        ...target,
        draft_id: item.draftId,
        offset,
      })
      if (!result.draft) throw new Error('草稿已关闭或不属于此资料库。')
      if (current !== ticket || target.generation !== library.value.generation)
        return
      if (
        result.draft.seq !== expectedSeq ||
        result.draft.pageUuid !== target.page_uuid
      )
        throw new Error('草稿版本或目标已改变，未拼接不同草稿。')
      if (
        recoveredBase !== undefined &&
        (result.draft.baseVersion !== recoveredBase ||
          result.totalChars !== recoveredTotal)
      )
        throw new Error('草稿基础版本已改变，未拼接不同草稿。')
      recoveredBase = result.draft.baseVersion
      recoveredTotal = result.totalChars
      restored += result.draft.text || ''
      marks ??= result.draft.annotations
      if (result.nextOffset <= offset && offset < result.totalChars)
        throw new Error('草稿分块读取未前进。')
      offset = result.nextOffset
    } while (offset < result.totalChars)
    text.value = restored
    baseVersion.value = result.draft.baseVersion
    annotations.value = marks || annotations.value
    draftId.value = item.draftId
    seq.value = item.seq
    persistedSeq.value = item.seq
    markDirty.value = true
    mode.value = 'edit'
    protectTab()
    draftStatus.value = '已恢复草稿，尚未提交正文'
    recoveries.value = recoveries.value.filter(
      (row) => row.draftId !== item.draftId,
    )
    if (baseVersion.value !== loaded.value?.meta.textVersion)
      await showConflict()
  } catch (exc) {
    error.value = message(exc)
  }
}
async function discardDraft() {
  try {
    await writes.catch(() => {})
    if (draftId.value)
      await readerCall('draft-discard', {
        ...params(),
        draft_id: draftId.value,
        seq: seq.value,
      })
    const pending = pendingCommits.get(localKey())
    if (pending && pending.snapshot.id !== draftId.value)
      await readerCall('draft-discard', {
        ...pending.target,
        draft_id: pending.snapshot.id,
        seq: pending.snapshot.seq,
      })
    pendingCommits.delete(localKey())
    text.value = committed.value
    annotations.value = clone(baseAnnotations.value)
    markDirty.value = false
    draftId.value = ''
    seq.value = 0
    persistedSeq.value = -1
    protectTab()
    local.delete(localKey())
    draftStatus.value = ''
    discardOpen.value = false
    if (pending) {
      await invalidateReaderPages(
        pending.target.generation,
        Number(pending.target.doc_id),
      )
      if (loaded.value?.meta.pageUuid === pending.target.page_uuid) await load()
    }
  } catch (exc) {
    error.value = message(exc)
  }
}
async function showPrevious() {
  try {
    previousText.value = ''
    let offset = 0,
      value: any,
      version = ''
    const target = params(),
      current = ticket
    do {
      value = await readerCall('previous', { ...target, offset })
      if (current !== ticket || target.generation !== library.value.generation)
        return
      if (version && version !== value.textVersion)
        throw new Error('上一版本已改变，未拼接不同版本。')
      version = value.textVersion
      previousText.value += value.text
      if (value.nextOffset <= offset && offset < value.totalChars)
        throw new Error('上一版本读取未前进。')
      offset = value.nextOffset
    } while (offset < value.totalChars)
    if (!value.available) throw new Error('没有上一版本。')
    pendingRestores.delete(localKey())
    previousVersion.value = value.textVersion
    previousOpen.value = true
  } catch (exc) {
    error.value = message(exc)
  }
}
async function restorePrevious() {
  if (dirty.value) {
    error.value = '请先保存或放弃当前草稿，再恢复上一版本。'
    return
  }
  try {
    saving.value = true
    const key = localKey()
    let pending = pendingRestores.get(key)
    if (!pending) {
      pending = {
        target: params(),
        expectedVersion: loaded.value!.meta.textVersion,
        previousVersion: previousVersion.value,
        commitId: crypto.randomUUID(),
      }
      pendingRestores.set(key, pending)
    }
    const result = await readerCall<ReaderCommitResult>('restore', {
      ...pending.target,
      expected_version: pending.expectedVersion,
      previous_version: pending.previousVersion,
      commit_id: pending.commitId,
    })
    if (result.conflict) {
      pendingRestores.delete(key)
      previousOpen.value = false
      if (loaded.value?.meta.pageUuid === pending.target.page_uuid) {
        await invalidateReaderPages(
          pending.target.generation,
          Number(pending.target.doc_id),
        )
        await load()
        error.value = '正式正文或上一版本已改变，请重新预览后再恢复。'
      }
      return
    }
    if (!result.saved) throw new Error('恢复尚未确认，请重试同一次恢复。')
    pendingRestores.delete(key)
    previousOpen.value = false
    await invalidateReaderPages(
      pending.target.generation,
      Number(pending.target.doc_id),
    )
    if (loaded.value?.meta.pageUuid === pending.target.page_uuid) {
      await load()
      feedback.value = '上一版本已恢复；恢复前的正文现在是上一版本。'
    }
  } catch (exc) {
    error.value = message(exc)
  } finally {
    saving.value = false
  }
}
async function addMark(kind: ReaderAnnotation['kind'], selection = selected.value) {
  if (!selection.ranges.length || !loaded.value || !matchesTarget.value || loading.value) return false
  error.value = ''
  const target = params()
  try {
    const duplicate = visibleAnnotations.value.find(mark => readerMarkMatches(mark, kind, selection.ranges, kind === 'note' ? note.value.trim() : ''))
    if (duplicate) {
      feedback.value = '此处已有相同标记。'
      return true
    }
    const mark: ReaderAnnotation = {
      ...clone(selection),
      id: crypto.randomUUID(),
      pageId: loaded.value.meta.pageId,
      textVersion: loaded.value.meta.textVersion,
      kind,
      color: 'yellow',
      note: kind === 'note' ? note.value.trim() : '',
      status: 'resolved',
    }
    if (dirty.value) {
      mark.draftOnly = true
      annotations.value = [...annotations.value, mark]
      markDirty.value = true
      draftChanged()
    } else {
      const result = await readerCall('annotations-upsert', {
        ...target,
        annotation: mark,
      })
      if (!result.saved || result.conflict || !result.row) throw new Error('正式正文已改变，标记未保存；选择和备注已保留，请重新核对正文。')
      if (loaded.value?.meta.pageUuid !== target.page_uuid || library.value.generation !== target.generation) return false
      annotations.value = [
        ...annotations.value.filter((item) => item.id !== result.row.id),
        result.row,
      ]
      baseAnnotations.value = [...baseAnnotations.value.filter(item => item.id !== result.row.id), clone(result.row)]
    }
    feedback.value = dirty.value
      ? '标记已加入草稿，保存正文后正式发布。'
      : '标记已保存。'
    return true
  } catch (exc) {
    if (kind === 'note' && noteOpen.value) noteError.value = message(exc)
    else error.value = message(exc)
    return false
  }
}
async function navigationChanged(kind: string) {
  if (kind.includes('annotation') && !dirty.value)
    annotations.value = await rows('annotations-list', params())
  else if (kind.includes('label')) {
    refreshPageLabels()
  }
}
function refreshPageLabels() {
  if (!matchesTarget.value) return
  labelsDirty = true
  clearTimeout(labelRefreshTimer)
  labelRefreshTimer = setTimeout(() => {
    void invalidateReaderPages(library.value.generation, Number(props.tab.state.docId))
    labelRevision.value++
  }, 20)
}
async function loadSources() {
  if (!props.visible || !matchesTarget.value || !loaded.value) return
  if (!window.shiliao?.catalogue?.sources) {
    sourcesReady.value = true
    return
  }
  const target = params(), key = sourceScope.value
  if (sourcesKey === key && (sourcesReady.value || sourcesPending)) {
    if (sourcesReady.value && mode.value === 'source' && matchingSource.value?.sourcePageNo)
      sourcePage.value = matchingSource.value.sourcePageNo
    return
  }
  if (sourcesKey && sourcesKey !== key) {
    sourcePositions.clear()
    sourceTextPositions.clear()
    renderedSourceText = undefined
    props.tab.state.readerSourceTextState = undefined
    sourceId.value = null
    proofPreferredFile.value = null
  }
  sourcesKey = key
  sourcesPending = true
  sourcesReady.value = false
  sourceError.value = ''
  sources.value = []
  scanAlignment.value = null
  const current = ++sourceListTicket
  try {
    const found: SourceResource[] = []
    let offset = 0
    do {
      const result = await window.shiliao.catalogue.sources(
        target.generation,
        [Number(target.doc_id)],
        offset,
      )
      if (
        current !== sourceListTicket ||
        disposed ||
        key !== sourceScope.value
      )
        return
      found.push(...result.rows)
      offset += result.rows.length
      if (!result.rows.length || offset >= result.total) break
    } while (true)
    sources.value = found
    if (found.some(isScan)) {
      const result = await readerCall<{ alignment: ReaderSourceAlignment | null }>('source-alignment', target)
        .catch(() => ({ alignment: null }))
      if (current !== sourceListTicket || disposed || key !== sourceScope.value) return
      scanAlignment.value = result.alignment
    }
    const preferred =
      Number(sourceId.value || props.tab.state.sourceFileId || props.tab.state.fileId)
    const mappedFile = loaded.value?.meta.sourceRefs?.find(row => row.role === 'body' && found.some(file => file.file_id === row.fileId))
      ?? loaded.value?.meta.sourceRefs?.find(row => found.some(file => file.file_id === row.fileId))
    sourceId.value = found.some((row) => row.file_id === preferred)
      ? preferred
      : mode.value === 'source' ? (mappedFile?.fileId ?? found[0]?.file_id ?? null) : null
    if (mode.value === 'source') restoreManualSourcePage()
    sourcesReady.value = true
  } catch (exc) {
    if (current === sourceListTicket) sourceError.value = message(exc)
  } finally {
    if (current === sourceListTicket) sourcesPending = false
  }
}
let sourcesKey = '', sourcesPending = false
const sourceScope = computed(() => {
  const meta = loaded.value?.meta
  return meta && meta.generation === library.value.generation && meta.doc.id === Number(props.tab.state.docId)
    ? `${meta.generation}:${meta.documentUuid}` : ''
})
function restoreManualSourcePage() {
  const restored = Number(props.tab.state.sourceFileId) === sourceId.value ? Number(props.tab.state.sourcePageNo) : 0
  sourcePage.value = source.value && ['.png', '.jpg', '.jpeg'].includes(source.value.format) ? 1
    : matchingSource.value?.sourcePageNo || sourcePositions.get(sourceId.value!)?.page || restored || 1
}
async function toggleProofSource() {
  rememberSource()
  proofVisible.value = !proofVisible.value
  props.tab.state.readerProofSourceHidden = !proofVisible.value
  manualMapping.value = false
  if (proofVisible.value) await loadSources()
}
function startMapping() {
  rememberSource()
  const mapping = proofMapping.value
  if (mapping) sourceId.value = mapping.fileId
  else if (!source.value) sourceId.value = sources.value[0]?.file_id ?? null
  manualMapping.value = true
  restoreManualSourcePage()
}
async function loadSourceText() {
  const selectedSource = displayedSource.value
  const current = ++sourceTicket,
    targetPage = displayedSourcePage.value
  rememberSourceText()
  renderedSourceText = undefined
  sourceBusy.value = false
  sourceText.value = ''
  if (!props.visible || !showingSource.value || !sourcesReady.value || !selectedSource || !['.txt', '.md'].includes(selectedSource.format)) {
    releaseSourceText()
    return
  }
  sourceBusy.value = true
  sourceError.value = ''
  try {
    const file = textSource?.url === selectedSource.url ? textSource : await readTextSource(selectedSource.url)
    if (current !== sourceTicket) return
    sourceTextPages.value = file.pageStarts.length
    if (
      !Number.isSafeInteger(targetPage) ||
      targetPage < 1 ||
      targetPage > file.pageStarts.length
    )
      throw new Error(`原件页超出范围，此文字原件共 ${file.pageStarts.length} 页。`)
    const nextPage = file.pageStarts[targetPage]
    sourceText.value = file.text.slice(file.pageStarts[targetPage - 1]!, nextPage === undefined ? file.text.length : nextPage - 1)
    renderedSourceText = { fileId: selectedSource.file_id, page: targetPage }
  } catch (exc) {
    if (current === sourceTicket) sourceError.value = message(exc)
  } finally {
    if (current === sourceTicket) sourceBusy.value = false
  }
  if (current !== sourceTicket || !renderedSourceText) return
  const position = renderedSourceText
  await nextTick()
  if (current !== sourceTicket || disposed) return
  const state = sourceTextPositions.get(sourceTextKey(position)) ??
    props.tab.state.readerSourceTextState as SourceTextViewState | undefined
  if (state?.fileId === position.fileId && state.page === position.page)
    await sourceTextView.value?.setViewState(state)
}
interface TextSource {
  url: string
  text: string
  pageStarts: number[]
}
let textSource: TextSource | undefined
let textSourceRequest: { url: string; controller: AbortController; result: Promise<TextSource> } | undefined
function releaseSourceText() {
  textSourceRequest?.controller.abort()
  textSourceRequest = undefined
  textSource = undefined
  sourceTextPages.value = 0
}
function readTextSource(url: string) {
  if (textSourceRequest?.url === url) return textSourceRequest.result
  releaseSourceText()
  const controller = new AbortController()
  const result = (async () => {
    try {
      const response = await fetch(url, { signal: controller.signal })
      if (!response.ok) throw new Error('原件暂不可读取。')
      const text = await response.text()
      const pageStarts = [0]
      for (let offset = text.indexOf('\f'); offset !== -1; offset = text.indexOf('\f', offset + 1)) {
        pageStarts.push(offset + 1)
      }
      const file = { url, text, pageStarts }
      if (textSourceRequest?.controller === controller) textSource = file
      return file
    } finally {
      if (textSourceRequest?.controller === controller) textSourceRequest = undefined
    }
  })()
  textSourceRequest = { url, controller, result }
  return result
}
function rememberSourceText() {
  if (!renderedSourceText || !sourceTextView.value) return
  const { selection: _selection, ...state } = sourceTextView.value.getViewState()
  const saved = { ...state, ...renderedSourceText }
  const key = sourceTextKey(saved)
  sourceTextPositions.delete(key)
  sourceTextPositions.set(key, saved)
  if (sourceTextPositions.size > 12)
    sourceTextPositions.delete(sourceTextPositions.keys().next().value!)
  props.tab.state.readerSourceTextState = saved
}
function rememberSource(fileId = displayedSource.value?.file_id ?? null, page = displayedSourcePage.value) {
  rememberSourceText()
  if (fileId === null) return
  if (pdfView.value)
    props.tab.state.readerPdfState = { ...pdfView.value.getViewState(), fileId }
  if (imageView.value)
    props.tab.state.readerImageState = {
      ...imageView.value.getViewState(),
      fileId,
    }
  sourcePositions.set(fileId, {
    page,
    pdf:
      (props.tab.state.readerPdfState as any)?.fileId === fileId
        ? props.tab.state.readerPdfState
        : undefined,
    image:
      (props.tab.state.readerImageState as any)?.fileId === fileId
        ? props.tab.state.readerImageState
        : undefined,
  })
}
async function restorePdfState() {
  const fileId = displayedSource.value?.file_id
  const state = (sourcePositions.get(fileId!)?.pdf ||
    props.tab.state.readerPdfState) as
    | (Record<string, unknown> & { fileId?: number })
    | undefined
  if (state?.fileId === fileId)
    await pdfView.value?.setViewState({ ...state, page: displayedSourcePage.value })
}
watch(imageView, async (view) => {
  if (!view) return
  const fileId = displayedSource.value?.file_id
  await nextTick()
  const state = (sourcePositions.get(fileId!)?.image ||
    props.tab.state.readerImageState) as
    | { fileId?: number; scale: number; x: number; y: number }
    | undefined
  if (
    imageView.value === view &&
    fileId === displayedSource.value?.file_id &&
    state && state.fileId === fileId
  )
    await view.setViewState(state)
})
async function switchMode(next: 'text' | 'edit' | 'source') {
  try {
    await flushDraft()
    remember()
    if (mode.value === 'source' && next !== 'source' && sourceId.value) {
      const result = await readerCall('resolve', {
        generation: library.value.generation,
        doc_id: Number(props.tab.state.docId),
        file_id: sourceId.value,
        source_page_no: sourcePage.value,
      })
      if (result.resolved && result.pageNo !== pageNo.value)
        await navigate({ page: result.pageNo })
      else if (!result.resolved && autoScan.value?.fileId === sourceId.value && sourcePage.value <= autoScan.value.pageCount)
        await navigate({ page: sourcePage.value })
      else if (!result.resolved)
        feedback.value = '此原件页尚未建立唯一正文映射，已保留原正文位置。'
    }
    mode.value = next
    if (next === 'edit') vectorHits.value = []
    manualMapping.value = false
    if (next === 'edit') proofPreferredFile.value = sourceId.value
    props.tab.state.readerMode = next
    if (next === 'source' && !sourceId.value) {
      sourceId.value = proofMapping.value?.fileId ?? sources.value[0]?.file_id ?? null
      restoreManualSourcePage()
    }
    if (showingSource.value) await loadSources()
    if (next !== 'source') {
      await nextTick()
      if (props.tab.state.readerTextState)
        await editor.value?.setViewState({
          ...(props.tab.state.readerTextState as any),
          ...(next === 'edit' ? { mode: 'source' as const } : {}),
        })
    }
  } catch (exc) {
    error.value = message(exc)
  }
}
async function confirmMapping() {
  if (!matchesTarget.value || !source.value || mappingBusy.value) return
  const target = params()
  try {
    mappingBusy.value = true
    const result = await readerCall('source-map', {
      ...target,
      file_id: sourceId.value,
      source_page_no: sourcePage.value,
      confirmed: true,
    })
    if (loaded.value && loaded.value.meta.pageUuid === target.page_uuid && library.value.generation === target.generation) {
      loaded.value = { ...loaded.value, meta: { ...loaded.value.meta, sourceRefs: result.sourceRefs } }
      proofPreferredFile.value = sourceId.value
      manualMapping.value = false
      feedback.value = '已确认当前正文与此原件页的对应关系。'
    }
  } catch (exc) {
    error.value = message(exc)
  } finally {
    mappingBusy.value = false
  }
}
async function copyCitation() {
  if (!matchesTarget.value || loading.value || readFailure.value) return
  try {
    if (window.shiliao?.reader?.copyCitation) {
      await window.shiliao.reader.copyCitation(params())
    } else {
      const result = await readerCall('citation', params())
      await navigator.clipboard.writeText(result.text)
    }
    feedback.value = '引用与出处已复制。'
  } catch (exc) {
    error.value = message(exc)
  }
}
const contextSelection = shallowRef<ReaderSelection | null>(null)
const contextIds = shallowRef<string[]>([])
let contextMenuOpen = false
const contextSelectionTarget = ref('')
const selectionTarget = () => `${localKey()}:${baseVersion.value}`
function captureSelection(event: MouseEvent | KeyboardEvent) {
  if (event instanceof KeyboardEvent && event.key !== 'ContextMenu' && !(event.shiftKey && event.key === 'F10')) return
  contextSelectionTarget.value = selectionTarget()
  contextSelection.value = clone(editor.value?.getSelection() ?? selected.value)
  const ids = new Set<string>()
  let element = event.target instanceof Element ? event.target : null
  while (element && element !== sessionElement.value) {
    for (const id of element.getAttribute('data-reader-annotation')?.split(' ') || []) if (id) ids.add(id)
    element = element.parentElement
  }
  if (!ids.size && event instanceof KeyboardEvent && !contextSelection.value?.ranges.length) {
    const point = editor.value?.getCursorOffset()
    if (point !== undefined) {
      for (const mark of visibleAnnotations.value) if (mark.ranges.some(range => range.start <= point && range.end > point)) ids.add(mark.id)
    }
  }
  contextIds.value = [...ids]
}
const contextMarks = computed(() => {
  if (contextSelectionTarget.value !== selectionTarget()) return []
  const ranges = contextSelection.value?.ranges || []
  const valid = visibleAnnotations.value.filter(mark => mark.status === 'resolved' && mark.textVersion === baseVersion.value)
  const pointed = valid.filter(mark => contextIds.value.includes(mark.id))
  return pointed.length ? pointed : valid.filter(mark => mark.ranges.some(a => ranges.some(b => a.start < b.end && a.end > b.start)))
})
interface MarkRemoval { target: ReturnType<typeof params>; marks: ReaderAnnotation[]; version: string }
const markRemoval = shallowRef<MarkRemoval | null>(null), markRemoving = ref(false)
const markRemovalOpen = computed(() => markRemoval.value !== null)
async function removeContextMarks(kind: ReaderAnnotation['kind']) {
  if (!matchesTarget.value || contextSelectionTarget.value !== selectionTarget()) return
  const marks = contextMarks.value.filter(mark => mark.kind === kind)
  if (!marks.length) return
  const snapshot = { target: params(), marks: clone(marks), version: baseVersion.value }
  if (marks.some(mark => mark.note)) markRemoval.value = snapshot
  else await removeMarks(snapshot)
}
async function removeMarks(snapshot: MarkRemoval) {
  if (markRemoving.value || !matchesTarget.value) return
  if (snapshot.target.generation !== library.value.generation || snapshot.target.page_uuid !== loaded.value?.meta.pageUuid ||
      snapshot.version !== baseVersion.value) {
    error.value = '正文目标已改变，请重新选择要取消的标记。'
    return
  }
  markRemoving.value = true
  error.value = ''
  try {
    const ids = new Set(snapshot.marks.map(mark => mark.id))
    if (dirty.value) {
      const kept = annotations.value.filter(mark => !ids.has(mark.id))
      const deleted = snapshot.marks.filter(mark => !mark.draftOnly)
        .map(mark => ({ ...(baseAnnotations.value.find(item => item.id === mark.id) ?? mark), deleted: true }))
      annotations.value = [...kept, ...deleted]
      markDirty.value = true
      draftChanged()
      feedback.value = '取消标记已加入草稿，保存正文后生效。'
    } else {
      const result = await readerCall('annotations-remove', {
        ...snapshot.target, ids: [...ids], expected_version: snapshot.version,
      })
      if (result.conflict) throw new Error('正式正文已改变，请重新核对后取消标记。')
      if (snapshot.target.generation !== library.value.generation || snapshot.target.page_uuid !== loaded.value?.meta.pageUuid) return
      annotations.value = annotations.value.filter(mark => !ids.has(mark.id))
      baseAnnotations.value = baseAnnotations.value.filter(mark => !ids.has(mark.id))
      feedback.value = '已取消所选位置的标记。'
    }
    markRemoval.value = null
  } catch (reason) {
    error.value = message(reason)
  } finally {
    markRemoving.value = false
  }
}
function updateContextMenu(open: boolean) {
  contextMenuOpen = open
  suppressNativeViews(open, overlayReason + '-context')
}
function selectionChanged(selection: ReaderSelection) {
  selected.value = selection
  // The Worker can complete a preview selection after the context menu opens.
  // Once captured, keep that selection even when menu focus clears the DOM range.
  if (contextMenuOpen && matchesTarget.value && !loading.value && contextSelectionTarget.value === selectionTarget() &&
      !contextSelection.value?.ranges.length && selection.ranges.length)
    contextSelection.value = clone(selection)
}
function addContextMark(kind: 'highlight' | 'underline') {
  if (contextSelection.value?.ranges.length) void addMark(kind, contextSelection.value)
}
const noteSelection = shallowRef<ReaderSelection | null>(null)
function focusNote(selection: ReaderSelection) {
  if (!selection.ranges.length) return
  note.value = ''
  noteError.value = ''
  noteSelection.value = clone(selection)
  noteOpen.value = true
}
async function saveNote() {
  if (!noteSelection.value || !note.value.trim() || noteSaving.value) return
  noteSaving.value = true
  noteError.value = ''
  try {
    if (await addMark('note', noteSelection.value)) {
      noteOpen.value = false
      noteSelection.value = null
      note.value = ''
    }
  } finally {
    noteSaving.value = false
  }
}
function moveOriginal(delta: -1 | 1) {
  if (displayedSource.value?.format === '.pdf') return pdfView.value?.stepPage(delta) ?? false
  if (!['.txt', '.md'].includes(displayedSource.value?.format ?? '') || !sourceTextPages.value) return false
  const page = sourcePage.value + delta
  if (page < 1 || page > sourceTextPages.value) return false
  sourcePage.value = page
  return true
}
function readerKeys(event: KeyboardEvent) {
  if (event.defaultPrevented || event.isComposing || !loaded.value || !library.ready || noteOpen.value || markRemoval.value) return
  const target = event.target instanceof Element ? event.target : null
  if (!target || target.closest('[role="dialog"],[role="menu"],.reader-navigation-pane')) return
  const inText = Boolean(target.closest('.reader-text-context'))
  if (inText && event.ctrlKey && event.shiftKey && !event.altKey && !event.metaKey) {
    if (!matchesTarget.value || loading.value) return
    const key = event.key.toLowerCase()
    if (!['h', 'u', 'm'].includes(key) || event.repeat) return
    const selection = editor.value?.getSelection() ?? selected.value
    if (!selection.ranges.length) return
    event.preventDefault()
    event.stopPropagation()
    if (key === 'm') focusNote(selection)
    else void addMark(key === 'h' ? 'highlight' : 'underline', selection)
    return
  }
  if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return
  if (event.ctrlKey || event.shiftKey || event.metaKey) return
  if (target.closest('input,textarea,select,[role="slider"],[role="separator"],[role="combobox"]')) return
  const editingText = inText && mode.value === 'edit'
    && Boolean(target.closest('[contenteditable]:not([contenteditable="false"])'))
  if ((editingText && !event.altKey) || (event.altKey && mode.value !== 'edit')) return
  const delta = event.key === 'ArrowLeft' ? -1 : 1
  if (mode.value === 'source' && (!matchesTarget.value || loading.value || !moveOriginal(delta))) return
  event.preventDefault()
  event.stopPropagation()
  if (mode.value !== 'source') {
    const previousPage = pageNo.value
    const nextPage = previousPage + delta
    if (nextPage < 1 || nextPage > totalPages.value) return
    if (editingText) restoreEditorFocus = true
    if (target.closest('.reader-main-content')) {
      sessionElement.value?.focus({ preventScroll: true })
    }
    void navigate({ page: nextPage }).then(accepted => {
      if (!accepted) restoreKeyboardFocus()
    })
  }
}
function reload() {
  sourcesKey = ''
  releaseSourceText()
  return load()
}
const stopWatch = watch(
  () => [
    props.tab.state.docId,
    props.tab.state.page,
    library.value.generation,
    library.value.mode,
    props.tab.state.searchContext,
  ],
  () => void load(),
  { immediate: true },
)
watch(
  () => props.visible,
  (visible) => {
    if (visible) void load()
    else {
      remember()
      sourceListTicket += 1
      sourcesPending = false
      releasePage()
      releasePage = () => {}
      hitAbort?.abort()
      void flushDraft().catch(() => {})
    }
  },
)
watch(sourceId, value => {
  if (!linkedSource.value) restoreManualSourcePage()
  props.tab.state.sourceFileId = value
})
watch(sourcePage, () => {
  if (
    source.value &&
    ['.png', '.jpg', '.jpeg'].includes(source.value.format) &&
    sourcePage.value !== 1
  ) {
    sourcePage.value = 1
    return
  }
  props.tab.state.sourcePageNo = sourcePage.value
})
watch([() => displayedSource.value?.file_id, () => displayedSource.value?.url], ([fileId], previous) => {
  if (typeof previous[0] === 'number') rememberSource(previous[0])
  if (linkedSource.value && fileId !== undefined) proofPreferredFile.value = fileId
  if (sourcesReady.value) sourceError.value = ''
})
watch(
  [() => displayedSource.value?.file_id, () => displayedSource.value?.url, displayedSourcePage, showingSource, sourcesReady, () => props.visible],
  () => void loadSourceText(),
)
watch(
  [previousOpen, conflictOpen, discardOpen, noteOpen, markRemovalOpen],
  (values) => suppressNativeViews(values.some(Boolean), overlayReason),
  { flush: 'sync' },
)
const unsubscribe =
  window.shiliao?.reader?.onChanged((change) => {
    if (
      change.generation !== loaded.value?.meta.generation ||
      change.docId !== Number(props.tab.state.docId) ||
      saving.value
    )
      return
    if (change.kind === 'commit' || change.kind === 'restore') {
      void invalidateReaderPages(change.generation, change.docId)
      if (!dirty.value) void load()
      else
        feedback.value = '正式正文可能已更新；保存时将检查版本，当前草稿保留。'
    } else if (change.kind.startsWith('annotations') && !dirty.value)
      void auxiliary(ticket)
    else if (change.kind === 'labels-set' || change.kind === 'labels-apply') {
      refreshPageLabels()
      if (!navigation.value?.isBusy()) void navigation.value?.refresh()
    }
  }) || (() => {})
// During a page turn the old page can still be mounted under the new ticket.
// Coalesce changes until the destination is available, then recheck that page.
let pendingExternalGeneration: string | undefined
function externalChange(event: Event) {
  const generation = (event as CustomEvent).detail?.generation
  if (!generation || generation !== library.value.generation || !props.visible || saving.value) return
  if (loading.value) {
    pendingExternalGeneration = generation
    return
  }
  void refreshExternalPage(generation)
}
watch(loading, busy => {
  if (busy || !pendingExternalGeneration) return
  const generation = pendingExternalGeneration
  pendingExternalGeneration = undefined
  void refreshExternalPage(generation, true)
})
async function refreshExternalPage(generation: string, afterLoad = false) {
  if (!props.visible || saving.value || loading.value || readFailure.value || !matchesTarget.value ||
      !loaded.value || generation !== loaded.value.meta.generation) return
  const current = ticket,
    before = loaded.value.meta
  const stillCurrent = () => current === ticket && !disposed && props.visible && !saving.value &&
    !loading.value && matchesTarget.value && loaded.value?.meta === before
  if (afterLoad) {
    // The in-flight read may have populated the cache after the poll invalidated it.
    await invalidateReaderPages(generation, before.doc.id, before.page)
    if (!stillCurrent()) return
  }
  const lease = acquireReaderPage({
    generation: before.generation,
    docId: before.doc.id,
    page: before.page,
    documentUuid: before.documentUuid,
  })
  try {
    const fresh = await lease.promise
    if (!stillCurrent()) return
    if (
      fresh.meta.pageUuid !== before.pageUuid ||
      fresh.meta.documentUuid !== before.documentUuid ||
      fresh.meta.libraryUuid !== before.libraryUuid
    )
      throw new Error('阅览目标已改变，请重新打开。')
    if (fresh.meta.textVersion !== before.textVersion) {
      if (dirty.value)
        feedback.value = '正式正文已改变，当前草稿保留；提交前请核对最新版本。'
      else await load()
      return
    }
    const changedSources =
      JSON.stringify(fresh.meta.sourceRefs) !==
      JSON.stringify(before.sourceRefs)
    const changedNavigation =
      fresh.meta.doc.readerRevision !== before.doc.readerRevision ||
      fresh.meta.label !== before.label
    loaded.value = { text: fresh.text, meta: clone(fresh.meta) }
    props.tab.title =
      props.tab.kind === 'source'
        ? `原件 · ${fresh.meta.doc.title}`
        : fresh.meta.doc.title
    if (changedNavigation) {
      void auxiliary(current)
      void navigation.value?.refresh()
    }
    if (changedSources && showingSource.value) {
      // Keep the existing file grant during normal page turns. A changed
      // source list must be reauthorized before we show the new mapping.
      sourcesKey = ''
      void loadSources()
    }
  } catch (exc) {
    if (stillCurrent()) error.value = message(exc)
  } finally {
    lease.release()
  }
}
window.addEventListener('reader-external-change', externalChange)
function snapshotForCopy(event: Event) {
  if ((event as CustomEvent).detail?.tabId === props.tab.id) remember()
}
window.addEventListener('reader-copy-view', snapshotForCopy)
onBeforeUnmount(() => {
  disposed = true
  sizeObserver?.disconnect()
  ticket += 1
  releasePage()
  hitAbort?.abort()
  sourceTicket += 1
  releaseSourceText()
  stopWatch()
  unsubscribe()
  unregisterFlush()
  window.removeEventListener('reader-external-change', externalChange)
  window.removeEventListener('reader-copy-view', snapshotForCopy)
  window.clearTimeout(draftTimer)
  window.clearTimeout(maxDraftTimer)
  clearTimeout(labelRefreshTimer)
  suppressNativeViews(false, overlayReason)
  suppressNativeViews(false, overlayReason + '-context')
  suppressNativeViews(false, overlayReason + '-source-picker')
})
</script>

<template>
  <section
    ref="sessionElement"
    class="reader-modern reader-session"
    tabindex="0"
    @keydown.capture="readerKeys"
    :aria-label="`${tab.title} · 阅览`"
    :aria-busy="loading"
  >
    <header v-show="!listOnly" class="reader-toolbar import-modern">
      <div class="reader-page-controls" role="group" aria-label="文献翻页">
        <label class="reader-page-input">
          扫描页
          <Input
            v-model="scanInput"
            class="reader-page-field"
            type="number"
            min="1"
            :max="totalPages"
            :disabled="!loaded"
            aria-label="扫描页序号"
            @change="changeScanPage"
          />
          <span v-if="loaded">/ {{ totalPages }}</span>
        </label>
        <span class="reader-page-label" aria-label="扫描页对应的原书页码" role="status">
          {{ iconNavigation && inputLabel === '原书页码未标注' ? '未标页码' : inputLabel }}
        </span>
        <span
          v-if="currentItemTime"
          class="reader-secondary"
          data-testid="reader-item-time"
          :title="itemTimeTooltip"
        >条目时间：{{ currentItemTime.rawText }}</span>
        <div class="reader-page-buttons">
          <TooltipProvider>
            <Tooltip>
              <TooltipTrigger as-child>
                <Button variant="outline" size="sm" class="reader-page-action" :disabled="!loaded || pageNo <= 1"
                  aria-label="上一页" aria-keyshortcuts="ArrowLeft Alt+ArrowLeft" @click="navigate({ page: pageNo - 1 })">
                  <ChevronLeft class="reader-page-arrow size-4" aria-hidden="true" /><span>上一页</span>
                </Button>
              </TooltipTrigger>
              <TooltipContent>上一页（←，编辑正文时按 Alt＋←）</TooltipContent>
            </Tooltip>
            <Tooltip>
              <TooltipTrigger as-child>
                <Button variant="outline" size="sm" class="reader-page-action" :disabled="!loaded || pageNo >= totalPages"
                  aria-label="下一页" aria-keyshortcuts="ArrowRight Alt+ArrowRight" @click="navigate({ page: pageNo + 1 })">
                  <ChevronRight class="reader-page-arrow size-4" aria-hidden="true" /><span>下一页</span>
                </Button>
              </TooltipTrigger>
              <TooltipContent>下一页（→，编辑正文时按 Alt＋→）</TooltipContent>
            </Tooltip>
          </TooltipProvider>
        </div>
      </div>
      <div v-if="loaded && mode !== 'source'" class="reader-document-tools" role="group" aria-label="正文操作">
        <span v-if="mode === 'text' && !compactTools" class="reader-secondary">只读</span>
        <TooltipProvider>
          <Tooltip>
            <TooltipTrigger as-child>
              <Button
                variant="ghost"
                :size="compactTools ? 'icon-sm' : 'sm'"
                aria-label="上一版本"
                :disabled="!matchesTarget || readFailure || !previousAvailable || dirty || saving"
                @click="showPrevious"
              >
                <RotateCcw class="size-4" aria-hidden="true" /><span v-if="!compactTools">上一版本</span>
              </Button>
            </TooltipTrigger>
            <TooltipContent>上一版本</TooltipContent>
          </Tooltip>
          <Tooltip>
            <TooltipTrigger as-child>
              <Button
                variant="ghost"
                :size="compactTools ? 'icon-sm' : 'sm'"
                aria-label="保留原行"
                :aria-pressed="editor?.preserveLines ?? false"
                :disabled="!matchesTarget || readFailure"
                @click="editor?.togglePreserveLines()"
              >
                <WrapText class="size-4" aria-hidden="true" /><span v-if="!compactTools">保留原行</span>
              </Button>
            </TooltipTrigger>
            <TooltipContent>保留原行</TooltipContent>
          </Tooltip>
        </TooltipProvider>
      </div>
      <div class="reader-mode-row">
        <div class="reader-mode-controls reader-aux-controls" role="group" aria-label="阅读辅助">
          <TooltipProvider>
            <Tooltip>
              <TooltipTrigger as-child>
                <Button
                  ref="navigationToggle" variant="ghost" :size="iconNavigation ? 'icon-sm' : 'sm'"
                  aria-label="目录与标记" :aria-expanded="navigationOpen" @click="toggleNavigation"
                >
                  <ListTree class="size-4" aria-hidden="true" /><span v-if="!iconNavigation">目录与标记</span>
                </Button>
              </TooltipTrigger>
              <TooltipContent>目录与标记</TooltipContent>
            </Tooltip>
          </TooltipProvider>
          <TooltipProvider v-if="shortReader && hitNavigationAvailable">
            <Tooltip>
              <TooltipTrigger as-child>
                <Button
                  ref="hitNavigationToggle" variant="ghost" size="icon-sm"
                  :aria-label="listOnly ? '返回阅读' : '查看命中列表'" :aria-pressed="listOnly"
                  @click="listOnly ? returnFromHits() : showHitNavigation()"
                ><Search class="size-4" aria-hidden="true" /></Button>
              </TooltipTrigger>
              <TooltipContent>{{ listOnly ? '返回阅读' : '查看命中列表' }}</TooltipContent>
            </Tooltip>
          </TooltipProvider>
          <Button v-else-if="hitNavigationHidden && mode !== 'source'" ref="hitNavigationToggle" variant="ghost" size="sm" @click="showHitNavigation">显示检索导航</Button>
        </div>
        <div class="reader-mode-controls reader-mode-switch" role="group" aria-label="阅读模式">
          <Button variant="ghost" :aria-pressed="mode === 'text'" size="sm" @click="switchMode('text')">
            <BookOpenText class="size-4" aria-hidden="true" />正文
          </Button>
          <Button variant="ghost" :aria-pressed="mode === 'source'" size="sm" @click="switchMode('source')">
            <FileImage class="size-4" aria-hidden="true" />原件
          </Button>
          <Button variant="ghost" :aria-pressed="mode === 'edit'" size="sm" @click="switchMode('edit')">
            <PencilLine class="size-4" aria-hidden="true" />校对
          </Button>
        </div>
      </div>
      <div v-if="loaded && matchesTarget && !readFailure && mode !== 'source' && (mode === 'edit' || dirty)"
        class="reader-proof-actions" role="group" aria-label="校对操作">
        <Button v-if="mode === 'edit'" size="sm" :disabled="!dirty || saving || !matchesTarget || loading" :aria-busy="saving" @click="saveFormal">
          <Save class="size-4" aria-hidden="true" />{{ saving ? '正在保存…' : '保存正文' }}
        </Button>
        <Button v-if="dirty" variant="outline" size="sm" :disabled="saving" @click="discardOpen = true">放弃本页草稿</Button>
        <Button v-if="mode === 'edit'" variant="ghost" size="sm" :aria-pressed="proofVisible" @click="toggleProofSource">
          {{ proofVisible ? '收起原件对照' : '显示原件对照' }}
        </Button>
        <span v-if="draftStatus" class="reader-secondary">{{ draftStatus }}</span>
      </div>
    </header>
    <Alert
      v-if="error || (mode === 'source' && sourceError)"
      variant="destructive"
      role="alert"
      ><AlertDescription
        >{{ mode === 'source' && sourceError ? sourceError : error }}
        <Button variant="outline" size="sm" @click="reload"
          >重新载入</Button
        ></AlertDescription
      ></Alert
    >
    <p v-if="loading" class="reader-status" role="status">
      正在读取扫描页 {{ pageNo }}…
    </p>
    <p v-if="feedback" class="reader-status" role="status">{{ feedback }}</p>
    <div v-if="recoveries.length" class="reader-recovery import-modern" role="status">
      <span>此页有 {{ recoveries.length }} 份未提交草稿：</span
      ><Button
        v-for="item in recoveries"
        :key="item.draftId"
        variant="outline"
        size="sm"
        @click="recoverDraft(item)"
        >恢复 {{ item.updatedAt }}</Button
      >
    </div>
    <div
      class="reader-workspace-body"
      :class="{
        'reader-target-loading': loading || readFailure || !matchesTarget,
      }"
      :aria-hidden="loading || readFailure || !matchesTarget"
    >
      <ResizablePanelGroup direction="horizontal" class="reader-aux-split" style="overflow: clip">
        <ResizablePanel
          v-show="navigationOpen"
          style="overflow: clip"
          :class="['reader-navigation-pane', { 'reader-drawer': narrowNavigation }]"
          :default-size="Number(tab.state.readerNavigationWidth) || 288"
          :min-size="224"
          :max-size="Math.min(480, Math.max(224, sessionWidth - 320))"
          size-unit="px"
          @resize="storeNavigationSize"
        >
          <div
            ref="navigationDrawer"
            class="reader-navigation-container"
            :role="narrowNavigation ? 'region' : undefined"
            :aria-label="narrowNavigation ? '目录与标记抽屉' : undefined"
            @keydown.esc.stop="narrowNavigation && closeDrawer()"
          >
            <div v-if="narrowNavigation" class="reader-drawer-toolbar import-modern">
              <Button variant="ghost" size="sm" @click="closeDrawer">返回阅读</Button>
            </div>
            <ReaderNavigation
              v-if="loaded"
              ref="navigation"
              :visible="visible && navigationOpen && matchesTarget"
              :generation="loaded.meta.generation"
              :doc-id="loaded.meta.doc.id"
              :document-uuid="loaded.meta.documentUuid"
              :library-uuid="loaded.meta.libraryUuid"
              :page-id="loaded.meta.pageId"
              :page-no="loaded.meta.page"
              :total-pages="totalPages"
              :annotations="visibleAnnotations"
              :text="text"
              :format="loaded.meta.textFormat"
              :draft-active="dirty"
              @navigate="navigateFromSidebar"
              @changed="navigationChanged"
              @dirty-change="metadataChanged"
              @section-change="feedback = ''"
              @annotation-focus="editor?.jumpTo($event.ranges)"
            />
          </div>
        </ResizablePanel>
        <ResizableHandle v-show="navigationOpen && !narrowNavigation" aria-label="调整目录与标记宽度" />
        <ResizablePanel class="reader-reading-pane" style="overflow: clip">
          <div ref="hitLayoutElement" class="reader-hit-layout" :data-side="hitDockSide" :inert="narrowNavigation && navigationOpen">
            <!-- The horizontal splitter owns saved widths. Stack the same mounted panes when the list moves above the text. -->
            <ResizablePanelGroup direction="horizontal" class="reader-hit-split"
              :style="{ overflow: 'clip', flexDirection: hitDockSide ? 'row' : 'column' }">
            <ResizablePanel v-show="showHitPane" ref="hitPanel" class="reader-hit-pane"
              :style="hitDockSide ? { overflow: 'clip' } : { overflow: 'clip', flex: listOnly ? '1 1 0%' : '0 0 auto' }"
              :default-size="hitWidth" :min-size="224" :max-size="Math.min(640, Math.max(224, hitLayoutWidth - 320))" size-unit="px" @resize="storeHitWidth">
            <DockedHitNavigator
              v-if="loaded && mode !== 'source'"
              :tab="tab"
              :page="loaded.meta.page"
              :generation="loaded.meta.generation"
              :doc-id="loaded.meta.doc.id"
              :document-uuid="loaded.meta.documentUuid"
              :library-uuid="loaded.meta.libraryUuid"
              :revision="loaded.meta.doc.readerRevision"
              :statistics="currentHitStatistics"
              :side-available="hitLayoutWidth >= 800"
              :busy="loading || readFailure || !matchesTarget"
              :dirty="dirty"
              :visible="visible && !!showHitPane"
              :list-only="!!listOnly"
              @return="returnFromHits"
              @hide="focusHitNavigationToggle"
              @section="navigateSection"
            />
            </ResizablePanel>
            <ResizableHandle v-show="hitDockSide" aria-label="调整命中栏宽度" />
            <ResizablePanel v-show="!listOnly" class="reader-hit-body"
              :style="hitDockSide ? { overflow: 'clip' } : { overflow: 'clip', flex: '1 1 0%' }" :min-size="320" size-unit="px">
            <div ref="readingElement" class="reader-main-content">
            <ResizablePanelGroup :direction="proofDirection" class="reader-proof-split" style="overflow: clip">
              <ResizablePanel
                v-show="showingSource"
                ref="proofPanel"
                class="reader-source-pane" style="overflow: clip"
                :default-size="proofSize"
                :min-size="20"
                @resize="storeProofSize"
              >
                <template v-if="loaded && showingSource">
                  <Collapsible
                    v-if="linkedSource && proofMapping"
                    :key="`${displayedSource?.file_id}:${displayedSource?.url}`"
                    v-slot="{ open }"
                    class="reader-source-details import-modern"
                  >
                    <CollapsibleTrigger as-child>
                      <Button type="button" variant="ghost" size="sm" class="w-full justify-start gap-2 rounded-none px-4">
                        <ChevronDown class="size-4" :class="{ 'rotate-180': open }" aria-hidden="true" />
                        原件信息
                        <span class="reader-secondary ml-auto" aria-hidden="true">只读</span>
                      </Button>
                    </CollapsibleTrigger>
                    <CollapsibleContent class="reader-source-details-content" role="region" aria-label="原件页与文件名">
                      原件页 {{ proofMapping.sourcePageNo }} · {{ displayedSource?.name }}
                    </CollapsibleContent>
                  </Collapsible>
                  <div v-else class="reader-source-toolbar import-modern">
                    <template v-if="linkedSource">
                      <span>{{ markdownBody ? '未找到可自动对应的扫描原件页' : '待确认对应页' }}</span>
                      <Button v-if="!markdownBody" variant="ghost" size="sm" :disabled="!sourcesReady || !sources.length" @click="startMapping">
                        手动选择对应页
                      </Button>
                    </template>
                    <template v-else>
                      <label>原件
                        <Select
                          :disabled="!sourcesReady || mappingBusy"
                          @update:open="suppressNativeViews($event, overlayReason + '-source-picker')"
                          :model-value="sourceId === null ? undefined : String(sourceId)"
                          @update:model-value="sourceId = Number($event)"
                        >
                          <SelectTrigger class="reader-source-picker" aria-label="选择原件"><SelectValue placeholder="请选择原件" /></SelectTrigger>
                          <SelectContent class="import-modern" :collision-padding="16">
                            <SelectItem v-for="item in sources" :key="item.file_id" :value="String(item.file_id)">{{ item.name }}</SelectItem>
                          </SelectContent>
                        </Select>
                      </label>
                      <span v-if="matchingSource">对应原件页 {{ matchingSource.sourcePageNo }}</span>
                      <span v-else>当前正文尚无此原件的页映射</span>
                      <label v-if="displayedSource?.format !== '.pdf'">原件页
                        <Input v-model.number="sourcePage" class="reader-page-field" type="number" min="1" aria-label="原件物理页" :disabled="mappingBusy" />
                      </label>
                      <Button v-if="!markdownBody && !autoScan && !matchingSource" variant="outline" size="sm" :disabled="!source || mappingBusy" @click="confirmMapping">确认此页对应当前正文</Button>
                      <Button v-if="manualMapping" variant="ghost" size="sm" @click="manualMapping = false">取消选页</Button>
                    </template>
                  </div>
                  <p v-if="!sourcesReady" class="reader-status" role="status">
                    {{ sourceError || '正在读取当前页的原件候选…' }}
                    <Button v-if="sourceError" variant="outline" size="sm" @click="loadSources">重试原件</Button>
                  </p>
                  <ReaderPdf
                    v-else-if="displayedSource?.format === '.pdf' && visible"
                    :key="displayedSource.file_id"
                    ref="pdfView"
                    :url="displayedSource.url"
                    :page="displayedSourcePage"
                    :resizing="proofDragging"
                    :linked="linkedSource"
                    @loaded="restorePdfState"
                    @page-change="sourcePage = $event"
                    @error="sourceError = $event"
                  />
                  <ReaderImage
                    v-else-if="displayedSource && ['.png', '.jpg', '.jpeg'].includes(displayedSource.format) && visible"
                    :key="displayedSource.file_id"
                    ref="imageView"
                    :url="displayedSource.url"
                    :alt="displayedSource.name"
                    @error="sourceError = $event"
                  />
                  <template v-else-if="visible && displayedSource && ['.txt', '.md'].includes(displayedSource.format)">
                    <p v-if="sourceBusy || sourceError" class="reader-status" role="status">{{ sourceError || '正在读取原件…' }}</p>
                    <ReaderText
                      v-else
                      :key="`${displayedSource.file_id}:${displayedSource.url}:${displayedSourcePage}`"
                      ref="sourceTextView"
                      :text="sourceText"
                      :version="displayedSource.url"
                      :format="displayedSource.format === '.md' ? 'markdown' : 'plain'"
                      :editable="false"
                      :hide-read-only="linkedSource && !!proofMapping"
                      :active="visible && matchesTarget"
                      :annotations="[]"
                      :font-size="fontSize"
                    />
                  </template>
                  <p v-else class="reader-status">
                    {{ displayedSource ? '此格式暂无内置预览，原件已保留。' : !sources.length ? '此文献暂无原件。' : linkedSource ? (markdownBody ? '原件数量或分页不匹配，暂不能逐页对照。' : '请选择并确认对应的原件页。') : '请选择一份原件。' }}
                  </p>
                </template>
              </ResizablePanel>
              <ResizableHandle v-show="mode === 'edit' && proofVisible" aria-label="调整校对对照比例" @dragging="proofDragging = $event" />
              <ResizablePanel v-show="mode !== 'source'" class="reader-text-pane" style="overflow: clip">
                <div v-if="showingSource && linkedSource && proofMapping && !markdownBody && proofDirection === 'horizontal'" class="reader-proof-heading">
                  <PencilLine class="size-4" aria-hidden="true" />校对正文
                </div>
                <ContextMenu @update:open="updateContextMenu">
                  <ContextMenuTrigger as-child>
                    <div class="reader-text-context" tabindex="0" role="group" aria-label="正文阅读区域" @contextmenu.capture="captureSelection" @keydown.capture="captureSelection">
                      <ReaderText
                        v-if="loaded"
                        ref="editor"
                        :text="text"
                        :version="baseVersion"
                        :format="loaded.meta.textFormat"
                        :editable="mode === 'edit'"
                        :active="visible && mode !== 'source' && matchesTarget"
                        hide-read-only
                        :annotations="visibleAnnotations"
                        :highlights="displayedHits"
                        :font-size="fontSize"
                        @change="textChanged"
                        @annotations-change="marksChanged"
                        @selection="selectionChanged"
                      />
                    </div>
                  </ContextMenuTrigger>
                  <ContextMenuContent class="reader-modern reader-context-menu import-modern">
                    <ContextMenuItem :disabled="!contextSelection?.ranges.length" @select="addContextMark('highlight')"><Highlighter class="size-4" aria-hidden="true" />高亮 <kbd>Ctrl+Shift+H</kbd></ContextMenuItem>
                    <ContextMenuItem :disabled="!contextSelection?.ranges.length" @select="addContextMark('underline')"><Underline class="size-4" aria-hidden="true" />划线 <kbd>Ctrl+Shift+U</kbd></ContextMenuItem>
                    <ContextMenuItem :disabled="!contextSelection?.ranges.length" @select="contextSelection && focusNote(contextSelection)"><MessageSquare class="size-4" aria-hidden="true" />备注 <kbd>Ctrl+Shift+M</kbd></ContextMenuItem>
                    <ContextMenuItem @select="copyCitation"><ClipboardCopy class="size-4" aria-hidden="true" />复制引用与出处</ContextMenuItem>
                    <ContextMenuSeparator v-if="contextMarks.length" />
                    <ContextMenuItem v-if="contextMarks.some(mark => mark.kind === 'highlight')" :disabled="markRemoving" @select="removeContextMarks('highlight')"><Highlighter class="size-4" aria-hidden="true" />取消高亮</ContextMenuItem>
                    <ContextMenuItem v-if="contextMarks.some(mark => mark.kind === 'underline')" :disabled="markRemoving" @select="removeContextMarks('underline')"><Underline class="size-4" aria-hidden="true" />取消划线</ContextMenuItem>
                    <ContextMenuItem v-if="contextMarks.some(mark => mark.kind === 'note')" :disabled="markRemoving" @select="removeContextMarks('note')"><Trash2 class="size-4" aria-hidden="true" />删除备注</ContextMenuItem>
                  </ContextMenuContent>
                </ContextMenu>
              </ResizablePanel>
            </ResizablePanelGroup>
            </div>
            </ResizablePanel>
            </ResizablePanelGroup>
          </div>
        </ResizablePanel>
      </ResizablePanelGroup>
    </div>
    <AlertDialog :open="markRemovalOpen" @update:open="!$event && !markRemoving && (markRemoval = null)">
      <AlertDialogContent class="reader-modern import-modern reader-navigation-alert">
        <AlertDialogHeader>
          <AlertDialogTitle>取消标记与备注</AlertDialogTitle>
          <AlertDialogDescription>将取消此位置 {{ markRemoval?.marks.length || 0 }} 条标记，并删除其中的备注。正文内容保留。</AlertDialogDescription>
        </AlertDialogHeader>
        <p v-if="error" role="alert">{{ error }}</p>
        <AlertDialogFooter>
          <AlertDialogCancel class="font-sans" :disabled="markRemoving">保留备注</AlertDialogCancel>
          <Button type="button" variant="destructive" :disabled="markRemoving" @click="markRemoval && removeMarks(markRemoval)">确认取消标记与备注</Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
    <Dialog :open="noteOpen" @update:open="noteOpen = noteSaving || $event">
      <DialogContent class="reader-modern import-modern reader-navigation-dialog" @close-auto-focus.prevent="editor?.focus()">
        <DialogHeader>
          <DialogTitle>添加备注</DialogTitle>
          <DialogDescription>备注将关联到所选文字。</DialogDescription>
        </DialogHeader>
        <form class="reader-note-form" @submit.prevent="saveNote">
          <label class="grid gap-2">所选文字备注
            <Input v-model="note" aria-label="所选文字备注" placeholder="输入备注" :disabled="noteSaving" />
          </label>
          <p v-if="noteError" role="alert" class="reader-status">{{ noteError }}</p>
          <DialogFooter>
            <Button type="button" variant="outline" :disabled="noteSaving" @click="noteOpen = false">取消</Button>
            <Button type="submit" :disabled="noteSaving || !note.trim()">添加备注</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
    <Dialog :open="previousOpen" @update:open="previousOpen = $event"
      ><DialogContent class="reader-modern reader-dialog"
        ><DialogHeader class="import-modern"
          ><DialogTitle>上一版本</DialogTitle
          ><DialogDescription
            >仅保留上一份正式正文。恢复后，当前正文成为上一版本；原件保持不变。</DialogDescription
          ></DialogHeader
        >
        <div class="reader-dialog-text">
          <ReaderText
            :text="previousText"
            :version="previousVersion"
            :format="loaded?.meta.textFormat || 'plain'"
            :editable="false"
            :annotations="[]"
          />
        </div>
        <DialogFooter class="import-modern"
          ><Button variant="outline" @click="previousOpen = false">取消</Button
          ><Button :disabled="saving" @click="restorePrevious"
            >恢复此版本</Button
          ></DialogFooter
        ></DialogContent
      ></Dialog
    >
    <Dialog :open="conflictOpen" @update:open="conflictOpen = $event"
      ><DialogContent class="reader-modern reader-dialog"
        ><DialogHeader class="import-modern"
          ><DialogTitle>正式正文已改变，草稿已保留</DialogTitle
          ><DialogDescription
            >请核对当前正式正文。采用当前版本作为基准后，仍需手动保存才会提交你的草稿。</DialogDescription
          ></DialogHeader
        >
        <div class="reader-dialog-text">
          <ReaderText
            :text="currentFormal"
            :version="currentFormalVersion"
            :format="loaded?.meta.textFormat || 'plain'"
            :editable="false"
            :annotations="[]"
          />
        </div>
        <DialogFooter class="import-modern"
          ><Button variant="outline" @click="conflictOpen = false"
            >继续保留草稿</Button
          ><Button @click="rebaseDraft"
            >已核对，采用此保存基准</Button
          ></DialogFooter
        ></DialogContent
      ></Dialog
    >
    <AlertDialog :open="discardOpen" @update:open="discardOpen = $event">
      <AlertDialogContent class="reader-modern import-modern reader-navigation-alert">
        <AlertDialogHeader>
          <AlertDialogTitle>放弃本页草稿？</AlertDialogTitle>
          <AlertDialogDescription>将恢复当前正式正文，并移除此标签当前页的未提交修改和草稿标记。</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel class="font-sans">继续编辑</AlertDialogCancel>
          <Button variant="destructive" @click="discardDraft">放弃草稿</Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  </section>
</template>
