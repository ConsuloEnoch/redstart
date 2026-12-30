<script setup lang="ts">
import { minimumPanelSize, type PanelNode, type PanelSplit } from '../../domain/panels'
import { usePanelStore } from '../../stores/panels'
import PanelGroup from './PanelGroup.vue'
defineOptions({ name: 'PanelNodeView' })
defineProps<{ node: PanelNode }>()
const panels = usePanelStore()
function dimensions(node: PanelNode) { const size = minimumPanelSize(node); return { minWidth: `${size.width}px`, minHeight: `${size.height}px` } }
function resize(event: MouseEvent, node: PanelSplit) {
  event.preventDefault()
  const rect = (event.currentTarget as HTMLElement).parentElement!.getBoundingClientRect()
  const a = minimumPanelSize(node.first); const b = minimumPanelSize(node.second)
  const total = (node.direction === 'horizontal' ? rect.width : rect.height) - 5
  const min = Math.max(.15, (node.direction === 'horizontal' ? a.width : a.height) / total)
  const max = Math.min(.85, 1 - (node.direction === 'horizontal' ? b.width : b.height) / total)
  const move = (next: MouseEvent) => {
    if (min > max) return
    const ratio = (node.direction === 'horizontal' ? next.clientX - rect.left : next.clientY - rect.top) / total
    panels.setSplitRatio(node.id, Math.max(min, Math.min(max, ratio)))
  }
  const stop = () => { window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', stop) }
  window.addEventListener('mousemove', move); window.addEventListener('mouseup', stop, { once: true })
}
</script>
<template>
  <PanelGroup v-if="node.type === 'group'" :group="node" />
  <section v-else class="panel-split" :class="node.direction" :style="dimensions(node)">
    <div class="panel-branch" :style="{ ...dimensions(node.first), flex: `${node.ratio} 1 0px` }"><PanelNodeView :node="node.first" /></div>
    <i class="panel-divider" @mousedown="resize($event, node)"></i>
    <div class="panel-branch" :style="{ ...dimensions(node.second), flex: `${1 - node.ratio} 1 0px` }"><PanelNodeView :node="node.second" /></div>
  </section>
</template>
