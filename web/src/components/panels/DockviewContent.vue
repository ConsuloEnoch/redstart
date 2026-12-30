<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import type { DockviewPanelApi } from 'dockview-vue'
import { usePanelStore } from '../../stores/panels'
import { readingTabBelongsToLibrary, useLibraryStore } from '../../stores/library'
import PanelRenderer from './PanelRenderer.vue'

const props = withDefaults(defineProps<{ api: DockviewPanelApi; workspaceVisible?: boolean }>(), { workspaceVisible: true })
const panels = usePanelStore()
const library = useLibraryStore()
const panelVisible = ref(props.api.isVisible)
const groupId = ref(props.api.group.id)
const tab = computed(() => panels.allTabs.find(item => item.id === props.api.id))
const visible = computed(() => {
  if (!props.workspaceVisible || !panelVisible.value) return false
  const current = tab.value
  if (!current || !['document', 'source', 'diff'].includes(current.kind)) return true
  return (library.ready || library.demo) && readingTabBelongsToLibrary(current, library.value)
})
const subscriptions = [
  props.api.onDidVisibilityChange(event => { panelVisible.value = event.isVisible }),
  props.api.onDidGroupChange(() => { groupId.value = props.api.group.id }),
]
onBeforeUnmount(() => subscriptions.forEach(subscription => subscription.dispose()))
</script>

<template>
  <div class="dockview-reader-content panel-group-content" :class="{ 'dockview-legacy-content': tab && ['start', 'taskLog'].includes(tab.kind) }" :data-group-id="groupId" :data-tab-id="api.id" :data-visible="visible">
    <PanelRenderer v-if="tab && (visible || tab.kind !== 'help')" :tab="tab" :visible="visible" />
  </div>
</template>

<style scoped>
.dockview-reader-content { display: flex; width: 100%; height: 100%; min-width: 0; min-height: 0; overflow: clip; }
.dockview-legacy-content { --muted: var(--muted-foreground); }
</style>
