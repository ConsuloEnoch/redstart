import { expect, test, type Page } from '@playwright/test'
import { prepare } from './legacy-import'

async function assertCardLayout(page: Page) {
  const geometry = await page.locator('.import-layout').evaluate(element => {
    const box = (selector: string) => {
      const rect = element.querySelector(selector)!.getBoundingClientRect()
      return { x: rect.x, y: rect.y, width: rect.width, right: rect.right, bottom: rect.bottom }
    }
    const main = document.querySelector('.main-area')!, parent = element.getBoundingClientRect()
    return { available: element.parentElement!.clientWidth, left: parent.left, right: parent.right, prepare: box('.import-prepare'), sidebar: box('.import-sidebar'), progress: box('.task-progress-list'), rowGap: parseFloat(getComputedStyle(element).rowGap), mainOverflow: main.scrollWidth - main.clientWidth, pageOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth }
  })
  expect(geometry.mainOverflow).toBeLessThanOrEqual(1)
  expect(geometry.pageOverflow).toBeLessThanOrEqual(1)
  for (const card of [geometry.prepare, geometry.sidebar, geometry.progress]) {
    expect(card.x).toBeGreaterThanOrEqual(geometry.left - 1)
    expect(card.right).toBeLessThanOrEqual(geometry.right + 1)
  }
  if (geometry.available >= 1080) {
    expect(geometry.prepare.right).toBeLessThanOrEqual(geometry.sidebar.x - 23)
    expect(geometry.progress.right).toBeLessThanOrEqual(geometry.sidebar.x - 23)
    expect(geometry.sidebar.width).toBeCloseTo(352, 0)
    expect(geometry.progress.y - geometry.prepare.bottom).toBeCloseTo(geometry.rowGap, 0)
  } else {
    expect(geometry.sidebar.y).toBeGreaterThanOrEqual(geometry.prepare.bottom + 15)
    expect(geometry.progress.y).toBeGreaterThanOrEqual(geometry.sidebar.bottom + 15)
  }
}

async function assertControlGeometry(page: Page) {
  const controls = page.locator('.task-progress-list .task-control-button')
  expect(await controls.count()).toBeGreaterThan(3)
  for (const control of await controls.all()) {
    const geometry = await control.evaluate(element => {
      const rect = element.getBoundingClientRect(), svg = element.querySelector('svg')!, image = svg.getBoundingClientRect()
      return { width: rect.width, height: rect.height, iconWidth: image.width, iconHeight: image.height, stroke: getComputedStyle(svg).strokeWidth, border: getComputedStyle(element).borderWidth }
    })
    expect(geometry).toEqual({ width: 32, height: 32, iconWidth: 16, iconHeight: 16, stroke: '2px', border: '0px' })
  }
  for (const row of await page.locator('.task-progress-item').all()) {
    const boxes = await row.evaluate(element => {
      const rect = element.getBoundingClientRect(), name = element.querySelector('.task-file-name,strong')!.getBoundingClientRect(), track = element.querySelector('.task-progress-track')!.getBoundingClientRect(), status = element.querySelector('.task-progress-percent')!.getBoundingClientRect(), section = element.closest('.task-progress-list')!, sectionStyle = getComputedStyle(section)
      const controls = Array.from(element.querySelectorAll('.task-control-button')).map(button => { const box = button.getBoundingClientRect(); return { left: box.left, right: box.right } })
      return { rowRight: rect.right, nameRight: name.right, nameBottom: name.bottom, trackLeft: track.left, trackTop: track.top, trackRight: track.right, statusLeft: status.left, statusRight: status.right, controls, narrow: section.clientWidth - parseFloat(sectionStyle.paddingLeft) - parseFloat(sectionStyle.paddingRight) <= 560 }
    })
    expect(boxes.nameRight).toBeLessThanOrEqual(boxes.rowRight + 1)
    expect(boxes.trackRight).toBeLessThanOrEqual(boxes.statusLeft - 15)
    if (boxes.narrow) expect(boxes.trackTop).toBeGreaterThan(boxes.nameBottom)
    else expect(boxes.nameRight).toBeLessThanOrEqual(boxes.trackLeft - 15)
    for (const button of boxes.controls) {
      expect(button.left).toBeGreaterThanOrEqual(boxes.statusRight + 15)
      expect(button.right).toBeLessThanOrEqual(boxes.rowRight + 1)
    }
    if (boxes.controls.length === 2) expect(boxes.controls[1].left - boxes.controls[0].right).toBeCloseTo(8, 0)
  }
}

