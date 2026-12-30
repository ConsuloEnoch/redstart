<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import {
  Ban,
  ChevronDown,
  ChevronRight,
  CircleCheck,
  CircleDashed,
  CircleHelp,
  CirclePause,
  CircleX,
  Copy,
  Info,
  LoaderCircle,
  MoreHorizontal,
  Pencil,
  RotateCcw,
  Save,
  Trash2,
  TriangleAlert,
} from '@lucide/vue'
import { toast } from 'vue-sonner'
import { Accordion, AccordionContent, AccordionItem, AccordionTrigger } from '@/components/ui/accordion'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from '@/components/ui/alert-dialog'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuLabel,
  ContextMenuSeparator,
  ContextMenuTrigger,
} from '@/components/ui/context-menu'
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Field, FieldDescription, FieldError, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { Progress } from '@/components/ui/progress'
import { Separator } from '@/components/ui/separator'
import {
  Sheet,
  SheetClose,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from '@/components/ui/sheet'
import { Skeleton } from '@/components/ui/skeleton'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'

// Official component compositions: https://shadcn-vue.com/docs/components
// Isolated control examples. State is local and never calls a library, service or host.
const statuses = [
  { label: '未开始', icon: CircleDashed, class: 'border-border bg-muted text-muted-foreground' },
  { label: '进行中', icon: LoaderCircle, class: 'border-info bg-info-soft text-info' },
  { label: '已保存', icon: Save, class: 'border-border bg-muted text-muted-foreground' },
  { label: '成功', icon: CircleCheck, class: 'border-success bg-success-soft text-success' },
  { label: '未确认', icon: CircleHelp, class: 'border-warning bg-warning-soft text-warning' },
  { label: '部分完成', icon: TriangleAlert, class: 'border-warning bg-warning-soft text-warning' },
  { label: '已暂停', icon: CirclePause, class: 'border-border bg-muted text-muted-foreground' },
  { label: '已取消', icon: Ban, class: 'border-border bg-muted text-muted-foreground' },
  { label: '失败', icon: CircleX, class: 'border-destructive bg-destructive-soft text-destructive' },
]

const completed = ref(4)
const total = 8
const progressStates = [
  { id: 'running', label: '进行中', class: 'border-info bg-info-soft text-info' },
  { id: 'unknown', label: '总量未知', class: 'border-warning bg-warning-soft text-warning' },
  { id: 'paused', label: '已暂停', class: 'border-border bg-muted text-muted-foreground' },
  { id: 'partial', label: '部分完成', class: 'border-warning bg-warning-soft text-warning' },
  { id: 'success', label: '成功', class: 'border-success bg-success-soft text-success' },
  { id: 'error', label: '失败', class: 'border-destructive bg-destructive-soft text-destructive' },
] as const
type ProgressState = typeof progressStates[number]['id']
const progressState = ref<ProgressState>('running')
const currentProgressState = computed(() => progressStates.find(state => state.id === progressState.value) ?? progressStates[0])
const indeterminate = computed(() => progressState.value === 'unknown')
const showSkeleton = ref(true)
const progressLabel = computed(() => {
  switch (progressState.value) {
    case 'unknown': return '正在等待结果，总量未知，暂不显示百分比。'
    case 'paused': return `已暂停：完成 ${completed.value} / ${total} 项，已完成结果保留。`
    case 'partial': return `部分完成：${completed.value} / ${total} 项成功，另 2 项待处理。`
    case 'success': return `全部完成：${completed.value} / ${total} 项。`
    case 'error': return `操作失败：已完成 ${completed.value} / ${total} 项，结果保留，可修正后重试。`
    default: return `进行中：已完成 ${completed.value} / ${total} 项。`
  }
})
const progressPercent = computed(() => indeterminate.value ? null : completed.value / total * 100)

function setProgressState(state: ProgressState) {
  progressState.value = state
  if (state === 'success') completed.value = total
  else if (state === 'partial') completed.value = 6
  else if (state === 'error') completed.value = 3
  else if (state !== 'unknown') completed.value = 4
}

function advanceProgress() {
  completed.value = Math.min(total, completed.value + 1)
  progressState.value = completed.value === total ? 'success' : 'running'
}

function resetProgress() {
  completed.value = 4
  progressState.value = 'running'
  showSkeleton.value = true
}

const menuResult = ref('选择菜单项后，此处显示操作结果。')
function selectMenuAction(action: string) {
  menuResult.value = `已选择“${action}”；仅记录本页操作。`
}

const titleId = useId()
const editorOpen = ref(false)
const savedTitle = ref('合成条目 A')
const draftTitle = ref(savedTitle.value)
const titleError = ref('')
const editorResult = ref('当前名称：合成条目 A。')

function updateEditorOpen(next: boolean) {
  if (next) {
    draftTitle.value = savedTitle.value
    titleError.value = ''
  } else if (editorOpen.value) {
    editorResult.value = `已取消编辑，当前名称仍为“${savedTitle.value}”。`
  }
  editorOpen.value = next
}

function saveDraft() {
  const nextTitle = draftTitle.value.trim()
  if (!nextTitle) {
    titleError.value = '请填写名称。'
    return
  }
  savedTitle.value = nextTitle
  editorResult.value = `已保存本页名称：“${nextTitle}”。`
  editorOpen.value = false
}

const syntheticCount = ref(3)
const dangerResult = ref('合成清单中有 3 项，可取消或确认清空。')
function clearSyntheticItems() {
  const removed = syntheticCount.value
  syntheticCount.value = 0
  dangerResult.value = `已清空本页 ${removed} 项合成条目。`
}

function resetDialogs() {
  savedTitle.value = '合成条目 A'
  draftTitle.value = savedTitle.value
  titleError.value = ''
  editorResult.value = '当前名称：合成条目 A。'
  syntheticCount.value = 3
  dangerResult.value = '合成清单中有 3 项，可取消或确认清空。'
}

const showDetails = ref(false)
const sheetRead = ref(false)
const toastResult = ref('短提示用于补充反馈，持久状态保留在当前区域。')
function showToast(kind: 'success' | 'info' | 'error') {
  const messages = {
    success: '合成偏好已保存',
    info: '这是一条补充说明',
    error: '合成操作未完成',
  }
  const message = messages[kind]
  toast[kind](message, {
    description: '仅演示提示样式，当前状态也显示在控件下方。',
  })
  toastResult.value = `最近提示：${message}。`
}
</script>

<template>
  <section
    class="@container/feedback min-w-0 space-y-6"
    aria-label="反馈、菜单与弹层控件示例"
  >
    <Card class="min-w-0 gap-0 py-0 shadow-none">
      <CardHeader class="gap-2 p-6">
        <CardTitle class="text-base leading-6 font-semibold">徽标与区域提示</CardTitle>
        <CardDescription class="text-sm leading-6">Badge 标记简短状态；Alert 解释原因和下一步，颜色始终配合文字与图标。</CardDescription>
      </CardHeader>
      <CardContent class="space-y-6 px-6 pb-6">
        <div class="flex flex-wrap items-center gap-2" aria-label="状态徽标">
          <Badge
            v-for="status in statuses"
            :key="status.label"
            variant="outline"
            :class="status.class"
          >
            <component :is="status.icon" class="size-4" aria-hidden="true" />
            {{ status.label }}
          </Badge>
        </div>
        <div class="grid min-w-0 grid-cols-1 items-start gap-4 @min-[1040px]/feedback:grid-cols-3">
          <Alert class="border-success bg-success-soft text-success" role="status">
            <CircleCheck aria-hidden="true" />
            <AlertTitle>操作成功</AlertTitle>
            <AlertDescription class="text-success">合成记录已保存，当前区域显示更新后的结果。</AlertDescription>
          </Alert>
          <Alert class="border-warning bg-warning-soft text-warning" role="status">
            <CircleHelp aria-hidden="true" />
            <AlertTitle>结果未确认</AlertTitle>
            <AlertDescription class="text-warning">暂未收到可靠结果。保留当前输入，等待核对后再继续。</AlertDescription>
          </Alert>
          <Alert variant="destructive" role="alert">
            <CircleX aria-hidden="true" />
            <AlertTitle>操作未完成</AlertTitle>
            <AlertDescription>合成示例缺少必填字段。补全字段后可重试，原有输入保留。</AlertDescription>
          </Alert>
        </div>
      </CardContent>
    </Card>

    <Card class="min-w-0 gap-0 py-0 shadow-none">
      <CardHeader class="gap-2 p-6">
        <CardTitle class="text-base leading-6 font-semibold">进度与加载占位</CardTitle>
        <CardDescription class="text-sm leading-6">可靠总量显示比例；总量未知使用不定进度和说明。Skeleton 保留内容结构。</CardDescription>
      </CardHeader>
      <CardContent class="grid min-w-0 grid-cols-1 gap-8 px-6 pb-6 @min-[880px]/feedback:grid-cols-2">
        <div class="space-y-4">
          <div class="space-y-2">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <p class="flex items-center gap-2 text-sm leading-6 font-medium">
                <LoaderCircle
                  v-if="indeterminate"
                  class="size-4 animate-spin motion-reduce:animate-none"
                  aria-hidden="true"
                />
                {{ indeterminate ? '总量未知' : '确定进度' }}
              </p>
              <Badge variant="outline" :class="currentProgressState.class">{{ currentProgressState.label }}</Badge>
            </div>
            <Progress :model-value="progressPercent" :aria-label="progressLabel" />
            <p
              class="text-xs leading-6 text-muted-foreground"
              role="status"
              aria-live="polite"
            >
              {{ progressLabel }}
            </p>
          </div>
          <div class="flex flex-wrap items-center gap-2">
            <Button
              type="button"
              variant="outline"
              class="h-8 px-2"
              :disabled="!indeterminate && completed === total"
              @click="advanceProgress"
            >
              推进 1 项
            </Button>
            <Tooltip>
              <TooltipTrigger as-child>
                <Button
                  type="button"
                  variant="ghost"
                  class="size-8"
                  aria-label="重置进度与加载示例"
                  @click="resetProgress"
                >
                  <RotateCcw class="size-4" aria-hidden="true" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>重置进度与加载示例</TooltipContent>
            </Tooltip>
          </div>
          <div class="flex flex-wrap items-center gap-2" aria-label="切换进度状态">
            <Button
              v-for="state in progressStates"
              :key="state.id"
              type="button"
              :variant="progressState === state.id ? 'secondary' : 'outline'"
              class="h-8 px-2"
              :aria-pressed="progressState === state.id"
              @click="setProgressState(state.id)"
            >
              {{ state.label }}
            </Button>
          </div>
        </div>
        <div class="space-y-4">
          <div class="min-h-24 space-y-2" :aria-busy="showSkeleton">
            <template v-if="showSkeleton">
              <span class="sr-only" role="status">正在加载合成内容。</span>
              <Skeleton class="h-6 w-40" />
              <Skeleton class="h-4 w-full" />
              <Skeleton class="h-4 w-2/3" />
            </template>
            <template v-else>
              <p class="text-sm leading-6 font-medium">合成内容已就绪</p>
              <p class="text-xs leading-6 text-muted-foreground">标题与说明沿用加载前的空间，减少内容跳动。</p>
              <Badge variant="secondary">3 项合成数据</Badge>
            </template>
          </div>
          <Button
            type="button"
            variant="outline"
            class="h-8 px-2"
            :aria-pressed="showSkeleton"
            @click="showSkeleton = !showSkeleton"
          >
            {{ showSkeleton ? '显示加载结果' : '显示加载占位' }}
          </Button>
        </div>
      </CardContent>
    </Card>

    <Card class="min-w-0 gap-0 py-0 shadow-none">
      <CardHeader class="gap-2 p-6">
        <CardTitle class="text-base leading-6 font-semibold">辅助提示、浮层与菜单</CardTitle>
        <CardDescription class="text-sm leading-6">Tooltip 提供短解释，Popover 承载补充内容；右键菜单与可见菜单提供同一组操作。</CardDescription>
      </CardHeader>
      <CardContent class="space-y-6 px-6 pb-6">
        <div class="flex flex-wrap items-center gap-4">
          <Tooltip>
            <TooltipTrigger as-child>
              <Button
                type="button"
                variant="outline"
                class="size-10"
                aria-label="查看辅助提示说明"
              >
                <CircleHelp class="size-4" aria-hidden="true" />
              </Button>
            </TooltipTrigger>
            <TooltipContent>悬停或键盘聚焦时显示短说明。</TooltipContent>
          </Tooltip>
          <Popover>
            <PopoverTrigger as-child>
              <Button type="button" variant="outline" class="h-10 gap-2 px-4">
                <Info class="size-4" aria-hidden="true" />
                查看补充说明
              </Button>
            </PopoverTrigger>
            <PopoverContent class="w-80 max-w-[calc(100vw-2rem)] space-y-2 p-4" align="start">
              <p class="text-sm leading-6 font-semibold">可按需查看的内容</p>
              <p class="text-xs leading-6 text-muted-foreground">此浮层展示完整补充说明。按 Escape 可关闭，焦点返回触发按钮。</p>
              <Badge variant="secondary">Popover · 16px 留白</Badge>
            </PopoverContent>
          </Popover>
          <DropdownMenu>
            <DropdownMenuTrigger as-child>
              <Button type="button" variant="outline" class="h-10 gap-2 px-4">
                <MoreHorizontal class="size-4" aria-hidden="true" />
                条目操作
                <ChevronDown class="size-4" aria-hidden="true" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent class="w-56" align="start">
              <DropdownMenuLabel>合成条目 A</DropdownMenuLabel>
              <DropdownMenuSeparator />
              <DropdownMenuItem @select="selectMenuAction('编辑名称')">
                <Pencil class="size-4" aria-hidden="true" />
                编辑名称
              </DropdownMenuItem>
              <DropdownMenuItem @select="selectMenuAction('复制名称')">
                <Copy class="size-4" aria-hidden="true" />
                复制名称
              </DropdownMenuItem>
              <DropdownMenuItem disabled>
                <Save class="size-4" aria-hidden="true" />
                导出（暂未接入）
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem
                variant="destructive"
                @select="selectMenuAction('移出合成清单')"
              >
                <Trash2 class="size-4" aria-hidden="true" />
                移出合成清单
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
          <ContextMenu>
            <ContextMenuTrigger as-child>
              <Button
                type="button"
                variant="secondary"
                class="h-10 px-4"
                @click="selectMenuAction('右键菜单触发区域')"
              >
                右键此按钮查看同组操作
              </Button>
            </ContextMenuTrigger>
            <ContextMenuContent class="w-56">
              <ContextMenuLabel>合成条目 A</ContextMenuLabel>
              <ContextMenuSeparator />
              <ContextMenuItem @select="selectMenuAction('编辑名称')">
                <Pencil class="size-4" aria-hidden="true" />
                编辑名称
              </ContextMenuItem>
              <ContextMenuItem @select="selectMenuAction('复制名称')">
                <Copy class="size-4" aria-hidden="true" />
                复制名称
              </ContextMenuItem>
              <ContextMenuItem disabled>
                <Save class="size-4" aria-hidden="true" />
                导出（暂未接入）
              </ContextMenuItem>
              <ContextMenuSeparator />
              <ContextMenuItem
                variant="destructive"
                @select="selectMenuAction('移出合成清单')"
              >
                <Trash2 class="size-4" aria-hidden="true" />
                移出合成清单
              </ContextMenuItem>
            </ContextMenuContent>
          </ContextMenu>
        </div>
        <p
          class="break-words text-xs leading-6 text-muted-foreground"
          role="status"
          aria-live="polite"
        >
          {{ menuResult }}
        </p>
        <Separator />
        <Collapsible v-model:open="showDetails" class="space-y-2">
          <CollapsibleTrigger as-child>
            <Button type="button" variant="ghost" class="h-8 gap-2 px-2">
              <ChevronDown v-if="showDetails" class="size-4" aria-hidden="true" />
              <ChevronRight v-else class="size-4" aria-hidden="true" />
              {{ showDetails ? '收起' : '展开' }}控件使用说明
            </Button>
          </CollapsibleTrigger>
          <CollapsibleContent class="space-y-2 rounded-lg border border-border bg-muted p-4">
            <p class="text-xs leading-6 text-muted-foreground">必要的错误和下一步直接显示在区域内；Tooltip 和折叠区补充解释。</p>
            <p class="text-xs leading-6 text-muted-foreground">菜单支持方向键、Enter 和 Escape。禁用项显示原因，分隔线区分常规与危险操作。</p>
          </CollapsibleContent>
        </Collapsible>
      </CardContent>
    </Card>

    <Card class="min-w-0 gap-0 py-0 shadow-none">
      <CardHeader class="gap-2 p-6">
        <CardTitle class="text-base leading-6 font-semibold">侧滑面板与手风琴</CardTitle>
        <CardDescription class="text-sm leading-6">Sheet 按需展示辅助内容；Accordion 组织同一组可逐项展开的说明。</CardDescription>
      </CardHeader>
      <CardContent class="grid min-w-0 grid-cols-1 items-start gap-8 px-6 pb-6 @min-[880px]/feedback:grid-cols-2">
        <div class="space-y-4">
          <Sheet>
            <SheetTrigger as-child>
              <Button type="button" variant="outline" class="h-10 gap-2 px-4">
                <Info class="size-4" aria-hidden="true" />
                打开辅助面板
              </Button>
            </SheetTrigger>
            <SheetContent side="right">
              <SheetHeader>
                <SheetTitle>控件辅助说明</SheetTitle>
                <SheetDescription>侧滑内容使用固定标题、可滚动正文与底部关闭入口。</SheetDescription>
              </SheetHeader>
              <div class="min-h-0 flex-1 space-y-4 overflow-y-auto px-6">
                <Badge variant="secondary">Sheet · 只读合成内容</Badge>
                <p class="text-sm leading-6">焦点保持在打开的面板内。按 Escape 或关闭按钮可返回触发入口。</p>
                <Separator />
                <p class="text-sm leading-6">辅助面板适合帮助与上下文详情。需要保存草稿的编辑使用 Dialog 范式。</p>
              </div>
              <SheetFooter>
                <SheetClose as-child>
                  <Button type="button" @click="sheetRead = true">已阅读并关闭</Button>
                </SheetClose>
              </SheetFooter>
            </SheetContent>
          </Sheet>
          <p class="text-xs leading-6 text-muted-foreground" role="status" aria-live="polite">
            {{ sheetRead ? '已标记辅助说明为已阅读，面板已关闭。' : '打开面板后，可标记已阅读并返回当前控件。' }}
          </p>
        </div>
        <Accordion type="single" collapsible default-value="purpose" class="min-w-0">
          <AccordionItem value="purpose">
            <AccordionTrigger>何时使用 Accordion？</AccordionTrigger>
            <AccordionContent class="text-xs text-muted-foreground">同一组说明可逐项展开时使用。当前为单项展开模式，再次点击标题可收起。</AccordionContent>
          </AccordionItem>
          <AccordionItem value="keyboard">
            <AccordionTrigger>如何使用键盘？</AccordionTrigger>
            <AccordionContent class="text-xs text-muted-foreground">使用 Tab 聚焦标题，Enter 或空格展开内容；方向键在标题之间移动。</AccordionContent>
          </AccordionItem>
          <AccordionItem value="disabled" disabled>
            <AccordionTrigger>禁用项 · 暂无补充内容</AccordionTrigger>
            <AccordionContent>此项用于展示不可展开的控件状态。</AccordionContent>
          </AccordionItem>
        </Accordion>
      </CardContent>
    </Card>

    <Card class="min-w-0 gap-0 py-0 shadow-none">
      <CardHeader class="gap-2 p-6">
        <CardTitle class="text-base leading-6 font-semibold">编辑、危险确认与短提示</CardTitle>
        <CardDescription class="text-sm leading-6">Dialog 保留本地草稿，AlertDialog 明确操作影响；Sonner 提供轻量反馈。</CardDescription>
      </CardHeader>
      <CardContent class="space-y-6 px-6 pb-6">
        <div class="grid min-w-0 grid-cols-1 items-start gap-8 @min-[880px]/feedback:grid-cols-2">
          <div class="space-y-4">
            <Dialog :open="editorOpen" @update:open="updateEditorOpen">
              <DialogTrigger as-child>
                <Button type="button" variant="outline" class="h-10 gap-2 px-4">
                  <Pencil class="size-4" aria-hidden="true" />
                  打开编辑弹窗
                </Button>
              </DialogTrigger>
              <DialogContent>
                <DialogHeader>
                  <DialogTitle>编辑合成条目名称</DialogTitle>
                  <DialogDescription>保存仅更新当前预览；取消或关闭后保留原名称。</DialogDescription>
                </DialogHeader>
                <form class="space-y-6" novalidate @submit.prevent="saveDraft">
                  <Field :data-invalid="Boolean(titleError)">
                    <FieldLabel :for="titleId">条目名称（必填）</FieldLabel>
                    <Input
                      :id="titleId"
                      v-model="draftTitle"
                      :aria-invalid="Boolean(titleError)"
                      :aria-describedby="`${titleId}-help${titleError ? ` ${titleId}-error` : ''}`"
                      aria-required="true"
                      @update:model-value="titleError = ''"
                    />
                    <FieldDescription :id="`${titleId}-help`">输入仅存于此页内存。试试清空名称后保存以查看字段错误。</FieldDescription>
                    <FieldError v-if="titleError" :id="`${titleId}-error`">{{ titleError }}</FieldError>
                  </Field>
                  <DialogFooter>
                    <DialogClose as-child>
                      <Button type="button" variant="outline">取消编辑</Button>
                    </DialogClose>
                    <Button type="submit">保存名称</Button>
                  </DialogFooter>
                </form>
              </DialogContent>
            </Dialog>
            <p
              class="break-words text-xs leading-6 text-muted-foreground"
              role="status"
              aria-live="polite"
            >
              {{ editorResult }}
            </p>
          </div>
          <div class="space-y-4">
            <AlertDialog>
              <AlertDialogTrigger as-child>
                <Button
                  type="button"
                  variant="destructive"
                  class="h-10 gap-2 px-4"
                  :disabled="syntheticCount === 0"
                >
                  <Trash2 class="size-4" aria-hidden="true" />
                  清空合成条目
                </Button>
              </AlertDialogTrigger>
              <AlertDialogContent>
                <AlertDialogHeader>
                  <AlertDialogTitle>清空 {{ syntheticCount }} 项合成条目？</AlertDialogTitle>
                  <AlertDialogDescription>确认后，本页演示清单的数量变为 0。可通过“重置编辑与确认示例”恢复 3 项。</AlertDialogDescription>
                </AlertDialogHeader>
                <AlertDialogFooter>
                  <AlertDialogCancel @click="dangerResult = '已取消清空，合成条目数量保持不变。'">保留条目</AlertDialogCancel>
                  <AlertDialogAction
                    variant="destructive"
                    @click="clearSyntheticItems"
                  >
                    确认清空 {{ syntheticCount }} 项
                  </AlertDialogAction>
                </AlertDialogFooter>
              </AlertDialogContent>
            </AlertDialog>
            <p
              class="text-xs leading-6 text-muted-foreground tabular-nums"
              role="status"
              aria-live="polite"
            >
              {{ dangerResult }}
            </p>
          </div>
        </div>
        <Button
          type="button"
          variant="ghost"
          class="h-8 gap-2 px-2"
          @click="resetDialogs"
        >
          <RotateCcw class="size-4" aria-hidden="true" />
          重置编辑与确认示例
        </Button>
        <Separator />
        <div class="space-y-4">
          <div class="flex flex-wrap items-center gap-2">
            <Button
              type="button"
              variant="outline"
              class="h-10 px-4"
              @click="showToast('success')"
            >
              成功短提示
            </Button>
            <Button
              type="button"
              variant="outline"
              class="h-10 px-4"
              @click="showToast('info')"
            >
              信息短提示
            </Button>
            <Button
              type="button"
              variant="outline"
              class="h-10 px-4"
              @click="showToast('error')"
            >
              错误短提示
            </Button>
          </div>
          <p
            class="text-xs leading-6 text-muted-foreground"
            role="status"
            aria-live="polite"
          >
            {{ toastResult }}
          </p>
        </div>
      </CardContent>
    </Card>
  </section>
</template>
