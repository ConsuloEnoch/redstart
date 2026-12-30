<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { AlertTriangle, RotateCw, X } from '@lucide/vue'
import { Badge } from './ui/badge'
import { Button } from './ui/button'
import { Checkbox } from './ui/checkbox'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from './ui/dialog'
import { RadioGroup, RadioGroupItem } from './ui/radio-group'
import type {
  IngestionConfig,
  PendingImportJob,
  TaskRetryOptions,
  TaskSnapshot,
} from '../../electron/contracts'
import { ingestionError, ingestionForSubmission, ingestionRevisions } from '../domain/ingestion'
import { useModelStore } from '../stores/models'
import { useWorkbenchStore } from '../stores/workbench'
import { useSettingsOverlay } from './useSettingsOverlay'

const props = defineProps<{
  generation?: string
  ingestion?: IngestionConfig
  refreshVersion?: number
  dialogsOnly?: boolean
}>()
const emit = defineEmits<{ ready: [boolean]; snapshot: [TaskSnapshot]; retired: [number] }>()
const models = useModelStore(),
  rows = ref<PendingImportJob[]>([]),
  total = ref(0),
  offset = ref(0)
const loading = ref(false),
  error = ref(''),
  pending = ref<number | null>(null),
  selected = ref<PendingImportJob | null>(null)
const mode = ref<'snapshot' | 'current'>('snapshot'),
  resubmitUnknown = ref(false)
let request = 0,
  openRequest = 0,
  disposed = false,
  previousFocus: HTMLElement | null = null
const overlay = useSettingsOverlay()
const available = !!window.shiliao?.imports.pending
const stateLabel = (job: PendingImportJob) =>
  job.interrupted
    ? '已中断'
    : { failed: '失败', partial: '部分完成', cancelled: '已取消', pending: '未启动', running: '已中断' }[
        job.status
      ] || '未完成'
