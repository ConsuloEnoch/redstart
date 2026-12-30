<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  ChevronDown,
  CircleCheck,
  FileText,
  FolderInput,
  Info,
  Pause,
  Play,
  RefreshCw,
  X,
} from '@lucide/vue'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Progress } from '@/components/ui/progress'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Separator } from '@/components/ui/separator'
import { Switch } from '@/components/ui/switch'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'

// Sources: https://shadcn-vue.com/docs/components/table,
// https://shadcn-vue.com/docs/components/collapsible and docs/gui/patterns.md P2/P4.
// Reuses installed shadcn-vue primitives; this page contains only synthetic state.
interface ExampleFile {
  id: string
  title: string
  name: string
  type: 'PDF' | 'TXT'
  pages: number
  size: string
  selected: boolean
}

type TaskStatus = 'running' | 'pausing' | 'paused' | 'partial' | 'succeeded' | 'cancelled'
type TaskPhase = 'register' | 'ocr' | 'vector'

interface ExampleTask {
  files: ExampleFile[]
  ocr: boolean
  vector: boolean
  ocrService: string
  vectorService: string
  phase: TaskPhase
  completed: number
  total: number
  status: TaskStatus
}

const initialFiles: ExampleFile[] = [
  {
    id: 'periodical',
    title: '近代地方报刊选编 · 第一辑',
    name: '近代地方报刊选编_示例.pdf',
    type: 'PDF',
    pages: 24,
    size: '8.4 MB',
    selected: true,
  },
  {
    id: 'gazetteer',
    title: '江南某县志 · 风物与物产卷',
    name: '江南某县志_合成影像.pdf',
    type: 'PDF',
    pages: 18,
    size: '5.2 MB',
    selected: true,
  },
  {
    id: 'notes',
    title: '田野调查札记 · 文字整理稿',
    name: '田野调查札记_合成文本.txt',
    type: 'TXT',
    pages: 1,
    size: '12 KB',
    selected: true,
  },
]

const files = ref(initialFiles.map(file => ({ ...file })))
const ocrEnabled = ref(true)
const vectorEnabled = ref(true)
const ocrService = ref('document')
const vectorService = ref('standard')
const advancedOpen = ref(false)
const detailsOpen = ref(false)
const sliceSize = ref('auto')
const chunkMode = ref('auto')
const chunkSize = ref<string | number>(800)
const chunkOverlap = ref<string | number>(100)
const task = ref<ExampleTask | null>(null)

const chosenFiles = computed(() => files.value.filter(file => file.selected))
const chosenPages = computed(() => chosenFiles.value.reduce((sum, file) => sum + file.pages, 0))
const ocrPages = computed(() => chosenFiles.value
  .filter(file => file.type === 'PDF')
  .reduce((sum, file) => sum + file.pages, 0))
const allSelected = computed(() => files.value.length > 0 && chosenFiles.value.length === files.value.length)
const someSelected = computed(() => chosenFiles.value.length > 0 && !allSelected.value)
const invalidTitle = computed(() => chosenFiles.value.some(file => !file.title.trim()))
const invalidChunks = computed(() => vectorEnabled.value && chunkMode.value === 'custom'
  && (!Number.isInteger(Number(chunkSize.value)) || Number(chunkSize.value) < 32
    || String(chunkOverlap.value).trim() === ''
    || !Number.isInteger(Number(chunkOverlap.value)) || Number(chunkOverlap.value) < 0
    || Number(chunkOverlap.value) >= Number(chunkSize.value)))
const canStart = computed(() => chosenFiles.value.length > 0 && !invalidTitle.value
  && !invalidChunks.value && !task.value)

