<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { BookOpenText, RefreshCw, Search } from '@lucide/vue'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { readerError } from '../readerData'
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
import { usePanelStore } from '../stores/panels'
import { useWorkbenchStore } from '../stores/workbench'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import TaskRecoveryList from '../components/TaskRecoveryList.vue'
import { useSettingsOverlay } from '../components/useSettingsOverlay'
import { useImportSessionStore } from '../stores/importSession'
import { useLibraryStore } from '../stores/library'
import type { JobHistory, JobHistoryRow, JobDetail, TaskSnapshot } from '../../electron/contracts'

const props = defineProps<{ task: TaskSnapshot; connected: boolean }>()
const emit = defineEmits<{ snapshot: [TaskSnapshot] }>()
const library = useLibraryStore()
const session = useImportSessionStore()
const overlay = useSettingsOverlay()
const recovery = ref<InstanceType<typeof TaskRecoveryList>>()
const legacyJob = ref<number>()
const resuming = ref(false)
const currentDraft = computed(() =>
  session.generation === library.value.generation && session.defaultsLoaded && !session.defaultsError
    ? session.ingestion
    : undefined,
)
const history = ref<JobHistory | null>(null)
const detail = ref<JobDetail | null>(null)
const offset = ref(0)
const detailOffset = ref(0)
const error = ref('')
const loading = ref(false)
const detailLoading = ref(false)
let request = 0
let detailRequest = 0
let disposed = false
let opener: HTMLElement | null = null
const statuses: Record<string, string> = {
  pending: '排队中',
  running: '运行中',
  pausing: '暂停中',
  paused: '已暂停',
  interrupted: '已中断',
  stopping: '安全停止中',
  done: '已完成',
  partial: '部分完成',
  cancelled: '已取消',
  failed: '失败',
  skipped: '跳过',
}
const label = (value: string) => statuses[value] || value
const pageSize = 50
const keyword = ref('')
const status = ref('all')
const opening = ref<number>()
const scanned = ref(0)
const applied = ref({ keyword: '', status: 'all' })
const filtered = computed(() => applied.value.keyword !== '' || applied.value.status !== 'all')
let matches: JobHistoryRow[] = []
let openRequest = 0
const hasArchive = computed(() => Boolean(window.shiliao?.imports.archiveJob))
const archived = ref(false)
const archiveNotice = ref('')
const archiveTarget = ref<{ job: JobHistoryRow; generation: string; restore: boolean; token?: string }>()
const archiving = ref(false)
let archiveRequest = 0
const loadingAction = computed(() => detailLoading.value || resuming.value || opening.value !== undefined || !!archiveTarget.value)

function changeList(next: boolean) {
  if (next === archived.value || loadingAction.value) return
  archived.value = next
  archiveNotice.value = ''
  matches = []
  history.value = null
  offset.value = 0
  void load(0)
}

function dismissArchive() {
  if (archiving.value) return
  archiveTarget.value = undefined
  archiveRequest++
  error.value = ''
}

function previewArchive(job: JobHistoryRow) {
  if (!props.connected || loading.value || loadingAction.value || job.status !== 'done' ||
      job.interrupted || job.resumable || (!archived.value && !job.can_archive)) return
  opener = document.activeElement as HTMLElement
  archiveNotice.value = ''
  archiveTarget.value = { job, generation: library.value.generation, restore: archived.value }
  void archiveAction(false)
}

async function archiveAction(commit: boolean) {
  const target = archiveTarget.value
  const api = window.shiliao?.imports.archiveJob
  if (!api || !props.connected || !target || archiving.value || !library.ready ||
      target.generation !== library.value.generation || (commit && !target.token)) return
  const ticket = ++archiveRequest
  const current = () => !disposed && ticket === archiveRequest && target.generation === library.value.generation
  error.value = ''
  archiving.value = true
  try {
    const result = await api(target.generation, target.job.id, target.restore, commit ? target.token : undefined)
    if (!current()) return
    if (result.generation !== target.generation || result.job_id !== target.job.id ||
        result.restore !== target.restore || !result.token || result.changed !== (commit ? 1 : 0) ||
        (commit && result.token !== target.token)) throw new Error('任务记录已变化，请刷新后重新核对。')
    if (!commit) {
      target.token = result.token
      return
    }
    archiveTarget.value = undefined
    archiveNotice.value = target.restore ? '任务已移回未归档列表。' : '任务已归档，可在已归档列表中恢复。'
    matches = []
    history.value = null
    await load()
  } catch (exc) {
    if (current()) {
      target.token = undefined
      error.value = readerError(exc)
    }
  } finally {
    if (current()) archiving.value = false
  }
}

