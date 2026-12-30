<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { Copy, Minus, X } from '@lucide/vue'
import { useEventListener } from '@vueuse/core'
import { toast } from 'vue-sonner'
import type { WindowMenuAction } from '../../electron/contracts'
import { useLibraryStore } from '../stores/library'
import { useDocumentManagementStore } from '../stores/documentManagement'
import { useWorkbenchStore } from '../stores/workbench'
import { usePanelStore } from '../stores/panels'
import NavigationToggle from './NavigationToggle.vue'
import AboutRedstartDialog from './AboutRedstartDialog.vue'
import { Button } from './ui/button'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from './ui/tooltip'
import { useCatalogueOverlay } from './useCatalogueOverlay'
import { Menubar, MenubarMenu, MenubarTrigger, MenubarContent, MenubarItem, MenubarSeparator } from './ui/menubar'

const props = defineProps<{ collapsed: boolean }>()
const emit = defineEmits<{ toggle: []; help: []; navigate: [] }>()
const library = useLibraryStore()
const workbench = useWorkbenchStore()
const management = useDocumentManagementStore()
const panels = usePanelStore()
const overlay = useCatalogueOverlay()
const open = ref('')
const bar = ref<HTMLElement>()
const aboutOpen = ref(false)
const fullScreen = ref(false)
const hostMenu = window.shiliao?.windowMenu

// Windows reports the overlay area even when its native controls are hidden.
// Subscribe first so a delayed initial query cannot undo an F11 transition.
let stateReceived = false
const stopListening = hostMenu?.onFullScreenChanged?.(active => {
  stateReceived = true
  fullScreen.value = active
})
onBeforeUnmount(() => stopListening?.())
void hostMenu?.isFullScreen?.().then(active => {
  if (!stateReceived) fullScreen.value = active
}).catch(() => toast.error('无法读取窗口状态'))

const windowButtons = [
  { label: '最小化', icon: Minus, action: 'minimize' },
  { label: '退出全屏', icon: Copy, action: 'toggleFullscreen' },
  { label: '关闭窗口', icon: X, action: 'close' },
] as const

async function runCommand(action: WindowMenuAction) {
  try { await hostMenu?.run(action) }
  catch { toast.error('暂时无法执行此操作') }
}

function returnToHelp() {
  bar.value?.querySelector<HTMLElement>('[data-value="帮助"]')?.focus({ preventScroll: true })
}

const appIcon = document.querySelector<HTMLLinkElement>('link[rel="icon"]')?.href ?? './shiliao.ico'
watch(open, value => overlay('desktop-menu', Boolean(value)))

function navigate(page: 'catalogue' | 'library' | 'settings' | 'import' | 'history') {
  emit('navigate')
  if (panels.dockExpanded) panels.toggleExpanded()
  if (page === 'import' || page === 'history') {
    management.page = page
    workbench.activeNav = 'documents'
  } else workbench.activeNav = page
}

type Item = { label: string; action: WindowMenuAction | (() => void); shortcut?: string; disabled?: boolean }
type Menu = { title: string; items: (Item | null)[] }
const menus = computed<Menu[]>(() => [
  { title: '文件', items: [
    { label: '新建资料库…', action: () => library.choose('create'), disabled: library.switchBlocked },
    { label: '打开已有库…', action: () => library.choose('open'), disabled: library.switchBlocked },
    null,
    { label: '导入文献', action: () => navigate('import'), disabled: !library.ready },
    null,
    { label: '关闭窗口', action: 'close', shortcut: 'Alt+F4' },
  ] },
  { title: '编辑', items: [
    { label: '撤销', action: 'undo', shortcut: 'Ctrl+Z' },
    { label: '重做', action: 'redo', shortcut: 'Ctrl+Y' },
    null,
    { label: '剪切', action: 'cut', shortcut: 'Ctrl+X' },
    { label: '复制', action: 'copy', shortcut: 'Ctrl+C' },
    { label: '粘贴', action: 'paste', shortcut: 'Ctrl+V' },
    { label: '全选', action: 'selectAll', shortcut: 'Ctrl+A' },
  ] },
  { title: '查看', items: [
    { label: '全目', action: () => navigate('catalogue'), disabled: !library.ready },
    { label: props.collapsed ? '展开导航' : '收起导航', action: () => emit('toggle') },
    null,
    { label: '放大', action: 'zoomIn', shortcut: 'Ctrl++' },
    { label: '缩小', action: 'zoomOut', shortcut: 'Ctrl+−' },
    { label: '实际大小', action: 'resetZoom', shortcut: 'Ctrl+0' },
    null,
    { label: fullScreen.value ? '退出全屏' : '切换全屏', action: 'toggleFullscreen', shortcut: 'F11' },
  ] },
  { title: '工具', items: [
    { label: '库管理', action: () => navigate('library'), disabled: library.value.mode === 'none' },
    { label: '任务历史', action: () => navigate('history'), disabled: !library.ready },
    null,
    { label: '设置', action: () => navigate('settings') },
  ] },
  { title: '帮助', items: [
    { label: '使用帮助', action: () => emit('help') },
    { label: '关于水渠', action: () => { aboutOpen.value = true } },
  ] },
])