const currentConfig = computed(() => {
  if (!props.ingestion || !selected.value) return null
  const config = ingestionForSubmission(props.ingestion, models.services)
  if (selected.value.kind === 'reocr') {
    config.parser.enabled = true
    config.embedding.enabled = false
  }
  if (selected.value.kind === 'embed') {
    config.parser.enabled = false
    config.embedding.enabled = true
  }
  return config
})
const problem = computed(() => {
  if (mode.value !== 'current') return ''
  const config = currentConfig.value
  if (!config) return '请先在导入设置中选择本次要使用的模型。'
  // Only the backend knows whether this accepted import had visual sources.
  // A missing OCR choice must not prevent a text-only embedding retry here.
  const validation =
    selected.value?.kind !== 'reocr' && !config.parser.model_id
      ? { ...config, parser: { ...config.parser, enabled: false } }
      : config
  return ingestionError(validation, models.services)
})
const currentModels = computed(() => {
  const config = currentConfig.value
  return config
    ? [config.parser.enabled && config.parser.model_id, config.embedding.enabled && config.embedding.model_id]
        .filter(Boolean)
        .map((id) => models.services.find((service) => service.id === id)?.model || '未选择')
        .join(' / ')
    : ''
})
const requiresUnknownDecision = computed(
  () =>
    !!selected.value &&
    (selected.value.unknown_requests > 0 ||
      selected.value.unknown_pages > 0 ||
      (mode.value === 'current' && selected.value.transport_error_pages > 0)),
)
async function reload(next = offset.value) {
  const api = window.shiliao?.imports.pending,
    generation = props.generation
  if (props.dialogsOnly || !api || !generation) return
  const ticket = ++request
  loading.value = true
  error.value = ''
  try {
    const value = await api(generation, next)
    if (disposed || ticket !== request || generation !== props.generation || value.generation !== generation)
      return
    if (next > 0 && next >= value.total) {
      await reload(value.total ? Math.floor((value.total - 1) / 50) * 50 : 0)
      return
    }
    rows.value = value.rows
    total.value = value.total
    offset.value = value.offset ?? next
    emit('ready', true)
  } catch (exc) {
    if (!disposed && ticket === request) {
      error.value = exc instanceof Error ? exc.message : String(exc)
      emit('ready', false)
    }
  } finally {
    if (ticket === request) loading.value = false
  }
}
function open(job: PendingImportJob, event?: Event) {
  if (pending.value !== null || selected.value) return
  if (!job.retryable && !props.dialogsOnly) {
    error.value = job.retry_blocked_reason || '当前任务缺少可恢复的原件或快照。'
    return
  }
  if (event?.currentTarget instanceof HTMLElement) previousFocus = event.currentTarget
  mode.value = 'snapshot'
  resubmitUnknown.value = false
  error.value = ''
  selected.value = job
}
function close() {
  if (pending.value !== null) return
  openRequest++
  selected.value = null
  error.value = ''
}
function returnFocus() {
  void nextTick(() => {
    if (previousFocus?.isConnected) previousFocus.focus()
  })
}
async function retry() {
  const job = selected.value,
    api = window.shiliao?.imports.retry,
    generation = props.generation
  if (!job?.retryable || !api || !generation || pending.value !== null || problem.value) return
  const options: TaskRetryOptions = { mode: mode.value, remote_confirmed: true }
  if (resubmitUnknown.value && requiresUnknownDecision.value) options.resubmit_unknown = true
  if (mode.value === 'current' && currentConfig.value) {
    options.ingestion = JSON.parse(JSON.stringify(currentConfig.value))
    options.service_revisions = ingestionRevisions(currentConfig.value, models.services)
  }
  pending.value = job.job_id
  error.value = ''
  try {
    const task = await api(generation, job.job_id, options)
    if (disposed || generation !== props.generation) return
    if (task.library_generation && task.library_generation !== generation)
      throw new Error('任务属于其他资料库，未更新当前列表。')
    selected.value = null
    emit('retired', job.job_id)
    emit('snapshot', task)
    await reload()
  } catch (exc) {
    if (!disposed && generation === props.generation)
      error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (generation === props.generation) pending.value = null
  }
}
async function openJob(jobId: number) {
  const api = window.shiliao?.imports.pending,
    generation = props.generation
  if (!api || !generation || selected.value || pending.value !== null) return
  previousFocus = document.activeElement as HTMLElement
  const ticket = ++openRequest
  error.value = ''
  try {
    for (let offset = 0; !disposed; offset += 50) {
      const value = await api(generation, offset)
      if (
        disposed ||
        generation !== props.generation ||
        ticket !== openRequest ||
        value.generation !== generation
      )
        return
      const job = value.rows.find((row) => row.job_id === jobId)
      if (job) {
        open(job)
        return
      }
      if (offset + 50 >= value.total) break
    }
    error.value = '此任务已更新，请刷新任务列表后重试。'
  } catch (exc) {
    if (!disposed && generation === props.generation && ticket === openRequest)
      error.value = exc instanceof Error ? exc.message : String(exc)
  }
}
defineExpose({ openJob })
async function dismiss(job: PendingImportJob) {
  const api = window.shiliao?.imports.dismiss,
    generation = props.generation
  if (!api || !generation || pending.value !== null) return
  pending.value = job.job_id
  error.value = ''
  try {
    await api(generation, job.job_id)
    if (disposed || generation !== props.generation) return
    rows.value = rows.value.filter((row) => row.job_id !== job.job_id)
    emit('retired', job.job_id)
    await reload()
  } catch (exc) {
    if (!disposed && generation === props.generation)
      error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (generation === props.generation) pending.value = null
  }
}
function issueTone(job: PendingImportJob, stage: string) {
  return stage === 'upload' && (job.unknown_requests > 0 || job.unknown_pages > 0)
    ? 'text-warning'
    : 'text-destructive'
}

const stageLabel = (stage: string) => (stage === 'embedding' ? '向量化' : stage === 'upload' ? '上传' : 'OCR')
const retryTitle = computed(() => {
  if (selected.value && !selected.value.retryable) return '文献任务诊断'
  return props.dialogsOnly ? '重新处理文献任务' : '重新处理任务'
})

watch(selected, (job) => overlay('task-retry', !!job), { flush: 'sync' })
watch(mode, () => {
  resubmitUnknown.value = false
})
watch(
  () => props.generation,
  () => {
    request++
    openRequest++
    rows.value = []
    total.value = 0
    offset.value = 0
    selected.value = null
    pending.value = null
    error.value = ''
    emit('ready', false)
    void reload(0)
  },
)
watch(
  () => props.refreshVersion,
  () => void reload(),
)
onMounted(() => {
  if (!props.dialogsOnly) void reload()
})
onBeforeUnmount(() => {
  disposed = true
  request++
  openRequest++
})
function openSettings() {
  close()
  useWorkbenchStore().activeNav = 'settings'
}
</script>

