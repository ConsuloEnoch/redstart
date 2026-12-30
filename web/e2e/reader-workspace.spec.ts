import { expect, test, type Locator, type Page } from '@playwright/test'
import { installReaderLibrary } from './reader-fixture'
import { createHash } from 'node:crypto'
import { verifyProofPdfResize } from './reader-pdf-drag'
import { headinglessMarkdown, installMarkdownProbe, markdownStart, markdownTarget, measureMarkdownScroll, selectMarkdownAcrossWindow, selectMarkdownEndpoints, type MarkdownProbe } from './reader-long-markdown'

interface PdfNetworkSample {
  method: string
  range?: string
  status: number
  contentRange?: string
  contentLength: number
}
const pdfNetwork = new WeakMap<Page, PdfNetworkSample[]>()

function syntheticPdf() {
  const stream = (text: string) => 'BT /F1 18 Tf 32 160 Td (' + text + ') Tj ET'
  const paddingBytes = 4 * 1024 * 1024
  const objects = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Kids [3 0 R 5 0 R] /Count 2 >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 240] /Resources << /Font << /F1 7 0 R >> >> /Contents 4 0 R >>',
    '<< /Length ' + stream('Synthetic source page one').length + ' >>\nstream\n' + stream('Synthetic source page one') + '\nendstream',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 240] /Resources << /Font << /F1 7 0 R >> >> /Contents 6 0 R >>',
    '<< /Length ' + stream('Synthetic source page two').length + ' >>\nstream\n' + stream('Synthetic source page two') + '\nendstream',
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
    // Legal unreferenced data makes this a multi-chunk file without changing
    // the two visible pages; the reader must actually exercise byte ranges.
    '<< /Length ' + paddingBytes + ' >>\nstream\n' + 'x'.repeat(paddingBytes) + '\nendstream',
  ]
  let text = '%PDF-1.4\n', offsets = [0]
  objects.forEach((value, index) => { offsets.push(Buffer.byteLength(text)); text += String(index + 1) + ' 0 obj\n' + value + '\nendobj\n' })
  const xref = Buffer.byteLength(text)
  text += 'xref\n0 ' + offsets.length + '\n0000000000 65535 f \n'
  text += offsets.slice(1).map(offset => String(offset).padStart(10, '0') + ' 00000 n \n').join('')
  text += 'trailer\n<< /Size ' + offsets.length + ' /Root 1 0 R >>\nstartxref\n' + xref + '\n%%EOF\n'
  return Buffer.from(text)
}

// This browser fixture is an isolated in-memory library, never a real library
// or provider. The production Dockview, editor, parser and controls are used.
test.beforeEach(async ({ page }) => {
  pdfNetwork.set(page, [])
  await installReaderLibrary(page)
  const pdfBytes = syntheticPdf(), pdfEtag = '"' + createHash('sha256').update(pdfBytes).digest('hex') + '"'
  await page.route('**/qa-reader-source.pdf', async route => {
    const request = route.request(), method = request.method(), range = request.headers().range
    const headers: Record<string, string> = { 'Content-Type': 'application/pdf', 'Content-Length': String(pdfBytes.length),
      'Accept-Ranges': 'bytes', ETag: pdfEtag, 'Cache-Control': 'private, no-cache' }
    const record = (status: number, length: number, contentRange?: string) => pdfNetwork.get(page)!.push({ method, range, status, contentLength: length, contentRange })
    if (method === 'HEAD') { record(200, pdfBytes.length); await route.fulfill({ status: 200, headers, body: '' }); return }
    if (request.headers()['if-match'] && request.headers()['if-match'] !== pdfEtag) {
      headers['Content-Length'] = '0'; record(412, 0); await route.fulfill({ status: 412, headers, body: '' }); return
    }
    if (range && (!request.headers()['if-range'] || request.headers()['if-range'] === pdfEtag)) {
      const match = /^bytes=(\d+)-(\d*)$/.exec(range)
      const start = match ? Number(match[1]) : -1, end = match?.[2] ? Math.min(pdfBytes.length - 1, Number(match[2])) : pdfBytes.length - 1
      if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 0 || start >= pdfBytes.length || end < start) {
        headers['Content-Range'] = 'bytes */' + pdfBytes.length; headers['Content-Length'] = '0'
        record(416, 0, headers['Content-Range']); await route.fulfill({ status: 416, headers, body: '' }); return
      }
      const body = pdfBytes.subarray(start, end + 1)
      headers['Content-Length'] = String(body.length); headers['Content-Range'] = 'bytes ' + start + '-' + end + '/' + pdfBytes.length
      record(206, body.length, headers['Content-Range']); await route.fulfill({ status: 206, headers, body }); return
    }
    record(200, pdfBytes.length); await route.fulfill({ status: 200, headers, body: pdfBytes })
  })
  await page.route('**/qa-reader-source.md', route => route.fulfill({ status: 200, contentType: 'text/plain; charset=utf-8',
    body: '# 合成 Markdown 原件\n\n原件显示保持只读。\f原件第二页\f原件第三页\f原件第四页' }))
  await page.route('**/qa-reader-source.txt', route => route.fulfill({ status: 200, contentType: 'text/plain; charset=utf-8',
    body: '合成 TXT 原件，保留原始内容。\f原件第二页' }))
  await page.route(/qa-reader-source\.(png|jpg)$/, async route => {
    const jpeg = route.request().url().endsWith('.jpg')
    const data = await page.evaluate(format => { const canvas = document.createElement('canvas'); canvas.width = 160; canvas.height = 100
      const context = canvas.getContext('2d')!; context.fillStyle = '#e2e8f0'; context.fillRect(0, 0, 160, 100)
      context.fillStyle = '#0f172a'; context.fillText('Synthetic image', 16, 50); return canvas.toDataURL(format).split(',')[1]!
    }, jpeg ? 'image/jpeg' : 'image/png')
    await route.fulfill({ status: 200, contentType: jpeg ? 'image/jpeg' : 'image/png', body: Buffer.from(data, 'base64') })
  })
  await page.goto('/')
  await expect(page.locator('tbody tr').first()).toContainText('合成 Markdown 史料')
})

