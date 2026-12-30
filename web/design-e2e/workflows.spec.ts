import { expect, test, type Locator, type Page, type TestInfo } from '@playwright/test'
import { example, start } from './library-fixture'
import { openImport } from '../e2e/import-preflight'
import { prepare } from '../e2e/legacy-import'

const button = (root: Page | Locator, name: string) => root.getByRole('button', { name, exact: true })

async function capture(page: Page, info: TestInfo, name: string) {
  await page.mouse.move(0, 0)
  await page.evaluate(() => document.fonts.ready.then(() => undefined))
  await expect(page.getByRole('tooltip')).toHaveCount(0)
  const overflow = await page.evaluate(() => {
    const scope =
      'html,.main-area,.import-layout,.import-sidebar,.task-progress-item,.task-history-view,.document-import-layout,[role="dialog"],.citation-body,.history-search,.job-detail-body'
    return Array.from(document.querySelectorAll(scope))
      .filter((el) => el.scrollWidth > el.clientWidth + 1)
      .map((el) => el.className)
  })
  expect(overflow).toEqual([])
  await info.attach(name, {
    body: await page.screenshot({ path: info.outputPath(name + '.png'), animations: 'disabled' }),
    contentType: 'image/png',
  })
}

test('导入异常 · 部分入队、问题弹窗与关闭焦点', async ({ page }, info) => {
  await openImport(page)
  const pick = button(page, '导入文件')
  await pick.click()
  const dialog = page.getByRole('dialog', { name: '部分文献未导入' })
  await expect(dialog).toContainText('QA待识别扫描件')
  await expect(dialog).toContainText('请先选择解析模型')
  await expect(dialog).not.toContainText('QA铁路交通')
  const back = button(dialog, '返回导入')
  await expect(back).toBeInViewport({ ratio: 1 })
  await expect(back).toHaveCSS('height', '40px')
  expect((await dialog.boundingBox())!.width).toBeLessThanOrEqual(513)
  await capture(page, info, 'import-problems')
  await back.click()
  await expect(dialog).toBeHidden()
  await expect(pick).toBeFocused()
  await expect(page.locator('.document-task-list article')).toHaveCount(2)
  await expect(page.locator('.document-import-list').getByRole('table')).toHaveCount(0)
  await expect(page.getByLabel('导入摘要')).toHaveCount(0)
  expect(await page.evaluate(() => (window as any).__reviewQA)).toMatchObject({
    submitted: 1, taskCancels: 0, accepted: ['txt-1', 'md-1'],
  })
  await capture(page, info, 'import-returned')
})
test('兼容导入 · 摘要提交、题名、选择和进度', async ({ page }, info) => {
  await prepare(page)
  await button(page, '选择文件…').click()
  await button(page, '开始预检').click()
  const table = page.locator('.import-table')
  await expect(table.locator('tbody tr')).toHaveCount(2)
  await expect(table.locator('[data-slot="input"]').first()).toHaveCSS('font-size', '12px')
  const all = table.getByRole('checkbox', { name: '选择当前页待导入文献' })
  await expect(all).toBeChecked()
  await all.click()
  await expect(page.locator('.import-summary .import-submit')).toBeDisabled()
  await all.click()
  const name = table.locator('input[aria-label^="入库题名"]').first()
  await name.fill('延安地区审判志')
  await expect(page.locator('.import-summary')).toContainText('2 个文件 / 2 部文献 / 4 页')
  const source = button(page, '管理来源（2）')
  await source.click()
  await expect(page.locator('.source-name').first()).toBeVisible()
  await source.click()
  await expect(name).toHaveValue('延安地区审判志')
  const rail = page.locator('.import-sidebar')
  const layout = (await page.locator('.import-layout').boundingBox())!
  if (layout.width >= 1080) expect((await rail.boundingBox())!.width).toBeCloseTo(352, 0)
  await expect(page.locator('.task-progress-track').first()).toHaveAttribute('role', 'progressbar')
  await expect(page.locator('.task-control-button').first()).toHaveCSS('height', '32px')
  await page.locator('.main-area').evaluate((el) => {
    el.scrollTop = 0
  })
  await capture(page, info, 'compat-import')
  await page.locator('.task-progress-list').scrollIntoViewIfNeeded()
  await capture(page, info, 'compat-tasks')
})

