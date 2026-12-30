<script setup lang="ts">
import { MenubarItem } from 'reka-ui'
</script>

<template>
  <MenubarItem
    data-slot="menubar-item"
    class="flex min-h-8 cursor-default items-center justify-between gap-8 rounded-lg px-2 text-sm leading-6 outline-hidden select-none data-[highlighted]:bg-accent data-[highlighted]:text-accent-foreground data-[disabled]:pointer-events-none data-[disabled]:opacity-50"
  >
    <slot />
  </MenubarItem>
</template>
