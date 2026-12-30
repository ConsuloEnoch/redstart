import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { mount, flushPromises } from '@vue/test-utils'
import VectorSearchWorkspace from './VectorSearchWorkspace.vue'
import { useLibraryStore } from '../stores/library'
import { useWorkbenchStore } from '../stores/workbench'
import { useVectorSearchStore } from '../stores/vectorSearch'
import { usePanelStore } from '../stores/panels'
import { useModelStore } from '../stores/models'
import { persistedTab } from '../domain/dockviewState'
import { overlapBatch, passageResult, readyStatus, searchResult } from '../../e2e/vector-fixture'

describe('VectorSearchWorkspace', () => {
  const originalShiliao = window.shiliao

  beforeEach(() => {
    setActivePinia(createPinia())
  })

  afterEach(() => {
    window.shiliao = originalShiliao
  })

  it('withholds partial coverage, ignores stopped progress and limits the next supplement batch', async () => {
    const status = readyStatus()
    Object.assign(status.coverage, { embedCandidateIds: [11, 22, 33], embedCandidatesTruncated: true, partialCoverage: true })
    let done!: (result: unknown) => void
    const statusPage = vi.fn()
      .mockResolvedValueOnce({ ok: true, result: {
        generation: 'gen-1', cursor: 'next', coverageProgress: { completed: 10, total: 101 },
      } })
      .mockImplementationOnce(() => new Promise(resolve => { done = resolve }))
      .mockResolvedValue({ ok: true, result: status })
    window.shiliao = { vector: { statusPage } } as any
    useWorkbenchStore().enterContext(true, 'gen-1', 'D:/synthetic')
    const library = useLibraryStore()
    library.value = { ...library.value, mode: 'ready', generation: 'gen-1' }
    const vector = useVectorSearchStore()
    vector.resetForLibrary('gen-1')
    vector.setMode('vector')
    const wrapper = mount(VectorSearchWorkspace)
    await flushPromises()
    expect(statusPage.mock.calls[1]?.[3]).toBe('next')
    expect(vector.coverage).toBeNull()
    expect(wrapper.text()).toContain('已检查 10 / 101 篇')
    vector.stopStatus()
    done({ ok: true, result: status })
    await flushPromises()
    expect(vector.coverage).toBeNull()
    await vector.refreshStatus()
    await flushPromises()
    await wrapper.get('input[type="number"]').setValue('2')
    const button = wrapper.findAll('button').find(b => b.text() === '分批补向量化')!
    await button.trigger('click')
    expect(wrapper.emitted('embed')).toEqual([[[11, 22]]])
    wrapper.unmount()
  })

  it('can search a verified scope during counting without exposing incomplete coverage or sending an automatic retry', async () => {
    const ready = readyStatus()
    let finish!: (result: unknown) => void
    const statusPage = vi.fn()
      .mockResolvedValueOnce({ ok: true, result: { generation: ready.generation, cursor: 'next',
        coverageProgress: { completed: 1, total: 3 }, queryBinding: { service: ready.service, spaceId: ready.spaceId } } })
      .mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const search = vi.fn()
      .mockResolvedValueOnce({ ok: true, result: { ...searchResult(), coverage: null } })
      .mockResolvedValueOnce({ ok: false, error: { code: 'timeout', message: 'sidecar 请求超时：vector.search' } })
      .mockResolvedValueOnce({ ok: false, error: { code: 'timeout', message: 'sidecar 请求超时：vector.search' } })
    window.shiliao = { vector: { statusPage, search } } as any
    const workbench = useWorkbenchStore()
    workbench.enterContext(true, ready.generation, 'D:/synthetic')
    const vector = useVectorSearchStore()
    vector.resetForLibrary(ready.generation)
    vector.setMode('vector')
    await flushPromises()
    expect(vector.statusLoading && vector.canSubmit).toBe(true)
    expect(vector.coverage).toBeNull()
    expect(vector.supplementReady).toBe(false)
    expect(search).not.toHaveBeenCalled()
    vector.queryDraft = '本地检索测试'
    expect(await vector.submitSearch()).toBe(true)
    expect(search.mock.calls[0]?.[0]).toMatchObject({ expectedSpaceId: ready.spaceId, expectedServiceRevision: 'rev-1' })
    expect(vector.coverage).toBeNull()
    finish({ ok: true, result: ready })
    await flushPromises()
    expect(vector.supplementReady).toBe(true)
    vector.setLimit(50)
    await flushPromises()
    expect(vector.error?.message).toContain('缓存超时')
    expect(vector.error?.retryable).toBe(false)
    expect(search.mock.calls[1]?.[0].reuseQueryId).toBeTruthy()
    expect(await vector.submitSearch()).toBe(false)
    expect(vector.error?.message).toContain('45 秒')
    expect(vector.error?.retryable).toBe(true)
    expect(vector.lastResult?.rows).toHaveLength(1)
    expect(search).toHaveBeenCalledTimes(3)
  })

  it('copies filters, pages through same-document hits, opens the visible hit and keeps results on failure', async () => {
    const statusMock = vi.fn().mockResolvedValue({ ok: true, result: readyStatus() })
    const searchMock = vi.fn()
      .mockResolvedValueOnce({ ok: true, result: searchResult('上海铁路融资', 20) })
      .mockResolvedValueOnce({ ok: true, result: { ...searchResult('上海铁路融资', 10), reusedCache: true } })
      .mockResolvedValueOnce({ ok: false, error: { code: 'network_error', message: '网络连接失败', retryable: true } })
    const passagesMock = vi.fn().mockResolvedValue({
      ok: true,
      result: {
        generation: 'gen-1',
        queryId: 'q-1',
        docId: 99,
        granularity: 'chunk',
        total: 6,
        offset: 0,
        limit: 5,
        hasMore: true,
        stale: false,
        passages: [searchResult().rows[0].bestPassage, passageResult().rows[1].bestPassage],
      },
    })
    const cancelMock = vi.fn().mockResolvedValue({ requestId: 'x', cancelled: true })

    window.shiliao = {
      vector: {
        status: statusMock,
        search: searchMock,
        passages: passagesMock,
        cancel: cancelMock,
      },
    } as any

    const library = useLibraryStore()
    library.value = {
      mode: 'ready',
      generation: 'gen-1',
      path: 'D:/synth-lib',
      name: '合成库',
      schema_version: 12,
      target_schema: 12,
      pending_migrations: [],
      counts: { documents: 3, files: 3, pages: 30 },
      warnings: [],
      libraryUuid: 'lib-uuid-1',
    }
    const workbench = useWorkbenchStore()
    workbench.enterContext(true, 'gen-1', 'D:/synth-lib')
    workbench.applied.keyword = '普通关键词'
    workbench.applied.docType = '档案'
    workbench.applied.unknownYearOnly = true
    workbench.applied.itemTimeFrom = '1935'
    workbench.applied.itemTimeTo = '1936'
    workbench.draft.itemTimeFrom = '2026'
    workbench.applied.confirmedOnly = true
    workbench.scopeIds = new Set([99, 100])

    const vector = useVectorSearchStore()
    vector.resetForLibrary('gen-1')
    vector.setMode('vector')
    await flushPromises()

    expect(vector.ignoredNormalConditions).toBe(true)
    expect(vector.filters.docType).toBe('档案')
    expect(vector.filters.unknownYearOnly).toBe(true)
    expect(vector.filters).toMatchObject({itemTimeFrom:'1935',itemTimeTo:'1936'})
    expect(vector.filters.confirmedOnly).toBe(true)
    expect(vector.scopeIds).toEqual([99, 100])

    const wrapper = mount(VectorSearchWorkspace)
    expect(wrapper.text()).toContain('仅向该服务发送本次查询文字')
    expect(wrapper.text()).toContain('Qwen Embed（阿里云百炼 · text-embedding-v4 · 16 维）')
    expect(wrapper.find('[data-testid="vector-ignored-normal-hint"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="vector-partial-coverage"]').exists()).toBe(true)

    // Submit query
    vector.queryDraft = '上海铁路融资'
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(searchMock).toHaveBeenCalledTimes(1)
    expect(searchMock.mock.calls[0][0].filters).toMatchObject({itemTimeFrom:'1935',itemTimeTo:'1936'})
    expect(wrapper.text()).toContain('沪宁铁路筹款档')
    expect(wrapper.text()).toContain('页 1（扫描 1）')
    expect(wrapper.text()).toContain('页 2（扫描 2）')

    // Switch limit to 10 -> reuses queryId
    const btn10 = wrapper.findAll('button').find(b => b.text().trim() === '10 部')!
    await btn10.trigger('click')
    await flushPromises()
    expect(searchMock).toHaveBeenCalledTimes(2)
    expect(searchMock.mock.calls[1][0].reuseQueryId).toBe('q-1')

    // Double-click row opens new persistent tab with session-only vectorLocation
    const panels = usePanelStore()
    await wrapper.find('[data-vector-row="99"]').trigger('dblclick')
    expect(panels.allTabs.length).toBe(1)
    expect(panels.allTabs[0].state.docId).toBe(99)
    expect(panels.allTabs[0].state.vectorLocation).toBeTruthy()
    // Ensure persistedTab strips vectorLocation so query/evidence never hit disk!
    expect((persistedTab(panels.allTabs[0]).state as any).vectorLocation).toBeUndefined()

    // Click second span reuses existing open tab instead of spawning duplicate tab
    const page2Btn = wrapper.findAll('button').find(b => b.text().includes('页 2（扫描 2）'))!
    await page2Btn.trigger('click')
    expect(panels.allTabs.length).toBe(1)
    expect((panels.allTabs[0].state.vectorLocation as any).page).toBe(2)

    // First batch includes the best hit again. The next button must skip it.
    const mainRow = wrapper.get('[data-vector-row="99"]')
    expect(mainRow.get('[aria-label="上一片段"]').attributes('disabled')).toBeDefined()
    await mainRow.get('[aria-label="下一片段"]').trigger('click')
    await flushPromises()
    expect(passagesMock).toHaveBeenCalledWith('gen-1', 'q-1', 99, 0, 5)
    expect(mainRow.text()).toContain('第 2 段')
    expect(mainRow.text()).toContain('相关度 0.84')
    expect(mainRow.text()).toContain('铁路局公布公债')
    expect(mainRow.text()).not.toContain('页 2（扫描 2）')
    expect(panels.allTabs).toHaveLength(1)
    await mainRow.trigger('keydown', { key: 'Enter' })
    expect(panels.allTabs).toHaveLength(2)
    expect(panels.allTabs.at(-1)?.state.vectorLocation).toMatchObject({ page: 1, ranges: [{ start: 216 }] })
    await mainRow.trigger('keydown', { key: 'ArrowLeft' })
    expect(mainRow.text()).toContain('页 2（扫描 2）')
    await mainRow.trigger('keydown', { key: 'ArrowRight' })
    expect(mainRow.text()).toContain('铁路局公布公债')
    expect(passagesMock).toHaveBeenCalledTimes(1)
    expect(searchMock).toHaveBeenCalledTimes(2)

    // Subsequent failed search retains input and previous successful results
    vector.queryDraft = '触发失败的新问题'
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(wrapper.find('[data-testid="vector-error-alert"]').text()).toContain('网络连接失败')
    expect(wrapper.text()).toContain('沪宁铁路筹款档')
    expect(vector.queryDraft).toBe('触发失败的新问题')
  })

  it('disables submit until vector status loads (GUI-VECTOR-001), ignores nested Enter (GUI-VECTOR-004), shows original scope & partial pages (GUI-VECTOR-005 / CORE-VECTOR-004), and stops on session_stale (CORE-VECTOR-003)', async () => {
    let resolveStatus!: (value: any) => void
    const statusPromise = new Promise(resolve => { resolveStatus = resolve })
    const statusMock = vi.fn().mockReturnValueOnce(statusPromise).mockResolvedValue({
      ok: true,
      result: {
        ...readyStatus(),
        coverage: { ...readyStatus().coverage, partialPages: 2 },
      },
    })
    const searchMock = vi.fn()
      .mockResolvedValueOnce({ ok: true, result: searchResult('上海铁路融资', 20) })
      .mockResolvedValueOnce({ ok: false, error: { code: 'network_error', message: '请求失败', retryable: true } })
    const passagesMock = vi.fn().mockResolvedValueOnce({
      ok: false,
      error: { code: 'session_stale', message: '资料库正文或元数据已更新', retryable: false },
    })

    window.shiliao = {
      vector: {
        status: statusMock,
        search: searchMock,
        passages: passagesMock,
        cancel: vi.fn(),
      },
    } as any

    const library = useLibraryStore()
    library.value = {
      mode: 'ready',
      generation: 'gen-1',
      path: 'D:/synth-lib',
      name: '合成库',
      schema_version: 12,
      target_schema: 12,
      pending_migrations: [],
      counts: { documents: 3, files: 3, pages: 30 },
      warnings: [],
      libraryUuid: 'lib-uuid-1',
    }
    const workbench = useWorkbenchStore()
    workbench.enterContext(true, 'gen-1', 'D:/synth-lib')
    workbench.applied.pubFrom = '1935'
    workbench.applied.pubTo = '1935'

    const vector = useVectorSearchStore()
    vector.resetForLibrary('gen-1')
    vector.setMode('vector')

    const wrapper = mount(VectorSearchWorkspace)
    // GUI-VECTOR-001: While status is still loading, submit is disabled and 0 searches are sent
    expect(wrapper.text()).toContain('正在读取当前向量服务…')
    const submitBtn = wrapper.find('button[type="submit"]')
    expect((submitBtn.element as HTMLButtonElement).disabled).toBe(true)
    vector.queryDraft = '过早提交'
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(searchMock).not.toHaveBeenCalled()

    // Resolve status with partialPages=2 -> submit becomes enabled, shows serviceName & partialPages
    resolveStatus({
      ok: true,
      result: {
        ...readyStatus(),
        service: { ...readyStatus().service!, serviceName: '独立自建服务 B' },
        coverage: { ...readyStatus().coverage, partialPages: 2 },
      },
    })
    await flushPromises()
    expect((submitBtn.element as HTMLButtonElement).disabled).toBe(false)
    expect(wrapper.text()).toContain('独立自建服务 B（阿里云百炼 · text-embedding-v4 · 16 维）')
    expect(wrapper.text()).toContain('另有 2 页部分覆盖')

    // Submit succeeds under pubFrom=1935..1935
    vector.queryDraft = '上海铁路融资'
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(searchMock).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('原范围：出版年：1935–1935')
    expect(wrapper.find('[data-testid="vector-scope-changed-badge"]').exists()).toBe(false)

    // GUI-VECTOR-004: Pressing Enter on nested expand button must NOT open a reader tab
    const panels = usePanelStore()
    const expandBtn = wrapper.get('[data-vector-row="99"] [aria-label="下一片段"]')
    await expandBtn.trigger('keydown', { key: 'Enter' })
    expect(panels.allTabs.length).toBe(0)

    // CORE-VECTOR-003: Expanding passages when backend returns session_stale triggers staleNotice and stops pagination
    await expandBtn.trigger('click')
    await flushPromises()
    expect(vector.staleNotice).toBe(true)
    expect(wrapper.text()).toContain('资料库已更新，建议重新检索')

    // GUI-VECTOR-005: Change filters and fail next search -> previous results explicitly mark original scope
    vector.filters.pubFrom = '1945'
    vector.filters.pubTo = '1945'
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(wrapper.find('[data-testid="vector-scope-changed-badge"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('原范围：出版年：1935–1935')
  })

  it('separates pending OCR, current editions and file-based supplement targets, and retries TLS only on request', async () => {
    const status = readyStatus()
    Object.assign(status.coverage, {
      totalDocs: 6, coveredDocs: 5, uncoveredDocs: 0, eligiblePages: 286, coveredPages: 286,
      pendingOcrPages: 3, partialCoverage: false, embedCandidateIds: [],
    })
    const search = vi.fn()
      .mockResolvedValueOnce({ ok: false, error: { code: 'network_error', message: 'TLS 连接意外中断', retryable: true } })
      .mockResolvedValueOnce({ ok: true, result: searchResult() })
    window.shiliao = { vector: { status: vi.fn().mockResolvedValue({ ok: true, result: status }), search } } as any
    const library = useLibraryStore()
    library.value = { ...library.value, generation: status.generation, mode: 'ready' }
    const workbench = useWorkbenchStore()
    workbench.enterContext(true, status.generation, 'D:/synthetic-library')
    workbench.applied.textSource = 'manual'
    workbench.applied.customConditions = [{ fieldId: 'field-1', op: 'eq', value: '条件' }]
    const vector = useVectorSearchStore()
    vector.resetForLibrary(status.generation)
    vector.setMode('vector')
    await flushPromises()
    const wrapper = mount(VectorSearchWorkspace)
    expect(wrapper.get('[data-testid="vector-ignored-normal-hint"]').text()).toContain('只查已采用版')
    const notice = wrapper.get('[data-testid="vector-partial-coverage"]')
    expect(notice.text()).toContain('5 部有符合条件的正文')
    expect(notice.text()).toContain('286 / 286 正文页')
    expect(notice.text()).toContain('3 页尚未完成 OCR')
    expect(notice.text()).not.toContain('部分')
    expect(notice.find('button').exists()).toBe(false)
    vector.queryDraft = '合成查询'
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(search).toHaveBeenCalledTimes(1)
    expect(search.mock.calls[0][0].filters).not.toHaveProperty('customConditions')
    expect(search.mock.calls[0][0].filters).not.toHaveProperty('textSource')
    const alert = wrapper.get('[data-testid="vector-error-alert"]')
    expect(alert.text()).not.toContain('模型服务设置')
    expect(alert.get('button').text()).toBe('重试')
    await alert.get('button').trigger('click')
    await flushPromises()
    expect(search).toHaveBeenCalledTimes(2)
    expect(search.mock.calls[1][0].query).toBe('合成查询')

    Object.assign(status.coverage, {
      coveredDocs: 3, uncoveredDocs: 2, coveredPages: 284, editionOnlyDocs: 1,
      partialCoverage: true, embedCandidateIds: [42],
    })
    await vector.refreshStatus()
    await flushPromises()
    const mixed = wrapper.get('[data-testid="vector-partial-coverage"]')
    expect(mixed.text()).toContain('向量化采用版')
    expect(mixed.text()).toContain('3 页尚未完成 OCR')
    await mixed.get('button').trigger('click')
    expect(wrapper.emitted('embed')).toEqual([[[42]]])
    wrapper.unmount()
  })

  it('keeps supplement targets bound to the current filters when resizing an older result', async () => {
    const original = readyStatus()
    const newer = { ...original, coverage: { ...original.coverage, embedCandidateIds: [77] } }
    const status = vi.fn().mockResolvedValueOnce({ ok: true, result: original })
      .mockResolvedValueOnce({ ok: true, result: newer })
      .mockResolvedValueOnce({ ok: false, error: { code: 'busy', message: '服务忙', retryable: true } })
    const search = vi.fn().mockResolvedValueOnce({ ok: true, result: searchResult() })
      .mockResolvedValueOnce({ ok: true, result: { ...searchResult('上海铁路融资', 10), reusedCache: true } })
    window.shiliao = { vector: { status, search } } as any
    useWorkbenchStore().enterContext(true, 'gen-1', 'D:/synthetic-library')
    const vector = useVectorSearchStore()
    vector.resetForLibrary('gen-1')
    vector.setMode('vector')
    await flushPromises()
    vector.queryDraft = '上海铁路融资'
    await vector.submitSearch()
    vector.updateFilters({ tag: '教育' })
    await flushPromises()
    expect(vector.coverage?.embedCandidateIds).toEqual([77])
    vector.setLimit(10)
    await flushPromises()
    expect(vector.coverage?.embedCandidateIds).toEqual([77])
    await vector.refreshStatus()
    expect(vector.canSubmit).toBe(false)
    expect(vector.coverage).toBeNull()
    expect(vector.lastResult?.rows).toHaveLength(1)
  })

  it('honours a collapse while the first local passage batch is loading', async () => {
    let finish!: (response: unknown) => void
    const passages = vi.fn(() => new Promise(resolve => { finish = resolve }))
    window.shiliao = { vector: { passages } } as any
    useWorkbenchStore().enterContext(true, 'gen-1', 'D:/synthetic-library')
    const vector = useVectorSearchStore()
    vector.resetForLibrary('gen-1')
    const result = searchResult()
    vector.lastResult = result
    vector.toggleExpand(99)
    vector.toggleExpand(99)
    finish({ ok: true, result: {
      queryId: result.queryId, docId: 99, passages: [result.rows[0].bestPassage],
      total: 1, hasMore: false, stale: false,
    } })
    await flushPromises()
    expect(vector.expandedRows[99].open).toBe(false)
    vector.toggleExpand(99)
    expect(vector.expandedRows[99].open).toBe(true)
    expect(vector.expandedRows[99].passages).toHaveLength(1)
    expect(passages).toHaveBeenCalledTimes(1)
  })

  it('ranks two same-page hits separately, opens their own spans and expands only the requested group', async () => {
    const result = passageResult()
    const search = vi.fn()
      .mockResolvedValueOnce({ ok: true, result })
      .mockResolvedValueOnce({ ok: true, result: { ...passageResult(50), reusedCache: true } })
      .mockResolvedValueOnce({ ok: false, error: { code: 'network_error', message: '暂不可用', retryable: true } })
      .mockResolvedValueOnce({ ok: true, result: searchResult() })
    const passages = vi.fn().mockResolvedValue({ ok: true, result: overlapBatch(result) })
    window.shiliao = { vector: { status: vi.fn().mockResolvedValue({ ok: true, result: readyStatus() }), search, passages } } as any
    useWorkbenchStore().enterContext(true, 'gen-1', 'D:/synthetic')
    const library = useLibraryStore()
    library.value = { ...library.value, mode: 'ready', generation: 'gen-1' }
    const vector = useVectorSearchStore()
    vector.resetForLibrary('gen-1')
    vector.setMode('vector')
    await flushPromises()
    const wrapper = mount(VectorSearchWorkspace, { attachTo: document.body })
    const button = (label: string) => wrapper.findAll('button').find(b => b.text() === label)!
    expect(button('按文献').attributes('aria-pressed')).toBe('true')
    await button('按片段').trigger('click')
    expect(search).not.toHaveBeenCalled()
    vector.queryDraft = result.query
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(search.mock.calls[0][0].rankBy).toBe('passage')
    expect(wrapper.text()).toContain('涉及 1 部文献')
    const first = wrapper.get('[data-vector-row="hit-0"]')
    const second = wrapper.get('[data-vector-row="hit-1"]')
    expect(first.text()).toContain('另有 1 个重叠片段')
    expect(second.find('[data-vector-overlap]').exists()).toBe(false)
    expect(second.get('[data-vector-preview-toggle]').attributes('aria-expanded')).toBe('false')
    await second.trigger('keydown', { key: ' ' })
    expect(passages).not.toHaveBeenCalled()
    await first.trigger('keydown', { key: ' ' })
    await flushPromises()
    expect(passages).toHaveBeenCalledWith('gen-1', result.queryId, 'group-0', 0, 5)
    const folded = wrapper.get('[data-vector-expanded="group-0"]')
    expect(folded.text()).toContain('本埠消息')
    expect(folded.text()).not.toContain('公债')
    await first.trigger('keydown', { key: 'ArrowDown' })
    expect(document.activeElement).toBe(second.element)
    expect(vector.activeRowKey).toBe('hit-1')
    await second.trigger('keydown', { key: 'Enter' })
    const panels = usePanelStore()
    const location = () => panels.allTabs[0].state.vectorLocation
    expect(location()).toMatchObject({ docId: 99, page: 1, ranges: [{ start: 216 }] })
    await folded.get('button').trigger('click')
    expect(location()).toMatchObject({ docId: 99, page: 1, ranges: [{ start: 7 }] })
    await first.findAll('button').find(b => b.text().includes('第 2 版'))!.trigger('click')
    expect(location()).toMatchObject({ ranges: [{ start: 12 }] })
    expect(panels.allTabs).toHaveLength(1)

    await button('按文献').trigger('click')
    expect(wrapper.text()).toContain('仍按片段排名')
    expect(search).toHaveBeenCalledTimes(1)
    vector.queryDraft = '新的查询'
    await button('50 段').trigger('click')
    await flushPromises()
    expect(search.mock.calls[1][0]).toMatchObject({ reuseQueryId: result.queryId, rankBy: 'passage', limit: 50, query: result.query })
    expect(vector.queryDraft).toBe('新的查询')
    expect(wrapper.get('[data-vector-expanded="group-0"]').text()).toContain('本埠消息')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(search.mock.calls[2][0]).toMatchObject({ query: '新的查询', rankBy: 'document' })
    expect(wrapper.findAll('[data-vector-row]')).toHaveLength(2)
    expect(wrapper.text()).toContain('仍按片段排名')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[data-vector-row="99"]').text()).toContain('沪宁铁路筹款档')
    expect(wrapper.find('[data-vector-expanded]').exists()).toBe(false)
    expect(vector.expandedRows).toEqual({})
    expect(vector.activeRowKey).toBe(99)
    wrapper.unmount()
  })

  it('rejects a mismatched group batch and never loads a stale group again', async () => {
    const result = passageResult()
    const passages = vi.fn().mockResolvedValue({ ok: true, result: { ...overlapBatch(result), groupId: 'group-1' } })
    window.shiliao = { vector: { passages } } as any
    useWorkbenchStore().enterContext(true, 'gen-1', 'D:/synthetic')
    const vector = useVectorSearchStore()
    vector.resetForLibrary('gen-1')
    vector.lastResult = result
    await vector.loadPassages('group-0')
    expect(vector.isStale).toBe(true)
    expect(vector.expandedRows['group-0'].passages).toEqual([])
    await vector.loadPassages('group-0')
    expect(passages).toHaveBeenCalledTimes(1)
  })

  it('separates hybrid retrieval, one-shot reranking, fallback, cache reads and local rescans', async () => {
    const result = {
      ...passageResult(), requestedMode: 'fast', searchMode: 'exact', retrieval: 'hybrid', rerankStatus: 'fallback',
      rerankReason: '重排连接中断。', fallbackReason: '快速索引过期，已改用精确检索。',
    }
    Object.assign(result.rows[1], { retrieval: 'fulltext', scoreKind: 'rrf', score: 0.012345 })
    result.rows[1].bestPassage.chunkId = null
    const search = vi.fn()
      .mockResolvedValueOnce({ ok: true, result })
      .mockResolvedValueOnce({ ok: true, result: { ...result, limit: 50 } })
      .mockResolvedValueOnce({ ok: true, result: {
        ...result, queryId: 'new-session', searchMode: 'fast', rerankStatus: 'off', fallbackReason: null, limit: 50,
      } })
      .mockResolvedValueOnce({ ok: false, error: { code: 'session_expired', message: '会话已过期', retryable: true } })
    window.shiliao = { vector: { status: vi.fn().mockResolvedValue({ ok: true, result: readyStatus() }), search } } as any
    useWorkbenchStore().enterContext(true, 'gen-1', 'D:/synthetic')
    const library = useLibraryStore()
    library.value = { ...library.value, mode: 'ready', generation: 'gen-1' }
    useModelStore().services = [{
      id: 'rerank', revision: 'rev-2', name: '合成重排', type: 'rerank', enabled: true, file_revision: 'r',
      schema_version: 3, protocol: 'cohere-rerank', provider: 'Cohere', model: 'test', capabilities: {}, base_url: 'https://example.invalid',
    }]
    const vector = useVectorSearchStore()
    vector.resetForLibrary('gen-1')
    vector.setMode('vector')
    const wrapper = mount(VectorSearchWorkspace)
    await flushPromises()
    vector.queryDraft = result.query
    vector.rankBy = 'passage'
    vector.searchMode = 'fast'
    vector.retrieval = 'hybrid'
    vector.rerankServiceId = 'rerank'
    vector.rerankLimit = 50
    vector.allowRerank = true
    vector.lexicalQuery = '商会 公债'
    expect(vector.canSubmit).toBe(false)
    expect(await vector.submitSearch()).toBe(false)
    expect(search).not.toHaveBeenCalled()
    await wrapper.get('[aria-label="授权本次重排"]').trigger('click')
    expect(await vector.submitSearch()).toBe(true)
    expect(search.mock.calls[0][0]).toMatchObject({
      rankBy: 'passage', searchMode: 'fast', retrieval: 'hybrid', lexicalQuery: '商会 公债',
      allowRerank: true, rerankServiceId: 'rerank', rerankRevision: 'rev-2', rerankLimit: 50,
    })
    expect(vector.allowRerank).toBe(false)
    expect(wrapper.text()).toContain(result.fallbackReason)
    expect(wrapper.text()).toContain(result.rerankReason)
    expect(wrapper.get('[data-vector-row="hit-1"]').text()).toContain('融合分')
    expect(wrapper.get('[data-vector-row="hit-1"]').text()).toContain('全文')
    vector.queryDraft = '不同的查询'
    vector.lexicalQuery = '其他关键词'
    vector.filters.tag = '交通'
    vector.setLimit(50)
    await flushPromises()
    expect(search.mock.calls[1][0]).not.toHaveProperty('rerankServiceId')
    expect(search.mock.calls[1][0]).not.toHaveProperty('allowRerank')
    expect(await vector.submitSearch({ rescan: 'fast' })).toBe(true)
    expect(search.mock.calls[2][0]).toEqual({
      rescanQueryId: result.queryId, generation: 'gen-1', requestId: expect.any(String), searchMode: 'fast', limit: 50,
    })
    expect(vector.lastResultScopeSummary).toBe('全部文献')
    expect(vector.filtersDifferFromLastResult).toBe(true)
    expect(vector.queryDraft).toBe('不同的查询')
    expect(await vector.submitSearch({ rescan: 'exact' })).toBe(false)
    expect(vector.error?.retryable).toBe(false)
    expect(vector.isStale).toBe(true)
    expect(vector.lastResult?.queryId).toBe('new-session')
    wrapper.unmount()
  })

  it('allows a local lexical fallback only for hybrid queries in an existing vector space', async () => {
    const current = { ...readyStatus(), state: 'no_vectors_in_scope' }
    const search = vi.fn().mockResolvedValue({ ok: true, result: { ...passageResult(), retrieval: 'fulltext' } })
    window.shiliao = { vector: { status: vi.fn().mockResolvedValue({ ok: true, result: current }), search } } as any
    useWorkbenchStore().enterContext(true, 'gen-1', 'D:/synthetic')
    const vector = useVectorSearchStore()
    vector.resetForLibrary('gen-1')
    vector.setMode('vector')
    await flushPromises()
    vector.queryDraft = '铁路筹款'
    vector.rankBy = 'passage'
    expect(vector.canSubmit).toBe(false)
    vector.retrieval = 'hybrid'
    vector.rerankServiceId = 'inactive'
    expect(vector.fulltextOnly).toBe(true)
    expect(vector.canSubmit).toBe(true)
    expect(await vector.submitSearch()).toBe(true)
    expect(search.mock.calls[0][0]).not.toHaveProperty('allowRerank')
    expect(await vector.submitSearch({ rescan: 'fast' })).toBe(false)
    vector.status!.service = null
    expect(vector.canSubmit).toBe(false)
    expect(search).toHaveBeenCalledTimes(1)
  })

  it('counts legacy page hits as pages even when the draft has switched back to documents', () => {
    const vector = useVectorSearchStore()
    const result = passageResult()
    result.indexKind = 'legacy_page'
    result.rows = result.rows.slice(0, 1)
    const row = result.rows[0]
    row.passageCount = 1
    row.granularity = row.bestPassage.granularity = 'page'
    row.bestPassage.chunkId = null
    vector.lastResult = result
    const wrapper = mount(VectorSearchWorkspace)
    expect(wrapper.text()).toContain('相似页面')
    expect(wrapper.text()).toContain('上限 20 页')
    expect(wrapper.get('[data-vector-row]').text()).toContain('页级相似')
    expect(wrapper.find('[data-vector-row] [data-vector-overlap]').exists()).toBe(false)
    expect(wrapper.get('[data-vector-preview-toggle]').attributes('aria-expanded')).toBe('false')
    wrapper.unmount()
  })

  it('shows timeExcludedPages without misleading supplement button and displays similarity scores', async () => {
    const st = readyStatus()
    st.state = 'no_vectors_in_scope'
    st.reason = '当前页面年代范围内的已向量化正文均落在跨页片段中，且同片其他页不满足年代条件；未纳入本次检索，无需重复补向量化。'
    st.coverage = {
      ...st.coverage,
      coveredPages: 0,
      partialPages: 0,
      timeExcludedPages: 2,
      timeExcludedDocs: 1,
      embedCandidateIds: [],
      embedCandidatesTruncated: false,
    }
    const status = vi.fn().mockResolvedValue({ ok: true, result: st })
    window.shiliao = { vector: { status, search: vi.fn(), passages: vi.fn(), cancel: vi.fn() } } as any
    const library = useLibraryStore()
    library.value = {
      mode: 'ready', generation: 'gen-1', path: 'D:/synthetic', name: '合成库',
      schema_version: 16, target_schema: 16, pending_migrations: [],
      counts: { documents: 1, files: 1, pages: 2 }, warnings: [], libraryUuid: 'lib-1',
    }
    useWorkbenchStore().enterContext(true, 'gen-1', 'D:/synthetic')
    const vector = useVectorSearchStore()
    vector.resetForLibrary('gen-1')
    vector.setMode('vector')
    await flushPromises()
    vector.lastResult = searchResult('上海铁路融资', 20)
    const wrapper = mount(VectorSearchWorkspace)
    expect(wrapper.find('[data-testid="vector-partial-coverage"]').text()).toContain('另有 2 页已向量化')
    expect(wrapper.find('[data-testid="vector-status-notice"]').text()).toContain('无需重复补向量化')
    expect(wrapper.find('[data-testid="vector-status-notice"]').findAll('button').filter(b => b.text().includes('补向量化'))).toHaveLength(0)
    expect(wrapper.text()).toContain('相关度 ')
    wrapper.unmount()
  })

  it('keeps last valid status during incomplete typed filters and rejects invalid submit locally', async () => {
    vi.useFakeTimers()
    try {
      const status = vi.fn().mockResolvedValue({ ok: true, result: readyStatus() })
      const search = vi.fn()
      window.shiliao = { vector: { status, search, passages: vi.fn(), cancel: vi.fn() } } as any
      const library = useLibraryStore()
      library.value = {
        mode: 'ready', generation: 'gen-1', path: 'D:/synthetic', name: '合成库',
        schema_version: 16, target_schema: 16, pending_migrations: [],
        counts: { documents: 1, files: 1, pages: 2 }, warnings: [], libraryUuid: 'lib-1',
      }
      useWorkbenchStore().enterContext(true, 'gen-1', 'D:/synthetic')
      const vector = useVectorSearchStore()
      vector.resetForLibrary('gen-1')
      vector.setMode('vector')
      await flushPromises()
      expect(status).toHaveBeenCalledTimes(1)

      // Mid-typing incomplete ISBN keeps status alive and skips network RPC
      vector.updateFilters({ isbn: '978' }, { debounce: true })
      vi.advanceTimersByTime(500)
      await flushPromises()
      expect(status).toHaveBeenCalledTimes(1)
      expect(vector.status?.state).toBe('ready')
      expect(vector.filterDraftHint).toContain('ISBN')

      // Submitting with invalid draft fails locally without calling vector.search
      vector.queryDraft = '金融'
      expect(await vector.submitSearch()).toBe(false)
      expect(search).not.toHaveBeenCalled()
      expect(vector.error?.code).toBe('invalid_filter')

      // Completing valid ISBN-10 debounces cleanly and refreshes once
      vector.updateFilters({ isbn: '710100001X' }, { debounce: true })
      expect(vector.filterDraftHint).toBe('')
      expect(status).toHaveBeenCalledTimes(1)
      vi.advanceTimersByTime(260)
      await flushPromises()
      expect(status).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
  })
})
