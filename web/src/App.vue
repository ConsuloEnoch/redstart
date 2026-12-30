<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, provide, ref, watch } from 'vue'
import { useWindowSize } from '@vueuse/core'
import { toast } from 'vue-sonner'
import AppSidebar from './components/AppSidebar.vue'
import DesktopMenubar from './components/DesktopMenubar.vue'
import { resizeWithKeys, useHorizontalResize } from './components/useHorizontalResize'
import CatalogueView from './views/CatalogueView.vue'
import LibraryView from './views/LibraryView.vue'
import PanelDock from './components/panels/PanelDock.vue'
import HelpPanel from './components/panels/HelpPanel.vue'
import { Button } from './components/ui/button'
import { Toaster } from './components/ui/sonner'
import LibraryDialogs from './components/LibraryDialogs.vue'
import LibraryWelcome from './views/LibraryWelcome.vue'
import {
  bootstrapHost,
  callTask,
  loadDesktopState,
  reportReady,
  saveDesktopState,
  subscribeTask,
  subscribeHost,
  type HostState,
} from './bridge'
import { useDocumentManagementStore } from './stores/documentManagement'
import { useLibraryStore } from './stores/library'
import { useWorkbenchStore } from './stores/workbench'
import { usePanelStore } from './stores/panels'
import { useModelStore } from './stores/models'
import { useVectorSearchStore } from './stores/vectorSearch'
import { hostPanelContext } from './hostContext'
import { installWorkspaceDrag } from './workspaceDrag'
import { workspaceAutosave } from './domain/workspaceAutosave'
import {
  flushReaderDrafts,
  invalidateReaderPages,
  readerCall,
} from './readerData'
import type { TaskSnapshot } from '../electron/contracts'
import { emptyLayout, type PanelTab } from './domain/panels'

const DocumentsView = defineAsyncComponent(() => import('./views/DocumentsView.vue'))
const SettingsView = defineAsyncComponent(() => import('./views/SettingsView.vue'))

const hasDesktopMenu = Boolean(window.shiliao?.windowMenu)
const store = useWorkbenchStore()
const panels = usePanelStore()
const library = useLibraryStore()
const management = useDocumentManagementStore()
const mainArea = ref<HTMLElement>()
// The outer scroller is shared by routes. Keep the table and reader scrollers independent.
watch(
  [() => store.activeNav, () => store.activeNav === 'documents' ? management.page : null,
    () => library.value.generation],
  () => {
    if (!mainArea.value) return
    mainArea.value.scrollTop = 0
    mainArea.value.scrollLeft = 0
  },
  { flush: 'post' },
)
const host = ref<HostState>({
  mode: 'browser-preview',
  connected: false,
  renderer: '检测中',
  version: '',
  trayReady: false,
  singleInstanceReady: false,
  token: '',
  error: '',
})
const task = ref<TaskSnapshot>({
  task_id: null,
  state: 'idle',
  sequence: 0,
  completed: 0,
  total: 0,
  message: '尚未运行后台任务',
})
const taskError = ref('')
const preferenceWarning = ref('')
const preferencesLoaded = ref(false)
let pollTimer = 0
let unsubscribeTask = () => {}
let unsubscribeHost = () => {}
let unsubscribeLocate = () => {}
let disposeDrag = () => {}
let unsubscribeFlush = () => {}
let pollInFlight: Promise<void> | null = null,
  disposed = false
let changeGeneration = '',
  changeToken = ''
const persistence = workspaceAutosave(
  async () => {
    if (!preferencesLoaded.value || !host.value.connected) return
    await saveDesktopState(
      host.value,
      store.preferencePayload(),
      panels.workspaceSnapshot(),
    )
    preferenceWarning.value = ''
  },
  (error) => {
    preferenceWarning.value =
      error instanceof Error ? error.message : String(error)
  },
)

