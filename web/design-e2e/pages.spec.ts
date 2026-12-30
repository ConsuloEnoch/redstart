import { test, expect, type Page, type TestInfo } from '@playwright/test'
import { contrast, themeColor } from '../e2e/contrast'

async function capture(page: Page, info: TestInfo, label: string) {
  await page.evaluate(() => document.fonts.ready.then(() => undefined))
  await info.attach(label, { body: await page.screenshot({ path: info.outputPath(label + '.png'), animations: 'disabled' }), contentType: 'image/png' })
}

test.beforeEach(async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('heading', { level: 1, name: '全目' })).toBeVisible()
})

test('合成导航 · 单一标题、主区边界与导航收放', async ({ page }, info) => {
  await expect(page).toHaveTitle('水渠')
  const sidebar = page.getByLabel('主导航', { exact: true })
  await expect(sidebar.locator('header, img, .redstart-title')).toHaveCount(0)
  await expect(sidebar.getByLabel('选择资料库')).toBeVisible()
  const scripts = () => page.evaluate(() => performance.getEntriesByType('resource')
    .map(entry => new URL(entry.name).pathname.split('/').pop()!)
    .filter(name => name.endsWith('.js')))
  const initial = await scripts()
  expect(initial.some(name => name.startsWith('index-'))).toBe(true)
  expect(initial.filter(name => /^(DocumentsView|SettingsView|ZoteroCitationDialog|ReaderSessionPanel|editor|pdf|markdown)-/.test(name))).toEqual([])

  for (const [nav, title] of [['全目', '全目'], ['文献管理', '导入文献'], ['库管理', '库管理'], ['设置', '设置']]) {
    await page.getByRole('button', { name: nav, exact: true }).click()
    await expect(page.getByRole('heading', { level: 1 })).toHaveText(title)
    await capture(page, info, title)
    await expect(page.getByRole('button', { name: nav, exact: true })).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1)
    await page.getByRole('button', { name: '收起导航' }).click()
    await expect(page.getByRole('button', { name: '展开导航' })).toBeVisible()
    await expect(sidebar.getByLabel('选择资料库')).toBeVisible()
    await expect(page.getByRole('heading', { level: 1 })).toHaveText(title)
    await page.getByRole('button', { name: '展开导航' }).click()
    await expect(sidebar.getByLabel('选择资料库')).toBeVisible()
  }
  const loaded = await scripts()
  for (const group of ['DocumentsView', 'SettingsView'])
    expect(loaded.some(name => name.startsWith(group + '-'))).toBe(true)
})

