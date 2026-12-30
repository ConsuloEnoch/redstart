import { expect, test, type Locator, type Page, type TestInfo } from '@playwright/test'
import { installReaderLibrary } from '../e2e/reader-fixture'

const book = { title: '江岸行记 · 渡口与市集', author: '合成编者', keyword: '渡船' }
const pages = [
  [
    '# 江岸行记',
    '清晨从东门出发，沿堤向北。雨才停，石板的接缝里还积着水。城外的河在这里转了一个弯，岸边便多出一片平地。',
    '## 一　沿堤北行',
    '路旁有家茶铺，檐下挂着两盏纸灯。店主把竹凳搬到门外，指给我们看对岸新修的栈桥。桥脚系着三只木船，船上的人正把一袋袋新米送上岸。',
    '堤上每隔一段便立着刻度石。最旧的一块已磨去半边，石背还能辨出两行小字。我们用薄纸拓下字样，夹在随身的笔记簿里。',
    '## 二　河道与街巷',
    '从堤顶望去，老街与河道平行。巷口通到水边，各家铺面后门临河。运货的小车从巷子里出来，沿着缓坡一路下到码头。',
    '> 从东门至北埠，沿途共有三处下河的石阶。第二处最宽，清早运来的米袋大多在此上岸。',
  ].join('\n\n'),
  '北埠的渡船\n\n渡船每天清早从北埠开往南岸。船工解开缆绳时，沿街的米铺才卸下门板。一位挑着两筐青菜的老人最后上船，收起扁担，坐在船头。\n\n河心的水流很急。船工先向上游撑出一段，再顺水斜行，抵岸时恰好停在石阶旁。\n\n岸上有一间小小的候船室，墙上贴着手写的价目。来往的行客多是附近村民，逢集时，早班常要多走一趟。',
  '南岸的早市\n\n渡船靠了岸，提篮的客人沿石阶走上去。早市设在堤后的长街，街口卖鱼，向里是菜摊和竹器铺。\n\n临街的木棚将摊位连成一排。赶集的人从东头进，到西头便能看见一座石桥，过桥就是通往邻村的小路。',
  '午后归程\n\n渡船又从芦苇丛后露出白帆。此时集市已散，只剩收拾竹篓的摊主和几个等船回城的人。\n\n回到东门时，天边还有一层浅浅的霞光。',
]

test.beforeEach(async ({ page }) => {
  await installReaderLibrary(page, book)
  await page.route('**/qa-reader-source.txt', route => route.fulfill({
    contentType: 'text/plain; charset=utf-8', body: pages.join('\f'),
  }))
  await page.goto('/')
  await expect(page.locator('tbody tr').first()).toContainText(book.title)
  await page.evaluate(({ pages, keyword }) => {
    const { state } = (window as any).__readerQa
    pages.forEach((text, index) => { state.pages[index + 1].text = text })
    state.labels = [{ scanPageNo: 1, label: '17' }, { scanPageNo: 2, label: '18' }]
    state.proofMappings = { 2: [{ fileId: 3, sourcePageNo: 2, role: 'body' }] }
    state.outline = ['江岸行记', '沿堤北行', '河道与街巷', '北埠的渡船', '南岸的早市', '午后归程'].map((title, i) => {
      const child = i === 1 || i === 2
      const pageNo = Math.max(1, i - 1)
      return { id: i + 1, title, kind: 'outline', parentId: child ? 1 : null, order: i + 1,
        level: child ? 2 : 1, pageId: pageNo, pageNo, pageLabel: pageNo <= 2 ? String(16 + pageNo) : null }
    })
    state.hitUnits = pages.slice(1).map((text, index) => {
      const pageNo = index + 2, from = text.indexOf('\n\n') + 2, to = text.indexOf('\n\n', from)
      const start = text.indexOf(keyword, from), end = start + keyword.length
      return {
        id: 'hit-' + pageNo, pageNo, pageId: pageNo, pageUuid: 'page-' + pageNo, textVersion: '1'.padStart(64, '0'),
        from, to, number: 1, path: [text.slice(0, from - 2)], kind: 'paragraph', count: 1, terms: { [keyword]: 1 },
        range: { start, end }, snippet: text.slice(from, to),
        segments: [{ text: text.slice(from, start), hit: false }, { text: keyword, hit: true }, { text: text.slice(end, to), hit: false }],
      }
    })
    const exact = '沿街的米铺', start = pages[1]!.indexOf(exact)
    state.marks[2] = [{ id: 'note', pageId: 2, textVersion: '1'.padStart(64, '0'), kind: 'highlight', note: '', status: 'resolved',
      ranges: [{ start, end: start + exact.length }], exact, prefix: '缆绳时，', suffix: '才卸下门板' }]
  }, { pages, keyword: book.keyword })
})

