import { parse, postprocess, preprocess } from 'micromark'
import { gfm } from 'micromark-extension-gfm'
import { decodeString } from 'micromark-util-decode-string'
import { unified } from 'unified'
import remarkParse from 'remark-parse'
import remarkGfm from 'remark-gfm'
import remarkRehype, { type Options as RehypeOptions } from 'remark-rehype'
import rehypeSanitize, { defaultSchema } from 'rehype-sanitize'
import rehypeStringify from 'rehype-stringify'
import type { ReaderSelection, TextRange } from '../../electron/reader-contracts'
import { normalizeTextRanges, readerSelection, textOffsetIndex } from './readerText'

// UTF-16 units. Preview limits keep the browser DOM bounded.
export const readerMarkdownBackgroundThreshold = 64 * 1024
export const readerMarkdownPreviewSourceLimit = 5 * 1024 * 1024
export const readerMarkdownWindowBatchLimit = 32
const windowBlockHtmlLimit = 2 * 1024 * 1024
const windowBlockSourceLimit = 128 * 1024
const windowBlockNodeLimit = 2400
// The existing annotation endpoint validates the same exact/range budgets.
const selectionPointLimit = 8192
const selectionRangeLimit = 64
const selectionMessage = '选区超过单条标记范围，请缩小后重选。'

// Sources: unified/remark/rehype (MIT), micromark (MIT). Node.position is a
// source extent, never a character map: escapes, entities and code whitespace
// are projected from concrete parser tokens, using the same GFM dialect.
interface SyntaxNode {
  type: string
  value?: string
  lang?: string | null
  alt?: string | null
  position?: { start: { offset?: number }; end: { offset?: number } }
  children?: SyntaxNode[]
  tagName?: string
  properties?: Record<string, unknown>
}
export interface MarkdownProjectionUnit {
  from: number
  to: number
  sourceFrom: number
  sourceTo: number
  /** A literal span has identical source and rendered UTF-16 offsets. */
  literal?: boolean
}
export interface MarkdownLeaf {
  id: string
  text: string
  units: MarkdownProjectionUnit[]
  mapped: boolean
}
export interface MarkdownProjection {
  source: string
  html: string
  leaves: MarkdownLeaf[]
  unmappedLeaves: number
}
export interface MarkdownMark {
  ranges: TextRange[]
  className: string
  id?: string
}
interface ConcreteUnit { value: string; sourceFrom: number; sourceTo: number; kind: string }

const parser = unified().use(remarkParse).use(remarkGfm)
const stringifier = unified().use(rehypeStringify)
const schema = {
  ...defaultSchema,
  tagNames: [...(defaultSchema.tagNames ?? []), 'span'],
  attributes: {
    ...defaultSchema.attributes,
    span: [...(defaultSchema.attributes?.span ?? []), 'dataReaderLeaf'],
  },
}

function concreteUnits(source: string): ConcreteUnit[] {
  const events = postprocess(parse({ extensions: [gfm()] }).document().write(preprocess()(source, undefined, true)))
  const units: ConcreteUnit[] = []
  for (const [phase, token] of events) {
    if (phase !== 'exit' || !['data', 'codeTextData', 'codeFlowValue', 'lineEnding', 'characterReference', 'characterEscape'].includes(token.type)) continue
    const start = token.start.offset, end = token.end.offset
    const raw = source.slice(start, end)
    if (token.type === 'characterReference' || token.type === 'characterEscape') {
      const value = decodeString(raw)
      for (const character of value) units.push({ value: character, sourceFrom: start, sourceTo: end, kind: token.type })
    } else units.push({ value: raw, sourceFrom: start, sourceTo: end, kind: token.type })
  }
  return units.sort((a, b) => a.sourceFrom - b.sourceFrom || a.sourceTo - b.sourceTo)
}

function renderedText(node: SyntaxNode) {
  return node.type === 'inlineCode' ? (node.value ?? '').replace(/\r\n|\r|\n/g, ' ') : node.value ?? ''
}

