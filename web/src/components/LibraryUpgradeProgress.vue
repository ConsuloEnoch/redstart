<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { Card, CardHeader } from '@/components/ui/card'
import { Progress } from '@/components/ui/progress'
import { duration, stepAmount } from '../domain/maintenance'
import { taskStateLabels } from '../domain/taskState'
import type { TaskSnapshot } from '../../electron/contracts'

const props = defineProps<{ task: TaskSnapshot }>()
const statusBox = ref<HTMLElement>()
const running = computed(() => props.task.state === 'running')
const detail = computed(() => props.task.maintenance_detail)
const measured = computed(() => running.value && detail.value && detail.value.total > 0 ? detail.value : null)
const amount = computed(() => stepAmount(measured.value ?? undefined))
const inventory = computed(() => {
  const current = detail.value
  if (!running.value || current?.unit !== 'items' || current.total > 0 || !current.completed) return ''
  return '已清点 ' + current.completed.toLocaleString('zh-CN') + ' 件'
})
const stepPercent = computed(() => {
  const step = measured.value
  return step ? Math.min(100, step.completed / step.total * 100) : 0
})

// SQL checks may not produce a new event for minutes. Advance the clock,
// never the measured work, until the next authoritative sample arrives.
const age = ref(0)
watch([() => detail.value?.elapsed, running, () => props.task.phase], ([elapsed, active], _, onCleanup) => {
  age.value = 0
  if (!active || elapsed == null) return
  const received = performance.now()
  const timer = window.setInterval(() => {
    age.value = (performance.now() - received) / 1000
  }, 1000)
  onCleanup(() => window.clearInterval(timer))
}, { immediate: true })

function remaining(seconds?: number | null) {
  if (seconds == null || !Number.isFinite(seconds) || seconds <= age.value) return ''
  return duration(Math.ceil(seconds - age.value))
}
const totalEta = computed(() => remaining(detail.value?.eta_seconds))
const stepEta = computed(() => remaining(detail.value?.step_eta_seconds))

onMounted(() => {
  if (running.value || props.task.state === 'pending') {
    statusBox.value?.scrollIntoView?.({ block: 'nearest' })
  }
})
</script>

<template>
  <Card class="gap-2 tabular-nums">
    <CardHeader>
      <div ref="statusBox" class="grid min-w-0 gap-2">
        <div class="flex min-w-0 flex-wrap items-center justify-between gap-2">
          <h2 class="text-base font-semibold leading-6">升级任务 · {{ taskStateLabels[task.state] }}</h2>
          <span v-if="running && detail" class="font-medium text-info">
            {{ totalEta ? '升级预计还需 ' + totalEta : '正在估算升级剩余时间…' }}
          </span>
        </div>
        <div class="flex min-w-0 flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
          <span v-if="task.total > 0">已完成 {{ task.completed }} / {{ task.total }} 步</span>
          <span v-if="detail">已用 {{ duration(detail.elapsed + age) }}</span>
        </div>
        <Progress
          v-if="task.total > 0"
          aria-label="升级进度"
          :aria-valuetext="`已完成 ${task.completed} / ${task.total} 步`"
          :model-value="Math.min(100, task.completed / task.total * 100)"
        />
        <div class="flex min-w-0 flex-wrap items-center justify-between gap-2">
          <p v-if="!task.error || !task.message.includes(task.error)" role="status" class="min-w-0 break-words">
            <span v-if="running && detail && task.completed < task.total" class="font-medium">第 {{ task.completed + 1 }} 步 ·</span>
            {{ task.message }}
          </p>
          <span v-if="running && stepEta" class="text-xs text-muted-foreground">本步预计还需 {{ stepEta }}</span>
        </div>
        <p v-if="inventory" class="text-xs text-muted-foreground">{{ inventory }}</p>
        <template v-if="measured">
          <Progress aria-label="当前步骤进度" :model-value="stepPercent" />
          <div class="flex min-w-0 flex-wrap justify-between gap-2 text-xs text-muted-foreground">
            <span>{{ amount }}</span>
            <span>本步已完成 {{ Math.floor(stepPercent) }}%</span>
          </div>
        </template>
        <p v-if="task.error" class="min-w-0 break-words text-destructive" role="alert">{{ task.error }}</p>
      </div>
    </CardHeader>
  </Card>
</template>
