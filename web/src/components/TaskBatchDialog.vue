<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { Alert, AlertDescription } from './ui/alert'
import {
  AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from './ui/alert-dialog'
import { Badge } from './ui/badge'
import { Button } from './ui/button'
import { Progress } from './ui/progress'
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger,
} from './ui/dialog'
import BatchFailures from './BatchFailures.vue'
import { useSettingsOverlay } from './useSettingsOverlay'
import type { DocumentTaskBatch, TaskBatchAction, TaskBatchResult } from '../../electron/contracts'

const props = defineProps<{ generation: string; hasTasks: boolean }>()
const emit = defineEmits<{ changed: [] }>()
const api = window.shiliao?.tasks
const overlay = useSettingsOverlay()
const labels = {
  pause: '暂停批次', resume: '继续批次', recover: '批量恢复', retry_failed: '仅重试失败项', cancel: '取消批次',
} as const
const kinds = { ingest: '入库', reocr: '补 OCR', embed: '补向量' }
const open = ref(false)
const rows = ref<DocumentTaskBatch[]>([])
const offset = ref(0)
const total = ref(0)
const loading = ref(false)
const error = ref('')
const notice = ref('')
type Selection = { batch: DocumentTaskBatch; action: TaskBatchAction }
const selection = ref<Selection | null>(null)
const busy = ref<Selection | null>(null)
let request = 0
let timer = 0

function summary(row: DocumentTaskBatch) {
  return [
    `完成 ${row.done} / ${row.total} 篇`,
    row.running && `运行中 ${row.running}`,
    row.pending && `排队 ${row.pending}`,
    row.targets.resume.length && `暂停 ${row.targets.resume.length}`,
    row.interrupted && `中断 ${row.interrupted}`,
    row.targets.retry_failed.length && `失败或部分完成 ${row.targets.retry_failed.length}`,
    row.stopping && `停止中 ${row.stopping}`,
    row.cancelled && `已取消或移除 ${row.cancelled}`,
  ].filter(Boolean).join(' · ')
}
function describe(result: TaskBatchResult, number: number) {
  return [
    `批次 #${number} · ${labels[result.action]}，已受理 ${result.applied} 篇。`,
    result.skipped && `${result.skipped} 篇状态已变，已跳过。`,
    result.uncertain && `${result.uncertain} 篇远端结果未明，已跳过。请逐篇查看诊断。`,
    result.blocked && `${result.blocked} 篇无法恢复，请核对原件与任务快照。`,
  ].filter(Boolean).join(' ')
}
async function load(next = offset.value) {
  if (!api?.batches || !open.value || busy.value || selection.value) return
  const ticket = ++request
  loading.value = true
  try {
    const page = await api.batches(props.generation, next)
    if (ticket !== request || page.generation !== props.generation) return
    if (next && !page.rows.length) return await load(0)
    rows.value = page.rows
    total.value = page.total
    offset.value = page.offset
    error.value = ''
  } catch (exc) {
    if (ticket === request) error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (ticket === request) loading.value = false
  }
}
function toggle(value: boolean) {
  if (busy.value || selection.value) return
  open.value = value
  request++
  loading.value = false
  rows.value = []
  offset.value = total.value = 0
  notice.value = error.value = ''
  window.clearInterval(timer)
  if (value) {
    void load(0)
    timer = window.setInterval(() => {
      if (!document.hidden && !loading.value && !error.value &&
          rows.value.some(row => row.running || row.pending || row.stopping)) void load()
    }, 3000)
  }
}
function choose(batch: DocumentTaskBatch, action: TaskBatchAction) {
  if (busy.value || selection.value || !batch.targets[action].length) return
  request++
  loading.value = false
  if (action === 'pause' || action === 'resume') void apply({ batch, action })
  else selection.value = { batch, action }
}
async function apply(chosen: Selection) {
  if (busy.value || !api?.batch) return
  const ticket = ++request
  const { batch, action } = chosen
  const confirmed = !!selection.value
  busy.value = chosen
  selection.value = null
  notice.value = error.value = ''
  try {
    const result = await api.batch(props.generation, batch.submission_id, action, [...batch.targets[action]], confirmed)
    if (ticket !== request || result.generation !== props.generation) return
    notice.value = describe(result, batch.number)
    emit('changed')
  } catch (exc) {
    if (ticket === request) error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (ticket === request) {
      busy.value = null
      if (!error.value) await load()
    }
  }
}
watch(open, value => overlay('task-batches', value), { flush: 'sync' })
watch(() => props.generation, () => {
  busy.value = selection.value = null
  toggle(false)
})
onBeforeUnmount(() => {
  request++
  window.clearInterval(timer)
})
</script>

