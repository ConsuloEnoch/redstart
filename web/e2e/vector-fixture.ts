import type { VectorPassagesResponse, VectorSearchResponse, VectorStatusResponse } from '../electron/contracts'

const mockDoc = (id: number, title: string) => ({
  id,
  uuid: `doc-uuid-${id}`,
  readerRevision: 1,
  title,
  author: '张编者',
  publisher: '中华书局',
  place: '上海',
  archive: '',
  identifier: '',
  isbn: '',
  type: '档案',
  year: 1935,
  pages: 10,
  ocrDone: 10,
  vectorDone: 8,
  vectorPartial: 0,
  vectorEligible: 10,
  vectorSkipped: 0,
  vectorComplete: false,
  tag: '经济',
  confirmed: true,
  body: '',
  searchPages: [],
})

export const readyStatus = (generation = 'gen-1'): VectorStatusResponse => ({
  generation,
  state: 'ready',
  reason: '',
  indexKind: 'chunk',
  spaceId: 'space-v3:test:16',
  dimension: 16,
  service: {
    serviceId: 'emb-1',
    serviceName: 'Qwen Embed',
    provider: '阿里云百炼',
    protocol: 'dashscope',
    model: 'text-embedding-v4',
    dimension: 16,
    revision: 'rev-1',
    spaceId: 'space-v3:test:16',
    maxInputTokens: 512,
    queryPrefixBytes: 0,
  },
  coverage: {
    totalDocs: 3,
    eligiblePages: 30,
    pendingOcrPages: 0,
    vectorUnits: 40,
    coveredDocs: 2,
    coveredPages: 24,
    uncoveredDocs: 1,
    partialCoverage: true,
    libraryVectorUnits: 40,
    embedCandidateIds: [3],
    embedCandidatesTruncated: false,
  },
  scopeEmpty: false,
  libraryUuid: 'lib-uuid-1',
  dbEpoch: 'ep-1',
})

export const searchResult = (query = '上海铁路融资', limit: 10 | 20 | 50 = 20): VectorSearchResponse => ({
  generation: 'gen-1',
  queryId: 'q-1',
  query,
  limit,
  total: 1,
  cachedTotal: 1,
  matchedDocsTotal: 1,
  scannedUnits: 40,
  encodeMs: 12.5,
  scanMs: 3.1,
  reusedCache: false,
  stale: false,
  emptyReason: null,
  indexKind: 'chunk',
  spaceId: 'space-v3:test:16',
  dbEpoch: 'ep-1',
  service: readyStatus().service,
  coverage: readyStatus().coverage,
  rows: [
    {
      rank: 1,
      docId: 99,
      score: 0.91,
      granularity: 'chunk',
      passageCount: 6,
      document: mockDoc(99, '沪宁铁路筹款档'),
      bestPassage: {
        chunkId: 'c-1',
        granularity: 'chunk',
        score: 0.91,
        text: '沪宁铁路筹款原文片段，跨第一页与第二页。',
        snippet: '沪宁铁路筹款原文片段，跨第一页与第二页。',
        pageNo: 1,
        bookPageLabel: '页 1',
        pageNos: [1, 2],
        spans: [
          {
            libraryUuid: 'lib-uuid-1',
            documentUuid: 'doc-uuid-99',
            pageUuid: 'page-uuid-1',
            docId: 99,
            pageId: 101,
            pageNo: 1,
            bookPageLabel: '页 1',
            sourceFileId: 1,
            textVersion: 'a'.repeat(64),
            ranges: [{ start: 0, end: 12 }],
          },
          {
            libraryUuid: 'lib-uuid-1',
            documentUuid: 'doc-uuid-99',
            pageUuid: 'page-uuid-2',
            docId: 99,
            pageId: 102,
            pageNo: 2,
            bookPageLabel: '页 2',
            sourceFileId: 1,
            textVersion: 'b'.repeat(64),
            ranges: [{ start: 0, end: 8 }],
          },
        ],
      },
    },
  ],
})

/** Two separate reports on one page of one synthetic issue. Only the first has a duplicate. */
export function passageResult(limit: 10 | 20 | 50 = 20): VectorSearchResponse {
  const base = searchResult('铁路筹款', limit)
  const row = base.rows[0]
  const document = {
    ...row.document, title: '合成日报 · 1935 年第 7 期', type: '报刊', author: '合成报馆',
    vectorDone: row.document.pages, vectorComplete: true,
  }
  const rows = ['商会召开铁路筹款大会，议定认股办法。', '铁路局公布公债发行日期与筹款进度。'].map((text, i) => {
    const score = i === 0 ? 0.92 : 0.84
    const start = i === 0 ? 12 : 216
    const span = { ...row.bestPassage.spans[0], bookPageLabel: '第 2 版', ranges: [{ start, end: start + text.length }] }
    return {
      ...row, rank: i + 1, score, hitId: 'hit-' + i, groupId: 'group-' + i, document, passageCount: 2 - i,
      bestPassage: {
        ...row.bestPassage, score, chunkId: 'chunk-' + i, text, snippet: text,
        spans: [span], bookPageLabel: span.bookPageLabel, pageNos: [1],
      },
    }
  })
  return { ...base, queryId: 'q-passages', rankBy: 'passage', total: 2, cachedTotal: 2, rows }
}

export function overlapBatch(result: VectorSearchResponse): VectorPassagesResponse {
  const first = result.rows[0]
  const passage = first.bestPassage
  const text = '本埠消息。' + passage.text
  const span = passage.spans[0]
  return {
    generation: result.generation, queryId: result.queryId, groupId: first.groupId, docId: first.docId,
    granularity: 'chunk', offset: 0, limit: 5, total: 1, hasMore: false, stale: false,
    passages: [{
      ...passage, score: 0.87, chunkId: 'chunk-overlap', text, snippet: text,
      spans: [{ ...span, ranges: [{ start: 7, end: span.ranges[0].end }] }],
    }],
  }
}
