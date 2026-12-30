<script setup lang="ts">
import { computed } from 'vue'
import { ArrowLeft, Maximize2, Minimize2, PanelRightClose } from '@lucide/vue'
import { Button } from '../ui/button'
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from '../ui/tooltip'
import { usePanelStore } from '../../stores/panels'
import { useLibraryStore } from '../../stores/library'
import DockviewWorkspace from './DockviewWorkspace.vue'
import PanelNodeView from './PanelNodeView.vue'
withDefaults(defineProps<{ visible?: boolean; single?: boolean; returnLabel?: string }>(), {
  visible: true, returnLabel: '返回主区',
})
defineEmits<{ return: [] }>()
const panels = usePanelStore(),
  library = useLibraryStore()
const modern = computed(() => Boolean(window.shiliao?.reader) && !library.demo)
</script>

<template>
  <aside
    class="panel-dock"
    :class="{ 'modern-panel-dock': modern }"
    aria-label="右侧工作区"
  >
    <header v-if="single" class="reader-dock-toolbar import-modern">
      <Button size="sm" variant="outline" @click="$emit('return')">
        <ArrowLeft class="size-4" aria-hidden="true" />{{ returnLabel }}
      </Button>
      <strong>阅览工作区</strong>
    </header>
    <template v-if="modern">
      <TooltipProvider v-if="!single">
        <header class="reader-dock-toolbar import-modern">
          <strong>阅览工作区</strong>
          <div>
            <Tooltip
              ><TooltipTrigger as-child
                ><Button
                  variant="ghost"
                  size="icon-sm"
                  :aria-label="
                    panels.dockExpanded ? '返回侧边阅览' : '展开阅览工作区'
                  "
                  @click="panels.toggleExpanded"
                  ><Minimize2
                    v-if="panels.dockExpanded"
                    class="size-4"
                    aria-hidden="true" /><Maximize2
                    v-else
                    class="size-4"
                    aria-hidden="true" /></Button></TooltipTrigger
              ><TooltipContent>{{
                panels.dockExpanded ? '返回侧边阅览' : '展开阅览工作区'
              }}</TooltipContent></Tooltip
            >
            <Tooltip
              ><TooltipTrigger as-child
                ><Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label="收起工作区"
                  @click="panels.toggleDock"
                  ><PanelRightClose
                    class="size-4"
                    aria-hidden="true" /></Button></TooltipTrigger
              ><TooltipContent>收起工作区</TooltipContent></Tooltip
            >
          </div>
        </header>
      </TooltipProvider>
      <DockviewWorkspace :visible="visible" />
    </template>
    <PanelNodeView v-else-if="panels.layout.root" :node="panels.layout.root" />
    <div v-else class="panel-empty">从检索结果、任务或帮助入口打开面板。</div>
  </aside>
</template>

<style scoped>
.modern-panel-dock {
  overflow: clip;
}
.reader-dock-toolbar {
  flex: 0 0 40px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 0 16px;
  font-size: 16px;
  line-height: 24px;
  border-bottom: 1px solid var(--border);
  background: var(--card);
}
.reader-dock-toolbar > div {
  display: flex;
  gap: 8px;
}
</style>
