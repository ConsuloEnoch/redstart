<script setup lang="ts">
import {
  computed,
  onBeforeUnmount,
  reactive,
  ref,
  shallowRef,
  useId,
  watch,
  watchEffect,
} from 'vue'
import { ArrowDown, ArrowUp, CheckCircle2, ChevronDown, ChevronRight, Download, FolderInput, GripVertical, PencilLine, Plus, RefreshCw, Trash2 } from '@lucide/vue'
import { TreeItem, TreeRoot, type TreeItemToggleEvent } from 'reka-ui'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { Checkbox } from '@/components/ui/checkbox'
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
  ContextMenuTrigger,
} from '@/components/ui/context-menu'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import type { SourceResource } from '../../../electron/contracts'
import type {
  ReaderAnnotation,
  TextRange,
} from '../../../electron/reader-contracts'
import { readerMarkdownBackgroundThreshold, readerMarkdownHeadings, type ReaderMarkdownHeading } from '../../domain/readerMarkdown'
import { startReaderMarkdownWork } from '../../domain/readerMarkdownBackground'
import { suppressNativeViews } from '../../nativeViews'
import { readerCall, readerError } from '../../readerData'

const props = withDefaults(
  defineProps<{
    generation: string
    docId: number
    pageId: number
    pageNo: number
    totalPages: number
    documentUuid?: string
    libraryUuid?: string
    annotations: ReaderAnnotation[]
    text: string
    format: 'plain' | 'markdown'
    draftActive?: boolean
    visible?: boolean
  }>(),
  { draftActive: false, visible: true },
)
const emit = defineEmits<{
  navigate: [location: { page: number; ranges?: TextRange[] }]
  changed: [kind: string]
  'annotation-focus': [annotation: ReaderAnnotation]
  'dirty-change': [dirty: boolean]
  'section-change': [section: string]
}>()
interface OutlineRow {
  id: number
  kind: 'outline' | 'bookmark'
  parentId: number | null
  order: number
  title: string
  level: number
  pageId: number | null
  pageNo: number
  pageLabel: string | null
}
interface LabelRow {
  scanPageNo: number
  label: string
}
interface OutlineNode extends OutlineRow {
  children?: OutlineNode[]
}
interface MoveSnapshot {
  row: OutlineRow
  sourceIds: number[]
}
interface LabelPreviewRow {
    scanPageNo: number
    oldLabel: string | null
    newLabel: string | null
    skipped: boolean
    action: 'add' | 'replace' | 'unchanged' | 'conflict' | 'skipped'
}
interface LabelPreview {
  token: string
  rows: LabelPreviewRow[]
  samples: LabelPreviewRow[]
  total: number
  updates: number
  added: number
  replaced: number
  unchanged: number
  conflicts: number
  offset: number
  nextOffset: number
}
interface PageResult<T> {
  rows: T[]
  total: number
  offset: number
  nextOffset: number
}
const tab = ref('outline'),
  loading = ref(false),
  busy = ref(false),
  error = ref(''),
  message = ref('')
const outline = ref<OutlineRow[]>([]),
  labels = ref<LabelRow[]>([])
const backgroundHeadings = ref<ReaderMarkdownHeading[]>([])
const headingStatus = ref('')
const showHeadings = computed(() => props.visible && tab.value === 'outline' && props.format === 'markdown')
const headings = computed(() => {
  if (!showHeadings.value) return []
  return props.text.length < readerMarkdownBackgroundThreshold
    ? readerMarkdownHeadings(props.text) : backgroundHeadings.value
})
watch([showHeadings, () => props.text], async ([shown, source], _, cleanup) => {
  backgroundHeadings.value = []
  headingStatus.value = ''
  if (!shown || source.length < readerMarkdownBackgroundThreshold) return
  let active = true
  let work: ReturnType<typeof startReaderMarkdownWork> | undefined
  cleanup(() => { active = false; work?.stop() })
  headingStatus.value = '正在提取 Markdown 标题…'
  try {
    work = startReaderMarkdownWork(source)
    const result = await work.run('headings', null)
    if (active) {
      backgroundHeadings.value = result
      headingStatus.value = ''
    }
  } catch (error) {
    if (active) headingStatus.value = error instanceof Error ? error.message : String(error)
  } finally { work?.stop() }
}, { immediate: true })
const bookmarkEntries = computed(() => outline.value.filter((row) => row.kind === 'bookmark')
  .sort((a, b) => a.pageNo - b.pageNo || a.id - b.id))
const chapters = computed(() => outline.value.filter((row) => row.kind === 'outline')
  .sort((a, b) => a.order - b.order || a.id - b.id))
const chapterTree = computed(() => {
  const nodes = new Map<number, OutlineNode>(chapters.value.map((row) => [row.id, { ...row }]))
  const roots: OutlineNode[] = []
  for (const node of nodes.values()) {
    const parent = node.parentId === null ? undefined : nodes.get(node.parentId)
    if (parent) (parent.children ??= []).push(node)
    else roots.push(node)
  }
  return { nodes, roots }
})
const expandedChapters = ref<string[]>([])
const selectedChapter = ref<number | null>(null)
const treeKey = (row: OutlineNode) => String(row.id)
const currentChapter = computed(() => {
  const selected = selectedChapter.value === null ? undefined : chapterTree.value.nodes.get(selectedChapter.value)
  if (selected?.pageNo === props.pageNo) return selected
  let match: OutlineNode | undefined
  const visit = (items: OutlineNode[]) => {
    for (const item of items) {
      if (item.pageNo <= props.pageNo && (!match || item.pageNo > match.pageNo ||
        (item.pageNo === match.pageNo && item.level >= match.level))) match = item
      if (item.children) visit(item.children)
    }
  }
  visit(chapterTree.value.roots)
  return match
})
function ancestors(row: OutlineRow): OutlineNode[] {
  const nodes: OutlineNode[] = []
  const seen = new Set([row.id])
  let parent = row.parentId
  while (parent !== null && !seen.has(parent)) {
    const node = chapterTree.value.nodes.get(parent)
    if (!node) break
    seen.add(parent)
    nodes.push(node)
    parent = node.parentId
  }
  return nodes.reverse()
}
const activeBranch = computed(() => currentChapter.value
  ? ancestors(currentChapter.value).map(treeKey).join(',')
  : '')
watch([() => props.pageNo, activeBranch], ([, path]) => {
  if (path) expandedChapters.value = [...new Set([...expandedChapters.value, ...path.split(',')])]
}, { immediate: true })
function navigateChapter(row: OutlineRow) {
  selectedChapter.value = row.id
  emit('navigate', { page: row.pageNo })
}
function toggleFromKeyboard(event: TreeItemToggleEvent<OutlineNode>) {
  if (event.detail.originalEvent.type === 'click') event.preventDefault()
}
const editorOpen = ref(false),
  importOpen = ref(false),
  noteOpen = ref(false),
  discardOpen = ref(false)
const deleteTarget = ref<
  | { type: 'outline'; row: OutlineRow }
  | { type: 'annotation'; row: ReaderAnnotation }
  | null
>(null)
const numberingOpen = ref(false),
  editorBaseline = ref('')
const numberingMoreOpen = ref(false)
const closeOpen = ref(false),
  discardKind = ref<'entry' | 'note'>('entry')
const draft = reactive({
  id: null as number | null,
  title: '',
  page: 1,
  parent: 'root',
  kind: 'outline' as 'outline' | 'bookmark',
})
const moveTarget = ref<MoveSnapshot | null>(null)
const moveOpen = computed(() => Boolean(moveTarget.value))
const moveParent = ref('root')
let moveParentOrders = new Map<number | null, number[]>()
const draggingChapter = ref<MoveSnapshot | null>(null)
const dropTarget = ref<{ id: number; after: boolean } | null>(null)
const noteTarget = ref<ReaderAnnotation | null>(null),
  note = ref('')
const sourceFiles = ref<SourceResource[]>([]),
  sourceChoice = ref('')
