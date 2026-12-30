<script setup lang="ts">
import { Card } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { Input } from '@/components/ui/input'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { Button } from '@/components/ui/button'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useImportDraft } from './useImportDraft'
import { FolderInput, FilePlus2, RefreshCw, FileText, X, ChevronDown, CircleCheck } from '@lucide/vue'
import type { ImportPlan, ImportEstimate, TaskSnapshot, PathGrant } from '../../electron/contracts'
import IngestionSettings from './IngestionSettings.vue'
import { ingestionError } from '../domain/ingestion'
import { useWorkbenchStore } from '../stores/workbench'
import TaskProgressList from './TaskProgressList.vue'
const props = defineProps<{ task: TaskSnapshot; connected: boolean }>()
const emit = defineEmits<{ snapshot: [TaskSnapshot]; panel: [] }>()
const {
  library,
  session,
  models,
  sources,
  plan,
  selected,
  ingestion,
  engine,
  requiredConfig,
  processing: snapshot,
} = useImportDraft()
const error = ref(''),
  busy = ref(false)
const showSources = ref(false)
watch(
  () => plan.value?.id,
  () => {
    showSources.value = false
  },
)
const dragOver = ref(false),
  estimate = ref<ImportEstimate | null>(null),
  estimating = ref(false),
  estimateError = ref('')
const selectedNeedsOCR = computed(
  () =>
    !!plan.value &&
    Object.keys(selected.value).some((id) => {
      const row = estimate.value?.rows.find((item) => item.id === id)
      return row?.needs_ocr ?? plan.value?.units.find((unit) => unit.id === id)?.needs_ocr ?? true
    }),
)
const processing = () => snapshot(selectedNeedsOCR.value)
const selectedDocuments = computed(
  () =>
    new Set(
      Object.values(selected.value)
        .map((title) => title.trim())
        .filter(Boolean),
    ).size,
)
const processingProblem = computed(() =>
  ingestionError(requiredConfig(selectedNeedsOCR.value), models.services),
)
const destinations = computed(() =>
  [
    selectedNeedsOCR.value && ingestion.value.parser.enabled && ingestion.value.parser.model_id,
    ingestion.value.embedding.enabled && ingestion.value.embedding.model_id,
  ]
    .filter(Boolean)
    .map((id) => models.services.find((service) => service.id === id))
    .filter((service) => !!service),
)
let estimateTimer = 0,
  estimateRequest = 0
let disposed = false
const active = computed(() => busy.value || !props.connected)
const pageEligible = computed(() => plan.value?.units.filter(allowed) || [])
const pageChecked = computed(
  () => pageEligible.value.length > 0 && pageEligible.value.every((unit) => unit.id in selected.value),
)
const pageMixed = computed(
  () => !pageChecked.value && pageEligible.value.some((unit) => unit.id in selected.value),
)
function togglePage() {
  if (pageChecked.value) {
    for (const unit of pageEligible.value) delete selected.value[unit.id]
  } else choosePage()
}
const selectedCount = computed(() => Object.keys(selected.value).length)
const estimateRows = computed(() => new Map(estimate.value?.rows.map((row) => [row.id, row]) || []))
const duration = (low: number, high: number) => {
  if (high < 1) return '不到 1 秒'
  const format = (seconds: number) =>
    seconds < 60
      ? `${Math.max(1, Math.ceil(seconds))} 秒`
      : seconds < 3600
        ? `${Math.ceil(seconds / 60)} 分钟`
        : `${(seconds / 3600).toFixed(1)} 小时`
  const first = format(low),
    last = format(Math.max(low, high))
  return first === last ? `约 ${last}` : `${first}–${last}`
}
const bytes = (size: number) =>
  size < 1024
    ? `${size} B`
    : size < 1048576
      ? `${(size / 1024).toFixed(1)} KiB`
      : `${(size / 1048576).toFixed(1)} MiB`
