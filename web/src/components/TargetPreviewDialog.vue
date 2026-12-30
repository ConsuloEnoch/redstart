<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useId, watch } from 'vue'
import { AlertCircle, Info, RotateCw, Trash2, X } from '@lucide/vue'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import {
  AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Skeleton } from '@/components/ui/skeleton'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { useLibraryStore } from '../stores/library'
import { useWorkbenchStore } from '../stores/workbench'
import { usePanelStore } from '../stores/panels'
import type { DemoDocument } from '../domain/catalogue'
import type { DeletePreview } from '../../electron/contracts'
import TargetPreviewList from './TargetPreviewList.vue'

const props = defineProps<{ kind: 'export' | 'cite' | 'tags' | 'delete' | 'more'; targets: DemoDocument[] }>()
const emit = defineEmits<{ close: [] }>()
const library = useLibraryStore(), store = useWorkbenchStore(), panels = usePanelStore()
const id = useId()
const epoch = library.value.generation
const deleting = props.kind === 'delete' && library.ready
const targets = props.targets.map(({ id, title, pages, publisher }) => ({ id, title, pages, publisher }))
const ids = targets.map(doc => doc.id)
const preview = ref<DeletePreview | null>(null)
const error = ref('')
const loading = ref(false)
const busy = ref(false)
const confirmed = ref(false)
const body = ref<HTMLElement>()
const closeButton = ref<InstanceType<typeof Button>>()
const opener = document.activeElement
let disposed = false

const title = computed(() => ({ export: '正文导出目标', cite: '引用信息预览', tags: '标签编辑目标', delete: '删除影响预览', more: '勾选目标' }[props.kind]))
const unavailable = computed(() => ({
  export: {
    description: '正文导出暂未接入桌面端。此处只列出目标，不会创建导出文件。可使用 CLI 按文献 ID 导出，每部生成一个 Markdown 文件。',
    commands: ['sk export <库> --doc <文献ID>'],
  },
  cite: {
    description: '批量引用生成暂未接入此入口。此处只列出目标，不是可直接使用的学术引用。可使用 CLI 生成引用，并按需要指定扫描页与引用风格。',
    commands: ['sk cite <库> <文献ID> --style gb', 'sk cite <库> <文献ID> --page <扫描页> --style gb'],
  },
  tags: {
    description: '标签编辑暂未接入桌面端。此处只列出目标，不会修改文献标签。可使用 CLI 查看、添加或移除标签。',
    commands: ['sk tag <库> list <文献ID>', 'sk tag <库> add <文献ID> <标签>', 'sk tag <库> remove <文献ID> <标签>'],
  },
  delete: null,
  more: null,
}[props.kind]))
const rows = computed(() => preview.value?.rows.map(row => ({
  id: row.id, title: row.title, pages: row.page_count,
})) ?? targets)
const pages = computed(() => preview.value?.pages ?? targets.reduce((sum, doc) => sum + doc.pages, 0))
const current = computed(() => library.value.generation === epoch && library.ready)
const blocked = computed(() => {
  if (!current.value) return '资料库已切换，请在当前库重新选择文献。'
  if (library.active) return '有未结束的任务，请等待任务结束后再删除。'
  if (panels.allTabs.some(tab => tab.dirty && ids.includes(Number(tab.state.docId))))
    return '目标文献有未保存的编辑，请先处理阅览标签中的修改。'
  if (preview.value?.draftCount) return '目标文献有未提交的草稿，请先保存正文或明确放弃草稿，再重新预览。'
  return ''
})
const canConfirm = computed(() => deleting && !!preview.value && !loading.value && !busy.value && !blocked.value && !error.value)
watch(blocked, () => { confirmed.value = false }, { flush: 'sync' })

