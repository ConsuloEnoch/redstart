export type FieldKey = 'fulltext' | 'title' | 'author' | 'publisher' | 'place' | 'archive' | 'identifier'
export type Operator = 'contains' | 'not' | 'eq' | 'prefix'
export type Junction = 'AND' | 'OR' | 'NOT'
export type SortKey = `custom.${string}` | 'id' | 'title' | 'author' | 'publisher' | 'place' | 'type' | 'year' | 'itemTime' | 'pages' | 'ocr' | 'vector' | 'tag' | 'relevance' | 'hits' | 'occurrences'
export interface Condition { id: string; field: FieldKey; op: Operator; value: string; junction?: Junction }
export interface CatalogueQuery {
  textSource?: 'adopted' | 'manual' | 'ocr'
  customConditions?: import('../catalogueAdmin').CustomCondition[]
  matchUnit?: 'page' | 'paragraph'
  keyword: string; keywordField?: FieldKey; keywordOp?: Operator; conditions: Condition[]; unknownYearOnly?: boolean
  pubFrom: string; pubTo: string; itemTimeFrom?: string; itemTimeTo?: string; isbn: string; docType: string; tag: string
  timeFrom: string; timeTo: string; confirmedOnly: boolean
}
export interface DemoDocument {
  versionHits?: import('../catalogueAdmin').EditionHit[]
  highestPages?: number; highestOccurrences?: number
  customValues?:Record<string,{display:string}>; entryOrigin?:string
  itemTime?: import('../catalogueAdmin').ItemTime | null
  id: number; uuid?: string; readerRevision?: number; title: string; author: string; publisher: string; place: string
  archive: string; identifier: string; isbn: string; type: string; year: number | null
  pages: number; ocrDone: number; vectorDone: number; vectorPartial?: number
  vectorEligible?: number; vectorSkipped?: number; vectorComplete?: boolean
  tag: string; confirmed: boolean; body: string
  searchPages: DemoPage[]
}
// 演示与真实库共用行结构；真实正文按页读取，不放进表格行或偏好文件。
export type CatalogueDocument=DemoDocument
type VectorCoverage=Pick<DemoDocument,'pages'|'ocrDone'|'vectorDone'|'vectorPartial'|'vectorEligible'|'vectorSkipped'|'vectorComplete'>
export function vectorizationNeeded(doc:VectorCoverage) {
  return doc.vectorComplete===undefined ? !(doc.pages>0&&doc.ocrDone===doc.pages&&doc.vectorDone===doc.pages) : !doc.vectorComplete
}
export function vectorCoverageState(doc:VectorCoverage):{tone:'ok'|'warn'|'muted';label:string} {
  if(!vectorizationNeeded(doc))return doc.vectorEligible===0?{tone:'muted',label:'不需向量化'}:{tone:'ok',label:'已完成'}
  if(doc.vectorDone>0||(doc.vectorPartial||0)>0)return{tone:'warn',label:'部分覆盖'}
  return{tone:'muted',label:'未完成'}
}
export function vectorCoverageDescription(doc:VectorCoverage) {
  if(doc.vectorComplete&&doc.vectorEligible===0)return `已完成 OCR 的 ${doc.vectorSkipped||0} 页均无正文，不需向量化。`
  const eligible=doc.vectorEligible??doc.pages
  const lines=[`向量完整覆盖 ${doc.vectorDone} / ${eligible} ${doc.vectorEligible===undefined?'页':'正文页'}`]
  if(doc.vectorPartial)lines.push(`另有 ${doc.vectorPartial} 正文页部分覆盖`)
  if(doc.vectorSkipped)lines.push(`跳过 ${doc.vectorSkipped} 空白页，无需向量化`)
  if(doc.vectorEligible!==undefined&&doc.pages>doc.ocrDone)lines.push(`${doc.pages-doc.ocrDone} 页尚未完成 OCR`)
  return lines.join('；')+'。'
}
export interface DemoPage { pageNo: number; text: string; recordedYear?: number }
export interface SearchHit extends DemoPage { snippet: string;label?:string;segments?:Array<{text:string;hit:boolean}> }
export interface HitPreview { pageNo: number; label?: string | null; snippet: string; segments?: Array<{ text: string; hit: boolean }>; missing?: boolean; documentRevision?: number }
export interface ColumnDefinition {
  key: string; label: string; width: number; minWidth: number; sortKey: SortKey | null; defaultVisible: boolean; textOnly?: boolean
}

