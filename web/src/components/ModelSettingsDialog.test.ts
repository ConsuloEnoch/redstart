import { createPinia, setActivePinia } from 'pinia'
import { DOMWrapper, mount, flushPromises } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { Select } from './ui/select'
import ModelSettingsDialog from './ModelSettingsDialog.vue'
import { useModelStore } from '../stores/legacyModels'
import { useLibraryStore } from '../stores/library'
import { useImportSessionStore } from '../stores/importSession'
import type { ElectronApi, ProcessingProfile } from '../../electron/contracts'

const cloud: ProcessingProfile = {
  id: 'cloud-existing', name: '合成云端配置', schema_version: 2, workers: 1, vectorize: false,
  source_path: 'D:/synthetic/models/cloud-existing.toml', file_revision: 'read-file-one', revision: 'effective-one',
  remote: true, available: true, role_paused: { vision: false, embedding: false }, key_set: { vision: true, embedding: true },
  vision: { deployment: 'cloud', adapter: 'openai-vision', provider: 'OCR vendor',
    base_url: 'https://ocr.synthetic.invalid/v1', model: 'synthetic-vision', timeout: 120,
    retries: 0, concurrency: 2, key_ref: 'stored-ocr-ref', render_dpi: 200,
    options: { temperature: .2, opaque_future_option: { preserve: true } } },
  embedding: { deployment: 'cloud', adapter: 'openai-embed', provider: 'Embedding vendor',
    base_url: 'https://embed.synthetic.invalid/v1', model: 'synthetic-embed', dim: 768,
    timeout: 77, retries: 1, concurrency: 3, max_tokens: 1024, batch_size: 12,
    key_ref: 'stored-embed-ref', query_prefix: 'query: ', document_prefix: 'document: ' },
}
const local: ProcessingProfile = {
  id: 'legacy-local', name: '原本地配置', workers: 1, vectorize: false,
  runtime: { python: 'D:/existing/python.exe', offline: true },
  vision: { deployment: 'local', adapter: 'ppocr', model: 'ppocr', timeout: 120,
    python: 'D:/existing/python.exe', cache_dir: 'D:/existing/cache', device: 'cpu',
    options: { use_doc_unwarping: false } },
}
let wrapper: ReturnType<typeof mount> | undefined
beforeEach(() => {
  setActivePinia(createPinia())
  useModelStore().profiles = [structuredClone(cloud)]
  useModelStore().loaded = true
  useImportSessionStore().profileId = cloud.id
  useLibraryStore().value = { mode: 'ready', generation: 'g', name: '合成库', path: 'D:/synthetic-library',
    counts: {}, warnings: [], schema_version: 10, target_schema: 10, pending_migrations: [] }
  window.shiliao = { models: {
    save: vi.fn(async (profile: ProcessingProfile) => ({ ...profile, id: 'saved', source_path: 'D:/synthetic/models/saved.toml',
      file_revision: 'saved-file-two', remote: true, key_set: { vision: true, embedding: true } })),
    select: vi.fn(async () => ({ profile_id: 'saved' })),
    test: vi.fn(async () => ({ task_id: 'model-test', state: 'running', sequence: 1, total: 0, completed: 0,
      message: '合成测试', kind: 'model-test' })),
    list: vi.fn(async () => ({ profiles: [structuredClone(cloud)], providers: {}, default_id: cloud.id,
      adapters: { 'openai-vision': { roles: ['ocr'], execution: 'http', fields: [], options: ['temperature', 'max_tokens'] },
        'openai-embed': { roles: ['embedding'], execution: 'http', fields: [] } } })),
    importConfig: vi.fn(),
  } } as unknown as ElectronApi
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
})
afterEach(() => {
  wrapper?.unmount(); wrapper = undefined
  delete window.shiliao; vi.restoreAllMocks(); vi.unstubAllGlobals()
})
async function render() {
  wrapper = mount(ModelSettingsDialog, { attachTo: document.body, props: { task: { task_id: null, state: 'idle', sequence: 0, total: 0, completed: 0, message: '' }, disabled: false } })
  await flushPromises()
  return dialog()
}
function dialog() {
  return new DOMWrapper(document.body.querySelector<HTMLElement>('[role="dialog"]')!)
}
function profileSelect() {
  return wrapper!.findAllComponents(Select).find(component => component.find('[aria-label="模型配置"]').exists())!
}
async function selectProfile(id: string) {
  profileSelect().vm.$emit('update:modelValue', 'profile:' + id)
  await flushPromises()
}
async function save() {
  await dialog().findAll('button').find(button => button.text() === '保存并使用')!.trigger('click')
  await flushPromises()
}
function emptyStore() { useModelStore().profiles = []; useImportSessionStore().profileId = '' }
async function fillOCR(w: Awaited<ReturnType<typeof render>>) {
  await w.get('input[aria-label="vision配置名称"]').setValue('新云端 OCR')
  await w.get('input[aria-label="vision服务商"]').setValue('任意云端服务')
  await w.get('input[aria-label="visionBase URL"]').setValue('https://new.synthetic.invalid/v1')
  await w.get('input[aria-label="vision模型"]').setValue('vision-model')
}