function close() {
  if (!busy.value) emit('close')
}
function focusClose(event: Event) {
  event.preventDefault()
  const button = closeButton.value?.$el as HTMLElement | undefined
  button?.focus()
}
function restoreFocus(event: Event) {
  if (opener instanceof HTMLElement && opener.isConnected && opener !== document.body) {
    event.preventDefault()
    opener.focus()
  }
}
function report(exc: unknown) {
  preview.value = null
  confirmed.value = false
  error.value = exc instanceof Error ? exc.message : String(exc)
  void nextTick(() => { if (body.value) body.value.scrollTop = 0 })
}

async function loadPreview() {
  if (!deleting || !current.value || loading.value || busy.value) return
  confirmed.value = false
  error.value = ''
  preview.value = null
  loading.value = true
  try {
    const api = window.shiliao?.catalogue
    if (!api?.deletePreview || !api.deleteConfirm) throw new Error('当前宿主无法核对删除影响，请重新打开桌面端。')
    const result = await api.deletePreview(epoch, [...ids])
    if (disposed || !current.value) return
    const received = new Set(result.rows.map(row => row.id))
    if (!ids.length || !result.token || result.keep_files !== true || result.confirmation_required !== true ||
      !Number.isSafeInteger(result.draftCount) || result.draftCount < 0 ||
      result.rows.length !== ids.length || received.size !== ids.length || ids.some(key => !received.has(key)) ||
      result.rows.reduce((sum, row) => sum + row.page_count, 0) !== result.pages) {
      throw new Error('删除预览与固定目标不一致，请重新预览。')
    }
    preview.value = result
  } catch (exc) {
    if (!disposed && current.value) report(exc)
  } finally {
    loading.value = false
  }
}

async function remove() {
  if (!canConfirm.value || !confirmed.value || !preview.value) return
  busy.value = true
  try {
    const result = await window.shiliao!.catalogue.deleteConfirm!(epoch, preview.value.token, true)
    if (!current.value || result.library.generation !== epoch) {
      emit('close')
      return
    }
    library.accept(result.library)
    for (const tab of [...panels.allTabs]) if (ids.includes(Number(tab.state.docId))) panels.close(tab.id, true)
    store.clearSelection()
    await store.refreshReal()
    emit('close')
  } catch (exc) {
    if (current.value) report(exc)
  } finally {
    busy.value = false
  }
}

onMounted(loadPreview)
onBeforeUnmount(() => { disposed = true })
</script>