export const fieldLabels: Record<FieldKey, string> = { fulltext: '全文', title: '题名', author: '责任者', publisher: '出版社', place: '出版地', archive: '馆藏', identifier: '档号' }
export const operatorLabels: Record<Operator, string> = { contains: '包含', not: '不包含', eq: '等于', prefix: '以…开头' }
export const columns: ColumnDefinition[] = [
  ['checked', '本页', 48, 44, null, true], ['title', '题名', 250, 180, 'title', true],
  ['hits', '命中页数', 98, 88, 'hits', true, true], ['occurrences', '命中次数', 112, 96, 'occurrences', true, true], ['hitPages', '命中页', 240, 150, null, true, true],
  ['hitSnippet', '代表命中片段', 420, 240, null, true, true],
  ['author', '责任者', 112, 90, 'author', true], ['publisher', '出版社', 128, 100, 'publisher', true],
  ['place', '出版地', 82, 70, 'place', true], ['type', '类型', 82, 70, 'type', true],
  ['year', '出版年', 82, 72, 'year', true], ['itemTime', '条目时间', 124, 88, 'itemTime', true], ['pages', '页数', 66, 60, 'pages', true],
  ['ocr', 'OCR', 88, 76, 'ocr', true], ['vector', '向量化', 96, 82, 'vector', true],
  ['tag', '标签', 92, 76, 'tag', true], ['archive', '馆藏', 120, 90, null, false],
  ['identifier', '档号', 110, 90, null, false], ['isbn', 'ISBN', 145, 120, null, false],
  ['id', '文献 ID', 82, 72, 'id', false],
].map(([key, label, width, minWidth, sortKey, defaultVisible, textOnly]) =>
  ({ key, label, width, minWidth, sortKey, defaultVisible, textOnly } as ColumnDefinition))

const topics = ['铁路资料汇编', '地方教育调查', '银行经济记录', '报刊剪辑']
const bodies = [
  '铁路资料汇编：上海近代社会的研究资料。铁路建设、交通组织与地方经济均有记载。',
  '地方教育调查：南京学校、师资、学生与社会教育状况的合成调查记录。',
  '银行经济记录：北平金融市场、银行往来和区域商业活动的合成档案。',
  '报刊剪辑：近代报刊对社会、政治与交通事件的合成报道摘录。',
]
export const demoDocuments: DemoDocument[] = Array.from({ length: 123 }, (_, index) => {
  const pages = 42 + (index % 8) * 12; const kind = index % 4
  const searchPages = Array.from({length:pages},(_,pageIndex)=>{const pageNo=pageIndex+1;const topical=pageNo===1||pageNo%(kind+2)===1;const cross=pageNo%4===2
    return {pageNo,recordedYear:1910+(index%30)+(pageIndex%4),text:`${topical?bodies[kind]:`第 ${pageNo} 页为本卷通用史料记录，涉及地方社会与制度沿革。`}
第 ${pageNo} 页记录了${topical?topics[kind]:'相关专题'}的材料。${cross?'人物活动与地方反应。':'统计资料、组织网络与年度比较。'}
这是完全合成的正文，用于检索、翻页与高亮交互验收。`}})
  return { id: index + 1, title: `${topics[kind]}（演示 ${String(index + 1).padStart(3, '0')}）`,
    author: `演示编者 ${(index % 5) + 1}`, publisher: `演示资料社 ${(index % 3) + 1}`,
    place: ['上海', '南京', '北平'][index % 3], archive: `演示馆藏 ${(index % 4) + 1}`,
    identifier: `DEMO-${String(index + 1).padStart(4, '0')}`, isbn: `978000${String(index + 1).padStart(7, '0')}`,
    type: ['汇编', '调查', '档案', '报刊'][kind], year: index >= 117 ? null : 1920 + (index % 30), pages,
    ocrDone: index % 3 === 2 ? Math.max(0, pages - 6) : pages, vectorDone: index % 4 === 0 ? pages : 0,
    tag: ['铁路', '教育', '经济', '报刊'][kind], confirmed: index % 2 === 0, searchPages,
    body: `${searchPages[0].text}\n演示记录不取自任何个人资料库。` }
})
export const emptyQuery = (): CatalogueQuery => ({ keyword: '', keywordField: 'fulltext', keywordOp: 'contains', conditions: [], unknownYearOnly: false, pubFrom: '', pubTo: '', itemTimeFrom: '', itemTimeTo: '', isbn: '', docType: '', tag: '', timeFrom: '', timeTo: '', confirmedOnly: false })
export const cloneQuery = (query: CatalogueQuery): CatalogueQuery => ({ ...query, conditions: query.conditions.map((condition) => ({ ...condition })), ...(query.customConditions ? {customConditions:query.customConditions.map(c=>({...c}))} : {}) })
export class QueryValidationError extends Error { constructor(public field: string, message: string) { super(message) } }