const api = () => {
  if (!window.shiliao) throw new Error('请使用 Electron 桌面入口。')
  return window.shiliao.imports
}
function report(exc: unknown) {
  error.value = exc instanceof Error ? exc.message : String(exc)
}
async function guarded(action: () => Promise<void>) {
  if (busy.value || !props.connected) return
  const generation = library.value.generation
  error.value = ''
  busy.value = true
  try {
    await action()
  } catch (exc) {
    if (!disposed && generation === library.value.generation) report(exc)
  } finally {
    busy.value = false
  }
}
function allowed(unit: ImportPlan['units'][number]) {
  return unit.files > 0 && (engine.value === 'store' || (!unit.unsupported && !unit.errors.length))
}
function choosePage() {
  for (const unit of plan.value?.units || [])
    if (allowed(unit) && !(unit.id in selected.value)) selected.value[unit.id] = unit.title
}
function replaceSources(next: PathGrant[]) {
  sources.value = next
  plan.value = null
  selected.value = {}
}
function addSources(grants: PathGrant[]) {
  if (!grants.length || disposed) return
  replaceSources([
    ...sources.value,
    ...grants.filter(
      (grant) =>
        !sources.value.some((old) => old.displayPath.toLowerCase() === grant.displayPath.toLowerCase()),
    ),
  ])
}
function sourceParent(source: PathGrant) {
  const path = source.displayPath.replace(/[\\/]+$/, '')
  const index = Math.max(path.lastIndexOf('\\'), path.lastIndexOf('/'))
  return index < 0
    ? source.displayPath
    : index === 0 || /^[A-Za-z]:$/.test(path.slice(0, index))
      ? path.slice(0, index + 1)
      : path.slice(0, index)
}
async function choose(mode: 'files' | 'directory') {
  await guarded(async () => {
    const generation = library.value.generation,
      grants = await api().choose(mode)
    if (generation === library.value.generation) addSources(grants)
  })
}
function fileDrag(event: DragEvent) {
  if (!event.dataTransfer?.types.includes('Files')) return
  event.preventDefault()
  event.dataTransfer.dropEffect = active.value ? 'none' : 'copy'
  dragOver.value = !active.value
}
function leaveDrop(event: DragEvent) {
  if (!(event.relatedTarget instanceof Node) || !(event.currentTarget as Node).contains(event.relatedTarget))
    dragOver.value = false
}
async function dropSources(event: DragEvent) {
  dragOver.value = false
  if (!event.dataTransfer?.files.length) return
  event.preventDefault()
  if (active.value) return
  const files = Array.from(event.dataTransfer.files)
  await guarded(async () => {
    const generation = library.value.generation,
      grants = await api().drop(files)
    if (generation === library.value.generation) addSources(grants)
  })
}
async function preflight() {
  await guarded(async () => {
    const generation = library.value.generation
    plan.value = null
    selected.value = {}
    const next = await api().preflight(
      sources.value.map((item) => item.id),
      generation,
    )
    if (generation !== library.value.generation) return
    session.pendingPreflightTaskId = next.task_id || ''
    emit('snapshot', next)
    await readPreflight()
  })
}
function applyPreflight(next: TaskSnapshot) {
  if (
    next.library_generation !== library.value.generation ||
    next.kind !== 'preflight' ||
    next.state !== 'done' ||
    !next.result?.plan
  )
    return
  const result = next.result.plan as ImportPlan
  if (result.generation === library.value.generation && result.id !== session.lastPreflightId) {
    session.lastPreflightId = result.id
    plan.value = result
    selected.value = {}
    choosePage()
  }
}
async function readPreflight() {
  const id = session.pendingPreflightTaskId
  const generation = library.value.generation
  if (!id || !window.shiliao?.tasks.snapshot) return
  while (!disposed && id === session.pendingPreflightTaskId && generation === library.value.generation) {
    const next = await window.shiliao.tasks.snapshot(id)
    if (disposed || session.pendingPreflightTaskId !== id || generation !== library.value.generation) return
    applyPreflight(next)
    if (['done', 'partial', 'failed', 'cancelled', 'interrupted'].includes(next.state)) {
      session.pendingPreflightTaskId = ''
      if (next.error) report(new Error(next.error))
      return
    }
    await new Promise((resolve) => window.setTimeout(resolve, 150))
  }
}
async function planPage(offset: number) {
  await guarded(async () => {
    const id = plan.value?.id
    if (!id) return
    const generation = library.value.generation
    const next = await api().plan(id, generation, offset)
    if (!disposed && generation === library.value.generation) plan.value = next
  })
}
async function start() {
  await guarded(async () => {
    if (!plan.value || !selectedCount.value) return
    const generation = library.value.generation
    const planId = plan.value.id
    const assignments = Object.entries(selected.value).map(([id, title]) => ({ id, title }))
    if (processingProblem.value) throw new Error(processingProblem.value)
    const next = await api().start(planId, generation, assignments, engine.value, {
      ...processing(),
      remote_confirmed: true,
    })
    if (generation !== library.value.generation || planId !== plan.value?.id) return
    emit('snapshot', next)
    plan.value = null
    selected.value = {}
    sources.value = []
  })
}
watch(
  () => props.task,
  (next) => applyPreflight(next),
  { immediate: true },
)
watch(
  () => library.value.generation,
  () => {
    session.forLibrary(library.value.generation)
    error.value = ''
    void Promise.all([models.reload(), session.loadDefaults()])
  },
)
onMounted(async () => {
  await Promise.all([models.reload(), session.loadDefaults()])
  if (session.pendingPreflightTaskId) void readPreflight().catch(report)
})
watch(
  [
    () => plan.value?.id,
    () => selected.value,
    () => engine.value,
    () => ingestion.value,
    () => models.services,
  ],
  () => {
    window.clearTimeout(estimateTimer)
    const ticket = ++estimateRequest
    estimate.value = null
    estimateError.value = ''
    estimating.value = false
    const current = plan.value
    if (!current || !selectedCount.value) return
    const generation = library.value.generation,
      assignments = Object.entries(selected.value).map(([id, title]) => ({ id, title })),
      chosenEngine = engine.value,
      selection = processing()
    estimating.value = true
    estimateTimer = window.setTimeout(async () => {
      try {
        const result = await api().estimate(current.id, generation, assignments, chosenEngine, selection)
        if (!disposed && ticket === estimateRequest && generation === library.value.generation)
          estimate.value = result
      } catch (exc) {
        if (!disposed && ticket === estimateRequest)
          estimateError.value = exc instanceof Error ? exc.message : String(exc)
      } finally {
        if (ticket === estimateRequest) estimating.value = false
      }
    }, 180)
  },
  { deep: true, immediate: true },
)
onBeforeUnmount(() => {
  disposed = true
  estimateRequest++
  window.clearTimeout(estimateTimer)
})
</script>
<template>
  <div class="import-workbench import-modern grid min-w-0 gap-4 text-sm leading-6">
    <p v-if="error || library.error" role="alert" class="wrap-anywhere text-destructive">
      {{ error || library.error }}
    </p>
    <div
      class="import-layout import-flow"
      :class="{ 'drop-active': dragOver }"
      @dragover="fileDrag"
      @dragleave="leaveDrop"
      @drop="dropSources"
    >
      <Card class="import-prepare gap-4 p-6" role="region" aria-label="导入清单">
        <header class="flex flex-wrap items-center justify-between gap-2">
          <h2 class="text-base font-semibold leading-6">导入清单</h2>
          <div class="flex min-w-0 flex-wrap items-center gap-2">
            <Button size="sm" variant="outline" :disabled="active" @click="choose('files')">
              <FilePlus2 class="size-4" aria-hidden="true" />选择文件…
            </Button>
            <Button size="sm" variant="outline" :disabled="active" @click="choose('directory')">
              <FolderInput class="size-4" aria-hidden="true" />选择目录…
            </Button>
            <Button size="sm" variant="outline" :disabled="active || !sources.length" @click="preflight">
              <RefreshCw class="size-4" aria-hidden="true" />{{ plan ? '刷新预检' : '开始预检' }}
            </Button>
            <TooltipProvider v-if="sources.length">
              <Tooltip>
                <TooltipTrigger as-child>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    :disabled="active"
                    aria-label="移除全部来源"
                    class="remove-source text-destructive hover:bg-destructive-soft"
                    @click="replaceSources([])"
                  >
                    <X class="size-4" aria-hidden="true" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>移除全部来源</TooltipContent>
              </Tooltip>
            </TooltipProvider>
          </div>
        </header>
        <div
          v-if="sources.length || plan"
          class="flex flex-wrap items-center gap-2 text-xs text-muted-foreground"
          role="status"
        >
          <span v-if="sources.length">{{ sources.length }} 个来源</span>
          <span v-if="plan" class="inline-flex items-center gap-2 text-success">
            <CircleCheck class="size-4" aria-hidden="true" />预检完成
          </span>
          <span v-else>{{ session.pendingPreflightTaskId ? '正在预检所选来源…' : '待预检' }}</span>
          <strong v-if="plan" class="text-foreground">已选 {{ selectedDocuments }} 部</strong>
          <span v-if="plan"
            >{{ plan.files }} 个文件 · 库内重复 {{ plan.duplicate }} · 不支持 {{ plan.unsupported }}</span
          >
        </div>
        <div
          v-else
          class="import-upload-zone grid min-h-40 content-center justify-items-center gap-2 rounded-lg border border-dashed border-input bg-muted p-4 text-center"
        >
          <FileText class="size-6 text-muted-foreground" aria-hidden="true" />
          <p>{{ dragOver ? '松开添加文件或目录' : '将文件或目录拖到这里，或选择来源' }}</p>
          <span class="text-xs text-muted-foreground">PDF · 图片 · TXT · Markdown · DOCX</span>
        </div>
        <Collapsible
          v-if="sources.length"
          :open="!plan || showSources"
          :class="{ 'import-sources-toggle': plan }"
          class="min-w-0"
          @update:open="showSources = $event"
        >
          <CollapsibleTrigger v-if="plan" as-child>
            <Button size="sm" variant="ghost"
              >管理来源（{{ sources.length }}）<ChevronDown
                class="size-4"
                :class="{ 'rotate-180': showSources }"
                aria-hidden="true"
            /></Button>
          </CollapsibleTrigger>
          <CollapsibleContent>
            <TooltipProvider>
              <ul class="source-list m-0 max-h-48 min-w-0 list-none divide-y overflow-auto p-0">
                <li v-for="source in sources" :key="source.id" class="flex min-w-0 items-center gap-2 py-2">
                  <div class="grid min-w-0 flex-1">
                    <strong class="source-name truncate font-medium" :title="source.name">{{
                      source.name
                    }}</strong>
                    <span
                      class="source-path truncate text-xs text-muted-foreground"
                      :title="source.displayPath"
                      >{{ sourceParent(source) }}</span
                    >
                  </div>
                  <Tooltip>
                    <TooltipTrigger as-child>
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        :disabled="active"
                        :aria-label="`移除 ${source.name}`"
                        class="remove-source text-destructive hover:bg-destructive-soft"
                        @click="replaceSources(sources.filter((item) => item.id !== source.id))"
                      >
                        <X class="size-4" aria-hidden="true" />
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent>移除此来源</TooltipContent>
                  </Tooltip>
                </li>
              </ul>
            </TooltipProvider>
          </CollapsibleContent>
        </Collapsible>
        <div v-if="plan" class="import-plan grid min-w-0 gap-4">
          <Table
            v-if="plan.units.length"
            class="import-table min-w-[720px] table-fixed text-xs leading-6"
            :container-attrs="{ class: 'import-table-scroll max-h-96 rounded-lg border' }"
          >
            <TableHeader class="sticky top-0 z-10 bg-muted">
              <TableRow>
                <TableHead class="text-xs w-12">
                  <Checkbox
                    aria-label="选择当前页待导入文献"
                    :model-value="pageMixed ? 'indeterminate' : pageChecked"
                    :disabled="active || !pageEligible.length"
                    @update:model-value="togglePage"
                  />
                </TableHead>
                <TableHead class="text-xs w-1/3">入库题名 / 归并</TableHead
                ><TableHead class="text-xs">文件 / 页</TableHead>
                <TableHead class="text-xs">预计处理时间</TableHead
                ><TableHead class="text-xs">检查结果</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              <TableRow
                v-for="unit in plan.units"
                :key="unit.id"
                :data-state="unit.id in selected ? 'selected' : undefined"
              >
                <TableCell class="text-xs">
                  <Checkbox
                    :aria-label="`导入 ${unit.title}`"
                    :model-value="unit.id in selected"
                    :disabled="active || !allowed(unit)"
                    @update:model-value="
                      (checked) => {
                        if (checked === true) selected[unit.id] = unit.title
                        else delete selected[unit.id]
                      }
                    "
                  />
                </TableCell>
                <TableCell class="text-xs">
                  <Input
                    :aria-label="`入库题名 ${unit.title}`"
                    :title="selected[unit.id] ?? unit.title"
                    class="h-8 px-2 py-0 text-xs"
                    :model-value="selected[unit.id] ?? unit.title"
                    :disabled="active || !(unit.id in selected)"
                    @update:model-value="
                      (value) => {
                        if (unit.id in selected) selected[unit.id] = String(value)
                      }
                    "
                  />
                  <span v-if="unit.existing_title" class="block text-warning">题名已存在，将归并到原文献</span>
                </TableCell>
                <TableCell class="text-xs whitespace-normal">
                  {{ unit.files }} / {{ unit.pages
                  }}<span class="block text-muted-foreground"
                    >{{ unit.formats.join(' · ') }} · {{ bytes(unit.bytes) }}</span
                  >
                </TableCell>
                <TableCell class="text-xs whitespace-normal">
                  <template v-if="!(unit.id in selected)">未选择</template>
                  <template v-else-if="estimating">计算中…</template>
                  <template v-else-if="estimate?.blocked">待配置</template>
                  <template v-else-if="estimateRows.get(unit.id)">
                    {{
                      duration(estimateRows.get(unit.id)!.min_seconds, estimateRows.get(unit.id)!.max_seconds)
                    }}
                    <span class="block text-muted-foreground">未校准 · 不含一次性加载</span>
                  </template>
                  <template v-else>待估算</template>
                </TableCell>
                <TableCell class="text-xs whitespace-normal">
                  <span v-if="unit.unsupported || unit.errors.length" class="text-destructive"
                    >{{ unit.unsupported }} 不支持 {{ unit.errors.join('；') }}</span
                  >
                  <span v-else
                    >{{ unit.duplicate }} 库内重复 ·
                    {{
                      (estimateRows.get(unit.id)?.needs_ocr ?? unit.needs_ocr)
                        ? '需视觉解析'
                        : '可直接入库／附件'
                    }}</span
                  >
                </TableCell>
              </TableRow>
            </TableBody>
          </Table>
          <p v-else class="text-muted-foreground">没有可导入的文献，请调整来源后重新预检。</p>
          <div
            v-if="plan.total_units"
            class="pagination flex flex-wrap items-center gap-2 text-xs tabular-nums"
          >
            <span
              >{{ plan.offset + 1 }}–{{ Math.min(plan.offset + 50, plan.total_units) }} /
              {{ plan.total_units }} 项</span
            >
            <Button
              size="sm"
              variant="outline"
              :disabled="active || !plan.offset"
              @click="planPage(plan.offset - 50)"
              >上一页</Button
            >
            <Button
              size="sm"
              variant="outline"
              :disabled="active || plan.offset + 50 >= plan.total_units"
              @click="planPage(plan.offset + 50)"
              >下一页</Button
            >
          </div>
        </div>
        <p class="text-xs text-muted-foreground">目录默认归并为一部，外部原件始终保留。</p>
      </Card>

      <aside class="import-sidebar grid min-w-0 gap-4">
        <Card class="import-summary gap-4 p-6" role="region" aria-label="导入摘要">
          <h2 class="text-base font-semibold leading-6">导入摘要</h2>
          <dl class="import-summary-grid m-0 grid min-w-0 gap-4 tabular-nums">
            <div>
              <dt>已选文献</dt>
              <dd>{{ estimate?.documents ?? selectedDocuments }} 部</dd>
            </div>
            <div>
              <dt>正文总页数</dt>
              <dd>{{ estimate?.pages ?? 0 }} 页</dd>
            </div>
            <div>
              <dt>预计新增原件</dt>
              <dd>{{ plan ? bytes(estimate?.new_bytes ?? plan.new_bytes) : '—' }}</dd>
            </div>
            <div>
              <dt>预计总时间</dt>
              <dd>
                {{
                  estimating
                    ? '计算中…'
                    : estimate?.min_seconds != null && estimate.max_seconds != null
                      ? duration(estimate.min_seconds, estimate.max_seconds)
                      : '待校准'
                }}
              </dd>
            </div>
          </dl>
          <div
            v-if="plan"
            class="import-estimate-summary grid min-w-0 gap-2 text-xs text-muted-foreground"
            aria-live="polite"
          >
            <span
              >已选 {{ estimate?.files ?? '—' }} 个文件 / {{ estimate?.documents ?? selectedDocuments }} 部文献
              / {{ estimate?.pages ?? '—' }} 页</span
            >
            <p v-if="estimateError || estimate?.blocked" class="text-destructive" role="alert">
              {{ estimateError || estimate?.blocked }}
            </p>
            <Collapsible v-if="estimate?.warnings?.length" v-slot="{ open }">
              <CollapsibleTrigger as-child>
                <Button variant="ghost" size="sm"
                  >估时说明（未校准）<ChevronDown
                    class="size-4"
                    :class="{ 'rotate-180': open }"
                    aria-hidden="true"
                /></Button>
              </CollapsibleTrigger>
              <CollapsibleContent
                ><p v-for="warning in estimate.warnings" :key="warning">{{ warning }}</p></CollapsibleContent
              >
            </Collapsible>
          </div>
          <p v-if="destinations.length" class="remote-processing-note">
            导入时向所选服务发送<template v-if="selectedNeedsOCR && ingestion.parser.enabled"
              >所选范围的原件分片或处理页图片{{ ingestion.embedding.enabled ? '，以及' : '' }}</template
            ><template v-if="ingestion.embedding.enabled">正文文本块</template>。未选页面不会发送。<small
              v-for="service in destinations"
              :key="service.id"
              >{{ service.model }} · {{ service.base_url }}</small
            >
          </p>
          <p v-if="processingProblem" class="text-destructive" role="alert">{{ processingProblem }}</p>
          <p v-if="models.error || session.defaultsError" class="text-destructive" role="alert">
            {{ models.error || session.defaultsError }}
          </p>
          <p class="text-xs text-muted-foreground">
            只处理勾选项，复制入库。加入任务后记住本库模型与参数，已提交任务沿用自己的快照。
          </p>
          <Button
            class="import-submit w-full"
            :disabled="
              active ||
              session.defaultsLoading ||
              !!session.defaultsError ||
              !!processingProblem ||
              !plan ||
              !selectedCount ||
              estimating ||
              !!estimate?.blocked ||
              !!estimateError
            "
            @click="start"
          >
            确认导入 {{ selectedDocuments }} 部
          </Button>
        </Card>
        <Card class="import-business-settings gap-4 p-6" role="region" aria-label="入库业务设置">
          <h2 class="text-base font-semibold leading-6">导入设置</h2>
          <p v-if="session.defaultsLoading" class="text-muted-foreground" role="status">
            正在读取本库上次确认的业务设置…
          </p>
          <IngestionSettings
            v-model="ingestion"
            :disabled="active || session.defaultsLoading"
            @manage="useWorkbenchStore().activeNav = 'settings'"
          />
        </Card>
      </aside>
      <TaskProgressList
        :task="task"
        :generation="library.value.generation"
        :ingestion="ingestion"
        @snapshot="emit('snapshot', $event)"
      />
    </div>
  </div>