<template>
  <AlertDialog v-if="deleting" :open="true" @update:open="!$event && close()">
    <AlertDialogContent class="import-modern flex min-w-0 max-w-2xl flex-col overflow-hidden" @close-auto-focus="restoreFocus">
      <AlertDialogHeader class="shrink-0">
        <AlertDialogTitle>删除影响预览</AlertDialogTitle>
        <AlertDialogDescription class="dialog-summary">
          已固定 {{ targets.length }} 部文献<template v-if="preview">，共 {{ pages }} 页</template>。仅删除库记录，磁盘原件保留。
        </AlertDialogDescription>
      </AlertDialogHeader>

      <div ref="body" class="target-dialog-body grid min-h-0 min-w-0 gap-4 overflow-y-auto wrap-anywhere text-sm leading-6"
        :aria-busy="loading">
        <div v-if="loading" class="grid gap-2" role="status">
          正在核对文献和草稿…
          <Skeleton class="h-16 w-full" />
        </div>
        <Alert v-if="blocked || error" variant="destructive">
          <AlertCircle aria-hidden="true" />
          <AlertDescription class="grid justify-items-start gap-2 text-sm">
            {{ blocked || error }}
            <Button v-if="current && !library.active && (error || preview?.draftCount)" variant="outline" size="sm"
              :disabled="loading || busy" @click="loadPreview">
              <RotateCw class="size-4" aria-hidden="true" />重新预览
            </Button>
          </AlertDescription>
        </Alert>
        <TargetPreviewList v-if="preview" :targets="rows" />
        <div class="grid gap-2">
          <label :for="id + '-keep'" class="keep-files flex items-center gap-2">
            <Checkbox :id="id + '-keep'" :model-value="true" disabled />保留磁盘原件（默认）
          </label>
          <p class="text-muted-foreground">桌面端不提供彻底删除原件。删除前会保存数据库恢复快照。</p>
        </div>
      </div>

      <AlertDialogFooter class="shrink-0 flex-col gap-4 border-t pt-4 sm:flex-col">
        <label :for="id + '-confirm'" class="flex items-center gap-2 text-sm leading-6">
          <Checkbox :id="id + '-confirm'" :model-value="confirmed" :disabled="!canConfirm"
            @update:model-value="confirmed = $event === true" />
          已核对上述固定目标，确认删除这些库记录
        </label>
        <div class="flex flex-wrap justify-end gap-2">
          <AlertDialogCancel class="font-sans" :disabled="busy">取消</AlertDialogCancel>
          <Button type="button" variant="destructive" :disabled="!canConfirm || !confirmed" @click="remove">
            <Trash2 class="size-4" aria-hidden="true" />{{ busy ? '正在删除…' : '确认删除库记录' }}
          </Button>
        </div>
      </AlertDialogFooter>
    </AlertDialogContent>
  </AlertDialog>

  <Dialog v-else :open="true" @update:open="!$event && close()">
    <DialogContent class="import-modern flex min-w-0 max-w-2xl flex-col" :show-close-button="false" @open-auto-focus="focusClose" @close-auto-focus="restoreFocus">
      <DialogHeader class="shrink-0">
        <DialogTitle>{{ title }}</DialogTitle>
        <DialogDescription class="dialog-summary">已固定 {{ targets.length }} 部文献，共 {{ pages }} 页。后续勾选变化不会改变本次目标。</DialogDescription>
      </DialogHeader>
      <TooltipProvider>
        <Tooltip>
          <TooltipTrigger as-child>
            <Button variant="ghost" size="icon" type="button" class="absolute top-4 right-4 text-muted-foreground"
              aria-label="关闭对话框" @click="close"><X class="size-4" aria-hidden="true" /></Button>
          </TooltipTrigger>
          <TooltipContent>关闭对话框</TooltipContent>
        </Tooltip>
      </TooltipProvider>
      <div class="target-dialog-body grid min-h-0 min-w-0 gap-4 overflow-y-auto wrap-anywhere text-sm leading-6">
        <section v-if="unavailable" class="grid gap-4" aria-label="功能限制与 CLI 替代用法">
          <Alert class="bg-info-soft">
            <Info aria-hidden="true" />
            <AlertTitle>暂未接入</AlertTitle>
            <AlertDescription class="text-sm">{{ unavailable.description }}</AlertDescription>
          </Alert>
          <p>手动执行时，请把占位符换成资料库路径、目标 ID 等实际值，含空格的参数需加引号。</p>
          <div class="grid gap-2 rounded-md bg-muted p-4">
            <code v-for="command in unavailable.commands" :key="command" class="font-mono">{{ command }}</code>
          </div>
          <p class="text-muted-foreground">命令仅供查看，不会由此窗口执行。源码环境可用 <code>python -m src.cli</code> 替换 <code>sk</code>。</p>
        </section>
        <p v-if="kind === 'more'" class="text-muted-foreground">只读预览当前固定目标，不会修改资料或执行批量操作。</p>
        <template v-if="kind === 'delete'">
          <Alert class="bg-info-soft">
            <Info aria-hidden="true" />
            <AlertDescription class="text-sm">当前为演示预览，不执行删除。请打开真实资料库后再核对影响。</AlertDescription>
          </Alert>
          <label :for="id + '-keep'" class="keep-files flex items-center gap-2">
            <Checkbox :id="id + '-keep'" :model-value="true" disabled />保留磁盘原件（默认）
          </label>
        </template>
        <TargetPreviewList :targets="targets" />
      </div>
      <DialogFooter class="shrink-0">
        <Button ref="closeButton" variant="outline" type="button" @click="close">{{ kind === 'delete' ? '取消' : unavailable ? '关闭说明' : '关闭' }}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
