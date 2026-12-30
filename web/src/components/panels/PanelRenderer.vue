<script setup lang="ts">
import { computed, defineAsyncComponent } from 'vue'
import type { PanelTab } from '../../domain/panels'
import DocumentPanel from './DocumentPanel.vue'
import SourcePanel from './SourcePanel.vue'
import DiffPanel from './DiffPanel.vue'
import TaskLogPanel from './TaskLogPanel.vue'
import HelpPanel from './HelpPanel.vue'
import NewTabPanel from './NewTabPanel.vue'

const props = withDefaults(defineProps<{ tab: PanelTab; visible?: boolean }>(), { visible: true })
const ReaderSessionPanel = defineAsyncComponent(
  () => import('../reader/ReaderSessionPanel.vue'),
)
const modern = computed(
  () =>
    Boolean(window.shiliao?.reader && props.tab.state.libraryPath) &&
    ['document', 'source', 'diff'].includes(props.tab.kind),
)
const components = {
  document: DocumentPanel,
  source: SourcePanel,
  diff: DiffPanel,
  taskLog: TaskLogPanel,
  help: HelpPanel,
  start: NewTabPanel,
}
</script>

<template>
  <ReaderSessionPanel
    v-if="modern"
    :tab="tab"
    :visible="visible"
  />
  <component :is="components[tab.kind]" v-else :tab="tab" />
</template>