test('历史任务 · 跨页检索、状态过滤、详情与文献直达', async ({ page }, info) => {
  await start(page, 'ready')
  await expect(page.locator('tbody tr')).toHaveCount(3)
  await page.evaluate(() => {
    const rows = Array.from({ length: 56 }, (_, i) => ({
      id: 56 - i,
      status: i % 3 ? 'done' : 'partial',
      can_archive: Boolean(i % 3),
      kind: 'ingest',
      created_at: '2026-12-15 10:30',
      title: '沿江各埠货运月报 · 第 ' + (56 - i) + ' 期',
      engine: '文本直接入库',
      document_id: 1,
      done_items: 1,
      skipped_items: 0,
      failed_items: 0,
    }))
    rows[51]!.title = '江岸行记 · 渡口与市集'
    rows[52]!.title = '江岸行记 · 索引'
    const api = window.shiliao!.imports
    const archive = new Set<number>()
    api.history = async (generation, offset = 0, archived = false) => {
      const visible = rows.filter(row => archive.has(row.id) === archived)
      return { generation, total: visible.length, rows: visible.slice(offset, offset + 50) }
    }
    api.archiveJob = async (generation, job_id, restore, confirm) => {
      const token = 'a'.repeat(64)
      if (archive.has(job_id) !== restore || !rows.find(row => row.id === job_id)?.can_archive)
        throw Error('归档范围已改变')
      if (confirm !== undefined) {
        if (confirm !== token) throw Error('预览已过期')
        if (restore) archive.delete(job_id)
        else archive.add(job_id)
      }
      return { generation, job_id, restore, token, changed: confirm ? 1 : 0 }
    }
    api.detail = async (generation, id) => ({
      generation,
      job: rows.find((job) => job.id === id)!,
      items: [
        {
          id: 1,
          status: 'done',
          document_id: 1,
          item_path: '江岸行记/卷一/渡口与市集.txt',
          reason: '已登记原件',
        },
      ],
      total: 1,
      failed_pages: [],
      failure_notes: [],
    })
  })
  await button(page, '文献管理').click()
  await button(page, '任务历史').click()
  const history = page.getByLabel('任务历史页面')
  await expect(history.locator('tbody tr')).toHaveCount(50)
  await history.getByLabel('检索任务').fill('江岸行记')
  await button(history, '检索').click()
  await expect(history.locator('tbody tr')).toHaveCount(2)
  await history.getByRole('combobox', { name: '任务状态' }).click()
  await page.getByRole('option', { name: '部分完成' }).click()
  await button(history, '检索').click()
  await expect(history.locator('tbody tr')).toHaveCount(1)
  await expect(history.locator('tbody')).toContainText('渡口与市集')
  await expect(button(history, '归档')).toHaveCount(0)
  await capture(page, info, 'history-search')
  await button(history, '查看详情').click()
  const dialog = page.getByRole('dialog', { name: '历史作业详情' })
  await expect(dialog).toContainText('渡口与市集.txt')
  await capture(page, info, 'history-detail')
  await button(dialog, '打开文献').click()
  await expect(dialog).toBeHidden()
  await expect(page.getByLabel('右侧工作区').getByRole('tab', { name: /江岸行记/ })).toBeVisible()
  await expect(history.getByLabel('检索任务')).toHaveValue('江岸行记')
  await expect
    .poll(() =>
      history.locator('.history-table-scroll').evaluate((node) => node.scrollWidth - node.clientWidth),
    )
    .toBeLessThanOrEqual(1)
  await capture(page, info, 'history-reader')
  await button(history, '重置').click()
  await expect(history.locator('tbody tr')).toHaveCount(50)
  await history.getByLabel('检索任务').fill('不存在的任务')
  await button(history, '检索').click()
  await expect(history).toContainText('没有匹配的任务')
  await history.getByLabel('检索任务').fill('江岸行记')
  await button(history, '检索').click()
  await button(history, '归档').click()
  const prompt = page.getByRole('alertdialog')
  await expect(prompt).toContainText('江岸行记 · 索引')
  await expect(button(prompt, '确认归档')).toBeEnabled()
  await capture(page, info, 'history-archive-confirm')
  await button(prompt, '确认归档').click()
  await expect(prompt).toBeHidden()
  await expect(history.locator('tbody tr')).toHaveCount(1)
  await button(history, '已归档').click()
  await expect(history.locator('tbody')).toContainText('江岸行记 · 索引')
  await expect(history.getByLabel('检索任务')).toHaveValue('江岸行记')
  await expect(button(history, '继续此任务')).toHaveCount(0)
  await capture(page, info, 'history-archived')
  await button(history, '移回未归档').click()
  await button(prompt, '确认移回').click()
  await expect(history).toContainText('没有匹配的任务')
  await button(history, '未归档').click()
  await expect(history.locator('tbody tr')).toHaveCount(2)
})

