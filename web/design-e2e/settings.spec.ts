import { expect, test, type Locator, type Page, type TestInfo } from '@playwright/test'
import { defaultIngestion } from '../src/domain/ingestion'

async function capture(page: Page, info: TestInfo, name: string) {
  await page.evaluate(() => document.fonts.ready.then(() => undefined))
  await info.attach(name, {
    body: await page.screenshot({ path: info.outputPath(name + '.png'), animations: 'disabled' }),
    contentType: 'image/png',
  })
}

async function checkOverflow(target: Locator) {
  expect(await target.evaluate(node => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(1)
}

async function checkDialog(page: Page, dialog: Locator, primary: string) {
  await expect(dialog).toBeVisible()
  const box = (await dialog.boundingBox())!
  const viewport = page.viewportSize()!
  expect(box.width).toBeLessThanOrEqual(673)
  expect(box.x).toBeGreaterThanOrEqual(15)
  expect(box.y).toBeGreaterThanOrEqual(15)
  expect(box.y + box.height).toBeLessThanOrEqual(viewport.height - 15)
  await expect(dialog.getByRole('button', { name: primary, exact: true })).toBeInViewport({ ratio: 1 })
  await checkOverflow(dialog)
}

test.beforeEach(async ({ page }) => {
  const config = defaultIngestion()
  config.parser.model_id = 'parser'
  Object.assign(config.embedding, { enabled: true, model_id: 'vector', dimension: 1024 })
  await page.addInitScript(({ config }) => {
    const generation = 'settings-preview'
    const idle = { task_id: null, state: 'idle', sequence: 0, total: 0, completed: 0, message: '', session_id: 'preview' }
    const shared = {
      schema_version: 3, key_set: true, enabled: true, revision: 'rev', file_revision: 'file',
      base_url: 'https://service.example.invalid/v1', capabilities: {},
    }
    const services = [
      { ...shared, id: 'parser', type: 'ocr', model: 'PaddleOCR-VL-1.6', provider: 'paddleocr', protocol: 'paddleocr-api',
        capabilities: { supports_language: true, languages: ['ch', 'en'], supports_ocr_mode: true, supported_ocr_modes: ['auto', 'force'] } },
      { ...shared, id: 'second', type: 'ocr', model: 'pipeline', provider: 'mineru', protocol: 'mineru-api' },
      { ...shared, id: 'vector', type: 'embedding', model: 'text-embedding-v4', provider: 'qwen', protocol: 'dashscope',
        workspace_id: 'demo-archive', region: 'cn-beijing', base_url: 'https://demo-archive.example.invalid/api/v1',
        capabilities: { supported_dimensions: [1024, 512], default_dimension: 1024, max_input_tokens: 8192 },
        test: { success: true, tested_revision: 'rev', actual_dim: 1024 } },
      { ...shared, id: 'language', type: 'llm', model: 'research-chat', provider: 'custom', protocol: 'openai-compatible', enabled: false },
      { ...shared, id: 'paused', type: 'ocr', model: 'local-ocr', provider: '本地', protocol: 'local', enabled: false, paused: true, read_only: true },
    ].map(service => ({ ...service, name: service.model }))
    const job = {
      job_id: 27, lineage_id: 27, kind: 'ingest', title: '沪宁铁路沿线调查资料（1935 年）', status: 'partial',
      interrupted: false, retryable: true, file_count: 2, created_at: '1935',
      summary: '2 个原件，处理范围为第 1–48 页。', service_summary: ['文档解析 · PaddleOCR-VL-1.6', '向量模型 · text-embedding-v4'],
      missing_pages: 4, unknown_pages: 2, transport_error_pages: 2, unknown_requests: 1, content_error_pages: 2,
      issues: [{ stage: 'ocr', message: '正文未通过质量检查', pages: 2 }, { stage: 'upload', message: '上传后连接中断', pages: 2 }],
    }
    const row = { ...idle, job_id: 27, logical_task_id: 'job-27', task_id: 'job-27', kind: 'ingest', state: 'partial',
      title: job.title, library_generation: generation, completed: 44, total: 48, requires_recovery: true,
      retryable: true, missing_pages: 4, error: '上传后连接中断' }
    const counters = { retried: [] as unknown[], dismissed: 0, tested: 0, archived: 0, direct: [] as string[], mineru: [] as string[] }
    ;(window as any).__settingsAudit = counters
    ;(window as any).shiliao = {
      host: {
        bootstrap: async () => ({ mode: 'electron', connected: true, renderer: 'fixture', protocol: 1 }),
        reportReady: async () => ({ accepted: true }), onChanged: () => () => {},
      },
      tasks: {
        snapshot: async () => idle, onChanged: () => () => {},
        documents: async () => ({ generation, offset: 0, total: 1, counts: { all: 1, attention: 1 }, rows: [row] }),
        concurrency: async () => ({ mode: 'auto', limit: 3, automatic_limit: 3, configured_limit: null }),
      },
      workspace: { load: async () => ({ values: null, warning: '' }), save: async () => ({ saved: true }) },
      nativeViews: { reportBounds: async () => ({ accepted: 0 }) },
      libraries: {
        snapshot: async () => ({ mode: 'ready', generation, name: '合成演示库', path: 'D:/synthetic', counts: { documents: 0 }, warnings: [], schema_version: 12, target_schema: 12 }),
        recent: async () => [],
      },
      catalogue: { query: async () => ({ generation, rows: [], total: 0, ids: [], totalHits: 0, hits: {}, publication: [], types: [], tags: [] }) },
      modelServices: {
        list: async () => ({ services, errors: [] }),
        presets: async () => [
          ...services, { ...services[2], model: 'text-embedding-v3' },
          ...['qwen3.5-ocr', 'qwen-vl-ocr'].map(model => ({
            type: 'ocr', protocol: 'dashscope-ocr', provider: 'qwen-ocr', model, region: 'cn-beijing',
          })),
          ...['Qwen/Qwen3-Embedding-0.6B', 'Qwen/Qwen3-Embedding-4B', 'Qwen/Qwen3-Embedding-8B',
            'BAAI/bge-m3', 'Pro/BAAI/bge-m3'].map(model => ({
            type: 'embedding', protocol: 'openai-compatible', provider: '硅基流动', model,
            base_url: 'https://api.example.invalid/v1',
          })),
          { type: 'embedding', protocol: 'cohere-embed', provider: 'Cohere', model: 'embed-v5.0-pro', base_url: 'https://cohere.invalid/v2' },
          { type: 'ocr', protocol: 'deepseek-ocr', provider: 'DeepSeek 官方', model: 'text_recognition', base_url: 'https://ocr.invalid/v1' },
          { type: 'ocr', protocol: 'textin-ocr', provider: 'TextIn', model: 'xParse', base_url: 'https://textin.invalid/v1' },
          { type: 'rerank', protocol: 'siliconflow-rerank', provider: '硅基流动', model: 'Qwen/Qwen3-Reranker-4B', base_url: 'https://api.example.invalid/v1' },
          { type: 'multimodal_embedding', protocol: 'cohere-multimodal', provider: 'Cohere', model: 'embed-v5.0-fast', base_url: 'https://cohere.invalid/v2' },
        ],
        test: async () => { counters.tested++; return idle },
        checkBailianDirect: async (baseUrl: string) => {
          counters.direct.push(baseUrl)
          return { ok: true, message: '合成 TLS 握手通过，未调用模型。' }
        },
        checkMineruDirect: async (baseUrl: string) => {
          counters.mineru.push(baseUrl)
          return { ok: false, message: '接口连接通过，上传主机连接中断。请检查网络后重试。' }
        },
        archive: async () => { counters.archived++ },
      },
      imports: {
        defaults: async () => ({ generation, config }), ocrStatus: async () => ({ cpu_available: false }),
        review: async () => { throw new Error('不应预检空清单') },
        submit: async () => { throw new Error('不应提交文献') },
        pending: async () => ({ generation, total: 1, offset: 0, rows: [job] }),
        history: async () => ({ generation, total: 1, rows: [{
          ...job, id: 27, resumable: true, engine: 'PaddleOCR-VL-1.6', created_at: '2026-12-14 10:30',
          done_items: 1, skipped_items: 0, failed_items: 1,
        }] }),
        dismiss: async () => { counters.dismissed++ },
        retry: async (gen: string, id: number, options: unknown) => {
          counters.retried.push({ gen, id, options })
          return { ...row, state: 'pending', task_id: 'accepted' }
        },
      },
    }
  }, { config })
  await page.goto('/')
  await expect(page.getByRole('button', { name: '选择资料库' })).toContainText('合成演示库')
})

test('模型服务 · 表格、连接编辑、键盘候选及删除取消', async ({ page }, info) => {
  await page.getByRole('button', { name: '设置', exact: true }).click()
  await expect(page.getByRole('heading', { name: '设置', level: 1, exact: true })).toBeVisible()
  const list = page.getByRole('region', { name: '模型服务管理' })
  await expect(list.getByRole('combobox', { name: '按类型筛选模型' })).toBeVisible()
  await expect(list.getByLabel('搜索模型服务', { exact: true })).toBeVisible()
  const trigger = list.getByRole('button', { name: '编辑 text-embedding-v4' })
  await expect(trigger).toBeEnabled()
  await checkOverflow(page.getByRole('main'))
  await checkOverflow(list)
  await capture(page, info, '01-services')
  await list.getByLabel('搜索模型服务', { exact: true }).fill('no-hit-query')
  await expect(list.getByText('没有匹配的模型服务')).toBeVisible()
  await list.getByRole('button', { name: '清空筛选', exact: true }).click()
  await trigger.click()
  const dialog = page.getByRole('dialog', { name: '编辑模型' })
  const model = dialog.getByRole('combobox', { name: '模型名称' })
  await expect(dialog.getByRole('combobox', { name: '模型平台' })).toBeFocused()
  await expect(dialog.getByLabel('服务API Key', { exact: true })).toHaveValue('')
  await expect(dialog.getByRole('img', { name: 'API Key 状态：测试通过' })).toBeVisible()
  const keyBox = (await dialog.getByLabel('服务API Key', { exact: true }).boundingBox())!
  const light = (await dialog.locator('.api-key-status').boundingBox())!
  expect(light.x).toBeGreaterThanOrEqual(keyBox.x + keyBox.width + 7)
  await expect(model).toHaveCSS('height', '40px')
  const types = (await dialog.getByRole('combobox', { name: '模型类型' }).boundingBox())!
  const protocol = (await dialog.getByRole('combobox', { name: '模型平台' }).boundingBox())!
  expect(Math.abs(types.y - protocol.y)).toBeLessThanOrEqual(1)
  await checkDialog(page, dialog, '保存修改')
  await capture(page, info, '02-editor')
  await dialog.getByRole('button', { name: '保存修改', exact: true }).focus()
  await page.keyboard.press('Tab')
  await expect(dialog.getByRole('button', { name: '关闭模型配置' })).toBeFocused()
  await page.keyboard.press('Shift+Tab')
  await expect(dialog.getByRole('button', { name: '保存修改', exact: true })).toBeFocused()
  await model.press('ArrowDown')
  await expect(dialog.getByRole('option', { name: 'text-embedding-v3' })).toBeVisible()
  await model.press('Escape')
  await expect(dialog.getByRole('listbox')).toHaveCount(0)
  await expect(dialog).toBeVisible()
  await model.fill('hand-written-model')
  await expect(dialog.locator('.api-key-status')).toHaveAttribute('data-state', 'dirty')
  await dialog.getByRole('button', { name: '取消', exact: true }).click()
  await page.getByRole('alertdialog', { name: '放弃未保存的修改？' }).getByRole('button', { name: '放弃修改', exact: true }).click()
  await expect(trigger).toBeFocused()
  await list.getByRole('button', { name: '删除 text-embedding-v4' }).click()
  await page.getByRole('alertdialog').getByRole('button', { name: '取消' }).click()
  await expect(trigger).toBeVisible()
  await list.getByRole('button', { name: '新增模型', exact: true }).click()
  const create = page.getByRole('dialog', { name: '新增模型' })
  await create.getByRole('combobox', { name: '模型类型' }).click()
  await page.getByRole('option', { name: '向量模型' }).click()
  await create.getByRole('combobox', { name: '模型平台' }).click()
  await page.getByRole('option', { name: '百炼原生' }).click()
  await create.getByRole('button', { name: '保存修改' }).click()
  await expect(create.locator('#service-url-error')).toContainText('Workspace')
  await expect(create.getByRole('alert')).toHaveCount(1)
  await expect(create.getByLabel('服务Base URL', { exact: true })).toBeFocused()
  await expect(create.getByRole('button', { name: '取消' })).toBeInViewport()
  await create.getByRole('button', { name: '取消' }).click()
  await page.getByRole('alertdialog', { name: '放弃未保存的修改？' }).getByRole('button', { name: '放弃修改', exact: true }).click()
  await page.getByRole('tab', { name: '阅读与界面', exact: true }).click()
  const preview = page.getByText('历史现在、过去、将来都是一样的，就是我们称之为活历史的是合乎理想的当代史。', { exact: true })
  await expect(preview).toBeVisible()
  await expect(preview).toHaveCSS('font-size', '18px')
  await page.getByRole('slider', { name: '检索结果字号' }).press('ArrowRight')
  await page.getByRole('slider', { name: '检索结果行距' }).press('ArrowRight')
  const result = page.getByText('各埠商情与航运月报', { exact: true })
  await expect(result).toHaveCSS('font-size', '15px')
  await expect(result).toHaveCSS('line-height', '27px')
  await expect(preview).toHaveCSS('font-size', '18px')
  await page.getByRole('slider', { name: '正文字号', exact: true }).press('ArrowRight')
  await expect(preview).toHaveCSS('font-size', '19px')
  await expect(result).toHaveCSS('font-size', '15px')
  await checkOverflow(page.getByRole('main'))
  await capture(page, info, '01b-display-settings')
  await page.getByRole('tab', { name: '外部集成', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Zotero 桥接', exact: true })).toBeVisible()
  await expect(page.getByText(/外部 Agent|shiliao-sidecar.exe --mcp|桌面技术状态与配置诊断/)).toHaveCount(0)
  await checkOverflow(page.getByRole('main'))
  await capture(page, info, '01c-integrations')
  expect(await page.evaluate(() => (window as any).__settingsAudit)).toMatchObject({ archived: 0, tested: 0 })
})

test('模型服务 · 预设随平台联动、专用认证和角色用途', async ({ page }, info) => {
  await page.getByRole('button', { name: '设置', exact: true }).click()
  await page.getByRole('button', { name: '新增模型', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '新增模型' })
  const model = dialog.getByLabel('模型名称', { exact: true })
  const choose = async (field: string, name: string) => {
    await dialog.getByRole('combobox', { name: field, exact: true }).click()
    await page.getByRole('option', { name, exact: true }).click()
  }
  await choose('模型平台', 'DeepSeek 官方')
  await expect(model).toHaveValue('text_recognition')
  await expect(dialog).toContainText('用途')
  await choose('模型平台', 'TextIn')
  await expect(dialog.getByLabel('TextIn App ID')).toBeVisible()
  await checkDialog(page, dialog, '保存修改')
  await capture(page, info, 'preset-textin')
  await choose('模型类型', '向量模型')
  await choose('模型平台', '硅基流动')
  await expect(dialog.getByLabel('服务Base URL')).toHaveValue('https://api.example.invalid/v1')
  await expect(dialog.getByLabel('TextIn App ID')).toHaveCount(0)
  await model.press('ArrowDown')
  await expect(dialog.getByRole('option', { name: 'Qwen/Qwen3-Embedding-4B' })).toBeVisible()
  await checkOverflow(dialog.locator('.editor-scroll'))
  await capture(page, info, 'preset-embedding')
  await model.press('ArrowDown')
  await model.press('Enter')
  await expect(model).toHaveValue('Qwen/Qwen3-Embedding-4B')
  await dialog.getByLabel('模型输入上限').fill('8192')
  await dialog.getByLabel('查询指令前缀').fill('查找相关史料：')
  await dialog.getByLabel('正文前缀').fill('原文：')
  await checkOverflow(dialog.locator('.editor-scroll'))
  await capture(page, info, 'vector-prefixes')
  for (const [type, provider] of [['多模态向量', 'Cohere'], ['重排模型', '硅基流动']] as const) {
    await choose('模型类型', type)
    await choose('模型平台', provider)
    await expect(dialog).toContainText(type === '重排模型' ? '仅在单独授权后发送本次查询和候选原文' : '暂不参与入库和检索')
    await checkDialog(page, dialog, '保存修改')
    await checkOverflow(dialog.locator('.editor-scroll'))
  }
  await capture(page, info, 'preset-rerank')
  await dialog.getByRole('button', { name: '取消', exact: true }).click()
  await page.getByRole('alertdialog', { name: '放弃未保存的修改？' }).getByRole('button', { name: '放弃修改', exact: true }).click()
  expect(await page.evaluate(() => (window as any).__settingsAudit)).toMatchObject({ archived: 0, tested: 0 })
})

test('模型服务 · 百炼直连须显式开启，握手检查不测试凭据', async ({ page }, info) => {
  await page.getByRole('button', { name: '设置', exact: true }).click()
  await page.getByRole('button', { name: '编辑 text-embedding-v4' }).click()
  const dialog = page.getByRole('dialog', { name: '编辑模型' })
  const url = dialog.getByLabel('服务Base URL')
  const endpoint = 'https://demo-archive.cn-beijing.maas.aliyuncs.com/api/v1'
  const direct = dialog.getByRole('checkbox', { name: '百炼直连（Windows）' })
  const verify = dialog.getByRole('button', { name: '验证直连' })
  await expect(direct).toHaveCount(0)
  await url.fill(endpoint)
  await expect(direct).not.toBeChecked()
  await expect(verify).toHaveCount(0)
  await direct.check()
  await expect(dialog).toContainText('阿里公共 DNS')
  await expect(dialog).toContainText('不发送密钥或正文')
  expect(await page.evaluate(() => (window as any).__settingsAudit.direct)).toEqual([])
  await verify.click()
  const result = dialog.getByText('合成 TLS 握手通过，未调用模型。')
  await expect(result).toBeVisible()
  await result.scrollIntoViewIfNeeded()
  await expect(verify).toBeInViewport()
  await expect(dialog.locator('.api-key-status')).toHaveAttribute('data-state', 'dirty')
  await checkDialog(page, dialog, '保存修改')
  await checkOverflow(dialog.locator('.editor-scroll'))
  await capture(page, info, 'bailian-direct-check')
  await url.fill('https://service.example.invalid/api/v1')
  await expect(direct).toHaveCount(0)
  await expect(result).toHaveCount(0)
  await url.fill(endpoint)
  await expect(direct).not.toBeChecked()
  await dialog.getByRole('button', { name: '取消' }).click()
  await page.getByRole('alertdialog', { name: '放弃未保存的修改？' }).getByRole('button', { name: '放弃修改', exact: true }).click()
  expect(await page.evaluate(() => (window as any).__settingsAudit)).toMatchObject({ tested: 0, direct: [endpoint] })
})

test('模型服务 · MinerU 与百炼 OCR 独立验证直连，切换平台清除旧反馈', async ({ page }, info) => {
  await page.getByRole('button', { name: '设置', exact: true }).click()
  await page.getByRole('button', { name: '新增模型', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '新增模型' })
  const platform = dialog.getByRole('combobox', { name: '模型平台' })
  const verify = dialog.getByRole('button', { name: '验证直连' })
  await platform.click()
  await page.getByRole('option', { name: 'MinerU 官方' }).click()
  const mineru = dialog.getByRole('checkbox', { name: 'MinerU 直连（Windows）' })
  await expect(mineru).not.toBeChecked()
  await expect(verify).toHaveCount(0)
  await mineru.check()
  await expect(dialog).toContainText('不发送密钥或正文')
  await verify.click()
  const failure = dialog.getByRole('alert')
  await expect(failure).toContainText('上传主机连接中断')
  await failure.scrollIntoViewIfNeeded()
  await checkDialog(page, dialog, '保存修改')
  await checkOverflow(dialog.locator('.editor-scroll'))
  await capture(page, info, 'mineru-direct-failure')
  await platform.click()
  await page.getByRole('option', { name: '百炼原生' }).click()
  await expect(mineru).toHaveCount(0)
  await expect(failure).toHaveCount(0)
  await expect(dialog.getByLabel('模型名称', { exact: true })).toHaveValue('qwen3.5-ocr')
  await dialog.getByLabel('服务Workspace ID').fill('demo-archive')
  const endpoint = 'https://demo-archive.cn-beijing.maas.aliyuncs.com/api/v1'
  await expect(dialog.getByLabel('服务Base URL')).toHaveValue(endpoint)
  const bailian = dialog.getByRole('checkbox', { name: '百炼直连（Windows）' })
  await expect(bailian).not.toBeChecked()
  await bailian.check()
  await verify.click()
  const success = dialog.getByText('合成 TLS 握手通过，未调用模型。')
  await expect(success).toBeVisible()
  await success.scrollIntoViewIfNeeded()
  await expect(dialog.locator('.api-key-status')).toHaveAttribute('data-state', 'untested')
  await checkDialog(page, dialog, '保存修改')
  await checkOverflow(dialog.locator('.editor-scroll'))
  await capture(page, info, 'bailian-ocr-direct-check')
  await dialog.getByRole('button', { name: '取消' }).click()
  await page.getByRole('alertdialog', { name: '放弃未保存的修改？' }).getByRole('button', { name: '放弃修改', exact: true }).click()
  expect(await page.evaluate(() => (window as any).__settingsAudit)).toMatchObject({
    tested: 0, direct: [endpoint], mineru: ['https://mineru.net/api/v4'],
  })
})

test('入库设置 · 展开参数、保留草稿、文献任务恢复前核对', async ({ page }, info) => {
  await page.getByRole('button', { name: '文献管理', exact: true }).click()
  const settings = page.getByLabel('入库业务设置')
  await expect(settings).toContainText('text-embedding-v4')
  await expect(settings.getByRole('button', { name: 'OCR / 文档解析设置' })).toHaveAttribute('aria-expanded', 'false')
  await expect(settings.getByRole('button', { name: '向量化设置' })).toHaveAttribute('aria-expanded', 'false')
  await capture(page, info, '03-ingestion')
  await settings.getByRole('button', { name: 'OCR / 文档解析设置' }).click()
  await settings.getByRole('button', { name: '向量化设置' }).click()
  const dimension = settings.getByRole('combobox', { name: '业务向量维度' })
  await expect(dimension).toHaveText('1024')
  await checkOverflow(settings)
  await checkOverflow(page.getByRole('main'))
  await dimension.scrollIntoViewIfNeeded()
  await expect(dimension).toHaveCSS('height', '40px')
  await capture(page, info, '04-business')
  await dimension.click()
  await page.getByRole('option', { name: '512', exact: true }).click()
  await settings.getByRole('button', { name: '向量化设置' }).click()
  await expect(settings).toContainText('512 维')
  await page.getByRole('button', { name: '查看诊断' }).click()
  const dialog = page.getByRole('dialog', { name: '重新处理文献任务' })
  await expect(dialog.getByRole('radio', { name: '沿用原任务的模型与业务设置' })).toBeChecked()
  const optIn = dialog.getByRole('checkbox', { name: '重新提交状态不明的分片' })
  await expect(optIn).not.toBeChecked()
  await checkDialog(page, dialog, '确认重新处理')
  await capture(page, info, '05-recovery')
  await optIn.check()
  await dialog.getByRole('radio', { name: '采用当前导入设置' }).click()
  await expect(optIn).not.toBeChecked()
  await dialog.getByRole('button', { name: '取消', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  await expect(page.getByRole('button', { name: '查看诊断' })).toBeFocused()
  await page.getByRole('button', { name: '任务历史', exact: true }).click()
  await page.getByRole('button', { name: '继续此任务' }).click()
  await expect(dialog).toBeVisible()
  await expect(optIn).not.toBeChecked()
  expect(await page.evaluate(() => (window as any).__settingsAudit.retried)).toHaveLength(0)
  await dialog.getByRole('button', { name: '确认重新处理' }).click()
  await expect(dialog).toHaveCount(0)
  expect(await page.evaluate(() => (window as any).__settingsAudit.retried)).toEqual([
    { gen: 'settings-preview', id: 27, options: { mode: 'snapshot', remote_confirmed: true } },
  ])
})