test('命中导航停靠在阅读区域外，窄栏和展开工作区均不覆盖正文', async ({ page }) => {
  await page.getByLabel('全文检索式').fill('正式')
  await page.getByLabel('全文检索式').press('Enter')
  await page.getByRole('button', { name: '打开扫描 2', exact: true }).click()
  const session = page.locator('.reader-session:visible').first()
  const dock = session.getByRole('region', { name: '文献命中导航', exact: true })
  await expect(dock).toBeVisible()
  await expect(dock).toContainText('本书 3 个命中页')
  await expect(session.locator('.reader-text-context')).toContainText('正式第二页')
  await expect(page.getByRole('dialog', { name: '命中页导航' })).toHaveCount(0)
  await dock.getByRole('button', { name: '展开命中段落列表', exact: true }).click()
  await expect(dock.getByLabel('章节与段落命中')).toContainText('正式第三页')
  await expect(dock.getByRole('button',{name:'页码列表',exact:true})).toHaveCount(0)
  for (const expanded of [false, true]) {
    if (expanded) await page.getByRole('button', { name: '展开阅览工作区', exact: true }).click()
    const navigation = await dock.boundingBox(), body = await session.locator('.reader-text-context').boundingBox()
    expect(navigation && body).toBeTruthy()
    const overlap = Math.max(0, Math.min(navigation!.x + navigation!.width, body!.x + body!.width) - Math.max(navigation!.x, body!.x)) *
      Math.max(0, Math.min(navigation!.y + navigation!.height, body!.y + body!.height) - Math.max(navigation!.y, body!.y))
    expect(overlap).toBeLessThanOrEqual(1)
  }
  const resize = session.getByRole('separator', { name:'调整命中栏宽度', exact:true })
  let savedWidth: number | undefined
  if (await session.locator('.reader-hit-layout').getAttribute('data-side') === 'true') {
    await expect(resize).toBeVisible()
    const beforeWidth=(await dock.boundingBox())!.width
    const handle=(await resize.boundingBox())!
    await page.mouse.move(handle.x+handle.width/2,handle.y+handle.height/2)
    await page.mouse.down()
    await page.mouse.move(handle.x+handle.width/2+96,handle.y+handle.height/2,{steps:8})
    await page.mouse.up()
    await expect.poll(async()=>Math.round((await dock.boundingBox())!.width)).toBeGreaterThan(Math.round(beforeWidth)+64)
    await resize.focus()
    await page.keyboard.press('ArrowRight')
    savedWidth=(await dock.boundingBox())!.width
  } else {
    await expect(resize).toHaveCount(0)
    const navigation=(await dock.boundingBox())!, body=(await session.locator('.reader-text-context').boundingBox())!
    expect(navigation.y+navigation.height).toBeLessThanOrEqual(body.y+1)
  }
  await expect(session.locator('.reader-text-context')).toContainText('正式第二页')
  await dock.getByRole('button',{name:/定位扫描 3第3章命中段落/}).click()
  await expect(session.getByLabel('扫描页序号', { exact: true })).toHaveValue('3')
  await expect(dock).toContainText('当前 2 / 3')
  await dock.getByRole('button', { name: '隐藏检索导航', exact: true }).click()
  const restore = session.getByRole('button', { name: '显示检索导航', exact: true })
  await expect(dock).toBeHidden()
  await expect(restore).toBeFocused()
  await restore.click()
  await expect(dock).toContainText('当前 2 / 3')
  await expect(dock.getByRole('button', { name: '收起命中段落列表', exact: true })).toBeFocused()
  if (savedWidth !== undefined) await expect.poll(async()=>Math.round((await dock.boundingBox())!.width)).toBeCloseTo(Math.round(savedWidth!),-1)
  await page.screenshot({ path: test.info().outputPath('docked-hit-navigation.png') })
})

test('章节段落可精确跳转且不以高亮段数冒充词次',async({page})=>{
  await page.getByLabel('全文检索式').fill('正式');await page.getByLabel('全文检索式').press('Enter')
  await page.getByRole('button',{name:'打开扫描 2',exact:true}).click()
  const pane=page.locator('.reader-session:visible').first()
  const dock=pane.getByRole('region',{name:'文献命中导航',exact:true})
  await dock.getByRole('button',{name:'展开命中段落列表',exact:true}).click()
  await expect(dock.getByLabel('章节与段落命中')).toHaveAttribute('data-total','3')
  await dock.getByRole('button',{name:/定位扫描 3第3章命中段落/}).click()
  await expect(pane.getByLabel('扫描页序号',{exact:true})).toHaveValue('3')
  await expect(pane.locator('.reader-text-context')).toContainText('正式第三页')
  await expect(dock.getByLabel('段内逐处定位')).toContainText('本段 1 / 1 次')
  await page.screenshot({path:test.info().outputPath('section-hit-navigation.png')})
})

test('命中定位和滚轮保留阅读工具栏及外层滚动边界',async({page},info)=>{
  await page.evaluate(()=>{
    const {state}=(window as any).__readerQa
    state.pages[4].text='长正文边界合成材料。\n\n'.repeat(1000)+'正式末尾定位。'
    state.formats={4:'markdown'}
  })
  await page.getByLabel('全文检索式').fill('正式');await page.getByLabel('全文检索式').press('Enter')
  await page.getByRole('button',{name:'打开扫描 4',exact:true}).click()
  await page.getByRole('button',{name:'展开阅览工作区',exact:true}).click()
  const pane=page.locator('.reader-session:visible').first()
  await expect(pane.locator('.reader-text-context .reader-search-hit').last()).toBeInViewport()
  const geometry=()=>pane.evaluate(element=>{
    const top=element.getBoundingClientRect().top
    const toolbar=element.querySelector('.reader-toolbar')!.getBoundingClientRect()
    const scrollers=[]
    for(let parent=element as HTMLElement|null;parent;parent=parent.parentElement)
      if(parent.scrollTop)scrollers.push({className:parent.className,top:parent.scrollTop})
    return {top,toolbarTop:toolbar.top,scrollers}
  })
  const before=await geometry()
  await info.attach('initial-boundary',{body:JSON.stringify(before),contentType:'application/json'})
  expect(before.toolbarTop).toBeGreaterThanOrEqual(before.top-1)
  expect(before.scrollers).toEqual([])
  const body=pane.locator('.reader-text-context .reader-markdown-preview');await body.hover();await page.mouse.wheel(0,100_000)
  await page.waitForTimeout(120)
  const after=await geometry()
  expect(after.scrollers).toEqual([])
  expect(after.toolbarTop).toBeGreaterThanOrEqual(after.top-1)
})

test('双击结果携带连续命中导航且长列表保持紧凑和独立高亮',async({page},info)=>{
  await page.evaluate(()=>{
    const {state}=(window as any).__readerQa
    const paragraphs=Array.from({length:260},(_,index)=>`标注正文。正式第${index+1}个连续片段。`)
    state.pages[2].text=paragraphs.join('\n\n')
    let offset=0
    state.hitUnits=paragraphs.map((text,index)=>{
      const start=offset;offset+=text.length+2
      return {id:'continuous-'+index,pageNo:2,pageId:2,pageUuid:'page-2',textVersion:'1'.padStart(64,'0'),from:start,to:start+text.length,number:index+1,path:[`第${index+1}节`],kind:'paragraph',count:1,terms:{正式:1},range:{start:start+5,end:start+7},snippet:text,segments:[{text:text.slice(0,5),hit:false},{text:'正式',hit:true},{text:text.slice(7),hit:false}]}
    })
    state.marks[2]=[{id:'personal-yellow',pageId:2,textVersion:'1'.padStart(64,'0'),kind:'highlight',note:'',status:'resolved',ranges:[{start:0,end:2}],exact:'标注',prefix:'',suffix:'正文。'}]
  })
  await page.getByLabel('全文检索式').fill('正式');await page.getByLabel('全文检索式').press('Enter')
  await page.locator('tbody tr').first().locator('.title-cell').dblclick()
  const pane=page.locator('.reader-session:visible').first(),dock=pane.getByRole('region',{name:'文献命中导航',exact:true})
  const list=dock.getByLabel('章节与段落命中')
  await expect(list).toHaveAttribute('data-loaded','260')
  await expect(list).toHaveAttribute('data-total','260')
  await expect(dock.getByRole('button',{name:'页码列表',exact:true})).toHaveCount(0)
  await expect(list.locator('footer')).toHaveCount(0)
  const first=list.locator('.hit-section-button').first()
  expect(await first.evaluate(element=>({font:getComputedStyle(element).fontSize,line:getComputedStyle(element).lineHeight,weight:getComputedStyle(element).fontWeight}))).toEqual({font:'12px',line:'18px',weight:'400'})
  expect(await list.locator('.hit-section-button').count()).toBeLessThan(60)
  const search=pane.locator('.reader-text-context .reader-search-hit').first(),mark=pane.locator('.reader-text-context .reader-annotation-highlight').first()
  await expect(mark).toContainText('标注')
  expect(await search.evaluate(element=>getComputedStyle(element).backgroundColor)).not.toBe(await mark.evaluate(element=>getComputedStyle(element).backgroundColor))
  await list.evaluate(element=>{element.scrollTop=element.scrollHeight})
  const last=list.getByRole('button',{name:/第260节命中段落$/})
  await expect(last).toBeVisible()
  await last.click()
  await expect(pane.locator('.reader-text-context .cm-content')).toContainText('正式第260个连续片段')
  await expect(pane.getByLabel('扫描页序号',{exact:true})).toHaveValue('2')
  await list.hover();await page.mouse.wheel(0,100_000)
  const boundary=await pane.evaluate(element=>({top:element.getBoundingClientRect().top,toolbar:element.querySelector('.reader-toolbar')!.getBoundingClientRect().top,outerScroll:(element as HTMLElement).scrollTop}))
  expect(boundary.outerScroll).toBe(0);expect(boundary.toolbar).toBeGreaterThanOrEqual(boundary.top-1)
  await info.attach('compact-boundary',{body:JSON.stringify(boundary),contentType:'application/json'})
  await page.screenshot({path:info.outputPath('compact-continuous-navigation.png')})
})

