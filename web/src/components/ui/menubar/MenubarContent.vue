<script setup lang="ts">
import { MenubarContent, MenubarPortal } from 'reka-ui'

defineOptions({ inheritAttrs: false })
</script>

<template>
  <MenubarPortal>
    <MenubarContent
      data-slot="menubar-content"
      align="start"
      :side-offset="0"
      :collision-padding="8"
      loop
      class="search-modern z-50 max-h-(--reka-menubar-content-available-height) min-w-48 overflow-y-auto rounded-lg border border-border bg-popover p-2 text-popover-foreground shadow-overlay"
      v-bind="$attrs"
    >
      <slot />
    </MenubarContent>
  </MenubarPortal>
</template>
