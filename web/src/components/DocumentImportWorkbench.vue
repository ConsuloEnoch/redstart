<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { FilePlus2, FolderOpen, LoaderCircle } from '@lucide/vue'
import { Button } from './ui/button'
import { Card } from './ui/card'
import { Checkbox } from './ui/checkbox'
import { Input } from './ui/input'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from './ui/dialog'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from './ui/select'
import { TooltipProvider } from './ui/tooltip'
import IngestionSettings from './IngestionSettings.vue'
import TaskProgressList from './TaskProgressList.vue'
import { collectSources, reviewSources, waitForPlan, type ImportBatch } from './directImport'
import { useImportDraft } from './useImportDraft'
import { useSettingsOverlay } from './useSettingsOverlay'
import { estimatedCost, estimatedDuration } from '../domain/ocrUsage'
import { useDocumentManagementStore } from '../stores/documentManagement'
import { useWorkbenchStore } from '../stores/workbench'
import type { ImportProblem, PendingSubmission } from '../stores/importSession'
import type { ImportAssignment, ImportReview, ImportSubmission, OcrEstimate, PathGrant, TaskSnapshot } from '../../electron/contracts'

const props = defineProps<{ task: TaskSnapshot; connected: boolean }>()
const emit = defineEmits<{ snapshot: [TaskSnapshot]; panel: [] }>()
const { session, library, ingestion, engine, models, processing } = useImportDraft()
const workbench = useWorkbenchStore()
const management = useDocumentManagementStore()
const overlay = useSettingsOverlay()
const folderModes = {
  by_file: '每文件一篇',
  by_subfolder: '按直接子目录分篇',
  single_doc: '整目录合并',
} as const

const phase = ref<'idle' | 'choosing' | 'checking' | 'submitting' | 'confirming'>('idle')
const busy = computed(() => phase.value !== 'idle')
const initialized = ref(false)
const estimateFirst = ref(false)
const unitPrice = ref('')
const usagePreview = shallowRef<{ request: PendingSubmission; usage: OcrEstimate; space: ImportReview['space'] }>()
const unavailable = computed(() => busy.value || !!usagePreview.value || !props.connected || session.defaultsLoading || !initialized.value)
const dragOver = ref(false)
const sourceBar = ref<HTMLElement>()
const notice = ref('')
const problems = shallowRef<ImportProblem[]>([])
const pending = shallowRef<PendingSubmission>()
const dialogOpen = ref(false)
const message = ref('')
const accepted = ref(0)
const acceptedSources = shallowRef<string[]>([])
const rejectedCount = computed(() => problems.value.filter(item => !item.excluded).length)
const uncertain = computed(() => pending.value && session.pending.some(item => !item.resolved && item.id === pending.value?.id))
const needsChoice = computed(() => problems.value.some(item => item.mixed))
const bodySource = ref<'ocr' | 'text'>()
let batch: ImportBatch | undefined
let check: AbortController | undefined
let preflightId = ''
let noticeTimer = 0
let disposed = false
let opener: HTMLElement | null = null

function current(generation: string) {
  return !disposed && library.value.generation === generation && session.generation === generation
}

async function initialize() {
  const generation = library.value.generation
  initialized.value = false
  session.forLibrary(generation)
  await Promise.all([session.loadDefaults(), models.reload()])
  if (!current(generation)) return
  initialized.value = true
  // Returning to this page must not block a new import or reopen a dismissed dialog.
  for (const request of session.pending) {
    if (!current(generation)) return
    if (!request.resolved) await queryReceipt(request, true)
  }
}

function clearFeedback() {
  usagePreview.value = undefined
  window.clearTimeout(noticeTimer)
  notice.value = ''
  dialogOpen.value = false
  problems.value = []
  pending.value = undefined
  batch = undefined
  bodySource.value = undefined
  accepted.value = 0
  acceptedSources.value = []
  message.value = ''
}

function closeFeedback() {
  clearFeedback()
  void nextTick(() => {
    if (opener?.isConnected) opener.focus()
    else sourceBar.value?.querySelector('button')?.focus()
  })
}

function showProblem(error: unknown) {
  message.value = error instanceof Error ? error.message : String(error)
  dialogOpen.value = true
}

