<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { Alert, AlertDescription } from '@/components/ui/alert'
import {
  AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter,
  AlertDialogHeader, AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader } from '@/components/ui/card'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { catalogueRequest } from '../catalogueAdmin'
import { useLibraryStore } from '../stores/library'
import { useWorkbenchStore } from '../stores/workbench'
import { useSettingsOverlay } from './useSettingsOverlay'
import type { TaskSnapshot } from '../../electron/contracts'

type Selection = {
  handle: string
  files: { name: string; columns: Record<string, string>; rows: number }[]
  labels: Record<string, string>
}
const labels = { all: '全部', add: '新建题录', fill: '补空值', same: '一致', conflict: '冲突', unmatched: '未配对' } as const
type Filter = keyof typeof labels
type Preview = {
  token: string; counts: Partial<Record<Filter, number>>; total: number; offset: number; status: Filter
  rows: { ref: string; title: string; identifier: string; state: Filter; reason: string; changes: string[] }[]
}

const library = useLibraryStore()
const store = useWorkbenchStore()
const api = window.shiliao?.cataloguing
const overlay = useSettingsOverlay()
const selection = shallowRef<Selection>()
const mappings = ref<Record<string, string>[]>([])
const preview = shallowRef<Preview>()
const error = ref('')
const message = ref('')
const busy = ref(false)
const confirming = ref(false)
const task = shallowRef<TaskSnapshot>()
const count = computed(() => (preview.value?.counts.add ?? 0) + (preview.value?.counts.fill ?? 0))
const disabled = computed(() => busy.value || library.switchBlocked)
let serial = 0
let timer = 0
let disposed = false

function clear() {
  serial++
  window.clearTimeout(timer)
  error.value = message.value = ''
  busy.value = confirming.value = false
  preview.value = selection.value = task.value = undefined
  mappings.value = []
}
watch(() => library.value.generation, clear)
watch(confirming, open => overlay('catalogue-write', open))
onBeforeUnmount(() => { disposed = true; clear() })

function update(index: number, key: string, value: unknown) {
  mappings.value[index]![key] = value === 0 ? '' : String(value)
  preview.value = undefined
  message.value = ''
}

async function execute(op: 'select' | 'review' | 'apply') {
  if (!api?.chooseTables || disabled.value) return
  if (op === 'select') clear()
  const epoch = library.value.generation
  const request = ++serial
  const current = () => !disposed && serial === request && epoch === library.value.generation
  busy.value = true
  error.value = message.value = ''
  confirming.value = false
  async function follow(snapshot: TaskSnapshot) {
    if (!current()) return
    if (!snapshot.task_id || snapshot.library_generation !== epoch || snapshot.kind !== 'catalogue-table-' + op)
      throw new Error('资料库或批量任务已改变。')
    task.value = snapshot
    if (['failed', 'partial', 'cancelled', 'interrupted'].includes(snapshot.state))
      throw new Error(snapshot.error || snapshot.message)
    if (snapshot.state !== 'done') {
      await new Promise<void>(resolve => { timer = window.setTimeout(resolve, 300) })
      if (current()) await follow(await window.shiliao!.tasks.snapshot(snapshot.task_id))
      return
    }
    const result = snapshot.result!
    if (op === 'select') {
      selection.value = result as Selection
      mappings.value = selection.value.files.map(file => ({ ...file.columns }))
    } else if (op === 'review') {
      preview.value = result as Preview
    } else {
      selection.value = preview.value = undefined
      message.value = '已写入 ' + result.written + ' 条题录，冲突和未配对项未写入。'
      await library.refresh()
      if (current()) await store.refreshReal()
    }
  }
  try {
    const receipt = op === 'select'
      ? await api.chooseTables(epoch)
      : await catalogueRequest<TaskSnapshot>(epoch, 'table-' + op, {
        handle: selection.value!.handle,
        ...(op === 'apply' ? { token: preview.value!.token, confirmed: true } : { mappings: mappings.value }),
      })
    if (receipt) await follow(receipt)
  } catch (exc) {
    if (current()) {
      error.value = exc instanceof Error ? exc.message : String(exc)
      if (op !== 'select') preview.value = undefined
    }
  } finally {
    if (current()) {
      busy.value = false
      task.value = undefined
    }
  }
}
async function filter(status: Filter, offset = 0) {
  if (!preview.value || disabled.value) return
  const request = ++serial
  busy.value = true
  error.value = ''
  try {
    const result = await catalogueRequest<Preview>(library.value.generation, 'table-page', {
      handle: selection.value!.handle, token: preview.value.token, status, offset,
    })
    if (request === serial) preview.value = result
  } catch (exc) {
    if (request === serial) error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (request === serial) busy.value = false
  }
}
async function stop() {
  if (!task.value?.task_id) return
  try { await window.shiliao!.tasks.cancel(task.value.task_id) }
  catch (exc) { error.value = exc instanceof Error ? exc.message : String(exc) }
}
</script>

