<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { LoaderCircle } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger } from '@/components/ui/dialog'
import { AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from '@/components/ui/alert-dialog'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { useSettingsOverlay } from './useSettingsOverlay'
import { useVectorSearchStore } from '../stores/vectorSearch'
import { useWorkbenchStore } from '../stores/workbench'
import type { FastIndexStatus, VectorMaintenanceAction, VectorSpaceList } from '../../electron/contracts'

const props = defineProps<{ libraryEntry?: boolean; disabled?: boolean }>()
const workbench = useWorkbenchStore()
const vector = useVectorSearchStore()
const overlay = useSettingsOverlay()
const open = ref(false)
const spaces = ref<VectorSpaceList>()
const spaceId = ref('')
const status = ref<FastIndexStatus>()
const current = computed(() => spaces.value?.spaces.find(space => space.spaceId === spaceId.value))
const active = ref<VectorMaintenanceAction>()
const confirming = ref<'select' | 'remove'>()
const feedback = ref('')
const error = ref('')
const stopping = ref(false)
const states = { ready: '可用', missing: '未构建', stale: '已过期', corrupt: '损坏', unsupported: '不支持', empty: '无有效向量' }
const modes: Record<string, string> = { auto: '自动', balanced: '均衡', structured: '按结构细分', custom: '自定义' }
const operations = { spaces: '读取检索空间', status: '读取快速索引状态', estimate: '试算磁盘空间', build: '构建快速索引', verify: '校验快速索引', remove: '移除快速索引', select: '切换检索空间' }
let requestId = ''
const canCancel = computed(() => active.value === 'build' || active.value === 'verify')
const disabled = computed(() => Boolean(active.value || vector.searching || props.disabled))
const tooLarge = computed(() => status.value?.action === 'estimate' && status.value.requiredBytes > status.value.freeBytes)

function bytes(size: number) {
  if (size < 1024) return size + ' B'
  if (size < 1048576) return (size / 1024).toFixed(1) + ' KiB'
  return (size / 1048576).toLocaleString('zh-CN', { maximumFractionDigits: 1 }) + ' MiB'
}
function describe(space: VectorSpaceList['spaces'][number]) {
  return [space.modelId, space.dimension + ' 维', modes[space.mode] ?? space.mode,
    space.assisted ? 'AI 辅助' : '', space.size + ' / ' + space.overlap].filter(Boolean).join(' · ')
}
function reset() {
  requestId = ''
  active.value = confirming.value = undefined
  stopping.value = false
  spaces.value = status.value = undefined
  feedback.value = error.value = spaceId.value = ''
}
watch(() => workbench.generation, () => { open.value = false; reset() })
watch(open, value => {
  overlay('index', value)
  if (value) void run('spaces')
  else reset()
}, { flush: 'sync' })
watch(confirming, value => overlay('confirm-index', !!value), { flush: 'sync' })

async function run(action: VectorMaintenanceAction) {
  const api = window.shiliao?.vector
  if (!api?.maintenance || disabled.value || !open.value) return
  const generation = workbench.generation
  const target = action === 'spaces' ? undefined : spaceId.value
  const id = requestId = 'index-' + crypto.randomUUID()
  const valid = () => generation === workbench.generation && requestId === id
  active.value = action
  confirming.value = undefined
  error.value = ''
  if (action !== 'status') feedback.value = ''
  if (action === 'spaces' || action === 'status') status.value = undefined
  try {
    const response = await api.maintenance({ generation, requestId: id, action, spaceId: target })
    if (!valid()) return
    if (!response.ok) {
      if (response.error.code === 'cancelled') feedback.value = '已停止' + operations[action] + '。'
      else error.value = response.error.message
      return
    }
    const data = response.result
    if (data.generation !== generation) throw new Error('资料库已切换，请刷新检索空间。')
    if ('spaces' in data) {
      spaces.value = data
      spaceId.value = data.currentSpaceId && data.spaces.some(s => s.spaceId === data.currentSpaceId)
        ? data.currentSpaceId : data.spaces[0]?.spaceId ?? ''
      if (action === 'select') {
        feedback.value = '已切换检索空间，请重新检索。'
        vector.markLibraryChanged(generation)
        void workbench.refreshReal()
      }
      if (spaceId.value) {
        active.value = undefined
        await run('status')
      }
    } else {
      if (data.spaceId !== target || data.action !== action) throw new Error('索引状态与所选空间不符，请刷新。')
      status.value = data
      if (data.verified) feedback.value = '快速索引已校验通过。'
      if (action === 'remove') feedback.value = '已移除快速索引，原有向量保留。'
      if (action === 'build' || action === 'remove') vector.markLibraryChanged(generation)
    }
  } catch (exc) {
    if (valid()) error.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    if (valid()) {
      active.value = undefined
      stopping.value = false
    }
  }
}
async function cancel() {
  if (!canCancel.value || stopping.value) return
  const id = requestId
  stopping.value = true
  try {
    const result = await window.shiliao!.vector!.cancel(id)
    if (!result.cancelled && id === requestId) stopping.value = false
  } catch {
    if (id === requestId) { error.value = '未能确认停止请求，请重试。'; stopping.value = false }
  }
}
function inspect(value: unknown) {
  if (disabled.value || typeof value !== 'string' || !value || value === spaceId.value) return
  spaceId.value = value
  feedback.value = ''
  void run('status')
}
</script>

<template>
  <Dialog :open="open" @update:open="!active && (open = $event)">
    <DialogTrigger as-child>
      <Button
        type="button"
        :variant="libraryEntry ? 'outline' : 'ghost'"
        :size="libraryEntry ? 'default' : 'sm'"
        :disabled="disabled"
      >
        检索空间与索引
      </Button>
    </DialogTrigger>
    <DialogContent class="import-modern flex min-w-0 max-w-2xl flex-col" :show-close-button="false">
      <DialogHeader class="shrink-0">
        <DialogTitle>检索空间与索引</DialogTitle>
        <DialogDescription>切换检索空间可改用其他模型或切分方式。快速索引仅在本机构建，不发送正文。</DialogDescription>
      </DialogHeader>
      <div class="grid min-h-0 min-w-0 gap-4 overflow-auto overscroll-contain p-2 -mx-2 text-sm leading-6 wrap-anywhere">
        <template v-if="current">
          <div class="grid min-w-0 gap-2">
            <span>选择要查看的空间</span>
            <Select :model-value="spaceId" :disabled="disabled" @update:model-value="inspect" @update:open="overlay('space', $event)">
              <SelectTrigger class="w-full min-w-0" aria-label="检索空间"><SelectValue /></SelectTrigger>
              <SelectContent class="import-modern max-w-[min(40rem,calc(100vw-2rem))]">
                <SelectItem v-for="space in spaces?.spaces" :key="space.spaceId" :value="space.spaceId" class="wrap-anywhere">
                  {{ space.selected ? '当前 · ' : '' }}{{ describe(space) }}
                </SelectItem>
              </SelectContent>
            </Select>
            <p class="m-0 text-xs text-muted-foreground">{{ describe(current) }} · {{ current.activeChunks.toLocaleString() }} 块<br />{{ current.spaceId }}</p>
            <p v-if="current.reason" class="m-0 text-xs text-warning">{{ current.reason }}</p>
            <div v-if="!current.selected">
              <Button type="button" variant="outline" :disabled="disabled || !current.available" @click="confirming = 'select'">切换到此空间</Button>
            </div>
          </div>
          <section v-if="status" class="grid min-w-0 gap-2 border-t border-border pt-4" aria-label="快速索引">
            <h2 class="m-0 text-base font-semibold leading-6">快速索引 · {{ states[status.state] }}</h2>
            <p class="m-0 text-xs tabular-nums text-muted-foreground">
              <template v-if="status.units">{{ status.units.toLocaleString() }} 条向量 · </template>现有索引 {{ bytes(status.indexBytes) }}
            </p>
            <p v-if="status.pendingCleanup" class="m-0 text-xs text-warning">{{ status.pendingCleanup }} 个旧索引文件暂未清理。</p>
            <p v-if="status.reason" class="m-0 text-xs text-muted-foreground">{{ status.reason }}</p>
            <p v-if="status.action === 'estimate'" class="m-0 tabular-nums" :class="{ 'text-warning': tooLarge }">
              构建需 {{ bytes(status.requiredBytes) }}，磁盘可用 {{ bytes(status.freeBytes) }}。{{ tooLarge ? '空间不足，请先释放磁盘空间。' : '' }}
            </p>
            <div class="flex flex-wrap gap-2">
              <template v-if="(status.units || current.activeChunks) && status.state !== 'unsupported'">
                <Button type="button" variant="outline" :disabled="disabled" @click="run('estimate')">试算磁盘空间</Button>
                <Button type="button" :disabled="disabled || tooLarge" @click="run('build')">
                  {{ status.state === 'missing' ? '构建快速索引' : '重建快速索引' }}
                </Button>
              </template>
              <template v-if="status.indexBytes || status.ready || status.state === 'stale' || status.state === 'corrupt'">
                <Button type="button" variant="outline" :disabled="disabled" @click="run('verify')">校验快速索引</Button>
                <Button type="button" variant="outline" :disabled="disabled" @click="confirming = 'remove'">移除快速索引</Button>
              </template>
            </div>
          </section>
        </template>
        <p v-else-if="spaces" class="m-0">尚无文本块检索空间。请先在全目选择文献并补向量化。</p>
        <p v-if="active" class="m-0 flex items-center gap-2" role="status">
          <LoaderCircle class="size-4 motion-safe:animate-spin" aria-hidden="true" />
          {{ stopping ? '正在停止…' : '正在' + operations[active] + '…' }}
        </p>
        <p v-if="feedback" class="m-0" role="status">{{ feedback }}</p>
        <p v-if="error" class="m-0 text-destructive" role="alert">{{ error }}</p>
      </div>
      <DialogFooter class="shrink-0 flex-wrap">
        <Button v-if="canCancel" type="button" variant="outline" :disabled="stopping" @click="cancel">停止操作</Button>
        <Button type="button" variant="outline" :disabled="disabled" @click="run('spaces')">刷新空间</Button>
        <Button type="button" variant="outline" :disabled="!!active" @click="open = false">关闭</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
  <AlertDialog :open="!!confirming" @update:open="!$event && (confirming = undefined)">
    <AlertDialogContent class="import-modern">
      <AlertDialogHeader>
        <AlertDialogTitle>{{ confirming === 'remove' ? '移除快速索引？' : '切换检索空间？' }}</AlertDialogTitle>
        <AlertDialogDescription class="wrap-anywhere">
          {{ current && describe(current) }}。{{ confirming === 'remove' ? '仅移除此空间的快速索引。正文与向量保留，可重新构建。' : '当前检索结果会过期。原空间保留，可再次切回。' }}
        </AlertDialogDescription>
      </AlertDialogHeader>
      <AlertDialogFooter>
        <AlertDialogCancel>取消</AlertDialogCancel>
        <Button v-if="confirming" type="button" :variant="confirming === 'remove' ? 'destructive' : 'default'" @click="run(confirming)">
          {{ confirming === 'remove' ? '确认移除' : '确认切换' }}
        </Button>
      </AlertDialogFooter>
    </AlertDialogContent>
  </AlertDialog>
</template>
