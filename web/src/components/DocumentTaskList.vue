<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { LoaderCircle, Pause, Play, RefreshCw } from '@lucide/vue'
import { Alert, AlertDescription } from './ui/alert'
import { Badge } from './ui/badge'
import { Button } from './ui/button'
import { Card } from './ui/card'
import { Empty, EmptyDescription } from './ui/empty'
import { Input } from './ui/input'
import { Progress } from './ui/progress'
import { Tooltip, TooltipContent, TooltipTrigger } from './ui/tooltip'
import { taskStateLabels } from '../domain/taskState'
import TaskConcurrencyControl from './TaskConcurrencyControl.vue'
import TaskBatchDialog from './TaskBatchDialog.vue'
import OcrUsageDialog from './OcrUsageDialog.vue'
import TaskRecoveryList from './TaskRecoveryList.vue'
import type { IngestionConfig, TaskSnapshot } from '../../electron/contracts'

const props = defineProps<{ task?: TaskSnapshot; generation?: string; ingestion?: IngestionConfig }>()
const emit = defineEmits<{ snapshot: [TaskSnapshot] }>()
const rows = ref<TaskSnapshot[]>([])
const filters = {
  all: '全部',
  running: '运行中',
  pending: '排队',
  paused: '已暂停',
  attention: '需处理',
} as const
type StatusFilter = keyof typeof filters
const filter = ref<StatusFilter>('all')
const query = ref('')
const searchOpen = ref(false)
let queryTimer = 0
const counts = ref<Record<string, number>>({})
const offset = ref(0),
  total = ref(0),
  loading = ref(false),
  error = ref('')
const controlling = ref(new Set<string>())
const recovery = ref<InstanceType<typeof TaskRecoveryList> | null>(null)
const hasDiagnostics = !!window.shiliao?.imports.pending
const canDismiss = !!window.shiliao?.imports.dismiss
let disposed = false,
  request = 0,
  timer = 0,
  eventTimer = 0,
  unsubscribe = () => {}
let loadingRequest: Promise<void> | null = null,
  queuedOffset: number | undefined
const terminal = (value: TaskSnapshot) =>
  ['done', 'failed', 'partial', 'cancelled', 'skipped', 'interrupted'].includes(value.state)
const attention = (value: TaskSnapshot) =>
  value.requires_recovery || ['failed', 'partial', 'interrupted'].includes(value.state)
const kinds: Record<string, string> = {
  ingest: '入库',
  ocr: '补 OCR',
  reocr: '补 OCR',
  embed: '补向量',
  attach: '挂载原件',
}
const key = (value: TaskSnapshot) => value.logical_task_id || String(value.job_id || value.task_id)
const name = (value: TaskSnapshot) => value.title || `文献任务 #${value.job_id || value.task_id}`
const phases: Record<string, string> = {
  network_wait: '等待网络恢复',
  rate_wait: '服务限流等待',
  preparing: '准备处理',
  processing: '准备处理',
  copying: '复制原件',
  stored: '原件入库',
  parser_prepare: '准备解析分片',
  parser_wait: '等待服务额度',
  parser_submit: '提交 OCR',
  parser_poll: '等待 OCR 解析',
  parser_download: '下载 OCR 结果',
  ocr: '保存 OCR 正文',
  ocr_complete: 'OCR 正文已就绪',
  embed: '向量化',
  embedding: '向量化',
  index: '发布索引',
  queued: '等待执行',
  resource_wait: '等待同原件任务',
  write_wait: '等待保存',
  finished: '已完成',
  duplicate: '重复原件',
}
const phase = (value: TaskSnapshot) =>
  value.state === 'running'
    ? phases[value.phase || ''] || taskStateLabels.running
    : taskStateLabels[value.state] || '已跳过'
const measured = (value: TaskSnapshot) =>
  value.total > 0 &&
  value.completed >= 0 && value.completed <= value.total &&
  value.state !== 'pending' &&
  !value.phase?.startsWith('parser_') &&
  !['network_wait', 'rate_wait', 'resource_wait'].includes(value.phase || '')
