<script setup lang="ts">
import {
  BookOpenText, Check, ChevronDown, Database, FolderInput, FolderOpen, FolderPlus,
  LibraryBig, RefreshCw, Settings, TriangleAlert,
} from '@lucide/vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuGroup, DropdownMenuItem,
  DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { useLibraryStore } from '../stores/library'
import { useCatalogueOverlay } from './useCatalogueOverlay'
import StatusDot from './StatusDot.vue'
import NavigationToggle from './NavigationToggle.vue'
import type { HostState } from '../bridge'

defineProps<{
  active: 'catalogue' | 'documents' | 'library' | 'settings'
  host: HostState; collapsed: boolean; activeTasks?: string; taskProblems?: number
}>()
defineEmits<{ navigate: [key: 'catalogue' | 'documents' | 'library' | 'settings']; technical: []; toggle: [] }>()
const items = [
  { key: 'catalogue', label: '全目', icon: BookOpenText },
  { key: 'documents', label: '文献管理', icon: FolderInput },
  { key: 'library', label: '库管理', icon: LibraryBig },
] as const
const appVersion = __APP_VERSION__
const previewWithoutTitlebar = !window.shiliao?.windowMenu
const library = useLibraryStore()
const overlay = useCatalogueOverlay()
const pathHintReady = ref(true)

function deferPathHint(event: FocusEvent) {
  if (!(event.target as HTMLElement).matches(':focus-visible')) return
  // Reka dismisses tooltips on scroll. Let keyboard focus scroll the row into view first.
  pathHintReady.value = false
  requestAnimationFrame(() => { pathHintReady.value = true })
}

const pickerHint = computed(() => {
  if (library.active) return '任务运行或停止中，完成后才可换库'
  if (library.upgrading) return '正在升级资料库'
  if (library.value.mode === 'needs_upgrade') return library.value.name + ' · 待升级'
  return library.value.name
})

watch(() => library.menuOpen, open => {
  overlay('library', open)
  if (open) void library.loadRecent()
})
onBeforeUnmount(() => { library.menuOpen = false })
</script>

