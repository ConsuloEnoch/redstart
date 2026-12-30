<script setup lang="ts">
import { Card } from '@/components/ui/card'
import { Empty, EmptyDescription } from '@/components/ui/empty'
import { Progress } from '@/components/ui/progress'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { createReusableTemplate } from '@vueuse/core'
import { Button } from '@/components/ui/button'
import { computed, ref, onMounted, onBeforeUnmount, watch } from 'vue'
import { CircleX, X, Pause, Play } from '@lucide/vue'
import type { TaskSnapshot, TaskFile, IngestionConfig, TaskConcurrencySettings } from '../../electron/contracts'
import { useDocumentManagementStore } from '../stores/documentManagement'
import TaskConcurrencyControl from './TaskConcurrencyControl.vue'
import TaskRecoveryList from './TaskRecoveryList.vue'

const [DefineControls, TaskControls] = createReusableTemplate<{ task: TaskSnapshot; file?: TaskFile }>()
const props = defineProps<{ task?: TaskSnapshot; generation?: string; ingestion?: IngestionConfig }>()
const emit = defineEmits<{ snapshot: [TaskSnapshot] }>()
const management = useDocumentManagementStore()
const rows = ref<TaskSnapshot[]>([]),
  error = ref(''),
  offsets = ref<Record<string, number>>({})
const pendingControls = ref(new Map<string, Set<string>>()),
  loadingPages = ref(new Set<string>())
const sessionId = ref(props.task?.session_id || '')
const scheduling = ref<{ limit: number; running: number; pending: number; mode?: 'auto' | 'manual' } | null>(
  null,
)
const recoveryReady = ref(false),
  recoveryVersion = ref(0)
let schedulingSequence = -1
let unsubscribe = () => {},
  disposed = false,
  timer = 0,
  contextRevision = 0,
  reloadRequest = 0
const pageRequests = new Map<string, number>()
const successVerification = new Map<string, boolean>(),
  verifyingSuccess = new Set<string>()
const terminal = (task: { state: string }) =>
  ['done', 'partial', 'cancelled', 'failed', 'skipped'].includes(task.state)
const labels: Record<string, string> = {
  pending: '排队中',
  running: '处理中',
  pausing: '暂停中',
  paused: '已暂停',
  stopping: '停止中',
  done: '已完成',
  partial: '部分完成',
  cancelled: '已取消',
  failed: '失败',
  skipped: '跳过',
}
const phases: Record<string, string> = {
  preparing: '准备处理',
  processing: '准备处理',
  copying: '复制原件',
  stored: '原件入库',
  parser_prepare: '准备解析分片',
  parser_wait: '等待服务并发额度',
  parser_submit: '提交 OCR',
  parser_poll: '等待 OCR 解析',
  parser_download: '读取 OCR 结果',
  ocr: '保存 OCR 正文',
  ocr_complete: 'OCR 正文已就绪',
  embed: '向量化',
  embedding: '向量化',
  index: '写入索引',
  queued: '等待',
  resource_wait: '等待原件处理额度',
  write_wait: '等待保存',
  finished: '完成',
  duplicate: '重复',
}
const phaseLabel = (phase: string | undefined, state?: string) =>
  phase === 'finished' && state && ['partial', 'failed', 'cancelled'].includes(state)
    ? labels[state]
    : phase
      ? phases[phase] || phase
      : '准备处理'
const awaitingParser = (file: TaskFile) => file.phase.startsWith('parser_')
const indeterminate = (file: TaskFile) =>
  file.state === 'running' && (awaitingParser(file) || (!file.total && file.phase !== 'copying'))
const stale = (task: TaskSnapshot) => !!sessionId.value && task.session_id !== sessionId.value
const taskName = (task: TaskSnapshot) => task.title || `任务 #${task.job_id || task.task_id?.slice(0, 6)}`
const visibleRows = computed(() =>
  rows.value.filter(
    (task) =>
      !management.isTaskDismissed(task) && !(recoveryReady.value && terminal(task) && (task.job_id || 0) > 0),
  ),
)
const clearableRows = computed(() => visibleRows.value.filter(terminal))
const taskLabel = (task: TaskSnapshot) =>
  stale(task) && !terminal(task) ? '中断，待检查' : labels[task.state] || task.state

