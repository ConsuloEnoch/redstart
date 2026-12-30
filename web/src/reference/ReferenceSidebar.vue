<script setup lang="ts">
import type { ReferenceNavigationItem, ReferencePageId } from './navigation'
import { Badge } from '@/components/ui/badge'
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarRail,
  SidebarTrigger,
  useSidebar,
} from '@/components/ui/sidebar'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'

// Domain navigation follows the official sidebar-07 AppSidebar composition.
// It lives inside SidebarProvider so mobile navigation can close the standard Sheet.
const props = defineProps<{
  items: readonly ReferenceNavigationItem[]
  active: ReferencePageId
}>()
const emit = defineEmits<{ navigate: [page: ReferencePageId] }>()
const { setOpenMobile } = useSidebar()

function navigate(page: ReferencePageId) {
  emit('navigate', page)
  setOpenMobile(false)
}
</script>

<template>
  <Sidebar collapsible="icon">
    <SidebarContent class="pt-4">
      <SidebarGroup class="px-4 py-2 group-data-[collapsible=icon]:px-2">
        <SidebarGroupContent>
          <SidebarMenu class="gap-2">
            <SidebarMenuItem v-for="page in props.items" :key="page.id">
              <SidebarMenuButton
                type="button"
                class="h-10 gap-2 px-4 group-data-[collapsible=icon]:mx-auto"
                :is-active="props.active === page.id"
                :tooltip="page.label"
                :aria-label="page.label"
                :aria-current="props.active === page.id ? 'page' : undefined"
                @click="navigate(page.id)"
              >
                <component :is="page.icon" class="size-4" aria-hidden="true" />
                <span>{{ page.label }}</span>
              </SidebarMenuButton>
            </SidebarMenuItem>
          </SidebarMenu>
        </SidebarGroupContent>
      </SidebarGroup>
    </SidebarContent>
    <SidebarFooter
      class="flex-row items-center gap-2 border-t border-sidebar-border p-4 group-data-[collapsible=icon]:hidden"
    >
      <div class="min-w-0 flex-1 space-y-2">
        <Badge variant="outline" class="h-6 px-2 py-0 text-xs leading-6">仅预览 · 未替换</Badge>
        <p class="text-xs leading-6 text-muted-foreground">查看控件效果与替换方案。</p>
      </div>
      <Tooltip>
        <TooltipTrigger as-child>
          <SidebarTrigger class="size-10 shrink-0 md:hidden" aria-label="关闭导航" />
        </TooltipTrigger>
        <TooltipContent>关闭导航</TooltipContent>
      </Tooltip>
    </SidebarFooter>
    <SidebarRail aria-label="展开或收起导航" />
  </Sidebar>
</template>