async function selectAndPreflight(page: Page) {
  await page.getByRole('button', { name: '选择文件…', exact: true }).click()
  await expect(page.locator('.source-name')).toHaveCount(2)
  await assertCardLayout(page)
  for (const source of await page.locator('.source-name,.source-path').all()) {
    const style = await source.evaluate(element => ({ title: element.getAttribute('title'), value: element.textContent, scroll: element.scrollWidth, width: element.clientWidth, overflow: getComputedStyle(element).overflowX, ellipsis: getComputedStyle(element).textOverflow }))
    expect(style.title).toContain(style.value!.trim())
    expect(style.scroll).toBeGreaterThan(style.width)
    expect(style.overflow).toBe('hidden')
    expect(style.ellipsis).toBe('ellipsis')
  }
  for (const button of await page.locator('.source-list .remove-source').all()) {
    const rect = await button.boundingBox()
    expect(rect!.width).toBe(32)
    expect(rect!.height).toBe(32)
  }
  await page.getByRole('button', { name: '开始预检', exact: true }).click()
  await expect(page.locator('.import-plan table')).toBeVisible()
  await expect(page.locator('.import-sources-toggle button').first()).toHaveAttribute('aria-expanded', 'false')
  await expect(page.locator('.import-estimate-summary')).toContainText('2 个文件 / 2 部文献 / 4 页')
  await assertCardLayout(page)
  const table = await page.locator('.import-table-scroll').evaluate(element => ({ width: element.clientWidth, scroll: element.scrollWidth, overflow: getComputedStyle(element).overflowX, tableWidth: element.querySelector('table')!.getBoundingClientRect().width,
    rows: Array.from(element.querySelectorAll('tbody tr')).map(row => {
      const rect = row.getBoundingClientRect()
      return { top: rect.top, bottom: rect.bottom, display: getComputedStyle(row).display,
        cells: Array.from(row.children).map(cell => { const box = cell.getBoundingClientRect(); return { top: box.top, bottom: box.bottom } }) }
    }) }))
  expect(table.overflow).toBe('auto')
  if (table.width < 690) expect(table.scroll).toBeGreaterThan(table.width)
  expect(table.tableWidth).toBeGreaterThanOrEqual(690)
  for (const [index, row] of table.rows.entries()) {
    expect(row.display).toBe('table-row')
    for (const cell of row.cells) {
      expect(cell.top).toBeGreaterThanOrEqual(row.top - 1)
      expect(cell.bottom).toBeLessThanOrEqual(row.bottom + 1)
    }
    if (index) expect(row.top).toBeGreaterThanOrEqual(table.rows[index - 1]!.bottom - 1)
  }
  const title = await page.locator('.import-plan input:not([type=checkbox])').first().boundingBox(), bounds = await page.locator('.import-table').boundingBox()
  expect(title!.x + title!.width).toBeLessThanOrEqual(bounds!.x + bounds!.width)
}

test('task progress follows the import list when the settings sidebar is taller', async ({ page }, testInfo) => {
  await prepare(page, true)
  await page.getByRole('checkbox', { name: '是否进行OCR', exact: true }).check()
  await page.getByRole('checkbox', { name: '是否向量化', exact: true }).check()
  const sidebar = page.locator('.import-sidebar')
  const before = await sidebar.boundingBox()
  await page.getByText('高级 OCR 设置', { exact: true }).click()
  expect((await sidebar.boundingBox())!.height).toBeGreaterThan(before!.height)
  await assertCardLayout(page)
  if (testInfo.project.name === 'edge-1920') await page.screenshot({ path: testInfo.outputPath('import-progress-spacing.png') })
  await page.getByRole('checkbox', { name: '是否向量化', exact: true }).uncheck()
  await page.getByRole('checkbox', { name: '是否进行OCR', exact: true }).uncheck()
  await assertCardLayout(page)
})

test('merged import stages keep long sources and controls inside their cards across the DPI matrix', async ({ page }) => {
  await prepare(page)
  await expect(page.locator('.import-layout>[data-slot="card"]')).toHaveCount(2)
  await assertCardLayout(page)
  await assertControlGeometry(page)
  await selectAndPreflight(page)
  await page.locator('.import-sources-toggle button').first().click()
  await expect(page.locator('.source-name').first()).toBeVisible()
  await assertCardLayout(page)
  await page.getByRole('button', { name: '移除全部来源', exact: true }).click()
  await expect(page.locator('.import-plan table')).toHaveCount(0)
  await expect(page.locator('.import-upload-zone')).toBeVisible()
})

test('800, 1093, 1366 and 1920 windows use available-width layout and local table scrolling', async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== 'edge-1366', 'Explicit window checks run once; the first test covers every configured DPI project.')
  await prepare(page)
  await selectAndPreflight(page)
  for (const width of [800, 1093, 1366, 1920]) {
    await page.setViewportSize({ width, height: 900 })
    await assertCardLayout(page)
    await assertControlGeometry(page)
    const table = await page.locator('.import-table-scroll').evaluate(element => ({ width: element.clientWidth, scroll: element.scrollWidth }))
    if (width === 800) expect(table.scroll).toBeGreaterThan(table.width)
    if (width === 800 || width === 1366) {
      const height = Math.max(900, await page.locator('.main-area').evaluate(element => element.scrollHeight))
      await page.setViewportSize({ width, height })
      await page.locator('.main-area').evaluate(element => { element.scrollTop = 0 })
      await page.screenshot({ path: testInfo.outputPath(width === 800 ? 'import-ui-narrow.png' : 'import-ui-wide.png') })
      await page.setViewportSize({ width, height: 900 })
    }
  }
})