const ocrNames: Record<string, string> = {
  document: '示例文档 OCR',
  image: '示例单页 OCR',
}
const vectorNames: Record<string, string> = {
  standard: '示例向量服务 · 1024 维',
  compact: '示例向量服务 · 512 维',
}
const statusLabels: Record<TaskStatus, string> = {
  running: '运行中',
  pausing: '暂停中',
  paused: '已暂停',
  partial: '部分完成',
  succeeded: '已完成',
  cancelled: '已取消',
}
const statusClasses: Record<TaskStatus, string> = {
  running: 'border-primary bg-accent text-accent-foreground',
  pausing: 'border-warning bg-warning-soft text-warning',
  paused: 'border-border bg-muted text-muted-foreground',
  partial: 'border-warning bg-warning-soft text-warning',
  succeeded: 'border-success bg-success-soft text-success',
  cancelled: 'border-border bg-muted text-muted-foreground',
}
const phaseLabels: Record<TaskPhase, string> = {
  register: '登记文献',
  ocr: 'OCR 正文保存',
  vector: '向量覆盖',
}

const taskPages = computed(() => task.value?.files.reduce((sum, file) => sum + file.pages, 0) ?? 0)
const taskOcrPages = computed(() => task.value?.files
  .filter(file => file.type === 'PDF')
  .reduce((sum, file) => sum + file.pages, 0) ?? 0)
const taskProgress = computed(() => task.value && task.value.total > 0
  ? Math.min(100, task.value.completed / task.value.total * 100)
  : 0)
const taskUnit = computed(() => task.value?.phase === 'register' ? '部' : '页')
const taskAction = computed(() => {
  if (!task.value) return ''
  if (task.value.status === 'pausing') return '演示到达安全边界'
  if (task.value.status === 'paused') return '继续演示'
  if (task.value.status === 'partial') return '演示补齐未完成部分'
  if (task.value.completed === task.value.total) return '推进至下一阶段'
  return '推进当前阶段'
})

function selectAll(value: boolean | 'indeterminate') {
  files.value.forEach(file => { file.selected = value === true })
}

function restoreSources() {
  files.value = initialFiles.map(file => ({ ...file }))
}

function startTask() {
  if (!canStart.value) return
  task.value = {
    files: chosenFiles.value.map(file => ({ ...file, title: file.title.trim() })),
    ocr: ocrEnabled.value,
    vector: vectorEnabled.value,
    ocrService: ocrNames[ocrService.value] ?? '示例 OCR',
    vectorService: vectorNames[vectorService.value] ?? '示例向量服务',
    phase: 'register',
    completed: 0,
    total: chosenFiles.value.length,
    status: 'running',
  }
}

function advanceTask() {
  const current = task.value
  if (!current) return
  if (current.status === 'pausing') {
    current.status = 'paused'
    return
  }
  if (current.status === 'paused' || current.status === 'partial') {
    current.status = 'running'
    return
  }
  if (current.status !== 'running') return
  if (current.completed < current.total) {
    current.completed = Math.min(current.total, current.completed + Math.ceil(current.total / 2))
    return
  }
  if (current.phase === 'register' && current.ocr && taskOcrPages.value > 0) {
    current.phase = 'ocr'
    current.completed = 0
    current.total = taskOcrPages.value
    return
  }
  if (current.phase !== 'vector' && current.vector) {
    const vectorPages = current.ocr
      ? taskPages.value
      : current.files.filter(file => file.type === 'TXT').reduce((sum, file) => sum + file.pages, 0)
    if (vectorPages > 0) {
      current.phase = 'vector'
      current.completed = 0
      current.total = vectorPages
      return
    }
  }
  current.status = 'succeeded'
}

function showPartial() {
  const current = task.value
  if (!current || current.status !== 'running' || current.completed >= current.total) return
  current.completed = Math.max(current.completed, current.total - Math.min(2, current.total))
  current.status = 'partial'
}

function resetTask() {
  task.value = null
  detailsOpen.value = false
}
</script>