type QueryExpression = { kind: 'term'; value: string; phrase: boolean } | { kind: 'binary'; op: 'OR' | 'AND' | 'NEAR'; distance: number; left: QueryExpression; right: QueryExpression }
type QueryToken = Extract<QueryExpression, { kind: 'term' }> | { kind: 'operator'; op: 'OR' | 'AND' | 'NEAR'; distance: number } | { kind: 'open' | 'close' }

function syntaxBoundary(char: string | undefined): boolean { return !char || /[\s()"\u3400-\u9fff]/u.test(char) }
function operatorEnd(input: string, index: number): number | undefined {
  if (index && !syntaxBoundary(input[index - 1])) return undefined
  const match = /^(?:AND|OR|NEAR|NOT|XOR|&&|\|\||[&|!+])/iu.exec(input.slice(index))
  if (!match) return undefined
  let end = index + match[0].length
  if (input[end] === '/') { end++; while (end < input.length && !syntaxBoundary(input[end])) end++ }
  return syntaxBoundary(input[end]) ? end : undefined
}

function tokenizeExpression(input: string): QueryToken[] {
  const out: QueryToken[] = []
  let index = 0
  const invalid = (message: string): never => { throw new QueryValidationError('keyword', message) }
  while (index < input.length) {
    const char = input[index]
    if (/\s/u.test(char)) { index++; continue }
    if (char === '(' || char === ')') {
      out.push({ kind: char === '(' ? 'open' : 'close' }); index++
    } else if (char === '"') {
      index++
      let value = ''
      while (index < input.length) {
        if (input[index] === '"') {
          if (input[index + 1] === '"') { value += '"'; index += 2; continue }
          break
        }
        value += input[index++]
      }
      if (index === input.length) invalid('双引号未闭合。')
      if (!value.trim()) invalid('双引号内请填写关键词。')
      out.push({ kind: 'term', value: normalized(value), phrase: true }); index++
    } else {
      let end = operatorEnd(input, index)
      if (end === undefined) {
        end = index + 1
        while (end < input.length && !/[\s()"]/u.test(input[end]) && operatorEnd(input, end) === undefined) end++
      }
      const value = input.slice(index, end), upper = value.toUpperCase()
      if (['AND', 'OR', 'NEAR'].includes(upper) || upper.startsWith('NEAR/')) {
        let distance = 5
        if (upper.startsWith('NEAR/')) {
          const rawDistance = upper.slice(5)
          if (!/^[0-9]{1,3}$/u.test(rawDistance) || Number(rawDistance) < 1 || Number(rawDistance) > 100) invalid('NEAR 距离须为 1–100。')
          distance = Number(rawDistance)
        }
        out.push({ kind: 'operator', op: upper.split('/')[0] as 'AND' | 'OR' | 'NEAR', distance })
      } else {
        if (['NOT', 'XOR', '&&', '||', '&', '|', '!', '+'].includes(upper) || upper.startsWith('AND/') || upper.startsWith('OR/')) invalid('全文运算符仅支持 AND、OR、NEAR/1–100；检索字面值请加双引号。')
        out.push({ kind: 'term', value: normalized(value), phrase: false })
      }
      index = end
    }
    if (out.length > 256) invalid('检索式最多支持 256 个词、运算符和括号。')
  }
  return out
}

export function parseKeywordExpression(input: string): QueryExpression | null {
  if (Array.from(input).length > 2048) throw new QueryValidationError('keyword', '检索式最多支持 2048 个字符。')
  const source = tokenizeExpression(input.trim())
  if (!source.length) return null
  const tokens: QueryToken[] = []
  for (const token of source) {
    if (['term', 'close'].includes(tokens.at(-1)?.kind ?? '') && ['term', 'open'].includes(token.kind)) tokens.push({ kind: 'operator', op: 'OR', distance: 5 })
    tokens.push(token)
  }
  let position = 0
  const precedence = { OR: 1, AND: 2, NEAR: 3 }
  const invalid = (message: string): never => { throw new QueryValidationError('keyword', message) }
  function parse(minimum = 1, depth = 0): QueryExpression {
    if (depth > 16) invalid('括号嵌套最多支持 16 层。')
    if (position === tokens.length) invalid('检索式缺少关键词，不能以运算符结尾。')
    const token = tokens[position++]
    let left: QueryExpression
    if (token.kind === 'term') left = token
    else if (token.kind === 'open') {
      if (tokens[position]?.kind === 'close') invalid('括号内请填写检索条件。')
      left = parse(1, depth + 1)
      if (tokens[position]?.kind !== 'close') invalid('缺少右括号。')
      position++
    } else if (token.kind === 'close') return invalid('右括号前缺少关键词或对应的左括号。')
    else return invalid('检索式中的关键词与运算符顺序无效。')
    while (position < tokens.length) {
      const operator = tokens[position]
      if (operator.kind !== 'operator' || precedence[operator.op] < minimum) break
      position++
      const right = parse(precedence[operator.op] + 1, depth)
      left = { kind: 'binary', op: operator.op, distance: operator.distance, left, right }
    }
    return left
  }
  const expression = parse()
  if (position !== tokens.length) invalid('多余的右括号。')
  function nearBranches(node: QueryExpression): number {
    if (node.kind === 'term') return 1
    const left = nearBranches(node.left), right = nearBranches(node.right)
    const count = node.op === 'OR' ? left + right : left * right
    if (count > 64) invalid('NEAR 分组展开超过 64 个分支，请拆分检索式。')
    return count
  }
  function checkNear(node: QueryExpression): void {
    if (node.kind === 'term') return
    if (node.op === 'NEAR') nearBranches(node)
    else { checkNear(node.left); checkNear(node.right) }
  }
  checkNear(expression)
  return expression
}

function expressionTerms(expression: QueryExpression): string[] { return expression.kind === 'term' ? [expression.value] : [...expressionTerms(expression.left), ...expressionTerms(expression.right)] }
export function keywordTerms(input:string):string[] { const expression=parseKeywordExpression(input); return expression ? [...new Set(expressionTerms(expression))] : [] }
function expressionHit(text: string, expression: QueryExpression): boolean {
  if (expression.kind === 'term') return text.includes(expression.value)
  if (expression.op === 'OR') return expressionHit(text,expression.left) || expressionHit(text,expression.right)
  if (expression.op === 'AND') return expressionHit(text,expression.left) && expressionHit(text,expression.right)
  return nearOptions(expression).some((option) => option.guards.every((guard) => nearHit(text, guard.terms, guard.distance)))
}
function nearOptions(expression: QueryExpression): Array<{ terms: string[]; guards: Array<{ terms: string[]; distance: number }> }> {
  if (expression.kind === 'term') return [{ terms: [expression.value], guards: [] }]
  const left = nearOptions(expression.left), right = nearOptions(expression.right)
  if (expression.op === 'OR') return [...left, ...right]
  return left.flatMap((a) => right.map((b) => {
    const terms = [...a.terms, ...b.terms], guards = [...a.guards, ...b.guards]
    if (expression.op === 'NEAR') guards.push({ terms, distance: expression.distance })
    return { terms, guards }
  }))
}
export function validateQuery(query: CatalogueQuery): void {
  if(query.textSource && !['adopted','manual','ocr'].includes(query.textSource))throw new QueryValidationError('textSource','全文版本无效。')
  if(query.matchUnit!==undefined&&!['page','paragraph'].includes(query.matchUnit))throw new QueryValidationError('matchUnit','匹配范围请选择同页或同段落。')
  if ((query.keywordField ?? 'fulltext') === 'fulltext' && ['contains', 'not'].includes(query.keywordOp ?? 'contains')) parseKeywordExpression(query.keyword)
  for (const condition of query.conditions) if (!condition.value.trim()) throw new QueryValidationError(`condition-${condition.id}`, `请填写${fieldLabels[condition.field]}条件值，或移除该条件。`)
  for (const condition of query.conditions) if (condition.field === 'fulltext' && ['contains', 'not'].includes(condition.op)) {
    try { parseKeywordExpression(condition.value) } catch (error) { throw new QueryValidationError(`condition-${condition.id}`, error instanceof Error ? error.message : String(error)) }
  }
  for (const [start, end, name, key] of [[query.pubFrom, query.pubTo, '出版年', 'pubYear'], [query.timeFrom, query.timeTo, '页面年代', 'pageTime']] as const) {
    for (const value of [start, end]) if (value && (!/^\d{1,4}$/.test(value) || Number(value) < 1)) throw new QueryValidationError(key, `${name}请输入 1–9999 的年份。`)
    if (start && end && Number(start) > Number(end)) throw new QueryValidationError(key, `${name}起始年不能大于结束年。`)
  }
  if (query.itemTimeFrom?.trim() && query.itemTimeTo?.trim()) {
    const a = /^\d{1,4}$/.exec(query.itemTimeFrom.trim()), b = /^\d{1,4}$/.exec(query.itemTimeTo.trim())
    if (a && b && Number(a[0]) > Number(b[0])) throw new QueryValidationError('itemTime', '条目时间起始不能晚于结束。')
  }
  const isbn = query.isbn.replace(/[\s-]/g, '')
  if (isbn && !/^(?:\d{13}|\d{9}[\dXx])$/.test(isbn)) throw new QueryValidationError('isbn', 'ISBN 应为 10 或 13 位，可含空格与连字符。')
}
const normalized = (value: unknown) => String(value ?? '').trim().toLocaleLowerCase('zh-CN')
function textCondition(text: string, condition: Condition): boolean { const hay=normalized(text); const needle=normalized(condition.value); return condition.op==='contains'?hay.includes(needle):condition.op==='not'?!hay.includes(needle):condition.op==='eq'?hay===needle:hay.startsWith(needle) }
function queryRows(query: CatalogueQuery): Condition[] {
  return [...(query.keyword.trim() ? [{ id: 'keyword', field: query.keywordField ?? 'fulltext', op: query.keywordOp ?? 'contains', value: query.keyword } as Condition] : []), ...query.conditions]
}
function compileConditions(query: CatalogueQuery) {
  const rows = queryRows(query).map((condition) => {
    const expression = condition.field === 'fulltext' && ['contains', 'not'].includes(condition.op) ? parseKeywordExpression(condition.value) : null
    const pageTest = (page: DemoPage) => expression ? expressionHit(normalized(page.text), expression) : textCondition(page.text, condition)
    const test = (doc: DemoDocument, page?: DemoPage): boolean => {
      if (condition.field !== 'fulltext') return textCondition(String(doc[condition.field] ?? ''), condition)
      if (condition.op === 'not') return !doc.searchPages.some(pageTest)
      return page ? pageTest(page) : doc.searchPages.some(pageTest)
    }
    return { condition, test, positive: condition.field === 'fulltext' && condition.op !== 'not' && condition.junction !== 'NOT', terms: expression ? expressionTerms(expression) : [normalized(condition.value)] }
  })
  const matches = (doc: DemoDocument, page?: DemoPage) => {
    if (!rows.length) return true
    let group = true; let union = false
    rows.forEach(({ condition, test }, index) => {
      const hit = condition.junction === 'NOT' ? !test(doc) : test(doc, page)
      if (index > 0 && condition.junction === 'OR') { union ||= group; group = hit }
      else group &&= hit
    })
    return union || group
  }
  return { matches, positives: rows.filter((row) => row.positive) }
}
export function queryTextTerms(query: CatalogueQuery): string[] { return [...new Set(compileConditions(query).positives.flatMap((row) => row.terms))] }
export function demoMatchedBlocks(doc:DemoDocument,query:CatalogueQuery,page:DemoPage):Array<{from:number;text:string;path:string[]}> {
  const plan=compileConditions(query),headings:Array<{level:number;title:string}>=[],output:Array<{from:number;text:string;path:string[]}>=[]
  for(const match of page.text.matchAll(/[^\r\n]+(?:\r?\n(?![ \t]*\r?\n)[^\r\n]+)*/gu)) {
    const text=match[0],heading=/^\s*(#{1,6})\s+(.+)/u.exec(text)
    if(heading){while(headings.length&&headings.at(-1)!.level>=heading[1].length)headings.pop();headings.push({level:heading[1].length,title:heading[2].trim()})}
    if(query.matchUnit!=='paragraph'||plan.matches(doc,{...page,text}))output.push({from:match.index!,text,path:headings.map(item=>item.title)})
  }
  return output
}
export function demoOccurrenceCount(doc:DemoDocument,query:CatalogueQuery):number {
  let total=0
  for(const page of hitsForDocument(doc,query))for(const block of demoMatchedBlocks(doc,query,page))for(const term of queryTextTerms(query)) {
    const text=block.text.toLocaleLowerCase('zh-CN'),needle=term.toLocaleLowerCase('zh-CN')
    for(let index=0;needle&&(index=text.indexOf(needle,index))>=0;index+=needle.length)total++
  }
  return total
}
export function hasTextQuery(query: CatalogueQuery): boolean { return queryRows(query).some((row) => row.field === 'fulltext' && row.op !== 'not' && row.junction !== 'NOT') }
function nearHit(text: string, terms: string[], distance: number): boolean {
  if (terms.length < 2) return terms.every((term) => text.includes(term))
  const positions = terms.map((term) => {
    const found: number[] = []
    for (let start = 0; start <= text.length - term.length;) {
      const index = text.indexOf(term, start)
      if (index < 0) break
      found.push(index); start = index + Math.max(1, term.length)
    }
    return found
  })
  if (positions.some((values) => !values.length)) return false
  const visit = (termIndex: number, starts: number[]): boolean => {
    if (termIndex === positions.length) {
      const left = Math.min(...starts)
      const right = Math.max(...starts.map((start, index) => start + terms[index].length))
      return right - left - terms.reduce((sum, term) => sum + term.length, 0) <= distance
    }
    return positions[termIndex].some((position) => visit(termIndex + 1, [...starts, position]))
  }
  return visit(0, [])
}
export function filterDocuments(query: CatalogueQuery, scopeIds: ReadonlySet<number> | null): DemoDocument[] {
  validateQuery(query); const plan = compileConditions(query); const isbn = query.isbn.replace(/[\s-]/g, '')
  return demoDocuments.filter((doc) => {
    if (scopeIds !== null && !scopeIds.has(doc.id)) return false
    if (query.unknownYearOnly && doc.year !== null) return false
    if (!query.unknownYearOnly && (query.pubFrom || query.pubTo) && (doc.year === null || query.pubFrom && doc.year < Number(query.pubFrom) || query.pubTo && doc.year > Number(query.pubTo))) return false
    if (query.itemTimeFrom || query.itemTimeTo) {
      if (!doc.itemTime) return false
      const lo = query.itemTimeFrom && /^\d{1,4}$/.test(query.itemTimeFrom.trim()) ? Number(query.itemTimeFrom.trim()) : null
      const hi = query.itemTimeTo && /^\d{1,4}$/.test(query.itemTimeTo.trim()) ? Number(query.itemTimeTo.trim()) : null
      const s = Number(doc.itemTime.startIso.slice(0, 4)), e = Number(doc.itemTime.endIso.slice(0, 4))
      if (lo !== null && e < lo || hi !== null && s > hi) return false
    }
    if (isbn && doc.isbn !== isbn || query.docType && doc.type !== query.docType || query.tag && doc.tag !== query.tag || query.confirmedOnly && !doc.confirmed) return false
    return doc.searchPages.some((page) => pageTimeHit(page, query) && (query.matchUnit==='paragraph'?demoMatchedBlocks(doc,query,page).length>0:plan.matches(doc, page)))
  })
}
export function hitsForDocument(doc: DemoDocument, query: CatalogueQuery): SearchHit[] {
  const plan = compileConditions(query)
  if (!plan.positives.length) return []
  const terms = plan.positives.flatMap((row) => row.terms)
  return doc.searchPages.filter((page) => pageTimeHit(page, query) && (query.matchUnit==='paragraph'
    ?demoMatchedBlocks(doc,query,page).some(block=>plan.positives.some(row=>row.test(doc,{...page,text:block.text})))
    :plan.matches(doc,page)&&plan.positives.some(row=>row.test(doc,page))))
    .map((page) => ({ ...page, snippet: makeSnippet(page.text, terms) }))
}
function pageTimeHit(page: DemoPage, query: CatalogueQuery): boolean {
  if (!query.timeFrom && !query.timeTo) return true
  const year = page.recordedYear
  return year !== undefined && (!query.timeFrom || year >= Number(query.timeFrom)) && (!query.timeTo || year <= Number(query.timeTo))
}
function makeSnippet(text:string,terms:string[]):string { const norm=normalized(text); let pos=-1; for(const term of terms){pos=norm.indexOf(term);if(pos>=0)break} if(pos<0)return text.slice(0,90); const start=Math.max(0,pos-35);const end=Math.min(text.length,pos+65);return `${start?'…':''}${text.slice(start,end).replace(/\n/g,' ')}${end<text.length?'…':''}` }
export function sortDocuments(documents: DemoDocument[], key: SortKey, descending: boolean, query: CatalogueQuery = emptyQuery()): DemoDocument[] {
  const value = (doc: DemoDocument): string | number | boolean | null => {
    if (key === 'hits') return hitsForDocument(doc, query).length
    if (key === 'occurrences') return demoOccurrenceCount(doc,query)
    if (key === 'relevance') { const hits = hitsForDocument(doc, query); return hits.length ? -Math.max(...hits.map(hit => queryTextTerms(query).filter(term => normalized(hit.text).includes(term)).length / Math.max(1, hit.text.length))) : null }
    if (key === 'itemTime') return doc.itemTime ? (descending ? doc.itemTime.endDay : doc.itemTime.startDay) : null
    return key === 'ocr' ? doc.pages > 0 && doc.ocrDone === doc.pages : key === 'vector' ? !vectorizationNeeded(doc) : doc[key as Exclude<SortKey, `custom.${string}` | 'hits' | 'occurrences' | 'ocr' | 'vector' | 'relevance' | 'itemTime'>]
  }
  return [...documents].sort((left, right) => { const a = value(left); const b = value(right); if (a === null || b === null) return a === b ? left.id - right.id : a === null ? 1 : -1; const result = typeof a === 'number' && typeof b === 'number' ? a - b : String(a).localeCompare(String(b), 'zh-CN'); return (descending ? -result : result) || left.id - right.id })
}
export function querySummary(query: CatalogueQuery): Array<{ key: string; label: string }> {
  const out: Array<{ key: string; label: string }> = []
  if(query.textSource && query.textSource!=='adopted')out.push({key:'textSource',label:query.textSource==='ocr'?'OCR 版':'手录版'})
  if (query.keyword) out.push({ key: 'keyword', label: `${fieldLabels[query.keywordField ?? 'fulltext']}：${query.keyword}` })
  if(query.matchUnit==='paragraph')out.push({key:'matchUnit',label:'全文范围：同段落'})
  query.conditions.forEach((condition) => out.push({ key: `condition:${condition.id}`, label: `${condition.junction ?? 'AND'} · ${fieldLabels[condition.field]}${operatorLabels[condition.op]} ${condition.value}` }))
  if (!query.unknownYearOnly && (query.pubFrom || query.pubTo)) out.push({ key: 'pubYear', label: `出版年 ${query.pubFrom || '不限'}–${query.pubTo || '不限'}` })
  if (query.unknownYearOnly) out.push({ key: 'unknownYearOnly', label: '仅出版时间不详' })
  if (query.itemTimeFrom || query.itemTimeTo) out.push({ key: 'itemTime', label: `条目时间 ${query.itemTimeFrom || '不限'}–${query.itemTimeTo || '不限'}` })
  if (query.timeFrom || query.timeTo) out.push({ key: 'pageTime', label: `页面年代 ${query.timeFrom || '不限'}–${query.timeTo || '不限'}` })
  if (query.isbn) out.push({ key: 'isbn', label: `ISBN：${query.isbn}` }); if (query.docType) out.push({ key: 'docType', label: `类型：${query.docType}` }); if (query.tag) out.push({ key: 'tag', label: `标签：${query.tag}` }); if (query.confirmedOnly) out.push({ key: 'confirmedOnly', label: '仅确认年代' })
  return out
}