const verificationKey = (task: TaskSnapshot) => JSON.stringify([management.taskKey(task), task.sequence])
function historySuccessMetadataCandidate(task: TaskSnapshot) {
  const result = task.result
  return (
    task.state === 'done' &&
    (task.job_id || 0) > 0 &&
    task.kind !== 'split' &&
    !result?.local_only &&
    !task.error &&
    !task.failed_pages &&
    !result?.failed &&
    !result?.failed_pages &&
    !result?.failed_stages &&
    !result?.embedding_error &&
    !result?.cancelled
  )
}
function historySuccessCandidate(task: TaskSnapshot) {
  return (
    historySuccessMetadataCandidate(task) &&
    !task.files?.some(
      (file) => file.failed || file.ocr_failed || file.ocr_missing || !['done', 'skipped'].includes(file.state),
    )
  )
}
function successfulHistoryTask(task: TaskSnapshot) {
  return (
    historySuccessCandidate(task) &&
    (!task.file_count ||
      (task.files?.length === task.file_count && !(task.file_offset || 0)) ||
      successVerification.get(verificationKey(task)) === true)
  )
}
function accept(task: TaskSnapshot, verify = true) {
  if (
    !disposed &&
    (!props.generation || !task.library_generation || task.library_generation === props.generation)
  )
    acceptScheduling(task)
  if (
    disposed ||
    !task.task_id ||
    !['ingest', 'ocr', 'embed'].includes(task.kind || '') ||
    (props.generation && task.library_generation !== props.generation)
  )
    return
  const key = management.taskKey(task)
  const incoming = task,
    revision = contextRevision
  const index = rows.value.findIndex((previous) => management.taskKey(previous) === key)
  const newerTerminal = terminal(task) && (index < 0 || task.sequence > rows.value[index]!.sequence)
  const autoDismiss = successfulHistoryTask(task)
  if (index >= 0) {
    const previous = rows.value[index]
    if (task.sequence < previous.sequence) return
    // Summary events must not replace a loaded file page with an empty list or page one.
    if (
      ((offsets.value[key] || 0) > 0 && task.file_offset === 0) ||
      (task.file_count && !task.files?.length && previous.files?.length)
    ) {
      task = { ...task, files: previous.files, file_offset: previous.file_offset }
    }
    rows.value[index] = task
  } else rows.value.push(task)
  if (newerTerminal) recoveryVersion.value++
  if (autoDismiss) management.dismissTask(task)
  else if (verify)
    void verifyCompletedFiles(incoming).catch((exc) => {
      if (!disposed && revision === contextRevision)
        error.value = exc instanceof Error ? exc.message : String(exc)
    })
}
function acceptScheduling(value: {
  sequence: number
  session_id?: string
  concurrency_limit?: number
  running_count?: number
  pending_count?: number
  concurrency_mode?: 'auto' | 'manual'
}) {
  if (
    value.concurrency_limit === undefined ||
    value.sequence < schedulingSequence ||
    (sessionId.value && value.session_id && value.session_id !== sessionId.value)
  )
    return
  schedulingSequence = value.sequence
  scheduling.value = {
    limit: value.concurrency_limit,
    running: value.running_count || 0,
    pending: value.pending_count || 0,
    mode: value.concurrency_mode,
  }
}
function changedConcurrency(value: TaskConcurrencySettings) {
  scheduling.value = {
    limit: value.limit,
    running: value.running_count,
    pending: value.pending_count,
    mode: value.mode,
  }
}
function retried(task: TaskSnapshot) {
  accept(task)
  emit('snapshot', task)
}
function retired(jobId: number) {
  for (const task of rows.value) if (task.job_id === jobId) management.dismissTask(task)
}
function setSession(id: string) {
  if (id && id !== sessionId.value) {
    sessionId.value = id
    scheduling.value = null
    schedulingSequence = -1
    contextRevision++
  }
}
watch(
  () => props.task,
  (task) => {
    if (task) accept(task)
  },
  { immediate: true },
)
watch(
  () => props.task?.session_id,
  (id) => {
    if (id && id !== sessionId.value) {
      setSession(id)
      void reload()
    }
  },
)
watch(
  () => props.generation,
  () => {
    contextRevision++
    rows.value = []
    offsets.value = {}
    error.value = ''
    scheduling.value = null
    schedulingSequence = -1
    recoveryReady.value = false
    if (props.task) accept(props.task)
    void reload()
  },
)