function openDocument(documentId: number) {
  management.catalogueTarget = { generation: library.value.generation, id: documentId }
  clearFeedback()
  workbench.activeNav = 'catalogue'
}

function applyReceipt(request: PendingSubmission, receipt: ImportSubmission) {
  if (receipt.submission_id !== request.id) throw new Error('导入回执与本次请求不匹配。')
  if (!session.pending.some(item => !item.resolved && item.id === request.id)) return
  const titles = new Map(request.assignments.map(row => [row.id, request.sourceLabels?.[row.id] || row.title]))
  const admitted = [...(request.acceptedSources || [])]
  if (request.sourceLabels && Object.keys(request.sourceLabels).length) {
    for (const id of receipt.accepted_ids) admitted.push(titles.get(id) || '所选资料')
  }
  const issues = [
    ...request.problems,
    ...receipt.rejected.map(row => ({ title: titles.get(row.id) || '所选资料', reason: row.reason })),
  ]
  const count = request.accepted + receipt.accepted_count
  const active = current(request.generation) && pending.value?.id === request.id
  const others = session.pending.filter(item => item.id !== request.id)
  // A late receipt must neither interrupt a new import nor hide rejected documents.
  session.pending = !active && issues.length
    ? [...others, { ...request, problems: issues, accepted: count, acceptedSources: admitted, resolved: true }]
    : others
  if (!current(request.generation)) return
  for (const task of receipt.tasks) emit('snapshot', task)
  if (!active) return
  pending.value = undefined
  accepted.value = count
  acceptedSources.value = admitted
  problems.value = issues
  message.value = ''
  dialogOpen.value = problems.value.length > 0
  if (!dialogOpen.value) {
    notice.value = `已加入 ${accepted.value} 篇`
    noticeTimer = window.setTimeout(() => { notice.value = '' }, 4000)
  }
}

async function resolveSubmission(request: PendingSubmission, retry = false) {
  if (busy.value || !current(request.generation)) return
  if (pending.value?.id !== request.id) clearFeedback()
  const { planId, generation, engine, processing } = request
  batch = { planId, generation, engine, processing, sourceLabels: request.sourceLabels }
  problems.value = request.problems
  accepted.value = request.accepted
  acceptedSources.value = request.acceptedSources || []
  if (request.resolved) {
    session.pending = session.pending.filter(item => item.id !== request.id)
    dialogOpen.value = true
    return
  }
  pending.value = request
  phase.value = 'confirming'
  try {
    if (retry) await submit(request)
    else await queryReceipt(request)
  } finally {
    if (current(request.generation)) phase.value = 'idle'
  }
}

async function queryReceipt(request: PendingSubmission, silent = false) {
  try {
    const receipt = await window.shiliao!.imports.submission?.(request.generation, request.id)
    if (receipt) {
      applyReceipt(request, receipt)
      return
    }
  } catch (error) {
    if (!silent && current(request.generation) && pending.value?.id === request.id) {
      message.value = error instanceof Error ? error.message : String(error)
    }
  }
  if (!silent && current(request.generation) && pending.value?.id === request.id && uncertain.value) {
    dialogOpen.value = true
  }
}

async function submit(request: PendingSubmission) {
  phase.value = 'submitting'
  pending.value = request
  if (!session.pending.some(item => item.id === request.id)) session.pending = [...session.pending, request]
  const { planId, generation, revision, assignments, engine, processing, id } = request
  try {
    const receipt = await window.shiliao!.imports.submit!(planId, generation, revision, assignments, engine, processing, id)
    applyReceipt(request, receipt)
  } catch (error) {
    if (!current(generation) || pending.value?.id !== id) return
    message.value = error instanceof Error ? error.message : String(error)
    await queryReceipt(request)
  }
}

async function processRows(job: ImportBatch, rows: ImportAssignment[], controller: AbortController) {
  const { request, errors, usage, space } = await reviewSources(job, rows, controller.signal)
  if (!current(job.generation) || controller.signal.aborted) return
  problems.value = [...problems.value, ...errors]
  if (!request) {
    dialogOpen.value = true
    return
  }
  const prepared = { ...request, problems: problems.value, accepted: accepted.value, acceptedSources: acceptedSources.value }
  if (estimateFirst.value) {
    if (!usage) throw new Error('当前宿主没有返回用量估算，本次未提交。')
    usagePreview.value = { request: prepared, usage, space }
  } else await submit(prepared)
}

