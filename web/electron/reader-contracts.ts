import type { PageResponse } from './contracts'

/** The reader bridge deliberately exposes only these operations, never SQL or paths. */
export const READER_OPERATIONS = [
  'page', 'identity', 'hit-pages', 'hit-analysis', 'sources', 'source-alignment', 'source-map', 'changes', 'resolve', 'citation',
  'draft-put', 'draft-get', 'draft-list', 'draft-discard',
  'commit', 'previous', 'restore',
  'outline-list', 'outline-upsert', 'outline-move', 'outline-remove', 'outline-import',
  'labels-list', 'labels-set', 'labels-preview', 'labels-apply',
  'annotations-list', 'annotations-upsert', 'annotations-remove',
] as const

export type ReaderOperation = typeof READER_OPERATIONS[number]
/** Persisted half-open positions count Unicode code points, not UTF-16 units. */
export interface TextRange { start: number; end: number }
export interface ReaderSelection {
  ranges: TextRange[]
  exact: string
  displayExact?: string
  prefix: string
  suffix: string
}
export interface ReaderAnnotation extends ReaderSelection {
  id: string
  pageId: number
  textVersion: string
  kind: 'highlight' | 'underline' | 'note'
  color?: string
  note: string
  status: 'resolved' | 'needs_review' | 'orphaned'
  /** Created in an uncommitted draft, not an older formal mark deleted elsewhere. */
  draftOnly?: boolean
  /** Explicit draft removal retains its formal snapshot for conflict checks. */
  deleted?: boolean
}
export interface ReaderSourceRef { fileId: number; sourcePageNo: number | null; role: string }
export interface ReaderSourceAlignment { fileId: number; pageCount: number; sourceHash: string }
export interface ReaderPageLabel { scanPageNo: number; label: string }
export interface ReaderPageResponse extends Omit<PageResponse, 'doc'> {
  doc: { id: number; title: string; pages: number; readerRevision?: number; itemTime?: import('../src/catalogueAdmin').ItemTime | null }
  pageId: number
  pageUuid: string
  documentUuid: string
  libraryUuid: string
  textFormat: 'plain' | 'markdown'
  sourceRefs?: ReaderSourceRef[]
}
export interface ReaderLocation {
  libraryUuid: string
  documentUuid: string
  pageUuid: string
  docId?: number
  pageId?: number
  page?: number
  sourceFileId?: number
  sourcePageNo?: number
  textVersion?: string
  ranges?: TextRange[]
  exact?: string
  prefix?: string
  suffix?: string
}
export interface ReaderCommitResult {
  saved: boolean
  conflict?: boolean
  replayed?: boolean
  commitTextVersion?: string
  textVersion: string
  text: string
  pageId: number
  pageUuid: string
  commitId: string
  previousAvailable: boolean
  annotations?: ReaderAnnotation[]
  annotationsTotal?: number
  draftClosed?: boolean
  draftWarning?: string
}
export interface ReaderChange { generation: string; docId?: number; pageId?: number; kind: string }
export interface ReaderApi {
  request<T = any>(operation: ReaderOperation, params: Record<string, unknown>, requestId?: string): Promise<T>
  cancel(requestId: string): Promise<{ cancelled: boolean }>
  onChanged(callback: (change: ReaderChange) => void): () => void
  onFlushRequested(callback: () => Promise<void>): () => void
  copyCitation?(params: Record<string, unknown>): Promise<{ copied: boolean; text: string }>
}
