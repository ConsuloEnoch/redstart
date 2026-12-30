import { describe, expect, it } from 'vitest'
import { createReaderMarkdownWindow, markdownRenderedSelection, markdownSourceSelection, renderReaderMarkdown } from './readerMarkdown'
import { readerSelection, textOffsetIndex } from './readerText'

function visible(source: string) {
  const projection = renderReaderMarkdown(source)
  expect(projection.unmappedLeaves, JSON.stringify(projection.leaves)).toBe(0)
  return projection
}

describe('reader source projections', () => {
  it('converts code points and UTF-16 without splitting supplementary characters', () => {
    const index = textOffsetIndex('甲𠀀乙')
    expect(index.length).toBe(3)
    expect(index.toUtf16(2)).toBe(3)
    expect(index.toCodePoint(3)).toBe(2)
    expect(readerSelection('甲𠀀乙', [{ start: 1, end: 2 }]).exact).toBe('𠀀')
    const sparse = textOffsetIndex('𠀀甲𠀁𠀂乙')
    expect([0, 1, 2, 3, 4, 5].map(position => sparse.toUtf16(position))).toEqual([0, 2, 3, 5, 7, 8])
    expect([1, 4, 6].map(position => sparse.toCodePoint(position))).toEqual([0, 2, 3])
  })

  it('keeps long literal runs compact while clipping rendered selections and marks precisely', () => {
    const source = '甲'.repeat(65_536) + '𠀀乙'
    const end = 65_536
    const projection = renderReaderMarkdown(source, [{ ranges: [{ start: end, end: end + 1 }], className: 'reader-search-hit' }])
    expect(projection.leaves[0]?.units).toHaveLength(1)
    expect(projection.html).toContain('<span class="reader-search-hit">𠀀</span>乙')
    expect(markdownRenderedSelection(projection, [{ leafId: '0', from: end + 1, to: end + 2 }]).ranges)
      .toEqual([{ start: end, end: end + 1 }])
    expect(markdownSourceSelection(projection, [{ start: end, end: end + 1 }]).exact).toBe('𠀀')
  })

  it('reports the preview node budget instead of rendering a partial document', () => {
    const source = '# 标题\n\n正文\n\n'.repeat(10)
    expect(() => renderReaderMarkdown(source, [], { maxPreviewNodes: 10 })).toThrow(/排版内容过多/)
    expect(renderReaderMarkdown(source, [], { projectionOnly: true }).html).toBe('')
  })

  it('projects entities, escapes, nested inline nodes and supplementary characters', () => {
    const source = '**甲&amp;𠀀**与[乙\\*丙](https://example.invalid)'
    const projection = visible(source)
    expect(projection.html).toContain('<strong>')
    expect(projection.leaves.map(leaf => leaf.text).join('')).toBe('甲&𠀀与乙*丙')
    const selected = markdownRenderedSelection(projection, projection.leaves.map(leaf => ({ leafId: leaf.id, from: 0, to: leaf.text.length })))
    expect(selected.exact).toBe('甲&amp;𠀀与乙\\*丙')
    expect(selected.ranges.length).toBeGreaterThan(1)
    const fromSource = markdownSourceSelection(projection, [{ start: 0, end: [...source].length }])
    expect(fromSource.ranges).toEqual(selected.ranges)
    expect(fromSource.displayExact).toBe('甲&𠀀与乙*丙')
  })

  it('preserves code content while removing fences, inline padding and syntax', () => {
    const projection = visible('` 甲\n乙 `\n\n```txt\n第一行\n第二行\n```')
    expect(projection.leaves.map(leaf => leaf.text)).toEqual(['甲 乙', '第一行\n第二行'])
    const full = markdownSourceSelection(projection, [{ start: 0, end: 500 }])
    expect(full.exact).not.toContain('```')
    expect(full.displayExact).toBe('甲 乙第一行\n第二行')
  })

  it('handles quotes, nested lists, tables and hard breaks across nodes', () => {
    const source = '> 甲\n> 乙\n\n- 第一项\n  第二行\n\n| 列一 | 列二 |\n| --- | --- |\n| 甲\\|乙 | 丙 |\n\n末行  \n下行'
    const projection = visible(source)
    const full = markdownSourceSelection(projection, [{ start: 0, end: [...source].length }])
    expect(full.displayExact).toContain('甲\n乙')
    expect(full.displayExact).toContain('甲|乙')
    expect(full.exact).not.toContain('> 乙')
    expect(projection.html).toContain('<table>')
  })

  it('decorates both views from canonical ranges and sanitizes raw HTML', () => {
    const source = '甲&amp;乙<script>alert(1)</script>'
    const projection = renderReaderMarkdown(source, [{ ranges: [{ start: 1, end: 6 }], className: 'reader-search-hit', id: 'a' }])
    expect(projection.html).toContain('reader-search-hit')
    expect(projection.html).not.toContain('<script>')
    expect(projection.html).toContain('data-reader-leaf')
    const leaf = projection.leaves.find(item => item.text.startsWith('甲&乙'))!
    const mark = markdownRenderedSelection(projection, [{ leafId: leaf.id, from: 1, to: 2 }])
    expect(mark.exact).toBe('&amp;')
    expect(mark.ranges).toEqual([{ start: 1, end: 6 }])
  })

  it('does not turn syntax-only selections or generated list numbers into text marks', () => {
    const projection = visible('**甲**\n\n1. 乙')
    expect(markdownSourceSelection(projection, [{ start: 0, end: 2 }]).ranges).toEqual([])
    expect(projection.leaves.map(leaf => leaf.text)).toEqual(['甲', '乙'])
  })

  it('maps CRLF and multiline code without assigning only half a line ending', () => {
    const projection = visible('甲\r\n乙\r\n\r\n`甲\r\n乙`\r\n\r\n```\r\n甲\r\n乙\r\n```')
    const inline = projection.leaves.find(leaf => leaf.text === '甲 乙')!
    const selected = markdownRenderedSelection(projection, [{ leafId: inline.id, from: 1, to: 2 }])
    expect(selected.exact).toBe('\r\n')
  })

  it('does not load ungranted remote images while opening a Markdown preview', () => {
    const projection = renderReaderMarkdown('![说明](https://example.invalid/private-tracker.png)')
    expect(projection.html).not.toContain('<img')
    expect(projection.html).not.toContain('https://example.invalid')
    expect(projection.html).toContain('说明')
  })
})

