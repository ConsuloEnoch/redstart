import type { Locator } from '@playwright/test'

export const markdownTarget = '末段定位哨兵𠮷'
export const markdownStart = '无标题文献的首屏标识'

export function headinglessMarkdown(targetSize: number) {
  const tableRows = Array.from({ length: 64 }, (_, index) => `| ${index + 1} | 文献记录 ${index + 1} | 待核对 |`)
  const beginning = [
    `${markdownStart}。甲 **乙𠮷** &amp;`,
    '丙 \\*原样\\* [跨段引文][文末出处]，注释在文档结尾。[^核对注]',
    '较长段落。' + '合成档案记载历史人物、地名与出处，用于验证连续文本的折行和阅读位置。'.repeat(132),
    ['| 行号 | 史料 | 状态 |', '| --- | --- | --- |', ...tableRows].join('\n'),
    '- 原始档案\n  - 编目时保留原有关系\n  - 后续校对\n- 附录',
    '```text\n独立代码块保留段落和缩进。\n  合成记录\n```',
  ].join('\n\n') + '\n\n'
  const ending = `\n\n${markdownTarget}\n\n全篇可读的末段。\n\n[文末出处]: #reader-qa-tail\n\n[^核对注]: 跨块脚注定义在文末。\n`
  const paragraph = '合成史料用于本地自动测试。章节标题缺失时，排版仍应按语义块连续呈现。册页记载地点、人物、时期与参考资料，读者可以通过源码位置检索原文和定位已保存的标记。'.repeat(4)
  const filler: string[] = []
  for (let length = beginning.length + ending.length; length < targetSize;) {
    const block = `合成条目 ${filler.length + 1}。${paragraph}\n\n`
    filler.push(block)
    length += block.length
  }
  return beginning + filler.join('') + ending
}

export interface MarkdownProbe {
  workerCounts(): { created: number; active: number }
  longTasksSince(time: number): number[]
}

export function installMarkdownProbe() {
  const target = window as typeof window & { __readerMarkdownProbe?: MarkdownProbe }
  if (target.__readerMarkdownProbe) return
  const active = new Set<Worker>()
  const longTasks: Array<{ start: number; duration: number }> = []
  let created = 0
  const OriginalWorker = window.Worker
  class ObservedWorker extends OriginalWorker {
    constructor(url: string | URL, options?: WorkerOptions) {
      super(url, options)
      if (/readerMarkdown/i.test(String(url))) {
        active.add(this)
        created++
      }
    }

    override terminate() {
      active.delete(this)
      super.terminate()
    }
  }
  window.Worker = ObservedWorker
  const observer = new PerformanceObserver(entries => {
    for (const entry of entries.getEntries()) longTasks.push({ start: entry.startTime, duration: entry.duration })
  })
  if (PerformanceObserver.supportedEntryTypes.includes('longtask')) observer.observe({ type: 'longtask' })
  target.__readerMarkdownProbe = {
    workerCounts: () => ({ created, active: active.size }),
    longTasksSince: time => longTasks.filter(entry => entry.start >= time).map(entry => entry.duration),
  }
}

export async function selectMarkdownEndpoints(preview: Locator, from: string, to: string) {
  await preview.focus()
  return preview.evaluate((element, { from, to }) => {
    function endpoint(needle: string, end: boolean): { node: Node; offset: number } {
      const leaves = [...element.querySelectorAll('[data-reader-leaf]')]
      const leaf = leaves.find(candidate => (candidate.textContent || '').includes(needle))
      if (!leaf) throw new Error(`Missing synthetic selection endpoint ${needle}`)
      const walker = document.createTreeWalker(leaf, NodeFilter.SHOW_TEXT)
      for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        const offset = (node.textContent || '').indexOf(needle)
        if (offset >= 0) return { node, offset: offset + (end ? needle.length : 0) }
      }
      throw new Error(`Synthetic selection endpoint ${needle} is split across text nodes`)
    }

    const start = endpoint(from, false), end = endpoint(to, true)
    const range = document.createRange()
    range.setStart(start.node, start.offset)
    range.setEnd(end.node, end.offset)
    const selection = window.getSelection()!
    selection.removeAllRanges()
    selection.addRange(range)
    element.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }))
    return selection.toString()
  }, { from, to })
}

