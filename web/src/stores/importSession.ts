import { defineStore } from 'pinia'
import { ref, shallowRef } from 'vue'
import type {
  FolderMode,
  ImportPlan,
  PathGrant,
  ImportEngine,
  IngestionConfig,
  ImportAssignment,
  ProcessingSelection,
} from '../../electron/contracts'
import { defaultIngestion } from '../domain/ingestion'

export interface ImportProblem {
  title: string
  reason: string
  excluded?: number
  documentId?: number
  mixed?: ImportAssignment
}

export interface PendingSubmission {
  id: string
  generation: string
  planId: string
  revision: string
  assignments: ImportAssignment[]
  engine: ImportEngine
  processing: ProcessingSelection
  problems: ImportProblem[]
  accepted: number
  sourceLabels?: Record<string, string>
  acceptedSources?: string[]
  resolved?: boolean
}

// Direct imports keep only outstanding receipts and unread problems in memory,
// scoped to this open library. Only the legacy host uses a selection draft.
export const useImportSessionStore = defineStore('import-session', () => {
  const generation = ref(''),
    sources = ref<PathGrant[]>([]),
    plan = ref<ImportPlan | null>(null),
    selected = ref<Record<string, string>>({}),
    engine = ref<ImportEngine>('text'),
    profileId = ref(''),
    lastPreflightId = ref('')
  const ingestion = ref<IngestionConfig>(defaultIngestion()),
    defaultsLoaded = ref(false),
    defaultsLoading = ref(false),
    defaultsError = ref('')
  const folderMode = ref<FolderMode>('by_file')
  const pending = shallowRef<PendingSubmission[]>([])
  const pendingPreflightTaskId = ref('')
  let defaultsRequest = 0
  function forLibrary(next: string) {
    if (next === generation.value) return
    generation.value = next
    sources.value = []
    plan.value = null
    selected.value = {}
    engine.value = 'text'
    profileId.value = ''
    lastPreflightId.value = ''
    pendingPreflightTaskId.value = ''
    pending.value = []
    folderMode.value = 'by_file'
    ingestion.value = defaultIngestion()
    defaultsLoaded.value = false
    defaultsLoading.value = false
    defaultsError.value = ''
    defaultsRequest++
  }
  async function loadDefaults() {
    if (defaultsLoaded.value || defaultsLoading.value) return
    const api = window.shiliao?.imports.defaults
    if (!api) {
      defaultsLoaded.value = true
      return
    }
    const current = generation.value,
      ticket = ++defaultsRequest
    defaultsLoading.value = true
    try {
      const value = await api(current)
      if (ticket === defaultsRequest && current === generation.value) {
        ingestion.value = JSON.parse(JSON.stringify(value.config))
        defaultsLoaded.value = true
        defaultsError.value = ''
      }
    } catch (exc) {
      if (ticket === defaultsRequest) defaultsError.value = exc instanceof Error ? exc.message : String(exc)
    } finally {
      if (ticket === defaultsRequest) defaultsLoading.value = false
    }
  }
  return {
    generation,
    sources,
    plan,
    selected,
    engine,
    profileId,
    lastPreflightId,
    pendingPreflightTaskId,
    pending,
    folderMode,
    ingestion,
    defaultsLoaded,
    defaultsLoading,
    defaultsError,
    loadDefaults,
    forLibrary,
  }
})