<template>
  <div
    v-if="available"
    class="task-recovery-list import-modern min-w-0 text-sm leading-6"
    aria-label="待处理任务"
  >
    <p v-if="error && !selected" class="text-destructive" role="alert">{{ error }}</p>
    <template v-if="!dialogsOnly">
      <p v-if="loading && !rows.length" class="text-muted-foreground" role="status">正在读取本库未完成任务…</p>
      <section v-if="rows.length" class="mt-4 grid min-w-0 gap-4">
        <div class="grid gap-2">
          <h3 class="flex flex-wrap items-center gap-2 text-base leading-6 font-semibold">
            未完成与异常任务
            <Badge variant="secondary" class="h-6 px-2 py-0 tabular-nums">{{ total }} 项</Badge>
          </h3>
          <p class="text-xs text-muted-foreground">
            只处理原任务范围内的缺失部分。取消后续处理会移除提醒，保留历史和已保存成果。
          </p>
        </div>
        <article
          v-for="job in rows"
          :key="job.job_id"
          class="task-recovery-row grid min-w-0 items-start gap-4 border-t border-border pt-4"
        >
          <div class="grid min-w-0 gap-2">
            <strong class="font-medium" :title="job.title">{{ job.title || '任务 #' + job.job_id }}</strong>
            <div class="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <Badge variant="outline" class="h-6 border-warning bg-warning-soft px-2 py-0 text-warning">{{
                stateLabel(job)
              }}</Badge>
              #{{ job.job_id }} · {{ job.file_count }} 个原件
            </div>
            <p>{{ job.summary }}</p>
            <p v-if="job.missing_pages" class="text-warning">
              {{ job.missing_pages }} 页正文尚未就绪<template v-if="job.unknown_pages">
                · {{ job.unknown_pages }} 页提交结果未确认</template
              >
            </p>
            <p v-for="(issue, index) in job.issues" :key="index" :class="issueTone(job, issue.stage)">
              {{ stageLabel(issue.stage) }}<template v-if="issue.pages"> · {{ issue.pages }} 页</template>：{{
                issue.message
              }}
            </p>
            <p
              v-if="job.last_error && !job.issues?.some((issue) => issue.message === job.last_error)"
              class="text-destructive"
            >
              {{ job.last_error }}
            </p>
            <p v-for="service in job.service_summary" :key="service" class="text-xs text-muted-foreground">
              {{ service }}
            </p>
            <p v-if="job.retry_blocked_reason" class="text-destructive">{{ job.retry_blocked_reason }}</p>
          </div>
          <div class="task-recovery-actions flex flex-wrap gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              :disabled="pending !== null || !job.retryable"
              :title="job.retry_blocked_reason || '选择处理方式后重新处理原任务未完成部分'"
              :aria-label="'重新处理任务 ' + job.job_id"
              @click="open(job, $event)"
              ><RotateCw class="size-4" aria-hidden="true" />重新处理</Button
            >
            <Button
              type="button"
              variant="ghost"
              size="sm"
              :disabled="pending !== null"
              :aria-label="'不再提示任务 ' + job.job_id"
              title="保留历史和已保存成果，不保证远端任务停止"
              @click="dismiss(job)"
              ><X class="size-4" aria-hidden="true" />取消后续处理</Button
            >
          </div>
        </article>
      </section>
      <div v-if="total > 50" class="mt-4 flex flex-wrap items-center gap-2">
        <span class="mr-auto tabular-nums"
          >{{ offset + 1 }}–{{ Math.min(offset + 50, total) }} / {{ total }}</span
        >
        <Button
          size="sm"
          variant="outline"
          :disabled="loading || pending !== null || !offset"
          @click="reload(offset - 50)"
          >上一页</Button
        >
        <Button
          size="sm"
          variant="outline"
          :disabled="loading || pending !== null || offset + 50 >= total"
          @click="reload(offset + 50)"
          >下一页</Button
        >
      </div>
    </template>

    <Dialog :open="!!selected" @update:open="!$event && close()">
      <DialogContent
        class="import-modern retry-task-dialog flex max-w-2xl flex-col gap-0 overflow-hidden p-0 text-sm leading-6"
        :show-close-button="false"
        :aria-label="retryTitle"
        @close-auto-focus.prevent="returnFocus"
      >
        <template v-if="selected">
          <DialogHeader class="shrink-0 gap-2 border-b border-border px-6 py-4">
            <DialogTitle>{{ retryTitle }}</DialogTitle>
            <DialogDescription
              >任务 #{{ selected.job_id }} · 只补原任务范围内的缺失部分，保留成功正文和向量。</DialogDescription
            >
          </DialogHeader>
          <div class="retry-content grid min-h-0 min-w-0 gap-4 overflow-y-auto overscroll-contain p-6">
            <section class="grid min-w-0 gap-2">
              <div class="flex min-w-0 items-start justify-between gap-4">
                <h3 class="min-w-0 text-base font-semibold">
                  {{ selected.title || '任务 #' + selected.job_id }}
                </h3>
                <Badge
                  variant="outline"
                  class="h-6 shrink-0 border-warning bg-warning-soft px-2 py-0 text-warning"
                  >{{ stateLabel(selected) }}</Badge
                >
              </div>
              <p class="text-muted-foreground">{{ selected.summary }}</p>
              <p v-if="selected.missing_pages" class="font-medium text-warning">
                {{ selected.missing_pages }} 页正文尚未就绪<template v-if="selected.unknown_pages">
                  · {{ selected.unknown_pages }} 页提交结果未确认</template
                >
              </p>
              <p
                v-for="(issue, index) in selected.issues"
                :key="index"
                :class="issueTone(selected, issue.stage)"
              >
                {{ stageLabel(issue.stage) }}<template v-if="issue.pages"> · {{ issue.pages }} 页</template> ·
                {{ issue.message }}
              </p>
              <p
                v-if="
                  selected.last_error &&
                  !selected.issues?.some((issue) => issue.message === selected?.last_error)
                "
                class="text-destructive"
              >
                {{ selected.last_error }}
              </p>
              <p v-if="selected.retry_blocked_reason" class="text-destructive" role="alert">
                {{ selected.retry_blocked_reason }}
              </p>
              <div
                v-if="selected.service_summary?.length || problem || selected.last_error"
                class="flex flex-wrap items-center justify-between gap-2"
              >
                <div class="min-w-0 text-xs text-muted-foreground">
                  <p v-for="service in selected.service_summary" :key="service">{{ service }}</p>
                </div>
                <Button
                  type="button"
                  variant="link"
                  size="sm"
                  :disabled="pending !== null"
                  @click="openSettings"
                  >前往模型设置</Button
                >
              </div>
            </section>
            <section v-if="selected.retryable" class="grid gap-4 border-t border-border pt-4">
              <h3 class="text-base font-semibold">恢复方式</h3>
              <RadioGroup v-model="mode" aria-label="恢复方式" :disabled="pending !== null" class="gap-4">
                <label class="flex items-center gap-2">
                  <RadioGroupItem value="snapshot" aria-label="沿用原任务的模型与业务设置" />
                  沿用原任务的模型与业务设置
                </label>
                <label class="flex items-center gap-2" :class="{ 'text-muted-foreground': !ingestion }">
                  <RadioGroupItem value="current" aria-label="采用当前导入设置" :disabled="!ingestion" />
                  采用当前导入设置，范围保持原任务
                </label>
              </RadioGroup>
              <p class="text-xs text-muted-foreground">
                {{
                  mode === 'current'
                    ? '当前模型：' + (currentModels || '未选择') + '。已有未确认请求时不能直接改换服务。'
                    : '优先恢复已提交的远端分片，未确认的提交默认不会重新创建。'
                }}
              </p>
              <p v-if="!ingestion" class="text-xs text-muted-foreground">
                要使用当前设置，请先在导入文献页核对本库参数。
              </p>
              <div
                v-if="requiresUnknownDecision"
                class="grid gap-2 rounded-lg border border-warning bg-warning-soft p-4 text-warning"
              >
                <strong class="flex items-center gap-2 font-semibold">
                  <AlertTriangle class="size-4 shrink-0" aria-hidden="true" />提交结果尚未确认
                </strong>
                <p>
                  <template v-if="selected.unknown_pages">{{ selected.unknown_pages }} 页 · </template>
                  <template v-if="selected.unknown_requests">{{ selected.unknown_requests }} 个分片</template>
                  <template v-else>原任务存在未确认的请求</template>。重新提交可能产生新的远端任务和费用。
                </p>
                <label class="flex items-center gap-2 text-foreground">
                  <Checkbox
                    v-model="resubmitUnknown"
                    :disabled="pending !== null"
                    aria-label="重新提交状态不明的分片"
                  />
                  允许为未确认分片创建新请求
                </label>
              </div>
            </section>
          </div>
          <DialogFooter class="shrink-0 flex-wrap border-t border-border px-6 py-4">
            <p
              v-if="problem || error"
              class="max-h-24 w-full overflow-auto break-all text-destructive"
              role="alert"
            >
              {{ problem || error }}
            </p>
            <Button type="button" variant="outline" :disabled="pending !== null" @click="close">{{
              selected.retryable ? '取消' : '关闭'
            }}</Button>
            <Button
              v-if="selected.retryable"
              type="button"
              :disabled="pending !== null || !!problem"
              :aria-busy="pending !== null"
              @click="retry"
              >{{ pending !== null ? '正在受理…' : '确认重新处理' }}</Button
            >
          </DialogFooter>
        </template>
      </DialogContent>
    </Dialog>
  </div>
</template>

<style scoped>
.task-recovery-list {
  container: recovery / inline-size;
}
.task-recovery-list,
.retry-task-dialog {
  overflow-wrap: anywhere;
}
.retry-content {
  grid-template-columns: minmax(0, 1fr);
}
@container recovery (min-width: 720px) {
  .task-recovery-row {
    grid-template-columns: minmax(0, 1fr) auto;
  }
}
</style>