it('shows exactly eight OCR and five embedding basic fields with advanced settings collapsed', async () => {
  const w = await render()
  expect(w.get('[data-testid="vision-basic"]').findAll('input')).toHaveLength(8)
  expect(w.get('[data-testid="embedding-basic"]').findAll('input')).toHaveLength(5)
  expect(w.get('[data-testid="vision-basic"]').findAll('label').map(item => item.text()))
    .toEqual(['配置名称', '服务商', 'Base URL', 'API Key', '模型', '超时（秒）', '额外重试次数', '请求并发'])
  expect(w.get('[data-testid="embedding-basic"]').findAll('label').map(item => item.text()))
    .toEqual(['服务商', 'API Key', 'Base URL', '模型', '向量维度'])
  expect(w.get('[data-testid="vision-advanced"] button').attributes('aria-expanded')).toBe('false')
  expect(w.get('[data-testid="embedding-advanced"] button').attributes('aria-expanded')).toBe('false')
  expect(w.find('select[aria-label="vision部署位置"]').exists()).toBe(false)
  expect(w.find('select[aria-label="vision适配器"]').exists()).toBe(false)
  expect(w.text()).not.toContain('Python环境')
})

it('saves freeform service names without guessing protocol and preserves advanced values and empty-key references', async () => {
  const w = await render()
  await w.get('input[aria-label="vision服务商"]').setValue('Independent service identifier')
  await w.get('input[aria-label="visionBase URL"]').setValue('https://edited.synthetic.invalid/v1')
  await w.get('input[aria-label="vision请求并发"]').setValue('4')
  await w.get('input[aria-label="embedding模型"]').setValue('new-vector-model')
  await save()
  const [profile, keys, revision, clear] = vi.mocked(window.shiliao!.models!.save).mock.calls[0]!
  expect(profile.vision).toMatchObject({ adapter: 'openai-vision', deployment: 'cloud', provider: 'Independent service identifier',
    base_url: 'https://edited.synthetic.invalid/v1', concurrency: 4, key_ref: 'stored-ocr-ref', render_dpi: 200 })
  expect(profile.vision?.options).toEqual(cloud.vision?.options)
  expect(profile.embedding).toMatchObject({ model: 'new-vector-model', timeout: 77, retries: 1, concurrency: 3,
    max_tokens: 1024, batch_size: 12, query_prefix: 'query: ', document_prefix: 'document: ', key_ref: 'stored-embed-ref' })
  expect(keys).toEqual({ vision: '', embedding: '' })
  expect(revision).toBe('read-file-one'); expect(clear).toEqual([])
  for (const key of ['source_path', 'file_revision', 'revision', 'role_paused', 'remote', 'key_set']) expect(profile).not.toHaveProperty(key)
  expect(window.shiliao!.models!.select).toHaveBeenCalledWith('g', 'saved')
  expect(useImportSessionStore().profileId).toBe('saved')
})

it('sends a new password separately and explicitly clears another role only when requested', async () => {
  const w = await render()
  await w.get('input[aria-label="vision密钥"]').setValue('synthetic-private-key')
  await w.get('[data-testid="embedding-advanced"] button').trigger('click')
  await flushPromises()
  await w.get('[aria-label="embedding清除密钥"]').trigger('click')
  expect(w.get('input[aria-label="embedding密钥"]').attributes()).toHaveProperty('disabled')
  await save()
  const [profile, keys, , clear] = vi.mocked(window.shiliao!.models!.save).mock.calls[0]!
  expect(JSON.stringify(profile)).not.toContain('synthetic-private-key')
  expect(keys).toEqual({ vision: 'synthetic-private-key', embedding: '' })
  expect(clear).toEqual(['embedding'])
  expect(JSON.stringify(useModelStore().profiles)).not.toContain('synthetic-private-key')
})