function makeLeaf(node: SyntaxNode, id: string, getSourceUnits: () => ConcreteUnit[], source: string): MarkdownLeaf {
  const text = renderedText(node)
  const start = node.position?.start.offset, end = node.position?.end.offset
  if (!text.length) return { id, text, units: [], mapped: true }
  if (start !== undefined && end !== undefined && end - start === text.length && source.slice(start, end) === text) {
    return { id, text, units: [{ from: 0, to: text.length, sourceFrom: start, sourceTo: end, literal: true }], mapped: true }
  }
  const sourceUnits = getSourceUnits()
  const fenced = node.type === 'code' && start !== undefined && /^[ \t]*(`{3,}|~{3,})/.test(source.slice(start, end))
  const contentStart = fenced ? start! + (source.slice(start, end).match(/^[^\r\n]*(?:\r\n|\r|\n)/)?.[0].length ?? 0) : start
  let low = 0, high = sourceUnits.length
  while (low < high) {
    const middle = (low + high) >>> 1
    if (sourceUnits[middle]!.sourceTo <= (contentStart ?? start ?? 0)) low = middle + 1
    else high = middle
  }
  const relevant: ConcreteUnit[] = []
  if (end !== undefined) for (let at = low; at < sourceUnits.length && sourceUnits[at]!.sourceFrom < end; at++) {
    const unit = sourceUnits[at]!
    const from = Math.max(unit.sourceFrom, contentStart ?? 0), to = Math.min(unit.sourceTo, end)
    if (unit.kind === 'characterReference' || unit.kind === 'characterEscape') {
      if (from === unit.sourceFrom && to === unit.sourceTo) relevant.push(unit)
    } else {
      let offset = from
      for (const character of source.slice(from, to)) {
        relevant.push({ value: character, sourceFrom: offset, sourceTo: offset + character.length, kind: unit.kind })
        offset += character.length
      }
    }
  }
  const candidates = start === undefined || end === undefined ? [] : relevant
    .filter(unit => node.type !== 'code' || ['codeFlowValue', 'lineEnding'].includes(unit.kind))
    .reduce<ConcreteUnit[]>((result, unit) => {
      const previous = result[result.length - 1]
      if (node.type === 'inlineCode' && unit.value === '\n' && previous?.value === ' ' && source.slice(previous.sourceFrom, previous.sourceTo) === '\r') {
        previous.sourceTo = unit.sourceTo
      } else result.push({ ...unit, value: node.type === 'inlineCode' && /[\r\n]/.test(unit.value) ? ' ' : unit.value })
      return result
    }, [])
  const result: MarkdownProjectionUnit[] = []
  let candidate = 0, position = 0
  for (const character of text) {
    // mdast normalizes inline-code padding and fenced-code trailing newlines.
    // Skip only parser whitespace that disappeared at those boundaries. Never
    // guess by searching the entire source document for a repeated word.
    while (candidate < candidates.length && candidates[candidate]!.value !== character &&
      /\s/.test(candidates[candidate]!.value) && (node.type === 'inlineCode' || node.type === 'code')) candidate++
    const unit = candidates[candidate++]
    if (!unit || unit.value !== character) return { id, text, units: [], mapped: text.length === 0 }
    result.push({ from: position, to: position + character.length, sourceFrom: unit.sourceFrom, sourceTo: unit.sourceTo })
    position += character.length
  }
  return { id, text, units: result, mapped: true }
}

function textNode(value: string): SyntaxNode { return { type: 'text', value } }
function element(tagName: string, children: SyntaxNode[], properties: Record<string, unknown> = {}): SyntaxNode {
  return { type: 'element', tagName, properties, children }
}

interface MarkInterval { from: number; to: number; className: string; id?: string }
function markIntervals(marks: MarkdownMark[], index: ReturnType<typeof textOffsetIndex>): MarkInterval[] {
  return marks.flatMap(mark => mark.ranges.map(range => ({
    from: index.toUtf16(range.start), to: index.toUtf16(range.end), className: mark.className, id: mark.id,
  })))
}
function snapCharacter(text: string, offset: number, end: boolean) {
  const before = text.charCodeAt(offset - 1), after = text.charCodeAt(offset)
  return before >= 0xd800 && before <= 0xdbff && after >= 0xdc00 && after <= 0xdfff
    ? offset + (end ? 1 : -1) : offset
}
function sliceUnit(unit: MarkdownProjectionUnit, text: string, from: number, to: number): MarkdownProjectionUnit | undefined {
  if (from >= to || unit.from >= to || unit.to <= from) return
  if (!unit.literal) return unit
  const start = snapCharacter(text, Math.max(unit.from, from), false)
  const end = snapCharacter(text, Math.min(unit.to, to), true)
  return { from: start, to: end, sourceFrom: unit.sourceFrom + start - unit.from, sourceTo: unit.sourceFrom + end - unit.from }
}

function decorateLeaf(leaf: MarkdownLeaf, intervals: MarkInterval[]): SyntaxNode[] {
  const first = leaf.units[0], last = leaf.units[leaf.units.length - 1]
  const relevant = first && last ? intervals.filter(mark => mark.from < last.sourceTo && mark.to > first.sourceFrom)
    .sort((a, b) => a.from - b.from || a.to - b.to) : []
  if (!relevant.length) return [textNode(leaf.text)]
  let units = leaf.units
  if (first?.literal) {
    const positions = new Set([first.from, first.to])
    for (const mark of relevant) {
      positions.add(Math.max(first.from, first.from + mark.from - first.sourceFrom))
      positions.add(Math.min(first.to, first.from + mark.to - first.sourceFrom))
    }
    const cuts = [...positions].sort((a, b) => a - b)
    units = cuts.slice(1).map((to, i) => sliceUnit(first, leaf.text, cuts[i]!, to)!)
  }
  const chunks: SyntaxNode[] = []
  let previousKey = '', value = '', active: typeof intervals = []
  let nextInterval = 0
  const flush = () => {
    if (!value) return
    let child = textNode(value)
    if (active.length) child = element('span', [child], {
      className: [...new Set(active.flatMap(mark => mark.className.split(' ')))],
      ...(active.some(mark => mark.id) ? { dataReaderAnnotation: active.map(mark => mark.id).filter(Boolean).join(' ') } : {}),
    })
    chunks.push(child)
    value = ''
  }
  for (const unit of units) {
    const next = active.filter(mark => mark.to > unit.sourceFrom)
    while (nextInterval < relevant.length && relevant[nextInterval]!.from < unit.sourceTo) {
      const mark = relevant[nextInterval++]!
      if (mark.to > unit.sourceFrom) next.push(mark)
    }
    const key = next.map(mark => `${mark.className}:${mark.id ?? ''}`).join('|')
    if (key !== previousKey) flush()
    active = next
    previousKey = key
    value += leaf.text.slice(unit.from, unit.to)
  }
  flush()
  return chunks.length ? chunks : [textNode(leaf.text)]
}

function markdownTree(tree: ReturnType<typeof parser.parse>, leafId: (node: SyntaxNode) => string) {
  const handle = (_state: unknown, node: SyntaxNode) => {
    const id = leafId(node)
    const content = element('span', [textNode(renderedText(node))], { dataReaderLeaf: id })
    if (node.type === 'inlineCode') return element('code', [content])
    if (node.type === 'code') return element('pre', [element('code', [content], node.lang ? { className: [`language-${node.lang}`] } : {})])
    return content
  }
  // Embedded images need a separately authorized host resource resolver.
  const image = (_state: unknown, node: { alt?: string }) =>
    element('span', [textNode('[图像' + (node.alt ? '：' + node.alt : '') + '，请在原件视图查看]')])
  const pipeline = unified().use(remarkRehype, { handlers: {
    text: handle, inlineCode: handle, code: handle,
    image, imageReference: image,
  } } as unknown as RehypeOptions)
    .use(rehypeSanitize, schema)
  return pipeline.runSync(tree) as unknown as SyntaxNode
}

/** Generate the preview and its projection from one versioned Markdown tree. */
export function renderReaderMarkdown(source: string, marks: MarkdownMark[] = [],
  options: { projectionOnly?: boolean; maxPreviewNodes?: number } = {}): MarkdownProjection {
  let concrete: ConcreteUnit[] | undefined
  const getSourceUnits = () => concrete ??= concreteUnits(source)
  const leaves: MarkdownLeaf[] = []
  const safeTree = markdownTree(parser.parse(source), node => {
    if (options.maxPreviewNodes && leaves.length >= options.maxPreviewNodes) throw new Error('排版内容过多，请继续使用完整源码。')
    const leaf = makeLeaf(node, String(leaves.length), getSourceUnits, source)
    leaves.push(leaf)
    return leaf.id
  })
  if (!options.projectionOnly && marks.length) {
    const intervals = markIntervals(marks, textOffsetIndex(source))
    const visit = (node: SyntaxNode) => {
      if (node.properties?.dataReaderLeaf !== undefined) {
        const leaf = leaves[Number(node.properties.dataReaderLeaf)]
        if (leaf?.mapped) node.children = decorateLeaf(leaf, intervals)
        return
      }
      node.children?.forEach(visit)
    }
    visit(safeTree)
  }
  if (options.maxPreviewNodes) {
    const remaining = [safeTree]
    let count = 0
    while (remaining.length) {
      const node = remaining.pop()!
      if (++count > options.maxPreviewNodes) throw new Error('排版内容过多，请继续使用完整源码。')
      for (const child of node.children ?? []) remaining.push(child)
    }
  }
  return {
    source, html: options.projectionOnly ? '' : stringifier.stringify(safeTree as never), leaves,
    unmappedLeaves: leaves.filter(leaf => !leaf.mapped).length,
  }
}

/** Preview selections return canonical source ranges, including whole entities. */
export function markdownRenderedSelection(projection: MarkdownProjection,
  selection: Array<{ leafId: string; from: number; to: number }>, displayExact?: string): ReaderSelection {
  const index = textOffsetIndex(projection.source)
  const leavesById = new Map(projection.leaves.map(leaf => [leaf.id, leaf]))
  const ranges = selection.flatMap(part => {
    const leaf = leavesById.get(part.leafId)
    return leaf?.mapped ? leaf.units.flatMap(unit => {
      const selected = sliceUnit(unit, leaf.text, part.from, part.to)
      return selected ? [{ start: index.toCodePoint(selected.sourceFrom), end: index.toCodePoint(selected.sourceTo) }] : []
    }) : []
  })
  return readerSelection(projection.source, ranges, displayExact)
}

/** Source-side marking is restricted to text that has a preview counterpart. */
export function markdownSourceSelection(projection: MarkdownProjection, ranges: TextRange[]): ReaderSelection {
  const index = textOffsetIndex(projection.source)
  const normalized = normalizeTextRanges(ranges, index.length)
  const source = normalized.map(range => ({ start: index.toUtf16(range.start), end: index.toUtf16(range.end) }))
  const selected = projection.leaves.flatMap(leaf => leaf.mapped ? leaf.units.flatMap(unit => {
    if (!unit.literal) return source.some(range => range.start < unit.sourceTo && range.end > unit.sourceFrom)
      ? [{ leafId: leaf.id, from: unit.from, to: unit.to }] : []
    return source.flatMap(range => {
      const selected = sliceUnit(unit, leaf.text, unit.from + range.start - unit.sourceFrom, unit.from + range.end - unit.sourceFrom)
      return selected ? [{ leafId: leaf.id, from: selected.from, to: selected.to }] : []
    })
  }) : [])
  const leavesById = new Map(projection.leaves.map(leaf => [leaf.id, leaf]))
  const display = selected.map(part => leavesById.get(part.leafId)!.text.slice(part.from, part.to)).join('')
  return markdownRenderedSelection(projection, selected, display)
}

export interface ReaderMarkdownHeading { title: string; level: number; ranges: TextRange[] }
/** Outline derives from the same configured parser, never a heading regexp. */
export function readerMarkdownHeadings(source: string): ReaderMarkdownHeading[] {
  checkMarkdownLineBudget(source)
  return headingsFromTree(parser.parse(source) as unknown as SyntaxNode, textOffsetIndex(source))
}

function headingsFromTree(tree: SyntaxNode, index: ReturnType<typeof textOffsetIndex>): ReaderMarkdownHeading[] {
  const headings: ReaderMarkdownHeading[] = []
  const visit = (node: SyntaxNode & { depth?: number }) => {
    if (node.type === 'heading') {
      const text: string[] = [], ranges: TextRange[] = []
      const gather = (child: SyntaxNode) => {
        if (child.type === 'image' && child.alt) text.push(child.alt)
        if (child.value !== undefined) {
          text.push(child.value)
          const start = child.position?.start.offset, end = child.position?.end.offset
          if (start !== undefined && end !== undefined) ranges.push({ start: index.toCodePoint(start), end: index.toCodePoint(end) })
        }
        child.children?.forEach(gather)
      }
      node.children?.forEach(gather)
      const title = text.join('').trim()
      if (title) headings.push({ title, level: node.depth ?? 1, ranges: normalizeTextRanges(ranges) })
    } else node.children?.forEach(visit)
  }
  visit(tree)
  return headings
}

export interface ReaderMarkdownBlock {
  id: number
  /** Source extent in UTF-16 units. Footnotes can occur out of source order. */
  from: number
  to: number
  /** Estimated height in CSS pixels at a 640px reading width. */
  estimate: number
  fallback?: boolean
}

export interface ReaderMarkdownWindowBlock {
  id: number
  html: string
  unmappedLeaves: number
  fallback?: boolean
}

interface WindowBlock { info: ReaderMarkdownBlock; node: SyntaxNode; leaves: number[] }
export interface ReaderMarkdownPoint { leafId: string; offset: number }
type PreviewPart = { leafId: string; from: number; to: number }

function indexMarkdownBlocks(tree: SyntaxNode, leafNodes: SyntaxNode[], sourceLength: number) {
  const blocks: WindowBlock[] = []
  const anchors = new Map<string, number>()
  const leafOrder: { id: number; blockId: number }[] = []
  const leafPositions: number[] = []
  const prefix = defaultSchema.clobberPrefix ?? ''
  for (const node of tree.children ?? []) {
    if (node.type === 'text' && !node.value?.trim()) continue
    const id = blocks.length, leaves: number[] = []
    let from = sourceLength, to = 0, characters = 0, lines = 0, count = 0
    const visit = (child: SyntaxNode) => {
      count++
      const properties = child.properties
      const leaf = properties?.dataReaderLeaf === undefined ? undefined : Number(properties.dataReaderLeaf)
      const extent = leaf === undefined ? child.position : leafNodes[leaf]?.position
      if (extent?.start.offset !== undefined) from = Math.min(from, extent.start.offset)
      if (extent?.end.offset !== undefined) to = Math.max(to, extent.end.offset)
      if (typeof properties?.id === 'string') anchors.set(properties.id, id)
      // The sanitizer prefixes IDs but not href fragments. Match the
      // generated footnote targets without relaxing the sanitizer.
      if ((properties?.dataFootnoteRef !== undefined || properties?.dataFootnoteBackref !== undefined) &&
          typeof properties.href === 'string' && properties.href.startsWith('#'))
        properties.href = '#' + prefix + properties.href.slice(1)
      if (leaf !== undefined) {
        leaves.push(leaf)
        leafPositions[leaf] = leafOrder.length
        leafOrder.push({ id: leaf, blockId: id })
      }
      if (child.type === 'text') {
        const value = child.value ?? ''
        characters += value.length
        const lineBreak = /\r\n|\r|\n/g
        while (lineBreak.exec(value)) lines++
      } else if (child.tagName === 'li' || child.tagName === 'tr' || child.tagName === 'br') lines++
      child.children?.forEach(visit)
    }
    visit(node)
    if (from > to) from = to = blocks.at(-1)?.info.to ?? 0
    const fallback = count > windowBlockNodeLimit || characters > windowBlockSourceLimit ||
      (node.properties?.dataFootnotes === undefined && to - from > windowBlockSourceLimit)
    const estimate = fallback ? 64 : Math.max(36, Math.ceil(Math.max(lines, characters / 55) + 1) * 29 + 12)
    blocks.push({ info: { id, from, to, estimate, ...(fallback ? { fallback: true } : {}) }, node, leaves })
  }
  return { blocks, anchors, leafOrder, leafPositions }
}

function checkMarkdownLineBudget(source: string) {
  const lineBreak = /\r\n|\r|\n/g
  let lines = 0
  while (lineBreak.exec(source)) {
    if (++lines > 120_000) throw new Error('此 Markdown 行数过多，请继续阅读完整源码。')
  }
}

/** Resolve definitions in one full tree, but create HTML and character maps only for requested blocks. */
export function createReaderMarkdownWindow(source: string) {
  if (source.length > readerMarkdownPreviewSourceLimit)
    throw new Error('此 Markdown 超出排版预览大小，请继续阅读完整源码。')
  // Bound pathological source structures before constructing the full tree.
  checkMarkdownLineBudget(source)
  const tree = parser.parse(source)
  const index = textOffsetIndex(source)
  const headings = headingsFromTree(tree as unknown as SyntaxNode, index)
  const leafNodes: SyntaxNode[] = []
  const safeTree = markdownTree(tree, node => {
    if (leafNodes.length >= 200_000) throw new Error('此 Markdown 结构过密，请继续阅读完整源码。')
    return String(leafNodes.push(node) - 1)
  })
  const { blocks, anchors, leafOrder, leafPositions } = indexMarkdownBlocks(safeTree, leafNodes, source.length)
  let concrete: ConcreteUnit[] | undefined
  const getSourceUnits = () => concrete ??= concreteUnits(source)
  const cache = new Map<number, Map<number, MarkdownLeaf>>()
  function mappedLeaf(id: number) {
    const position = leafPositions[id], node = leafNodes[id]
    if (position === undefined || !node) return
    const block = blocks[leafOrder[position]!.blockId]!
    if (block.info.fallback) return
    let blockCache = cache.get(block.info.id)
    if (!blockCache) {
      blockCache = new Map()
      if (cache.size >= 16) cache.delete(cache.keys().next().value!)
    } else cache.delete(block.info.id)
    cache.set(block.info.id, blockCache)
    const known = blockCache.get(id)
    if (known) return known
    const leaf = makeLeaf(node, String(id), getSourceUnits, source)
    blockCache.set(id, leaf)
    return leaf
  }

  function render(ids: number[], marks: MarkdownMark[]): ReaderMarkdownWindowBlock[] {
    if (ids.length > readerMarkdownWindowBatchLimit) throw new Error('排版请求超出窗口大小。')
    const intervals = markIntervals(marks, index)
    return [...new Set(ids)].flatMap(id => {
      const block = blocks[id]
      if (!block) return []
      const fallback = { id, fallback: true, unmappedLeaves: 0, html: '<p>此结构过大，请在完整源码中阅读。</p>' }
      if (block.info.fallback) return [fallback]
      let unmappedLeaves = 0
      const relevant = intervals.filter(mark => mark.from < block.info.to && mark.to > block.info.from)
      const decorate = (node: SyntaxNode): SyntaxNode => {
        if (node.properties?.dataReaderLeaf !== undefined) {
          const id = Number(node.properties.dataReaderLeaf)
          const extent = leafNodes[id]?.position
          const from = extent?.start.offset, to = extent?.end.offset
          const inRange = from !== undefined && to !== undefined &&
            relevant.some(mark => mark.from < to && mark.to > from)
          // Unmarked viewports only need a stable source extent for anchors.
          // Token-level projection can wait for a mark or selection request.
          const leaf = inRange ? mappedLeaf(id) : undefined
          if (inRange && !leaf?.mapped) unmappedLeaves++
          return {
            ...node,
            children: leaf?.mapped ? decorateLeaf(leaf, relevant) : node.children,
          }
        }
        return node.children ? { ...node, children: node.children.map(decorate) } : node
      }
      const html = stringifier.stringify({ type: 'root', children: [decorate(block.node)] } as never)
      return [html.length > windowBlockHtmlLimit ? fallback : { id, html, unmappedLeaves }]
    })
  }

  function projection(leaves: MarkdownLeaf[]): MarkdownProjection {
    return { source, html: '', leaves, unmappedLeaves: 0 }
  }

  function boundedSelection(selection: ReaderSelection) {
    if (selection.ranges.length > selectionRangeLimit ||
        textOffsetIndex(selection.exact).length > selectionPointLimit ||
        textOffsetIndex(selection.displayExact ?? '').length > selectionPointLimit)
      throw new Error(selectionMessage)
    return selection
  }

  function windowSelection(anchor: ReaderMarkdownPoint, head: ReaderMarkdownPoint) {
    const a = leafPositions[Number(anchor.leafId)], b = leafPositions[Number(head.leafId)]
    if (a === undefined || b === undefined) return readerSelection(source, [])
    const forward = a < b || (a === b && anchor.offset <= head.offset)
    const first = Math.min(a, b), last = Math.max(a, b)
    const start = forward ? anchor.offset : head.offset, end = forward ? head.offset : anchor.offset
    const firstBlock = leafOrder[first]!.blockId, lastBlock = leafOrder[last]!.blockId
    if (lastBlock - firstBlock > 128 || last - first > windowBlockNodeLimit) throw new Error(selectionMessage)
    for (let id = firstBlock; id <= lastBlock; id++) {
      if (blocks[id]?.info.fallback) throw new Error('选区跨过超大结构，请在完整源码中选择。')
    }
    const leaves: MarkdownLeaf[] = [], parts: PreviewPart[] = [], display: string[] = []
    let previousBlock: number | undefined, displayLength = 0
    for (let position = first; position <= last; position++) {
      const entry = leafOrder[position]!
      const text = renderedText(leafNodes[entry.id]!)
      const clamp = (offset: number) => Math.max(0, Math.min(text.length, Math.trunc(offset)))
      const from = position === first ? snapCharacter(text, clamp(start), false) : 0
      const to = position === last ? snapCharacter(text, clamp(end), true) : text.length
      if (to <= from) continue
      displayLength += to - from
      if (displayLength > 2 * selectionPointLimit) throw new Error(selectionMessage)
      const leaf = mappedLeaf(entry.id)
      if (!leaf?.mapped) throw new Error('选区包含无法投影到原文的文字，请在源码中核对。')
      if (previousBlock !== undefined && previousBlock !== entry.blockId) display.push('\n')
      previousBlock = entry.blockId
      display.push(text.slice(from, to))
      leaves.push(leaf)
      parts.push({ leafId: leaf.id, from, to })
    }
    return boundedSelection(markdownRenderedSelection(projection(leaves), parts, display.join('')))
  }

  function sourceSelection(ranges: TextRange[]) {
    const targets = normalizeTextRanges(ranges, index.length).map(range => ({
      from: index.toUtf16(range.start), to: index.toUtf16(range.end),
    }))
    if (targets.reduce((size, target) => size + target.to - target.from, 0) > 2 * selectionPointLimit)
      throw new Error(selectionMessage)
    const intersecting = blocks.filter(({ info }) => targets.some(target => target.from < info.to && target.to > info.from))
    // Source still supports ordinary text marking when a selected block is
    // too large to build a safe preview projection for it.
    if (intersecting.some(block => block.info.fallback)) return boundedSelection(readerSelection(source, ranges))
    const leaves = intersecting.flatMap(block => block.leaves.flatMap(id => {
      const extent = leafNodes[id]?.position
      const from = extent?.start.offset, to = extent?.end.offset
      if (from === undefined || to === undefined || !targets.some(target => target.from < to && target.to > from)) return []
      const leaf = mappedLeaf(id)
      return leaf ? [leaf] : []
    }))
    return boundedSelection(markdownSourceSelection(projection(leaves), ranges))
  }

  function locate(range: TextRange) {
    const from = index.toUtf16(range.start), to = Math.max(from + 1, index.toUtf16(range.end))
    let nearest: ReaderMarkdownBlock | undefined, distance = Infinity
    for (const block of blocks) {
      const { info } = block
      if (info.from < to && info.to > from) {
        if (info.fallback) return { blockId: info.id }
        for (const id of block.leaves) {
          const extent = leafNodes[id]?.position
          if ((extent?.start.offset ?? Infinity) >= to || (extent?.end.offset ?? -1) <= from) continue
          const leaf = mappedLeaf(id)
          if (leaf?.units.some(unit => unit.sourceFrom < to && unit.sourceTo > from))
            return { blockId: info.id, leafId: leaf.id }
        }
      }
      const gap = Math.max(info.from - from, from - info.to, 0)
      if (gap < distance) { nearest = info; distance = gap }
    }
    return nearest ? { blockId: nearest.id } : undefined
  }

  function find(query: string, from: number, direction: 1 | -1) {
    if (!query) return
    const offset = Math.trunc(from)
    let found: number
    if (direction === -1) {
      found = offset < 0 ? -1 : source.lastIndexOf(query, offset)
      if (found < 0) found = source.lastIndexOf(query)
    } else {
      found = source.indexOf(query, offset)
      if (found < 0) found = source.indexOf(query)
    }
    if (found < 0) return
    const end = found + query.length
    return { from: found, to: end, range: { start: index.toCodePoint(found), end: index.toCodePoint(end) } }
  }

  return {
    blocks: blocks.map(block => block.info), headings, render, windowSelection, sourceSelection, locate, find,
    anchor: (id: string) => anchors.get(id),
  }
}
