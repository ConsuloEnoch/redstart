<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { Alert, AlertDescription } from './ui/alert'
import { Button } from './ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger } from './ui/dialog'
import { Input } from './ui/input'
import { Progress } from './ui/progress'
import { estimatedCost, estimatedDuration } from '../domain/ocrUsage'
import { useSettingsOverlay } from './useSettingsOverlay'
import type { OcrBatchUsage } from '../../electron/contracts'

const props = defineProps<{ generation: string }>()
const usage = window.shiliao?.tasks.usage
const open = ref(false)
const overlay = useSettingsOverlay()
const rows = ref<OcrBatchUsage[]>([])
const price = ref('')
const busy = ref(false)
const offset = ref(0)
const more = ref(false)
const error = ref('')
let ticket = 0
let timer = 0

function fileSize(bytes = 0) {
  return bytes >= 1024 * 1024
    ? (bytes / (1024 * 1024)).toFixed(2) + ' MiB'
    : Math.ceil(bytes / 1024) + ' KiB'
}

async function load(start = offset.value) {
  if (!open.value || !usage || busy.value || document.hidden) return
  const serial = ++ticket
  busy.value = true
  try {
    const result = await usage(props.generation, start)
    if (serial !== ticket) return
    rows.value = result.rows
    offset.value = result.offset
    more.value = result.more
    error.value = ''
  } catch (exception) {
    if (serial === ticket) error.value = exception instanceof Error ? exception.message : String(exception)
  } finally {
    if (serial === ticket) busy.value = false
  }
}
function reset() {
  ticket++
  window.clearInterval(timer)
  rows.value = []
  busy.value = false
  more.value = false
  offset.value = 0
  error.value = ''
}
watch(open, show => {
  overlay('ocr-usage', show)
  reset()
  if (!show) return
  void load()
  timer = window.setInterval(() => {
    if (rows.value.some(row => row.active)) void load()
  }, 4000)
})
watch(() => props.generation, () => { open.value = false; price.value = ''; reset() })
onBeforeUnmount(reset)
</script>

<template>
  <Dialog v-if="usage" v-model:open="open">
    <DialogTrigger as-child>
      <Button variant="outline" size="sm">OCR 用量</Button>
    </DialogTrigger>
    <DialogContent class="import-modern flex min-w-0 max-w-2xl flex-col text-sm leading-6">
      <DialogHeader class="gap-2 pr-8">
        <DialogTitle>按批次核对 OCR 用量</DialogTitle>
        <DialogDescription>
          记录本机发起的提交尝试。未确认、失败或取消的请求也可能计费。以服务商账单为准。
        </DialogDescription>
      </DialogHeader>
      <div class="-mx-2 grid min-h-0 gap-4 overflow-y-auto px-2">
        <label class="grid gap-2 font-medium">
          试算单价（元／页）
          <Input v-model="price" inputmode="decimal" placeholder="可选，对下列批次按同一单价试算" />
        </label>
        <Alert v-if="error" variant="destructive">
          <AlertDescription>{{ error }}</AlertDescription>
        </Alert>
        <p v-if="!rows.length && !error" class="text-muted-foreground">
          {{ busy ? '正在读取记录…' : '暂无可核对的 OCR 批次。' }}
        </p>
        <section v-for="row in rows" :key="row.submission_id" class="grid min-w-0 gap-2 border-t border-border pt-4 tabular-nums wrap-anywhere">
          <h3 class="font-medium">批次 #{{ row.number }} · {{ row.title }} · {{ row.models.join('、') }}</h3>
          <template v-if="row.documents">
            <p>
              文献完成 {{ row.done_documents ?? 0 }} / {{ row.documents }} 篇
              <span v-if="row.problem_documents"> · 失败或部分完成 {{ row.problem_documents }} 篇</span>
              <span v-if="row.cancelled_documents"> · 已取消 {{ row.cancelled_documents }} 篇</span>
            </p>
            <Progress
              class="h-2" :model-value="100 * (row.done_documents ?? 0) / row.documents"
              :aria-label="'批次 #' + row.number + ' 已完成文献'"
              :aria-valuetext="(row.done_documents ?? 0) + ' / ' + row.documents + ' 篇'"
            />
          </template>
          <template v-if="row.recorded">
            <p>提交 {{ row.attempts }} 片（{{ row.pages }} 页） · 成功返回 {{ row.completed }} 页 · 复用 {{ row.reused_fragments }} 片（{{ row.reused }} 页）</p>
            <p v-if="row.measured_fragments">
              已记录 {{ row.measured_fragments }} 片文件大小 · 合计 {{ fileSize(row.file_bytes) }} · 最大 {{ fileSize(row.largest_file_bytes) }}
            </p>
            <p :class="{ 'text-warning': row.failed || row.unknown }">沿用远端任务 {{ row.resumed }} 片 · 失败 {{ row.failed }} 片 · 结果未明 {{ row.unknown }} 片</p>
            <p v-if="row.note_blocks">从版面补入 {{ row.note_blocks }} 条脚注或刊印出处</p>
            <p v-if="row.review_pages" class="text-warning">
              建议核对 {{ row.review_pages }} 页的重复段、数字或空白
              <span v-if="row.first_review"> · 首处为文献 #{{ row.first_review.doc_id }} 的扫描第 {{ row.first_review.page }} 页</span>
            </p>
            <p class="text-muted-foreground">
              估算费用 {{ estimatedCost(price, row.pages) }}
              <span v-if="row.active"> · 剩余处理时间 {{ estimatedDuration(row.remaining_seconds) }}</span>
            </p>
          </template>
          <p v-else class="text-muted-foreground">暂无可核对的分片用量记录。</p>
        </section>
      </div>
      <DialogFooter class="flex-wrap gap-2">
        <Button v-if="offset" variant="outline" :disabled="busy" @click="load(offset - 10)">上一页</Button>
        <Button v-if="more" variant="outline" :disabled="busy" @click="load(offset + 10)">下一页</Button>
        <Button variant="outline" :disabled="busy" @click="load()">刷新用量</Button>
        <Button @click="open = false">关闭</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
</template>