<template>
  <Dialog v-if="api?.batches && api.batch" :open="open" @update:open="toggle">
    <DialogTrigger v-if="hasTasks || open" as-child>
      <Button variant="outline" size="sm">管理批次</Button>
    </DialogTrigger>
    <DialogContent class="import-modern flex max-w-2xl flex-col text-sm leading-6" :show-close-button="!busy">
      <DialogHeader class="gap-2 pr-8">
        <DialogTitle>管理任务批次</DialogTitle>
        <DialogDescription>按提交批次跨页操作，不受列表筛选影响。暂停在当前处理步骤结束后生效。</DialogDescription>
      </DialogHeader>
      <div class="grid min-h-0 min-w-0 gap-4 overflow-y-auto">
        <Alert v-if="error" variant="destructive" role="alert">
          <AlertDescription class="wrap-anywhere">{{ error }} 请刷新后核对任务状态。</AlertDescription>
        </Alert>
        <p v-if="busy" role="status">正在处理批次 #{{ busy.batch.number }}，请稍候…</p>
        <p v-else-if="notice" class="wrap-anywhere" role="status">{{ notice }}</p>
        <p v-if="!rows.length && !error" class="text-muted-foreground">
          {{ loading ? '正在读取批次…' : '暂无待处理批次。没有批次编号的旧任务可逐篇处理。' }}
        </p>
        <section
          v-for="row in rows" :key="row.submission_id" :aria-label="'批次 #' + row.number"
          class="grid min-w-0 gap-2 border-t border-border pt-4"
        >
          <div class="flex min-w-0 items-start gap-2">
            <Badge variant="secondary">{{ kinds[row.kind] }} #{{ row.number }}</Badge>
            <h3 class="min-w-0 font-medium wrap-anywhere">{{ row.title }}{{ row.total > 1 ? ' 等' : '' }}</h3>
          </div>
          <p class="tabular-nums text-muted-foreground">{{ summary(row) }}</p>
          <Progress
            v-if="row.total"
            class="h-2"
            :model-value="100 * row.done / row.total"
            :aria-label="'批次 #' + row.number + ' 已完成文献'"
            :aria-valuetext="row.done + ' / ' + row.total + ' 篇'"
          />
          <p v-if="row.service_paused" class="text-warning">
            服务异常，{{ row.service_paused }} 篇已暂停。请核对权限、配额和网络后继续。
          </p>
          <BatchFailures
            :generation="generation" :number="row.number"
            :submission-id="row.submission_id" :count="row.targets.retry_failed.length"
          />
          <div class="flex min-w-0 flex-wrap gap-2">
            <Button
              v-for="(label, action) in labels" :key="action" size="sm"
              :variant="action === 'cancel' ? 'ghost' : 'outline'"
              :class="{ 'text-destructive': action === 'cancel' }"
              :disabled="!!busy || !!error || !row.targets[action].length"
              @click="choose(row, action)"
            >{{ label }}</Button>
          </div>
        </section>
      </div>
      <DialogFooter class="flex-wrap items-center gap-2">
        <template v-if="total > 10">
          <span class="mr-auto tabular-nums">{{ offset + 1 }}–{{ offset + rows.length }} / {{ total }} 批</span>
          <Button variant="outline" :disabled="!!busy || loading || !offset" @click="load(offset - 10)">上一页</Button>
          <Button variant="outline" :disabled="!!busy || loading || offset + rows.length >= total" @click="load(offset + 10)">下一页</Button>
        </template>
        <Button variant="outline" :disabled="!!busy || loading" @click="load()">刷新批次</Button>
        <Button variant="outline" :disabled="!!busy" @click="toggle(false)">关闭</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
  <AlertDialog :open="!!selection" @update:open="!$event && (selection = null)">
    <AlertDialogContent v-if="selection" class="import-modern">
      <AlertDialogHeader class="gap-2">
        <AlertDialogTitle>{{ labels[selection.action] }}？</AlertDialogTitle>
        <AlertDialogDescription class="wrap-anywhere">
          批次 #{{ selection.batch.number }} · {{ selection.batch.title }}{{ selection.batch.total > 1 ? ' 等' : '' }}。
          <template v-if="selection.action === 'cancel'">
            停止本批 {{ selection.batch.targets.cancel.length }} 篇进行中、排队、暂停或中断任务的后续处理。
            已保存的正文、向量和历史会保留。已提交的远端任务可能继续运行和计费。
          </template>
          <template v-else>
            将核对 {{ selection.batch.targets[selection.action].length }} 篇{{ selection.action === 'recover' ? '中断、失败或部分完成' : '失败或部分完成' }}的任务，
            只处理原范围内未完成的部分。
            <template v-if="selection.batch.models.length">
              沿用原任务的模型与设置（{{ selection.batch.models.join('、') }}），可能产生费用。
              {{ selection.action === 'recover' ? '已有远端编号的任务优先续查，提交结果未知的分片需逐篇核对。' : '远端结果未明的任务会跳过。' }}
            </template>
          </template>
        </AlertDialogDescription>
      </AlertDialogHeader>
      <AlertDialogFooter>
        <AlertDialogCancel>返回</AlertDialogCancel>
        <Button :variant="selection.action === 'cancel' ? 'destructive' : 'default'" @click="apply(selection)">
          确认{{ labels[selection.action] }}
        </Button>
      </AlertDialogFooter>
    </AlertDialogContent>
  </AlertDialog>
</template>