async function filePage(task: TaskSnapshot, offset: number) {
  if (
    !task.task_id ||
    !window.shiliao?.tasks.snapshot ||
    stale(task) ||
    management.isTaskDismissed(task) ||
    (props.generation && task.library_generation !== props.generation)
  )
    return
  const key = management.taskKey(task),
    revision = contextRevision,
    generation = props.generation
  const ticket = (pageRequests.get(key) || 0) + 1
  pageRequests.set(key, ticket)
  offsets.value[key] = offset
  loadingPages.value.add(key)
  try {
    const next = await window.shiliao.tasks.snapshot(task.task_id, offset)
    if (
      disposed ||
      revision !== contextRevision ||
      generation !== props.generation ||
      pageRequests.get(key) !== ticket ||
      management.taskKey(next) !== key ||
      stale(next)
    )
      return
    accept(next, false)
    await verifyCompletedFiles(next)
  } catch (exc) {
    if (!disposed && revision === contextRevision && pageRequests.get(key) === ticket)
      error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (pageRequests.get(key) === ticket) loadingPages.value.delete(key)
  }
}
async function verifyCompletedFiles(task: TaskSnapshot) {
  if (
    disposed ||
    stale(task) ||
    management.isTaskDismissed(task) ||
    !task.task_id ||
    !task.file_count ||
    !window.shiliao?.tasks.snapshot ||
    !historySuccessCandidate(task) ||
    successfulHistoryTask(task)
  )
    return
  const verification = verificationKey(task)
  if (successVerification.has(verification) || verifyingSuccess.has(verification)) return
  const revision = contextRevision,
    generation = props.generation,
    key = management.taskKey(task),
    count = task.file_count
  const valid = (next: TaskSnapshot) =>
    !disposed &&
    revision === contextRevision &&
    generation === props.generation &&
    management.taskKey(next) === key &&
    next.sequence === task.sequence &&
    next.file_count === count &&
    !stale(next) &&
    !management.isTaskDismissed(task) &&
    rows.value.some(
      (row) =>
        management.taskKey(row) === key &&
        row.sequence === task.sequence &&
        historySuccessMetadataCandidate(row),
    )
  const seen = new Set<string>()
  verifyingSuccess.add(verification)
  try {
    for (let offset = 0; offset < count; offset += 100) {
      const expected = Math.min(100, count - offset)
      const next =
        offset === (task.file_offset || 0) && task.files?.length === expected
          ? task
          : await window.shiliao.tasks.snapshot(task.task_id, offset)
      if (!valid(next)) return
      if (
        (next.file_offset || 0) !== offset ||
        next.files?.length !== expected ||
        !historySuccessCandidate(next)
      ) {
        successVerification.set(verification, false)
        return
      }
      for (const file of next.files || []) seen.add(file.id)
    }
    const success = seen.size === count
    successVerification.set(verification, success)
    // Verification reads every page without replacing the user's displayed page.
    if (success && valid(task)) management.dismissTask(task)
  } finally {
    verifyingSuccess.delete(verification)
  }
}
async function reload() {
  if (!window.shiliao?.tasks.list) return
  const ticket = ++reloadRequest,
    revision = contextRevision,
    generation = props.generation
  try {
    const value = await window.shiliao.tasks.list()
    if (disposed || ticket !== reloadRequest || revision !== contextRevision || generation !== props.generation)
      return
    setSession(value.session_id)
    acceptScheduling(value)
    for (const task of value.rows) accept(task, false)
    await Promise.all(
      value.rows
        .filter((task) => task.file_count && !management.isTaskDismissed(task))
        .map((task) => filePage(task, offsets.value[management.taskKey(task)] || 0)),
    )
  } catch (exc) {
    if (
      !disposed &&
      ticket === reloadRequest &&
      revision === contextRevision &&
      generation === props.generation
    )
      error.value = exc instanceof Error ? exc.message : String(exc)
  }
}
function controlBusy(task: TaskSnapshot, file?: TaskFile) {
  const pending = pendingControls.value.get(management.taskKey(task))
  return !!pending && (file ? pending.has('batch') || pending.has(file.id) : pending.size > 0)
}
function pauseState(task: TaskSnapshot, file?: TaskFile) {
  if (file && ['pausing', 'stopping'].includes(file.state)) return file.state
  if (['pausing', 'stopping'].includes(task.state)) return task.state
  return task.state === 'paused' || file?.state === 'paused' ? 'paused' : file?.state || task.state
}
const pauseOperation = (task: TaskSnapshot, file?: TaskFile) =>
  pauseState(task, file) === 'paused' ? 'resume' : 'pause'