function jobKind(job: JobHistoryRow) {
  if (job.kind === 'reocr' || job.kind === 'ocr') return '补 OCR'
  if (job.kind === 'embed') return '补向量'
  return job.logical_task_id || job.kind === 'ingest' ? '导入' : '历史任务'
}
function setPage(next: number) {
  if (!filtered.value) return load(next)
  offset.value = next
  history.value = {
    generation: library.value.generation,
    total: matches.length,
    rows: matches.slice(next, next + pageSize),
  }
}
function search(reset = false) {
  if (reset) {
    keyword.value = ''
    status.value = 'all'
  }
  void load(0, { keyword: keyword.value.trim(), status: status.value })
}

async function openDocument(id: number) {
  const api = window.shiliao?.catalogue
  if (!api || !library.ready || loadingAction.value) return
  const epoch = library.value.generation
  const ticket = ++openRequest
  opening.value = id
  error.value = ''
  try {
    const result = await api.records(epoch, [id])
    if (disposed || ticket !== openRequest || epoch !== library.value.generation) return
    const record = result.rows.find((row) => row.id === id)
    if (result.generation !== epoch || !record) throw new Error('此文献已不可用，请刷新任务记录。')
    useWorkbenchStore().registerRecords([record])
    const panels = usePanelStore()
    if (!panels.openDocument(id)) throw new Error(panels.openError || '打开文献失败。')
    closeDetail()
  } catch (exc) {
    if (!disposed && ticket === openRequest) error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (ticket === openRequest) opening.value = undefined
  }
}

const statusTone: Record<string, string> = {
  done: 'bg-success-soft text-success',
  partial: 'bg-warning-soft text-warning',
  interrupted: 'bg-warning-soft text-warning',
  stopping: 'bg-warning-soft text-warning',
  failed: 'bg-destructive-soft text-destructive',
  running: 'bg-info-soft text-info',
}

// Both host generations expose paginated summaries. An explicit search scans all
// pages, retains only matching rows, and never fetches task details or retries.
async function load(next = offset.value, filters = applied.value) {
  if (!window.shiliao || !library.ready) return
  const ticket = ++request
  const generation = library.value.generation
  const current = () => !disposed && ticket === request && generation === library.value.generation
  loading.value = true
  scanned.value = 0
  error.value = ''
  try {
    const term = filters.keyword.toLocaleLowerCase('zh-CN')
    if (!term && filters.status === 'all') {
      let result = await window.shiliao.imports.history(generation, next, archived.value)
      if (!current() || result.generation !== generation) return
      if (next && next >= result.total) {
        next = Math.floor(Math.max(0, result.total - 1) / pageSize) * pageSize
        result = await window.shiliao.imports.history(generation, next, archived.value)
        if (!current() || result.generation !== generation) return
      }
      matches = []
      applied.value = filters
      history.value = result
      offset.value = next
    } else {
      const found = new Map<number, JobHistoryRow>()
      let total = 0
      do {
        const result = await window.shiliao.imports.history(generation, scanned.value, archived.value)
        if (!current() || result.generation !== generation) return
        if (scanned.value === 0) total = result.total
        if (result.total !== total || (!result.rows.length && scanned.value < total))
          throw new Error('任务记录在检索时发生变化，请重新检索。')
        for (const row of result.rows) {
          const state = row.interrupted ? 'interrupted' : row.status
          if (filters.status !== 'all' && state !== filters.status) continue
          if (
            term &&
            ![row.title, '#' + row.id, jobKind(row), row.engine].some((value) =>
              value?.toLocaleLowerCase('zh-CN').includes(term),
            )
          )
            continue
          found.set(row.id, row)
        }
        scanned.value += result.rows.length
      } while (scanned.value < total)
      matches = [...found.values()]
      applied.value = filters
      setPage(Math.min(next, Math.floor(Math.max(0, matches.length - 1) / pageSize) * pageSize))
    }
  } catch (exc) {
    if (current()) error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (ticket === request) loading.value = false
  }
}

