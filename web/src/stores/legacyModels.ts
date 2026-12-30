import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import type { ModelAdapterDescriptor, ModelProfileError, ProcessingModel, ProcessingProfile, ProcessingRole } from '../../electron/contracts'
import { useImportSessionStore } from './importSession'
import { useLibraryStore } from './library'

const roles: ProcessingRole[] = ['vision', 'embedding']
export function cloudRoleEnabled(model: ProcessingModel | undefined, role: ProcessingRole): boolean {
  if (!model) return false
  const aliases = role === 'vision' ? ['openai-vision', 'cloud-vision'] : ['openai-embed', 'cloud-embed']
  const compatible = [...aliases, 'openai-compatible', 'openai'].includes(model.adapter)
  return compatible && (model.deployment === 'cloud' || model.deployment === undefined && model.adapter.startsWith('cloud'))
}

export function rolePaused(profile: ProcessingProfile | undefined, role: ProcessingRole): boolean {
  return !!profile?.[role] && (profile.role_paused?.[role] === true || !cloudRoleEnabled(profile[role], role))
}

export function createCloudModel(role: ProcessingRole): ProcessingModel {
  const model: ProcessingModel = {
    adapter: role === 'vision' ? 'openai-vision' : 'openai-embed', deployment: 'cloud',
    provider: '', base_url: '', model: '', timeout: 120,
    retries: 0, concurrency: 1,
  }
  if (role === 'embedding') Object.assign(model, { max_tokens: 512, batch_size: 16 })
  return model
}

export function createCloudProfile(): ProcessingProfile {
  const id = globalThis.crypto?.randomUUID?.() || Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10)
  return { id: 'cloud-' + id, name: '', schema_version: 2, workers: 1, vectorize: false,
    vision: createCloudModel('vision'), embedding: createCloudModel('embedding') }
}

const legacyProviders: Record<string, { kind: string; role: string }> = {
  ppocr: { kind: 'local', role: 'vision' },
  fastembed: { kind: 'local', role: 'embedding' },
  'cloud-vision': { kind: 'cloud', role: 'vision' },
  'cloud-embed': { kind: 'cloud', role: 'embedding' },
  'ollama-vision': { kind: 'ollama', role: 'vision' },
  'ollama-embed': { kind: 'ollama', role: 'embedding' },
  'cloud-file-vision': { kind: 'cloud', role: 'vision' },
}

// Older sidecars advertise providers without editable descriptors. Keep their
// supported adapters available until the updated sidecar supplies the schema.
function legacyDescriptors(providers: typeof legacyProviders): Record<string, ModelAdapterDescriptor> {
  return Object.fromEntries(Object.entries(providers).map(([id, provider]) => {
    const local = provider.kind === 'local'
    const vision = provider.role === 'vision'
    const fields = ['model', 'timeout', ...(local ? ['python', 'cache_dir', 'device'] : ['base_url', 'key_env'])]
    if (vision) fields.push(...(id === 'cloud-file-vision' ? ['chunk_pages', 'chunk_mb'] : ['render_dpi']))
    else fields.push('dim', 'max_tokens', 'batch_size', 'concurrency')
    if (id === 'ppocr') fields.push('lang', 'det_model_dir', 'rec_model_dir', 'cpu_threads', 'det_limit_side_len')
    return [id, { role: provider.role as ProcessingRole, execution: local ? 'python' : 'http', fields }]
  }))
}

export const useModelStore = defineStore('legacy-models', () => {
  const profiles = ref<ProcessingProfile[]>([])
  const adapters = ref<Record<string, ModelAdapterDescriptor>>({})
  const providers = ref<typeof legacyProviders>({})
  const configurationFile = ref('')
  const error = ref('')
  const errors = ref<ModelProfileError[]>([])
  const loaded = ref(false)
  const current = computed(() => profiles.value.find(p => p.id === useImportSessionStore().profileId))
  const currentPaused = computed(() => !!current.value && roles.some(role => !!current.value?.[role]) &&
    roles.every(role => !current.value?.[role] || rolePaused(current.value, role)))
  const descriptors = computed(() => Object.keys(adapters.value).length
    ? adapters.value
    : legacyDescriptors(Object.keys(providers.value).length ? providers.value : legacyProviders))
  let request = 0
  let loadedGeneration: string | undefined

  async function reload() {
    if (!window.shiliao?.models) return
    const ticket = ++request
    const generation = useLibraryStore().value.generation
    const selected = useImportSessionStore().profileId
    try {
      const value = await window.shiliao.models.list()
      if (ticket !== request || generation !== useLibraryStore().value.generation) return
      profiles.value = value.profiles
      adapters.value = value.adapters || {}
      providers.value = value.providers || {}
      configurationFile.value = value.configuration_file || ''
      errors.value = value.errors || []
      const retain = loaded.value && loadedGeneration === generation && value.profiles.some(p => p.id === selected)
      useImportSessionStore().profileId = retain ? selected : value.default_id || ''
      loadedGeneration = generation
      loaded.value = true
      error.value = ''
    } catch (exc) {
      if (ticket === request && generation === useLibraryStore().value.generation) {
        loaded.value = false
        error.value = exc instanceof Error ? exc.message : String(exc)
      }
    }
  }

  function accept(profile: ProcessingProfile, select = true) {
    profiles.value = [...profiles.value.filter(p => p.id !== profile.id), profile]
    if (select) useImportSessionStore().profileId = profile.id
    loadedGeneration = useLibraryStore().value.generation
    loaded.value = true
    error.value = ''
  }

  function canUseRole(role: ProcessingRole, profile: ProcessingProfile | undefined = current.value) {
    return !!profile?.[role] && !rolePaused(profile, role)
  }

  return { profiles, current, currentPaused, adapters, providers, descriptors, configurationFile, error, errors, loaded, reload, accept, canUseRole }
})