const label = ref('')
interface LabelDraft {
  scanPageNo: number
  label: string
}
const labelDrafts = ref(new Map<number, LabelDraft>())
const savingLabel = shallowRef<{ key: string; page: number } | null>(null)
let closePromise: Promise<boolean> | undefined,
  resolveClose: ((value: boolean) => void) | undefined
const fillMode = ref('anchor'),
  bookPage = ref<number | string>(''),
  delta = ref(0)
const firstPage = ref(1), lastPage = ref(props.totalPages)
const endMode = ref('last'), overwrite = ref(false), showDetails = ref(false)
const conflictCount = ref(0)
const rangeLast = computed(() => endMode.value === 'last' ? props.totalPages : Number(lastPage.value))
const preview = ref<LabelPreview | null>(null)
const previewBounds = computed(() => {
  const samples = preview.value?.samples
  return samples?.length ? { first: samples[0]!, last: samples[samples.length - 1]! } : undefined
})
const id = useId(),
  titleId = `reader-outline-title-${id}`,
  pageId = `reader-outline-page-${id}`
let sequence = 0,
  previewSequence = 0,
  disposed = false
const contextKey = () =>
  `${props.generation}:${props.docId}:${props.libraryUuid || ''}:${props.documentUuid || ''}`
const current = (key: string) => !disposed && key === contextKey()
const savingCurrentLabel = computed(() => savingLabel.value?.key === contextKey() && savingLabel.value?.page === props.pageNo)
const params = () => ({
  generation: props.generation,
  doc_id: props.docId,
  ...(props.documentUuid ? { document_uuid: props.documentUuid } : {}),
  ...(props.libraryUuid ? { library_uuid: props.libraryUuid } : {}),
})
const editorDirty = computed(
  () => JSON.stringify(draft) !== editorBaseline.value,
)
const descendants = computed(() => {
  if (deleteTarget.value?.type !== 'outline') return 0
  const ids = new Set<number>([deleteTarget.value.row.id])
  for (let changed = true; changed; ) {
    changed = false
    for (const row of outline.value)
      if (row.parentId !== null && ids.has(row.parentId) && !ids.has(row.id)) {
        ids.add(row.id)
        changed = true
      }
  }
  return ids.size
})
const moveChoices = computed(() => {
  const moving = moveTarget.value?.row.id
  return chapters.value.filter((row) => row.id !== moving && !ancestors(row).some((parent) => parent.id === moving))
})
const savedLabelByPage = computed(() => new Map(labels.value.map((row) => [row.scanPageNo, row.label])))
const draftPageLabel = computed(() => savedLabelByPage.value.get(Number(draft.page)))
const entryMenuId = ref<number | null>(null)
function entryMenuChanged(open: boolean, rowId: number) {
  if (open) entryMenuId.value = rowId
  else if (entryMenuId.value === rowId) entryMenuId.value = null
}
watch(entryMenuId, (value) => suppressNativeViews(value !== null, `reader-navigation-${id}-entry-menu`), { flush: 'sync' })
watch(outline, (rows) => {
  if (entryMenuId.value !== null && !rows.some((row) => row.id === entryMenuId.value)) entryMenuId.value = null
})
function releaseEntryMenus() {
  entryMenuId.value = null
}

