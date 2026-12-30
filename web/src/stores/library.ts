import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import type { LibraryIndexStatus, LibrarySnapshot, OcrStatus, PathGrant, TaskSnapshot, RecentLibrary } from '../../electron/contracts'
import type { PanelTab } from '../domain/panels'
import { usePanelStore } from './panels'
import { useWorkbenchStore } from './workbench'
import { flushReaderDrafts, readerError as describe } from '../readerData'

const normalizedPath = (path: unknown) => typeof path === 'string'
  ? path.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase()
  : ''

export function readingTabBelongsToLibrary(tab: PanelTab, library: LibrarySnapshot): boolean {
  const path = normalizedPath(tab.state.libraryPath)
  if (library.mode === 'demo') return !path
  if (!path || path !== normalizedPath(library.path)) return false
  const uuid = tab.state.libraryUuid
  return !uuid || !library.libraryUuid || uuid === library.libraryUuid
}

interface SwitchRequest {
  mode: 'create' | 'open'
  grant: PathGrant
  generation: string
}

export const useLibraryStore = defineStore('library', () => {
  const value = ref<LibrarySnapshot>({
    mode: window.shiliao ? 'none' : 'demo', generation: 'initial', path: null,
    name: window.shiliao ? '未打开资料库' : '合成演示库', schema_version: null,
    target_schema: null, pending_migrations: [], counts: {}, warnings: [],
  })
  const ocr = ref<OcrStatus>({ cpu_available: false, mode: 'unknown', loaded: false, message: '正在检测 OCR…' })
  const recent = ref<RecentLibrary[]>([])
  const loadingRecent = ref(false)
  const recentError = ref('')
  const forgetting = ref('')
  const error = ref('')
  const maintenanceSummary = ref('')
  const maintenanceTask = ref<TaskSnapshot | null>(null)
  const indexStatus = ref<LibraryIndexStatus | null>(null)
  const active = ref(false)
  const choosing = ref(false)
  const upgrading = ref(false)
  const pendingSwitch = ref<SwitchRequest | null>(null)
  const createParent = ref<PathGrant | null>(null)
  const name = ref('我的资料库')
  const menuOpen = ref(false)
  const demo = computed(() => value.value.mode === 'demo')
  const ready = computed(() => value.value.mode === 'ready')
  const currentRecentId = computed(() => {
    const path = normalizedPath(value.value.path)
    return path ? recent.value.find(item => normalizedPath(item.displayPath) === path)?.id : undefined
  })
  const switchBlocked = computed(() => active.value || choosing.value || upgrading.value)
  let revision = 0
  let recentRequest = 0
  function accept(next: LibrarySnapshot) {
    revision++
    if (next.mode === 'ready' || next.mode === 'demo')
      useWorkbenchStore().enterContext(next.mode === 'ready', next.generation, next.path ?? '')
    const changed = next.generation !== value.value.generation || next.mode !== value.value.mode
    if (changed) {
      maintenanceSummary.value = ''
      maintenanceTask.value = null
      indexStatus.value = null
      pendingSwitch.value = null
      createParent.value = null
      const panels = usePanelStore()
      panels.endDrag()
      if (!panels.allTabs.some(tab => tab.dirty && !tab.state.draftSafe)) {
        for (const tab of [...panels.allTabs]) {
          if (!['document', 'source', 'diff'].includes(tab.kind)) continue
          if (next.mode === 'none' && tab.state.libraryPath) continue
          if (!readingTabBelongsToLibrary(tab, next)) {
            panels.close(tab.id, true)
          } else if (next.mode === 'ready') {
            tab.state.libraryGeneration = next.generation
            if (next.libraryUuid) tab.state.libraryUuid = next.libraryUuid
            tab.resourceKey = `${tab.kind}:${next.generation}:${Number(tab.state.docId)}`
          }
        }
      }
    }
    value.value = next
    error.value = ''
  }
  async function refresh() {
    if (!window.shiliao) return
    const ticket = revision
    try {
      const [snapshot, status] = await Promise.all([window.shiliao.libraries.snapshot(), window.shiliao.imports.ocrStatus()])
      if (ticket === revision) { accept(snapshot); ocr.value = status }
    } catch (exc) {
      if (ticket === revision) error.value = describe(exc)
    }
  }

  async function prepareSwitch(generation: string) {
    await flushReaderDrafts()
    if (generation !== value.value.generation) throw new Error('当前资料库已改变，请重新选择。')
    if (active.value) throw new Error('任务进行中，请先停止或等待完成。')
    if (usePanelStore().allTabs.some(tab => tab.dirty && !tab.state.draftSafe))
      throw new Error('存在尚未持久保存的标签，请先保存或关闭后再切换资料库。')
  }

  async function useGrant({ mode, grant, generation }: SwitchRequest) {
    if (mode === 'create') {
      createParent.value = grant
    } else {
      const library = await window.shiliao!.libraries.open(grant.id)
      if (generation === value.value.generation) accept(library)
    }
  }

  async function choose(mode: SwitchRequest['mode'], recentItem?: RecentLibrary) {
    if (choosing.value || upgrading.value || pendingSwitch.value || createParent.value || recentItem?.available === false) return
    const generation = value.value.generation
    error.value = ''
    menuOpen.value = false
    choosing.value = true
    try {
      await prepareSwitch(generation)
      if (!window.shiliao) throw new Error('请在 Electron 中选择资料库。')
      const grant = recentItem ?? await window.shiliao.libraries.choose(mode)
      if (!grant || generation !== value.value.generation) return
      if (active.value) throw new Error('任务进行中，请先停止或等待完成。')
      const request = { mode, grant, generation }
      if (ready.value && (mode === 'create' || normalizedPath(grant.displayPath) !== normalizedPath(value.value.path))) {
        pendingSwitch.value = request
        return
      }
      await useGrant(request)
    } catch (exc) {
      if (generation === value.value.generation) error.value = describe(exc)
    } finally {
      choosing.value = false
    }
  }

  async function confirmSwitch() {
    const request = pendingSwitch.value
    if (!request || choosing.value) return
    choosing.value = true
    error.value = ''
    try {
      // The task queue and draft state may have changed while the prompt was open.
      await prepareSwitch(request.generation)
      if (pendingSwitch.value !== request) return
      await useGrant(request)
      pendingSwitch.value = null
    } catch (exc) {
      if (request.generation === value.value.generation) error.value = describe(exc)
    } finally {
      choosing.value = false
    }
  }

  function dismissDialog() {
    if (choosing.value) return
    pendingSwitch.value = null
    createParent.value = null
    error.value = ''
  }

  async function create() {
    const parent = createParent.value
    if (choosing.value || !parent || !window.shiliao) return
    const generation = value.value.generation
    error.value = ''
    if (!name.value.trim()) {
      error.value = '请输入资料库名称。'
      return
    }
    choosing.value = true
    try {
      await prepareSwitch(generation)
      if (createParent.value !== parent) return
      const library = await window.shiliao.libraries.create(parent.id, name.value)
      if (value.value.generation !== generation) return
      accept(library)
      createParent.value = null
      await refresh()
    } catch (exc) {
      if (generation === value.value.generation) error.value = describe(exc)
    } finally {
      choosing.value = false
    }
  }

  async function openRecent(id: string) {
    const item = recent.value.find(row => row.id === id)
    if (item) await choose('open', item)
  }

  async function loadRecent() {
    if (!window.shiliao) return
    const ticket = ++recentRequest
    loadingRecent.value = true
    recentError.value = ''
    try {
      const rows = await window.shiliao.libraries.recent()
      if (ticket === recentRequest) recent.value = rows
    } catch (exc) {
      if (ticket === recentRequest) recentError.value = describe(exc)
    } finally {
      if (ticket === recentRequest) loadingRecent.value = false
    }
  }

  async function forgetRecent(id: string) {
    if (!window.shiliao || forgetting.value) return
    forgetting.value = id
    recentError.value = ''
    try {
      await window.shiliao.libraries.forgetRecent(id)
      recent.value = recent.value.filter(item => item.id !== id)
      await loadRecent()
    } catch (exc) {
      recentError.value = describe(exc)
    } finally {
      forgetting.value = ''
    }
  }

  function acceptTask(task: TaskSnapshot) {
    if (task.kind?.startsWith('library-') && task.library_generation === value.value.generation) {
      const previous = maintenanceTask.value
      if (previous && previous.session_id === task.session_id && previous.sequence > task.sequence) return
      maintenanceTask.value = task
      if (task.result?.indexStatus && task.state === 'done') {
        indexStatus.value = task.result.indexStatus
        value.value.warnings = value.value.warnings.filter(text => !value.value.indexWarnings?.includes(text))
        value.value.indexWarnings = []
      } else if (['library-index-status', 'library-index-optimize', 'library-index-rebuild'].includes(task.kind)) {
        indexStatus.value = null
      }
    }
    active.value = task.active_count !== undefined
      ? task.active_count > 0
      : ['pending', 'running', 'pausing', 'paused', 'stopping'].includes(task.state)
    const next = task.result?.library as LibrarySnapshot | undefined
    if (!next || (task.library_generation !== value.value.generation && next.generation !== value.value.generation)) return
    if (task.kind === 'library-migrate' && next.mode === 'ready') {
      const previous = normalizedPath(task.result?.oldPath)
      for (const tab of usePanelStore().allTabs) {
        if (previous && normalizedPath(tab.state.libraryPath) === previous &&
          (!tab.state.libraryUuid || tab.state.libraryUuid === next.libraryUuid)) {
          tab.state.libraryPath = next.path
        }
      }
    }
    accept(next)
    if (task.kind?.startsWith('library-') && task.state === 'done' && task.result) {
      const details = task.result
      maintenanceSummary.value = [
        details.warning || '库维护已完成', details.path, details.archive,
        details.pre_restore_backup && '恢复前备份 ' + details.pre_restore_backup,
        details.residue && '来源残留 ' + details.residue,
      ].filter(Boolean).join(' · ')
    }
  }

  async function upgrade() {
    if (upgrading.value || choosing.value || value.value.mode !== 'needs_upgrade' || !window.shiliao) return
    const generation = value.value.generation
    error.value = ''
    upgrading.value = true
    try {
      await prepareSwitch(generation)
      const task = await window.shiliao.libraries.upgrade(generation)
      if (generation === value.value.generation) acceptTask(task)
    } catch (exc) {
      if (generation === value.value.generation) error.value = describe(exc)
    } finally {
      upgrading.value = false
    }
  }

  return {
    value, ocr, recent, currentRecentId, maintenanceSummary, maintenanceTask, indexStatus,
    loadingRecent, recentError, forgetting, error, active, choosing, upgrading,
    switchBlocked, pendingSwitch, createParent, name, menuOpen, demo, ready, accept, refresh, choose,
    confirmSwitch, dismissDialog, create, openRecent, loadRecent, forgetRecent, acceptTask, upgrade,
  }
})