async function openReader(page: Page, expanded = false) {
  await page.getByRole('button', { name: '显示工作区', exact: true }).click()
  await expect(page.locator('.reader-session:visible .reader-markdown-preview')).toContainText('乙𠮷')
  if (expanded) await page.getByRole('button', { name: '展开阅览工作区', exact: true }).click()
  return page.locator('.reader-session:visible').first()
}
const bodyText = (session: Locator) => session.locator('.reader-text-context .reader-text-kernel')
const originalText = (session: Locator) => session.locator('.reader-source-pane .reader-text-kernel:visible')
const sourceEditor = (session: Locator) => bodyText(session).locator('.cm-content[contenteditable=true]')

async function selectVisibleText(container: Locator, needle: string) {
  await container.focus()
  await container.evaluate((element, text) => {
    const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT)
    let node: Node | null
    while ((node = walker.nextNode())) {
      const at = (node.textContent || '').indexOf(text)
      if (at < 0) continue
      const range = document.createRange(); range.setStart(node, at); range.setEnd(node, at + text.length)
      const selection = window.getSelection(); selection?.removeAllRanges(); selection?.addRange(range)
      element.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }))
      element.dispatchEvent(new KeyboardEvent('keyup', { bubbles: true, key: 'Shift' }))
      return
    }
    throw new Error('Cannot select visible synthetic text: ' + text)
  }, needle)
  // Native selectionchange is delivered after the current browser turn.
  await container.page().waitForTimeout(50)
}

test('自动草稿、手动保存、上一版恢复与重启草稿恢复', async ({ page }, testInfo) => {
  const session = await openReader(page, true)
  await session.getByRole('button', { name: '校对', exact: true }).click()
  await expect(sourceEditor(session)).toBeVisible()
  await expect(sourceEditor(session)).toHaveAttribute('aria-label', '正文校对编辑器')
  await sourceEditor(session).fill('逐字校对草稿𠮷，尚未提交。')
  await expect(session).toContainText('草稿已保存，尚未提交正文')
  expect(await page.evaluate(() => (window as any).__readerQa.state.pages[1].text)).toContain('# 合成章节')
  await session.getByRole('button', { name: '保存正文', exact: true }).click()
  await expect(session).toContainText('正文已保存')
  expect(await page.evaluate(() => (window as any).__readerQa.state.pages[1].text)).toBe('逐字校对草稿𠮷，尚未提交。')
  await session.getByRole('button', { name: '上一版本', exact: true }).click()
  await expect(page.getByRole('dialog', { name: '上一版本', exact: true })).toContainText('合成章节')
  await page.getByRole('button', { name: '恢复此版本', exact: true }).click()
  await expect(session).toContainText('上一版本已恢复')
  await sourceEditor(session).fill('恢复后继续校对，需要重启恢复的合成草稿。')
  await expect(session).toContainText('草稿已保存，尚未提交正文')
  await expect.poll(() => page.evaluate(() => JSON.parse(localStorage.getItem('reader-qa-workspace') || '{}').layout?.version)).toBe(2)
  await page.reload()
  const restored = page.locator('.reader-session:visible').first()
  await expect(restored.getByRole('button', { name: /^恢复 合成草稿/ })).toBeVisible()
  await restored.getByRole('button', { name: /^恢复 合成草稿/ }).click()
  await expect(sourceEditor(restored)).toContainText('需要重启恢复的合成草稿')
  expect(await page.evaluate(() => (window as any).__readerQa.state.pages[1].text)).toContain('# 合成章节')
  await page.screenshot({ path: testInfo.outputPath('reader-draft-recovered.png') })
})

test('快速翻页只显示最终页面，迟到读取不覆盖当前目标', async ({ page }) => {
  const session = await openReader(page)
  const input = session.getByLabel('扫描页序号', { exact: true })
  for (const number of [2, 3, 4]) {
    await input.evaluate((element, target) => { (element as HTMLInputElement).value = String(target); element.dispatchEvent(new Event('change', { bubbles: true })) }, number)
    await page.waitForTimeout(30)
  }
  await expect(session.locator('.cm-content')).toContainText('正式第四页')
  await page.waitForTimeout(350)
  await expect(session.locator('.cm-content')).toContainText('最终阅览目标')
  await expect(session.locator('.cm-content')).not.toContainText('正式第二页')
  await expect(session.getByRole('alert')).toHaveCount(0)
  expect(await input.inputValue()).toBe('4')
})

test('校对在同一标签跟随映射翻页，草稿失败时两侧保留当前页', async ({ page }, testInfo) => {
  await page.evaluate(() => {
    const { state } = (window as any).__readerQa
    state.proofMappings = {
      1: [{ fileId: 1, sourcePageNo: 2, role: 'body' }],
      2: [{ fileId: 1, sourcePageNo: 1, role: 'body' }],
      3: [],
    }
  })
  const session = await openReader(page, true)
  await session.getByRole('button', { name: '校对', exact: true }).click()
  const pdf = session.locator('.reader-pdf-kernel')
  const pdfReading = pdf.getByLabel('只读 PDF 原件', { exact: true })
  const pageInput = session.getByLabel('扫描页序号', { exact: true })
  await expect(sourceEditor(session)).toContainText('合成章节')
  await expect(pdf.locator('.textLayer')).toContainText('Synthetic source page two')
  const sourceInfo = session.getByRole('button', { name: '原件信息', exact: true })
  const sourceDetails = session.getByRole('region', { name: '原件页与文件名', exact: true })
  await expect(sourceInfo).toHaveAttribute('aria-expanded', 'false')
  await expect(sourceDetails).not.toBeVisible()
  await expect(pdfReading).toBeVisible()
  const originalCanvas = await pdf.locator('canvas').elementHandle()
  const sourceHeads = pdfNetwork.get(page)!.filter(sample => sample.method === 'HEAD').length
  await page.screenshot({ path: testInfo.outputPath('reader-source-info-collapsed.png') })
  await sourceInfo.press('Enter')
  await expect(sourceInfo).toHaveAttribute('aria-expanded', 'true')
  await expect(sourceDetails).toContainText('原件页 2 · 合成扫描.pdf')
  await page.screenshot({ path: testInfo.outputPath('reader-source-info-expanded.png') })
  await sourceInfo.press('Space')
  await expect(sourceDetails).not.toBeVisible()
  await sourceInfo.click()
  expect(await pdf.locator('canvas').evaluate((element, initial) => element === initial, originalCanvas)).toBe(true)
  expect(pdfNetwork.get(page)!.filter(sample => sample.method === 'HEAD')).toHaveLength(sourceHeads)
  await expect(page.locator('.reader-dock-tab')).toHaveCount(1)
  await expect(pageInput).toHaveValue('1')
  await expect(pdf.getByRole('button', { name: '下一页', exact: true })).toHaveCount(0)
  const originalZoom = pdf.getByRole('slider', { name: 'PDF 缩放比例', exact: true })
  const zoomBefore = Number(await originalZoom.getAttribute('aria-valuenow'))
  const fontBefore = await sourceEditor(session).evaluate(element => getComputedStyle(element).fontSize)
  const pdfViewport = (await pdfReading.boundingBox())!
  await page.mouse.move(pdfViewport.x + pdfViewport.width / 2, pdfViewport.y + pdfViewport.height / 2)
  await page.keyboard.down('Control')
  try {
    await page.mouse.wheel(0, -120)
  } finally {
    await page.keyboard.up('Control')
  }
  await expect.poll(async () => Number(await originalZoom.getAttribute('aria-valuenow'))).toBeGreaterThan(zoomBefore)
  expect(await sourceEditor(session).evaluate(element => getComputedStyle(element).fontSize)).toBe(fontBefore)
  const heads = () => pdfNetwork.get(page)!.filter(sample => sample.method === 'HEAD').length
  const firstHeads = heads()
  await pdfReading.press('ArrowRight')
  await expect(sourceEditor(session)).toContainText('正式第二页')
  await expect(pageInput).toHaveValue('2')
  await expect(pdf.locator('.textLayer')).toContainText('Synthetic source page one')
  await expect(sourceDetails).toContainText('原件页 1 · 合成扫描.pdf')
  expect(heads()).toBe(firstHeads)
  const proofEditor = sourceEditor(session)
  await proofEditor.press('Control+Home')
  await proofEditor.press('ArrowRight')
  await expect.poll(() => proofEditor.evaluate(element => {
    const selection = window.getSelection()
    if (!selection?.anchorNode || !element.contains(selection.anchorNode)) return -1
    const before = document.createRange()
    before.selectNodeContents(element)
    before.setEnd(selection.anchorNode, selection.anchorOffset)
    return before.toString().length
  })).toBe(1)
  await expect(pageInput).toHaveValue('2')
  await page.evaluate(() => { (window as any).__readerQa.state.failDraftPut = true })
  await proofEditor.fill('翻页前必须保留的合成草稿')
  await proofEditor.press('Alt+ArrowRight')
  await expect(session.getByRole('alert')).toContainText('合成草稿无法持久化')
  await expect(pageInput).toHaveValue('2')
  await expect(sourceEditor(session)).toContainText('翻页前必须保留的合成草稿')
  await expect(pdf.locator('.textLayer')).toContainText('Synthetic source page one')
  await page.evaluate(() => { (window as any).__readerQa.state.failDraftPut = false })
  await proofEditor.press('Alt+ArrowRight')
  await expect(sourceEditor(session)).toContainText('正式第三页')
  await expect(sourceEditor(session)).toBeFocused()
  await expect(session.getByText('待确认对应页', { exact: true })).toBeVisible()
  await expect(pdf).toHaveCount(0)
  await page.getByRole('button', { name: '返回侧边阅览', exact: true }).click()
  await session.getByRole('button', { name: '上一页', exact: true }).click()
  await expect(pdf.locator('.textLayer')).toContainText('Synthetic source page one')
  const [originalPane, editorPane] = await Promise.all([
    session.locator('.reader-source-pane').boundingBox(),
    session.locator('.reader-text-pane').boundingBox(),
  ])
  expect(originalPane!.y + originalPane!.height).toBeLessThanOrEqual(editorPane!.y + 1)
  // Focus only once. The second keystroke must still reach this session
  // while the first target is loading and its PDF pane is hidden.
  await pdfReading.focus()
  await page.keyboard.press('ArrowRight')
  await page.keyboard.press('ArrowRight')
  await expect(pageInput).toHaveValue('4')
  await expect(sourceEditor(session)).toContainText('正式第四页')
})