async function citation(page: Page, initial: 'linked' | 'unlinked' | 'offline' = 'unlinked') {
  await start(page, 'ready')
  await expect(page.locator('tbody tr')).toHaveCount(3)
  await page.evaluate((initial) => {
    // No Word, Zotero, network, or filesystem operations in this suite.
    const calls = window.__libraryQa.calls
    const ok = <T>(result: T) => ({ ok: true, result })
    const target = { type: 'user', name: '我的文库', editable: true }
    const group = { type: 'group', groupID: 17, name: '地方史研究小组', editable: false }
    const identity = { docId: 1, documentUuid: 'sample-one', title: '江岸行记 · 渡口与市集' }
    const creators = [
      { creatorType: 'author', name: '沿江调查处' },
      { creatorType: 'editor', name: '合成编者' },
    ]
    let linked = initial === 'linked'
    const destination = { generation: 'synth-1', instanceId: 'demo-zotero' }
    const result = { results: [{ ...identity, status: 'done', message: '合成请求已核对' }], cancelled: false }
    const probe = window as any
    probe.shiliao.zotero = {
      status: async () =>
        ok({
          connected: initial !== 'offline',
          verified: true,
          writeEnabled: true,
          prefillEnabled: true,
          libraries: [target, group],
          instanceId: destination.instanceId,
          zoteroVersion: '10.0.8',
        }),
      links: async () =>
        ok({
          generation: destination.generation,
          currentInstanceId: destination.instanceId,
          rows: [
            {
              ...identity,
              author: '沿江调查处',
              pubYear: 1935,
              status: linked ? 'linked' : 'unlinked',
              link: linked ? { itemKey: 'BOOK1234', library: target } : null,
              uncertainWrites: [],
            },
          ],
        }),
      search: async (_epoch: string, docId: number, lib: typeof group, query: string) => {
        const selected = structuredClone(lib)
        calls.push({ action: 'search', args: [docId, selected.type, query] })
        if (lib.type === 'user' && query === '江岸行记')
          await new Promise((resolve) => {
            probe.releaseCandidate = resolve
          })
        const title =
          selected.type === 'group'
            ? '小组书目 · 江岸行记'
            : query === '江岸行记'
              ? '不应出现的候选'
              : identity.title
        return ok({
          ...identity,
          ...destination,
          library: selected,
          candidates: [{ title, itemType: 'book', key: 'BOOK1234', creators, date: '1935' }],
        })
      },
      bind: async (...args: unknown[]) => {
        calls.push({ action: 'bind', args: structuredClone(args) })
        linked = true
        return ok({})
      },
      previewCreate: async () =>
        ok({
          ...destination,
          library: target,
          previewToken: 'create-only',
          syncNotice: '请核对拟写入的题名和责任者。',
          itemTypeLabels: { book: '图书', manuscript: '手稿' },
          items: [
            {
              ...identity,
              alreadyLinked: false,
              itemType: 'book',
              creators,
              warnings: [],
              fields: {
                title: identity.title,
                date: '1935',
                publisher: '合成资料社',
                place: '南京',
                language: 'zh-CN',
              },
            },
          ],
        }),
      commitCreate: async (...args: unknown[]) => {
        calls.push({ action: 'create', args: structuredClone(args) })
        linked = true
        return ok(result)
      },
      previewUpdate: async () =>
        ok({
          ...destination,
          previewToken: 'update-only',
          syncNotice: '只更新本次勾选的字段。',
          items: [
            {
              ...identity,
              status: 'ready',
              library: target,
              itemKey: 'BOOK1234',
              diffs: [
                {
                  field: 'publisher',
                  selected: true,
                  conflict: false,
                  localValue: '合成资料社',
                  zoteroValue: '出版者不详',
                },
                {
                  field: 'date',
                  selected: false,
                  conflict: true,
                  localValue: '1935',
                  zoteroValue: '民国二十四年',
                },
              ],
            },
          ],
        }),
      commitUpdate: async (...args: unknown[]) => {
        calls.push({ action: 'update', args: structuredClone(args) })
        return ok(result)
      },
      wordPrepare: async (...args: unknown[]) => {
        calls.push({ action: 'word', args: structuredClone(args) })
        return ok({
          state: 'pending',
          requestId: 'simulation',
          instruction: '请切换到 Word 添加引文。',
          remainingSeconds: 600,
        })
      },
      wordStatus: async () => ok({ state: 'pending', requestId: 'simulation', remainingSeconds: 599 }),
      wordRevoke: async (requestId: string) => {
        calls.push({ action: 'revoke', args: [requestId] })
        return ok({ requestId, state: 'revoked', revoked: true })
      },
    }
  }, initial)
  await page.locator('tr[data-row-id="1"] [role="checkbox"]').check()
  await button(page.getByLabel('批量操作'), '引用').click()
  const dialog = page.getByRole('dialog', { name: 'Zotero 书目关联与 Word 引文' })
  await expect(dialog).toBeVisible()
  await expect(dialog).toContainText('江岸行记')
  expect((await dialog.boundingBox())!.width).toBe(672)
  return dialog
}