</template>

<style scoped>
.import-workbench {
  container: import-workbench / inline-size;
  overflow-wrap: anywhere;
}
.import-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  grid-template-areas: 'prepare' 'summary' 'progress';
  align-items: start;
  gap: 16px;
  min-width: 0;
}
.import-prepare {
  grid-area: prepare;
}
.drop-active .import-prepare {
  outline: 2px dashed var(--primary);
  background: var(--info-soft);
}
.import-sidebar {
  grid-area: summary;
  grid-template-columns: minmax(0, 1fr);
}
.import-summary-grid {
  grid-template-columns: repeat(auto-fit, minmax(min(112px, 100%), 1fr));
}
.import-summary-grid dt {
  color: var(--muted-foreground);
  font-size: 12px;
}
.import-summary-grid dd {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
}
.import-plan {
  grid-template-columns: minmax(0, 1fr);
}
@container import-workbench (width >= 1080px) {
  .import-layout {
    grid-template-columns: minmax(0, 1fr) 352px;
    grid-template-areas: 'prepare summary' 'progress summary';
    grid-template-rows: max-content 1fr;
    gap: 24px;
  }
}
@container import-workbench (width < 640px) {
  .import-prepare,
  .import-summary,
  .import-business-settings {
    padding: 16px;
  }
}
</style>