describe('windowed Markdown projection', () => {
  it('indexes paragraphs without headings and resolves references across the whole document', () => {
    const source = '首段[外部引用][ref] 和注释[^核对注]。\n\n' +
      '| 标题 | 另一列 |\n| --- | --- |\n| 中段 | 值 |\n\n' +
      '结束。\n\n[ref]: https://example.invalid/link\n\n[^核对注]: 文末脚注𠀀。'
    const window = createReaderMarkdownWindow(source)
    expect(window.headings).toEqual([])
    expect(window.blocks).toHaveLength(4)
    const [opening] = window.render([0], [])
    expect(opening?.html).toContain('href="https://example.invalid/link"')
    expect(opening?.html).not.toContain('中段')
    const target = opening?.html.match(/href="#([^"]+)"[^>]*data-footnote-ref/)?.[1]
    expect(target).toBeTruthy()
    const footnotes = window.anchor(target!)
    expect(footnotes).toBe(3)
    const [footnote] = window.render([footnotes!], [])
    expect(footnote?.html).toContain('id="' + target + '"')
    expect(footnote?.html).toContain('文末脚注𠀀。')
    const reference = footnote?.html.match(/href="#([^"]+)"[^>]*data-footnote-backref/)?.[1]
    expect(reference).toBeTruthy()
    expect(window.anchor(reference!)).toBe(0)
    expect(opening?.html).toContain('id="' + reference + '"')
    expect(window.render([1], [])[0]?.html).toContain('<table>')
  })

  it('projects an exact reverse selection through unrequested blocks using stable leaf IDs', () => {
    const source = '第一段甲&amp;𠀀\r\n\r\n**第二段**\r\n\r\n第三段丙。'
    const window = createReaderMarkdownWindow(source)
    const [start, end] = window.render([0, 2], [])
    const anchor = start?.html.match(/data-reader-leaf="(\d+)"/)?.[1]
    const head = end?.html.match(/data-reader-leaf="(\d+)"/)?.[1]
    expect(anchor).toBeTruthy()
    expect(head).toBeTruthy()
    const selected = window.windowSelection({ leafId: head!, offset: 4 }, { leafId: anchor!, offset: 3 })
    expect(selected.displayExact).toBe('甲&𠀀\n第二段\n第三段丙')
    expect(selected.exact).toBe('甲&amp;𠀀第二段第三段丙')
    const marked = window.render([1], [{ ranges: selected.ranges, className: 'reader-search-hit', id: 'mark-1' }])[0]
    expect(marked?.html).toContain('data-reader-annotation="mark-1">第二段')
    expect(window.render([1], [])[0]?.html).not.toContain('data-reader-annotation')
    expect(window.sourceSelection(selected.ranges).ranges).toEqual(selected.ranges)
  })

  it('finds a Unicode match in an unrequested block and wraps in both directions', () => {
    const source = '前置𠀀。\n\n查询甲𠀀。\n\n结尾查询甲𠀀。'
    const window = createReaderMarkdownWindow(source)
    const first = window.find('查询甲𠀀', 0, 1)!
    const last = window.find('查询甲𠀀', first.to, 1)!
    expect(first.range.start).toBe(first.from - 1)
    expect(first.to - first.from).toBe(5)
    expect(window.locate(last.range)).toMatchObject({ blockId: 2 })
    expect(window.find('查询甲𠀀', last.to, 1)).toEqual(first)
    expect(window.find('查询甲𠀀', source.length + 1, 1)).toEqual(first)
    expect(window.find('查询甲𠀀', first.from - 1, -1)).toEqual(last)
    expect(window.find('查询甲𠀀', -1, -1)).toEqual(last)
  })

  it('rejects selections beyond the existing annotation limits without returning partial ranges', () => {
    const window = createReaderMarkdownWindow('甲'.repeat(9000) + '\n\n尾段')
    expect(() => window.windowSelection({ leafId: '0', offset: 0 }, { leafId: '1', offset: 2 }))
      .toThrow(/超过单条标记范围/)
    const many = createReaderMarkdownWindow('甲\n\n'.repeat(65))
    expect(() => many.windowSelection({ leafId: '0', offset: 0 }, { leafId: '64', offset: 1 }))
      .toThrow(/超过单条标记范围/)
  })

  it('offers full source for an oversized block while later blocks and raw offsets remain usable', () => {
    const oversized = '甲'.repeat(140 * 1024)
    const source = '开头\n\n' + oversized + '\n\n结束。'
    const window = createReaderMarkdownWindow(source)
    expect(window.blocks.map(block => Boolean(block.fallback))).toEqual([false, true, false])
    const start = source.indexOf(oversized)
    expect(window.blocks[1]).toMatchObject({ from: start, to: start + oversized.length })
    expect(window.render([1], [])[0]).toMatchObject({ fallback: true, unmappedLeaves: 0 })
    expect(window.sourceSelection([{ start, end: start + 1 }]).exact).toBe('甲')
    expect(window.locate({ start: start + 1, end: start + 2 })).toEqual({ blockId: 1 })
    expect(window.render([2], [])[0]?.html).toContain('结束。')
  })

  it('keeps referenced images inert and filters raw HTML and unsafe URLs', () => {
    const source = '![说明][pic] <script>脚本</script> [链接](javascript:bad)\n\n[pic]: https://example.invalid/tracker'
    const [block] = createReaderMarkdownWindow(source).render([0], [])
    expect(block?.html).toContain('图像：说明')
    expect(block?.html).not.toMatch(/<img|<script|javascript:|example\.invalid/)
  })
})