test('引用 · 框选后跨行和跨页右键、键盘菜单及关闭焦点', async ({ page }, info) => {
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  const docs = Array.from({ length: 51 }, (_, index) => ({
    ...example[index % example.length]!, id: index + 1, title: '合成地方史料第' + (index + 1) + '册',
  }))
  await start(page, 'ready', false, docs, true)
  await page.evaluate(titles => {
    Object.assign(window.shiliao!, { zotero: {
      status: async () => ({ ok: true, result: { connected: false, libraries: [] } }),
      links: async (generation: string, ids: number[]) => ({ ok: true, result: {
        generation, rows: ids.map(id => ({ docId: id, title: titles[id - 1], status: 'unlinked' })),
      } }),
    } })
  }, docs.map(doc => doc.title))
  const row = (id: number) => page.locator('tr[data-row-id="' + id + '"]')
  const menu = page.getByRole('menu', { name: '文献操作' })
  const dialog = page.getByRole('dialog', { name: 'Zotero 书目关联与 Word 引文' })
  async function cite(id: number, close: '关闭' | '关闭弹窗' | 'Escape', keyboard = false) {
    if (keyboard) {
      await row(id).focus()
      await page.keyboard.press('Shift+F10')
    } else {
      await row(id).locator('.title-cell').click({ button: 'right' })
    }
    await menu.getByRole('menuitem', { name: '引用 / Zotero' }).click()
    const targets = dialog.getByRole('list', { name: '引用目标' }).getByRole('listitem')
    await expect(targets).toHaveCount(1)
    await expect(targets).toContainText(docs[id - 1]!.title)
    if (close === 'Escape') await page.keyboard.press('Escape')
    else await button(dialog, close).click()
    await expect(dialog).toHaveCount(0)
    await expect(menu).toHaveCount(0)
    await expect(page.locator('#app')).not.toHaveAttribute('aria-hidden', 'true')
    await expect(page.locator('body')).toHaveCSS('pointer-events', 'auto')
    await expect(row(id)).toBeFocused()
    expect(errors).toEqual([])
  }

  await cite(1, '关闭弹窗')
  await row(1).getByRole('checkbox').click()
  await row(3).getByRole('checkbox').click({ modifiers: ['Shift'] })
  await expect(page.getByLabel('批量操作')).toContainText('已选 3 部')
  await row(2).dragTo(row(3))
  await cite(2, 'Escape')
  await cite(3, '关闭', true)
  await expect(page.getByLabel('批量操作')).toContainText('已选 3 部')
  await page.locator('tbody').dispatchEvent('contextmenu', { button: 2 })
  await expect(menu).toHaveCount(0)
  await button(page, '下一页').click()
  await cite(51, '关闭')
  await capture(page, info, 'zotero-row-menu-return')
  const query = page.getByLabel('全文检索式')
  await query.fill('地方史料')
  await query.press('Enter')
  await expect(row(1)).toBeVisible()
  await expect(page.getByLabel('批量操作')).toHaveCount(0)
  await button(page, '库管理').click()
  await expect(page.getByRole('heading', { level: 1, name: '库管理' })).toBeVisible()
  await button(page, '全目').click()
  await expect(row(1)).toBeVisible()
  expect(errors).toEqual([])
})