it('starts with an empty cloud form and saves only OCR when embedding has not been filled', async () => {
  emptyStore()
  const w = await render()
  expect((w.get('input[aria-label="vision模型"]').element as HTMLInputElement).value).toBe('')
  expect((w.get('input[aria-label="visionBase URL"]').element as HTMLInputElement).value).toBe('')
  expect((w.get('input[aria-label="向量维度"]').element as HTMLInputElement).value).toBe('')
  expect((w.get('input[aria-label="vision额外重试次数"]').element as HTMLInputElement).value).toBe('0')
  await fillOCR(w); await save()
  const [profile, keys, revision] = vi.mocked(window.shiliao!.models!.save).mock.calls[0]!
  expect(profile.name).toBe('新云端 OCR'); expect(profile.vision?.model).toBe('vision-model')
  expect(profile).not.toHaveProperty('embedding'); expect(profile).not.toHaveProperty('runtime')
  expect(keys).toEqual({ vision: '' }); expect(revision).toBeUndefined()
})

it('supports the five-field embedding-only workflow without an OCR name or a library', async () => {
  emptyStore(); useLibraryStore().value.mode = 'none'
  const w = await render()
  await w.get('input[aria-label="embedding服务商"]').setValue('Vector service')
  await w.get('input[aria-label="embeddingBase URL"]').setValue('https://vector.synthetic.invalid/v1')
  await w.get('input[aria-label="embedding模型"]').setValue('embedding-model')
  await w.get('input[aria-label="向量维度"]').setValue('1024')
  await save()
  const [profile, keys] = vi.mocked(window.shiliao!.models!.save).mock.calls[0]!
  expect(profile).not.toHaveProperty('vision')
  expect(profile.name).toBe('Vector service / embedding-model')
  expect(profile.embedding).toMatchObject({ adapter: 'openai-embed', deployment: 'cloud', dim: 1024, timeout: 120, retries: 0 })
  expect(keys).toEqual({ embedding: '' })
  expect(window.shiliao!.models!.select).not.toHaveBeenCalled()
})

it('rejects incomplete configurations without saving a placeholder model', async () => {
  emptyStore()
  const w = await render()
  await w.get('input[aria-label="embedding服务商"]').setValue('partially configured')
  await save()
  expect(w.get('[role="alert"]').text()).toContain('Base URL')
  expect(window.shiliao!.models!.save).not.toHaveBeenCalled()
  expect(wrapper!.emitted('close')).toBeUndefined()
})

it('keeps old local settings read-only and creates a separate cloud draft', async () => {
  useModelStore().profiles = [structuredClone(local)]
  useImportSessionStore().profileId = local.id
  const w = await render()
  expect(w.text()).toContain('本地模型已暂停')
  expect(w.get('input[aria-label="vision模型"]').attributes()).toHaveProperty('disabled')
  expect(w.find('input[aria-label="visionPython环境"]').exists()).toBe(false)
  expect(w.find('input[aria-label="公共Python环境"]').exists()).toBe(false)
  const test = w.findAll('button').find(button => button.text().includes('测试OCR'))!
  expect(test.attributes()).toHaveProperty('disabled')
  await w.findAll('button').find(button => button.text() === '新增云端配置')!.trigger('click')
  expect(w.get('input[aria-label="vision模型"]').attributes('disabled')).toBeUndefined()
  expect(useImportSessionStore().profileId).toBe(local.id)
  expect(useModelStore().profiles[0]?.runtime).toEqual(local.runtime)
})

it('edits a cloud role without changing the paused local role or its runtime', async () => {
  const mixed = { ...structuredClone(local), embedding: structuredClone(cloud.embedding), role_paused: { vision: true, embedding: false } }
  useModelStore().profiles = [mixed]; useImportSessionStore().profileId = mixed.id
  const w = await render()
  await w.get('input[aria-label="embedding模型"]').setValue('updated-remote-embedding')
  await save()
  const [profile, keys] = vi.mocked(window.shiliao!.models!.save).mock.calls[0]!
  expect(profile.vision).toEqual(local.vision)
  expect(profile.runtime).toEqual(local.runtime)
  expect(profile.embedding?.model).toBe('updated-remote-embedding')
  expect(keys).toEqual({ embedding: '' })
})

