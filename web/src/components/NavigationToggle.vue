<script setup lang="ts">
import { PanelLeft } from '@lucide/vue'
import { Button } from './ui/button'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from './ui/tooltip'

defineProps<{ collapsed: boolean }>()
defineEmits<{ click: [] }>()
</script>

<template>
  <TooltipProvider :delay-duration="300">
    <Tooltip>
      <TooltipTrigger as-child>
        <Button
          type="button"
          variant="ghost"
          size="icon-sm"
          class="sidebar-toggle self-center"
          aria-controls="main-sidebar"
          :aria-expanded="!collapsed"
          :aria-label="collapsed ? '展开导航' : '收起导航'"
          @click="$emit('click')"
        >
          <PanelLeft class="size-4" :stroke-width="1.6" aria-hidden="true" />
        </Button>
      </TooltipTrigger>
      <TooltipContent side="bottom">{{ collapsed ? '展开导航' : '收起导航' }}</TooltipContent>
    </Tooltip>
  </TooltipProvider>
</template>

<style scoped>
.desktop-menubar .sidebar-toggle {
  app-region: no-drag;
  color: var(--titlebar-icon);
}
.desktop-menubar .sidebar-toggle:is(:hover, :focus-visible) {
  color: var(--titlebar-foreground);
  background: var(--titlebar-hover);
}
.desktop-menubar .sidebar-toggle:focus-visible { outline: 2px solid currentColor; outline-offset: -2px; }
</style>