test('引用 · 跨页批量导入 Zotero，跳过关联和未决项，重试仅含失败项', async ({ page }, info) => {
  const docs = Array.from({ length: 51 }, (_, i) => ({
    ...example[i % example.length]!, id: i + 1, uuid: i ? 'doc-' + (i + 1) : 'synthetic-doc',
    title: '沿江商情调查 · 第' + (i + 1) + '册',
  }))
  await start(page, 'ready', false, docs, true)
  await page.evaluate(docs => {
    const libraries = [
      { type: 'user', name: '我的文库', editable: true },
      { type: 'group', groupID: 12, name: '只读小组', editable: false },
      { type: 'group', groupID: 13, name: '地方史研究小组', editable: true },
    ]
    const instanceId = 'isolation'
    const created = new Set([1])
    let failOnce = true
    const item = (id: number) => {
      const doc = docs[id - 1]!
      return {
        docId: id, documentUuid: doc.uuid, title: doc.title, fields: { title: doc.title, date: '1935', publisher: '合成资料社' },
        creators: [{ creatorType: 'author', name: '沿江调查处' }], itemType: 'book', warnings: [],
        alreadyLinked: created.has(id), blockedReason: id === 2 ? '上次写入结果待核实' : null,
      }
    }
    Object.assign(window.shiliao!, { zotero: {
      status: async () => ({ ok: true, result: { connected: true, verified: true, writeEnabled: true, instanceId, libraries } }),
      previewCreate: async (generation: string, ids: number[], library: typeof libraries[number]) => {
        structuredClone(library)
        return { ok: true, result: {
          generation, library, instanceId, previewToken: library.groupID + '-' + ids.join(','),
          items: ids.map(item), itemTypeLabels: { book: '图书' }, syncNotice: '书目将按 Zotero 设置同步。',
        } }
      },
      commitCreate: async (_epoch: string, token: string, _overrides: unknown, _req: string, ids: number[]) => {
        window.__libraryQa.calls.push({ action: 'create', args: [token, structuredClone(ids)] })
        return { ok: true, result: { cancelled: false, results: ids.map(id => {
          if (id === 25 && failOnce) {
            failOnce = false
            return { ...item(id), status: 'failed', message: '题录校验失败，请重新预览。' }
          }
          created.add(id)
          return { ...item(id), status: 'created', message: '已新建并关联' }
        }) } }
      },
    } })
  }, docs)
  await page.getByRole('button', { name: /选择全部结果/ }).click()
  const toolbar = page.getByLabel('批量操作')
  await expect(toolbar).toContainText('已选 51 部')
  await button(toolbar, '批量导入 Zotero').click()
  const dialog = page.getByRole('dialog', { name: '批量导入 Zotero' })
  const target = dialog.getByRole('combobox', { name: 'Zotero 目标库' })
  await target.click()
  await page.getByRole('option', { name: /只读小组/ }).click()
  await expect(dialog.getByRole('alert')).toContainText('可写')
  await expect(dialog.getByRole('button', { name: /确认导入/ })).toHaveCount(0)
  await target.click()
  await page.getByRole('option', { name: '地方史研究小组' }).click()
  await expect(dialog).toContainText('已关联 1 部')
  await expect(dialog).toContainText('待核对 1 部')
  await button(dialog, '查看书目 ' + docs[2]!.title).click()
  await expect(dialog).toContainText('合成资料社')
  await button(dialog, '收起书目 ' + docs[2]!.title).click()
  await dialog.getByRole('checkbox', { name: '导入 ' + docs[2]!.title, exact: true }).uncheck()
  await button(dialog, '刷新预览').click()
  await expect(button(dialog, '确认导入 48 部')).toBeInViewport({ ratio: 1 })
  await capture(page, info, 'zotero-batch-preview')
  await button(dialog, '下一页').click()
  await button(dialog, '下一页').click()
  await expect(dialog).toContainText(docs[50]!.title)
  expect(await page.evaluate(() => window.__libraryQa.calls.filter(c => c.action === 'create'))).toHaveLength(0)
  await button(dialog, '确认导入 48 部').click()
  await expect(dialog).toContainText('已导入 47 部 · 跳过 2 部 · 待处理 2 部')
  await expect(dialog).toContainText('题录校验失败')
  await capture(page, info, 'zotero-batch-result')
  await button(dialog, '重新预览未完成项').click()
  await expect(dialog).toContainText(docs[24]!.title)
  await button(dialog, '确认导入 1 部').click()
  await expect(dialog).toContainText('已导入 1 部 · 跳过 0 部 · 待处理 0 部')
  const calls = await page.evaluate(() => window.__libraryQa.calls.filter(c => c.action === 'create'))
  expect(calls.every(call => String(call.args[0]).startsWith('13-'))).toBe(true)
  expect(calls.flatMap(call => call.args[1])).toEqual([...docs.slice(3).map(doc => doc.id), 25])
  await button(dialog, '关闭').click()
  await expect(button(toolbar, '批量导入 Zotero')).toBeFocused()
  await expect(toolbar).toContainText('已选 51 部')
})