<template>
  <TooltipProvider :delay-duration="300">
    <aside
      class="sidebar search-modern flex min-h-0 flex-col gap-6 overflow-y-auto border-r border-border bg-sidebar py-6"
      :class="collapsed ? 'collapsed items-center px-2' : 'px-4'"
      id="main-sidebar"
      aria-label="主导航"
    >
      <Tooltip>
        <TooltipTrigger as-child>
          <div class="library-picker-anchor flex min-w-0 shrink-0">
            <DropdownMenu v-model:open="library.menuOpen">
              <DropdownMenuTrigger as-child>
                <Button
                  class="library-picker min-w-0 border-border bg-card data-[state=open]:border-primary"
                  :class="collapsed ? 'size-10 px-0' : 'w-full justify-start px-2'"
                  variant="outline"
                  type="button"
                  :disabled="library.switchBlocked"
                  :title="pickerHint"
                  :aria-description="pickerHint"
                  aria-label="选择资料库"
                >
                  <component
                    :is="library.value.mode === 'needs_upgrade' ? TriangleAlert : Database"
                    class="size-4"
                    :class="library.value.mode === 'needs_upgrade' ? 'text-warning' : library.value.mode === 'none' ? 'text-muted-foreground' : 'text-primary'"
                    aria-hidden="true"
                  />
                  <template v-if="!collapsed">
                    <span class="flex-1 truncate text-left">{{ library.value.name }}</span>
                    <ChevronDown class="size-4 text-muted-foreground" :class="{ 'rotate-180': library.menuOpen }" aria-hidden="true" />
                  </template>
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent
                class="library-picker-menu search-modern flex min-h-0 flex-col overflow-hidden"
                :class="collapsed ? 'w-72' : 'w-(--reka-dropdown-menu-trigger-width)'"
                aria-label="资料库菜单"
                :aria-labelledby="undefined"
                align="start"
                :side-offset="8"
                :collision-padding="8"
              >
                <DropdownMenuGroup class="shrink-0">
                  <DropdownMenuItem class="min-h-10" :disabled="library.switchBlocked" @select="library.choose('create')">
                    <FolderPlus aria-hidden="true" class="size-4 text-primary" />新建资料库
                  </DropdownMenuItem>
                  <DropdownMenuItem class="min-h-10" :disabled="library.switchBlocked" @select="library.choose('open')">
                    <FolderOpen aria-hidden="true" class="size-4 text-primary" />打开已有库
                  </DropdownMenuItem>
                </DropdownMenuGroup>
                <DropdownMenuSeparator class="mb-0 shrink-0" />
                <DropdownMenuLabel class="shrink-0 text-muted-foreground">最近使用</DropdownMenuLabel>
                <DropdownMenuGroup class="min-h-0 overflow-y-auto overscroll-contain" aria-label="最近使用">
                  <p v-if="library.loadingRecent && !library.recent.length" class="px-2 py-2 text-xs text-muted-foreground" role="status">
                    正在读取最近记录…
                  </p>
                  <template v-else-if="library.recentError">
                    <p class="wrap-anywhere px-2 text-xs leading-6 text-destructive" role="alert">{{ library.recentError }}</p>
                    <DropdownMenuItem :disabled="library.loadingRecent" @select.prevent="library.loadRecent()">
                      <RefreshCw class="size-4" aria-hidden="true" />重新读取
                    </DropdownMenuItem>
                  </template>
                  <p v-else-if="!library.recent.length" class="px-2 pb-2 text-sm text-muted-foreground">暂无最近记录</p>
                  <template v-else>
                    <Tooltip v-for="item in library.recent" :key="item.displayPath" ignore-non-keyboard-focus>
                      <TooltipTrigger as-child>
                        <DropdownMenuItem
                          :disabled="item.available === false || library.switchBlocked"
                          :aria-current="item.id === library.currentRecentId ? 'true' : undefined"
                          :text-value="item.name"
                          class="grid min-w-0 grid-cols-[minmax(0,1fr)] gap-0 py-2 data-[disabled]:pointer-events-auto data-[disabled]:opacity-100"
                          :class="item.id === library.currentRecentId ? 'bg-accent text-accent-foreground' : ''"
                          @focus="deferPathHint"
                          @select="item.id !== library.currentRecentId && library.openRecent(item.id)"
                        >
                          <span class="flex min-w-0 items-center gap-2">
                            <span class="min-w-0 flex-1 truncate font-medium">{{ item.name }}</span>
                            <TriangleAlert v-if="item.available === false" class="size-4 text-warning" aria-hidden="true" />
                            <template v-else-if="item.id === library.currentRecentId">
                              <span class="sr-only">当前资料库</span>
                              <Check class="size-4 text-primary" aria-hidden="true" />
                            </template>
                          </span>
                          <small class="block truncate text-xs leading-6 text-muted-foreground">{{ item.displayPath }}</small>
                          <small v-if="item.available === false" class="wrap-anywhere text-xs leading-6 text-warning">
                            {{ item.unavailableReason || '路径已失效' }}
                          </small>
                        </DropdownMenuItem>
                      </TooltipTrigger>
                      <TooltipContent v-if="pathHintReady" side="right" :collision-padding="8" class="wrap-anywhere text-left">
                        <p class="font-medium">{{ item.name }}</p>
                        <p>{{ item.displayPath }}</p>
                      </TooltipContent>
                    </Tooltip>
                  </template>
                </DropdownMenuGroup>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </TooltipTrigger>
        <TooltipContent v-if="collapsed" side="right">选择资料库 · {{ pickerHint }}</TooltipContent>
      </Tooltip>
      <NavigationToggle v-if="previewWithoutTitlebar" :collapsed="collapsed" @click="$emit('toggle')" />
      <nav class="side-nav grid gap-2">
        <Tooltip v-for="item in items" :key="item.key">
          <TooltipTrigger as-child>
            <Button
              type="button"
              variant="ghost"
              :aria-current="active === item.key ? 'page' : undefined"
              :class="[collapsed ? 'size-10 px-0' : 'justify-start', { 'active bg-accent font-semibold text-accent-foreground': active === item.key }]"
              :aria-label="item.label"
              @click="$emit('navigate', item.key)"
            >
              <component :is="item.icon" class="size-4" aria-hidden="true" />
              <span v-if="!collapsed">{{ item.label }}</span>
              <Badge
                v-if="item.key === 'documents' && !collapsed && (taskProblems || activeTasks)"
                variant="secondary"
                class="ml-auto h-6 px-2 py-0 tabular-nums"
                :class="taskProblems ? 'bg-warning-soft text-warning' : ''"
              >{{ taskProblems ? '需处理 ' + (taskProblems > 99 ? '99+' : taskProblems) : activeTasks }}</Badge>
            </Button>
          </TooltipTrigger>
          <TooltipContent v-if="collapsed" side="right">{{ item.label }}</TooltipContent>
        </Tooltip>
      </nav>
      <div class="mt-auto grid min-w-0 gap-4">
        <Tooltip>
          <TooltipTrigger as-child>
            <Button
              type="button"
              variant="ghost"
              :class="[collapsed ? 'size-10 px-0' : 'justify-start', { 'active bg-accent font-semibold text-accent-foreground': active === 'settings' }]"
              :aria-current="active === 'settings' ? 'page' : undefined"
              aria-label="设置"
              @click="$emit('navigate', 'settings')"
            ><Settings class="size-4" aria-hidden="true" /><span v-if="!collapsed">设置</span></Button>
          </TooltipTrigger>
          <TooltipContent v-if="collapsed" side="right">设置</TooltipContent>
        </Tooltip>
        <Tooltip>
          <TooltipTrigger as-child>
            <Button
              type="button"
              variant="ghost"
              class="host-summary text-xs text-muted-foreground"
              :class="collapsed ? 'size-10 px-0' : 'justify-between px-2'"
              aria-label="帮助与连接状态"
              @click="$emit('technical')"
            >
              <StatusDot :tone="host.connected ? 'ok' : 'muted'" :label="collapsed ? '' : host.connected ? 'Electron 已连接' : host.mode === 'desktop' ? '后端离线' : '浏览器预览'" />
              <span v-if="!collapsed">{{ host.version || appVersion }}</span>
            </Button>
          </TooltipTrigger>
          <TooltipContent side="right">{{ host.connected ? '已连接' : '未连接' }} · 打开帮助</TooltipContent>
        </Tooltip>
      </div>
    </aside>
  </TooltipProvider>
</template>