export async function selectMarkdownAcrossWindow(preview: Locator, from: string) {
  await preview.focus()
  return preview.evaluate(async (element, from) => {
    const rows = () => [...element.querySelectorAll<HTMLElement>('[data-reader-block]')]
    const leafIn = (row: HTMLElement) => row.querySelector<HTMLElement>('[data-reader-leaf]')
    const startRow = rows().find(row => leafIn(row)?.textContent?.startsWith(from))
    const startLeaf = startRow && leafIn(startRow)
    const startNode = startLeaf?.firstChild
    if (!startRow || !startLeaf || !(startNode instanceof Text)) throw new Error('Synthetic drag anchor is not mounted as literal text')
    const startIndex = Number(startRow.dataset.readerBlock)
    const selection = window.getSelection()!
    startLeaf.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, button: 0, pointerId: 1, pointerType: 'mouse' }))
    selection.setBaseAndExtent(startNode, 0, startNode, 1)

    // Advance the real scroll viewport while the anchor is pinned, then extend the
    // browser selection to a currently mounted endpoint across the omitted rows.
    element.scrollTop += startRow.getBoundingClientRect().height * 16
    for (let frame = 0; frame < 120; frame++) {
      await new Promise<void>(resolve => requestAnimationFrame(() => resolve()))
      const viewport = element.getBoundingClientRect()
      const mounted = rows()
      const headRow = mounted.find(row => {
        const index = Number(row.dataset.readerBlock)
        const bounds = row.getBoundingClientRect()
        return index >= startIndex + 11 && index <= startIndex + 23 && bounds.top >= viewport.top &&
          bounds.top < viewport.bottom - 24 && /^合成条目 \d+。/.test(leafIn(row)?.textContent ?? '')
      })
      const headNode = headRow && leafIn(headRow)?.firstChild
      const head = headNode instanceof Text && headNode.data.match(/^合成条目 \d+。/)?.[0]
      if (!headRow || !head || !(headNode instanceof Text)) continue
      if (!element.contains(startNode)) throw new Error('The virtual window removed an active drag anchor')
      const headIndex = Number(headRow.dataset.readerBlock)
      const mountedInside = mounted.filter(row => Number(row.dataset.readerBlock) > startIndex && Number(row.dataset.readerBlock) < headIndex).length
      selection.setBaseAndExtent(startNode, 0, headNode, head.length)
      headRow.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, button: 0, pointerId: 1, pointerType: 'mouse' }))
      const prefix = document.createRange()
      prefix.setStart(headNode, 0)
      prefix.setEnd(headNode, head.length)
      const rect = prefix.getClientRects()[0]!
      return { head, missingBlocks: headIndex - startIndex - 1 - mountedInside, x: rect.x + rect.width / 2, y: rect.y + rect.height / 2 }
    }
    throw new Error('Synthetic drag did not reach a visible literal-text endpoint')
  }, from)
}

export async function measureMarkdownScroll(preview: Locator) {
  return preview.evaluate(async element => {
    const probe = (window as typeof window & { __readerMarkdownProbe: MarkdownProbe }).__readerMarkdownProbe
    const start = performance.now()
    let peakElements = 0, peakBlocks = 0
    const visitBlockIds = new Set<string>()
    const sample = () => {
      peakElements = Math.max(peakElements, element.querySelectorAll('*').length)
      const blocks = [...element.querySelectorAll<HTMLElement>('[data-reader-block]')]
      peakBlocks = Math.max(peakBlocks, blocks.length)
      for (const block of blocks) visitBlockIds.add(block.dataset.readerBlock!)
    }
    const frame = () => new Promise<void>(resolve => requestAnimationFrame(() => resolve()))
    sample()
    for (let step = 1; step <= 32; step++) {
      element.scrollTop = (element.scrollHeight - element.clientHeight) * step / 40
      await frame()
      await frame()
      sample()
    }
    const longTasks = probe.longTasksSince(start)
    return { peakElements, peakBlocks, visitedBlocks: visitBlockIds.size, longTasks, elapsedMs: performance.now() - start }
  })
}