async function readAll<T>(
  operation: 'outline-list' | 'labels-list',
  fixed: ReturnType<typeof params>,
): Promise<T[]> {
  const all: T[] = []
  let offset = 0,
    total: number | undefined
  for (let page = 0; page < 1000; page++) {
    if (
      !current(
        `${fixed.generation}:${fixed.doc_id}:${fixed.library_uuid || ''}:${fixed.document_uuid || ''}`,
      )
    )
      throw new Error('阅读目标已改变。')
    const response = await readerCall<PageResult<T>>(operation, {
      ...fixed,
      offset,
      limit: 100,
    })
    if (total !== undefined && total !== response.total)
      throw new Error('列表在读取期间发生变化，请刷新后重试。')
    total = response.total
    all.push(...response.rows)
    if (response.nextOffset >= total) return all
    if (response.nextOffset <= offset)
      throw new Error('列表读取未前进，已停止以避免重复请求。')
    offset = response.nextOffset
  }
  throw new Error('条目超过当前导航读取上限，请缩小资料范围。')
}
function synchronizeLabel() {
  const row =
    labelDrafts.value.get(props.pageNo) ??
    labels.value.find((item) => item.scanPageNo === props.pageNo)
  label.value = row?.label ?? ''
}
function editLabel(value: string | number) {
  label.value = String(value)
  const original = labels.value.find(row => row.scanPageNo === props.pageNo)?.label ?? ''
  if (label.value === original) labelDrafts.value.delete(props.pageNo)
  else labelDrafts.value.set(props.pageNo, { scanPageNo: props.pageNo, label: label.value })
}
async function refresh() {
  const ticket = ++sequence,
    key = contextKey(),
    fixed = params()
  loading.value = true
  error.value = ''
  try {
    const [rows, pageLabels] = await Promise.all([
      readAll<OutlineRow>('outline-list', fixed),
      readAll<LabelRow>('labels-list', fixed),
    ])
    if (!current(key) || ticket !== sequence) return
    outline.value = rows
    labels.value = pageLabels
    synchronizeLabel()
  } catch (reason) {
    if (current(key) && ticket === sequence)
      error.value = readerError(reason)
  } finally {
    if (current(key) && ticket === sequence) loading.value = false
  }
}
async function mutate(
  kind: string,
  operation: () => Promise<unknown>,
  success = '已保存。',
) {
  if (busy.value) return false
  const key = contextKey()
  busy.value = true
  error.value = ''
  message.value = ''
  try {
    const result = (await operation()) as
      | { conflict?: boolean; saved?: boolean }
      | undefined
    if (!current(key)) return false
    if (result?.conflict || result?.saved === false)
      throw new Error('目标已发生变化，请重新载入后再保存。')
    emit('changed', kind)
    message.value = success
    await refresh()
    return true
  } catch (reason) {
    if (current(key))
      error.value = readerError(reason)
    return false
  } finally {
    if (current(key)) busy.value = false
  }
}
function openEditor(row?: OutlineRow) {
  Object.assign(
    draft,
    row
      ? {
          id: row.id,
          title: row.title,
          page: row.pageNo,
          parent: row.parentId === null ? 'root' : String(row.parentId),
          kind: row.kind,
        }
      : {
          id: null,
          title: '',
          page: props.pageNo,
          parent: 'root',
          kind: tab.value === 'bookmark' ? 'bookmark' : 'outline',
        },
  )
  editorBaseline.value = JSON.stringify(draft)
  editorOpen.value = true
}
function requestEditor(open: boolean) {
  if (open) {
    editorOpen.value = true
    return
  }
  if (busy.value) return
  if (editorDirty.value) {
    discardKind.value = 'entry'
    discardOpen.value = true
  } else editorOpen.value = false
}
async function saveEntry() {
  if (
    !draft.title.trim() ||
    !Number.isInteger(Number(draft.page)) ||
    draft.page < 1 ||
    draft.page > props.totalPages
  ) {
    error.value = '请填写标题和有效扫描页。'
    return
  }
  const fixed = params()
  const parent = draft.parent === 'root' ? null : Number(draft.parent)
  const order = chapters.value.reduce((max, row) =>
    row.parentId === parent ? Math.max(max, row.order) : max, 0)
  const row = {
    id: draft.id,
    title: draft.title.trim(),
    page_no: Number(draft.page),
    kind: draft.kind,
    ...(draft.id === null && draft.kind === 'outline'
      ? { parent_id: parent, order: Math.min(1_000_000, order + 1) }
      : {}),
  }
  if (
    await mutate('outline', () =>
      readerCall('outline-upsert', { ...fixed, row }),
    )
  ) {
    editorOpen.value = false
    discardOpen.value = false
  }
}
function snapshotMove(row: OutlineRow): MoveSnapshot {
  return { row, sourceIds: chapters.value.filter((item) => item.parentId === row.parentId).map((item) => item.id) }
}
async function moveChapter(snapshot: MoveSnapshot, parent: number | null, before: number | null, targetIds = snapshot.sourceIds) {
  const { row, sourceIds } = snapshot
  if (parent === row.parentId && before === (sourceIds[sourceIds.indexOf(row.id) + 1] ?? null)) return false
  const fixed = params()
  const key = contextKey()
  const saved = await mutate('outline', () =>
    readerCall('outline-move', {
      ...fixed,
      id: row.id,
      parent_id: parent,
      before_id: before,
      expected_source_parent_id: row.parentId,
      expected_source_ids: sourceIds,
      expected_target_ids: targetIds,
    }),
    '已移动章节。',
  )
  if (!saved || !current(key)) return false
  if (parent !== null) {
    const parentRow = chapterTree.value.nodes.get(parent)
    if (parentRow)
      expandedChapters.value = [...new Set([...expandedChapters.value, ...ancestors(parentRow).map(treeKey), String(parent)])]
  }
  return true
}
function canMoveStep(row: OutlineRow, direction: -1 | 1) {
  const { sourceIds } = snapshotMove(row)
  return !busy.value && !loading.value && sourceIds[sourceIds.indexOf(row.id) + direction] !== undefined
}
async function moveStep(row: OutlineRow, direction: -1 | 1) {
  if (!canMoveStep(row, direction)) return
  const snapshot = snapshotMove(row)
  const index = snapshot.sourceIds.indexOf(row.id)
  const before = snapshot.sourceIds[index + (direction === -1 ? -1 : 2)] ?? null
  await moveChapter(snapshot, row.parentId, before)
}
function openMove(row: OutlineRow) {
  moveTarget.value = snapshotMove(row)
  moveParent.value = row.parentId === null ? 'root' : String(row.parentId)
  moveParentOrders = new Map()
  for (const chapter of chapters.value) {
    const siblings = moveParentOrders.get(chapter.parentId) ?? []
    siblings.push(chapter.id)
    moveParentOrders.set(chapter.parentId, siblings)
  }
  error.value = ''
}
function closeMove() {
  if (!busy.value) moveTarget.value = null
}
async function saveMove() {
  const target = moveTarget.value
  if (!target) return
  const parent = moveParent.value === 'root' ? null : Number(moveParent.value)
  if (parent !== target.row.parentId && await moveChapter(target, parent, null, moveParentOrders.get(parent) ?? []))
    moveTarget.value = null
}
function stopDrag() {
  draggingChapter.value = null
  dropTarget.value = null
}
function startDrag(row: OutlineRow, event: DragEvent) {
  if (busy.value || loading.value || !event.dataTransfer) {
    event.preventDefault()
    return
  }
  draggingChapter.value = snapshotMove(row)
  event.dataTransfer.effectAllowed = 'move'
  event.dataTransfer.setData('application/x-shiliao-outline', String(row.id))
}
function dragOver(row: OutlineRow, event: DragEvent) {
  const dragging = draggingChapter.value
  if (!dragging || dragging.row.parentId !== row.parentId || dragging.row.id === row.id || busy.value) {
    dropTarget.value = null
    return
  }
  event.preventDefault()
  if (event.dataTransfer) event.dataTransfer.dropEffect = 'move'
  const rect = (event.currentTarget as HTMLElement).getBoundingClientRect()
  dropTarget.value = { id: row.id, after: event.clientY >= rect.top + rect.height / 2 }
}
function leaveDrop(row: OutlineRow, event: DragEvent) {
  if (dropTarget.value?.id === row.id &&
      !(event.currentTarget as HTMLElement).contains(event.relatedTarget as Node | null))
    dropTarget.value = null
}
async function dropChapter(row: OutlineRow, event: DragEvent) {
  const snapshot = draggingChapter.value
  const target = dropTarget.value
  stopDrag()
  if (!snapshot || target?.id !== row.id || snapshot.row.parentId !== row.parentId || busy.value) return
  event.preventDefault()
  const siblings = snapshot.sourceIds.filter((value) => value !== snapshot.row.id)
  const index = siblings.indexOf(row.id)
  if (index < 0) return
  await moveChapter(snapshot, row.parentId, target.after ? siblings[index + 1] ?? null : row.id)
}
async function remove() {
  const target = deleteTarget.value,
    fixed = params()
  if (!target || (target.type === 'annotation' && props.draftActive)) return
  const okay = await mutate(
    target.type === 'outline' ? 'outline' : 'annotations',
    () =>
      readerCall(
        target.type === 'outline' ? 'outline-remove' : 'annotations-remove',
        {
          ...fixed,
          id: target.row.id,
          ...(target.type === 'annotation'
            ? { page_id: target.row.pageId }
            : {}),
        },
      ),
    '已删除所选条目。',
  )
  if (okay) deleteTarget.value = null
}
async function openImport() {
  const key = contextKey(),
    fixed = params()
  error.value = ''
  sourceChoice.value = ''
  sourceFiles.value = []
  importOpen.value = true
  try {
    const all: SourceResource[] = []
    let offset = 0
    for (let page = 0; page < 1000; page++) {
      const result = await window.shiliao!.catalogue.sources!(
        fixed.generation,
        [fixed.doc_id],
        offset,
      )
      if (!current(key) || !importOpen.value) return
      all.push(...result.rows)
      offset += result.rows.length
      if (offset >= result.total) break
      if (!result.rows.length || page === 999)
        throw new Error('原件列表未能完整读取，请重试。')
    }
    sourceFiles.value = all.filter(
      (file) => file.format.toLowerCase() === '.pdf',
    )
  } catch (reason) {
    if (current(key))
      error.value = readerError(reason)
  }
}
async function importOutline() {
  if (
    !sourceChoice.value ||
    !sourceFiles.value.some(
      (file) => file.file_id === Number(sourceChoice.value),
    )
  )
    return
  const fixed = params(),
    fileId = Number(sourceChoice.value)
  let summary = ''
  const success = await mutate('outline', async () => {
    const result = await readerCall<{ imported: number; skipped: number }>(
      'outline-import',
      { ...fixed, file_id: fileId },
    )
    summary = `已导入 ${result.imported} 条，跳过 ${result.skipped} 条（缺少精确页面来源映射或无效目标）。`
    return result
  })
  if (success) {
    importOpen.value = false
    message.value = summary
  }
}
async function saveLabel() {
  if (busy.value || loading.value || !labelDrafts.value.has(props.pageNo)) return
  if (!label.value.trim()) {
    error.value = '请填写当前扫描页的原书页码。'
    return
  }
  const fixed = params(),
    values = {
      scan_page_no: props.pageNo,
      label: label.value.trim(),
    }
  const snapshot = { key: contextKey(), page: values.scan_page_no }
  savingLabel.value = snapshot
  try {
    if (await mutate(
      'labels',
      () => readerCall('labels-set', { ...fixed, ...values }),
      '当前页原书页码已保存。',
    )) {
      labelDrafts.value.delete(values.scan_page_no)
      synchronizeLabel()
      message.value = ''
    }
  } finally {
    if (savingLabel.value === snapshot) savingLabel.value = null
  }
}
function openNumbering(mode: 'anchor' | 'shift') {
  fillMode.value = mode
  firstPage.value = props.pageNo
  lastPage.value = props.totalPages
  endMode.value = 'last'
  bookPage.value = /^\d+$/.test(label.value.trim()) && Number(label.value) > 0 ? Number(label.value) : ''
  delta.value = 0
  overwrite.value = false
  conflictCount.value = 0
  showDetails.value = false
  preview.value = null
  error.value = ''
  message.value = ''
  numberingOpen.value = true
}
async function previewLabels(offset?: number) {
  if (busy.value) return
  const key = contextKey(),
    fixed = params(),
    token = offset === undefined ? undefined : preview.value?.token,
    ticket = ++previewSequence
  if (!token && (!Number.isSafeInteger(Number(firstPage.value)) || !Number.isSafeInteger(rangeLast.value) ||
      firstPage.value < 1 || rangeLast.value < firstPage.value || rangeLast.value > props.totalPages)) {
    error.value = '请填写有效的起始和结束扫描页。'
    return
  }
  if (!token && fillMode.value === 'anchor' && (!Number.isSafeInteger(Number(bookPage.value)) || Number(bookPage.value) < 1)) {
    error.value = '请填写起始扫描页上印刷的数字页码。'
    return
  }
  if (!token) preview.value = null
  busy.value = true
  error.value = ''
  try {
    const result = await readerCall<LabelPreview>('labels-preview', {
      ...fixed,
      ...(token
        ? { token }
        : {
            mode: fillMode.value,
            scan_page: Number(firstPage.value),
            book_page: Number(bookPage.value),
            delta: Number(delta.value),
            from_scan_page: Number(firstPage.value),
            to_scan_page: rangeLast.value,
            overwrite: overwrite.value,
          }),
      offset: offset ?? 0,
      limit: 50,
    })
    if (current(key) && ticket === previewSequence) {
      preview.value = result
      conflictCount.value = result.conflicts
    }
  } catch (reason) {
    if (current(key))
      error.value = readerError(reason)
  } finally {
    if (current(key)) busy.value = false
  }
}
async function applyLabels() {
  const token = preview.value?.token,
    fixed = params()
  if (!token) return
  if (
    await mutate(
      'labels',
      () => readerCall('labels-apply', { ...fixed, token }),
      '批量页码已保存。',
    )
  ) {
    for (const [page, value] of labelDrafts.value) {
      if (savedLabelByPage.value.get(page) === value.label.trim()) labelDrafts.value.delete(page)
    }
    synchronizeLabel()
    preview.value = null
    numberingOpen.value = false
  }
}
function openNote(annotation: ReaderAnnotation) {
  if (props.draftActive || annotation.status !== 'resolved') return
  noteTarget.value = annotation
  note.value = annotation.note
  noteOpen.value = true
}
function requestNote(open: boolean) {
  if (busy.value) return
  if (!open && note.value !== noteTarget.value?.note) {
    discardKind.value = 'note'
    discardOpen.value = true
  } else noteOpen.value = open
}
async function saveNote() {
  const annotation = noteTarget.value,
    fixed = params()
  if (!annotation || props.draftActive) return
  if (
    await mutate('annotations', () =>
      readerCall('annotations-upsert', {
        ...fixed,
        page_id: annotation.pageId,
        annotation: { ...annotation, note: note.value },
      }),
    )
  ) {
    noteOpen.value = false
    discardOpen.value = false
  }
}
function focusMark(annotation: ReaderAnnotation) {
  if (annotation.status === 'resolved') emit('annotation-focus', annotation)
}
function hasUnsavedChanges() {
  return (
    labelDrafts.value.size > 0 ||
    (editorOpen.value && editorDirty.value) ||
    (noteOpen.value && note.value !== noteTarget.value?.note)
  )
}
watchEffect(() => emit('dirty-change', hasUnsavedChanges()))
function finishClose(value: boolean) {
  closeOpen.value = false
  resolveClose?.(value)
  resolveClose = undefined
  closePromise = undefined
}
function requestClose(): Promise<boolean> {
  if (busy.value) {
    error.value = '正在保存阅读辅助信息，请稍后再关闭。'
    return Promise.resolve(false)
  }
  if (!hasUnsavedChanges()) return Promise.resolve(true)
  if (closePromise) return closePromise
  closePromise = new Promise((resolve) => {
    resolveClose = resolve
  })
  closeOpen.value = true
  return closePromise
}
function discardMetadata() {
  labelDrafts.value.clear()
  editorOpen.value = false
  noteOpen.value = false
  discardOpen.value = false
  synchronizeLabel()
  finishClose(true)
}
async function saveMetadata() {
  if (editorOpen.value && editorDirty.value) {
    await saveEntry()
    if (editorOpen.value) return
  }
  if (noteOpen.value && note.value !== noteTarget.value?.note) {
    await saveNote()
    if (noteOpen.value) return
  }
  const key = contextKey(),
    fixed = params()
  const snapshots = [...labelDrafts.value.values()].map((value) => ({
    ...value,
  }))
  if (snapshots.some((value) => !value.label.trim())) {
    error.value = '未保存的页码中有空值，请返回页码表单填写。'
    return
  }
  if (snapshots.length) {
    const saved = await mutate(
      'labels',
      async () => {
        for (const value of snapshots) {
          await readerCall('labels-set', {
            ...fixed,
            scan_page_no: value.scanPageNo,
            label: value.label.trim(),
          })
          if (!current(key)) return
          labelDrafts.value.delete(value.scanPageNo)
        }
      },
      '页码修改已保存。',
    )
    if (!saved) return
  }
  if (current(key)) finishClose(true)
}
for (const [name, state] of [
  ['editor', editorOpen],
  ['import', importOpen],
  ['note', noteOpen],
  ['discard', discardOpen],
  ['labels', numberingOpen],
  ['labels-more', numberingMoreOpen],
  ['close', closeOpen],
  ['move', moveOpen],
] as const) {
  watch(
    state,
    (value) => suppressNativeViews(value, `reader-navigation-${id}-${name}`),
    { flush: 'sync' },
  )
}
watch(
  deleteTarget,
  (value) =>
    suppressNativeViews(Boolean(value), `reader-navigation-${id}-delete`),
  { flush: 'sync' },
)
watch(
  () => [props.generation, props.docId, props.documentUuid, props.libraryUuid],
  () => {
    editorOpen.value =
      importOpen.value =
      noteOpen.value =
      discardOpen.value =
      numberingOpen.value =
      numberingMoreOpen.value =
        false
    finishClose(false)
    labelDrafts.value.clear()
    deleteTarget.value = null
    preview.value = null
    busy.value = false
    message.value = ''
    outline.value = []
    labels.value = []
    firstPage.value = 1
    lastPage.value = props.totalPages
    expandedChapters.value = []
    selectedChapter.value = null
    moveTarget.value = null
    stopDrag()
    releaseEntryMenus()
    void refresh()
  },
  { immediate: true },
)
watch(() => props.pageNo, (_, previousPage) => {
  labelDrafts.value.delete(previousPage)
  synchronizeLabel()
})
watch(
  () => props.pageId,
  () => {
    noteOpen.value = false
    if (deleteTarget.value?.type === 'annotation') deleteTarget.value = null
  },
)
watch([fillMode, bookPage, delta, firstPage, lastPage, endMode, overwrite], () => {
  previewSequence++
  preview.value = null
})
watch([fillMode, bookPage, delta, firstPage, lastPage, endMode], () => { conflictCount.value = 0 })
watch(() => props.totalPages, (value, previous) => {
  if (lastPage.value === previous) lastPage.value = value
})
watch(tab, () => {
  stopDrag()
  releaseEntryMenus()
  message.value = ''
  error.value = ''
  emit('section-change', tab.value)
})
onBeforeUnmount(() => {
  disposed = true
  sequence++
  finishClose(false)
  releaseEntryMenus()
  for (const name of [
    'editor',
    'import',
    'note',
    'discard',
    'labels',
    'labels-more',
    'delete',
    'close',
    'move',
  ])
    suppressNativeViews(false, `reader-navigation-${id}-${name}`)
})
defineExpose({ refresh, requestClose, hasUnsavedChanges, isBusy: () => busy.value })
</script>

