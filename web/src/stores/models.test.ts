import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { ElectronApi, ModelListResponse, ProcessingProfile } from '../../electron/contracts'
import { createCloudProfile, useModelStore } from './legacyModels'
import { useImportSessionStore } from './importSession'
import { useLibraryStore } from './library'

const profile: ProcessingProfile = {
  id: 'chosen', name: '仅向量化配置', workers: 1, vectorize: false,
  embedding: { adapter: 'fastembed', model: 'synthetic', timeout: 120 },
}
const response: ModelListResponse = {
  profiles: [profile, { ...profile, id: 'default' }], default_id: 'default', providers: {},
  adapters: { fastembed: { roles: ['embedding'], execution: 'python', fields: ['model'] } },
}

beforeEach(() => {
  setActivePinia(createPinia())
  useLibraryStore().value.generation = 'library-one'
  window.shiliao = { models: { list: vi.fn(async () => structuredClone(response)) } } as unknown as ElectronApi
})
afterEach(() => { delete window.shiliao })

it('reloads file-backed profiles while retaining a user selection in the same library', async () => {
  const store = useModelStore()
  await store.reload()
  expect(useImportSessionStore().profileId).toBe('default')
  store.accept(profile)
  await store.reload()
  expect(useImportSessionStore().profileId).toBe('chosen')
  expect(store.current?.vision).toBeUndefined()
  expect(store.descriptors.fastembed.roles).toEqual(['embedding'])
  useLibraryStore().value.generation = 'library-two'
  await store.reload()
  expect(useImportSessionStore().profileId).toBe('default')
})

it('ignores an older list response after a newer reload has completed', async () => {
  let release!: (value: ModelListResponse) => void
  vi.mocked(window.shiliao!.models!.list).mockImplementationOnce(() => new Promise(resolve => { release = resolve }))
  const store = useModelStore()
  const earlier = store.reload()
  await store.reload()
  release({ ...response, profiles: [{ ...profile, name: '旧响应' }], default_id: 'chosen' })
  await earlier
  expect(store.profiles.find(value => value.id === 'chosen')?.name).toBe('仅向量化配置')
  expect(useImportSessionStore().profileId).toBe('default')
})

it('keeps the last read data visible on a malformed file and recovers after a successful import', async () => {
  const store = useModelStore()
  await store.reload()
  vi.mocked(window.shiliao!.models!.list).mockRejectedValueOnce(new Error('TOML 语法错误'))
  await store.reload()
  expect(store.loaded).toBe(false)
  expect(store.error).toContain('TOML')
  expect(store.profiles).toHaveLength(2)
  store.accept({ ...profile, id: 'imported', file_revision: 'file-after-import' })
  expect(store.loaded).toBe(true)
  expect(store.error).toBe('')
  expect(store.current?.file_revision).toBe('file-after-import')
})

it('uses no implicit local or first available profile when the library has no default', async () => {
  const store = useModelStore()
  vi.mocked(window.shiliao!.models!.list).mockResolvedValueOnce({ ...response, default_id: null })
  await store.reload()
  expect(useImportSessionStore().profileId).toBe('')
  expect(store.current).toBeUndefined()
  const cloud = createCloudProfile()
  expect(cloud.vision).toMatchObject({ adapter: 'openai-vision', deployment: 'cloud', model: '', base_url: '', provider: '', timeout: 120, retries: 0 })
  expect(cloud.embedding).toMatchObject({ adapter: 'openai-embed', deployment: 'cloud', model: '', timeout: 120, retries: 0 })
  expect(cloud.embedding?.dim).toBeUndefined()
  expect(cloud.runtime).toBeUndefined()
})

it('retains an explicit paused local default and keeps a cloud role usable in mixed profiles', async () => {
  const store = useModelStore()
  await store.reload()
  expect(store.currentPaused).toBe(true)
  expect(store.canUseRole('embedding')).toBe(false)
  const mixed: ProcessingProfile = {
    ...profile, id: 'mixed', vision: { adapter: 'ppocr', deployment: 'local', model: 'ppocr', timeout: 120 },
    embedding: { adapter: 'openai-embed', deployment: 'cloud', provider: 'independent', model: 'cloud-model', timeout: 120, dim: 512 },
    role_paused: { vision: true, embedding: false },
  }
  store.accept(mixed)
  expect(store.currentPaused).toBe(false)
  expect(store.canUseRole('vision')).toBe(false)
  expect(store.canUseRole('embedding')).toBe(true)
})

it('registers an imported profile without changing the selected processing profile', async () => {
  const store = useModelStore()
  await store.reload()
  store.accept({ ...profile, id: 'imported' }, false)
  expect(store.profiles.some(item => item.id === 'imported')).toBe(true)
  expect(useImportSessionStore().profileId).toBe('default')
})

it('clears the active profile immediately when switching libraries', () => {
  const session = useImportSessionStore()
  session.forLibrary('library-one'); session.profileId = 'selected-cloud'
  session.forLibrary('library-two')
  expect(session.profileId).toBe('')
})

it('displays isolated file diagnostics while keeping valid profiles loaded', async () => {
  const errors = [{ id: 'bad', source_path: 'D:/models/bad.toml', message: '字段无效' }]
  vi.mocked(window.shiliao!.models!.list).mockResolvedValueOnce({ ...response, errors })
  const store = useModelStore()
  await store.reload()
  expect(store.loaded).toBe(true)
  expect(store.errors).toEqual(errors)
  expect(store.profiles).toHaveLength(2)
})
