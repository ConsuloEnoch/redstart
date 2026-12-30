<script setup lang="ts">
import type { TaskSnapshot } from '../../electron/contracts'
import DocumentImportWorkbench from './DocumentImportWorkbench.vue'
import LegacyImportWorkbench from './LegacyImportWorkbench.vue'

defineProps<{ task: TaskSnapshot; connected: boolean }>()
defineEmits<{ snapshot: [TaskSnapshot]; panel: [] }>()
const documentTasks = !!window.shiliao?.imports.review && !!window.shiliao?.imports.submit
</script>

<template>
  <component
    :is="documentTasks ? DocumentImportWorkbench : LegacyImportWorkbench"
    :task="task"
    :connected="connected"
    @snapshot="$emit('snapshot', $event)"
    @panel="$emit('panel')"
  />
</template>
