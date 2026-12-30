<script setup lang="ts">
import type { IngestionConfig, TaskSnapshot } from '../../electron/contracts'
import DocumentTaskList from './DocumentTaskList.vue'
import LegacyTaskProgressList from './LegacyTaskProgressList.vue'

withDefaults(defineProps<{ task?: TaskSnapshot; generation?: string; ingestion?: IngestionConfig; modern?: boolean }>(), { modern: false })
defineEmits<{ snapshot: [TaskSnapshot] }>()
const documentTasks = !!window.shiliao?.tasks.documents
</script>

<template>
  <DocumentTaskList v-if="modern && documentTasks" :task="task" :generation="generation" :ingestion="ingestion" @snapshot="$emit('snapshot', $event)" />
  <LegacyTaskProgressList v-else :task="task" :generation="generation" :ingestion="ingestion" @snapshot="$emit('snapshot', $event)" />
</template>