const taskBadge = ref('')
const unreadProblems = ref(0)
let noticeTimer = 0
let completedDocs = 0
let failedDocs = 0
function clearTaskNotices() {
  window.clearTimeout(noticeTimer)
  noticeTimer = completedDocs = failedDocs = unreadProblems.value = 0
  toast.dismiss('document-updates')
}
watch(() => library.value.generation, () => {
  taskBadge.value = ''
  clearTaskNotices()
})
watch(() => store.activeNav, nav => { if (nav === 'documents') clearTaskNotices() })
function documentUpdate(next: TaskSnapshot) {
  if (next.library_generation !== library.value.generation ||
      !['ingest', 'reocr', 'ocr', 'embed', 'attach'].includes(next.kind ?? '')) return
  if (next.active_count !== undefined) taskBadge.value = next.active_count ? String(next.active_count) : ''
  if (store.activeNav === 'documents' || !next.task_id) return
  if (next.state === 'done') completedDocs++
  else if (['failed', 'partial', 'interrupted'].includes(next.state)) {
    failedDocs++
    unreadProblems.value++
  } else return
  if (noticeTimer) return
  noticeTimer = window.setTimeout(() => {
    const text = [completedDocs && (completedDocs + ' 篇已完成'), failedDocs && (failedDocs + ' 篇需处理')]
      .filter(Boolean).join('，')
    const show = failedDocs ? toast.warning : toast.success
    show(text, { id: 'document-updates', action: {
      label: '查看任务', onClick: () => { navigateMain(); management.page = 'import'; store.activeNav = 'documents' },
    } })
    noticeTimer = completedDocs = failedDocs = 0
  }, 800)
}

function acceptTask(next: TaskSnapshot) {
  useModelStore().acceptTask(next)
  if (
    next.session_id !== task.value.session_id ||
    next.sequence > task.value.sequence
  ) {
    documentUpdate(next)
    task.value = next
    library.acceptTask(next)
  }
}
async function taskAction(op: 'start' | 'cancel') {
  taskError.value = ''
  try {
    acceptTask(await callTask(host.value, op))
  } catch (error) {
    taskError.value = error instanceof Error ? error.message : String(error)
  }
}
function schedulePoll() {
  window.clearTimeout(pollTimer)
  if (!disposed && host.value.connected && !document.hidden)
    pollTimer = window.setTimeout(() => void pollTask(), 2000)
}
async function pollTask() {
  if (pollInFlight) return pollInFlight
  if (!host.value.connected || document.hidden || disposed) {
    schedulePoll()
    return
  }
  pollInFlight = (async () => {
    try {
      await Promise.allSettled([
        callTask(host.value, 'snapshot').then(acceptTask),
        pollReaderChanges(),
      ])
    } finally {
      pollInFlight = null
      schedulePoll()
    }
  })()
  return pollInFlight
}
async function pollReaderChanges() {
  if (!window.shiliao?.reader || !library.ready) return
  const generation = library.value.generation
  if (changeGeneration !== generation) {
    changeGeneration = generation
    changeToken = ''
  }
  try {
    const result = await readerCall<{ generation: string; token: string }>(
      'changes',
      { generation },
    )
    if (
      disposed ||
      generation !== library.value.generation ||
      result.generation !== generation
    )
      return
    const changed = Boolean(changeToken) && changeToken !== result.token
    changeToken = result.token
    if (changed) {
      await invalidateReaderPages(generation)
      useVectorSearchStore().markLibraryChanged(generation)
      window.dispatchEvent(
        new CustomEvent('reader-external-change', { detail: { generation } }),
      )
    }
  } catch {
    /* 下次可见轮询重试；读取错误由所属面板显示。 */
  }
}
function onVisibility() {
  window.clearTimeout(pollTimer)
  if (!document.hidden) void pollTask()
}
function preventFileNavigation(event: DragEvent) {
  if (event.dataTransfer?.types.includes('Files')) event.preventDefault()
}