test('引用 · 按完整路径搜索子分类，重选文库和分类失效时清空旧预览', async ({ page }, info) => {
  await start(page, 'ready')
  await expect(page.locator('tbody tr')).toHaveCount(3)
  await page.evaluate(docs => {
    const libraries = [
      { type: 'user', name: '我的文库', editable: true },
      { type: 'group', groupID: 52, name: '地方史研究小组', editable: true },
    ]
    const instanceId = 'synthetic-collections'
    const folders = [
      { key: 'HIST2345', path: ['近代史'] },
      { key: 'TOWN2345', path: ['近代史', '上海'] },
      { key: 'NEWS2345', path: ['近代史', '上海', '报刊'] },
      { key: 'WEST2345', path: ['地方志'] },
      { key: 'WEST2346', path: ['地方志', '报刊'] },
    ]
    let missing = false
    const item = (id: number, folder?: typeof folders[number]) => ({
      docId: id, documentUuid: 'book-' + id, title: docs[id - 1]!.title,
      fields: { title: docs[id - 1]!.title, date: '1935' }, itemType: 'book', warnings: [], creators: [],
      alreadyLinked: id !== 1, membership: !folder || id === 1 ? null : id === 2 ? 'available' : 'included',
    })
    Object.assign(window.shiliao!, { zotero: {
      status: async () => ({ ok: true, result: { connected: true, verified: true, writeEnabled: true, instanceId, libraries, collectionsEnabled: true } }),
      collections: async (generation: string, library: typeof libraries[number]) => ({ ok: true, result: {
        generation, library, instanceId,
        collections: library.type === 'user' ? folders.filter(f => !missing || f.key !== 'NEWS2345') : [],
      } }),
      previewCreate: async (generation: string, ids: number[], library: typeof libraries[number], _: unknown, folder?: typeof folders[number]) => {
        const collection = structuredClone(folder)
        return { ok: true, result: {
          generation, instanceId, library, collection, previewToken: collection?.key || 'root', itemTypeLabels: { book: '图书' },
          items: ids.map(id => item(id, collection)), syncNotice: '书目将按 Zotero 设置同步。',
        } }
      },
      commitCreate: async (_epoch: string, token: string, _edits: unknown, _req: string, ids: number[]) => {
        window.__libraryQa.calls.push({ action: 'file', args: [token, structuredClone(ids)] })
        return { ok: true, result: { cancelled: false,
          results: ids.map(id => ({ ...item(id), status: id === 1 ? 'created' : 'filed', message: '已加入分类' })),
        } }
      },
    } })
    Object.assign(window, { changeZoteroTree: () => { missing = true } })
  }, example)
  await page.getByRole('button', { name: /选择全部结果/ }).click()
  await button(page.getByLabel('批量操作'), '批量导入 Zotero').click()
  const dialog = page.getByRole('dialog', { name: '批量导入 Zotero' })
  const folder = dialog.getByRole('combobox', { name: 'Zotero 目标分类' })
  const library = dialog.getByRole('combobox', { name: 'Zotero 目标库' })
  await expect(button(dialog, '确认导入 1 部')).toBeEnabled()
  await folder.click()
  await page.getByLabel('搜索分类').fill('报刊')
  await expect(page.getByRole('option', { name: /报刊/ })).toHaveCount(2)
  await capture(page, info, 'zotero-folder-choices')
  await page.getByRole('option', { name: '近代史 › 上海 › 报刊' }).click()
  await expect(button(dialog, '确认导入 2 部')).toBeEnabled()
  await expect(dialog).toContainText('已在分类中')
  await expect(dialog).toContainText('仅加入分类 1 部')
  await capture(page, info, 'zotero-folder-preview')
  await page.evaluate(() => (window as any).changeZoteroTree())
  await button(dialog, '刷新预览').click()
  await expect(dialog.getByRole('alert')).toContainText('原分类已不可用')
  await expect(dialog.getByRole('button', { name: /确认导入/ })).toHaveCount(0)
  await library.click()
  await page.getByRole('option', { name: '地方史研究小组' }).click()
  await expect(folder).toHaveText('不指定分类')
  await expect(dialog).toContainText('暂无分类')
  await library.click()
  await page.getByRole('option', { name: '我的文库' }).click()
  await expect(button(dialog, '确认导入 1 部')).toBeEnabled()
  await folder.click()
  await page.getByLabel('搜索分类').fill('报刊')
  await page.getByRole('option', { name: '地方志 › 报刊' }).click()
  await button(dialog, '确认导入 2 部').click()
  await expect(dialog).toContainText('已导入 1 部 · 仅归类 1 部 · 跳过 1 部')
  expect(await page.evaluate(() => window.__libraryQa.calls.filter(c => c.action === 'file'))).toEqual([
    { action: 'file', args: ['WEST2346', [1, 2]] },
  ])
})