function controlAllowed(task: TaskSnapshot, op: 'cancel' | 'pause' | 'resume', file?: TaskFile) {
  if (
    terminal(task) ||
    (file && terminal(file)) ||
    stale(task) ||
    controlBusy(task, file) ||
    task.state === 'stopping' ||
    file?.state === 'stopping'
  )
    return false
  if (op === 'cancel') return true
  if (!task.pausable) return false
  const state = pauseState(task, file)
  return op === 'resume' ? state === 'paused' : ['pending', 'running'].includes(state)
}
async function action(task: TaskSnapshot, op: 'cancel' | 'pause' | 'resume', file?: TaskFile) {
  if (!task.task_id || !controlAllowed(task, op, file)) return
  const key = management.taskKey(task),
    scope = file?.id || 'batch',
    revision = contextRevision,
    generation = props.generation
  const pending = pendingControls.value.get(key) || new Set<string>()
  pending.add(scope)
  pendingControls.value.set(key, pending)
  error.value = ''
  try {
    const method = window.shiliao?.tasks[op]
    if (!method) throw new Error('宿主尚不支持此任务控件，请更新版本')
    const next = await (file ? method(task.task_id, file.id) : method(task.task_id))
    if (
      !disposed &&
      revision === contextRevision &&
      generation === props.generation &&
      management.taskKey(next) === key &&
      !stale(next)
    )
      accept(next)
  } catch (exc) {
    if (!disposed && revision === contextRevision)
      error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    pendingControls.value.get(key)?.delete(scope)
    if (!pendingControls.value.get(key)?.size) pendingControls.value.delete(key)
  }
}
function dismiss(task: TaskSnapshot) {
  if (terminal(task)) management.dismissTask(task)
}
function clearEnded() {
  for (const task of clearableRows.value) dismiss(task)
}
const percent = (file: TaskFile) =>
  file.state === 'done'
    ? 100
    : file.state === 'pending' || file.phase === 'queued'
      ? 0
      : file.phase === 'copying'
        ? Math.min(100, (file.bytes_done / Math.max(1, file.bytes)) * 100)
        : file.total
          ? Math.min(100, (file.completed / file.total) * 100)
          : 0
function fileProgress(task: TaskSnapshot, file: TaskFile) {
  if (indeterminate(file) && !stale(task)) return null
  const value = percent(file)
  // Finishing all vector chunks does not mean the OCR pages are complete.
  if (value === 100 && (file.ocr_missing || file.ocr_failed || (terminal(file) && file.state !== 'done')))
    return null
  return value
}
function taskProgress(task: TaskSnapshot) {
  if (task.state === 'done') return 100
  if (!task.total) return task.state === 'running' ? null : 0
  const value = Math.min(100, (task.completed / task.total) * 100)
  return terminal(task) && value === 100 ? null : value
}
function fileState(task: TaskSnapshot, file: TaskFile) {
  if (terminal(task) && file.state !== 'cancelled' && (file.ocr_missing || file.ocr_failed)) return '部分完成'
  return stale(task) && !terminal(task)
    ? '中断，待检查'
    : terminal(task) && !terminal(file)
      ? taskLabel(task)
      : labels[file.state] || file.state
}
const pauseLabel = (task: TaskSnapshot, file?: TaskFile) =>
  `${pauseOperation(task, file) === 'resume' ? '继续' : '暂停'} ${file ? file.name : `批次 ${taskName(task)}`}`