<template>
  <aside class="reader-navigation import-modern" aria-label="阅读导航与标记">
    <p v-if="error" class="reader-navigation-error" role="alert">{{ error }}</p>
    <p v-if="message" class="reader-navigation-feedback" role="status">
      {{ message }}
    </p>
    <Tabs v-model="tab">
      <TabsList class="reader-navigation-tabs" aria-label="阅读辅助栏目">
        <TabsTrigger class="h-8 px-2 py-0" value="outline">目录</TabsTrigger>
        <TabsTrigger class="h-8 px-2 py-0" value="bookmark">书签</TabsTrigger>
        <TabsTrigger class="h-8 px-2 py-0" value="labels">页码</TabsTrigger>
        <TabsTrigger class="h-8 px-2 py-0" value="annotations">标记</TabsTrigger>
      </TabsList>
      <template v-for="kind in ['outline', 'bookmark']" :key="kind">
        <TabsContent :value="kind" class="reader-navigation-section">
          <div class="reader-navigation-actions">
            <Button
              type="button"
              variant="outline"
              size="sm"
              :disabled="busy || loading"
              @click="openEditor()"
              ><Plus class="size-4" aria-hidden="true" />{{ kind === 'outline' ? '新增章节' : '新增书签' }}</Button
            >
            <TooltipProvider>
              <Tooltip v-if="kind === 'outline'">
                <TooltipTrigger as-child>
                  <Button type="button" variant="ghost" size="icon-sm" aria-label="导入 PDF 目录" :disabled="busy || loading" @click="openImport">
                    <Download class="size-4" aria-hidden="true" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>导入 PDF 目录</TooltipContent>
              </Tooltip>
              <Tooltip>
                <TooltipTrigger as-child>
                  <Button type="button" variant="ghost" size="icon-sm" aria-label="刷新" :disabled="busy || loading" @click="refresh">
                    <RefreshCw class="size-4" aria-hidden="true" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>刷新目录、书签和页码</TooltipContent>
              </Tooltip>
            </TooltipProvider>
          </div>
          <p v-if="loading" role="status">正在读取目录与页码…</p>
          <TreeRoot
            v-if="kind === 'outline' && chapterTree.roots.length"
            v-slot="{ flattenItems }"
            v-model:expanded="expandedChapters"
            :items="chapterTree.roots"
            :get-key="treeKey"
            :model-value="currentChapter"
            class="reader-chapter-tree"
            aria-label="章节目录"
          >
            <ContextMenu v-for="item in flattenItems" :key="item._id" :open="entryMenuId === item.value.id" @update:open="entryMenuChanged($event, item.value.id)">
              <ContextMenuTrigger as-child>
                <TreeItem
                  v-slot="{ isExpanded, handleToggle }"
                  v-bind="item.bind"
                  :data-outline-id="item.value.id"
                  :style="{ '--outline-indent': `${Math.min(5, item.level - 1) * 16}px` }"
                  :class="{
                    'drop-before': dropTarget?.id === item.value.id && !dropTarget.after,
                    'drop-after': dropTarget?.id === item.value.id && dropTarget.after,
                  }"
                  class="reader-chapter-row"
                  :draggable="!busy && !loading"
                  :aria-label="`${item.value.title}，扫描页 ${item.value.pageNo}`"
                  aria-keyshortcuts="Alt+ArrowUp Alt+ArrowDown Shift+F10"
                  @select.prevent="navigateChapter(item.value)"
                  @toggle="toggleFromKeyboard"
                  @keydown.alt.up.prevent.stop="moveStep(item.value, -1)"
                  @keydown.alt.down.prevent.stop="moveStep(item.value, 1)"
                  @keydown.shift.f10.prevent.stop="entryMenuChanged(true, item.value.id)"
                  @keydown.context-menu.prevent.stop="entryMenuChanged(true, item.value.id)"
                  @dragstart="startDrag(item.value, $event)"
                  @dragover="dragOver(item.value, $event)"
                  @dragleave="leaveDrop(item.value, $event)"
                  @drop="dropChapter(item.value, $event)"
                  @dragend="stopDrag"
                >
                  <TooltipProvider v-if="item.hasChildren">
                    <Tooltip>
                      <TooltipTrigger as-child>
                        <Button type="button" variant="ghost" size="icon-sm" tabindex="-1"
                          :aria-label="`${isExpanded ? '折叠' : '展开'}${item.value.title}`"
                          @mousedown.prevent @click.stop="handleToggle">
                          <component :is="isExpanded ? ChevronDown : ChevronRight" class="size-4" aria-hidden="true" />
                        </Button>
                      </TooltipTrigger>
                      <TooltipContent>{{ isExpanded ? '折叠子章节' : '展开子章节' }}</TooltipContent>
                    </Tooltip>
                  </TooltipProvider>
                  <span v-else class="reader-chapter-disclosure-space" aria-hidden="true" />
                  <span v-if="item.level > 6" class="reader-chapter-depth">第 {{ item.level }} 级</span>
                  <span class="reader-chapter-title">{{ item.value.title }}</span>
                  <span class="reader-chapter-page">扫描 {{ item.value.pageNo }}<template v-if="item.value.pageLabel"> · {{ item.value.pageLabel }}</template></span>
                  <GripVertical class="reader-chapter-grip size-4" aria-hidden="true" />
                </TreeItem>
              </ContextMenuTrigger>
              <ContextMenuContent class="import-modern reader-modern">
                <ContextMenuItem :disabled="busy" @select="openEditor(item.value)"><PencilLine class="size-4" aria-hidden="true" />编辑章节</ContextMenuItem>
                <ContextMenuItem :disabled="busy || loading" @select="openMove(item.value)"><FolderInput class="size-4" aria-hidden="true" />移到章节</ContextMenuItem>
                <ContextMenuItem :disabled="!canMoveStep(item.value, -1)" @select="moveStep(item.value, -1)"><ArrowUp class="size-4" aria-hidden="true" />上移</ContextMenuItem>
                <ContextMenuItem :disabled="!canMoveStep(item.value, 1)" @select="moveStep(item.value, 1)"><ArrowDown class="size-4" aria-hidden="true" />下移</ContextMenuItem>
                <ContextMenuSeparator />
                <ContextMenuItem :disabled="busy" @select="deleteTarget = { type: 'outline', row: item.value }"><Trash2 class="size-4" aria-hidden="true" />删除章节</ContextMenuItem>
              </ContextMenuContent>
            </ContextMenu>
          </TreeRoot>
          <ul v-else-if="kind === 'bookmark'" class="reader-bookmark-list">
            <li v-for="row in bookmarkEntries" :key="row.id" :data-bookmark-id="row.id">
              <ContextMenu :open="entryMenuId === row.id" @update:open="entryMenuChanged($event, row.id)">
                <ContextMenuTrigger as-child>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    class="reader-navigation-entry"
                    aria-keyshortcuts="Shift+F10"
                    @click="emit('navigate', { page: row.pageNo })"
                    @keydown.shift.f10.prevent.stop="entryMenuChanged(true, row.id)"
                    @keydown.context-menu.prevent.stop="entryMenuChanged(true, row.id)"
                  >
                    {{ row.title }}
                    <span>扫描 {{ row.pageNo }}<template v-if="row.pageLabel"> · {{ row.pageLabel }}</template></span>
                  </Button>
                </ContextMenuTrigger>
                <ContextMenuContent class="import-modern reader-modern">
                  <ContextMenuItem :disabled="busy" @select="openEditor(row)"><PencilLine class="size-4" aria-hidden="true" />编辑书签</ContextMenuItem>
                  <ContextMenuItem :disabled="busy" @select="deleteTarget = { type: 'outline', row }"><Trash2 class="size-4" aria-hidden="true" />删除书签</ContextMenuItem>
                </ContextMenuContent>
              </ContextMenu>
            </li>
          </ul>
          <p v-if="!loading && !(kind === 'outline' ? chapters.length : bookmarkEntries.length)">
            {{ kind === 'outline' ? '暂无手工章节。' : '暂无个人书签。' }}
          </p>
          <p v-if="kind === 'outline' && headingStatus" role="status">{{ headingStatus }}</p>
          <template v-if="kind === 'outline' && headings.length">
            <h3>当前页 Markdown 标题</h3>
            <Button
              v-for="(heading, index) in headings"
              :key="index"
              type="button"
              variant="ghost"
              size="sm"
              class="reader-navigation-entry"
              :style="{
                paddingInlineStart: `${8 + Math.min(4, heading.level - 1) * 16}px`,
              }"
              @click="
                emit('navigate', { page: pageNo, ranges: heading.ranges })
              "
              >{{ heading.title }}</Button
            >
          </template>
        </TabsContent>
      </template>
      <TabsContent value="labels" class="reader-navigation-section">
        <div class="reader-current-label">
          <div class="reader-current-mapping">
            <span class="reader-current-position">扫描 {{ pageNo }} → <label :for="`reader-label-${id}`">原书</label></span>
            <Input :id="`reader-label-${id}`" :model-value="label" @update:model-value="editLabel"
              @keydown.enter.prevent aria-label="原书页码" class="reader-current-input" :disabled="busy || loading" />
          </div>
          <Button type="button" variant="outline" size="sm" class="reader-current-save" aria-label="保存当前页码" @click="saveLabel"
            :disabled="busy || loading || !labelDrafts.has(pageNo) || !label.trim()">{{ savingCurrentLabel ? '保存中' : '保存' }}</Button>
        </div>
        <p class="reader-current-status" :class="{ 'reader-navigation-warning': labelDrafts.has(pageNo), 'reader-navigation-feedback': !labelDrafts.has(pageNo) && label }" role="status">
          <CheckCircle2 v-if="!labelDrafts.has(pageNo) && label" class="size-4" aria-hidden="true" />
          {{ savingCurrentLabel ? '正在保存' : labelDrafts.has(pageNo) ? '未保存' : label ? '已保存' : '尚未标注' }}
        </p>
        <p v-if="labelDrafts.size > (labelDrafts.has(pageNo) ? 1 : 0)" class="reader-navigation-warning">
          另有 {{ labelDrafts.size - (labelDrafts.has(pageNo) ? 1 : 0) }} 页修改尚未保存。
        </p>
        <div class="reader-numbering-entry">
          <DropdownMenu v-model:open="numberingMoreOpen">
            <DropdownMenuTrigger as-child>
              <Button type="button" class="reader-numbering-trigger" :disabled="busy || loading">编号操作<ChevronDown class="size-4" aria-hidden="true" /></Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent class="import-modern reader-modern reader-label-operations">
              <DropdownMenuItem @select="openNumbering('anchor')">连续编号…</DropdownMenuItem>
              <DropdownMenuItem @select="openNumbering('shift')">调整已有页码…</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </TabsContent>
      <TabsContent value="annotations" class="reader-navigation-section">
        <p v-if="draftActive">先保存正文后管理标记；查看和定位仍可使用。</p>
        <p v-if="!annotations.length">
          当前页尚无文字标记。选择文字后可从阅读工具栏添加。
        </p>
        <ul class="reader-navigation-list">
          <li v-for="annotation in annotations" :key="annotation.id">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              class="reader-navigation-entry"
              :disabled="annotation.status !== 'resolved'"
              @click="focusMark(annotation)"
              >{{ annotation.exact || '原文字已移除' }}</Button
            >
            <p
              v-if="annotation.status !== 'resolved'"
              class="reader-navigation-warning"
            >
              {{
                annotation.status === 'orphaned'
                  ? '原文目标已丢失，不能自动定位。'
                  : '正文已改变，标记位置待核对。'
              }}
            </p>
            <p v-if="annotation.note">{{ annotation.note }}</p>
            <div class="reader-navigation-actions">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                :disabled="
                  busy || draftActive || annotation.status !== 'resolved'
                "
                @click="openNote(annotation)"
                >编辑备注</Button
              >
              <Button
                type="button"
                variant="ghost"
                size="sm"
                :disabled="busy || draftActive"
                @click="deleteTarget = { type: 'annotation', row: annotation }"
                >删除标记</Button
              >
            </div>
          </li>
        </ul>
      </TabsContent>
    </Tabs>
    <Dialog :open="editorOpen" @update:open="requestEditor">
      <DialogContent class="import-modern reader-modern reader-navigation-dialog">
        <DialogHeader>
          <DialogTitle
            >{{ draft.id ? '编辑' : '新增'
            }}{{ draft.kind === 'outline' ? '章节' : '书签' }}</DialogTitle
          >
          <DialogDescription>{{ draft.kind === 'bookmark'
            ? '填写名称和要回到的扫描页。'
            : '填写章节名称及开始的扫描页。' }}</DialogDescription>
        </DialogHeader>
        <div class="reader-navigation-editor-fields">
          <label :for="titleId">标题</label>
          <Input :id="titleId" v-model="draft.title" :disabled="busy" />
          <label :for="pageId">扫描页</label>
          <div class="reader-scan-reference">
            <Input
              :id="pageId"
              v-model.number="draft.page"
              type="number"
              min="1"
              :max="totalPages"
              :disabled="busy"
            />
            <span v-if="draftPageLabel" role="status">原书页 {{ draftPageLabel }}</span>
          </div>
          <template v-if="draft.kind === 'outline' && draft.id === null">
            <label>所属章节</label>
            <Select v-model="draft.parent" :disabled="busy">
              <SelectTrigger aria-label="所属章节"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="root">顶层</SelectItem>
                <SelectItem v-for="row in chapters" :key="row.id" :value="String(row.id)">
                  {{ [...ancestors(row).map((item) => item.title), row.title].join(' / ') }}
                </SelectItem>
              </SelectContent>
            </Select>
          </template>
        </div>
        <p v-if="error" class="reader-navigation-error" role="alert">
          {{ error }}
        </p>
        <DialogFooter>
          <Button
            type="button"
            variant="outline"
            :disabled="busy"
            @click="requestEditor(false)"
            >取消</Button
          >
          <Button type="button" :disabled="busy" @click="saveEntry"
            >保存条目</Button
          >
        </DialogFooter>
      </DialogContent>
    </Dialog>
    <Dialog :open="moveOpen" @update:open="!$event && closeMove()">
      <DialogContent class="import-modern reader-modern reader-navigation-dialog">
        <DialogHeader>
          <DialogTitle>移到章节</DialogTitle>
          <DialogDescription>把「{{ moveTarget?.row.title }}」及其子章节移到新章节的末尾。</DialogDescription>
        </DialogHeader>
        <label :for="`reader-parent-${id}`">目标章节</label>
        <Select v-model="moveParent" :disabled="busy">
          <SelectTrigger :id="`reader-parent-${id}`" class="w-full" aria-label="目标章节"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="root">顶层</SelectItem>
            <SelectItem v-for="row in moveChoices" :key="row.id" :value="String(row.id)">
              {{ [...ancestors(row).map((item) => item.title), row.title].join(' / ') }}
            </SelectItem>
          </SelectContent>
        </Select>
        <p v-if="error" class="reader-navigation-error" role="alert">{{ error }}</p>
        <DialogFooter>
          <Button type="button" variant="outline" :disabled="busy" @click="closeMove">取消</Button>
          <Button
            type="button"
            :disabled="busy || moveParent === (moveTarget?.row.parentId == null ? 'root' : String(moveTarget.row.parentId))"
            @click="saveMove"
          >确认移动</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
    <Dialog
      :open="importOpen"
      @update:open="
        (value) => {
          if (!busy) importOpen = value
        }
      "
    >
      <DialogContent class="import-modern reader-modern reader-navigation-dialog">
        <DialogHeader>
          <DialogTitle>从 PDF 导入目录</DialogTitle>
          <DialogDescription
            >明确选择原件；仅导入有精确页面来源映射的目录目标，其他项会跳过。</DialogDescription
          >
        </DialogHeader>
        <label :for="`reader-pdf-${id}`">目录来源 PDF</label>
        <Select v-model="sourceChoice" :disabled="busy">
          <SelectTrigger :id="`reader-pdf-${id}`" class="w-full" aria-label="目录来源 PDF">
            <SelectValue placeholder="请选择一份 PDF 原件" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem
              v-for="file in sourceFiles"
              :key="file.file_id"
              :value="String(file.file_id)"
              >{{ file.name }}</SelectItem
            >
          </SelectContent>
        </Select>
        <p v-if="!sourceFiles.length">没有可选择的 PDF 原件。</p>
        <p v-if="error" role="alert">{{ error }}</p>
        <DialogFooter>
          <Button
            type="button"
            variant="outline"
            :disabled="busy"
            @click="importOpen = false"
            >取消</Button
          >
          <Button
            type="button"
            :disabled="busy || !sourceChoice"
            @click="importOutline"
            >导入所选目录</Button
          >
        </DialogFooter>
      </DialogContent>
    </Dialog>
    <Dialog :open="noteOpen" @update:open="requestNote">
      <DialogContent class="import-modern reader-modern reader-navigation-dialog">
        <DialogHeader>
          <DialogTitle>编辑标记备注</DialogTitle>
          <DialogDescription
            >备注附着在所选文字标记上，不改写正文。</DialogDescription
          >
        </DialogHeader>
        <label :for="`reader-mark-${id}`">标记备注</label>
        <Textarea :id="`reader-mark-${id}`" class="min-h-24"
          v-model="note"
          aria-label="标记备注"
          :disabled="busy || draftActive"
        />
        <p v-if="error" role="alert">{{ error }}</p>
        <DialogFooter>
          <Button
            type="button"
            variant="outline"
            :disabled="busy"
            @click="requestNote(false)"
            >取消</Button
          >
          <Button
            type="button"
            :disabled="busy || draftActive"
            @click="saveNote"
            >保存备注</Button
          >
        </DialogFooter>
      </DialogContent>
    </Dialog>
    <AlertDialog
      :open="Boolean(deleteTarget)"
      @update:open="
        (value) => {
          if (!value && !busy) deleteTarget = null
        }
      "
    >
      <AlertDialogContent class="import-modern reader-modern reader-navigation-alert">
        <AlertDialogHeader>
          <AlertDialogTitle
            >删除{{
              deleteTarget?.type === 'outline' ? '目录或书签条目' : '文字标记'
            }}</AlertDialogTitle
          >
          <AlertDialogDescription>{{
            deleteTarget?.type === 'outline'
              ? (deleteTarget.row.kind === 'bookmark'
                ? '仅删除所选书签，其他书签与文献保留。'
                : `将删除所选条目及其子树，共 ${descendants} 条；文献和原件保留。`)
              : '将删除所选标记及备注，正文和原件保留。'
          }}</AlertDialogDescription>
        </AlertDialogHeader>
        <p v-if="error" role="alert">{{ error }}</p>
        <AlertDialogFooter>
          <AlertDialogCancel class="font-sans" :disabled="busy">取消</AlertDialogCancel>
          <Button
            type="button"
            variant="destructive"
            :disabled="busy"
            @click="remove"
            >确认删除</Button
          >
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
    <Dialog :open="numberingOpen" @update:open="!busy && (numberingOpen = $event)">
      <DialogContent class="import-modern reader-modern reader-numbering-dialog">
        <DialogHeader>
          <DialogTitle>{{ fillMode === 'anchor' ? '连续编号' : '调整已有页码' }}</DialogTitle>
          <DialogDescription>{{ fillMode === 'anchor' ? '从已核对的一页开始连续编号。' : '对选定范围内已有的数字页码增加或减少一个数值。' }}</DialogDescription>
        </DialogHeader>
        <div class="reader-numbering-content">
          <div class="reader-numbering-fields">
            <div>
              <label :for="`reader-first-${id}`">起始扫描页</label>
              <Input :id="`reader-first-${id}`" v-model.number="firstPage" type="number" min="1" :max="totalPages" :disabled="busy" />
            </div>
            <div v-if="fillMode === 'anchor'">
              <label :for="`reader-book-${id}`">对应原书页码</label>
              <Input :id="`reader-book-${id}`" v-model.number="bookPage" type="number" min="1" :disabled="busy" />
            </div>
            <div v-else>
              <label :for="`reader-delta-${id}`">页码增减量</label>
              <Input :id="`reader-delta-${id}`" v-model.number="delta" type="number" :disabled="busy" />
            </div>
          </div>
          <fieldset class="reader-numbering-end">
            <legend>结束位置</legend>
            <RadioGroup v-model="endMode" class="reader-numbering-end-options" :disabled="busy" aria-label="结束位置">
              <label :for="`reader-end-last-${id}`">
                <RadioGroupItem :id="`reader-end-last-${id}`" value="last" />文献末页 {{ totalPages }}
              </label>
              <label :for="`reader-end-custom-${id}`">
                <RadioGroupItem :id="`reader-end-custom-${id}`" value="custom" />指定结束页
              </label>
            </RadioGroup>
            <Input v-if="endMode === 'custom'" v-model.number="lastPage" type="number" min="1" :max="totalPages"
              aria-label="结束扫描页" :disabled="busy" />
          </fieldset>
          <label v-if="conflictCount" class="reader-numbering-overwrite">
            <Checkbox :model-value="overwrite" :disabled="busy" @update:model-value="overwrite = $event === true" />
            替换已有不同页码（{{ conflictCount }} 页）
          </label>
          <template v-if="preview && previewBounds">
            <h3>预览结果</h3>
            <div class="reader-numbering-summary" role="status">
              <strong v-if="fillMode === 'anchor'">
                扫描页 {{ previewBounds.first.scanPageNo }}–{{ previewBounds.last.scanPageNo }}
                → 原书页 {{ previewBounds.first.newLabel }}–{{ previewBounds.last.newLabel }}
              </strong>
              <strong v-else>扫描页 {{ previewBounds.first.scanPageNo }}–{{ previewBounds.last.scanPageNo }}，数字页码增减 {{ delta }}</strong>
              <p>共 {{ preview.total }} 页，新增 {{ preview.added }} 页，修改 {{ preview.replaced }} 页，保留 {{ preview.unchanged }} 页。</p>
              <p v-if="preview.total > preview.updates + preview.unchanged">另有 {{ preview.total - preview.updates - preview.unchanged }} 页尚未安排写入。</p>
            </div>
            <Table :container-attrs="{ class: 'reader-label-preview' }" class="table-fixed tabular-nums">
              <TableHeader class="sticky top-0 bg-muted">
                <TableRow>
                  <TableHead>扫描页</TableHead><TableHead>原值</TableHead><TableHead>新值</TableHead><TableHead>处理</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                <template v-for="(row, index) in showDetails ? preview.rows : preview.samples" :key="row.scanPageNo">
                  <TableRow v-if="!showDetails && index > 0 && row.scanPageNo > preview.samples[index - 1]!.scanPageNo + 1">
                    <TableCell colspan="4">…</TableCell>
                  </TableRow>
                  <TableRow>
                    <TableCell>{{ row.scanPageNo }}</TableCell>
                    <TableCell class="whitespace-normal break-all">{{ row.oldLabel || '—' }}</TableCell>
                    <TableCell class="whitespace-normal break-all">{{ row.newLabel || '—' }}</TableCell>
                    <TableCell class="whitespace-normal">{{ row.action === 'add' ? '新增' : row.action === 'replace' ? '替换' : row.action === 'unchanged' ? '保留' : row.action === 'conflict' ? '待选择覆盖' : '跳过' }}</TableCell>
                  </TableRow>
                </template>
              </TableBody>
            </Table>
            <Button type="button" variant="ghost" size="sm" class="reader-numbering-details" :disabled="busy" @click="showDetails = !showDetails">
              {{ showDetails ? '收起完整明细' : '展开完整明细' }}
            </Button>
            <div v-if="showDetails" class="reader-navigation-actions">
              <Button type="button" variant="ghost" size="sm" :disabled="busy || preview.offset === 0"
                @click="previewLabels(Math.max(0, preview.offset - 50))">上一批</Button>
              <Button type="button" variant="ghost" size="sm" :disabled="busy || preview.nextOffset >= preview.total"
                @click="previewLabels(preview.nextOffset)">下一批</Button>
            </div>
            <p v-if="!preview.updates && !preview.conflicts" role="status">当前范围的页码已一致，或没有可调整的数字页码。</p>
          </template>
          <p v-if="error" class="reader-navigation-error" role="alert">{{ error }}</p>
        </div>
        <DialogFooter class="reader-numbering-footer">
          <Button type="button" variant="outline" :disabled="busy"
            @click="preview ? (preview = null) : (numberingOpen = false)">{{ preview ? '返回修改' : '取消' }}</Button>
          <Button v-if="!preview" type="button" :disabled="busy" @click="previewLabels()">预览编号</Button>
          <Button v-else type="button" :disabled="busy || !preview.updates" @click="applyLabels()">确认保存 {{ preview.updates }} 页</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
    <AlertDialog v-model:open="discardOpen">
      <AlertDialogContent class="import-modern reader-modern reader-navigation-alert">
        <AlertDialogHeader>
          <AlertDialogTitle>当前编辑有未保存修改</AlertDialogTitle>
          <AlertDialogDescription
            >保存修改，或放弃本次编辑。</AlertDialogDescription
          >
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel class="font-sans">继续编辑</AlertDialogCancel>
          <AlertDialogAction class="font-sans"
            variant="outline"
            @click="
              discardKind === 'entry'
                ? (editorOpen = false)
                : (noteOpen = false)
            "
            >放弃修改</AlertDialogAction
          >
          <Button
            type="button"
            :disabled="busy"
            @click="discardKind === 'entry' ? saveEntry() : saveNote()"
            >保存修改</Button
          >
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
    <AlertDialog
      :open="closeOpen"
      @update:open="
        (value) => {
          if (!value && !busy) finishClose(false)
        }
      "
    >
      <AlertDialogContent class="import-modern reader-modern reader-navigation-alert">
        <AlertDialogHeader>
          <AlertDialogTitle>阅读辅助信息尚未保存</AlertDialogTitle>
          <AlertDialogDescription
            >目录、备注或
            {{
              labelDrafts.size
            }}
            页页码仍有修改。保存、放弃修改，或返回继续编辑。</AlertDialogDescription
          >
        </AlertDialogHeader>
        <p v-if="error" role="alert">{{ error }}</p>
        <AlertDialogFooter>
          <AlertDialogCancel class="font-sans" :disabled="busy" @click="finishClose(false)"
            >继续编辑</AlertDialogCancel
          >
          <Button
            type="button"
            variant="outline"
            :disabled="busy"
            @click="discardMetadata"
            >放弃修改</Button
          >
          <Button type="button" :disabled="busy" @click="saveMetadata"
            >保存修改</Button
          >
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  </aside>
</template>