async function initialize() {
  // The address stays in the host until the catalogue consumes it. A second
  // instance may arrive while the catalogue and its listener are unmounted.
  unsubscribeLocate = window.shiliao?.host.onLocate?.(() => {
    if (!library.ready) {
      toast.info('已收到出处链接，请先打开对应资料库。')
      return
    }
    if (store.activeNav === 'catalogue') return
    const editing = document.querySelector('[role="dialog"], [role="alertdialog"]') ||
      document.activeElement?.matches('input, textarea, [contenteditable="true"]')
    if (editing || library.switchBlocked) {
      toast.info('已收到出处链接，请完成当前操作后返回全目定位。')
      return
    }
    store.activeNav = 'catalogue'
  }) ?? (() => {})
  unsubscribeFlush =
    window.shiliao?.reader?.onFlushRequested?.(async () => {
      await flushReaderDrafts()
      await persistence.flush()
    }) ?? (() => {})
  host.value = await bootstrapHost()
  await reportReady(host.value)
  try {
    const result = await loadDesktopState(host.value)
    if (result.preferences) store.hydratePreferences(result.preferences)
    if (result.layout) panels.hydrate(result.layout)
    preferenceWarning.value = result.warning
  } catch (error) {
    preferenceWarning.value =
      error instanceof Error ? error.message : String(error)
  }
  preferencesLoaded.value = true
  unsubscribeTask = subscribeTask(acceptTask)
  if (host.value.connected) {
    await library.refresh()
    await pollTask()
  }
  unsubscribeHost = subscribeHost((next) => {
    host.value = next
    if (next.connected) {
      void library.refresh()
      void pollTask()
    }
  })
}
watch(
  [
    () => store.preferences,
    () => panels.layout,
    () => panels.sessionTabs,
    () => panels.revision,
    () => panels.dockExpanded,
  ],
  () => {
    if (!preferencesLoaded.value || !host.value.connected) return
    persistence.schedule()
  },
  { deep: true },
)
onMounted(() => {
  disposeDrag = installWorkspaceDrag()
  document.addEventListener('visibilitychange', onVisibility)
  document.addEventListener('dragover', preventFileNavigation)
  document.addEventListener('drop', preventFileNavigation)
  void initialize()
})
onBeforeUnmount(() => {
  disposed = true
  clearTaskNotices()
  disposeDrag()
  document.removeEventListener('visibilitychange', onVisibility)
  document.removeEventListener('dragover', preventFileNavigation)
  document.removeEventListener('drop', preventFileNavigation)
  unsubscribeTask()
  unsubscribeHost()
  unsubscribeLocate()
  unsubscribeFlush()
  window.clearTimeout(pollTimer)
  void persistence.flush().catch(() => {})
  persistence.dispose()
})
const connected = computed(() => host.value.connected)
const persistentDock = computed(() => Boolean(window.shiliao?.reader))
const workspaceReady = computed(() => library.ready || library.demo)
const dockVisible = computed(() => workspaceReady.value && panels.dockOpen)
const dockExpanded = computed(() => dockVisible.value && panels.dockExpanded)
// CSS pixels after application zoom. The two thresholds correspond to the
// navigation + minimum main content + divider + minimum reading pane in styles.css.
const { width: viewportWidth } = useWindowSize()
const startupHelpOpen = ref(false)
const panelActive = computed(() => dockVisible.value || startupHelpOpen.value)
const compactLimit = 192 + 240 + 6 + 320
const singleLimit = 64 + 208 + 6 + 320
const panelOnly = computed(() => panelActive.value && viewportWidth.value < singleLimit)
const splitVisible = computed(() => dockVisible.value && !dockExpanded.value && !panelOnly.value)
const defaultDockWidth = emptyLayout().dockWidth
const keepNavigationOpen = ref(false)
const compactForReader = computed(() => {
  if (viewportWidth.value < singleLimit) return true
  if (!panelActive.value) return false
  if (viewportWidth.value < compactLimit) return true
  if (!splitVisible.value || panels.dockWidth === defaultDockWidth) return false
  const navigationWidth = viewportWidth.value <= 1100 ? 192 : 224
  return viewportWidth.value - panels.dockWidth - navigationWidth - 6 < 240
})
const sidebarCollapsed = computed(() =>
  Boolean(store.preferences.sidebarCollapsed) ||
    (compactForReader.value && (!keepNavigationOpen.value || (panelActive.value && viewportWidth.value < compactLimit))),
)
watch(compactForReader, compact => {
  if (!compact) keepNavigationOpen.value = false
})
function returnToMain(restoreFocus = false) {
  if (startupHelpOpen.value) startupHelpOpen.value = false
  else if (dockVisible.value) panels.toggleDock()
  if (restoreFocus) void nextTick(() => {
    const action = mainArea.value?.querySelector<HTMLElement>('.preview-toggle')
    if (action?.getClientRects().length) action.focus()
    else document.querySelector<HTMLElement>('#main-sidebar [aria-current="page"]')?.focus()
  })
}
function navigateMain() {
  if (panelOnly.value) returnToMain()
  else if (dockExpanded.value) panels.toggleExpanded()
}
function toggleSidebar() {
  const expand = sidebarCollapsed.value
  if (expand && panelActive.value && viewportWidth.value < compactLimit) returnToMain()
  keepNavigationOpen.value = expand && compactForReader.value
  store.preferences.sidebarCollapsed = !expand
}

const startupHelpTab: PanelTab = {
  id: 'startup-help',
  kind: 'help',
  title: '内部帮助',
  resourceKey: 'help:startup',
  pinned: false,
  dirty: false,
  stateVersion: 1,
  state: { route: 'help' },
}
watch(workspaceReady, (ready) => { if (ready) startupHelpOpen.value = false })
function openTechnical() {
  if (workspaceReady.value) panels.openHelp()
  else startupHelpOpen.value = true
}
provide(hostPanelContext, {
  task,
  connected,
  error: taskError,
  action: taskAction,
})
const divider = useHorizontalResize()
const dockMaximum = computed(() => Math.max(320, Math.min(1000, viewportWidth.value - 64 - 208 - 6)))
const renderedDockWidth = computed(() => {
  const rail = viewportWidth.value <= 1100 ? 192 : 224
  const available = viewportWidth.value - (sidebarCollapsed.value ? 64 + 208 : rail + 240) - 6
  return Math.max(320, Math.min(panels.dockWidth, available))
})
function setDockWidth(width: number) {
  keepNavigationOpen.value = false
  panels.resizeDock(Math.min(dockMaximum.value, width))
}
function resizeDock(event: PointerEvent) {
  const width = renderedDockWidth.value
  divider.start(event, delta => setDockWidth(width - delta))
}
watch(splitVisible, visible => { if (!visible) divider.cancel() })
</script>