test('普通检索 · 计算颜色、标题与模式按钮', async ({ page }, info) => {
  const primary = page.getByRole('button', { name: '检索', exact: true })
  const tab = page.getByRole('tab', { name: '普通检索' })
  await expect(tab).toHaveAttribute('aria-selected', 'true')
  await expect(tab).toHaveCSS('height', '32px')
  const activeNav = page.getByRole('button', { name: '全目', exact: true })
  await expect(activeNav).toHaveAttribute('aria-current', 'page')
  for (const element of [tab, primary, activeNav]) {
    const [fg, bg] = await element.evaluate(el => {
      const style = getComputedStyle(el)
      return [style.color, style.backgroundColor]
    })
    const ratio = contrast(fg, bg)
    expect(ratio).toBeGreaterThanOrEqual(4.5)
  }
  const h1 = page.getByRole('heading', { level: 1 })
  const title = await h1.evaluate(el => [getComputedStyle(el).fontSize, getComputedStyle(el).fontFamily])
  expect(title[0]).toBe('24px')
  expect(title[1]).toContain('Noto Sans SC')
  await expect(h1).toHaveCSS('line-height', '32px')
  await expect(primary).toHaveCSS('height', '40px')
  await expect(page.getByRole('combobox', { name: '全文匹配范围' })).toHaveCSS('height', '32px')
  expect(await page.getByRole('main').evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  await capture(page, info, '普通检索')
  // Check the actual mixed fill against the selected range, not the raw chart token on white.
  const chart = page.locator('.timeline-chart')
  const column = await chart.locator('.year-bar:not(.muted)').first().evaluate(el => getComputedStyle(el).fill)
  const range = await chart.locator('.year-selection').evaluate(el => getComputedStyle(el).fill)
  expect(contrast(column, range)).toBeGreaterThanOrEqual(3)
  await page.getByRole('combobox', { name: '主检索匹配方式', exact: true }).press('Tab')
  await expect(primary).toBeFocused()
  await expect(primary).toBeInViewport({ ratio: 1 })
  const ring = await themeColor(primary, '--ring')
  const surface = await page.locator('#normal-search').evaluate(el => getComputedStyle(el).backgroundColor)
  await expect.poll(() => primary.evaluate((el, [ink, gap]) => {
    const shadow = getComputedStyle(el).boxShadow
    return el.matches(':focus-visible') && shadow.includes(ink) && shadow.includes(gap)
  }, [ring, surface])).toBe(true)
  expect(contrast(ring, surface)).toBeGreaterThanOrEqual(3)
  await capture(page, info, '检索按钮键盘焦点')
  await page.getByLabel('全文检索式').fill('铁路')
  await primary.click()
  const row = page.locator('tbody tr[data-row-id]').filter({ has: page.locator('[data-tone="ok"]') }).first()
  await row.getByRole('checkbox').check()
  await page.mouse.move(0, 0)
  await expect(row).toHaveClass(/checked/)
  await expect(row).toHaveCSS('background-color', await themeColor(row, '--accent'))
  const summary = page.getByLabel('词次统计状态', { exact: true })
  await expect(summary).toHaveCSS('color', await themeColor(summary, '--info'))
  for (const cell of [row.locator('.hit-total'), row.locator('[data-tone="ok"]').first()]) {
    await expect.poll(async () => {
      const [fg, bg] = await cell.evaluate(el => [
        getComputedStyle(el).color, getComputedStyle(el.closest('tr')!).backgroundColor,
      ] as const)
      return contrast(fg, bg)
    }).toBeGreaterThanOrEqual(4.5)
  }
  await capture(page, info, '选中行对比度')
})

test('向量筛选 · 展开阅览、收起及四位年份可读性', async ({ page }, info) => {
  await page.getByRole('tab', { name: '向量检索' }).click()
  const main = page.getByRole('main')
  await expect(main.getByLabel('向量检索问题')).toHaveCSS('height', '40px')
  await expect(main.getByRole('button', { name: '向量检索' })).toHaveCSS('height', '40px')
  await main.getByRole('button', { name: '调整筛选' }).click()
  const from = main.getByRole('textbox', { name: '出版年起', exact: true })
  const to = main.getByRole('textbox', { name: '出版年止', exact: true })
  await from.fill('1920')
  await to.fill('1949')
  for (const state of ['初始', '右栏展开', '右栏收起']) {
    if (state !== '初始') {
      const open = state === '右栏展开'
      await main.getByRole('button', { name: open ? '显示工作区' : '收起工作区' }).click()
      await expect(page.getByLabel('右侧工作区')).toHaveCount(open ? 1 : 0)
    }
    await expect(from).toHaveValue('1920')
    await expect(to).toHaveValue('1949')
    await expect(main.getByRole('button', { name: /出版年：1920–1949/ })).toBeVisible()
    await to.scrollIntoViewIfNeeded()
    await expect(to).toBeInViewport({ ratio: 1 })
    await capture(page, info, '向量筛选 · ' + state)
    const metrics = await Promise.all([from, to].map(input => input.evaluate(el => {
      return {
        overflow: el.scrollWidth - el.clientWidth,
        height: el.getBoundingClientRect().height,
        width: el.getBoundingClientRect().width,
      }
    })))
    const overflow = await main.evaluate(el => el.scrollWidth - el.clientWidth)
    const width = page.viewportSize()!.width
    const isbn = (await main.getByRole('textbox', { name: 'ISBN' }).boundingBox())!
    const year = (await from.boundingBox())!
    const offset = Math.abs(isbn.y - year.y)
    await info.attach(state + ' · 尺寸', {
      body: JSON.stringify({ width, metrics, overflow, offset }), contentType: 'application/json',
    })
    if (offset < Math.max(year.height, isbn.height)) expect.soft(offset).toBeLessThanOrEqual(1)
    for (const field of metrics) {
      expect.soft(field.height).toBe(40)
      expect.soft(field.width).toBeGreaterThanOrEqual(88)
      expect.soft(field.overflow).toBeLessThanOrEqual(1)
    }
    expect.soft(overflow).toBeLessThanOrEqual(1)
  }
})

test('全目 · 分栏筛选与列设置可达，关闭后保留选择和草稿', async ({ page }, info) => {
  const main = page.getByRole('main')
  const query = main.getByLabel('全文检索式')
  await query.fill('铁路')
  await query.press('Enter')
  await expect(main.getByRole('row').nth(1)).toContainText('铁路资料汇编')
  await expect(main.getByRole('status').filter({ hasText: '查询已应用' })).toHaveCount(0)
  await capture(page, info, '全文命中')
  const first = main.locator('[data-row-id="1"]')
  await first.locator('.title-cell').click({ button: 'right' })
  const menu = page.getByRole('menu', { name: '文献操作' })
  await expect(menu.getByRole('menuitem', { name: '修改元数据' })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(menu).toHaveCount(0)
  const action = main.getByRole('button', { name: '列与宽度设置' })
  await action.click()
  const columns = page.getByRole('dialog', { name: '列设置' })
  await expect(columns).toBeVisible()
  await expect(columns.getByRole('checkbox', { name: '题名' })).toBeDisabled()
  await page.keyboard.press('Escape')
  await expect(columns).toHaveCount(0)
  await expect(action).toBeFocused()

  const selected = main.locator('[data-row-id="1"]').getByRole('checkbox')
  await selected.check()
  await main.getByRole('button', { name: '其他筛选' }).click()
  await main.getByRole('textbox', { name: '出版年起' }).fill('1920')
  await main.getByRole('textbox', { name: '出版年止' }).fill('1949')
  await main.getByRole('button', { name: '显示工作区' }).click()
  await expect(main.getByRole('textbox', { name: '出版年止' })).toHaveValue('1949')
  expect(await main.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  await main.getByRole('button', { name: '收起工作区' }).click()
  await expect(selected).toBeChecked()
  await expect(query).toHaveValue('铁路')
  await expect(main.getByText('条件已修改，尚未应用')).toBeVisible()
})

test('兼容阅览 · 选书、标签菜单与命中浮窗边界', async ({ page }, info) => {
  const query = page.getByLabel('全文检索式')
  await query.fill('铁路 AND 地方经济')
  await query.press('Enter')
  await page.locator('tbody tr').first().locator('.hit-pages button').nth(1).click()
  const dock = page.getByLabel('右侧工作区')
  const popup = dock.getByRole('dialog', { name: '命中页导航' })
  await expect(popup.getByLabel('全部命中页').locator('[data-slot="button"]')).toHaveCount(21)
  await expect(popup.getByRole('button', { name: '下一处命中' })).toHaveCSS('height', '32px')
  const box = (await popup.boundingBox())!, bounds = (await dock.locator('.document-panel').boundingBox())!
  expect(box.y).toBeGreaterThanOrEqual(bounds.y)
  expect(box.y + box.height).toBeLessThanOrEqual(bounds.y + bounds.height + 1)
  expect(box.x + box.width).toBeLessThanOrEqual(bounds.x + bounds.width + 1)
  expect(await popup.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
  await capture(page, info, 'reader-floating')
  await popup.getByRole('button', { name: '隐藏命中导航' }).click()
  await dock.getByRole('tab').first().click({ button: 'right' })
  const menu = page.getByRole('menu', { name: '标签页菜单' })
  // IntersectionObserver rounds a fully visible menu down at fractional DPI.
  // Measure the required 16 CSS px clearance at all four edges (1 px rounding).
  await expect(menu).toBeVisible()
  await expect.poll(() => menu.evaluate(el => {
    const box = el.getBoundingClientRect()
    return Math.min(box.left, box.top, innerWidth - box.right, innerHeight - box.bottom)
  })).toBeGreaterThanOrEqual(15)
  await expect(menu.getByRole('menuitemcheckbox')).toHaveAttribute('aria-checked', 'false')
  await page.keyboard.press('Escape')
  await expect(menu).toBeHidden()
  await dock.getByRole('button', { name: '新建标签页', exact: true }).click()
  const search = dock.getByLabel('查找要打开的文献')
  await expect(search).toHaveCSS('height', '40px')
  await search.fill('演示 004')
  await expect(dock.locator('.newtab-book')).toHaveCount(1)
  await capture(page, info, 'reader-choose')
  await dock.locator('.newtab-book').click()
  await expect(dock.getByRole('tab', { name: /报刊剪辑/ })).toHaveAttribute('aria-selected', 'true')
})

test('跨页导航 · 滚动后切换主页面仍显示页头，阅览位置保留', async ({ page }, info) => {
  await page.getByLabel('全文检索式').fill('铁路')
  await page.getByRole('button', { name: '检索', exact: true }).click()
  await page.getByRole('button', { name: '显示工作区', exact: true }).click()
  const main = page.locator('.main-area')
  const reading = page.locator('.document-panel .document-text')
  await expect(reading).toBeVisible()
  await page.evaluate(() => document.fonts.ready.then(() => undefined))
  const pageField = page.getByLabel('文献扫描页', { exact: true })
  const initialPage = await pageField.inputValue()
  const scroll = await reading.evaluate(el => { el.scrollTop = 64; return el.scrollTop })
  const hit = main.locator('.hit-snippet').first()
  await hit.scrollIntoViewIfNeeded()
  await expect(hit).toBeInViewport()
  for (const [nav, heading] of [['文献管理', '导入文献'], ['任务历史', '任务历史'], ['库管理', '库管理'], ['设置', '设置']]) {
    await main.evaluate(el => { el.scrollTop = el.scrollHeight })
    await page.getByRole('button', { name: nav, exact: true }).click()
    const title = main.getByRole('heading', { name: heading, level: 1, exact: true })
    await expect(title).toBeVisible()
    await expect.poll(() => main.evaluate(el => el.scrollTop)).toBe(0)
    const rect = (await title.boundingBox())!
    expect(rect.y).toBeGreaterThanOrEqual(15)
    expect(rect.y + rect.height).toBeLessThan(page.viewportSize()!.height)
    expect(await main.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
    expect(await reading.evaluate(el => el.scrollTop)).toBe(scroll)
    await expect(pageField).toHaveValue(initialPage)
    if (nav === '文献管理') await capture(page, info, 'navigation-dock')
  }
})

test('内部帮助 · 使用工作台主题并保持提示清晰', async ({ page }, info) => {
  const primary = await themeColor(page.locator('body'), '--primary')
  const accent = await themeColor(page.locator('body'), '--accent')
  await page.goto('/help.html')
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('水渠（Redstart） · 帮助')
  const note = page.locator('.note')
  await expect(note).toHaveCSS('background-color', accent)
  await expect(note).toHaveCSS('border-left-color', primary)
  expect(contrast(await note.evaluate(el => getComputedStyle(el).color), accent)).toBeGreaterThanOrEqual(4.5)
  await capture(page, info, '内部帮助')
})
