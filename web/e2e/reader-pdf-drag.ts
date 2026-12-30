import { expect, type Locator, type Page, type TestInfo } from '@playwright/test'

interface SourceRequest {
  method: string
  range?: string
}

async function fittedFrame(viewport: Locator, expectedText: string) {
  const host = viewport.locator('.reader-pdf-page[aria-hidden="false"]')
  await expect(host.locator('.textLayer')).toBeVisible()
  await expect(host.locator('.textLayer')).toContainText(expectedText)
  await expect.poll(() => viewport.evaluate(element => {
    const canvas = element.querySelector('.reader-pdf-page[aria-hidden="false"] canvas')
    if (!canvas) return Infinity
    const style = getComputedStyle(element)
    const innerWidth = element.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight)
    return Math.abs(canvas.getBoundingClientRect().width - Math.max(160, innerWidth))
  })).toBeLessThan(2)
  return host.locator('canvas').evaluate(canvas => canvas.getBoundingClientRect().width)
}

async function observeSamePage(viewport: Locator, expectedText: string) {
  const finish = await viewport.evaluateHandle((element, expectedText) => {
    const host = element.querySelector('.reader-pdf-page')!
    const widths = new Set<number>()
    let frames = 0, hiddenFrames = 0, hiddenTransitions = 0, wrongTextFrames = 0, frameChanges = 0
    let previousCanvas: HTMLCanvasElement | null = null
    let previousCanvasWidth: number | undefined
    let raf = 0
    const observer = new MutationObserver(records => {
      hiddenTransitions += records.filter(record => record.oldValue === 'false').length
    })
    observer.observe(host, { attributes: true, attributeFilter: ['aria-hidden'], attributeOldValue: true })
    const sample = () => {
      frames++
      widths.add(element.clientWidth)
      const canvas = host.querySelector('canvas')
      if (!canvas || host.getAttribute('aria-hidden') !== 'false' || getComputedStyle(canvas).visibility === 'hidden') hiddenFrames++
      else if (!host.querySelector('.textLayer')?.textContent?.includes(expectedText)) wrongTextFrames++
      if (frames > 1 && (canvas !== previousCanvas || canvas?.width !== previousCanvasWidth)) frameChanges++
      previousCanvas = canvas
      previousCanvasWidth = canvas?.width
      raf = requestAnimationFrame(sample)
    }
    sample()
    return () => {
      cancelAnimationFrame(raf)
      observer.disconnect()
      return { frames, hiddenFrames, hiddenTransitions, wrongTextFrames, frameChanges, viewportWidths: [...widths] }
    }
  }, expectedText)
  return async () => {
    try { return await finish.evaluate(stop => stop()) }
    finally { await finish.dispose() }
  }
}

async function dragProofSplit(page: Page, splitter: Locator, offsets: number[], midDrag?: () => Promise<void>) {
  await expect(splitter).toBeVisible()
  const box = (await splitter.boundingBox())!
  expect(box.height).toBeGreaterThan(box.width)
  const x = box.x + box.width / 2, y = box.y + box.height / 2
  await page.mouse.move(x, y)
  await page.mouse.down()
  try {
    for (const [index, offset] of offsets.entries()) {
      await page.mouse.move(x + offset, y)
      await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => resolve())))
      if (index === 2) await midDrag?.()
    }
  } finally { await page.mouse.up() }
}

export async function verifyProofPdfResize(
  page: Page,
  session: Locator,
  testInfo: TestInfo,
  expected: { firstPdf: string; nextPdf: string; nextOcr: string; nextPhysical: number },
  requests: () => SourceRequest[],
) {
  const viewport = session.getByLabel('只读 PDF 原件', { exact: true })
  const editor = session.getByLabel('正文校对编辑器', { exact: true })
  const scan = session.getByLabel('扫描页序号', { exact: true })
  const splitter = session.getByLabel('调整校对对照比例', { exact: true })
  const next = session.getByRole('button', { name: '下一页', exact: true })
  const draft = '拖宽校对栏时保留未提交草稿𠮷'
  const sourceInfo = session.getByRole('button', { name: '原件信息', exact: true })
  if (await sourceInfo.getAttribute('aria-expanded') === 'false') await sourceInfo.click()
  await editor.fill(draft)
  const initialWidth = await fittedFrame(viewport, expected.firstPdf)
  await expect(scan).toHaveValue('1')
  const initialRequests = [...requests()]
  const stop = await observeSamePage(viewport, expected.firstPdf)
  let settledWidth: number
  let samePage: Awaited<ReturnType<typeof stop>>
  try {
    await dragProofSplit(page, splitter, [12, 24, 36, 48, 60, 72, 84, 96])
    settledWidth = await fittedFrame(viewport, expected.firstPdf)
    await viewport.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => resolve())))
  } finally { samePage = await stop() }
  await expect(editor).toHaveText(draft)
  await expect(scan).toHaveValue('1')
  const afterSamePage = [...requests()]

  // Dispatch the ordinary navigation button without releasing the held pointer.
  await dragProofSplit(page, splitter, [-12, -24, -36, -48, -60, -72], () => next.evaluate((button: HTMLButtonElement) => button.click()))
  await expect(scan).toHaveValue('2')
  await expect(editor).toContainText(expected.nextOcr)
  await expect(session.getByRole('region', { name: '原件页与文件名', exact: true })).toContainText(`原件页 ${expected.nextPhysical} ·`)
  const nextWidth = await fittedFrame(viewport, expected.nextPdf)
  const afterFlip = [...requests()]

  // The draft is still recoverable after the page flip. Its text was never committed.
  await session.getByRole('button', { name: '上一页', exact: true }).click()
  await expect(scan).toHaveValue('1')
  await expect(editor).toHaveText(draft)
  await expect(session.getByText('已恢复本标签草稿，尚未提交正文', { exact: true })).toBeVisible()
  await fittedFrame(viewport, expected.firstPdf)
  const report = { initialWidth, settledWidth, nextWidth, samePage, requests: { initial: initialRequests, samePage: afterSamePage, flip: afterFlip, return: requests() } }
  await testInfo.attach('proof-pdf-resize', { body: JSON.stringify(report, null, 2), contentType: 'application/json' })

  expect(samePage.viewportWidths.length, 'Multiple actual splitter widths were observed').toBeGreaterThan(3)
  expect(settledWidth).toBeGreaterThan(initialWidth + 40)
  expect(nextWidth).toBeLessThan(settledWidth - 20)
  const bootstrap = initialRequests.find(request => request.method === 'GET' && request.range?.startsWith('bytes=0-'))
  expect(bootstrap, 'The initial PDF used a bootstrap byte range').toBeDefined()
  expect(initialRequests.filter(request => request.method === 'HEAD')).toHaveLength(1)
  expect(requests().filter(request => request.method === 'HEAD')).toHaveLength(1)
  expect(requests().filter(request => request.method === 'GET' && request.range === bootstrap?.range)).toHaveLength(1)
  expect(samePage.hiddenTransitions, 'Dragging a pane never hides its current PDF frame').toBe(0)
  expect(samePage.hiddenFrames).toBe(0)
  expect(samePage.wrongTextFrames).toBe(0)
  expect(samePage.frameChanges, 'Only the settled width replaces the visible frame').toBe(1)
}