test('GUI-READ-039 校对栏拖宽保留 PDF 画面并跟随映射翻页', async ({ page }, testInfo) => {
  await page.evaluate(() => {
    const { state } = (window as any).__readerQa
    state.proofMappings = {
      1: [{ fileId: 1, sourcePageNo: 2, role: 'body' }],
      2: [{ fileId: 1, sourcePageNo: 1, role: 'body' }],
    }
  })
  const session = await openReader(page, true)
  await session.getByRole('button', { name: '校对', exact: true }).click()
  await verifyProofPdfResize(page, session, testInfo, {
    firstPdf: 'Synthetic source page two', nextPdf: 'Synthetic source page one',
    nextOcr: '正式第二页', nextPhysical: 1,
  }, () => pdfNetwork.get(page)!)
})

test('Markdown源码和排版预览显示同一份文字标记', async ({ page }, testInfo) => {
  const session = await openReader(page, true), preview = session.getByLabel('Markdown 排版预览', { exact: true })
  const documentTools = session.getByRole('group', { name: '正文操作', exact: true })
  await expect(documentTools.getByText('只读', { exact: true })).toBeVisible()
  await expect(documentTools.getByRole('button', { name: '上一版本', exact: true })).toBeVisible()
  const preserveLines = documentTools.getByRole('button', { name: '保留原行', exact: true })
  await expect(preserveLines).toHaveAttribute('aria-pressed', 'false')
  await preserveLines.click()
  await expect(preserveLines).toHaveAttribute('aria-pressed', 'true')
  await expect(bodyText(session).getByText('只读', { exact: true })).toHaveCount(0)
  await expect(session.getByLabel('所选文字备注', { exact: true })).toHaveCount(0)
  const auxiliary = await session.getByRole('group', { name: '阅读辅助', exact: true }).boundingBox()
  const modes = await session.getByRole('group', { name: '阅读模式', exact: true }).boundingBox()
  expect(auxiliary!.x).toBeLessThan(modes!.x)
  await expect(session.getByLabel('本地出处链接', { exact: true })).toHaveCount(0)
  await preview.click({ button: 'right' })
  for (const name of [/^高亮/, /^划线/, /^备注/, '复制引用与出处']) {
    await expect(page.getByRole('menuitem', { name }).locator('svg[aria-hidden="true"]')).toHaveCount(1)
  }
  await expect(page.getByRole('menu').getByText('保留原行', { exact: true })).toHaveCount(0)
  await page.getByRole('menuitem', { name: '复制引用与出处', exact: true }).click()
  await expect(session).toContainText('引用与出处已复制')
  expect(await page.evaluate(() => (window as any).__readerQa.state.clipboard)).toBe('合成资料，扫描第1页。')
  await selectVisibleText(preview, '乙𠮷')
  await preview.getByText('乙𠮷', { exact: true }).click({ button: 'right' })
  await page.getByRole('menuitem', { name: /^高亮/ }).click()
  await expect(preview.locator('.reader-annotation-highlight')).toContainText('乙𠮷')
  const first = await page.evaluate(() => (window as any).__readerQa.state.marks[1])
  expect(first).toHaveLength(1); expect(first[0].exact).toBe('乙𠮷')
  await selectVisibleText(preview, '乙𠮷')
  await preview.locator('.reader-annotation-highlight').click({ button: 'right' })
  await page.getByRole('menuitem', { name: /^备注/ }).click()
  const noteDialog = page.getByRole('dialog', { name: '添加备注', exact: true })
  await noteDialog.getByLabel('所选文字备注', { exact: true }).fill('合成备注')
  await noteDialog.getByRole('button', { name: '添加备注', exact: true }).click()
  await expect(noteDialog).toBeHidden()
  expect(await page.evaluate(() => (window as any).__readerQa.state.marks[1].find((mark: any) => mark.kind === 'note')))
    .toMatchObject({ exact: '乙𠮷', note: '合成备注' })
  await session.getByRole('button', { name: 'Markdown 源码', exact: true }).click()
  await expect(session.locator('.cm-content .reader-annotation-highlight')).toContainText('乙𠮷')
  await selectVisibleText(bodyText(session).locator('.cm-content'), '丙')
  await page.keyboard.press('Control+Shift+U')
  await session.getByRole('button', { name: '排版预览', exact: true }).click()
  await expect(preview.locator('.reader-annotation-underline')).toContainText('丙')
  await session.getByRole('button', { name: '目录与标记', exact: true }).click()
  await session.getByRole('tab', { name: '标记', exact: true }).click()
  await expect(session.locator('.reader-navigation')).toContainText('乙𠮷')
  await page.screenshot({ path: testInfo.outputPath('reader-markdown-marks.png') })
})