// Menubar takes focus while open. Return it to the editor before asking the
// native web contents to edit, without sending any selected text over IPC.
let restoreFocus: (() => void) | undefined
function rememberFocus(element: EventTarget | null = document.activeElement) {
  if (!(element instanceof HTMLElement) || open.value || bar.value?.contains(element) ||
      element.closest('[role="menu"]')) return
  const field = element instanceof HTMLInputElement || element instanceof HTMLTextAreaElement ? element : null
  const start = field?.selectionStart
  const end = field?.selectionEnd
  const selection = window.getSelection()
  const range = !field && selection?.rangeCount && !selection.isCollapsed ? selection.getRangeAt(0).cloneRange() : null
  restoreFocus = () => {
    if (!element.isConnected) return
    element.focus({ preventScroll: true })
    if (field && start != null && end != null) field.setSelectionRange(start, end)
    if (range && range.commonAncestorContainer.isConnected && selection) {
      selection.removeAllRanges()
      selection.addRange(range)
    }
  }
}

let pending: Item | undefined
function afterClose() {
  if (open.value) return
  const item = pending
  pending = undefined
  const restore = restoreFocus
  restoreFocus = undefined
  if (!item) return
  // Reka restores its trigger in the same close-auto-focus event.
  void nextTick(async () => {
    if (typeof item.action === 'function') return item.action()
    restore?.()
    await runCommand(item.action)
  })
}

useEventListener(window, 'keydown', event => {
  if (event.key !== 'F10' || event.altKey || event.ctrlKey || event.shiftKey || event.metaKey ||
      event.defaultPrevented || document.querySelector('[role="dialog"],[role="alertdialog"]')) return
  event.preventDefault()
  if (open.value) open.value = ''
  else bar.value?.querySelector<HTMLElement>('[role="menuitem"]')?.focus()
})
</script>

<template>
  <header
    ref="bar"
    :class="{ 'is-fullscreen': fullScreen }"
    class="desktop-menubar search-modern flex shrink-0 items-center gap-2 pl-4 select-none"
    @pointerdown.capture="rememberFocus()"
    @focusin.capture="rememberFocus($event.relatedTarget)"
  >
    <img class="desktop-app-icon shrink-0" width="20" height="20" :src="appIcon" alt="" draggable="false" />
    <NavigationToggle :collapsed="collapsed" @click="emit('toggle')" />
    <Menubar v-model="open" loop aria-label="应用菜单" class="desktop-menu-actions flex min-w-0 items-center">
      <MenubarMenu v-for="menu in menus" :key="menu.title" :value="menu.title">
        <MenubarTrigger
          data-slot="menubar-trigger"
          class="flex h-8 shrink-0 items-center justify-center rounded-sm px-4 text-sm leading-6 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-current"
        >{{ menu.title }}</MenubarTrigger>
        <MenubarContent @close-auto-focus="afterClose">
          <template v-for="(item, index) in menu.items" :key="index">
            <MenubarItem v-if="item" :disabled="item.disabled" @select="pending = item">
              {{ item.label }}
              <span v-if="item.shortcut" class="text-xs text-muted-foreground" aria-hidden="true">{{ item.shortcut }}</span>
            </MenubarItem>
            <MenubarSeparator v-else class="my-2 h-px bg-border" />
          </template>
        </MenubarContent>
      </MenubarMenu>
    </Menubar>
    <div v-if="fullScreen" class="window-controls ml-auto flex h-full shrink-0" role="group" aria-label="窗口控制">
      <TooltipProvider :delay-duration="400">
        <Tooltip v-for="button in windowButtons" :key="button.action">
          <TooltipTrigger as-child>
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              class="window-action h-full w-12 rounded-none"
              :data-action="button.action"
              :aria-label="button.label"
              @click="runCommand(button.action)"
            >
              <component
                :is="button.icon" class="size-4" :class="{ '-scale-x-100': button.action === 'toggleFullscreen' }"
                :stroke-width="1.5" aria-hidden="true"
              />
            </Button>
          </TooltipTrigger>
          <TooltipContent side="bottom" :collision-padding="8">{{ button.label }}</TooltipContent>
        </Tooltip>
      </TooltipProvider>
    </div>
  </header>
  <AboutRedstartDialog v-model:open="aboutOpen" @closed="returnToHelp" />
</template>

<style scoped>
.desktop-menubar {
  app-region: drag;
  background: var(--titlebar);
  color: var(--titlebar-foreground);
  height: var(--desktop-title-height);
  padding-right: max(0px, 100% - env(titlebar-area-width, 100%));
  container-type: inline-size;
}
.desktop-menubar.is-fullscreen { padding-right: 0; }
.desktop-menu-actions, .window-controls { app-region: no-drag; }
.window-action:is(:hover, :focus-visible) {
  background-color: var(--titlebar-hover);
  color: var(--titlebar-foreground);
}
.window-action[data-action="close"]:is(:hover, :focus-visible) {
  background-color: var(--titlebar-close);
  color: var(--destructive-foreground);
}
.window-action:focus-visible { outline: 2px solid currentColor; outline-offset: -2px; }
.desktop-menu-actions > [role="menuitem"]:is(:hover, [data-state="open"]) { background: var(--titlebar-hover); }
@container (width < 544px) {
  .window-controls .window-action { width: 2rem; }
}
@container (width < 480px) {
  .desktop-menu-actions > [role="menuitem"] { padding-inline: 8px; }
}
</style>