function percent(value: TaskSnapshot) {
  if (!measured(value) || (attention(value) && value.completed === value.total)) return null
  return Math.floor((value.completed * 100) / value.total)
}
function unit(value: TaskSnapshot) {
  return value.progress_unit === 'chunk' ||
    ['embedding', 'embed', 'index'].includes(value.phase || '') ||
    value.kind === 'embed'
    ? '块'
    : '页'
}
function diagnosis(row: TaskSnapshot) {
  const missing = row.missing_pages || row.failed_pages
  const detail = row.error || row.message || ''
  const reason = row.retry_blocked_reason || (row.job_id && hasDiagnostics ? issueSummary(detail) : detail)
  return [missing ? `${missing} 页未完成` : '', reason].filter(Boolean).join(' · ')
}
function issueSummary(detail: string) {
  if (/提交状态不确定|提交状态未知|提交结果未确认/.test(detail)) {
    return /连接|TLS/.test(detail) ? '连接中断，提交结果待确认' : '提交结果待确认'
  }
  if (/连接中断|TLS|SSLError/.test(detail)) return '连接模型服务时中断'
  if (/HTTP 429|限流/.test(detail)) return '模型服务限流'
  if (/超时/.test(detail)) return '请求超时'
  return detail.replace(/^阶段[：:][^。\n]+。\s*/, '').split(/[。；\n]/, 1)[0]
}
function accept(value: TaskSnapshot) {
  if (
    disposed ||
    document.hidden ||
    value.library_generation !== props.generation ||
    !['ingest', 'ocr', 'reocr', 'embed', 'attach'].includes(value.kind || '')
  )
    return
  const index = rows.value.findIndex((row) => key(row) === key(value))
  if (index >= 0 && value.sequence >= rows.value[index]!.sequence) {
    const category =
      value.state === 'pending'
        ? 'pending'
        : ['paused', 'pausing'].includes(value.state)
          ? 'paused'
          : ['running', 'stopping'].includes(value.state)
            ? 'running'
            : attention(value)
              ? 'attention'
              : undefined
    if (category && (filter.value === 'all' || filter.value === category)) rows.value[index] = value
    else rows.value.splice(index, 1)
  }
  // An empty queue has no polling fallback. Keep the first event's deadline
  // even when OCR sends progress faster than the debounce interval.
  if (eventTimer && filter.value === 'all' && !counts.value.all) return
  window.clearTimeout(eventTimer)
  eventTimer = window.setTimeout(() => {
    eventTimer = 0
    if (!document.hidden) void load()
  }, 100)
}
async function load(next = offset.value): Promise<void> {
  queuedOffset = next
  if (loadingRequest) return loadingRequest
  loadingRequest = (async () => {
    try {
      while (queuedOffset !== undefined && !disposed) {
        const target = queuedOffset
        queuedOffset = undefined
        await loadOnce(target)
      }
    } finally {
      loadingRequest = null
    }
  })()
  return loadingRequest
}
async function loadOnce(next: number) {
  const api = window.shiliao?.tasks.documents,
    generation = props.generation
  if (!api || !generation) return
  const ticket = ++request,
    status = filter.value
  loading.value = true
  try {
    const result = await api(generation, next, query.value.trim(), status)
    if (disposed || ticket !== request || generation !== props.generation || status !== filter.value) return
    counts.value = result.counts || { all: result.total }
    if (next >= result.total && next > 0) {
      queuedOffset = result.total ? Math.floor((result.total - 1) / 50) * 50 : 0
      return
    }
    rows.value = result.rows
    total.value = result.total
    offset.value = result.offset
    error.value = ''
  } catch (exc) {
    if (!disposed && ticket === request) error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (ticket === request) loading.value = false
  }
}
async function control(value: TaskSnapshot, operation: 'pause' | 'resume' | 'cancel') {
  if (!value.task_id || controlling.value.has(key(value))) return
  const generation = props.generation,
    id = key(value)
  controlling.value.add(id)
  error.value = ''
  try {
    const next = await window.shiliao!.tasks[operation]!(value.task_id)
    if (disposed || generation !== props.generation) return
    emit('snapshot', next)
    accept(next)
    await load()
  } catch (exc) {
    if (!disposed && generation === props.generation)
      error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    controlling.value.delete(id)
  }
}
async function cancelAttention(value: TaskSnapshot) {
  if (!value.job_id || controlling.value.has(key(value))) return
  const generation = props.generation,
    id = key(value)
  controlling.value.add(id)
  error.value = ''
  try {
    await window.shiliao!.imports.dismiss!(generation!, value.job_id)
    if (!disposed && generation === props.generation) await load()
  } catch (exc) {
    if (!disposed && generation === props.generation)
      error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    controlling.value.delete(id)
  }
}
async function showDiagnosis(value: TaskSnapshot) {
  const id = key(value)
  if (!value.job_id || controlling.value.has(id)) return
  controlling.value.add(id)
  try {
    await recovery.value?.openJob(value.job_id)
  } finally {
    controlling.value.delete(id)
  }
}
watch(
  () => props.task,
  (value) => {
    if (value) accept(value)
  },
)
function visibilityChanged() {
  window.clearTimeout(eventTimer)
  eventTimer = 0
  if (!document.hidden) void load()
}
function chooseFilter(value: StatusFilter) {
  if (value === filter.value) return
  filter.value = value
  rows.value = []
  total.value = 0
  offset.value = 0
  request++
  void load(0)
}
function toggleSearch() {
  searchOpen.value = !searchOpen.value
  query.value = ''
}
watch(query, () => {
  request++
  window.clearTimeout(queryTimer)
  queryTimer = window.setTimeout(() => { void load(0) }, 200)
})
watch(
  () => props.generation,
  () => {
    searchOpen.value = false
    query.value = ''
    request++
    rows.value = []
    counts.value = {}
    filter.value = 'all'
    total.value = 0
    offset.value = 0
    error.value = ''
    void load(0)
  },
)
onMounted(() => {
  void load()
  unsubscribe = window.shiliao?.tasks.onChanged?.(accept) || (() => {})
  document.addEventListener('visibilitychange', visibilityChanged)
  timer = window.setInterval(() => {
    if (
      !document.hidden &&
      ((counts.value.running || 0) + (counts.value.pending || 0) > 0 ||
        rows.value.some((row) => !terminal(row) && row.state !== 'paused'))
    )
      void load()
  }, 3000)
})
onBeforeUnmount(() => {
  disposed = true
  queuedOffset = undefined
  request++
  unsubscribe()
  document.removeEventListener('visibilitychange', visibilityChanged)
  window.clearTimeout(eventTimer)
  window.clearTimeout(queryTimer)
  window.clearInterval(timer)
})
function accepted(task: TaskSnapshot) {
  emit('snapshot', task)
  void load()
}
</script>

