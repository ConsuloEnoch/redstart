import type { Page } from '@playwright/test'

// In-memory IPC for the browser suites. Each page gets its own library and draft state.
export async function installReaderLibrary(page: Page, book = {
  title: '合成 Markdown 史料', author: '合成作者', keyword: '正式',
}) {
  await page.addInitScript(({ title, author, keyword: searchTerm }) => {
    const generation = 'reader-browser-qa', libraryPath = 'D:/synthetic-reader-browser'
    const original = '# 合成章节\n\n甲 **乙𠮷** &amp; 丙 [出处](#note)\n\n## 注记\n\n段落二用于文字标记。\n'
    const stored = JSON.parse(localStorage.getItem('reader-qa-data') || 'null')
    const state: any = stored || {
      pages: { 1: { text: original, revision: 1 }, 2: { text: '正式第二页：快速翻页的迟到正文。', revision: 1 }, 3: { text: '正式第三页：中间目标。', revision: 1 }, 4: { text: '正式第四页：最终阅览目标。\n' + '长页阅读位置合成正文。\n'.repeat(160), revision: 1 } },
      previous: {}, drafts: {}, marks: {}, outline: [], labels: [], sourceMaps: {}, token: 1,
    }
    const listeners: Array<(value: any) => void> = []
    const calls: Array<{ operation: string; page?: number; params: any }> = []
    const persist = () => localStorage.setItem('reader-qa-data', JSON.stringify(state))
    const hash = (value: number) => value.toString(16).padStart(64, '0')
    const doc = { id: 1, uuid: 'document-one', title, author, publisher: '合成出版社', place: '', archive: '', identifier: '', isbn: '',
      type: '合成资料', year: 1930, pages: 4, ocrDone: 4, vectorDone: 0, vectorEligible: 4, vectorSkipped: 0, vectorPartial: 0, vectorComplete: false,
      tag: '', tags: [], confirmed: false, body: '', searchPages: [] }
    const idle = { task_id: null, state: 'idle', sequence: 0, completed: 0, total: 0, message: '合成空闲', active_count: 0 }
    const query = async (_generation?: string, criteria?: any) => {
      const hitPages = criteria?.keyword === searchTerm ? [2, 3, 4] : []
      return { generation, rows: [doc], total: 1, ids: [1], totalHits: hitPages.length,
        hits: hitPages.length ? { '1': { pages: hitPages, labels: {}, snippet: state.pages[2].text, segments: [],
          previews: hitPages.map(pageNo => ({ pageNo, snippet: state.pages[pageNo].text.slice(0, 100) })) } } : {},
        publication: [{ year: 1930 }], types: [], tags: [] }
    }
    const pageNumber = (params: any) => Number(params.page || params.page_no || params.page_id || params.source_page_no || String(params.page_uuid || '').replace('page-', '')) || 1
    const labelPreviews = new Map<string, any[]>()
    const metadata = (number: number) => ({ generation, doc, page: number, label: state.labels.find((row: any) => row.scanPageNo === number)?.label || null,
      status: 'done', pageId: number, pageUuid: 'page-' + number, documentUuid: 'document-one', libraryUuid: 'library-one', textFormat: state.formats?.[number]||(number === 1 ? 'markdown' : 'plain'),
      sourceRefs: state.proofMappings?.[number] ?? [{ fileId: 2, sourcePageNo: number, role: 'body' }, ...(number <= 2 ? [{ fileId: 1, sourcePageNo: number, role: 'comparison' }] : [])] })
    const changed = (kind: string, number?: number) => {
      state.token++; persist()
      for (const callback of listeners) callback({ generation, docId: 1, pageId: number, kind })
    }
    const marks = (number: number) => state.marks[number] || []
    const resultText = (number: number, commitId = '') => {
      const item = state.pages[number]
      return { saved: true, ...metadata(number), text: item.text, textVersion: hash(item.revision), commitId,
        previousAvailable: state.previous[number] !== undefined, annotations: marks(number) }
    }
    const api: any = {
      host: { bootstrap: async () => ({ mode: 'electron', connected: true, renderer: 'electron-chromium', version: '0.5.0a3', trayReady: true, singleInstanceReady: true, protocol: 1, error: '' }),
        reportReady: async () => ({ accepted: true }), onChanged: () => () => {}, diagnostics: async () => ({}) },
      tasks: { snapshot: async () => idle, onChanged: () => () => {}, list: async () => ({ rows: [] }), documents: async () => ({ generation, rows: [], total: 0, offset: 0 }) },
      workspace: { load: async () => ({ values: JSON.parse(localStorage.getItem('reader-qa-workspace') || 'null'), warning: '' }),
        save: async (values: unknown) => { localStorage.setItem('reader-qa-workspace', JSON.stringify(values)); return { saved: true } } },
      libraries: { snapshot: async () => ({ mode: 'ready', generation, path: libraryPath, name: '合成阅览库', schema_version: 12, target_schema: 12, pending_migrations: [], counts: { documents: 1, pages: 4 }, warnings: [] }), recent: async () => [] },
      imports: { ocrStatus: async () => ({ cpu_available: false, mode: 'paused', loaded: false, message: '合成测试' }), pending: async () => ({ rows: [], total: 0, offset: 0 }) },
      catalogue: { query, records: async () => ({ generation, rows: [doc] }), sources: async () => ({
        total: 5, offset: 0, rows: [
          { file_id: 1, name: '合成扫描.pdf', format: '.pdf', url: '/qa-reader-source.pdf' },
          { file_id: 2, name: '合成原稿.md', format: '.md', url: '/qa-reader-source.md' },
          { file_id: 3, name: '合成文字.txt', format: '.txt', url: '/qa-reader-source.txt' },
          { file_id: 4, name: '合成图片.png', format: '.png', url: '/qa-reader-source.png' },
          { file_id: 5, name: '合成照片.jpg', format: '.jpg', url: '/qa-reader-source.jpg' },
        ].map(row => ({ ...row, document_id: 1, title: doc.title, bytes: 100, generation })),
      }) },
      nativeViews: { reportBounds: async (items: unknown[]) => ({ accepted: items.length }) },
      reader: {
        copyCitation: async (params: any) => {
          const number = pageNumber(params)
          calls.push({ operation: 'copyCitation', page: number, params })
          const label = state.labels.find((row: any) => row.scanPageNo === number)?.label
          const text = label ? '合成资料，原书第' + label + '页。' : '合成资料，扫描第' + number + '页。'
          state.clipboard = text
          return { copied: true, text }
        },
        onFlushRequested: (callback: () => Promise<void>) => { (window as any).__readerQa.flush = callback; return () => {} },
        onChanged: (callback: (value: any) => void) => { listeners.push(callback); return () => { const at = listeners.indexOf(callback); if (at >= 0) listeners.splice(at, 1) } },
        cancel: async () => ({ cancelled: true }),
        request: async (operation: string, params: any) => {
          const number = pageNumber(params), item = state.pages[number]
          calls.push({ operation, page: number, params: JSON.parse(JSON.stringify(params)) })
          if (operation === 'page') {
            if (state.failPage === number) throw new Error('合成第' + number + '页读取失败')
            if (number === 1 && sessionStorage.getItem('reader-qa-long-markdown')) {
              const response = await fetch('/qa-reader-long-body.md')
              if (!response.ok) throw new Error('合成长 Markdown 读取失败')
              const text = await response.text()
              const totalChars = text.length - (text.match(/[\uD800-\uDBFF][\uDC00-\uDFFF]/g)?.length || 0)
              return { ...metadata(number), textVersion: hash(item.revision), segments: [{ text, hit: false }], totalChars, nextOffset: totalChars }
            }
            const snapshot = JSON.parse(JSON.stringify(item))
            if (number === 2) await new Promise(resolve => setTimeout(resolve, 250))
            if (number === 3) await new Promise(resolve => setTimeout(resolve, 40))
            const keyword = params.query?.keyword === searchTerm ? searchTerm : ''
            const position = keyword ? snapshot.text.indexOf(keyword) : -1
            const highlighted = position < 0 ? [{ text: snapshot.text, hit: false }] : [
              { text: snapshot.text.slice(0, position), hit: false }, { text: keyword, hit: true }, { text: snapshot.text.slice(position + keyword.length), hit: false },
            ].filter(part => part.text)
            return { ...metadata(number), textVersion: hash(snapshot.revision), segments: highlighted,
              totalChars: Array.from(snapshot.text).length, nextOffset: Array.from(snapshot.text).length }
          }
          if (operation === 'changes') return { generation, token: String(state.token) }
          if (operation === 'identity') return { generation, libraryUuid: 'library-one', doc: { id: 1, uuid: 'document-one', title: doc.title },
            pages: [1, 2, 3, 4].map(page => ({ id: page, pageNo: page, uuid: 'page-' + page, textVersion: hash(state.pages[page].revision) })), total: 4, offset: 0, nextOffset: 4 }
          if (operation === 'hit-pages') return { generation, docId: 1, documentUuid: 'document-one', libraryUuid: 'library-one',
            rows: params.pages.map((pageNo: number) => ({ pageNo, label: null, snippet: state.pages[pageNo].text.slice(0, 100) })) }
          if(operation==='hit-analysis') {
            const pages=params.pages||[2,3,4]
            const units=state.hitUnits||pages.map((pageNo:number)=>({id:'section-'+pageNo,pageNo,pageId:pageNo,pageUuid:'page-'+pageNo,label:null,textVersion:hash(state.pages[pageNo].revision),from:0,to:Array.from(state.pages[pageNo].text).length,number:1,path:['第'+pageNo+'章'],kind:'paragraph',count:1,terms:{[searchTerm]:1},range:{start:Math.max(0,state.pages[pageNo].text.indexOf(searchTerm)),end:Math.max(0,state.pages[pageNo].text.indexOf(searchTerm))+searchTerm.length},snippet:state.pages[pageNo].text.slice(0,100),segments:[{text:state.pages[pageNo].text.slice(0,100),hit:true}]}))
            const base={generation,docId:1,documentUuid:'document-one',libraryUuid:'library-one',documentRevision:0,count:units.length,terms:[{text:searchTerm,count:units.length}],paragraphs:units.length,pages,matches:true}
            if(params.operation==='summary')return base
            if(params.operation==='occurrences') {
              const unit=units.find((row:any)=>row.id===params.unit_id)!
              return {...base,rows:[{range:unit.range,term:searchTerm,index:0}],offset:0,nextOffset:1,total:1,pageNo:unit.pageNo,pageId:unit.pageId,textVersion:unit.textVersion,unitId:unit.id}
            }
            const offset=params.offset||0,limit=params.limit||20
            return {...base,rows:units.slice(offset,offset+limit),offset,total:units.length,nextOffset:Math.min(offset+limit,units.length)}
          }
          if (operation === 'annotations-list') return { rows: marks(number), total: marks(number).length, offset: 0 }
          if (operation === 'annotations-upsert') {
            const annotation = { ...params.annotation, id: params.annotation.id || crypto.randomUUID(), pageId: number, status: 'resolved' }
            state.marks[number] = [...marks(number).filter((mark: any) => mark.id !== annotation.id), annotation]
            changed('annotations-upsert', number); return { saved: true, row: annotation }
          }
          if (operation === 'annotations-remove') { state.marks[number] = marks(number).filter((mark: any) => !(params.ids || [params.id]).includes(mark.id)); changed(operation, number); return { removed: 1 } }
          if (operation === 'draft-put') {
            if (state.failDraftPut) throw new Error('合成草稿无法持久化')
            const old = state.drafts[params.draft_id]
            const body = params.offset ? (old?.text || '') + params.text : params.text
            state.drafts[params.draft_id] = { draftId: params.draft_id, docId: 1, pageId: number, pageUuid: 'page-' + number, seq: params.seq, baseVersion: params.base_version,
              text: body, annotations: params.annotations || [], state: 'open', updatedAt: '合成草稿', totalChars: Array.from(body).length }
            persist(); return { saved: !!params.complete, draftId: params.draft_id, seq: params.seq }
          }
          if (operation === 'draft-list') { const rows = Object.values(state.drafts).filter((draft: any) => draft.state === 'open'); return { rows, total: rows.length, offset: 0 } }
          if (operation === 'draft-get') { const draft = state.drafts[params.draft_id]; return { draft: draft?.state === 'open' ? draft : null, nextOffset: draft?.totalChars || 0, totalChars: draft?.totalChars || 0 } }
          if (operation === 'draft-discard') { if (state.drafts[params.draft_id]) state.drafts[params.draft_id].state = 'closed'; persist(); return { discarded: true } }
          if (operation === 'commit') {
            if (params.expected_version !== hash(item.revision)) return { ...resultText(number), saved: false, conflict: true }
            const draft = state.drafts[params.draft_id]
            state.previous[number] = item.text; item.text = params.text ?? draft.text; item.revision++
            state.marks[number] = params.annotations || []; if (draft) draft.state = 'closed'
            changed('commit', number); return resultText(number, params.commit_id)
          }
          if (operation === 'previous') { const text = state.previous[number] || ''; return { available: state.previous[number] !== undefined, text, textVersion: hash(123),
            currentTextVersion: hash(item.revision), nextOffset: Array.from(text).length, totalChars: Array.from(text).length } }
          if (operation === 'restore') { const previous = state.previous[number]; state.previous[number] = item.text; item.text = previous; item.revision++; changed('restore', number); return resultText(number, params.commit_id) }
          if (operation === 'outline-list') return { rows: state.outline, total: state.outline.length, offset: 0, nextOffset: state.outline.length }
          if (operation === 'outline-upsert') {
            const row = params.row || params, saved = { id: row.id || state.outline.length + 1, title: row.title, kind: row.kind || 'outline', parentId: row.parent_id || null,
              order: row.order || 0, level: row.parent_id ? 2 : 1, pageId: Number(row.page_id || row.page_no), pageNo: Number(row.page_id || row.page_no), pageLabel: null }
            state.outline = [...state.outline.filter((entry: any) => entry.id !== saved.id), saved]; changed(operation); return { saved: true, row: saved }
          }
          if (operation === 'outline-remove') { state.outline = state.outline.filter((entry: any) => entry.id !== params.id); changed(operation); return { removed: 1 } }
          if (operation === 'labels-list') {
            const rows = params.scan_page_no ? state.labels.filter((row: any) => row.scanPageNo === params.scan_page_no) : state.labels
            return { rows, total: rows.length, offset: 0, nextOffset: rows.length }
          }
          if (operation === 'labels-set') {
            const row = { scanPageNo: params.scan_page_no, label: params.label, volume: params.volume, issue: params.issue }
            state.labels = [...state.labels.filter((entry: any) => entry.scanPageNo !== row.scanPageNo), row]; changed(operation); return { saved: true, ...row }
          }
          if (operation === 'labels-preview') {
            const token = params.token || 'labels-' + state.token++
            if (!params.token) labelPreviews.set(token, Array.from({ length: params.to_scan_page - params.from_scan_page + 1 }, (_, index) => {
              const scanPageNo = params.from_scan_page + index
              const oldLabel = state.labels.find((row: any) => row.scanPageNo === scanPageNo)?.label || null
              const skipped = params.mode === 'shift' && !/^-?\d+$/.test(oldLabel || '')
              const value = params.mode === 'anchor' ? scanPageNo + params.book_page - params.scan_page : Number(oldLabel) + params.delta
              const newLabel = skipped ? oldLabel : value > 0 ? String(value) : 'front-' + scanPageNo
              const same = !skipped && oldLabel === newLabel
              const blocked = !skipped && oldLabel !== null && !same && params.overwrite === false
              return { scanPageNo, oldLabel, newLabel, skipped: skipped || same || blocked,
                action: skipped ? 'skipped' : same ? 'unchanged' : blocked ? 'conflict' : oldLabel === null ? 'add' : 'replace' }
            }))
            const rows = labelPreviews.get(token)!
            return { token, rows: rows.slice(params.offset, params.offset + params.limit), total: rows.length,
              samples: [rows[0], rows[rows.length - 1]],
              added: rows.filter(row => row.action === 'add').length, replaced: rows.filter(row => row.action === 'replace').length,
              unchanged: rows.filter(row => row.action === 'unchanged').length,
              conflicts: rows.filter(row => row.oldLabel !== null && row.oldLabel !== row.newLabel && row.action !== 'skipped').length,
              updates: rows.filter(row => !row.skipped).length, offset: params.offset, nextOffset: Math.min(rows.length, params.offset + params.limit) }
          }
          if (operation === 'labels-apply') {
            const rows = labelPreviews.get(params.token)!
            for (const row of rows.filter(row => !row.skipped)) {
              state.labels = [...state.labels.filter((item: any) => item.scanPageNo !== row.scanPageNo), { scanPageNo: row.scanPageNo, label: row.newLabel }]
            }
            changed(operation)
            return { applied: rows.filter(row => !row.skipped).length, skipped: rows.filter(row => row.skipped).length }
          }
          if (operation === 'source-alignment') return { alignment: state.autoAlignment || null }
          if (operation === 'resolve') {
            const mapped = params.file_id ? state.sourceMaps?.[String(params.file_id) + ':' + params.source_page_no]
              ?? (params.file_id === 1 && params.source_page_no <= 2 || params.file_id === 2 && params.source_page_no <= 4 ? params.source_page_no : undefined) : number
            if (!mapped) return { resolved: false, status: 'needs_review', docId: 1, ranges: [] }
            return { resolved: true, status: 'resolved', docId: 1, pageId: mapped, pageNo: mapped, pageUuid: 'page-' + mapped,
              textVersion: hash(state.pages[mapped].revision), ranges: params.selector?.ranges || [] }
          }
          if (operation === 'citation') return { text: '合成资料，扫描第' + number + '页。', location: { libraryUuid: 'library-one', documentUuid: 'document-one', pageUuid: 'page-' + number, pageId: number, docId: 1, page: number, textVersion: hash(item.revision) } }
          if (operation === 'sources') return { rows: [], total: 0, offset: 0 }
          if (operation === 'source-map') { state.sourceMaps[String(params.file_id) + ':' + params.source_page_no] = number; persist()
            return { saved: true, ...metadata(number), sourceRefs: [{ fileId: params.file_id, sourcePageNo: params.source_page_no, role: 'comparison' }] } }
          throw new Error('Unhandled synthetic reader operation: ' + operation)
        },
      },
    }
    ;(window as any).__readerQa = { state, calls }
    ;(window as any).shiliao = api
    persist()
  }, book)
}