const markdownScales = process.env.SK_READER_MARKDOWN_SCALE === '1' ? [100_000, 1_000_000, 5_000_000] : [100_000]
for (const units of markdownScales) {
  test(`长 Markdown 窗口化保留全文结构与原文位置 ${units} UTF-16`, async ({ page }, testInfo) => {
    test.setTimeout(units >= 1_000_000 ? 90_000 : 45_000)
    const source = headinglessMarkdown(units)
    expect(source.length).toBeGreaterThanOrEqual(units)
    expect(source.length).toBeLessThan(units + 500)
    const rangeOf = (needle: string) => {
      const startInUtf16 = source.indexOf(needle)
      expect(startInUtf16).toBeGreaterThanOrEqual(0)
      const supplementary = source.slice(0, startInUtf16).match(/[\uD800-\uDBFF][\uDC00-\uDFFF]/g)?.length ?? 0
      const start = startInUtf16 - supplementary
      return { start, end: start + [...needle].length }
    }
    await page.route('**/qa-reader-long-body.md', route => route.fulfill({ contentType: 'text/plain; charset=utf-8', body: source }))
    await page.addInitScript(installMarkdownProbe)
    await page.evaluate(installMarkdownProbe)
    await page.evaluate(({ exact, range }) => {
      sessionStorage.setItem('reader-qa-long-markdown', '1')
      ;(window as any).__readerQa.state.marks[1] = [{
        id: 'synthetic-tail-mark', pageId: 1, textVersion: '1'.padStart(64, '0'),
        exact, ranges: [range], prefix: '', suffix: '', kind: 'underline', color: 'yellow', note: '', status: 'resolved',
      }]
    }, { exact: markdownTarget, range: rangeOf(markdownTarget) })

    const cdp = await page.context().newCDPSession(page)
    const heapUsage = async () => {
      await cdp.send('HeapProfiler.collectGarbage')
      return (await cdp.send('Runtime.getHeapUsage')).usedSize
    }
    const heapBefore = await heapUsage()
    const workerCounts = () => page.evaluate(() => (window as typeof window & { __readerMarkdownProbe: MarkdownProbe }).__readerMarkdownProbe.workerCounts())
    const sourceStarted = await page.evaluate(() => performance.now())
    await page.getByRole('button', { name: '显示工作区', exact: true }).click()
    const session = page.locator('.reader-session:visible').first()
    const body = bodyText(session)
    await expect(body.locator('.cm-content')).toContainText(markdownStart, { timeout: 20_000 })
    const sourceReadableMs = await page.evaluate(time => performance.now() - time, sourceStarted)
    await expect(body.getByRole('button', { name: 'Markdown 源码', exact: true })).toHaveAttribute('aria-pressed', 'true')
    expect((await workerCounts()).active).toBe(0)
    await page.getByRole('button', { name: '展开阅览工作区', exact: true }).click()

    const preview = body.locator('[aria-label="Markdown 排版预览"][data-windowed]')
    const previewStarted = await page.evaluate(() => performance.now())
    await body.getByRole('button', { name: '排版预览', exact: true }).click()
    await expect(preview.getByText(markdownStart, { exact: false }).first()).toBeInViewport({ timeout: 45_000 })
    const previewReadableMs = await page.evaluate(time => performance.now() - time, previewStarted)
    const heapOpen = await heapUsage()
    const openWorkers = await workerCounts()
    expect(openWorkers.active).toBe(1)
    await expect(preview.getByRole('link', { name: '跨段引文' })).toHaveAttribute('href', '#reader-qa-tail')
    await expect(preview.getByText(markdownTarget, { exact: true })).toHaveCount(0)

    if (units === 100_000) {
      const selected = await selectMarkdownEndpoints(preview, '乙𠮷', '丙')
      expect(selected).toMatch(/乙𠮷\s+&\s+丙/)
      await preview.getByText('乙𠮷', { exact: true }).click({ button: 'right' })
      const highlight = page.getByRole('menuitem', { name: /^高亮/ })
      await expect(highlight).toBeEnabled()
      await highlight.click()
      const mark = await page.evaluate(() => (window as any).__readerQa.state.marks[1].find((mark: any) => mark.kind === 'highlight'))
      expect(mark).toMatchObject({ exact: '乙𠮷 &amp;丙', ranges: ['乙𠮷', ' &amp;', '丙'].map(rangeOf) })
      await expect(preview.locator('.reader-annotation-highlight').first()).toContainText('乙𠮷')
    }

    await body.getByRole('button', { name: 'Markdown 源码', exact: true }).click()
    await expect(preview).toHaveCount(0)
    await expect.poll(async () => (await workerCounts()).active).toBe(0)
    if (units === 100_000) {
      await expect(body.locator('.cm-content .reader-annotation-highlight').first()).toContainText('乙𠮷')
    }
    const reopenStarted = await page.evaluate(() => performance.now())
    await body.getByRole('button', { name: '排版预览', exact: true }).click()
    await expect(preview.getByText(markdownStart, { exact: false }).first()).toBeInViewport({ timeout: 45_000 })
    const reopenedPreviewMs = await page.evaluate(time => performance.now() - time, reopenStarted)
    if (units === 100_000) {
      await expect(preview.locator('.reader-annotation-highlight').first()).toContainText('乙𠮷')
      const footnote = preview.locator('a[data-footnote-ref]')
      await footnote.click()
      await expect(preview.getByText('跨块脚注定义在文末。')).toBeInViewport()
      await preview.locator('a[data-footnote-backref]').click()
      await expect(footnote).toBeInViewport()
    }

    const scroll = await measureMarkdownScroll(preview)
    expect(scroll.peakElements).toBeLessThan(4_000)
    expect(scroll.peakBlocks).toBeLessThan(150)
    expect(scroll.visitedBlocks).toBeGreaterThan(scroll.peakBlocks)
    await expect(preview.getByText(markdownTarget, { exact: true })).toHaveCount(0)
    await body.getByRole('button', { name: '在 Markdown 中查找', exact: true }).click()
    const find = body.getByLabel('查找 Markdown', { exact: true })
    let omittedSelectedBlocks = 0
    if (units === 100_000 && markdownScales.length > 1) {
      const start = '合成条目 101。'
      await find.fill(start)
      await find.press('Enter')
      await expect(preview.getByText(start, { exact: true })).toBeInViewport()
      await find.press('Escape')
      await expect(preview.locator('.reader-search-hit')).toHaveCount(0)
      const selection = await selectMarkdownAcrossWindow(preview, start)
      omittedSelectedBlocks = selection.missingBlocks
      expect(omittedSelectedBlocks).toBeGreaterThan(0)
      await page.mouse.click(selection.x, selection.y, { button: 'right' })
      const underline = page.getByRole('menuitem', { name: /^划线/ })
      await expect(underline).toBeEnabled()
      await underline.click()
      const mark = await page.evaluate(() => (window as any).__readerQa.state.marks[1]
        .find((item: any) => item.kind === 'underline' && item.id !== 'synthetic-tail-mark'))
      const fragments = source.slice(source.indexOf(start), source.indexOf(selection.head) + selection.head.length).split('\n\n')
      let offset = rangeOf(start).start
      const ranges = fragments.map(fragment => {
        const from = offset, to = from + [...fragment].length
        offset = to + 2
        return { start: from, end: to }
      })
      expect(mark).toMatchObject({ exact: fragments.join(''), ranges })
      await body.getByRole('button', { name: '在 Markdown 中查找', exact: true }).click()
    }
    if (units === 100_000) {
      await find.fill('文献记录 64')
      await find.press('Enter')
      await expect(preview.getByRole('cell', { name: '文献记录 64', exact: true })).toBeInViewport()
    }
    await find.fill(markdownTarget)
    await find.press('Enter')
    const tail = preview.getByText(markdownTarget, { exact: true })
    await expect(tail).toBeInViewport({ timeout: 15_000 })
    await find.press('Escape')

    if (units === 100_000) {
      await preview.evaluate(element => { element.scrollTop = 0 })
      await expect(tail).toHaveCount(0)
      await session.getByRole('button', { name: '目录与标记', exact: true }).click()
      await session.getByRole('tab', { name: '标记', exact: true }).click()
      await session.locator('.reader-navigation').getByRole('button', { name: markdownTarget, exact: true }).click()
      await expect(tail).toBeInViewport()
      await session.getByRole('button', { name: '目录与标记', exact: true }).click()
      const size = page.viewportSize()!
      const originalWidth = await preview.evaluate(element => element.clientWidth)
      await page.setViewportSize({ width: size.width - 120, height: size.height })
      await expect.poll(() => preview.evaluate(element => element.clientWidth)).toBeLessThan(originalWidth)
      // Exercise the settled layout after the 120ms resize debounce.
      await page.waitForTimeout(150)
      await expect(tail).toBeInViewport()
      await page.evaluate(() => (window as any).__readerQa.flush())
      await page.reload()
      await expect(tail).toBeInViewport({ timeout: 30_000 })
    }

    const beforeCloseWorkers = await workerCounts()
    expect(beforeCloseWorkers.active).toBe(1)
    await page.getByRole('button', { name: '关闭 合成 Markdown 史料', exact: true }).click()
    await expect(preview).toHaveCount(0)
    await expect.poll(async () => (await workerCounts()).active).toBe(0)
    const closedWorkers = await workerCounts()
    const heapClosed = await heapUsage()
    await cdp.detach()
    await testInfo.attach('long-markdown', { contentType: 'application/json', body: JSON.stringify({
      units: source.length, sourceReadableMs, previewReadableMs, reopenedPreviewMs, scroll, omittedSelectedBlocks, openWorkers, beforeCloseWorkers, closedWorkers,
      rendererHeapBytes: { before: heapBefore, open: heapOpen, closed: heapClosed },
    }, null, 2) })
  })
}

