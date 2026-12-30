<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { Button } from './ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger } from './ui/dialog'
import { Input } from './ui/input'
import { Progress } from './ui/progress'
import { findPendingOcr } from '../domain/ocrPreview'
import { useWorkbenchStore } from '../stores/workbench'
import { useCatalogueOverlay } from './useCatalogueOverlay'

const emit = defineEmits<{ process: [ids: number[]] }>()
const store = useWorkbenchStore()
const overlay = useCatalogueOverlay()
const available = !!window.shiliao?.catalogue.pendingOcr
const open = ref(false)
const loading = ref(false)
const applying = ref(false)
const checked = ref(0)
const limit = ref('')
const error = ref('')
const result = shallowRef<Awaited<ReturnType<typeof findPendingOcr>>>()
const maximum = computed(() => Math.min(result.value?.ids.length ?? 0, 50_000))
const count = computed(() => /^\d+$/.test(limit.value) ? Number(limit.value) : 0)
const valid = computed(() => count.value > 0 && count.value <= maximum.value)
let controller: AbortController | undefined

function stop() {
  controller?.abort()
  controller = undefined
  loading.value = false
}

async function scan() {
  stop()
  const current = controller = new AbortController()
  error.value = ''
  checked.value = 0
  result.value = undefined
  loading.value = true
  try {
    const value = await findPendingOcr(store.generation, [...store.resultIds], current.signal,
      done => { checked.value = done })
    if (current.signal.aborted) return
    result.value = value
    limit.value = String(maximum.value)
  } catch (exc) {
    if (!current.signal.aborted) error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (controller === current) loading.value = false
  }
}

async function scope() {
  if (!result.value || !result.value.ids.length || applying.value) return
  applying.value = true
  try {
    if (await store.scopeOcr(result.value.ids)) open.value = false
    else error.value = store.validationError || '未能圈定待处理文献，请重试。'
  } finally {
    applying.value = false
  }
}

async function process() {
  if (!result.value || !valid.value) return
  const ids = result.value.ids.slice(0, count.value)
  open.value = false
  await nextTick()
  emit('process', ids)
}

watch(open, show => {
  overlay('pending-ocr', show)
  if (show) void scan()
  else stop()
}, { flush: 'sync' })
watch(() => [store.generation, store.queryRevision], () => { open.value = false })
onBeforeUnmount(stop)
</script>

<template>
  <Dialog v-if="available" v-model:open="open">
    <DialogTrigger as-child>
      <Button type="button" size="sm" variant="outline" :disabled="store.loading || !store.total">
        待 OCR
      </Button>
    </DialogTrigger>
    <DialogContent class="import-modern flex min-w-0 max-w-lg flex-col text-sm leading-6">
      <DialogHeader class="shrink-0 gap-2 pr-8">
        <DialogTitle>筛选待 OCR 文献</DialogTitle>
        <DialogDescription>
          从当前结果的 {{ store.total.toLocaleString() }} 部文献中查找采用版缺失或失败的 PDF 和图片页。仅在本机核对。
        </DialogDescription>
      </DialogHeader>
      <div class="-mx-2 grid min-h-0 min-w-0 gap-4 overflow-y-auto px-2 tabular-nums">
        <template v-if="loading">
          <p role="status">已核对 {{ checked.toLocaleString() }} / {{ store.total.toLocaleString() }} 部</p>
          <Progress :model-value="100 * checked / Math.max(1, store.total)" class="h-2" aria-label="待 OCR 核对进度" />
        </template>
        <template v-else-if="result?.ids.length">
          <div class="grid gap-2 rounded-md bg-muted p-4" role="status">
            <p class="font-medium">待补 {{ result.ids.length.toLocaleString() }} 部，共 {{ result.pending.toLocaleString() }} 页</p>
            <p>其中 {{ result.failed.toLocaleString() }} 页识别失败。已跳过附件和人工校对页。</p>
          </div>
          <label class="grid min-w-0 gap-2">
            本次处理篇数
            <Input v-model="limit" inputmode="numeric" :aria-invalid="!valid" :disabled="applying" />
            <span class="text-xs text-muted-foreground">
              按当前结果顺序取前几篇，最多 {{ maximum.toLocaleString() }} 篇。下一步可选模型、范围和试算用量。
            </span>
          </label>
          <p v-if="!valid" class="text-destructive" role="alert">请填写 1 到 {{ maximum.toLocaleString() }} 之间的整数。</p>
          <p class="text-xs text-muted-foreground">“仅查看待补文献”会圈定全部待补结果，清空原勾选。可随时取消圈定。</p>
        </template>
        <p v-else-if="result" role="status">当前结果中没有待补的扫描页。</p>
        <p v-if="error" role="alert" class="wrap-anywhere text-destructive">{{ error }}</p>
      </div>
      <DialogFooter class="shrink-0 flex-wrap gap-2">
        <Button type="button" variant="outline" :disabled="applying" @click="open = false">{{ loading ? '停止核对' : '关闭' }}</Button>
        <Button v-if="error || result && !result.ids.length" type="button" :variant="result?.ids.length ? 'outline' : 'default'" @click="scan">重新核对</Button>
        <template v-if="result?.ids.length">
          <Button type="button" variant="outline" :disabled="applying" @click="scope">仅查看待补文献</Button>
          <Button type="button" :disabled="!valid || applying" @click="process">设置补 OCR</Button>
        </template>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