it('registers and displays imported files without selecting them for the library', async () => {
  vi.mocked(window.shiliao!.models!.importConfig).mockResolvedValueOnce({ ...structuredClone(cloud), id: 'imported', name: '导入配置' })
  const w = await render()
  await w.findAll('button').find(button => button.text().includes('读取配置文件'))!.trigger('click')
  await flushPromises()
  expect((w.get('input[aria-label="vision配置名称"]').element as HTMLInputElement).value).toBe('导入配置')
  expect(useModelStore().profiles.some(profile => profile.id === 'imported')).toBe(true)
  expect(useImportSessionStore().profileId).toBe(cloud.id)
  expect(window.shiliao!.models!.select).not.toHaveBeenCalled()
  await save()
  expect(window.shiliao!.models!.select).toHaveBeenCalledWith('g', 'saved')
})

it('tests only a synthetic sample without selecting a saved test configuration', async () => {
  const w = await render()
  await w.findAll('button').find(button => button.text().includes('测试OCR'))!.trigger('click')
  await flushPromises()
  expect(window.shiliao!.models!.test).toHaveBeenCalledWith('saved', 'vision')
  expect(window.shiliao!.models!.select).not.toHaveBeenCalled()
  expect(useImportSessionStore().profileId).toBe(cloud.id)
  expect(wrapper!.emitted('snapshot')).toHaveLength(1)
})

it('shows the actual and configured embedding dimensions from a completed test', async () => {
  const w = await render()
  await wrapper!.setProps({ task: { task_id: 'model-test', kind: 'model-test', state: 'failed', sequence: 2, completed: 0, total: 0,
    message: '向量维度不匹配', error: '请修正维度', result: { profile_id: cloud.id, synthetic_only: true, embedding: { actual_dim: 1024, configured_dim: 768 } } } })
  expect(w.text()).toContain('实际向量维度：1024')
  expect(w.text()).toContain('配置向量维度：768')
  expect(w.text()).not.toContain('合成样本协议通过')
})

it('hides another profile test result when browsing a different configuration or a new draft', async () => {
  useModelStore().profiles.push({ ...structuredClone(cloud), id: 'cloud-other', name: '其他配置' })
  const w = await render()
  await wrapper!.setProps({ task: { task_id: 'model-test', kind: 'model-test', state: 'done', sequence: 2, completed: 1, total: 1,
    message: '合成验收完成', result: { profile_id: cloud.id, synthetic_only: true, embedding: { actual_dim: 768, configured_dim: 768 } } } })
  expect(w.get('.model-test-state').text()).toContain('实际向量维度：768')
  await selectProfile('cloud-other')
  expect(w.find('.model-test-state').exists()).toBe(false)
  expect(w.text()).not.toContain('实际向量维度')
  await w.findAll('button').find(button => button.text() === '新增云端配置')!.trigger('click')
  expect(w.text()).not.toContain('合成样本协议通过')
  expect(w.text()).not.toContain('实际向量维度')
})

it('labels matching results as the last saved configuration test after an unsaved edit', async () => {
  const w = await render()
  await wrapper!.setProps({ task: { task_id: 'model-test', kind: 'model-test', state: 'done', sequence: 2, completed: 1, total: 1,
    message: '合成验收完成', result: { profile_id: cloud.id, synthetic_only: true, embedding: { actual_dim: 768, configured_dim: 768 } } } })
  await w.get('input[aria-label="向量维度"]').setValue('1024')
  const feedback = w.get('.model-test-state').text()
  expect(feedback).toContain('上次已保存配置测试（cloud-existing）')
  expect(feedback).toContain('配置向量维度：768')
  expect(feedback).not.toContain('配置向量维度：1024')
})

it('identifies legacy results without a profile ID and does not attribute their dimensions to the current form', async () => {
  const w = await render()
  await wrapper!.setProps({ task: { task_id: 'legacy-test', kind: 'model-test', state: 'done', title: '早先的向量测试', sequence: 2, completed: 1, total: 1,
    message: '完成', result: { synthetic_only: true, embedding: { dim: 512 } } } })
  expect(w.get('.model-test-unbound').text()).toContain('旧测试信息（配置未知，未关联当前表单）')
  expect(w.get('.model-test-unbound').text()).toContain('早先的向量测试')
  expect(w.text()).not.toContain('实际向量维度')
  expect(w.text()).not.toContain('合成样本协议通过')
})

