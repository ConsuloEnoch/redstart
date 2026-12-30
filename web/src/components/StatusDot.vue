<script setup lang="ts">
defineProps<{ tone: 'ok' | 'muted' | 'warn'; label: string }>()
</script>
<template><span class="status-dot" :data-tone="tone"><i aria-hidden="true"></i>{{ label }}</span></template>
