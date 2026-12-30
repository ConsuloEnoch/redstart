<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useId, watch } from 'vue'
import { AlertCircle, ArrowRightLeft, ChevronDown, DatabaseBackup, Info, RefreshCw, ShieldAlert, ShieldCheck, Trash2 } from '@lucide/vue'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import {
  AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { Field, FieldDescription, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Progress } from '@/components/ui/progress'
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group'
import { Separator } from '@/components/ui/separator'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { duration, size, stepAmount } from '../domain/maintenance'
import { suppressNativeViews } from '../nativeViews'
import { readerError as describe } from '../readerData'
import { useLibraryStore } from '../stores/library'
import LibraryIndexes from './LibraryIndexes.vue'
import type { TaskSnapshot } from '../../electron/contracts'

type Kind = 'restore' | 'migrate' | 'copy' | 'delete' | 'restore-archive'
type Grant = { id: string; displayPath: string }
type Snapshot = {
  name: string; relative: string; bytes: number; modified: number; kind: string
  schema?: number; verified?: boolean | null; note?: string; error?: string
  documents?: number; pages?: number; created?: string
}
type Inventory = { snapshots: Snapshot[]; count: number; recovery: Snapshot[] }
type Volume = { volume: string; required_bytes: number; free_bytes: number; enough: boolean; parts: Record<string, number> }
type Validation = {
  valid: boolean; schema_version?: number; target_schema?: number; pending_migrations?: number[]
  error?: string; checks?: Record<string, boolean | null>
}
type Preview = {
  token: string; path?: string; target?: string; targetKind?: string; preBackupDirectory?: string
  source?: string; destination?: string; archive?: string; bytes?: number; backupBytes?: number
  free?: number; entries?: number; validation?: Validation; space?: Volume[]
}
type Report = {
  ok: boolean; errors: string[]; warnings: string[]; checks: Record<string, unknown>
  not_checked: string[]; timings?: Record<string, number>
}

const props = defineProps<{ welcome?: boolean; hasCatalogue?: boolean }>()
const library = useLibraryStore()
const api = window.shiliao?.maintenance
const id = useId()
const reason = 'library-maintenance-' + id
const emptyInventory = (): Inventory => ({ snapshots: [], count: 0, recovery: [] })
const inventory = ref(emptyInventory())
const offset = ref(0)
const snapshotsOpen = ref(false)
const activeTab = ref<'health' | 'catalogue' | 'lifecycle'>('health')
const modal = ref<Kind | ''>('')
const restoreMode = ref<'new' | 'inplace'>('new')
const parent = ref<Grant | null>(null)
const source = ref<Grant | null>(null)
const destination = ref<Grant | null>(null)
const dirName = ref('')
const selected = ref('')
const note = ref('')
const preview = ref<Preview | null>(null)
const riskConfirmed = ref(false)
const report = ref<Report | null>(null)
const space = ref<Volume[]>([])
const statusBox = ref<HTMLElement | null>(null)
const validation = ref<Validation | null>(null)
const error = ref('')
const cancelledNotice = ref('')
const message = ref('')
const task = ref<TaskSnapshot | null>(null)
const busy = ref(false)
const terminal = new Set(['done', 'failed', 'partial', 'cancelled', 'interrupted'])
const running = computed(() => Boolean(task.value && !terminal.has(task.value.state)))
const waitingForInput = computed(() => busy.value || library.switchBlocked || running.value)
const pausedByCommit = computed(() => task.value?.phase === 'committing')
const detail = computed(() => task.value?.maintenance_detail)
const elapsed = ref(0)
const elapsedText = computed(() => duration(elapsed.value))
const progressValue = computed(() => {
  if (!task.value || !task.value.total || task.value.total <= 0) return null
  return Math.min(100, (task.value.completed / task.value.total) * 100)
})
const stepInfo = computed(() => stepAmount(detail.value))
const checkSeconds = computed(() => Object.values(report.value?.timings ?? {}).reduce((a, b) => a + b, 0))
watch(running, (active, _, onCleanup) => {
  if (!active) return
  const started = performance.now() - (detail.value?.elapsed ?? 0) * 1000
  const update = () => { elapsed.value = (performance.now() - started) / 1000 }
  update()
  const timer = window.setInterval(update, 1000)
  void nextTick(() => statusBox.value?.scrollIntoView?.({ block: 'nearest' }))
  onCleanup(() => window.clearInterval(timer))
})
const requiresRiskCheck = computed(() => {
  if (!preview.value) return false
  return modal.value === 'delete' || modal.value === 'migrate' ||
    (modal.value === 'restore' && preview.value.targetKind === 'library')
})
const computedTargetPath = computed(() => {
  if (!parent.value) return ''
  const base = parent.value.displayPath.replace(/[\\/]+$/, '')
  if (modal.value === 'restore' && restoreMode.value === 'inplace') return base
  const name = dirName.value.trim()
  return name ? `${base}/${name}` : base
})
const canFallbackNewDir = computed(() =>
  modal.value === 'restore' && restoreMode.value === 'inplace' &&
  /备份|原件|pre_restore|空间/i.test(error.value),
)
const canPrepare = computed(() => {
  if (!modal.value || waitingForInput.value) return false
  if (modal.value === 'delete') return !!destination.value
  if (modal.value === 'restore') {
    if (!source.value && !selected.value) return false
    if (!parent.value) return false
    if (restoreMode.value === 'new' && !dirName.value.trim()) return false
    return true
  }
  if (modal.value === 'restore-archive' && !source.value) return false
  return !!parent.value
})
const names: Record<Kind, string> = {
  restore: '从完整快照恢复', migrate: '迁移资料库', copy: '复制为独立研究库',
  delete: '归档并删除资料库', 'restore-archive': '还原本机归档',
}
const guidance: Record<Kind, string> = {
  restore: '先校验快照。恢复到已有资料库将替换其内容，程序会先创建并验证恢复前备份。',
  migrate: '迁移保留资料库身份。目标通过验证后，程序将移除原目录。',
  copy: '副本拥有独立的资料库身份，不继承原库的凭据和 Zotero 关联。',
  delete: '归档包含原件、导出、历史备份和库内自放资料。归档验证通过后将删除源目录，仅原 Windows 用户可解封。',
  'restore-archive': '由原 Windows 用户在本机解封，归档文件将保留。',
}
const validationText: Record<string, string> = {
  archive_intact: '归档与数据库完整性', originals_match: '登记原件与入库摘要', restorable: '当前程序可恢复',
}
const skippedText: Record<string, string> = {
  original_sha256: '原件内容摘要', fts_consistency: '全文词项',
  duplicate_consume: '待导入文件查重', backup_contents: '最近快照内容',
  full_btree_quick_check: '数据库全页检查', full_table_fk_scan: '大表逐行外键扫描',
}
const dateFormat = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short' })
let disposed = false
let unsubscribe: (() => void) | undefined
let waiting = ''
let openingGeneration = ''
let opener: HTMLElement | null = null
let latestLoad = 0

async function load(nextOffset = offset.value) {
  if (!api || props.welcome) return
  const generation = library.value.generation
  const ticket = ++latestLoad
  try {
    const result = await api.request<Inventory>(generation, 'list', { offset: nextOffset })
    if (disposed || library.value.generation !== generation || ticket !== latestLoad) return
    inventory.value = result
    offset.value = nextOffset
  } catch (e) {
    if (!disposed && generation === library.value.generation && ticket === latestLoad) error.value = describe(e)
  }
}

async function run(fn: () => Promise<void>) {
  if (busy.value || disposed) return
  const generation = library.value.generation
  busy.value = true
  error.value = ''
  cancelledNotice.value = ''
  try {
    await fn()
  } catch (e) {
    if (generation === library.value.generation) error.value = describe(e)
  } finally {
    busy.value = false
  }
}

function changed(snapshot: TaskSnapshot, restore = false) {
  if (disposed || !task.value || snapshot.task_id !== task.value.task_id ||
    snapshot.session_id !== task.value.session_id || snapshot.sequence < task.value.sequence ||
    terminal.has(task.value.state)) return
  task.value = snapshot
  if (!terminal.has(snapshot.state)) return
  if (!restore) library.acceptTask(snapshot)
  if (snapshot.state === 'cancelled') {
    if (waiting === 'confirm') clearPreview()
    cancelledNotice.value = waiting === 'index-write'
      ? '索引维护已取消。已完成的索引和分词批次保留，请重新检查索引后继续。'
      : '已取消操作，源资料库未被修改，暂存目录已清理。'
    error.value = ''
    return
  }
  if (snapshot.state !== 'done') {
    if (waiting === 'confirm') clearPreview()
    error.value = (snapshot.error || snapshot.message) + (waiting === 'index-write' ? ' 请重新检查索引后重试。' : '')
    return
  }
  const result = snapshot.result ?? {}
  if (waiting === 'doctor') report.value = result.report as Report
  else if (waiting === 'index-write') {
    message.value = result.indexMessage
    report.value = null
  } else if (waiting === 'index-check') {
    if (result.ftsValid) message.value = '全文索引与分词内容一致。'
    else error.value = '全文索引校验未通过，请备份后重建全文索引。'
  }
  else if (waiting === 'backup-space') space.value = result.space ?? []
  else if (waiting === 'backup') {
    space.value = []
    message.value = '快照已创建并验证'
    void load(0)
  } else if (waiting === 'verify') {
    validation.value = result.validation as Validation
    void load()
  } else if (waiting === 'prepare-restore') {
    validation.value = result.validation as Validation
    preview.value = result.token ? result as unknown as Preview : null
    riskConfirmed.value = false
  } else if (waiting === 'prepare-lifecycle') {
    preview.value = result as unknown as Preview
    riskConfirmed.value = false
  } else if (waiting === 'confirm') {
    if (!result.library) message.value = [result.warning || '操作已完成', result.path].filter(Boolean).join(' · ')
    modal.value = ''
    clearPreview()
  }
}

async function start(operation: string, args: Record<string, unknown> = {}) {
  if (!api || waitingForInput.value) return
  await run(async () => {
    waiting = operation
    message.value = ''
    cancelledNotice.value = ''
    const generation = modal.value ? openingGeneration : library.value.generation
    let accepted: TaskSnapshot
    try {
      accepted = await api.request<TaskSnapshot>(generation, operation === 'index-write' ? 'confirm' : operation, args)
    } catch (e) {
      if (operation === 'confirm') clearPreview()
      throw e
    }
    if (disposed || (generation !== library.value.generation && operation !== 'confirm')) return
    task.value = { ...accepted, state: 'pending', sequence: -1 }
    if (!terminal.has(accepted.state)) library.acceptTask(accepted)
    changed(accepted)
    if (accepted.task_id && running.value) {
      changed(await window.shiliao!.tasks.snapshot(accepted.task_id))
    }
  })
}

function clearPreview() {
  preview.value = null
  validation.value = null
  riskConfirmed.value = false
}
function show(kind: Kind, row?: Snapshot) {
  opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
  error.value = ''
  cancelledNotice.value = ''
  clearPreview()
  openingGeneration = library.value.generation
  modal.value = kind
  restoreMode.value = 'new'
  parent.value = source.value = destination.value = null
  selected.value = row?.relative ?? ''
  const current = library.value.name || '资料库'
  dirName.value = { restore: '恢复的资料库', copy: current + '副本', migrate: current, 'restore-archive': '还原的资料库', delete: '' }[kind]
}
function switchRestoreToNewDir() {
  restoreMode.value = 'new'
  dirName.value = '恢复的资料库'
  error.value = ''
  cancelledNotice.value = ''
  clearPreview()
}
function close() {
  if (busy.value || running.value) return
  modal.value = ''
  error.value = ''
  cancelledNotice.value = ''
  clearPreview()
}
function restoreFocus(event: Event) {
  event.preventDefault()
  void nextTick(() => {
    if (opener?.isConnected) opener.focus()
    opener = null
  })
}
function pick(kind: 'snapshot' | 'archive' | 'parent' | 'archive-output') {
  return run(async () => {
    const grant = await api?.pick(kind)
    if (!grant || !modal.value || openingGeneration !== library.value.generation) return
    clearPreview()
    if (kind === 'parent') parent.value = grant
    else if (kind === 'archive-output') destination.value = grant
    else {
      source.value = grant
      selected.value = ''
    }
  })
}
async function verify(row?: Snapshot) {
  validation.value = null
  if (row) return start('verify', { relative: row.relative })
  const generation = library.value.generation
  let grant: Grant | null = null
  await run(async () => { grant = await api?.pick('snapshot') ?? null })
  if (grant && !disposed && generation === library.value.generation) await start('verify', { snapshot: (grant as Grant).id })
}
function prepare() {
  if (!canPrepare.value) return
  clearPreview()
  if (modal.value === 'restore') {
    const snapshot = source.value ? { snapshot: source.value.id } : { relative: selected.value }
    const name = restoreMode.value === 'inplace' ? '' : dirName.value.trim()
    return start('prepare-restore', { ...snapshot, parent: parent.value?.id, name })
  }
  return start('prepare-lifecycle', {
    kind: modal.value, parent: parent.value?.id, name: dirName.value,
    destination: destination.value?.id, archive: source.value?.id,
  })
}
function confirm() {
  if (preview.value?.token && (!requiresRiskCheck.value || riskConfirmed.value)) {
    void start('confirm', { token: preview.value.token, confirmed: true })
  }
}
function check(deep: boolean) {
  report.value = null
  void start('doctor', { deep })
}
function stop() {
  const taskId = task.value?.task_id
  if (taskId) void run(async () => changed(await window.shiliao!.tasks.cancel(taskId)))
}
onMounted(() => {
  if (!api) return
  unsubscribe = window.shiliao!.tasks.onChanged(changed)
  const last = library.maintenanceTask
  if (!props.welcome && last?.task_id && last.library_generation === library.value.generation &&
      ['library-doctor', 'library-index-status', 'library-index-check', 'library-index-optimize', 'library-index-rebuild'].includes(last.kind ?? '')) {
    waiting = ['library-index-optimize', 'library-index-rebuild'].includes(last.kind!)
      ? 'index-write' : last.kind!.slice('library-'.length)
    task.value = { ...last, sequence: -1, state: 'pending' }
    changed(last, true)
  }
  void load()
})
watch(() => library.maintenanceTask, snapshot => {
  if (snapshot && snapshot.sequence !== task.value?.sequence) changed(snapshot)
})
watch(modal, value => suppressNativeViews(Boolean(value), reason), { flush: 'sync' })
watch(() => library.value.generation, () => {
  if (waiting !== 'confirm' || !modal.value) {
    modal.value = ''
    task.value = null
    clearPreview()
  }
  report.value = null
  inventory.value = emptyInventory()
  space.value = []
  snapshotsOpen.value = false
  note.value = message.value = error.value = cancelledNotice.value = ''
  void load(0)
})
onBeforeUnmount(() => {
  disposed = true
  unsubscribe?.()
  suppressNativeViews(false, reason)
})
</script>

<template>
  <TooltipProvider :delay-duration="300">
    <section v-if="api" class="grid min-w-0 gap-4 wrap-anywhere" :aria-label="welcome ? '从备份打开资料库' : '资料库维护'">
      <Card v-if="welcome" class="gap-4">
        <CardHeader>
          <h2 class="flex items-center gap-2 text-base font-semibold">
            <DatabaseBackup class="size-6 shrink-0 text-muted-foreground" aria-hidden="true" />从备份打开资料库
          </h2>
        </CardHeader>
        <CardContent class="flex flex-wrap gap-2">
          <Button variant="outline" :disabled="waitingForInput" @click="show('restore')">从完整快照恢复</Button>
          <Button variant="outline" :disabled="waitingForInput" @click="show('restore-archive')">还原本机归档</Button>
        </CardContent>
      </Card>

      <template v-else>
        <Alert v-if="error && !modal" variant="destructive">
          <AlertCircle aria-hidden="true" /><AlertDescription>{{ error }}</AlertDescription>
        </Alert>
        <Alert v-if="cancelledNotice && !modal" class="border-border bg-muted text-foreground" role="status">
          <Info class="size-4" aria-hidden="true" /><AlertDescription class="text-foreground">{{ cancelledNotice }}</AlertDescription>
        </Alert>
        <div v-if="!modal && (message || running)" ref="statusBox" class="grid min-w-0 gap-2 rounded-lg border border-border bg-card p-4" role="status">
          <div class="flex min-w-0 flex-wrap items-center justify-between gap-2">
            <span class="min-w-0 break-words">
              <span v-if="running && detail && task" class="font-semibold tabular-nums">阶段 {{ task.completed + 1 }}/{{ task.total }} · </span>
              {{ running ? task?.message : message }}
            </span>
            <div class="flex items-center gap-2">
              <span v-if="running && task?.total && !detail" class="text-xs text-muted-foreground tabular-nums">{{ task.completed }} / {{ task.total }}</span>
              <Button v-if="running" size="sm" variant="outline" :disabled="busy || pausedByCommit || task?.state === 'stopping'" @click="stop">
                {{ pausedByCommit ? '正在提交，无法取消' : task?.state === 'stopping' ? '正在取消' : '取消任务' }}
              </Button>
            </div>
          </div>
          <Progress v-if="running && progressValue !== null" :aria-label="detail ? '已完成阶段' : '维护任务进度'" :model-value="progressValue" />
          <div v-if="running && detail" class="flex flex-wrap justify-between gap-2 text-xs text-muted-foreground tabular-nums" aria-live="off">
            <span>{{ stepInfo || '已完成 ' + task?.completed + ' 个阶段' }}</span>
            <span>已用 {{ elapsedText }}</span>
          </div>
          <Progress
            v-if="running && detail?.total"
            aria-label="当前阶段进度"
            :model-value="Math.min(100, detail.completed / detail.total * 100)"
          />
        </div>

        <Tabs v-model="activeTab" class="grid min-w-0 gap-4">
          <TabsList class="min-h-10 max-w-full flex-wrap justify-start bg-muted p-0" aria-label="库管理分区">
            <TabsTrigger value="health" class="h-10 px-4">体检与备份</TabsTrigger>
            <TabsTrigger v-if="hasCatalogue" value="catalogue" class="h-10 px-4">编目与导出</TabsTrigger>
            <TabsTrigger value="lifecycle" class="h-10 px-4">迁移与归档</TabsTrigger>
          </TabsList>

          <TabsContent value="health" force-mount class="grid min-w-0 gap-4 data-[state=inactive]:hidden">
            <LibraryIndexes
              v-if="library.ready"
              :disabled="waitingForInput"
              :size="size"
              :snapshots="inventory.count"
              @start="start"
            />
            <div class="maintenance-grid grid min-w-0 items-start gap-4">
              <Card class="gap-4">
                <CardHeader class="gap-2">
                  <h2 class="flex items-center gap-2 text-base font-semibold">
                    <ShieldCheck class="size-6 shrink-0 text-muted-foreground" aria-hidden="true" />库完整性检查
                  </h2>
                  <p class="text-muted-foreground">快速检查数据库和原件状态。深度体检还核对原件内容、全文索引与最近快照，需临时副本空间。</p>
                </CardHeader>
                <CardContent class="grid gap-4">
                  <div class="flex flex-wrap gap-2">
                    <Button variant="outline" :disabled="waitingForInput" @click="check(false)">快速体检</Button>
                    <Button variant="outline" :disabled="waitingForInput" @click="check(true)">深度体检</Button>
                  </div>
                  <div v-if="report" class="grid gap-4">
                    <p v-if="report.timings" class="text-xs text-muted-foreground tabular-nums">
                      体检用时 {{ checkSeconds.toFixed(1) }} 秒
                    </p>
                    <Alert
                      :variant="report.errors.length ? 'destructive' : 'default'"
                      :class="report.errors.length ? '' : report.ok && !report.warnings.length ? 'border-success/30 bg-success-soft text-success' : 'border-warning/30 bg-warning-soft text-warning'"
                    >
                      <AlertCircle class="size-4" aria-hidden="true" />
                      <AlertTitle>{{ report.ok && !report.errors.length && !report.warnings.length ? '体检通过' : report.errors.length ? '发现严重问题' : '发现需要核对的提醒' }}</AlertTitle>
                      <AlertDescription class="grid gap-2 text-sm text-foreground">
                        <div v-if="report.errors.length" class="grid gap-2">
                          <strong class="text-destructive">错误（{{ report.errors.length }}）</strong>
                          <ul class="m-0 grid gap-2 pl-4 text-destructive">
                            <li v-for="(item, i) in report.errors" :key="'e-' + i">{{ item }}</li>
                          </ul>
                        </div>
                        <div v-if="report.warnings.length" class="grid gap-2">
                          <strong class="text-warning">警告（{{ report.warnings.length }}）</strong>
                          <ul class="m-0 grid gap-2 pl-4 text-warning">
                            <li v-for="(item, i) in report.warnings" :key="'w-' + i">{{ item }}</li>
                          </ul>
                        </div>
                        <p v-if="report.not_checked.length" class="m-0 text-xs text-muted-foreground">
                          此次未检查：{{ report.not_checked.map(k => skippedText[k] ?? k).join('、') }}
                        </p>
                      </AlertDescription>
                    </Alert>
                    <Collapsible v-slot="{ open }" class="min-w-0">
                      <CollapsibleTrigger as-child>
                        <Button size="sm" variant="outline">
                          检查明细<ChevronDown class="size-4" :class="{ 'rotate-180': open }" aria-hidden="true" />
                        </Button>
                      </CollapsibleTrigger>
                      <CollapsibleContent>
                        <pre class="mt-2 max-h-80 overflow-auto rounded-md bg-muted p-2 font-mono text-xs whitespace-pre-wrap">{{ JSON.stringify(report.checks, null, 2) }}</pre>
                      </CollapsibleContent>
                    </Collapsible>
                  </div>
                </CardContent>
              </Card>

              <Card class="gap-4">
                <CardHeader class="gap-2">
                  <h2 class="flex items-center gap-2 text-base font-semibold">
                    <DatabaseBackup class="size-6 shrink-0 text-muted-foreground" aria-hidden="true" />备份与恢复
                  </h2>
                  <p class="text-muted-foreground">完整快照包含数据库、原件和脱敏配置，创建后自动验证。</p>
                </CardHeader>
                <CardContent class="grid gap-4">
                  <Field>
                    <FieldLabel :for="id + '-note'">快照备注（选填）</FieldLabel>
                    <Input :id="id + '-note'" v-model="note" maxlength="500" :disabled="waitingForInput" />
                  </Field>
                  <div class="flex flex-wrap gap-2">
                    <Button :disabled="waitingForInput" @click="start('backup', { note })">创建完整快照</Button>
                    <Button variant="outline" :disabled="waitingForInput" @click="start('backup-space')">估算备份空间</Button>
                    <Button variant="outline" :disabled="waitingForInput" @click="verify()">验证本地快照</Button>
                    <Button variant="outline" :disabled="waitingForInput" @click="show('restore')">从完整快照恢复</Button>
                  </div>
                  <div v-if="space.length" class="grid gap-2 rounded-md bg-muted p-4 text-xs tabular-nums" role="status">
                    <p v-for="(disk, index) in space" :key="index" :class="{ 'text-destructive': !disk.enough }">
                      {{ disk.volume }} · {{ Object.keys(disk.parts).join('、') }} · 预计需 {{ size(disk.required_bytes) }}，
                      可用 {{ size(disk.free_bytes) }}{{ disk.enough ? '' : '，空间不足' }}
                    </p>
                    <p class="text-muted-foreground">按压缩前体积估算，包含自校验临时文件。创建前会重新核对。</p>
                  </div>
                </CardContent>
              </Card>
            </div>

            <Collapsible v-model:open="snapshotsOpen" class="min-w-0">
              <Card class="gap-4">
                <CardHeader class="flex flex-wrap items-start justify-between gap-4">
                  <div class="grid min-w-0 gap-2">
                    <h2 class="flex items-center gap-2 text-base font-semibold">
                      完整快照
                      <Badge variant="secondary" class="h-6 px-2 py-0 tabular-nums">{{ inventory.count }}</Badge>
                    </h2>
                    <p v-if="!inventory.count" class="text-muted-foreground">暂无完整快照，可以在上方创建或验证本地快照。</p>
                  </div>
                  <div class="flex items-center gap-2">
                    <Tooltip>
                      <TooltipTrigger as-child>
                        <Button type="button" variant="outline" size="icon-sm" aria-label="刷新快照列表" :disabled="busy" @click="run(() => load())">
                          <RefreshCw class="size-4" aria-hidden="true" />
                        </Button>
                      </TooltipTrigger>
                      <TooltipContent>刷新快照列表</TooltipContent>
                    </Tooltip>
                    <CollapsibleTrigger v-if="inventory.count || inventory.recovery.length" as-child>
                      <Button type="button" size="sm" variant="outline">
                        {{ snapshotsOpen ? '收起列表' : '展开列表' }}
                        <ChevronDown class="size-4" :class="{ 'rotate-180': snapshotsOpen }" aria-hidden="true" />
                      </Button>
                    </CollapsibleTrigger>
                  </div>
                </CardHeader>
                <CardContent v-if="(validation && !modal) || (snapshotsOpen && (inventory.count || inventory.recovery.length))" class="grid min-w-0 gap-4">
                  <div v-if="validation && !modal" role="status" class="grid gap-2 rounded-md border border-border bg-muted p-4">
                    <p :class="validation.valid ? 'text-success font-medium' : 'text-destructive font-medium'">
                      {{ validation.valid ? '快照可恢复' : validation.error }}
                    </p>
                    <ul class="m-0 grid gap-2 pl-4 text-xs">
                      <li v-for="(value, key) in validation.checks" :key="key">
                        {{ validationText[key] ?? key }} · {{ value === null ? '未验证' : value ? '通过' : '未通过' }}
                      </li>
                    </ul>
                  </div>
                  <CollapsibleContent class="grid min-w-0 gap-4">
                    <ul v-if="inventory.count" class="m-0 grid min-w-0 list-none gap-4 p-0">
                      <li v-for="row in inventory.snapshots" :key="row.relative" class="flex min-w-0 flex-wrap items-center gap-4 border-t border-border pt-4">
                        <div class="grid min-w-0 grow basis-64 gap-2">
                          <div class="flex flex-wrap items-center gap-2">
                            <strong class="break-all">{{ row.name }}</strong>
                            <Badge v-if="row.verified === true" variant="outline" class="h-6 border-success/30 bg-success-soft px-2 py-0 text-success">已验证</Badge>
                            <Badge v-else-if="row.verified === false" variant="outline" class="h-6 border-destructive/30 bg-destructive-soft px-2 py-0 text-destructive">校验失败</Badge>
                            <Badge v-else variant="secondary" class="h-6 px-2 py-0">未验证</Badge>
                          </div>
                          <p class="text-xs text-muted-foreground tabular-nums">
                            {{ row.kind }} · {{ dateFormat.format(row.modified * 1000) }} · {{ size(row.bytes) }}
                            <span v-if="row.schema"> · 结构 {{ row.schema }}</span>
                            <span v-if="typeof row.documents === 'number'"> · {{ row.documents }} 部</span>
                            <span v-if="typeof row.pages === 'number'"> · {{ row.pages }} 页</span>
                          </p>
                          <p v-if="row.note" class="text-sm">{{ row.note }}</p>
                          <p v-if="row.error" class="text-sm text-destructive">{{ row.error }}</p>
                        </div>
                        <div class="flex flex-wrap gap-2" role="group" :aria-label="row.name">
                          <Button size="sm" variant="outline" :disabled="waitingForInput" @click="verify(row)">验证</Button>
                          <Button size="sm" variant="outline" :disabled="waitingForInput" @click="show('restore', row)">恢复</Button>
                        </div>
                      </li>
                    </ul>
                    <div v-if="inventory.count > 30" class="flex flex-wrap items-center gap-2 tabular-nums">
                      <Button size="sm" variant="outline" :disabled="busy || offset === 0" @click="run(() => load(offset - 30))">上一页</Button>
                      <span class="text-xs text-muted-foreground">{{ offset + 1 }}–{{ offset + inventory.snapshots.length }} / {{ inventory.count }}</span>
                      <Button size="sm" variant="outline" :disabled="busy || offset + 30 >= inventory.count" @click="run(() => load(offset + 30))">下一页</Button>
                    </div>
                    <Collapsible v-if="inventory.recovery.length" v-slot="{ open }">
                      <CollapsibleTrigger as-child>
                        <Button size="sm" variant="outline" class="h-auto min-h-8 max-w-full whitespace-normal">
                          删除前数据库副本（{{ inventory.recovery.length }}）<ChevronDown class="size-4" :class="{ 'rotate-180': open }" aria-hidden="true" />
                        </Button>
                      </CollapsibleTrigger>
                      <CollapsibleContent>
                        <p class="my-2 text-xs text-muted-foreground">数据库副本仅含 SQLite 库文件，依赖库内原件，不等于完整快照。</p>
                        <ul class="m-0 grid gap-2 pl-4 font-mono text-xs"><li v-for="row in inventory.recovery" :key="row.relative">{{ row.relative }}</li></ul>
                      </CollapsibleContent>
                    </Collapsible>
                  </CollapsibleContent>
                </CardContent>
              </Card>
            </Collapsible>
          </TabsContent>

          <TabsContent v-if="hasCatalogue" value="catalogue" force-mount class="grid min-w-0 gap-4 data-[state=inactive]:hidden">
            <slot name="catalogue" />
          </TabsContent>

          <TabsContent value="lifecycle" force-mount class="grid min-w-0 gap-4 data-[state=inactive]:hidden">
            <Card class="gap-4">
              <CardHeader class="gap-2">
                <h2 class="flex items-center gap-2 text-base font-semibold">
                  <ArrowRightLeft class="size-6 shrink-0 text-muted-foreground" aria-hidden="true" />复制与还原
                </h2>
                <p class="text-muted-foreground">以下操作不会删除当前源资料库。独立副本会生成新的资料库身份。</p>
                <p v-if="!library.ready" class="text-warning">升级完成后可以执行复制或迁移。</p>
              </CardHeader>
              <CardContent class="flex flex-wrap gap-2">
                <Button variant="outline" :disabled="waitingForInput || !library.ready" @click="show('copy')">复制研究库</Button>
                <Button variant="outline" :disabled="waitingForInput" @click="show('restore-archive')">还原本机归档</Button>
              </CardContent>
            </Card>

            <Separator />

            <Card class="gap-4 border-destructive/30">
              <CardHeader class="gap-2">
                <h2 class="flex items-center gap-2 text-base font-semibold text-destructive">
                  <ShieldAlert class="size-6 shrink-0 text-destructive" aria-hidden="true" />影响源目录的高风险操作
                </h2>
                <p class="text-muted-foreground">迁移和归档删除在目标校验通过后，会移除当前源目录。请务必先核对源路径与目标路径。</p>
              </CardHeader>
              <CardContent class="grid gap-4">
                <div class="flex flex-wrap items-center justify-between gap-4">
                  <div class="grid min-w-0 grow basis-64 gap-2">
                    <strong class="text-sm font-medium">迁移资料库</strong>
                    <p class="text-xs text-muted-foreground">保留原资料库身份与关联，目标通过校验后移除原目录。</p>
                  </div>
                  <Button variant="outline" :disabled="waitingForInput || !library.ready" @click="show('migrate')">迁移资料库</Button>
                </div>
                <Separator />
                <div class="flex flex-wrap items-center justify-between gap-4">
                  <div class="grid min-w-0 grow basis-64 gap-2">
                    <strong class="text-sm font-medium text-destructive">归档并删除资料库</strong>
                    <p class="text-xs text-muted-foreground">加密归档经验证后移除源目录；归档仅供原 Windows 用户在本机还原。</p>
                  </div>
                  <Button
                    variant="outline"
                    class="h-auto min-h-10 max-w-full whitespace-normal border-destructive/30 text-destructive hover:bg-destructive-soft hover:text-destructive"
                    :disabled="waitingForInput || !library.ready"
                    @click="show('delete')"
                  >
                    <Trash2 class="size-4" aria-hidden="true" />归档并删除资料库
                  </Button>
                </div>
              </CardContent>
            </Card>
          </TabsContent>
        </Tabs>
      </template>

      <AlertDialog :open="!!modal" @update:open="!$event && close()">
        <AlertDialogContent v-if="modal" class="import-modern flex max-h-[calc(100dvh-2rem)] w-[calc(100vw-2rem)] min-w-0 max-w-2xl flex-col overflow-hidden" @close-auto-focus="restoreFocus">
          <AlertDialogHeader class="shrink-0 gap-2">
            <AlertDialogTitle>{{ names[modal] }}</AlertDialogTitle>
            <AlertDialogDescription>{{ guidance[modal] }}</AlertDialogDescription>
          </AlertDialogHeader>
          <div class="-mx-2 grid min-h-0 min-w-0 gap-4 overflow-y-auto p-2 text-sm leading-6 wrap-anywhere">
            <template v-if="!preview">
              <div v-if="library.value.path && ['migrate', 'copy', 'delete'].includes(modal)" class="grid min-w-0 gap-2 rounded-md bg-muted p-4">
                <span class="text-xs font-medium text-muted-foreground">当前源资料库</span>
                <p class="m-0 break-words font-mono text-xs">{{ library.value.path }}</p>
              </div>

              <div v-if="modal === 'restore' || modal === 'restore-archive'" class="grid min-w-0 justify-items-start gap-2">
                <Button variant="outline" :disabled="waitingForInput" @click="pick(modal === 'restore' ? 'snapshot' : 'archive')">
                  {{ modal === 'restore' ? '选择快照文件' : '选择归档文件' }}
                </Button>
                <p v-if="source || selected" class="m-0 break-words font-mono text-xs text-muted-foreground">{{ source?.displayPath || selected }}</p>
              </div>

              <div v-if="modal === 'restore'" class="grid min-w-0 gap-2">
                <span class="text-sm font-medium">恢复方式</span>
                <RadioGroup v-model="restoreMode" class="grid gap-2" @update:model-value="clearPreview">
                  <label class="flex items-center gap-2 text-sm">
                    <RadioGroupItem value="new" :disabled="waitingForInput" />
                    恢复到新目录（推荐，保留原库）
                  </label>
                  <label class="flex items-center gap-2 text-sm">
                    <RadioGroupItem value="inplace" :disabled="waitingForInput" />
                    原地替换已有资料库（先自动创建恢复前备份）
                  </label>
                </RadioGroup>
              </div>

              <div v-if="modal === 'delete'" class="grid min-w-0 justify-items-start gap-2">
                <Button variant="outline" :disabled="waitingForInput" @click="pick('archive-output')">选择库外归档位置</Button>
                <p v-if="destination" class="m-0 break-words font-mono text-xs text-muted-foreground">{{ destination.displayPath }}</p>
              </div>
              <template v-else>
                <div class="grid min-w-0 justify-items-start gap-2">
                  <Button variant="outline" :disabled="waitingForInput" @click="pick('parent')">
                    {{ modal === 'restore' && restoreMode === 'inplace' ? '选择待替换的资料库目录' : '选择目标目录或父目录' }}
                  </Button>
                  <p v-if="parent" class="m-0 break-words font-mono text-xs text-muted-foreground">{{ parent.displayPath }}</p>
                </div>
                <Field v-if="!(modal === 'restore' && restoreMode === 'inplace')">
                  <FieldLabel :for="id + '-name'">新目录名</FieldLabel>
                  <Input
                    :id="id + '-name'"
                    v-model="dirName"
                    :disabled="waitingForInput"
                    maxlength="100"
                    :aria-describedby="id + '-hint'"
                    @update:model-value="clearPreview"
                  />
                  <FieldDescription :id="id + '-hint'">留空表示使用所选目录。</FieldDescription>
                </Field>
                <div v-if="computedTargetPath" class="grid min-w-0 gap-2 rounded-md border border-border p-4">
                  <span class="text-xs font-medium text-muted-foreground">预计目标路径</span>
                  <p class="m-0 break-words font-mono text-xs">{{ computedTargetPath }}</p>
                </div>
              </template>
            </template>

            <div v-else class="grid min-w-0 gap-4">
              <div class="grid min-w-0 gap-2 rounded-md bg-muted p-4">
                <strong class="text-sm font-semibold">影响核对</strong>
                <p v-if="preview.source || preview.path || preview.archive" class="m-0 break-words">
                  <span class="text-muted-foreground">来源：</span>{{ preview.source || preview.path || preview.archive }}
                </p>
                <p class="m-0 break-words">
                  <span class="text-muted-foreground">目标：</span>{{ preview.target || preview.destination }}
                </p>
                <p v-if="preview.entries !== undefined" class="m-0 tabular-nums">
                  <span class="text-muted-foreground">文件条目：</span>{{ preview.entries.toLocaleString('zh-CN') }} 项
                </p>
                <p v-if="preview.bytes !== undefined" class="m-0 tabular-nums">
                  <span class="text-muted-foreground">空间估计：</span>来源 {{ size(preview.bytes) }}，历史备份 {{ size(preview.backupBytes || 0) }}，目标剩余 {{ size(preview.free || 0) }}
                </p>
                <p v-for="(disk, index) in preview.space" :key="index" class="m-0 tabular-nums">
                  {{ disk.volume }} · {{ Object.keys(disk.parts).join('、') }} · 预计需 {{ size(disk.required_bytes) }}，可用 {{ size(disk.free_bytes) }}
                </p>
                <p v-if="preview.validation" class="m-0 tabular-nums">
                  <span class="text-muted-foreground">结构版本：</span>{{ preview.validation.schema_version }} → {{ preview.validation.target_schema }}
                  <span v-if="preview.validation.pending_migrations?.length"> · 待应用迁移 {{ preview.validation.pending_migrations.join('、') }}</span>
                </p>
              </div>
              <div class="grid min-w-0 gap-2 rounded-md border border-border p-4 text-xs leading-6">
                <strong class="text-sm font-medium">操作完成后</strong>
                <p v-if="modal === 'migrate'" class="m-0">源目录将被移除；当前会话自动切换到目标目录，资料库身份不变。</p>
                <p v-else-if="modal === 'delete'" class="m-0 text-destructive">源目录将被删除；仅加密归档保留在目标位置，且只能由原 Windows 用户在本机解封。</p>
                <p v-else-if="modal === 'copy'" class="m-0">源目录保持不变；目标为全新 UUID 的独立副本，不继承原凭据与 Zotero 关联。</p>
                <p v-else-if="modal === 'restore' && preview.preBackupDirectory" class="m-0 text-warning">将替换现有库内容，恢复前备份保存在 {{ preview.preBackupDirectory }}。</p>
                <p v-else-if="modal === 'restore'" class="m-0">快照文件保持不变；目标目录写入完整还原副本。</p>
                <p v-else class="m-0">归档文件保持不变；目标目录解封还原后自动打开。</p>
              </div>
              <label v-if="requiresRiskCheck" class="flex min-w-0 items-start gap-2 rounded-md border border-destructive/30 bg-destructive-soft p-4 text-sm text-destructive">
                <Checkbox
                  v-model="riskConfirmed"
                  aria-label="确认核对源路径与影响"
                  :disabled="waitingForInput"
                />
                <span>我已核对源路径、目标路径与上述影响，确认继续执行。</span>
              </label>
            </div>

            <Alert v-if="cancelledNotice" class="border-border bg-muted text-foreground" role="status">
              <Info class="size-4" aria-hidden="true" /><AlertDescription class="text-foreground">{{ cancelledNotice }}</AlertDescription>
            </Alert>
            <Alert v-if="error || (validation?.error && !preview)" variant="destructive">
              <AlertCircle aria-hidden="true" />
              <AlertDescription class="grid justify-items-start gap-2">
                <span>{{ error || validation?.error }}</span>
                <Button v-if="canFallbackNewDir" size="sm" variant="outline" @click="switchRestoreToNewDir">改为恢复到新目录</Button>
              </AlertDescription>
            </Alert>
            <div v-if="running" class="grid gap-2" role="status">
              <span>{{ task?.message }}</span>
              <Progress v-if="progressValue !== null" aria-label="维护操作进度" :model-value="progressValue" />
            </div>
          </div>
          <AlertDialogFooter class="shrink-0 flex-wrap gap-2">
            <AlertDialogCancel :disabled="busy || running" class="font-sans">关闭</AlertDialogCancel>
            <Button v-if="running" variant="outline" :disabled="busy || pausedByCommit" @click="stop">
              {{ pausedByCommit ? '正在提交，无法取消' : '取消任务' }}
            </Button>
            <template v-else-if="preview">
              <Button variant="outline" :disabled="busy" @click="clearPreview">返回修改</Button>
              <Button
                :variant="modal === 'delete' || modal === 'migrate' || preview.targetKind === 'library' ? 'destructive' : 'default'"
                :disabled="waitingForInput || (requiresRiskCheck && !riskConfirmed)"
                @click="confirm"
              >确认{{ names[modal] }}</Button>
            </template>
            <Button v-else :disabled="!canPrepare" @click="prepare">核对影响</Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </section>
  </TooltipProvider>
</template>

<style scoped>
.maintenance-grid { grid-template-columns: minmax(0, 1fr); }
@container main-area (width >= 800px) {
  .maintenance-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