it('retains revision conflicts and reads the new revision on reload', async () => {
  vi.mocked(window.shiliao!.models!.save).mockRejectedValueOnce(new Error('配置文件已在外部修改，请重载。'))
  vi.mocked(window.shiliao!.models!.list).mockResolvedValueOnce({ profiles: [{ ...structuredClone(cloud), file_revision: 'external-file' }],
    default_id: cloud.id, providers: {} })
  const w = await render()
  await save()
  expect(w.get('[role="alert"]').text()).toContain('外部修改')
  expect(wrapper!.emitted('close')).toBeUndefined()
  await w.findAll('button').find(button => button.text() === '重载配置')!.trigger('click')
  await flushPromises(); await save()
  expect(vi.mocked(window.shiliao!.models!.save).mock.calls[1]![2]).toBe('external-file')
})

it.each(['import', 'browse'] as const)('reloads the %s preview with its latest revision without changing the active library profile', async mode => {
  const preview = { ...structuredClone(cloud), id: 'cloud-preview', name: '预览配置 B', file_revision: 'preview-file-old' }
  useModelStore().profiles.push(preview)
  vi.mocked(window.shiliao!.models!.importConfig).mockResolvedValueOnce(preview)
  vi.mocked(window.shiliao!.models!.list).mockResolvedValueOnce({ profiles: [structuredClone(cloud),
    { ...structuredClone(preview), name: '外部更新的 B', file_revision: 'preview-file-new' }], providers: {}, default_id: cloud.id })
  vi.mocked(window.shiliao!.models!.save).mockImplementationOnce(async profile => ({ ...profile, file_revision: 'preview-file-saved' }))
  const w = await render()
  if (mode === 'import') {
    await w.findAll('button').find(button => button.text().includes('读取配置文件'))!.trigger('click')
    await flushPromises()
  } else await selectProfile(preview.id)
  await w.findAll('button').find(button => button.text() === '重载配置')!.trigger('click')
  await flushPromises()
  expect(profileSelect().props('modelValue')).toBe('profile:' + preview.id)
  expect((w.get('input[aria-label="vision配置名称"]').element as HTMLInputElement).value).toBe('外部更新的 B')
  await w.get('.model-file-info button').trigger('click')
  await flushPromises()
  expect(w.text()).toContain('preview-file-new')
  expect(useImportSessionStore().profileId).toBe(cloud.id)
  expect(window.shiliao!.models!.select).not.toHaveBeenCalled()
  await save()
  const [profile, , revision] = vi.mocked(window.shiliao!.models!.save).mock.calls[0]!
  expect(profile.id).toBe(preview.id)
  expect(revision).toBe('preview-file-new')
  expect(window.shiliao!.models!.select).toHaveBeenCalledWith('g', preview.id)
})

it('replaces a removed preview with a new draft and an explicit error while retaining the library selection', async () => {
  const preview = { ...structuredClone(cloud), id: 'removed-preview', name: '随后移除的配置' }
  useModelStore().profiles.push(preview)
  const w = await render()
  await selectProfile(preview.id)
  await w.findAll('button').find(button => button.text() === '重载配置')!.trigger('click')
  await flushPromises()
  expect(w.get('[role="alert"]').text()).toContain('预览配置 removed-preview 已不存在或无法读取')
  expect((w.get('input[aria-label="vision模型"]').element as HTMLInputElement).value).toBe('')
  expect(useImportSessionStore().profileId).toBe(cloud.id)
  expect(window.shiliao!.models!.select).not.toHaveBeenCalled()
})

it('keeps add and import accessible when listing fails and reports isolated bad file paths', async () => {
  emptyStore(); useModelStore().loaded = false; useModelStore().error = '模型列表读取失败'
  useModelStore().errors = [{ source_path: 'D:/synthetic/models/bad.toml', message: '不支持的配置字段' }]
  const w = await render()
  const read = w.findAll('button').find(button => button.text().includes('读取配置文件'))!
  expect(read.attributes('disabled')).toBeUndefined()
  expect(w.text()).toContain('bad.toml')
  await fillOCR(w); await save()
  expect(window.shiliao!.models!.save).toHaveBeenCalledTimes(1)
})

it('disables editing and test actions when the parent blocks changes', async () => {
  const w = await render()
  await wrapper!.setProps({ disabled: true })
  expect(w.get('input[aria-label="vision服务商"]').attributes()).toHaveProperty('disabled')
  expect(w.get('input[aria-label="embedding模型"]').attributes()).toHaveProperty('disabled')
  expect(w.findAll('button').find(button => button.text().includes('测试OCR'))!.attributes()).toHaveProperty('disabled')
})