<template>
  <section class="@container/import min-w-0 space-y-6" aria-label="导入文献参考示例">
    <Alert class="gap-2 p-4">
      <Info class="size-4" aria-hidden="true" />
      <AlertTitle class="text-sm leading-6 font-medium">合成资料演示</AlertTitle>
      <AlertDescription class="text-xs leading-6">
        文件、模型与进度均为示例。所有操作只改变此页面，不读取本机文件、不写入资料库、不发送网络请求。
      </AlertDescription>
    </Alert>

    <div
      class="grid min-w-0 grid-cols-1 items-start gap-4
        @min-[1080px]/import:grid-cols-[minmax(0,1fr)_20rem]
        @min-[1080px]/import:grid-rows-[max-content_1fr]"
    >
      <Card class="col-start-1 row-start-1 min-w-0 gap-0 py-0 shadow-none">
        <CardHeader class="gap-4 p-6">
          <div class="flex flex-wrap items-center justify-between gap-4">
            <div class="space-y-2">
              <CardTitle class="text-base leading-6 font-semibold">导入清单</CardTitle>
              <CardDescription class="text-xs leading-6">可编辑题名；移除只改变当前示例清单。</CardDescription>
            </div>
            <Button type="button" variant="outline" class="h-10 gap-2 px-4" @click="restoreSources">
              <FolderInput class="size-4" aria-hidden="true" />
              选择示例来源
            </Button>
          </div>
        </CardHeader>
        <CardContent class="min-w-0 px-0 pb-6">
          <Table v-if="files.length" class="min-w-[32rem]">
            <TableHeader>
              <TableRow class="hover:bg-transparent">
                <TableHead class="h-12 w-12 px-4 py-2">
                  <Checkbox
                    :model-value="someSelected ? 'indeterminate' : allSelected"
                    aria-label="选择全部示例来源"
                    @update:model-value="selectAll"
                  />
                </TableHead>
                <TableHead class="h-12 px-4 py-2">题名与来源</TableHead>
                <TableHead class="h-12 w-24 px-4 py-2 text-right">页数</TableHead>
                <TableHead class="h-12 w-24 px-4 py-2">预检</TableHead>
                <TableHead class="h-12 w-24 px-4 py-2 text-right">操作</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              <TableRow v-for="file in files" :key="file.id" :data-state="file.selected ? 'selected' : undefined">
                <TableCell class="px-4 py-4 align-top">
                  <Checkbox
                    :model-value="file.selected"
                    :aria-label="`选择${file.title || file.name}`"
                    @update:model-value="file.selected = $event === true"
                  />
                </TableCell>
                <TableCell class="min-w-0 px-4 py-4">
                  <div class="min-w-0 space-y-2">
                    <Label :for="`import-title-${file.id}`" class="sr-only">文献题名</Label>
                    <Input
                      :id="`import-title-${file.id}`"
                      v-model="file.title"
                      class="h-10 min-w-0 px-4 text-sm leading-6"
                      :aria-invalid="file.selected && !file.title.trim()"
                      :aria-describedby="file.selected && !file.title.trim() ? `import-title-error-${file.id}` : undefined"
                    />
                    <p class="break-words text-xs leading-6 text-muted-foreground">
                      {{ file.name }} · {{ file.size }}
                    </p>
                    <p
                      v-if="file.selected && !file.title.trim()"
                      :id="`import-title-error-${file.id}`"
                      class="text-xs leading-6 text-destructive"
                    >
                      请填写文献题名。
                    </p>
                  </div>
                </TableCell>
                <TableCell class="px-4 py-4 text-right align-top text-sm leading-6 tabular-nums">
                  {{ file.pages }}
                </TableCell>
                <TableCell class="px-4 py-4 align-top">
                  <Badge variant="outline" class="h-6 gap-2 border-success bg-success-soft px-2 py-0 text-success">
                    可导入
                  </Badge>
                </TableCell>
                <TableCell class="px-4 py-4 text-right align-top">
                  <Button
                    type="button"
                    variant="ghost"
                    class="h-8 gap-2 px-2"
                    :aria-label="`移除示例来源${file.name}`"
                    @click="files = files.filter(item => item.id !== file.id)"
                  >
                    <X class="size-4" aria-hidden="true" />
                    移除
                  </Button>
                </TableCell>
              </TableRow>
            </TableBody>
          </Table>
          <div v-else class="grid justify-items-start gap-4 px-6 py-8">
            <FileText class="size-6 text-muted-foreground" aria-hidden="true" />
            <div class="space-y-2">
              <p class="text-sm leading-6 font-medium">尚无示例来源</p>
              <p class="text-xs leading-6 text-muted-foreground">点击“选择示例来源”，恢复三份合成资料。</p>
            </div>
          </div>
          <p class="px-6 pt-4 text-xs leading-6 text-muted-foreground tabular-nums" role="status">
            共 {{ files.length }} 份来源，已选择 {{ chosenFiles.length }} 部文献 · 预检不会写入文献内容
          </p>
        </CardContent>
      </Card>

      <aside
        class="row-start-2 grid min-w-0 gap-4
          @min-[1080px]/import:col-start-2
          @min-[1080px]/import:row-span-2
          @min-[1080px]/import:row-start-1"
        aria-label="导入摘要与设置"
      >
        <Card class="gap-0 py-0 shadow-none">
          <CardHeader class="gap-2 p-6">
            <CardTitle class="text-base leading-6 font-semibold">导入摘要</CardTitle>
          </CardHeader>
          <CardContent class="space-y-4 px-6 pb-6">
            <dl class="grid grid-cols-[1fr_auto] gap-x-4 gap-y-2 text-sm leading-6 tabular-nums">
              <dt class="text-muted-foreground">本次文献</dt>
              <dd class="text-right font-medium">{{ chosenFiles.length }} 部</dd>
              <dt class="text-muted-foreground">来源页数</dt>
              <dd class="text-right">{{ chosenPages }} 页</dd>
              <dt class="text-muted-foreground">待 OCR 影像</dt>
              <dd class="text-right">{{ ocrEnabled ? ocrPages : 0 }} 页</dd>
            </dl>
            <Separator />
            <p class="text-xs leading-6 text-muted-foreground">耗时取决于来源与服务响应，示例不提供估时。</p>
          </CardContent>
        </Card>

        <Card class="gap-0 py-0 shadow-none">
          <CardHeader class="gap-2 p-6">
            <CardTitle class="text-base leading-6 font-semibold">导入设置</CardTitle>
            <CardDescription class="text-xs leading-6">OCR 与向量化独立选择。</CardDescription>
          </CardHeader>
          <CardContent class="grid min-w-0 gap-6 px-6 pb-6">
            <div class="grid min-w-0 gap-4">
              <div class="flex items-center justify-between gap-4">
                <Label for="import-example-ocr" class="text-sm leading-6 font-medium">识别扫描正文</Label>
                <Switch id="import-example-ocr" v-model="ocrEnabled" />
              </div>
              <div class="grid min-w-0 gap-2">
                <Label for="import-example-ocr-service" class="text-xs leading-6 text-muted-foreground">OCR 服务</Label>
                <Select v-model="ocrService" :disabled="!ocrEnabled">
                  <SelectTrigger id="import-example-ocr-service" class="h-10 w-full min-w-0 px-4">
                    <SelectValue placeholder="选择示例 OCR 服务" />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="document">示例文档 OCR</SelectItem>
                    <SelectItem value="image">示例单页 OCR</SelectItem>
                  </SelectContent>
                </Select>
                <p class="text-xs leading-6 text-muted-foreground">关闭时仅保留影像原件，已有文本仍可入库。</p>
              </div>
            </div>

            <Separator />

            <div class="grid min-w-0 gap-4">
              <div class="flex items-center justify-between gap-4">
                <Label for="import-example-vector" class="text-sm leading-6 font-medium">生成检索向量</Label>
                <Switch id="import-example-vector" v-model="vectorEnabled" />
              </div>
              <div class="grid min-w-0 gap-2">
                <Label for="import-example-vector-service" class="text-xs leading-6 text-muted-foreground">向量服务</Label>
                <Select v-model="vectorService" :disabled="!vectorEnabled">
                  <SelectTrigger id="import-example-vector-service" class="h-10 w-full min-w-0 px-4">
                    <SelectValue placeholder="选择示例向量服务" />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="standard">示例向量服务 · 1024 维</SelectItem>
                    <SelectItem value="compact">示例向量服务 · 512 维</SelectItem>
                  </SelectContent>
                </Select>
                <p class="text-xs leading-6 text-muted-foreground">只处理本次范围内可用的非空正文。</p>
              </div>
            </div>

            <div class="grid min-w-0 gap-2 rounded-lg border border-border bg-muted p-4">
              <p class="text-sm leading-6 font-medium">外发范围预览</p>
              <p v-if="ocrEnabled" class="break-words text-xs leading-6 text-muted-foreground">
                影像页 → ocr.example.invalid
              </p>
              <p v-if="vectorEnabled" class="break-words text-xs leading-6 text-muted-foreground">
                可用正文 → vectors.example.invalid
              </p>
              <p v-if="!ocrEnabled && !vectorEnabled" class="text-xs leading-6 text-muted-foreground">
                仅登记原件与已有文本。
              </p>
              <p class="text-xs leading-6">以上为保留示例域名，本页面不会外发任何内容。</p>
            </div>

            <Collapsible v-model:open="advancedOpen" class="min-w-0 space-y-4">
              <CollapsibleTrigger as-child>
                <Button type="button" variant="outline" class="h-10 w-full justify-between gap-2 px-4">
                  高级参数
                  <ChevronDown class="size-4 transition-transform motion-reduce:transition-none" :class="{ 'rotate-180': advancedOpen }" aria-hidden="true" />
                </Button>
              </CollapsibleTrigger>
              <CollapsibleContent class="grid min-w-0 gap-4">
                <div class="grid gap-2">
                  <Label for="import-example-slices" class="text-sm leading-6">OCR 调用分片</Label>
                  <Select v-model="sliceSize" :disabled="!ocrEnabled">
                    <SelectTrigger id="import-example-slices" class="h-10 w-full px-4">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="auto">自动 · 按服务能力</SelectItem>
                      <SelectItem value="10">10 页 / 片</SelectItem>
                      <SelectItem value="20">20 页 / 片</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                <div class="grid gap-2">
                  <Label for="import-example-chunk-mode" class="text-sm leading-6">向量文本切块</Label>
                  <Select v-model="chunkMode" :disabled="!vectorEnabled">
                    <SelectTrigger id="import-example-chunk-mode" class="h-10 w-full px-4">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="auto">自动 · 根据输入预算</SelectItem>
                      <SelectItem value="custom">自定义</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                <div class="grid grid-cols-2 gap-4">
                  <div class="grid gap-2">
                    <Label for="import-example-chunk-size" class="text-xs leading-6">文本块字符数</Label>
                    <Input
                      id="import-example-chunk-size"
                      v-model="chunkSize"
                      type="number"
                      min="32"
                      class="h-10 px-4 tabular-nums"
                      :disabled="!vectorEnabled || chunkMode !== 'custom'"
                      :aria-invalid="invalidChunks"
                      :aria-describedby="invalidChunks ? 'import-example-chunk-error' : undefined"
                    />
                  </div>
                  <div class="grid gap-2">
                    <Label for="import-example-chunk-overlap" class="text-xs leading-6">重叠字符数</Label>
                    <Input
                      id="import-example-chunk-overlap"
                      v-model="chunkOverlap"
                      type="number"
                      min="0"
                      class="h-10 px-4 tabular-nums"
                      :disabled="!vectorEnabled || chunkMode !== 'custom'"
                      :aria-invalid="invalidChunks"
                      :aria-describedby="invalidChunks ? 'import-example-chunk-error' : undefined"
                    />
                  </div>
                </div>
                <p v-if="invalidChunks" id="import-example-chunk-error" class="text-xs leading-6 text-destructive" role="alert">
                  文本块至少 32 字符；重叠须为非负整数且小于文本块。
                </p>
                <p v-else class="text-xs leading-6 text-muted-foreground">
                  这些参数仅展示表单格式，不会执行解析或切块。
                </p>
              </CollapsibleContent>
            </Collapsible>

            <div class="grid gap-2">
              <Button type="button" class="h-10 w-full gap-2 px-4" :disabled="!canStart" @click="startTask">
                <FolderInput class="size-4" aria-hidden="true" />
                确认演示导入
              </Button>
              <p v-if="task" class="text-xs leading-6 text-muted-foreground">重置下方任务后，可重新确认本次设置。</p>
              <p v-else-if="!chosenFiles.length" class="text-xs leading-6 text-muted-foreground">请先选择至少一份示例来源。</p>
              <p v-else-if="invalidTitle || invalidChunks" class="text-xs leading-6 text-muted-foreground">请修正上方字段后继续。</p>
              <p v-else class="text-xs leading-6 text-muted-foreground">点击后生成一张可手动推进的演示任务卡。</p>
            </div>
          </CardContent>
        </Card>
      </aside>

      <Card
        class="col-start-1 row-start-3 min-w-0 self-start gap-0 py-0 shadow-none
          @min-[1080px]/import:row-start-2"
      >
        <CardHeader class="gap-4 p-6">
          <div class="flex flex-wrap items-start justify-between gap-4">
            <div class="space-y-2">
              <CardTitle class="text-base leading-6 font-semibold">任务进程</CardTitle>
              <CardDescription class="text-xs leading-6">用明确操作查看运行、暂停与终态的展示方式。</CardDescription>
            </div>
            <Button v-if="task" type="button" variant="ghost" class="h-10 gap-2 px-4" @click="resetTask">
              <RefreshCw class="size-4" aria-hidden="true" />
              重置演示
            </Button>
          </div>
        </CardHeader>
        <CardContent class="min-w-0 px-6 pb-6">
          <div v-if="!task" class="grid justify-items-start gap-4 rounded-lg border border-dashed border-border p-6">
            <FileText class="size-6 text-muted-foreground" aria-hidden="true" />
            <div class="space-y-2">
              <p class="text-sm leading-6 font-medium">等待确认演示导入</p>
              <p class="text-xs leading-6 text-muted-foreground">确认后，任务将显示在这里；进度由你点击按钮推进。</p>
            </div>
          </div>

          <div v-else class="grid min-w-0 gap-4" aria-live="polite">
            <div class="flex flex-wrap items-start justify-between gap-4">
              <div class="min-w-0 space-y-2">
                <p class="break-words text-sm leading-6 font-medium">示例导入 · {{ task.files.length }} 部文献</p>
                <p class="text-xs leading-6 text-muted-foreground">任务范围与服务采用确认时的示例快照。</p>
              </div>
              <Badge variant="outline" class="h-6 gap-2 px-2 py-0" :class="statusClasses[task.status]">
                <CircleCheck v-if="task.status === 'succeeded'" class="size-4" aria-hidden="true" />
                {{ statusLabels[task.status] }}
              </Badge>
            </div>

            <div class="grid gap-2">
              <div class="flex flex-wrap justify-between gap-2 text-xs leading-6">
                <p class="font-medium">{{ phaseLabels[task.phase] }}</p>
                <p class="tabular-nums">{{ task.completed }} / {{ task.total }} {{ taskUnit }}</p>
              </div>
              <Progress
                :model-value="taskProgress"
                class="h-2"
                :aria-label="`${phaseLabels[task.phase]}：${task.completed} / ${task.total} ${taskUnit}`"
              />
              <p v-if="task.status === 'succeeded'" class="text-xs leading-6 text-success">
                本次演示已完成；结果仅保留在页面内存中。
              </p>
              <p v-else-if="task.status === 'pausing'" class="text-xs leading-6 text-warning">
                演示暂停请求已提出。到达安全边界后才切换为“已暂停”。
              </p>
              <p v-else-if="task.status === 'paused'" class="text-xs leading-6 text-muted-foreground">
                当前阶段计数已保留，继续演示会沿用当前范围。
              </p>
              <p v-else-if="task.status === 'cancelled'" class="text-xs leading-6 text-muted-foreground">
                后续演示已取消，已显示的阶段计数仍保留。
              </p>
              <p v-else class="text-xs leading-6 text-muted-foreground">
                以上仅为当前阶段进度；点击“推进”演示变化，页面不会自动处理文件。
              </p>
            </div>

            <Alert v-if="task.status === 'partial'" class="gap-2 border-warning bg-warning-soft p-4 text-warning">
              <Info class="size-4" aria-hidden="true" />
              <AlertTitle class="text-sm leading-6 font-medium">当前阶段尚未全部完成</AlertTitle>
              <AlertDescription class="text-xs leading-6">
                {{ phaseLabels[task.phase] }}仍缺 {{ task.total - task.completed }} {{ taskUnit }}。
                可演示补齐原范围内未完成部分；此状态不代表整批成功。
              </AlertDescription>
            </Alert>

            <div class="flex flex-wrap gap-2">
              <Button
                v-if="!['succeeded', 'cancelled'].includes(task.status)"
                type="button"
                class="h-10 gap-2 px-4"
                @click="advanceTask"
              >
                <Play class="size-4" aria-hidden="true" />
                {{ taskAction }}
              </Button>
              <Button
                v-if="task.status === 'running'"
                type="button"
                variant="outline"
                class="h-10 gap-2 px-4"
                @click="task.status = 'pausing'"
              >
                <Pause class="size-4" aria-hidden="true" />
                演示暂停
              </Button>
              <Button
                v-if="task.status === 'running'"
                type="button"
                variant="outline"
                class="h-10 px-4"
                :disabled="task.completed >= task.total"
                @click="showPartial"
              >
                展示部分完成
              </Button>
            </div>

            <Collapsible v-model:open="detailsOpen" class="min-w-0 space-y-4">
              <CollapsibleTrigger as-child>
                <Button type="button" variant="ghost" class="h-10 gap-2 px-4">
                  <ChevronDown class="size-4 transition-transform motion-reduce:transition-none" :class="{ 'rotate-180': detailsOpen }" aria-hidden="true" />
                  查看任务范围与服务
                </Button>
              </CollapsibleTrigger>
              <CollapsibleContent class="grid min-w-0 gap-4 rounded-lg border border-border p-4">
                <ul class="grid gap-2 text-xs leading-6">
                  <li v-for="file in task.files" :key="file.id" class="break-words">
                    {{ file.title }} · {{ file.pages }} 页
                  </li>
                </ul>
                <Separator />
                <dl class="grid min-w-0 gap-2 text-xs leading-6">
                  <div class="flex flex-wrap gap-2">
                    <dt class="text-muted-foreground">OCR：</dt>
                    <dd class="break-words">{{ task.ocr ? task.ocrService : '关闭，仅保留影像原件' }}</dd>
                  </div>
                  <div class="flex flex-wrap gap-2">
                    <dt class="text-muted-foreground">向量：</dt>
                    <dd class="break-words">{{ task.vector ? task.vectorService : '关闭' }}</dd>
                  </div>
                </dl>
                <Button
                  v-if="!['succeeded', 'cancelled'].includes(task.status)"
                  type="button"
                  variant="outline"
                  class="h-10 justify-self-start gap-2 px-4"
                  @click="task.status = 'cancelled'"
                >
                  <X class="size-4" aria-hidden="true" />
                  取消后续演示
                </Button>
              </CollapsibleContent>
            </Collapsible>
          </div>
        </CardContent>
      </Card>
    </div>
  </section>
</template>