test('章节、个人书签与原书页码编辑保持目标页面', async ({ page }, testInfo) => {
  await page.evaluate(() => {
    ;(window as any).__readerQa.state.labels = [{ scanPageNo: 2, label: '甲三', volume: '卷甲', issue: '期甲' }]
  })
  const session = await openReader(page, true)
  await session.getByRole('button', { name: '目录与标记', exact: true }).click()
  await session.getByRole('button', { name: '新增章节', exact: true }).click()
  const chapterDialog = page.getByRole('dialog', { name: '新增章节', exact: true })
  expect(await chapterDialog.evaluate(element => getComputedStyle(element).backgroundColor)).not.toBe('rgba(0, 0, 0, 0)')
  const dialogBounds = (await chapterDialog.boundingBox())!, viewport = page.viewportSize()!
  expect(dialogBounds.y).toBeGreaterThanOrEqual(15)
  expect(dialogBounds.y + dialogBounds.height).toBeLessThanOrEqual(viewport.height - 15)
  await chapterDialog.getByLabel('标题', { exact: true }).fill('研究章节一')
  await chapterDialog.getByLabel('扫描页', { exact: true }).fill('3')
  await page.getByRole('button', { name: '保存条目', exact: true }).click()
  await expect(session.locator('.reader-navigation')).toContainText('研究章节一')
  await session.getByRole('treeitem', { name: /^研究章节一/ }).click()
  await expect(session.getByLabel('扫描页序号', { exact: true })).toHaveValue('3')
  await expect(bodyText(session).locator('.cm-content')).toContainText('正式第三页')
  if (await session.getByRole('button', { name: '目录与标记', exact: true }).getAttribute('aria-expanded') === 'false')
    await session.getByRole('button', { name: '目录与标记', exact: true }).click()
  await session.getByRole('tab', { name: '页码', exact: true }).click()
  await expect(session.getByLabel('卷册', { exact: true })).toHaveCount(0)
  await expect(session.getByLabel('期次', { exact: true })).toHaveCount(0)
  await session.getByLabel('原书页码', { exact: true }).fill('甲三')
  await session.getByRole('button', { name: '保存当前页码', exact: true }).click()
  await expect(session).toContainText('原书页 甲三')
  await session.getByRole('tab', { name: '书签', exact: true }).click()
  await session.getByRole('button', { name: '新增书签', exact: true }).click()
  const bookmark = page.getByRole('dialog', { name: '新增书签', exact: true })
  await bookmark.getByLabel('标题', { exact: true }).fill('此处待核对')
  await expect(bookmark.getByLabel(/父级|所属章节|顺序/)).toHaveCount(0)
  await bookmark.getByLabel('扫描页', { exact: true }).fill('2')
  await expect(bookmark.getByRole('status')).toContainText('原书页 甲三')
  await expect(bookmark.getByLabel('扫描页', { exact: true })).toHaveValue('2')
  await bookmark.getByRole('button', { name: '保存条目', exact: true }).click()
  await expect(session.getByRole('button', { name: /^此处待核对/ })).toContainText('扫描 2')
  expect(await session.getByLabel('扫描页序号', { exact: true }).inputValue()).toBe('3')
  await page.screenshot({ path: testInfo.outputPath('reader-outline-page-label.png') })
})

test('扫描页输入直接提示原书页码，批量预览保存后立即生效', async ({ page }, testInfo) => {
  await page.evaluate(() => {
    ;(window as any).__readerQa.state.labels = [{ scanPageNo: 2, label: 'ii' }]
  })
  const session = await openReader(page, true)
  const scan = session.getByLabel('扫描页序号', { exact: true })
  await scan.fill('2')
  await expect(session.getByLabel('扫描页对应的原书页码', { exact: true })).toContainText('原书页 ii')
  await expect(bodyText(session).getByLabel('Markdown 排版预览', { exact: true })).toContainText('合成章节')
  await scan.press('Enter')
  await session.getByRole('button', { name: '目录与标记', exact: true }).click()
  await session.getByRole('tab', { name: '页码', exact: true }).click()
  await expect(session.getByText('查询扫描页与原书页码', { exact: true })).toHaveCount(0)
  const mapping = session.locator('.reader-current-mapping')
  const field = mapping.getByLabel('原书页码', { exact: true })
  const sizes = await mapping.evaluate(element => {
    const label = element.querySelector('.reader-current-position')!, input = element.querySelector('input')!
    return { gap: input.getBoundingClientRect().left - label.getBoundingClientRect().right,
      labelSize: parseFloat(getComputedStyle(label).fontSize), inputSize: parseFloat(getComputedStyle(input).fontSize) }
  })
  expect(sizes.gap).toBeLessThanOrEqual(8)
  expect(sizes.labelSize).toBeGreaterThanOrEqual(16)
  expect(sizes.inputSize).toBe(sizes.labelSize)
  await field.fill('iii')
  await field.press('Enter')
  await session.getByRole('tab', { name: '书签', exact: true }).click()
  await session.getByRole('tab', { name: '页码', exact: true }).click()
  await expect(session.locator('.reader-current-status')).toHaveText('未保存')
  expect(await page.evaluate(() => (window as any).__readerQa.state.labels.find((row: any) => row.scanPageNo === 2).label)).toBe('ii')
  await session.getByRole('button', { name: '下一页', exact: true }).click()
  await expect(scan).toHaveValue('3')
  await expect(field).toHaveValue('')
  await session.getByRole('button', { name: '上一页', exact: true }).click()
  await expect(field).toHaveValue('ii')
  await expect(session.getByRole('button', { name: '保存当前页码', exact: true })).toBeDisabled()
  await field.fill('iii')
  await session.getByRole('button', { name: '保存当前页码', exact: true }).click()
  await expect(session.locator('.reader-current-status')).toHaveText('已保存')
  expect(await page.evaluate(() => (window as any).__readerQa.state.labels.find((row: any) => row.scanPageNo === 2).label)).toBe('iii')
  await session.getByRole('button', { name: '编号操作', exact: true }).click()
  await page.getByRole('menuitem', { name: '连续编号…', exact: true }).click()
  const numbering = page.getByRole('dialog', { name: '连续编号', exact: true })
  await expect(numbering.getByLabel('起始扫描页', { exact: true })).toHaveValue('2')
  await numbering.getByLabel('对应原书页码', { exact: true }).fill('11')
  await numbering.getByRole('button', { name: '预览编号', exact: true }).click()
  await expect(numbering.getByRole('button', { name: '确认保存 2 页', exact: true })).toBeEnabled()
  await numbering.getByRole('checkbox', { name: /替换已有不同页码/ }).check()
  await numbering.getByRole('button', { name: '预览编号', exact: true }).click()
  await page.screenshot({ path: testInfo.outputPath('reader-numbering-preview.png') })
  await numbering.getByRole('button', { name: '确认保存 3 页', exact: true }).click()
  await expect(session.getByLabel('扫描页对应的原书页码', { exact: true })).toContainText('原书页 11')
  expect(await page.evaluate(() => (window as any).__readerQa.state.labels.map((row: any) => [row.scanPageNo, row.label]))).toEqual([[2, '11'], [3, '12'], [4, '13']])
  await page.screenshot({ path: testInfo.outputPath('reader-inline-page-labels.png') })
})