<template>
  <Card aria-label="任务进程" class="document-task-list gap-4 p-6 text-sm leading-6">
    <header class="flex min-w-0 flex-wrap items-center justify-between gap-2">
      <h2 class="text-base font-semibold">文献任务</h2>
      <div class="flex min-w-0 flex-wrap items-center gap-2">
        <Button
          v-if="counts.all || searchOpen || filter !== 'all'"
          variant="outline"
          size="sm"
          :aria-expanded="searchOpen"
          @click="toggleSearch"
        >{{ searchOpen ? '收起搜索' : '搜索任务' }}</Button>
        <OcrUsageDialog v-if="generation" :generation="generation" />
        <TaskBatchDialog v-if="generation" :generation="generation" :has-tasks="!!counts.all || !!query" @changed="load()" />
        <TaskConcurrencyControl modern @changed="load()" />
        <Tooltip>
          <TooltipTrigger as-child>
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label="刷新文献任务"
              :disabled="loading"
              @click="load()"
            >
              <RefreshCw class="size-4" aria-hidden="true" />
            </Button>
          </TooltipTrigger>
          <TooltipContent>刷新文献任务</TooltipContent>
        </Tooltip>
      </div>
    </header>

    <div v-if="searchOpen" class="flex min-w-0 flex-wrap items-center gap-2">
      <Input
        v-model="query"
        class="min-w-0 flex-1"
        aria-label="搜索文献任务"
        placeholder="按文献题名搜索任务"
        maxlength="500"
        @keydown.esc="query = ''"
      />
      <Button v-if="query" variant="outline" size="sm" @click="query = ''">清空搜索</Button>
    </div>
    <div
      v-if="counts.all || query || filter !== 'all'"
      class="flex min-w-0 flex-wrap gap-2"
      role="group"
      aria-label="文献任务状态筛选"
    >
      <Button
        v-for="(label, status) in filters"
        :key="status"
        size="sm"
        variant="ghost"
        :class="filter === status ? 'bg-accent text-accent-foreground' : 'text-muted-foreground'"
        :aria-pressed="filter === status"
        @click="chooseFilter(status)"
      >
        {{ label }} <span class="tabular-nums">{{ counts[status] ?? 0 }}</span>
      </Button>
    </div>
    <Alert v-if="error" variant="destructive" role="alert">
      <AlertDescription>{{ error }}</AlertDescription>
    </Alert>
    <Empty v-if="!rows.length" class="items-start rounded-none p-0 text-left md:p-0">
      <EmptyDescription>
        {{ query ? '没有符合条件的文献任务。' : filter === 'all' ? '暂无待处理文献。已完成的任务可在任务历史中查看。' : '当前状态下没有文献任务。' }}
      </EmptyDescription>
    </Empty>
    <div v-else class="min-w-0">
      <article
        v-for="row in rows"
        :key="key(row)"
        class="task-row grid min-h-12 min-w-0 items-center gap-x-4 gap-y-2 border-t border-border py-4 last:pb-0"
        :data-task-id="row.task_id"
        :aria-label="'文献任务 ' + name(row)"
      >
        <div class="task-source grid min-w-0 gap-2">
          <div class="flex min-w-0 items-center gap-2">
            <Badge variant="secondary">{{ kinds[row.kind || ''] || '文献任务' }}</Badge>
            <Tooltip>
              <TooltipTrigger as-child>
                <strong class="min-w-0 truncate font-medium" tabindex="0" :aria-label="name(row)">
                  {{ name(row) }}
                </strong>
              </TooltipTrigger>
              <TooltipContent class="max-w-sm wrap-anywhere">{{ name(row) }}</TooltipContent>
            </Tooltip>
          </div>
          <p
            v-if="attention(row) && diagnosis(row)"
            class="text-xs leading-6 wrap-anywhere"
            :class="row.state === 'failed' ? 'text-destructive' : 'text-warning'"
          >
            {{ diagnosis(row) }}
          </p>
          <p v-if="row.control_error" class="text-xs leading-6 wrap-anywhere text-destructive" role="alert">
            {{ row.control_error }}
          </p>
          <p v-if="row.phase === 'service_paused'" class="wrap-anywhere text-xs leading-6 text-warning">
            {{ row.message }}
          </p>
        </div>

        <div class="task-status grid min-w-0 gap-2">
          <div class="flex min-w-0 flex-wrap items-center gap-2">
            <span
              v-if="row.state === 'running' && !measured(row)"
              role="progressbar"
              :aria-label="name(row) + '进度'"
              :aria-valuetext="phase(row) + '，进度未确定'"
            >
              <LoaderCircle class="size-4 animate-spin text-primary motion-reduce:animate-none" aria-hidden="true" />
            </span>
            <span
              aria-label="文献任务阶段"
              :class="row.state === 'failed' ? 'text-destructive' : attention(row) ? 'text-warning' : 'text-foreground'"
            >{{ phase(row) }}</span>
            <span v-if="measured(row)" class="text-xs leading-6 tabular-nums text-muted-foreground">
              {{ row.completed }}/{{ row.total }} {{ unit(row) }}<template v-if="percent(row) !== null"> · {{ percent(row) }}%</template>
            </span>
          </div>
          <Progress
            v-if="percent(row) !== null"
            :model-value="percent(row)!"
            :aria-label="name(row) + '进度'"
            :aria-valuetext="phase(row) + '，' + row.completed + '/' + row.total + ' ' + unit(row)"
          />
        </div>

        <div class="task-actions flex min-w-0 flex-wrap items-center justify-end gap-2">
          <template v-if="attention(row)">
            <Button
              v-if="row.job_id && hasDiagnostics"
              variant="outline"
              size="sm"
              :disabled="controlling.has(key(row))"
              @click="showDiagnosis(row)"
            >查看诊断</Button>
            <Tooltip v-if="row.job_id && canDismiss">
              <TooltipTrigger as-child>
                <Button
                  variant="ghost"
                  size="sm"
                  :disabled="controlling.has(key(row))"
                  @click="cancelAttention(row)"
                >移除提醒</Button>
              </TooltipTrigger>
              <TooltipContent>保留历史和已保存的成果</TooltipContent>
            </Tooltip>
          </template>
          <template v-else-if="!terminal(row)">
            <Button
              v-if="row.pausable"
              variant="outline"
              size="sm"
              :disabled="controlling.has(key(row)) || ['pausing', 'stopping'].includes(row.state)"
              :aria-label="(row.state === 'paused' ? '继续文献 ' : '暂停文献 ') + name(row)"
              @click="control(row, row.state === 'paused' ? 'resume' : 'pause')"
            >
              <component :is="row.state === 'paused' ? Play : Pause" class="size-4" aria-hidden="true" />
              {{ row.state === 'paused' ? '继续' : '暂停' }}
            </Button>
            <Tooltip>
              <TooltipTrigger as-child>
                <Button
                  variant="ghost"
                  size="sm"
                  :disabled="controlling.has(key(row)) || row.state === 'stopping'"
                  :aria-label="'取消文献 ' + name(row)"
                  @click="control(row, 'cancel')"
                >取消</Button>
              </TooltipTrigger>
              <TooltipContent>取消后续处理，保留已保存的成果</TooltipContent>
            </Tooltip>
          </template>
        </div>
      </article>
    </div>
    <footer v-if="total > 50" class="flex flex-wrap items-center justify-end gap-2">
      <span class="mr-auto tabular-nums">
        {{ offset + 1 }}–{{ Math.min(offset + 50, total) }} / {{ total }} 篇
      </span>
      <Button variant="outline" size="sm" :disabled="loading || !offset" @click="load(offset - 50)">
        上一页任务
      </Button>
      <Button variant="outline" size="sm" :disabled="loading || offset + 50 >= total" @click="load(offset + 50)">
        下一页任务
      </Button>
    </footer>
    <TaskRecoveryList
      ref="recovery"
      class="empty:hidden"
      dialogs-only
      :generation="generation"
      :ingestion="ingestion"
      @snapshot="accepted"
      @retired="load()"
    />
  </Card>
</template>

<style scoped>
.document-task-list {
  container: document-tasks / inline-size;
  overflow-wrap: anywhere;
}
.task-row {
  grid-template-columns: minmax(0, 1fr) 184px 160px;
}
@container document-import (width < 640px) {
  .document-task-list {
    padding: 16px;
  }
}
@container document-tasks (width < 600px) {
  .task-row {
    grid-template-columns: minmax(0, 1fr) auto;
  }
  .task-source {
    grid-column: 1 / -1;
  }
}
@container document-tasks (width < 352px) {
  .task-row {
    grid-template-columns: minmax(0, 1fr);
  }
  .task-actions {
    justify-content: flex-start;
  }
}
</style>