async function openDetail(id: number, next = 0) {
  if (!window.shiliao) return
  if (!detail.value) opener = document.activeElement as HTMLElement
  const ticket = ++detailRequest
  const generation = library.value.generation
  detailLoading.value = true
  error.value = ''
  try {
    const result = await window.shiliao.imports.detail(generation, id, next)
    if (disposed || ticket !== detailRequest || generation !== library.value.generation) return
    if (result.generation !== generation || result.job.id !== id)
      throw new Error('任务详情已变化，请重新打开。')
    detail.value = result
    detailOffset.value = next
  } catch (exc) {
    if (ticket === detailRequest && !disposed) error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (ticket === detailRequest) detailLoading.value = false
  }
}

function closeDetail() {
  detailRequest++
  openRequest++
  opening.value = undefined
  detail.value = null
  detailLoading.value = false
}

function accepted(task: TaskSnapshot) {
  emit('snapshot', task)
  void load()
}

async function resumeJob(job: JobHistoryRow) {
  const api = window.shiliao?.imports
  if (!api || resuming.value || job.resumable !== true) return
  if (api.retry && api.pending) {
    const open = recovery.value?.openJob(job.id)
    resuming.value = true
    try {
      await open
    } finally {
      resuming.value = false
    }
    return
  }
  // Older hosts cannot present per-fragment diagnostics. Keep the frozen
  // snapshot and never opt into resubmitting an unknown request.
  opener = document.activeElement as HTMLElement
  error.value = ''
  legacyJob.value = job.id
}

async function resumeSnapshot() {
  const id = legacyJob.value
  const generation = library.value.generation
  const api = window.shiliao?.imports
  if (!api || id === undefined || resuming.value || !props.connected) return
  resuming.value = true
  error.value = ''
  try {
    const result = await (api.retry
      ? api.retry(generation, id, { mode: 'snapshot', remote_confirmed: true })
      : api.resume(generation, 'profile', { resume_job_id: id, remote_confirmed: true }))
    if (disposed || generation !== library.value.generation || id !== legacyJob.value) return
    legacyJob.value = undefined
    emit('snapshot', result)
    await load()
  } catch (exc) {
    if (!disposed && generation === library.value.generation)
      error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (generation === library.value.generation) resuming.value = false
  }
}

watch(detail, (value) => overlay('history-detail', !!value))
watch(archiveTarget, value => overlay('history-archive', !!value))
watch(legacyJob, (value) => overlay('history-snapshot', value !== undefined))
watch(
  () => library.value.generation,
  () => {
    request++
    closeDetail()
    archiveRequest++
    archiveTarget.value = undefined
    archiving.value = false
    archived.value = false
    archiveNotice.value = ''
    legacyJob.value = undefined
    resuming.value = false
    history.value = null
    matches = []
    applied.value = { keyword: '', status: 'all' }
    offset.value = 0
    search(true)
  },
)
watch(
  () => [props.task.session_id, props.task.task_id, props.task.state],
  () => {
    if (
      !filtered.value &&
      !archiveTarget.value &&
      !loading.value &&
      props.task.library_generation === library.value.generation &&
      !['running', 'stopping', 'idle'].includes(props.task.state)
    )
      void load()
  },
)
onMounted(() => void load())
onBeforeUnmount(() => {
  disposed = true
  request++
  detailRequest++
})
</script>