test('右键菜单使用统一字体并能取消标记且避免重复添加', async ({ page }, testInfo) => {
  const session = await openReader(page, true)
  const preview = bodyText(session).getByLabel('Markdown 排版预览', { exact: true })
  for (const [add, cancel, kind] of [['高亮', '取消高亮', 'highlight'], ['划线', '取消划线', 'underline']]) {
    await selectVisibleText(preview, '乙𠮷')
    await preview.getByText('乙𠮷', { exact: true }).click({ button: 'right' })
    const menu = page.locator('.reader-context-menu')
    const family = await menu.locator('kbd').first().evaluate(element => getComputedStyle(element).fontFamily)
    expect(family).not.toContain('monospace')
    expect(await menu.locator('kbd').first().evaluate(element => parseFloat(getComputedStyle(element).fontSize))).toBeGreaterThanOrEqual(12)
    await page.getByRole('menuitem', { name: new RegExp('^' + add) }).click()
    await selectVisibleText(preview, '乙𠮷')
    await preview.getByText('乙𠮷', { exact: true }).click({ button: 'right' })
    await page.getByRole('menuitem', { name: new RegExp('^' + add) }).click()
    expect(await page.evaluate(kind => (window as any).__readerQa.state.marks[1].filter((mark: any) => mark.kind === kind).length, kind)).toBe(1)
    await page.evaluate(() => document.getSelection()?.removeAllRanges())
    await preview.locator('[data-reader-annotation]').first().click({ button: 'right' })
    await page.screenshot({ path: testInfo.outputPath('reader-context-cancel-' + kind + '.png') })
    await page.getByRole('menuitem', { name: cancel, exact: true }).click()
    await expect(preview.locator('[data-reader-annotation]')).toHaveCount(0)
  }
})

test('窄侧栏和展开模式保留阅读区域与可达操作', async ({ page }, testInfo) => {
  await page.evaluate(() => {
    const { state } = (window as any).__readerQa
    state.outline = [
      { id: 1, title: '目录章', kind: 'outline', parentId: null, order: 1, level: 1, pageId: 2, pageNo: 2, pageLabel: null },
      { id: 2, title: '目录节', kind: 'outline', parentId: 1, order: 1, level: 2, pageId: 3, pageNo: 3, pageLabel: null },
    ]
  })
  const session = await openReader(page)
  await page.screenshot({ path: testInfo.outputPath('reader-narrow-sidebar.png') })
  const layout = await page.evaluate(() => {
    const selectors = ['.app-shell', '.panel-dock', '.dockview-workspace', '.reader-dockview', '.dv-grid-view', '.dockview-reader-content', '.reader-session', '.reader-toolbar', '.reader-document-tools', '.reader-workspace-body', '.reader-main-content', '.reader-text-kernel', '.reader-text-tools', '.cm-editor', '.cm-scroller', '.reader-navigation-pane']
    return selectors.map(selector => { const el = document.querySelector(selector) as HTMLElement | null; if (!el) return { selector }; const rect = el.getBoundingClientRect(), css = getComputedStyle(el)
      return { selector, rect: { x: rect.x, y: rect.y, width: rect.width, height: rect.height }, display: css.display, position: css.position, flex: css.flex, height: css.height, minHeight: css.minHeight, gridColumn: css.gridColumn } })
  })
  await testInfo.attach('reader-layout', { body: JSON.stringify(layout, null, 2), contentType: 'application/json' })
  const narrow = await session.locator('.reader-main-content').boundingBox()
  expect(narrow?.width).toBeGreaterThan(200)
  expect(narrow?.height).toBeGreaterThan(96)
  const overflow = await session.evaluate(element => element.scrollWidth > element.clientWidth + 1)
  expect(overflow).toBe(false)
  const navigationToggle = session.getByRole('button', { name: '目录与标记', exact: true })
  await navigationToggle.click()
  const drawer = session.getByRole('region', { name: '目录与标记抽屉', exact: true })
  await expect(drawer).toBeVisible()
  await expect(session.getByRole('button', { name: '新增章节', exact: true })).toBeVisible()
  const narrowNavigation = await session.locator('.reader-main-content').boundingBox()
  expect(narrowNavigation?.height).toBeGreaterThan(48)
  await page.screenshot({ path: testInfo.outputPath('reader-narrow-navigation.png') })
  await drawer.getByRole('button', { name: '展开目录章', exact: true }).click()
  const subsection = drawer.getByRole('treeitem', { name: /^目录节/ })
  await expect(subsection).toHaveAttribute('aria-level', '2')
  await subsection.click()
  await expect(session.getByLabel('扫描页序号', { exact: true })).toHaveValue('3')
  await expect(bodyText(session).locator('.cm-content')).toContainText('正式第三页')
  await expect(drawer).toBeHidden()
  await expect(navigationToggle).toBeFocused()
  await page.getByRole('button', { name: '展开阅览工作区', exact: true }).click()
  await session.getByRole('button', { name: '目录与标记', exact: true }).click()
  const expanded = await session.locator('.reader-main-content').boundingBox()
  expect(expanded?.width).toBeGreaterThan(narrow!.width)
  expect(expanded?.height).toBeGreaterThan(96)
  await expect(session.getByRole('button', { name: '新增章节', exact: true })).toBeVisible()
  await page.screenshot({ path: testInfo.outputPath('reader-expanded-navigation.png') })
})