async function submitEstimated() {
  const value = usagePreview.value
  if (!value || busy.value || !current(value.request.generation)) return
  usagePreview.value = undefined
  try {
    await submit(value.request)
  } finally {
    if (current(value.request.generation)) phase.value = 'idle'
  }
}

async function resolveMixedSources() {
  if (!batch || !bodySource.value || busy.value) return
  const rows = problems.value.flatMap(problem =>
    problem.mixed ? [{ ...problem.mixed, body_source: bodySource.value }] : [],
  )
  const original = batch
  const controller = new AbortController()
  check = controller
  phase.value = 'checking'
  dialogOpen.value = false
  problems.value = problems.value.filter(problem => !problem.mixed)
  bodySource.value = undefined
  try {
    await processRows(original, rows, controller)
  } catch (error) {
    if (current(original.generation) && !controller.signal.aborted) showProblem(error)
  } finally {
    if (check === controller) {
      check = undefined
      phase.value = 'idle'
    }
  }
}

function cancelCheck() {
  check?.abort()
  check = undefined
  if (preflightId) void window.shiliao!.tasks.cancel(preflightId).catch(() => {})
  preflightId = ''
  phase.value = 'idle'
  clearFeedback()
}

async function importSources(source: 'files' | 'directory' | File[]) {
  if (unavailable.value || dialogOpen.value) return
  opener = document.activeElement as HTMLElement | null
  clearFeedback()
  const generation = library.value.generation
  const api = window.shiliao!.imports
  const controller = new AbortController()
  const { signal } = controller
  check = controller
  phase.value = 'choosing'
  try {
    if (session.defaultsError) {
      await session.loadDefaults()
      if (session.defaultsError) throw new Error(session.defaultsError)
      signal.throwIfAborted()
    }
    const grants: PathGrant[] = Array.isArray(source) ? await api.drop(source) : await api.choose(source)
    if (!grants.length || signal.aborted || !current(generation)) return
    const unique = new Map(grants.map(grant => [grant.displayPath.toLowerCase(), grant.id]))
    const options = { ...processing(), remote_confirmed: true }
    const { parser, embedding } = options.ingestion
    if ([parser, embedding].some(role => role.enabled && role.model_id && !options.service_revisions[role.model_id])) {
      throw new Error('无法核对所选模型服务，请检查导入设置或关闭相应处理选项。')
    }
    const selectedEngine = engine.value
    phase.value = 'checking'
    const task = estimateFirst.value
      ? await api.preflight([...unique.values()], generation, undefined, session.folderMode, true)
      : await api.preflight([...unique.values()], generation, undefined, session.folderMode)
    if (signal.aborted || !current(generation)) {
      if (task.task_id && ['pending', 'running'].includes(task.state)) await window.shiliao!.tasks.cancel(task.task_id)
      return
    }
    emit('snapshot', task)
    preflightId = task.task_id || ''
    const plan = await waitForPlan(task, generation, signal)
    signal.throwIfAborted()
    preflightId = ''
    const { rows, sourceLabels, problems: skipped } = await collectSources(plan, generation, signal)
    signal.throwIfAborted()
    if (!current(generation)) return
    problems.value = skipped
    batch = { planId: plan.id, generation, engine: selectedEngine, processing: options, sourceLabels }
    await processRows(batch, rows, controller)
  } catch (error) {
    if (!signal.aborted && current(generation)) showProblem(error)
  } finally {
    if (check === controller) {
      preflightId = ''
      check = undefined
      phase.value = 'idle'
    }
  }
}

function drag(event: DragEvent) {
  if (!event.dataTransfer?.types.includes('Files')) return
  event.preventDefault()
  event.dataTransfer.dropEffect = unavailable.value ? 'none' : 'copy'
  dragOver.value = !unavailable.value
}
function drop(event: DragEvent) {
  dragOver.value = false
  if (!event.dataTransfer?.files.length) return
  event.preventDefault()
  void importSources(Array.from(event.dataTransfer.files))
}

