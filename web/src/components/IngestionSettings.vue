<script setup lang="ts">
import ModernIngestionSettings from './ModernIngestionSettings.vue'
import type { IngestionConfig } from '../../electron/contracts'

// The older host keeps the expanded initial form. Both hosts use the same
// service binding, validation, capability checks and whole-draft updates.
defineProps<{
  modelValue: IngestionConfig
  disabled?: boolean
  needsOcr?: boolean
  scope?: 'all' | 'ocr' | 'embedding'
  modern?: boolean
}>()
defineEmits<{ 'update:modelValue': [IngestionConfig]; manage: [] }>()
</script>

<template>
  <ModernIngestionSettings
    :model-value="modelValue"
    :disabled="disabled"
    :scope="scope"
    :needs-ocr="needsOcr"
    :initially-expanded="!modern"
    @update:model-value="$emit('update:modelValue', $event)"
    @manage="$emit('manage')"
  />
</template>