test('引用 · 切换目标库时隔离迟到候选和只读权限', async ({ page }, info) => {
  const dialog = await citation(page)
  await capture(page, info, 'zotero-overview')
  await button(dialog, '查找绑定').click()
  await expect(button(dialog, '确认绑定')).toBeEnabled()
  const query = dialog.getByLabel('Zotero 搜索关键词')
  await query.fill('江岸行记')
  await query.press('Enter')
  await expect(dialog.getByText('正在查询 Zotero 候选书目…')).toBeVisible()
  const select = dialog.getByRole('combobox', { name: 'Zotero 目标库' })
  await select.click()
  await page.keyboard.press('Escape')
  await expect(dialog).toBeVisible()
  await select.click()
  await page.getByRole('option', { name: /地方史研究小组/ }).click()
  await page.evaluate(() => (window as any).releaseCandidate())
  await expect(button(dialog, '确认绑定')).toHaveCount(0)
  await button(dialog, '查找').click()
  await expect(dialog).toContainText('小组书目 · 江岸行记')
  await expect(dialog).not.toContainText('不应出现的候选')
  await capture(page, info, 'zotero-search')
  await button(dialog, '确认绑定').click()
  await expect(button(dialog, '预览并新建条目')).toBeDisabled()
  await expect(dialog).toContainText('已关联 BOOK1234')
  const calls = await page.evaluate(() => window.__libraryQa.calls.filter((c) => c.action === 'bind'))
  expect(calls).toHaveLength(1)
  expect(calls[0]!.args).toEqual(['synth-1', 1, expect.objectContaining({ groupID: 17 }), 'BOOK1234'])
})

test('引用 · 核对新建与更新、保留外部手改及原责任者结构', async ({ page }, info) => {
  const dialog = await citation(page)
  await button(dialog, '预览并新建条目').click()
  await expect(dialog.getByLabel('题名', { exact: true })).toHaveValue('江岸行记 · 渡口与市集')
  await expect(dialog.getByLabel('责任者（单字段核对）')).toHaveValue('沿江调查处；合成编者')
  expect(await page.evaluate(() => window.__libraryQa.calls)).toHaveLength(0)
  const commit = button(dialog, '确认写入 Zotero')
  await expect(commit).toBeInViewport()
  await capture(page, info, 'zotero-create')
  await dialog.getByLabel('出版地').fill('南京市')
  await commit.click()
  await expect(dialog).toContainText('合成请求已核对')
  await button(dialog, '返回列表').click()
  await button(dialog, '核对并更新书目').click()
  const external = dialog.getByRole('checkbox', { name: /日期/ })
  await expect(external).not.toBeChecked()
  const publisher = dialog.getByRole('checkbox', { name: /出版社/ })
  await expect(publisher).toBeChecked()
  await capture(page, info, 'zotero-update')
  await publisher.uncheck()
  await expect(button(dialog, '确认更新所选字段')).toBeDisabled()
  await publisher.check()
  await button(dialog, '确认更新所选字段').click()
  await expect(dialog).toContainText('合成请求已核对')
  const calls = await page.evaluate(() => window.__libraryQa.calls)
  expect(calls.map((c) => c.action)).toEqual(['create', 'update'])
  expect(calls[0]!.args[1]).toBe('create-only')
  expect(calls[0]!.args[2]).toMatchObject({ 1: { fields: { place: '南京市', language: 'zh-CN' } } })
  expect(calls[0]!.args[2]).not.toHaveProperty('1.creators')
  expect(calls[1]!.args.slice(0, 3)).toEqual(['synth-1', 'update-only', { 1: ['publisher'] }])
})

test('引用 · Word 待插入、撤回与关闭焦点', async ({ page }, info) => {
  const dialog = await citation(page, 'linked')
  await button(dialog, '准备 Word 引文').click()
  await expect(dialog).toContainText('待插入')
  await capture(page, info, 'zotero-word')
  await button(dialog, '撤回请求').click()
  await expect(dialog).toContainText('已撤回')
  expect(await page.evaluate(() => window.__libraryQa.calls)).toEqual([
    { action: 'word', args: ['synth-1', [1], 600] },
    { action: 'revoke', args: ['simulation'] },
  ])
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  await expect(button(page.getByLabel('批量操作'), '引用')).toBeFocused()
})