const cancelLabel = (task: TaskSnapshot, file?: TaskFile) =>
  file ? `取消 ${file.name}` : `${task.state === 'pending' ? '取消排队' : '取消批次'} ${taskName(task)}`

onMounted(() => {
  unsubscribe = window.shiliao?.tasks.onChanged?.(accept) || (() => {})
  void reload()
  timer = window.setInterval(() => {
    if (document.hidden) return
    for (const task of visibleRows.value) {
      const key = management.taskKey(task)
      if (!terminal(task) && !loadingPages.value.has(key) && (offsets.value[key] || 0) > 0)
        void filePage(task, offsets.value[key])
    }
  }, 750)
})
onBeforeUnmount(() => {
  disposed = true
  contextRevision++
  unsubscribe()
  window.clearInterval(timer)
})
</script>

<template>
  <TooltipProvider>
    <DefineControls v-slot="{ task, file }">
      <div class="file-task-controls flex min-w-0 justify-end gap-2">
        <Tooltip v-if="task.pausable && !terminal(task) && (!file || !terminal(file)) && !stale(task)">
          <TooltipTrigger as-child>
            <Button
              variant="ghost"
              size="icon-sm"
              class="task-control-button text-muted-foreground"
              :aria-label="pauseLabel(task, file)"
              :disabled="!controlAllowed(task, pauseOperation(task, file), file)"
              @click="action(task, pauseOperation(task, file), file)"
            >
              <component
                :is="pauseOperation(task, file) === 'resume' ? Play : Pause"
                class="size-4"
                aria-hidden="true"
              />
            </Button>
          </TooltipTrigger>
          <TooltipContent>{{ pauseLabel(task, file) }}</TooltipContent>
        </Tooltip>
        <Tooltip v-if="!terminal(task) && (!file || !terminal(file)) && !stale(task)">
          <TooltipTrigger as-child>
            <Button
              variant="ghost"
              size="icon-sm"
              class="task-control-button cancel-task text-destructive hover:bg-destructive-soft"
              :aria-label="cancelLabel(task, file)"
              :disabled="!controlAllowed(task, 'cancel', file)"
              @click="action(task, 'cancel', file)"
            >
              <CircleX class="size-4" aria-hidden="true" />
            </Button>
          </TooltipTrigger>
          <TooltipContent>{{ cancelLabel(task, file) }}</TooltipContent>
        </Tooltip>
        <Tooltip v-else-if="!file && terminal(task)">
          <TooltipTrigger as-child>
            <Button
              variant="ghost"
              size="icon-sm"
              class="task-control-button text-muted-foreground"
              :aria-label="`移除${task.file_count ? '批次' : '进程'} ${taskName(task)}`"
              @click="dismiss(task)"
            >
              <X class="size-4" aria-hidden="true" />
            </Button>
          </TooltipTrigger>
          <TooltipContent>从任务进程移除，保留历史</TooltipContent>
        </Tooltip>
      </div>
    </DefineControls>
    <Card
      class="task-progress-list import-modern gap-4 p-6 text-sm leading-6"
      role="region"
      aria-label="任务进程"
    >
      <header class="task-progress-heading flex flex-wrap items-center justify-between gap-2">
        <h2 class="text-base font-semibold leading-6">任务进程</h2>
        <div class="flex flex-wrap gap-2">
          <Button
            v-if="clearableRows.length"
            variant="ghost"
            size="sm"
            class="task-clear-link"
            @click="clearEnded"
            >清空已结束</Button
          >
          <Button variant="outline" size="sm" class="task-history-link" @click="management.page = 'history'"
            >查看任务历史</Button
          >
        </div>
      </header>
      <TaskConcurrencyControl @changed="changedConcurrency" />
      <p v-if="scheduling" class="text-xs text-muted-foreground tabular-nums" aria-label="自动任务调度">
        {{ scheduling.mode === 'manual' ? '手动并发' : '自动并发' }} {{ scheduling.limit }} · 运行
        {{ scheduling.running }} 项 · 排队 {{ scheduling.pending }} 项
      </p>
      <p v-if="error" class="text-destructive" role="alert">{{ error }}</p>
      <Empty v-if="!visibleRows.length" class="task-empty bg-muted p-4 md:p-4">
        <EmptyDescription>暂无正在处理的任务。已完成任务可在任务历史查看。</EmptyDescription>
      </Empty>
      <article
        v-for="task in visibleRows"
        :key="management.taskKey(task)"
        class="file-task-group grid min-w-0 gap-2 border-t pt-4"
      >
        <header v-if="task.file_count" class="file-task-heading flex min-w-0 flex-wrap items-center gap-2">
          <strong class="font-medium"
            >{{ task.kind === 'ocr' ? 'OCR' : task.kind === 'embed' ? '向量化' : '导入' }} ·
            {{ task.file_count }} 个文件</strong
          >
          <span class="text-muted-foreground">{{ taskLabel(task) }}</span>
          <span v-if="!terminal(task) && task.phase" class="task-phase" aria-label="任务当前阶段">{{
            phaseLabel(task.phase)
          }}</span>
          <TaskControls :task="task" />
        </header>
        <div v-for="file in task.files || []" :key="file.id" class="task-progress-item" :class="file.state">
          <div class="task-file-name">
            <strong :title="file.name">{{ file.name }}</strong>
            <div class="task-file-stage">
              <span class="task-phase" aria-label="文件当前阶段">{{
                phaseLabel(
                  file.phase,
                  file.state !== 'cancelled' && (file.ocr_missing || file.ocr_failed) ? 'partial' : file.state,
                )
              }}</span>
              <small :title="file.title"
                >{{ file.title
                }}<template v-if="file.total">
                  · {{ file.completed }} / {{ file.total }} {{ file.unit === 'chunk' ? '块' : '页' }}</template
                ></small
              >
            </div>
          </div>
          <Progress
            class="task-progress-track"
            :aria-label="`${file.name} 进度`"
            :class="{ indeterminate: indeterminate(file) && !stale(task) }"
            :model-value="fileProgress(task, file)"
          />
          <span class="task-progress-percent">{{
            file.state === 'running' && file.total && fileProgress(task, file) !== null && !stale(task)
              ? `${Math.round(percent(file))}%`
              : fileState(task, file)
          }}</span>
          <TaskControls :task="task" :file="file" />
          <small
            v-if="file.message || file.failed"
            :class="file.failed || file.state === 'failed' ? 'task-progress-error' : 'task-progress-message'"
          >
            {{ file.message || `失败 ${file.failed} ${file.unit === 'chunk' ? '块' : '页'}` }}
          </small>
          <small
            v-if="file.ocr_missing || file.ocr_failed || file.ocr_error"
            class="task-progress-error"
            aria-label="OCR未完成详情"
          >
            OCR 正文<template v-if="file.ocr_total !== undefined">
              {{ file.ocr_completed || 0 }} / {{ file.ocr_total }} 页</template
            >，{{ file.ocr_missing || file.ocr_failed || 0 }} 页尚未就绪
            <template v-if="file.ocr_error">。{{ file.ocr_error }}</template>
          </small>
        </div>
        <div v-if="!task.file_count" class="task-progress-item" :class="task.state">
          <div class="task-file-name">
            <strong :title="task.title || task.message">{{ taskName(task) }}</strong>
            <span v-if="!terminal(task)" class="task-phase" aria-label="任务当前阶段">{{
              phaseLabel(task.phase)
            }}</span>
            <small v-if="task.message">{{ task.message }}</small>
          </div>
          <Progress
            class="task-progress-track"
            :class="{ indeterminate: task.state === 'running' && !task.total }"
            :aria-label="`${taskName(task)} 进度`"
            :model-value="taskProgress(task)"
          />
          <span class="task-progress-percent">{{
            task.state === 'running' && task.total && !stale(task)
              ? `${Math.round((task.completed / task.total) * 100)}%`
              : taskLabel(task)
          }}</span>
          <TaskControls :task="task" />
        </div>
        <p v-if="task.error || task.result?.embedding_error || task.failed_pages" class="task-progress-error">
          {{ task.error || task.result?.embedding_error || `失败 ${task.failed_pages} 页，详情见任务历史` }}
        </p>
        <div
          v-if="task.file_count && task.file_count > 100"
          class="pagination flex flex-wrap items-center gap-2"
        >
          <span
            >{{ (task.file_offset || 0) + 1 }}–{{ Math.min((task.file_offset || 0) + 100, task.file_count) }} /
            {{ task.file_count }} 文件</span
          >
          <Button
            size="sm"
            variant="outline"
            :disabled="!task.file_offset || stale(task) || loadingPages.has(management.taskKey(task))"
            @click="filePage(task, (task.file_offset || 0) - 100)"
            >上一页</Button
          >
          <Button
            size="sm"
            variant="outline"
            :disabled="
              (task.file_offset || 0) + 100 >= task.file_count ||
              stale(task) ||
              loadingPages.has(management.taskKey(task))
            "
            @click="filePage(task, (task.file_offset || 0) + 100)"
            >下一页</Button
          >
        </div>
      </article>
      <TaskRecoveryList
        :generation="generation"
        :ingestion="ingestion"
        :refresh-version="recoveryVersion"
        @ready="recoveryReady = $event"
        @snapshot="retried"
        @retired="retired"
      />
      <p
        v-if="visibleRows.some((task) => task.pausable && !terminal(task) && !stale(task))"
        class="text-xs text-muted-foreground"
      >
        暂停在安全边界生效，其他任务可继续调度。已提交远端分片可能继续完成并缓存。取消保留已入库成果。
      </p>
    </Card>
  </TooltipProvider>