<template>
  <Card v-if="api?.chooseTables" class="min-w-0 gap-4">
    <CardHeader class="gap-2">
      <h2 class="text-base font-semibold leading-6">批量编目</h2>
      <p class="text-muted-foreground">用一份目录补录，或选两份表先比对。支持 XLSX、CSV、TSV、JSON、JSONL、YAML 和 Markdown 题录头。</p>
    </CardHeader>
    <CardContent class="grid min-w-0 gap-4">
      <div class="flex min-w-0 flex-wrap items-center gap-2">
        <Button variant="outline" :disabled="disabled" @click="execute('select')">选择目录表</Button>
        <Button v-if="selection" variant="ghost" :disabled="disabled" @click="clear">清除预览</Button>
        <span v-if="task" role="status">{{ task.message }}</span>
        <Button v-if="task" variant="outline" :disabled="task.phase === 'committing'" @click="stop">停止任务</Button>
      </div>
      <Alert v-if="error" variant="destructive"><AlertDescription>{{ error }}</AlertDescription></Alert>
      <p v-if="message" role="status" class="text-success">{{ message }}</p>
      <template v-if="selection">
        <p class="text-xs text-muted-foreground">用文献 ID、UUID、原件摘要或档号匹配。新建题录须有档号和题名。不会按文件名认领，也不会导入正文。</p>
        <section v-for="(file, index) in selection.files" :key="index" class="grid min-w-0 gap-2">
          <h3 class="font-medium wrap-anywhere">{{ index + 1 }} · {{ file.name }} · {{ file.rows.toLocaleString() }} 行</h3>
          <div class="@container grid min-w-0 gap-4">
            <div class="grid min-w-0 gap-4 @xl:grid-cols-2 @4xl:grid-cols-3">
              <label v-for="(_, key) in file.columns" :key="key" class="grid min-w-0 gap-2 wrap-anywhere">
                {{ key }}
                <Select
                  :model-value="mappings[index]?.[key] || 0"
                  :disabled="disabled"
                  @update:model-value="update(index, key, $event)"
                  @update:open="overlay('mapping-' + index + '-' + key, $event)"
                >
                  <SelectTrigger class="w-full min-w-0" :aria-label="file.name + ' · ' + key"><SelectValue /></SelectTrigger>
                  <SelectContent class="import-modern">
                    <SelectItem :value="0">忽略此列</SelectItem>
                    <SelectItem v-for="(name, field) in selection.labels" :key="field" :value="field">{{ name }}</SelectItem>
                  </SelectContent>
                </Select>
              </label>
            </div>
          </div>
        </section>
        <div class="flex flex-wrap items-center gap-2">
          <Button :variant="preview ? 'outline' : 'default'" :disabled="disabled" @click="execute('review')">比对并预览</Button>
          <Button v-if="preview" :disabled="disabled || !count" @click="confirming = true">写入 {{ count }} 条</Button>
        </div>
      </template>
      <template v-if="preview">
        <div class="flex flex-wrap gap-2" role="group" aria-label="比对结果">
          <Button
            v-for="(label, key) in labels" :key="key" size="sm"
            :variant="preview.status === key ? 'secondary' : 'ghost'"
            :aria-pressed="preview.status === key" :disabled="disabled" @click="filter(key)"
          >{{ label }} {{ key === 'all' ? Object.values(preview.counts).reduce((sum, n) => sum + (n || 0), 0) : preview.counts[key] || 0 }}</Button>
        </div>
        <p v-if="!preview.rows.length" class="text-muted-foreground">此类没有记录。</p>
        <ul class="m-0 grid min-w-0 list-none gap-4 p-0">
          <li v-for="row in preview.rows" :key="row.ref" class="grid gap-2 border-t border-border pt-4 wrap-anywhere">
            <strong class="font-medium">{{ labels[row.state] }} · {{ row.identifier }} {{ row.title }}</strong>
            <p class="text-xs text-muted-foreground">{{ row.ref }}</p>
            <p v-if="!row.changes.length" :class="{ 'text-warning': row.state !== 'same' }">{{ row.reason }}</p>
            <p v-else>{{ row.changes.join('　') }}</p>
          </li>
        </ul>
        <div v-if="preview.total > 20" class="flex flex-wrap items-center gap-2">
          <Button variant="outline" size="sm" :disabled="disabled || !preview.offset" @click="filter(preview.status, preview.offset - 20)">上一页</Button>
          <span>{{ preview.offset + 1 }}–{{ Math.min(preview.total, preview.offset + 20) }} / {{ preview.total }}</span>
          <Button variant="outline" size="sm" :disabled="disabled || preview.offset + 20 >= preview.total" @click="filter(preview.status, preview.offset + 20)">下一页</Button>
        </div>
      </template>
      <AlertDialog v-model:open="confirming">
        <AlertDialogContent class="import-modern max-w-lg">
          <AlertDialogHeader>
            <AlertDialogTitle>确认批量编目</AlertDialogTitle>
            <AlertDialogDescription class="wrap-anywhere">
              将向 {{ library.value.name }} 写入全部可用的 {{ count }} 条，不限当前预览页或筛选。
              仅新建题录、补空值及追加标签，缺少的目录、案卷等文本字段会一并建立。已有值冲突的整条跳过。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>返回核对</AlertDialogCancel>
            <Button :disabled="disabled || !count" @click="execute('apply')">确认写入</Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </CardContent>
  </Card>
</template>