<template>
  <section
    class="task-history-view import-modern grid min-w-0 gap-4 rounded-lg border border-border bg-card p-6 text-sm leading-6"
    aria-label="任务历史页面"
  >
    <header class="flex flex-wrap items-center justify-between gap-4">
      <div v-if="hasArchive" class="flex flex-wrap gap-2" role="group" aria-label="任务归档范围">
        <Button size="sm" :variant="archived ? 'outline' : 'secondary'" :aria-pressed="!archived"
          :disabled="!connected || loadingAction" @click="changeList(false)">未归档</Button>
        <Button size="sm" :variant="archived ? 'secondary' : 'outline'" :aria-pressed="archived"
          :disabled="!connected || loadingAction" @click="changeList(true)">已归档</Button>
      </div>
      <p v-else class="text-muted-foreground">查看每项任务的处理结果。继续任务时先核对原范围和恢复方式。</p>
      <Button type="button" size="sm" variant="outline" :disabled="!connected || loading" @click="load()">
        <RefreshCw class="size-4" aria-hidden="true" />刷新记录
      </Button>
    </header>
    <form class="history-search grid min-w-0 items-end gap-4" @submit.prevent="search()">
      <Field>
        <FieldLabel for="history-query">检索任务</FieldLabel>
        <Input id="history-query" v-model="keyword" type="search" placeholder="题名、编号、类型或模型" />
      </Field>
      <Field>
        <FieldLabel for="history-status">任务状态</FieldLabel>
        <Select v-model="status" @update:open="overlay('history-status', $event)">
          <SelectTrigger id="history-status" aria-label="任务状态" class="w-full"
            ><SelectValue
          /></SelectTrigger>
          <SelectContent class="import-modern">
            <SelectItem value="all">全部状态</SelectItem>
            <SelectItem v-for="(name, state) in statuses" :key="state" :value="state">{{ name }}</SelectItem>
          </SelectContent>
        </Select>
      </Field>
      <div class="flex flex-wrap gap-2">
        <Button type="submit" :disabled="!connected || loading">
          <Search class="size-4" aria-hidden="true" />检索
        </Button>
        <Button type="button" variant="outline" :disabled="!connected" @click="search(true)">重置</Button>
      </div>
    </form>
    <p v-if="filtered" class="text-muted-foreground" role="status">
      当前筛选　{{ applied.keyword || '全部关键词' }} ·
      {{ label(applied.status === 'all' ? '全部状态' : applied.status) }} · {{ history?.total || 0 }} 项
    </p>
    <TaskRecoveryList
      ref="recovery"
      dialogs-only
      :generation="library.value.generation"
      :ingestion="currentDraft"
      @snapshot="accepted"
    />
    <p v-if="archiveNotice" class="text-success" role="status">{{ archiveNotice }}</p>
    <p v-if="error && !detail && !archiveTarget && legacyJob === undefined" class="text-destructive" role="alert">{{ error }}</p>
    <p v-if="loading" role="status">
      正在读取任务记录…<span v-if="scanned"> 已核对 {{ scanned }} 条</span>
    </p>
    <Table
      v-if="history?.rows.length"
      class="history-table text-left"
      :container-attrs="{ class: 'history-table-scroll max-h-[60dvh] overscroll-contain' }"
    >
      <TableHeader class="sticky top-0 z-10 bg-muted">
        <TableRow>
          <TableHead
            v-for="heading in ['文献任务', '状态', '模型 / 引擎', '创建时间', '原件结果', '操作']"
            :key="heading"
            >{{ heading }}</TableHead
          >
        </TableRow>
      </TableHeader>
      <TableBody>
        <TableRow v-for="job in history.rows" :key="job.id">
          <TableCell class="min-w-40 max-w-80 whitespace-normal">
            <strong class="font-medium">{{ job.title || '#' + job.id }}</strong>
            <small class="block text-xs text-muted-foreground">#{{ job.id }} · {{ jobKind(job) }}</small>
          </TableCell>
          <TableCell>
            <Badge
              variant="outline"
              class="task-state h-6 px-2 py-0"
              :class="[job.status, statusTone[job.status] || 'bg-muted text-muted-foreground']"
              >{{ label(job.status) }}</Badge
            >
            <p v-if="job.interrupted" class="text-xs text-warning">外部或中断，待检查</p>
          </TableCell>
          <TableCell class="max-w-56 whitespace-normal break-all">
            <span class="history-caption hidden text-muted-foreground" aria-hidden="true">模型 / 引擎　</span
            >{{ job.engine || '—' }}
          </TableCell>
          <TableCell class="tabular-nums">
            <span class="history-caption hidden text-muted-foreground" aria-hidden="true">创建时间　</span
            >{{ job.created_at }}
          </TableCell>
          <TableCell class="tabular-nums"
            >成功 {{ job.done_items }} / 跳过 {{ job.skipped_items }} / 失败 {{ job.failed_items }}</TableCell
          >
          <TableCell>
            <div class="history-actions flex flex-wrap gap-2">
              <Button
                v-if="job.document_id"
                size="sm"
                variant="outline"
                :disabled="!connected || loadingAction"
                @click="openDocument(job.document_id)"
              >
                <BookOpenText class="size-4" aria-hidden="true" />{{
                  opening === job.document_id ? '正在打开…' : '打开文献'
                }}
              </Button>
              <Button size="sm" variant="outline" :disabled="loadingAction" @click="openDetail(job.id)"
                >查看详情</Button
              >
              <Button
                v-if="job.resumable && !archived"
                size="sm"
                variant="outline"
                :disabled="!connected || loadingAction"
                @click="resumeJob(job)"
                >继续此任务</Button
              >
              <Button
                v-if="hasArchive && job.status === 'done' && !job.resumable && !job.interrupted && (archived || job.can_archive)"
                size="sm"
                variant="outline"
                :disabled="!connected || loading || loadingAction"
                @click="previewArchive(job)"
              >{{ archived ? '移回未归档' : '归档' }}</Button>
            </div>
          </TableCell>
        </TableRow>
      </TableBody>
    </Table>
    <p v-if="history && !history.total" class="py-6 text-center text-muted-foreground">
      {{ filtered ? '没有匹配的任务，请调整检索条件。' : archived ? '暂无已归档的任务。' : '暂无任务记录。完成导入后，可在这里查看结果。' }}
    </p>
    <footer v-if="history?.total" class="pagination flex flex-wrap items-center gap-2">
      <span class="mr-auto tabular-nums"
        >{{ offset + 1 }}–{{ Math.min(offset + 50, history.total) }} / {{ history.total }} 条任务</span
      >
      <Button size="sm" variant="outline" :disabled="loading || !offset" @click="setPage(offset - 50)"
        >上一页</Button
      >
      <Button
        size="sm"
        variant="outline"
        :disabled="loading || offset + 50 >= history.total"
        @click="setPage(offset + 50)"
        >下一页</Button
      >
    </footer>

    <AlertDialog :open="!!archiveTarget" @update:open="!$event && dismissArchive()">
      <AlertDialogContent v-if="archiveTarget" class="import-modern flex min-w-0 flex-col"
        @close-auto-focus.prevent="opener?.focus()">
        <AlertDialogHeader class="shrink-0">
          <AlertDialogTitle>{{ archiveTarget.restore ? '移回未归档列表？' : '归档此任务？' }}</AlertDialogTitle>
          <AlertDialogDescription>
            {{ archiveTarget.restore ? '恢复后可在未归档列表中查看。' : '任务将移入已归档列表，之后可以移回。' }}
            保留原件、处理结果和日志，不会重新执行任务。
          </AlertDialogDescription>
        </AlertDialogHeader>
        <div class="grid min-h-0 gap-2 overflow-y-auto text-sm leading-6 wrap-anywhere">
          <p class="font-medium">#{{ archiveTarget.job.id }} · {{ jobKind(archiveTarget.job) }} · 已完成</p>
          <p v-if="archiveTarget.job.title">{{ archiveTarget.job.title }}</p>
          <p>{{ archiveTarget.job.created_at }}</p>
          <p v-if="archiving" role="status">{{ archiveTarget.token ? '正在更新任务列表…' : '正在核对任务状态…' }}</p>
          <p v-if="error" role="alert" class="text-destructive">{{ error }}</p>
        </div>
        <AlertDialogFooter class="shrink-0 flex-wrap">
          <AlertDialogCancel :disabled="archiving">取消</AlertDialogCancel>
          <Button :disabled="!connected || archiving || !archiveTarget.token" @click="archiveAction(true)">
            {{ archiveTarget.restore ? '确认移回' : '确认归档' }}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
    <Dialog :open="!!detail" @update:open="!$event && closeDetail()">
      <DialogContent
        class="import-modern flex min-w-0 max-w-2xl flex-col"
        aria-label="历史作业详情"
        :show-close-button="false"
        @close-auto-focus.prevent="opener?.focus()"
      >
        <template v-if="detail">
          <DialogHeader>
            <DialogTitle>历史作业详情</DialogTitle>
            <DialogDescription
              >作业 #{{ detail.job.id }} · {{ label(detail.job.status) }} ·
              本次作业的文件明细及失败记录</DialogDescription
            >
          </DialogHeader>
          <div
            class="job-detail-body grid min-h-0 min-w-0 grid-cols-[minmax(0,1fr)] gap-4 overflow-y-auto text-sm leading-6"
          >
            <p>{{ detail.job.note || '无额外说明' }}</p>
            <Table v-if="detail.items.length" class="table-fixed text-left">
              <TableHeader
                ><TableRow
                  ><TableHead>处理对象</TableHead><TableHead class="w-28">状态</TableHead
                  ><TableHead>说明</TableHead></TableRow
                ></TableHeader
              >
              <TableBody>
                <TableRow v-for="item in detail.items" :key="item.id">
                  <TableCell class="whitespace-normal break-all">
                    <span>{{ item.item_path }}</span>
                    <Button
                      v-if="item.document_id"
                      type="button"
                      variant="link"
                      size="sm"
                      :disabled="!connected || loadingAction"
                      @click="openDocument(item.document_id)"
                      >打开文献</Button
                    >
                  </TableCell>
                  <TableCell>{{ label(item.status) }}</TableCell>
                  <TableCell class="whitespace-normal break-all">{{
                    item.error || item.reason || '—'
                  }}</TableCell>
                </TableRow>
              </TableBody>
            </Table>
            <p v-else>暂无文件明细，请查看批次说明。</p>
            <h3 v-if="detail.failed_pages.length" class="font-semibold">本次作业失败页（最多 100 条）</h3>
            <p v-for="page in detail.failed_pages" :key="page.document_id + '-' + page.page_no">
              文献 #{{ page.document_id }} · 第 {{ page.page_no }} 页
            </p>
            <p v-if="detail.failure_notes.length" class="text-destructive">
              {{ detail.failure_notes.map((note) => note.created_at + ' ' + note.detail).join('；') }}
            </p>
            <p v-if="error" role="alert" class="text-destructive">{{ error }}</p>
          </div>
          <DialogFooter class="flex-wrap items-center">
            <template v-if="detail.total">
              <span class="mr-auto text-xs tabular-nums"
                >{{ detailOffset + 1 }}–{{ Math.min(detailOffset + 50, detail.total) }} /
                {{ detail.total }} 个文件</span
              >
              <Button
                size="sm"
                variant="outline"
                :disabled="detailLoading || !detailOffset"
                @click="openDetail(detail.job.id, detailOffset - 50)"
                >上一页</Button
              >
              <Button
                size="sm"
                variant="outline"
                :disabled="detailLoading || detailOffset + 50 >= detail.total"
                @click="openDetail(detail.job.id, detailOffset + 50)"
                >下一页</Button
              >
            </template>
            <Button variant="outline" size="sm" aria-label="关闭历史详情" @click="closeDetail">关闭</Button>
          </DialogFooter>
        </template>
      </DialogContent>
    </Dialog>
    <Dialog :open="legacyJob !== undefined" @update:open="!$event && !resuming && (legacyJob = undefined)">
      <DialogContent
        class="import-modern"
        :show-close-button="false"
        @close-auto-focus.prevent="opener?.focus()"
      >
        <DialogHeader>
          <DialogTitle>继续任务 #{{ legacyJob }}</DialogTitle>
          <DialogDescription
            >此版本只支持原任务快照。确认后按原模型和范围处理缺失部分，可能产生远端费用。不会主动重新创建未确认请求。</DialogDescription
          >
        </DialogHeader>
        <p v-if="error" role="alert" class="text-destructive">{{ error }}</p>
        <DialogFooter>
          <Button variant="outline" :disabled="resuming" @click="legacyJob = undefined">取消</Button>
          <Button :disabled="resuming || !connected" @click="resumeSnapshot">确认继续</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </section>
</template>

<style scoped>
.task-history-view {
  grid-template-columns: minmax(0, 1fr);
  container: task-history / inline-size;
}
.history-search {
  grid-template-columns: minmax(0, 1fr) 176px auto;
}
@container task-history (width < 640px) {
  .history-search {
    grid-template-columns: minmax(0, 1fr);
  }
}
@container task-history (width >= 944px) {
  .history-actions {
    min-width: 160px;
  }
}
@container task-history (width < 944px) {
  .history-caption {
    display: inline;
  }
}
.task-history-view,
.job-detail-body {
  overflow-wrap: anywhere;
}
@container main-area (max-width: 639px) {
  .task-history-view {
    padding: 16px;
  }
}
</style>