</template>

<style scoped>
.task-progress-list {
  container: task-progress / inline-size;
  grid-area: progress;
  overflow-wrap: anywhere;
}
.task-progress-item {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(100px, 1fr) 80px 72px;
  align-items: center;
  gap: 8px 16px;
  min-height: 48px;
  min-width: 0;
}
.task-progress-track {
  min-width: 0;
}
.task-progress-percent {
  font-size: 12px;
  text-align: right;
  color: var(--muted-foreground);
  font-variant-numeric: tabular-nums;
}
.task-progress-item.failed .task-progress-percent {
  color: var(--destructive);
}
.task-progress-item.partial .task-progress-percent,
.task-progress-error {
  color: var(--warning);
}
.task-progress-error,
.task-progress-message {
  grid-column: 1 / -1;
  font-size: 12px;
}
.task-progress-message {
  color: var(--muted-foreground);
}
.task-file-name {
  min-width: 0;
}
.task-file-name strong,
.task-file-name small {
  display: block;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.task-file-name strong {
  font-weight: 500;
}
.task-file-name small {
  color: var(--muted-foreground);
  font-size: 12px;
}
.task-file-stage {
  display: flex;
  align-items: center;
  gap: 8px;
}
.task-phase {
  flex: none;
  padding-inline: 8px;
  border-radius: var(--radius-small);
  background: var(--info-soft);
  color: var(--info);
  font-size: 12px;
}
.file-task-heading .file-task-controls {
  margin-left: auto;
}
.indeterminate::after {
  content: '';
  display: block;
  position: absolute;
  inset: 0 auto 0 0;
  width: 25%;
  background: var(--primary);
}
@media (prefers-reduced-motion: no-preference) {
  .indeterminate::after {
    animation: task-wait 1.5s ease-in-out infinite alternate;
  }
}
@keyframes task-wait {
  to {
    transform: translateX(300%);
  }
}
@container import-workbench (width < 640px) {
  .task-progress-list {
    padding: 16px;
  }
}
@container task-progress (width <= 560px) {
  .task-progress-item {
    grid-template-columns: minmax(0, 1fr) 80px 72px;
    padding-block: 8px;
  }
  .task-file-name {
    grid-column: 1 / -1;
  }
}
@container task-progress (width < 240px) {
  .task-progress-item {
    grid-template-columns: minmax(0, 1fr) 72px;
  }
  .task-progress-track {
    grid-column: 1 / -1;
  }
  .task-progress-percent {
    text-align: left;
  }
}
</style>
