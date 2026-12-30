<script setup lang="ts">
import { computed, onMounted, useId } from 'vue'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from './ui/select'
import { useTaskPreferencesStore } from '../stores/taskPreferences'
import { useSettingsOverlay } from './useSettingsOverlay'
import type { TaskConcurrencySettings } from '../../electron/contracts'

defineProps<{ modern?: boolean }>()
const emit = defineEmits<{ changed: [TaskConcurrencySettings] }>()
const preferences = useTaskPreferencesStore()
const available = !!window.shiliao?.tasks.concurrency
const helpId = useId()
const selected = computed(() =>
  preferences.settings?.mode === 'manual'
    ? String(preferences.settings.configured_limit ?? preferences.settings.limit)
    : 'auto',
)
const overlay = useSettingsOverlay()
async function save(value: unknown) {
  const saved = await preferences.save(value === 'auto' ? 'auto' : Number(value))
  if (saved) emit('changed', saved)
}
onMounted(() => void preferences.load())
</script>

<template>
  <div
    v-if="available"
    class="task-concurrency-control import-modern flex min-w-0 flex-wrap items-center gap-2"
  >
    <label class="flex min-w-0 flex-wrap items-center gap-2 text-sm leading-6">
      <span :class="{ 'text-muted-foreground': modern }">{{ modern ? '同时处理' : '同时执行文献数' }}</span>
      <Select
        :model-value="selected"
        :disabled="preferences.loading || preferences.saving || !preferences.settings"
        @update:model-value="save"
        @update:open="overlay('task-concurrency', $event)"
      >
        <SelectTrigger
          class="w-24 max-w-full"
          size="sm"
          aria-label="任务并发数"
          :aria-describedby="helpId"
        >
          <SelectValue />
        </SelectTrigger>
        <SelectContent class="import-modern">
          <SelectItem value="auto">自动</SelectItem>
          <SelectItem v-for="limit in 4" :key="limit" :value="String(limit)">{{ limit }} 篇</SelectItem>
        </SelectContent>
      </Select>
    </label>
    <span v-if="selected === 'auto' && preferences.settings" class="text-xs text-muted-foreground tabular-nums">
      当前 {{ preferences.settings.automatic_limit }} 篇
    </span>
    <span :id="helpId" class="text-xs leading-6 text-muted-foreground" :class="{ 'sr-only': modern }">
      降低并发不打断正在运行的文献。
    </span>
    <span v-if="preferences.saving" class="text-xs text-muted-foreground" role="status">正在保存…</span>
    <p v-if="preferences.error" class="w-full text-sm text-destructive" role="alert">{{ preferences.error }}</p>
  </div>
</template>
