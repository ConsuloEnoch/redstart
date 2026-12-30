<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'
import { AlertCircle, ListFilter } from '@lucide/vue'
import { Alert, AlertDescription } from '@/components/ui/alert'
import {
  AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import { suppressNativeViews } from '../nativeViews'
import { useLibraryStore } from '../stores/library'
import VectorIndexManager from './VectorIndexManager.vue'

type Action = 'optimize' | 'rebuild'
const props = defineProps<{ disabled: boolean; size: (bytes: number) => string; snapshots: number }>()
const emit = defineEmits<{
  start: [operation: 'index-status' | 'index-check' | 'index-write', args?: Record<string, unknown>]
}>()
const library = useLibraryStore()
const vectorMaintenance = Boolean(window.shiliao?.vector?.maintenance)
const status = computed(() => library.indexStatus)
const warnings = computed(() => library.value.indexWarnings ?? [])
const names = { optimize: '补建大库索引', rebuild: '重建全文索引' }
const labels: Record<string, string> = {
  idx_pages_meta: '按版本与状态筛选', idx_pages_id_doc: '页与文献关联',
  idx_pages_source: '原件定位', idx_pages_legacy_seg: '旧分词识别',
  idx_pages_eligible: '有效正文筛选', idx_chunk_sets_document: '文献向量覆盖',
  idx_parse_page: '解析记录关联',
}
const action = ref<Action | null>(null)
const checked = ref(false)
const overlay = 'index-maintenance-' + useId()
const missing = computed(() => status.value?.missing_indexes ?? [])
const token = computed(() => action.value === 'optimize' ? status.value?.optimizeToken : status.value?.rebuildToken)
let opener: HTMLElement | null = null

function show(kind: Action) {
  if (!status.value || props.disabled) return
  opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
  checked.value = false
  action.value = kind
}
function submit() {
  if (!checked.value || !token.value || !action.value || props.disabled) return
  const args = { token: token.value, confirmed: true }
  action.value = null
  emit('start', 'index-write', args)
}
function restoreFocus(event: Event) {
  event.preventDefault()
  void nextTick(() => { if (opener?.isConnected) opener.focus() })
}
watch(action, value => suppressNativeViews(!!value, overlay), { flush: 'sync' })
watch(() => [library.value.generation, status.value], () => { action.value = null })
onBeforeUnmount(() => suppressNativeViews(false, overlay))
</script>

<template>
  <Card class="min-w-0 gap-4">
    <CardHeader class="gap-2">
      <h2 class="flex items-center gap-2 text-base font-semibold leading-6">
        <ListFilter class="size-6 shrink-0" aria-hidden="true" />检索索引
      </h2>
      <Alert v-if="!status && warnings.length" class="border-warning/30 bg-warning-soft text-warning">
        <AlertCircle aria-hidden="true" />
        <AlertDescription class="text-sm text-warning">{{ warnings.join('') }}</AlertDescription>
      </Alert>
      <p v-if="!status" class="text-muted-foreground">先检查缺失的索引和旧分词页数，再选择维护方式。检查不会改写资料库。</p>
      <template v-else>
        <dl class="flex min-w-0 flex-wrap gap-6 tabular-nums">
          <div class="grid gap-2">
            <dt class="text-xs text-muted-foreground">缺少大库索引</dt>
            <dd class="m-0 font-semibold">{{ missing.length }} 项</dd>
          </div>
          <div class="grid gap-2">
            <dt class="text-xs text-muted-foreground">旧分词页数 / 总页数</dt>
            <dd class="m-0 font-semibold">{{ status.legacy_pages.toLocaleString() }} / {{ status.pages.toLocaleString() }}</dd>
          </div>
          <div class="grid gap-2">
            <dt class="text-xs text-muted-foreground">数据库大小</dt>
            <dd class="m-0 font-semibold">{{ size(status.database_bytes) }}</dd>
          </div>
          <div class="grid gap-2">
            <dt class="text-xs text-muted-foreground">所在盘可用空间</dt>
            <dd class="m-0 font-semibold">{{ size(status.free_bytes) }}</dd>
          </div>
        </dl>
        <p v-if="missing.length" class="break-words text-xs text-muted-foreground">
          待补建 · {{ missing.map(name => labels[name] ?? name).join('、') }}
        </p>
        <p v-if="status.legacy_pages">建议直接重建全文索引，更新旧分词时会一起补建大库索引。</p>
        <p v-else-if="missing.length">仅缺少性能索引，补建即可，无需重新分词。</p>
        <p v-else class="text-success">大库索引齐全，未发现旧分词。</p>
      </template>
    </CardHeader>
    <CardContent class="flex flex-wrap gap-2">
      <Button variant="outline" :disabled="disabled" @click="emit('start', 'index-status')">检查索引</Button>
      <Button variant="outline" :disabled="disabled || !status?.optimizeToken" @click="show('optimize')">补建大库索引</Button>
      <Button variant="outline" :disabled="disabled || !status?.rebuildToken" @click="show('rebuild')">重建全文索引</Button>
      <Button variant="outline" :disabled="disabled" @click="emit('start', 'index-check')">校验全文索引</Button>
      <VectorIndexManager v-if="vectorMaintenance" library-entry :disabled="disabled" />
    </CardContent>
  </Card>

  <AlertDialog :open="!!action" @update:open="!$event && (action = null)">
    <AlertDialogContent
      v-if="action && status"
      class="import-modern flex max-h-[calc(100dvh-2rem)] w-[calc(100vw-2rem)] min-w-0 max-w-lg flex-col overflow-hidden"
      @close-auto-focus="restoreFocus"
    >
      <AlertDialogHeader class="shrink-0 gap-2">
        <AlertDialogTitle>{{ names[action] }}</AlertDialogTitle>
        <AlertDialogDescription>此操作会写入当前数据库。请先创建并验证完整快照。</AlertDialogDescription>
      </AlertDialogHeader>
      <div class="-mx-2 grid min-h-0 gap-4 overflow-y-auto p-2 text-sm leading-6 wrap-anywhere">
        <div class="grid gap-2 rounded-md bg-muted p-4">
          <strong>{{ library.value.name }}</strong>
          <p class="font-mono text-xs">{{ library.value.path }}</p>
          <p>数据库 {{ size(status.database_bytes) }}，所在盘可用 {{ size(status.free_bytes) }}</p>
        </div>
        <p v-if="action === 'optimize'">补建 {{ missing.length }} 项性能索引并更新查询计划，保留现有分词。</p>
        <p v-else>
          补齐性能索引，更新 {{ status.legacy_pages.toLocaleString() }} 页旧分词，再重建并校验全文索引。
          保留原件、正式正文和校对记录，无需重新识别。
        </p>
        <p>大库可能耗时较长。取消后保留已完成的索引和已提交的分词批次，可重新检查后继续。</p>
        <p v-if="!snapshots" class="text-warning">当前库的备份目录中没有完整快照。</p>
        <label class="flex items-start gap-2">
          <Checkbox v-model="checked" class="shrink-0" />
          <span>我已核对目标库并保留可用的完整备份。</span>
        </label>
      </div>
      <AlertDialogFooter class="shrink-0 flex-wrap gap-2">
        <AlertDialogCancel>取消</AlertDialogCancel>
        <Button :disabled="disabled || !checked || !token" @click="submit">确认{{ names[action] }}</Button>
      </AlertDialogFooter>
    </AlertDialogContent>
  </AlertDialog>
</template>