test('目录导入 · 102 个问题项跨页读取、长文件名与固定返回操作', async ({ page }, info) => {
  await openImport(page, 'blocked')
  await page.evaluate(() => {
    const api = window.shiliao!.imports
    const original = api.preflight
    const files = Array.from({ length: 102 }, (_, i) => ({
      id: 'scan-' + i, title: '卷' + (i + 1) + '-' + 'ArchiveScan'.repeat(15),
      formats: ['.pdf'], files: 1, pages: 2, bytes: 4096, needs_ocr: true, duplicate: 0,
      existing_title: false, unsupported: 0, errors: [],
    }))
    const plan = (offset: number) => ({
      generation: 'qa-review', id: 'long-plan', files: files.length, total_units: files.length,
      duplicate: 0, unsupported: 0, new_bytes: 0, offset, units: files.slice(offset, offset + 50),
    })
    api.preflight = async (...args) => ({ ...await original(...args), result: { plan: plan(0) } })
    api.plan = async (_id, _generation, offset = 0) => plan(offset)
    api.review = async (plan_id, generation, rows, _engine, _processing, offset = 0) => ({
      plan_id, generation, revision: 'long-list', total: rows.length, offset, ready_count: 0,
      blocked_count: rows.length, duplicate_count: 0,
      units: plan(offset).units.map(unit => ({ ...unit, route: 'ocr', status: 'blocked', reasons: ['请先选择解析模型'] })),
    })
  })
  await button(page, '导入目录').click()
  const dialog = page.getByRole('dialog', { name: '未能导入' })
  const problems = dialog.getByText('请先选择解析模型', { exact: true })
  await expect(problems).toHaveCount(102)
  const back = button(dialog, '返回导入')
  await expect(back).toBeInViewport({ ratio: 1 })
  await expect(dialog.getByText(/^卷1-/)).toBeInViewport()
  await problems.last().scrollIntoViewIfNeeded()
  await expect(dialog.getByText(/^卷102-/)).toBeInViewport()
  await expect(dialog.getByRole('heading')).toBeInViewport()
  await expect(back).toBeInViewport({ ratio: 1 })
  expect(await dialog.evaluate(el => el.scrollHeight - el.clientHeight)).toBeLessThanOrEqual(1)
  expect((await dialog.boundingBox())!.width).toBeLessThanOrEqual(513)
  await capture(page, info, 'directory-errors')
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  await expect(button(page, '导入目录')).toBeFocused()
  await expect(button(page, '导入文件')).toBeEnabled()
  expect(await page.evaluate(() => (window as any).__reviewQA.submitted)).toBe(0)
})
test('全目操作 · 长错误、空原件与校对保护', async ({ page }, info) => {
  await start(page, 'ready')
  await expect(page.locator('tbody tr')).toHaveCount(3)
  await page.evaluate(() => {
    const api = window.shiliao!.catalogue
    api.metadata = async (_generation, _id, fields) => {
      if (fields) throw Error('合成写入冲突 ' + 'source'.repeat(110))
      return { title: '江岸行记', author: '沿江调查处' }
    }
    api.sources = async () => ({ total: 0, offset: 0, rows: [] })
    api.submitProcess = async () => {
      throw Error('本测试不提交任务')
    }
  })
  const row = page.locator('tr[data-row-id="1"]')
  await row.locator('.title-cell strong').click({ button: 'right' })
  await page.getByRole('menuitem', { name: '修改元数据', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '修改元数据' })
  await dialog.getByLabel('元数据题名', { exact: true }).fill('新题名')
  await button(dialog, '保存元数据').click()
  await expect(dialog.getByRole('alert')).toContainText('合成写入冲突')
  await expect(button(dialog, '保存元数据')).toBeInViewport()
  await expect(dialog.getByLabel('元数据题名', { exact: true })).toHaveValue('新题名')
  await capture(page, info, 'metadata-conflict')
  await page.keyboard.press('Escape')
  await button(page.getByRole('alertdialog'), '放弃修改').click()
  await expect(dialog).toBeHidden()
  await row.getByRole('checkbox').check()
  await button(page.getByLabel('批量操作'), '查看源文件').click()
  const source = page.getByRole('dialog', { name: '查看源文件' })
  await expect(source).toContainText('没有可显示的原件')
  await expect(button(source, '打开本页所有原件')).toBeDisabled()
  await button(source, '关闭条目操作').click()
  await button(page.getByLabel('批量操作'), '批量 OCR').click()
  const work = page.getByRole('dialog', { name: '补 OCR / 文档解析' })
  await expect(button(work, '取消')).toBeInViewport()
  await expect(button(work, '创建 1 个文献任务')).toBeDisabled()
  await capture(page, info, 'ocr-review')
  await button(work, '取消').click()
  await expect(work).toBeHidden()
})

test('引用 · 加载项离线时保留手动引用说明与导出入口', async ({ page }, info) => {
  const dialog = await citation(page, 'offline')
  await expect(button(dialog, '准备 Word 引文')).toBeDisabled()
  await expect(button(dialog, '预览并新建条目')).toBeDisabled()
  await expect(button(dialog, '查找绑定')).toBeDisabled()
  await expect(button(dialog, '导出 BibTeX')).toBeEnabled()
  await button(dialog, '查看 CLI 引用用法').click()
  await expect(dialog).toContainText('sk cite <库> <文献ID> --style gb')
  await expect(dialog).toContainText('不会由此窗口执行')
  await capture(page, info, 'zotero-offline')
  expect(await page.evaluate(() => window.__libraryQa.calls)).toHaveLength(0)
})