<style scoped>
.reader-navigation {
  min-width: 0;
  padding: 16px;
  background: var(--card);
  color: var(--foreground);
  font-size: 14px;
  line-height: 24px;
  container-type: inline-size;
}
.reader-current-label { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 16px; line-height: 24px; }
.reader-current-mapping { display: inline-flex; align-items: center; gap: 8px; min-width: 0; max-width: 100%; }
.reader-current-position { flex: none; white-space: nowrap; font-size: inherit; }
.reader-current-input { flex: 0 1 64px; width: 64px; min-width: 48px; height: 32px; padding: 0 8px; font-family: inherit; font-size: inherit; line-height: 24px; }
.reader-current-save { flex: none; min-width: 64px; height: 32px; padding: 0 8px; font-size: inherit; line-height: 24px; }
.reader-current-status { display: flex; align-items: center; gap: 8px; font-size: 14px; }
.reader-numbering-entry { display: flex; flex-direction: column; align-items: flex-start; gap: 8px; margin-top: 8px; padding-top: 16px; border-top: 1px solid var(--border); }
.reader-numbering-trigger { font-size: 16px; line-height: 24px; }
.reader-numbering-content { display: grid; grid-auto-rows: max-content; grid-template-columns: minmax(0, 1fr); padding: 8px; gap: 16px; min-height: 0; overflow-y: auto; }
.reader-numbering-fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(224px, 100%), 1fr)); gap: 16px; }
.reader-numbering-fields > div { display: grid; gap: 8px; min-width: 0; }
.reader-numbering-end { display: grid; gap: 8px; margin: 0; padding: 0; border: 0; min-width: 0; }
.reader-numbering-end-options { display: flex; flex-wrap: wrap; gap: 8px 24px; }
.reader-numbering-end-options label, .reader-numbering-overwrite { display: flex; align-items: center; gap: 8px; }
.reader-numbering-summary { padding: 16px; border-radius: var(--radius-control); background: var(--info-soft); color: var(--foreground); }
.reader-numbering-summary strong { color: var(--info); }
.reader-numbering-summary p { margin: 8px 0 0; font-size: 14px; }
.reader-numbering-content h3 { margin: 0; font-size: 16px; }
.reader-numbering-footer { flex: none; padding-top: 16px; border-top: 1px solid var(--border); }
.reader-navigation-tabs {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  width: 100%;
  height: auto;
  gap: 8px;
}
@container (width < 208px) {
  .reader-navigation-tabs { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
.reader-navigation-section {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 8px;
  margin-top: 8px;
}
.reader-navigation-section[data-state='inactive'] {
  display: none;
}
.reader-navigation-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.reader-navigation-list {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.reader-navigation-list > li {
  min-width: 0;
  padding: 8px 0;
  border-bottom: 1px solid var(--border);
}
.reader-chapter-tree,
.reader-bookmark-list {
  display: flex;
  min-width: 0;
  flex-direction: column;
  margin: 0;
  padding: 0;
  list-style: none;
}
.reader-chapter-row {
  position: relative;
  display: flex;
  min-width: 0;
  min-height: 32px;
  align-items: center;
  gap: 8px;
  padding-inline: min(var(--outline-indent), 25%) 8px;
  border-radius: var(--radius-control);
  cursor: pointer;
}
.reader-chapter-row::before {
  position: absolute;
  inset-block: 0;
  inset-inline-start: 0;
  inline-size: min(var(--outline-indent), 25%);
  background: repeating-linear-gradient(to right, transparent 0 7px, var(--border) 7px 8px, transparent 8px 16px);
  content: '';
  pointer-events: none;
}
.reader-chapter-row:hover,
.reader-chapter-row[aria-selected='true'] { background: var(--accent); }
.reader-chapter-row:focus-visible { outline: 2px solid var(--ring); outline-offset: -2px; }
.reader-chapter-row.drop-before { box-shadow: inset 0 2px var(--primary); }
.reader-chapter-row.drop-after { box-shadow: inset 0 -2px var(--primary); }
.reader-chapter-disclosure-space { flex: 0 0 32px; }
.reader-chapter-title { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.reader-chapter-page, .reader-chapter-depth { flex: none; color: var(--muted-foreground); font-size: 12px; }
.reader-chapter-page { max-width: 35%; overflow-wrap: anywhere; }
.reader-chapter-row[aria-selected='true'] .reader-chapter-title { font-weight: 500; color: var(--accent-foreground); }
.reader-chapter-grip { flex: none; cursor: grab; color: var(--muted-foreground); }
.reader-bookmark-list > li { min-width: 0; }
.reader-navigation-entry {
  justify-content: flex-start;
  width: 100%;
  height: auto;
  min-height: 32px;
  white-space: normal;
  overflow-wrap: anywhere;
  text-align: left;
}
.reader-navigation-entry span {
  flex: none;
  color: var(--muted-foreground);
  font-size: 12px;
}
.reader-navigation p,
.reader-navigation h3 {
  margin: 0;
}
.reader-navigation-section h3 {
  padding-top: 16px;
  border-top: 1px solid var(--border);
  font-size: 14px;
  font-weight: 600;
}
.reader-navigation-error {
  color: var(--destructive);
}
.reader-navigation-feedback {
  color: var(--success);
}
.reader-navigation-warning {
  color: var(--warning);
}
.reader-scan-reference {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.reader-scan-reference > input {
  flex: 0 1 112px;
}
.reader-scan-reference > span {
  color: var(--muted-foreground);
  overflow-wrap: anywhere;
}
</style>
