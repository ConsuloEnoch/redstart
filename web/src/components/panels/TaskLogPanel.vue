<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { Button } from '@/components/ui/button'
import { Progress } from '@/components/ui/progress'
import { taskStateLabels } from '../../domain/taskState'
import type { PanelTab } from '../../domain/panels'
import type { TaskSnapshot } from '../../../electron/contracts'

const props = defineProps<{ tab: PanelTab }>()
const snapshot = ref<TaskSnapshot | null>((props.tab.state.snapshot as TaskSnapshot) || null)
const error = ref('')
const stopError = ref('')
const stopping = ref(false)
const connected = Boolean(window.shiliao)
let unsubscribe = () => {}

function accept(value: TaskSnapshot) {
  if (props.tab.state.taskId !== 'current' && value.task_id !== props.tab.state.taskId) return
  const current = snapshot.value
  if (!current || value.session_id !== current.session_id || value.sequence >= current.sequence) {
    if (current?.task_id !== value.task_id || !['running', 'pending'].includes(value.state))
      stopError.value = ''
    snapshot.value = value
    error.value = ''
  }
}

onMounted(async () => {
  props.tab.title ||= '任务进程'
  if (!window.shiliao) return
  unsubscribe = window.shiliao.tasks.onChanged(accept)
  const id = String(props.tab.state.taskId || '')
  const previous = snapshot.value
  try {
    const loaded = await window.shiliao.tasks.snapshot(id === 'current' ? undefined : id)
    if (snapshot.value === previous || loaded.session_id === snapshot.value?.session_id) accept(loaded)
  } catch {
    if (previous !== snapshot.value) return
    error.value = '此任务已不在当前会话中。已执行的批次可在所属库任务历史查看。'
  }
})
onBeforeUnmount(() => unsubscribe())

async function stop() {
  const task = snapshot.value
  if (!task?.task_id || !window.shiliao || stopping.value || error.value) return
  const current = () =>
    snapshot.value?.task_id === task.task_id && snapshot.value.session_id === task.session_id
  stopping.value = true
  stopError.value = ''
  try {
    const result = await window.shiliao.tasks.cancel(task.task_id)
    if (current()) accept(result)
  } catch (exc) {
    if (current()) stopError.value = exc instanceof Error ? exc.message : String(exc)
  } finally {
    stopping.value = false
  }
}
</script>

<template>
  <section class="panel-content task-progress-panel import-modern">
    <header><strong>任务进程</strong></header>
    <div class="task-log flex min-w-0 flex-col gap-4 text-sm leading-6 wrap-anywhere">
      <template v-if="snapshot && snapshot.state !== 'idle'">
        <p>{{ snapshot.title || snapshot.message }}</p>
        <Progress
          aria-label="任务完成进度"
          :model-value="snapshot.total ? Math.min(100, snapshot.completed / snapshot.total * 100) : null"
        />
        <p role="status" class="tabular-nums">
          {{ snapshot.completed }} / {{ snapshot.total || '待确定' }} · {{ taskStateLabels[snapshot.state] }}
        </p>
        <Button
          v-if="snapshot.task_id && ['running', 'pending', 'stopping'].includes(snapshot.state)"
          variant="outline"
          class="self-start"
          :disabled="stopping || snapshot.state === 'stopping' || !connected || !!error"
          @click="stop"
        >
          {{ stopping || snapshot.state === 'stopping' ? '正在停止…' : '安全停止' }}
        </Button>
        <p v-if="snapshot.error" class="error-text" role="alert">{{ snapshot.error }}</p>
      </template>
      <p v-else-if="!error" role="status" class="text-muted-foreground">
        {{ !connected ? '连接桌面端后可查看任务进程。' : snapshot ? '当前没有运行中的任务。' : '正在读取任务进程…' }}
      </p>
      <p v-if="stopError" class="error-text" role="alert">{{ stopError }}</p>
      <p v-if="error" class="error-text" role="alert">{{ error }}</p>
    </div>
  </section>
</template>