test('sidebar collapse and an open right dock independently reflow the import workspace', async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== 'edge-1366', 'Dock and sidebar changes are checked once at a known full window width.')
  await prepare(page)
  await selectAndPreflight(page)
  await page.getByRole('button', { name: '收起导航', exact: true }).click()
  await assertCardLayout(page)
  await page.getByRole('button', { name: '帮助与连接状态', exact: true }).click()
  await expect(page.getByLabel('右侧工作区')).toBeVisible()
  expect(await page.locator('.import-workbench').evaluate(element => element.clientWidth)).toBeLessThan(1080)
  await assertCardLayout(page)
  await assertControlGeometry(page)
  await page.getByRole('button', { name: '展开导航', exact: true }).click()
  await assertCardLayout(page)
  await assertControlGeometry(page)
})

test('completed imports disappear and removed exceptional tasks stay removed after navigation while history remains', async ({ page }) => {
  await prepare(page)
  await page.evaluate(() => (window as any).__importFixture.finish('running-files', 'done'))
  await expect(page.locator('.file-task-group').filter({ hasText: '处理中资料批次' })).toHaveCount(0)
  await page.getByRole('button', { name: '移除批次 部分完成资料批次', exact: true }).click()
  await page.evaluate(() => (window as any).__importFixture.finish('waiting-task', 'cancelled'))
  await page.getByRole('button', { name: '移除进程 排队中的合成长题名待处理批次', exact: true }).click()
  await expect(page.locator('.file-task-group')).toHaveCount(0)
  await page.getByRole('button', { name: '任务历史', exact: true }).click()
  await expect(page.locator('.history-table .task-state.done')).toHaveText('已完成')
  await expect(page.locator('.history-table .task-state.partial')).toHaveText('部分完成')
  await page.getByRole('button', { name: '导入文献', exact: true }).click()
  await expect(page.locator('.file-task-group')).toHaveCount(0)
  await page.getByRole('button', { name: '全目', exact: true }).click()
  await page.getByRole('button', { name: '文献管理', exact: true }).click()
  await expect(page.locator('.file-task-group')).toHaveCount(0)
  await expect(page.locator('.task-empty')).toBeVisible()
})

test('persistent problem controls, retry dialog and manual concurrency fit narrow and wide workspaces',async({page})=>{
  await prepare(page,true)
  await page.evaluate(()=>{
    let preference:any={mode:'auto',limit:3,automatic_limit:3,configured_limit:null,running_count:0,pending_count:0}
    const api=(window as any).shiliao
    api.tasks.concurrency=async()=>preference
    api.tasks.setConcurrency=async(value:any)=>(preference={...preference,...value,limit:value.mode==='auto'?3:value.limit,configured_limit:value.mode==='auto'?null:value.limit})
    api.imports.pending=async(generation:string)=>({generation,total:1,offset:0,rows:[{job_id:7,lineage_id:7,kind:'ingest',title:'跨重启保留的合成未完成文献'.repeat(6),status:'partial',created_at:'',interrupted:true,retryable:true,file_count:1,summary:'仅重试原任务第2–39页，成功片保留。',service_summary:['解析：Synthetic Parser'],unknown_pages:18,unknown_requests:1,missing_pages:18,content_error_pages:0,transport_error_pages:0,last_error:'提交响应丢失，未确认是否创建。',issues:[{stage:'upload',pages:18,message:'提交状态未知；默认不重新发送。'}]}]})
  })
  await page.getByRole('button',{name:'全目',exact:true}).click()
  await page.getByRole('button',{name:'文献管理',exact:true}).click()
  const control=page.getByLabel('任务并发数',{exact:true})
  await expect(control).toBeVisible()
  await control.click()
  await page.getByRole('option', { name: '2 篇', exact: true }).click()
  await expect(control).toHaveText('2 篇')
  await expect(page.getByRole('button',{name:'按当前业务设置处理未完成页'})).toHaveCount(0)
  for(const width of [800,1366]){
    await page.setViewportSize({width,height:700})
    await assertCardLayout(page)
    await page.getByRole('button',{name:'重新处理任务 7',exact:true}).click()
    const dialog=page.getByRole('dialog',{name:'重新处理任务',exact:true})
    await expect(dialog.getByLabel('重新提交状态不明的分片',{exact:true})).not.toBeChecked()
    const bounds=await dialog.boundingBox();expect(bounds!.x).toBeGreaterThanOrEqual(0);expect(bounds!.x+bounds!.width).toBeLessThanOrEqual(width)
    await expect(dialog.getByRole('button',{name:'确认重新处理',exact:true})).toBeVisible()
    await page.keyboard.press('Escape');await expect(dialog).toHaveCount(0)
    expect(await page.evaluate(()=>document.documentElement.scrollWidth-document.documentElement.clientWidth)).toBeLessThanOrEqual(1)
  }
})