<template>
  <DesktopMenubar v-if="hasDesktopMenu" :collapsed="sidebarCollapsed" @toggle="toggleSidebar" @help="openTechnical" @navigate="navigateMain" />
  <div
    class="app-shell"
    :class="{
      'panel-open': splitVisible || (startupHelpOpen && !panelOnly),
      'panel-expanded': dockExpanded && !panelOnly,
      'panel-only': panelOnly,
      'sidebar-collapsed': sidebarCollapsed,
    }"
    :style="dockVisible || startupHelpOpen ? { '--dock-width': `${panels.dockWidth}px` } : {}"
  >
    <AppSidebar
      :active="store.activeNav"
      :active-tasks="library.active ? taskBadge : ''"
      :task-problems="unreadProblems"
      :host="host"
      :collapsed="sidebarCollapsed"
      @toggle="toggleSidebar"
      @navigate="navigateMain(); store.activeNav = $event"
      @technical="openTechnical"
    />
    <main ref="mainArea" v-show="!dockExpanded && !panelOnly" class="main-area">
      <p
        v-if="library.error && !library.createParent && !library.pendingSwitch &&
          (store.activeNav === 'settings' || (workspaceReady && store.activeNav !== 'library'))"
        role="alert"
        class="error-text wrap-anywhere"
      >
        {{ library.error }}
      </p>
      <LibraryWelcome
        v-if="library.value.mode === 'none' && store.activeNav !== 'settings'"
      /><CatalogueView
        v-else-if="
          store.activeNav === 'catalogue' && (library.demo || library.ready)
        "
      /><LibraryView
        v-else-if="
          library.value.mode === 'needs_upgrade' &&
          store.activeNav !== 'settings'
        "
      /><DocumentsView
        v-else-if="store.activeNav === 'documents'"
        :task="task"
        :connected="host.connected"
        :error="taskError"
        @snapshot="acceptTask"
        @task="taskAction"
        @panel="panels.openTaskLog(task)"
      /><LibraryView v-else-if="store.activeNav === 'library'" /><SettingsView
        v-else
        :host="host"
        :warning="preferenceWarning"
        :task="task"
        @snapshot="acceptTask"
      />
    </main>
    <div
      v-if="splitVisible"
      class="app-panel-splitter"
      role="separator"
      tabindex="0"
      aria-label="调整阅览工作区宽度"
      aria-controls="reader-dock"
      aria-orientation="vertical"
      :aria-valuemin="320"
      :aria-valuemax="dockMaximum"
      :aria-valuenow="renderedDockWidth"
      :aria-valuetext="renderedDockWidth + ' 像素'"
      @pointerdown="resizeDock"
      @keydown="resizeWithKeys($event, renderedDockWidth, 320, dockMaximum, -1, setDockWidth)"
    ></div>
    <PanelDock
      v-if="persistentDock || dockVisible"
      v-show="dockVisible"
      id="reader-dock"
      :visible="dockVisible"
      :single="panelOnly"
      :return-label="store.activeNav === 'catalogue' ? '返回全目' : '返回主区'"
      @return="returnToMain(true)"
    />
    <aside v-if="startupHelpOpen" class="panel-dock startup-help import-modern" aria-label="内部帮助">
      <header>
        <strong>内部帮助</strong>
        <Button variant="outline" size="sm" @click="returnToMain(true)">关闭帮助</Button>
      </header>
      <HelpPanel :tab="startupHelpTab" />
    </aside>
    <LibraryDialogs />
  </div>
  <Toaster theme="light" position="bottom-right" :gap="16" :offset="24" close-button />
</template>

<style scoped>
.app-shell.panel-expanded {
  grid-template-columns: var(--sidebar-width) minmax(0, 1fr);
}
.app-shell.panel-expanded > .panel-dock {
  grid-column: 2;
  min-width: 0;
}
.startup-help { grid-column: 4; min-width: 0; overflow: hidden; }
.startup-help > header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px;
  border-bottom: 1px solid var(--border);
}
</style>