watch(dialogOpen, open => overlay('import-issues', open))
watch(usagePreview, value => overlay('ocr-estimate', !!value))
watch(() => ingestion.value.parser.model_id, () => { unitPrice.value = '' })
watch(uncertain, (active, wasActive) => {
  if (wasActive && !active && pending.value) closeFeedback()
})
watch(() => library.value.generation, () => {
  unitPrice.value = ''
  cancelCheck()
  void initialize()
})
onMounted(initialize)
onBeforeUnmount(() => {
  disposed = true
  cancelCheck()
})
</script>

<template>
  <TooltipProvider>
    <div
      class="import-modern document-import min-w-0 text-sm leading-6 text-foreground"
      @dragover="drag"
      @dragleave="dragOver = false"
      @drop="drop"
    >
      <div class="document-import-layout">
        <section ref="sourceBar" class="document-import-list" aria-label="导入来源">
          <Card class="source-picker gap-4 p-6" :class="{ 'border-primary bg-accent': dragOver }">
            <div class="flex min-w-0 flex-wrap items-center gap-2">
              <Button :disabled="unavailable" @click="importSources('files')">
                <FilePlus2 class="size-4" aria-hidden="true" />导入文件
              </Button>
              <Button variant="outline" :disabled="unavailable" @click="importSources('directory')">
                <FolderOpen class="size-4" aria-hidden="true" />导入目录
              </Button>
              <label class="flex min-h-10 items-center gap-2 text-sm">
                <Checkbox v-model="estimateFirst" :disabled="unavailable" />
                {{ ingestion.embedding.enabled
                  ? ingestion.parser.enabled ? '提交前估算 OCR 和向量用量' : '提交前估算向量用量'
                  : '提交前估算 OCR 用量' }}
              </label>
              <template v-if="phase === 'checking'">
                <span role="status" class="inline-flex items-center gap-2">
                  <LoaderCircle class="size-4 animate-spin motion-reduce:animate-none" aria-hidden="true" />正在检查…
                </span>
                <Button variant="ghost" size="sm" @click="cancelCheck">停止检查</Button>
              </template>
              <span v-else-if="busy" role="status" class="text-muted-foreground">
                {{ phase === 'choosing' ? '正在选择…' : phase === 'confirming' ? '正在查询…' : '正在创建任务…' }}
              </span>
              <span v-else-if="notice" class="text-success" role="status">{{ notice }}</span>
              <span v-else class="text-xs text-muted-foreground">
              {{ estimateFirst ? '选择或拖入后，先核对用量再提交' : dragOver ? '松开后开始导入' : '选择或拖入后，按当前设置直接导入' }}
              </span>
              <Button v-if="!busy && acceptedSources.length" variant="link" size="sm" @click="dialogOpen = true">
                查看分篇结果
              </Button>
            </div>
            <p v-if="!connected || session.defaultsError" role="alert" class="wrap-anywhere text-destructive">
              {{ !connected ? '等待连接桌面服务。' : session.defaultsError }}
            </p>
            <div v-if="!busy && session.pending.length" class="flex flex-wrap items-center gap-2" role="status">
              <Button v-for="item in session.pending" :key="item.id" variant="link" size="sm" class="min-w-0 max-w-full" @click="resolveSubmission(item)">
                <span class="truncate">{{ item.assignments[0]?.title }}</span> · {{ item.resolved ? '查看未导入项' : '查询导入结果' }}
              </Button>
            </div>
          </Card>
        </section>

        <aside class="document-import-settings" aria-label="入库业务设置">
          <Card class="settings-card gap-4 p-6">
            <h2 class="text-base font-semibold">导入设置</h2>
            <div class="flex flex-wrap items-center justify-between gap-2">
              <span>目录拆篇</span>
              <Select
                v-model="session.folderMode" :disabled="unavailable"
                @update:open="overlay('folder-mode', $event)"
              >
                <SelectTrigger size="sm" class="max-w-full" aria-label="目录拆篇方式"><SelectValue /></SelectTrigger>
                <SelectContent class="import-modern">
                  <SelectItem v-for="(label, key) in folderModes" :key="key" :value="key">{{ label }}</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <p v-if="session.defaultsLoading" class="text-xs text-muted-foreground" role="status">正在读取本库设置…</p>
            <IngestionSettings
              v-model="ingestion"
              modern
              :disabled="unavailable"
              @manage="workbench.activeNav = 'settings'"
            />
            <p v-if="models.error" class="wrap-anywhere text-destructive" role="alert">{{ models.error }}</p>
          </Card>
        </aside>

        <div class="document-import-tasks min-w-0">
          <TaskProgressList
            :task="task" :generation="library.value.generation" :ingestion="ingestion"
            modern @snapshot="emit('snapshot', $event)"
          />
        </div>
      </div>
      <Dialog :open="!!usagePreview" @update:open="!$event && closeFeedback()">
        <DialogContent v-if="usagePreview" class="import-modern flex min-w-0 max-w-lg flex-col">
          <DialogHeader class="shrink-0 gap-2 pr-8">
            <DialogTitle>核对导入用量</DialogTitle>
            <DialogDescription>尚未提交。按所选页和本地可提取的正文估算，试算不会调用模型。</DialogDescription>
          </DialogHeader>
          <div class="-mx-2 grid min-h-0 gap-4 overflow-y-auto px-2 text-sm leading-6 tabular-nums wrap-anywhere">
            <p>可导入 {{ usagePreview.request.assignments.length }} 篇 · {{ usagePreview.usage.model || '本次无需云端 OCR' }}</p>
            <p v-if="problems.length" class="text-warning">另有 {{ problems.length }} 项未纳入估算，提交后可逐项核对。</p>
            <p v-if="usagePreview.usage.model || !usagePreview.usage.embedding">
              选中 {{ usagePreview.usage.selected }} 页，其中 {{ usagePreview.usage.local }} 页可用本地文字。
              预计发送 {{ usagePreview.usage.planned }} 页，约 {{ usagePreview.usage.fragments }} 片。
            </p>
            <div v-if="usagePreview.usage.embedding" class="grid min-w-0 gap-2" aria-label="向量用量估算">
              <p class="font-medium">文本向量 · {{ usagePreview.usage.embedding.model }} · {{ usagePreview.usage.embedding.dimension }} 维</p>
              <p>
                可用正文 {{ usagePreview.usage.embedding.eligible_pages }} 页，跳过空白 {{ usagePreview.usage.embedding.skipped_empty }} 页。
                含重叠约 {{ usagePreview.usage.embedding.characters.toLocaleString() }} 字符，
                预计 {{ usagePreview.usage.embedding.estimated_chunks }} 块、{{ usagePreview.usage.embedding.estimated_batches }} 批。
              </p>
              <p v-if="usagePreview.usage.embedding.unknown_pages" class="text-xs text-muted-foreground">
                另有 {{ usagePreview.usage.embedding.unknown_pages }} 页尚无可用正文，未计入向量估算。
                {{ usagePreview.usage.model ? '识别成功后会一并向量化。' : '本次未启用 OCR，可在识别后补向量。' }}
              </p>
              <p v-if="usagePreview.usage.embedding.budget_limited" class="text-xs text-muted-foreground">
                模型输入上限可能使文本进一步拆分，实际块数会有变化。
              </p>
            </div>
            <label v-if="usagePreview.usage.model || !usagePreview.usage.embedding" class="grid gap-2 font-medium">
              试算单价（元／页）
              <Input v-model="unitPrice" inputmode="decimal" placeholder="可选，按服务单价填写" />
            </label>
            <div class="grid gap-2 rounded-md bg-muted p-4">
              <template v-if="usagePreview.usage.model || !usagePreview.usage.embedding">
                <p>预计 OCR 费用 {{ estimatedCost(unitPrice, usagePreview.usage.planned) }}</p>
                <p>按历史样本估算处理时间 {{ estimatedDuration(usagePreview.usage.seconds) }}</p>
              </template>
              <p v-for="disk in usagePreview.space" :key="disk.volume" class="text-xs text-muted-foreground">
                {{ disk.volume }} · 预计需 {{ (disk.required_bytes / 1048576).toFixed(1) }} MiB，可用 {{ (disk.free_bytes / 1048576).toFixed(1) }} MiB
              </p>
            </div>
            <p class="text-xs text-muted-foreground">
              <template v-if="usagePreview.usage.embedding">向量字符数包含重叠正文，计费取决于实际输入和重试次数。</template>
              <template v-else>未计入向量化和重试费用。无单价或速度样本时显示未知。</template>
              取消已提交任务仍可能计费。
            </p>
          </div>
          <DialogFooter class="shrink-0 flex-wrap gap-2">
            <Button variant="outline" @click="closeFeedback">取消导入</Button>
            <Button :disabled="busy || !connected" @click="submitEstimated">提交所列文献</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog :open="dialogOpen" @update:open="!$event && closeFeedback()">
        <DialogContent class="import-modern flex min-w-0 flex-col gap-4">
          <DialogHeader class="shrink-0 pr-8">
            <DialogTitle>{{ uncertain ? '导入结果待确认' : !accepted ? '未能导入' : rejectedCount ? '部分文献未导入' : '目录导入结果' }}</DialogTitle>
            <DialogDescription v-if="uncertain">请先查询这次导入。重试会沿用原来的资料和设置。</DialogDescription>
            <DialogDescription v-else-if="accepted">{{ accepted }} 篇已加入任务{{ rejectedCount ? `，另有 ${rejectedCount} 篇未导入` : '' }}。</DialogDescription>
            <DialogDescription v-else>检查以下问题后，可重新选择文件或目录。</DialogDescription>
          </DialogHeader>
          <div class="grid min-h-0 gap-4 overflow-y-auto overscroll-contain text-sm leading-6">
            <p v-if="message" role="alert" class="wrap-anywhere text-destructive">{{ message }}</p>
            <div v-for="(problem, index) in problems" :key="index" class="grid min-w-0 gap-2">
              <strong class="wrap-anywhere font-medium">{{ problem.title }}</strong>
              <p class="wrap-anywhere whitespace-pre-line text-muted-foreground">{{ problem.reason }}</p>
              <Button v-if="problem.documentId" size="sm" variant="link" class="justify-self-start px-0" @click="openDocument(problem.documentId)">
                在全目查看
              </Button>
            </div>
            <div v-if="needsChoice && !uncertain" class="grid gap-2">
              <span>混合原件的正文来源</span>
              <Select v-model="bodySource" @update:open="overlay('mixed-source', $event)">
                <SelectTrigger aria-label="正文来源"><SelectValue placeholder="选择正文来源" /></SelectTrigger>
                <SelectContent class="import-modern">
                  <SelectItem value="text">已有文字稿</SelectItem>
                  <SelectItem value="ocr">使用 PDF 或图片</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div v-if="acceptedSources.length" class="grid min-w-0 gap-2">
              <strong class="font-medium">已加入任务</strong>
              <p class="wrap-anywhere whitespace-pre-line text-muted-foreground">{{ acceptedSources.join('\n') }}</p>
            </div>
          </div>
          <DialogFooter class="shrink-0 flex-wrap">
            <Button variant="outline" @click="closeFeedback">返回导入</Button>
            <template v-if="pending && uncertain">
              <Button variant="outline" :disabled="busy" @click="resolveSubmission(pending)">查询结果</Button>
              <Button :disabled="busy" @click="resolveSubmission(pending, true)">按原请求重试</Button>
            </template>
            <Button v-else-if="needsChoice" :disabled="busy || !bodySource" @click="resolveMixedSources">导入混合原件</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  </TooltipProvider>
</template>

<style scoped>
.document-import {
  container: document-import / inline-size;
}
.document-import-layout {
  display: grid;
  grid-template-areas: 'list' 'settings' 'tasks';
  grid-template-columns: minmax(0, 1fr);
  gap: 24px;
  align-items: start;
}
.document-import-list {
  grid-area: list;
  min-width: 0;
}
.document-import-settings {
  grid-area: settings;
  min-width: 0;
}
.document-import-tasks {
  grid-area: tasks;
}
@container document-import (width < 640px) {
  .source-picker, .settings-card {
    padding: 16px;
  }
}
@container document-import (min-width: 1080px) {
  .document-import-layout {
    grid-template-columns: minmax(0, 1fr) 352px;
    grid-template-areas: 'list settings' 'tasks settings';
    grid-template-rows: min-content 1fr;
  }
}
</style>