test('PDF、Markdown、TXT和PNG/JPEG原件实际渲染且可切回正文', async ({ page }, testInfo) => {
  test.setTimeout(60_000)
  const remoteRequests: string[] = []
  page.on('request', request => { if (/^https?:/.test(request.url()) && !['127.0.0.1', 'localhost'].includes(new URL(request.url()).hostname)) remoteRequests.push(request.url()) })
  const sidebar = page.getByRole('complementary', { name: '主导航', exact: true }), sidebarBefore = await sidebar.boundingBox()
  const session = await openReader(page, true)
  expect((await sidebar.boundingBox())!.width).toBeCloseTo(sidebarBefore!.width, 0)
  await session.getByRole('button', { name: '原件', exact: true }).click()
  await expect(originalText(session).getByLabel('Markdown 排版预览')).toContainText('合成 Markdown 原件')
  const choose = async (name: string) => { await session.getByLabel('选择原件', { exact: true }).click(); await page.getByRole('option', { name, exact: true }).click() }
  await choose('合成扫描.pdf')
  const pdf = session.locator('.reader-pdf-kernel')
  await expect(pdf.locator('canvas')).toBeVisible()
  await expect(pdf.locator('.textLayer')).toContainText('Synthetic source page one')
  const canvasBounds = (await pdf.locator('canvas').boundingBox())!, layerBounds = (await pdf.locator('.textLayer').boundingBox())!
  expect(layerBounds.x).toBeGreaterThanOrEqual(canvasBounds.x - 1)
  expect(layerBounds.y).toBeGreaterThanOrEqual(canvasBounds.y - 1)
  expect(layerBounds.x + layerBounds.width).toBeLessThanOrEqual(canvasBounds.x + canvasBounds.width + 1)
  expect(layerBounds.y + layerBounds.height).toBeLessThanOrEqual(canvasBounds.y + canvasBounds.height + 1)
  expect((await sidebar.boundingBox())!.width).toBeCloseTo(sidebarBefore!.width, 0)
  expect(await pdf.locator('canvas').evaluate(element => {
    const canvas = element as HTMLCanvasElement, context = canvas.getContext('2d')!
    const pixels = context.getImageData(0, 0, canvas.width, canvas.height).data
    let ink = 0
    for (let index = 0; index < pixels.length; index += 4) if (pixels[index]! < 100 && pixels[index + 1]! < 100 && pixels[index + 2]! < 100 && pixels[index + 3]! > 0) ink++
    return ink
  })).toBeGreaterThan(30)
  await expect(session.locator('.reader-source-pane').getByRole('spinbutton')).toHaveCount(1)
  await expect(pdf.getByLabel('PDF 原件页', { exact: true })).toHaveValue('1')
  await page.screenshot({ path: testInfo.outputPath('reader-original-pdf.png') })
  const originalReading = pdf.getByLabel('只读 PDF 原件', { exact: true })
  await originalReading.press('ArrowRight')
  await expect(pdf.locator('.textLayer')).toContainText('Synthetic source page two')
  await expect(session.getByLabel('扫描页序号', { exact: true })).toHaveValue('1')
  await originalReading.press('ArrowRight')
  await pdf.getByRole('slider', { name: 'PDF 缩放比例', exact: true }).press('ArrowLeft')
  await expect(pdf.getByLabel('PDF 原件页', { exact: true })).toHaveValue('2')
  await expect(session.getByLabel('扫描页序号', { exact: true })).toHaveValue('1')
  const transfers = pdfNetwork.get(page)!
  expect(transfers.some(sample => sample.method === 'GET' && sample.status === 206 && !!sample.range && !!sample.contentRange)).toBe(true)
  expect(transfers.filter(sample => sample.method === 'GET').every(sample => sample.status === 206)).toBe(true)
  expect(transfers.filter(sample => sample.method === 'GET').reduce((sum, sample) => sum + sample.contentLength, 0)).toBeLessThan(syntheticPdf().length)
  await session.getByRole('button', { name: '正文', exact: true }).click()
  await expect(session.getByLabel('扫描页序号', { exact: true })).toHaveValue('2')
  await expect(bodyText(session).locator('.cm-content')).toContainText('正式第二页')
  await session.getByRole('button', { name: '原件', exact: true }).click()
  await choose('合成文字.txt')
  await expect(session.getByLabel('原件物理页', { exact: true })).toHaveValue('1')
  await originalText(session).locator('.cm-content').press('ArrowRight')
  await expect(session.getByLabel('原件物理页', { exact: true })).toHaveValue('2')
  await expect(originalText(session).locator('.cm-content')).toContainText('原件第二页')
  for (const name of ['合成图片.png', '合成照片.jpg']) {
    await choose(name)
    await expect(session.getByLabel('原件物理页', { exact: true })).toHaveValue('1')
    const image = session.locator('.reader-image-kernel img')
    await expect(image).toBeVisible()
    expect(await image.evaluate(element => (element as HTMLImageElement).naturalWidth)).toBe(160)
    const zoom = session.getByRole('slider', { name: '图像缩放比例', exact: true })
    await zoom.press('ArrowRight')
    await expect(zoom).toHaveAttribute('aria-valuenow', '105')
    await expect(session.getByRole('alert')).toHaveCount(0)
  }
  expect(remoteRequests).toEqual([])
  await page.screenshot({ path: testInfo.outputPath('reader-original-formats.png') })
})

test('正文滚动与原件缩放在正常关闭刷新后恢复', async ({ page }, testInfo) => {
  const session = await openReader(page, true), input = session.getByLabel('扫描页序号', { exact: true })
  await input.evaluate(element => { (element as HTMLInputElement).value = '4'; element.dispatchEvent(new Event('change', { bubbles: true })) })
  await expect(session.locator('.cm-content')).toContainText('正式第四页')
  const scroller = bodyText(session).locator('.cm-scroller')
  await scroller.evaluate(element => { element.scrollTop = 600; element.dispatchEvent(new Event('scroll')) })
  await expect.poll(() => scroller.evaluate(element => element.scrollTop)).toBeGreaterThan(500)
  await session.getByRole('button', { name: '原件', exact: true }).click()
  await session.getByLabel('选择原件', { exact: true }).click()
  await page.getByRole('option', { name: '合成图片.png', exact: true }).click()
  const image = session.locator('.reader-image-kernel img')
  await expect(image).toBeVisible()
  await session.getByRole('slider', { name: '图像缩放比例', exact: true }).press('ArrowRight')
  await expect.poll(() => image.evaluate(element => new DOMMatrix((element as HTMLElement).style.transform).a)).toBeGreaterThan(1)
  const scale = await image.evaluate(element => new DOMMatrix((element as HTMLElement).style.transform).a)
  await expect.poll(() => image.evaluate(element => new DOMMatrix(getComputedStyle(element).transform).a)).toBeCloseTo(scale, 3)
  expect(scale).toBeGreaterThan(1)
  await page.evaluate(() => (window as any).__readerQa.flush())
  await page.reload()
  const restored = page.locator('.reader-session:visible').first(), restoredImage = restored.locator('.reader-image-kernel img')
  await expect(restoredImage).toBeVisible()
  await expect.poll(() => restoredImage.evaluate(element => new DOMMatrix(getComputedStyle(element).transform).a)).toBeCloseTo(scale, 2)
  await restored.getByRole('button', { name: '正文', exact: true }).click()
  await expect(restored.getByLabel('扫描页序号', { exact: true })).toHaveValue('4')
  await expect.poll(() => bodyText(restored).locator('.cm-scroller').evaluate(element => element.scrollTop)).toBeGreaterThan(500)
  await page.screenshot({ path: testInfo.outputPath('reader-position-restored.png') })
})

test('文字原件读取失败或页号越界时不显示上一份原件内容', async ({ page }, testInfo) => {
  const session = await openReader(page, true)
  await session.getByRole('button', { name: '原件', exact: true }).click()
  const choose = async (name: string) => { await session.getByLabel('选择原件', { exact: true }).click(); await page.getByRole('option', { name, exact: true }).click() }
  await choose('合成文字.txt')
  const original = originalText(session)
  await expect(original.locator('.cm-content')).toContainText('合成 TXT 原件')
  await page.route('**/qa-reader-source.md', route => route.fulfill({ status: 503, body: 'Synthetic unavailable original' }))
  await choose('合成原稿.md')
  await expect(session.getByRole('alert')).toContainText('原件暂不可读取')
  await expect(session.locator('.reader-main-content')).not.toContainText('合成 TXT 原件')
  await choose('合成文字.txt')
  await expect(original.locator('.cm-content')).toContainText('合成 TXT 原件')
  await session.getByLabel('原件物理页', { exact: true }).fill('99')
  await expect(session.getByRole('alert')).toContainText(/超出|范围/)
  await expect(session.locator('.reader-main-content')).not.toContainText('合成 TXT 原件')
  await session.getByRole('button', { name: '校对', exact: true }).click()
  await expect(sourceEditor(session)).toBeVisible()
  await expect(sourceEditor(session)).toContainText('合成章节')
  await page.evaluate(() => { (window as any).__readerQa.state.failPage = 4 })
  await session.getByLabel('扫描页序号', { exact: true }).evaluate(element => {
    (element as HTMLInputElement).value = '4'; element.dispatchEvent(new Event('change', { bubbles: true }))
  })
  await expect(session.getByRole('alert')).toContainText('合成第4页读取失败')
  await expect(session.getByLabel('扫描页序号', { exact: true })).toHaveValue('4')
  await expect(session.locator('.reader-workspace-body')).toHaveAttribute('aria-hidden', 'true')
  await expect(sourceEditor(session)).toBeHidden()
  await expect(session.getByRole('button', { name: '保存正文', exact: true })).toHaveCount(0)
  await expect(session.getByRole('button', { name: '高亮所选文字', exact: true })).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath('reader-original-failure.png') })
})