const button = (parent: Locator | Page, name: string) => parent.getByRole('button', { name, exact: true })

async function checkReader(session: Locator) {
  await expect(session.locator('.reader-workspace-body')).toBeVisible()
  const metrics = await session.evaluate(root => {
    const toolbar = root.querySelector('.reader-toolbar')!
    const controls = Array.from(toolbar.querySelectorAll<HTMLElement>('[data-size], [data-slot="input"]'))
    const containers = [root, toolbar, ...root.querySelectorAll('.reader-main-content, .reader-navigation, .reader-current-label, .reader-mode-row')]
    return {
      overflow: containers.filter(el => el.scrollWidth - el.clientWidth > 1).map(el => el.className),
      controls: controls.filter(el => el.offsetHeight !== 32 || getComputedStyle(el).fontSize !== '14px').map(el => el.outerHTML),
      body: root.querySelector('.reader-main-content')!.getBoundingClientRect().height,
    }
  })
  expect(metrics.overflow).toEqual([])
  expect(metrics.controls).toEqual([])
  expect(metrics.body).toBeGreaterThan(96)
}

async function capture(page: Page, info: TestInfo, name: string) {
  await page.mouse.move(0, 0)
  await page.evaluate(() => document.fonts.ready.then(() => undefined))
  await expect(page.getByRole('tooltip')).toHaveCount(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(1)
  await info.attach(name, { body: await page.screenshot({ path: info.outputPath(name + '.png'), animations: 'disabled' }), contentType: 'image/png' })
}

async function openReader(page: Page) {
  await button(page, '显示工作区').click()
  const session = page.locator('.reader-session:visible').first()
  await expect(session.locator('.reader-markdown-preview')).toContainText('沿堤北行')
  await expect(button(session, '正文')).toHaveAttribute('aria-pressed', 'true')
  return session
}

test('侧栏与目录 · 工具栏密度、标题层级和编号预览', async ({ page }, info) => {
  const session = await openReader(page)
  await checkReader(session)
  expect((await session.locator('.reader-toolbar').boundingBox())!.height).toBeLessThanOrEqual(130)
  await capture(page, info, 'reader-side')
  await button(page, '展开阅览工作区').click()
  await button(session, '目录与标记').click()
  await button(session, '折叠江岸行记').click()
  await expect(session.getByRole('treeitem', { name: /^沿堤北行/ })).toBeHidden()
  await button(session, '展开江岸行记').click()
  await expect(session.getByRole('treeitem', { name: /^沿堤北行/ })).toHaveAttribute('aria-level', '2')
  await checkReader(session)
  const heading = session.locator('.reader-markdown-preview h1')
  await expect(heading).toHaveCSS('font-weight', '600')
  expect(await heading.evaluate(el => getComputedStyle(el).fontFamily)).toContain('Noto Serif SC')
  await expect(page.locator('.reader-dockview .dv-tabs-and-actions-container').first()).toHaveCSS('height', '40px')
  await capture(page, info, 'reader-outline')
  await session.getByRole('tab', { name: '页码', exact: true }).click()
  const field = session.getByLabel('原书页码', { exact: true })
  await expect(field).toHaveValue('17')
  await expect(field).toHaveCSS('font-size', '16px')
  await expect(field).toHaveCSS('height', '32px')
  await checkReader(session)
  await button(session, '编号操作').click()
  await page.getByRole('menuitem', { name: '连续编号…', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '连续编号', exact: true })
  await dialog.getByLabel('对应原书页码', { exact: true }).fill('17')
  await button(dialog, '预览编号').click()
  await expect(button(dialog, '确认保存 2 页')).toBeEnabled()
  await expect(dialog.locator('[data-slot="table"]')).toContainText('新增')
  const rect = (await dialog.boundingBox())!
  expect(rect.width).toBe(672)
  expect(rect.y).toBeGreaterThanOrEqual(15)
  expect(rect.y + rect.height).toBeLessThanOrEqual(page.viewportSize()!.height - 15)
  await dialog.locator('.reader-numbering-content').evaluate(el => { el.scrollTop = el.scrollHeight })
  await expect(dialog.getByRole('heading', { name: '连续编号', exact: true })).toBeInViewport({ ratio: 1 })
  await expect(button(dialog, '确认保存 2 页')).toBeInViewport({ ratio: 1 })
  await capture(page, info, 'reader-numbering')
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  expect(await page.evaluate(() => (window as any).__readerQa.state.labels)).toHaveLength(2)
})

test('校对与放弃草稿 · 对照分栏、焦点保护和未提交内容', async ({ page }, info) => {
  const session = await openReader(page)
  await button(page, '展开阅览工作区').click()
  await button(session, '下一页').click()
  await expect(session.locator('.reader-text-context')).toContainText('北埠的渡船')
  await button(session, '校对').click()
  await expect(button(session, '校对')).toHaveAttribute('aria-pressed', 'true')
  const editor = session.getByLabel('正文校对编辑器', { exact: true })
  await expect(session.locator('.reader-source-pane')).toContainText('北埠的渡船')
  await expect(button(session, '原件信息')).toHaveAttribute('aria-expanded', 'false')
  await editor.press('Control+Home')
  await page.keyboard.insertText('一　')
  await expect(session).toContainText('草稿已保存，尚未提交正文')
  await checkReader(session)
  const original = (await session.locator('.reader-source-pane .cm-content').boundingBox())!
  const editing = (await editor.boundingBox())!
  if (editing.x > original.x + 1) expect(Math.abs(original.y - editing.y)).toBeLessThanOrEqual(1)
  else expect(editing.y).toBeGreaterThan(original.y + 32)
  await capture(page, info, 'reader-proof')
  await button(session, '放弃本页草稿').click()
  const dialog = page.getByRole('alertdialog', { name: '放弃本页草稿？' })
  await expect(button(dialog, '继续编辑')).toBeFocused()
  for (const label of ['继续编辑', '放弃草稿']) {
    const action = button(dialog, label)
    await expect(action).toHaveCSS('height', '40px')
    await expect(action).toHaveCSS('font-family', /Noto Sans SC/)
  }
  expect((await dialog.boundingBox())!.width).toBe(512)
  await capture(page, info, 'reader-discard')
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  await expect(editor).toContainText('一　北埠的渡船')
  expect(await page.evaluate(() => (window as any).__readerQa.state.pages[2].text)).toBe(pages[1])
})

test('命中导航 · 宽窄切换、滚动边界与独立标色', async ({ page }, info) => {
  const query = page.getByLabel('全文检索式')
  await query.fill(book.keyword)
  await query.press('Enter')
  await button(page, '打开扫描 2').click()
  const session = page.locator('.reader-session:visible').first()
  const dock = session.getByRole('region', { name: '文献命中导航', exact: true })
  await button(dock, '展开命中段落列表').click()
  const list = dock.getByLabel('章节与段落命中')
  await expect(list).toHaveAttribute('data-total', '3')
  const layout = session.locator('.reader-hit-layout')
  for (const expanded of [false, true]) {
    if (expanded) await button(page, '展开阅览工作区').click()
    await expect.poll(async () => layout.evaluate(el => el.dataset.side === String(el.clientWidth >= 800))).toBe(true)
    await checkReader(session)
    const body = (await session.locator('.reader-text-context').boundingBox())!, rail = (await dock.boundingBox())!
    expect(body.height).toBeGreaterThanOrEqual(64)
    expect(rail.width).toBeGreaterThanOrEqual(223)
    expect(rail.y + rail.height <= body.y + 1 || rail.x + rail.width <= body.x + 1).toBe(true)
    await expect(session.locator('.reader-hit-split')).toHaveCSS('overflow', 'clip')
  }
  const hit = session.locator('.reader-text-context .reader-search-hit').first()
  const personal = session.locator('.reader-text-context .reader-annotation-highlight').first()
  await expect(hit).toContainText(book.keyword)
  await expect(personal).toContainText('沿街的米铺')
  expect(await hit.evaluate(el => getComputedStyle(el).backgroundColor))
    .not.toBe(await personal.evaluate(el => getComputedStyle(el).backgroundColor))
  await capture(page, info, 'reader-hits')
  await list.locator('.hit-section-button').nth(1).click()
  await expect(session.getByLabel('扫描页序号', { exact: true })).toHaveValue('3')
  await expect(session.locator('.reader-text-context')).toContainText('南岸的早市')
  await list.hover()
  await page.mouse.wheel(0, 10000)
  expect(await session.evaluate(el => el.scrollTop)).toBe(0)
})
