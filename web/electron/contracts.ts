export const PROTOCOL_VERSION = 1 as const

export interface TaskSnapshot {
  task_id: string | null
  state: 'idle' | 'pending' | 'running' | 'pausing' | 'paused' | 'stopping' | 'interrupted' | 'done' | 'partial' | 'cancelled' | 'failed'
  sequence: number
  completed: number
  total: number
  message: string
  title?:string;active_count?:number;pending_count?:number;concurrency_limit?:number;running_count?:number
  concurrency_mode?:'auto'|'manual';concurrency_requested?:number|null;automatic_concurrency_limit?:number
  pausable?:boolean;files?:TaskFile[];file_count?:number;file_offset?:number
  kind?:string;job_id?:number|null;library_generation?:string|null;phase?:string;result?:Record<string,any>|null;error?:string|null;failed_pages?:number;logs?:string[];session_id?:string
  submission_id?:string;logical_task_id?:string;document_id?:number|null
  requires_recovery?:boolean;retryable?:boolean;retry_blocked_reason?:string;intent_pending?:boolean
  missing_pages?:number;progress_unit?:'page'|'chunk';control_error?:string|null
  maintenance_detail?:{
    completed:number;total:number;unit:string;elapsed:number
    eta_seconds?:number|null;step_eta_seconds?:number|null
  }
}
export interface TaskFile {id:string;name:string;title:string;bytes:number;bytes_done:number;file_id?:number|null;document_id?:number;completed:number;total:number;failed?:number;state:string;phase:string;message?:string;unit?:'page'|'chunk';ocr_total?:number;ocr_completed?:number;ocr_failed?:number;ocr_missing?:number;ocr_error?:string}
export interface SourceResource {file_id:number;document_id:number;title:string;name:string;format:string;bytes:number;generation:string;url:string;digest?:string}

export interface HostBootstrap {
  mode: 'electron'
  connected: boolean
  renderer: 'electron-chromium'
  version: string
  trayReady: boolean
  singleInstanceReady: boolean
  protocol: number
  error: string
}

export interface NativeViewRect {
  id: string
  kind: 'help'
  visible: boolean
  x: number
  y: number
  width: number
  height: number
}

export interface ElectronWorkspacePayload {
  layout: unknown
  preferences: unknown
}

export interface PathGrant {id:string;name:string;displayPath:string;kind:'parent'|'library'|'file'|'source-directory'|'model-config'}
export type ImportEngine='store'|'text'|'cpu'|'profile'
export interface RequestChunkingConfig {mode:'auto'|'custom';pages_per_chunk:number|null}
export interface ParserBusinessConfig {enabled:boolean;model_id:string|null;ocr_mode:'auto'|'force'|'off';language:string;enable_table:boolean;enable_formula:boolean;page_range:string|null;request_chunking:RequestChunkingConfig}
export interface TextChunkingConfig {mode:'auto'|'balanced'|'custom'|'structured';size:number;overlap:number}
export interface EmbeddingBusinessConfig {enabled:boolean;model_id:string|null;dimension:number|null;max_input_tokens:number|null;text_chunking:TextChunkingConfig}
export interface IngestionConfig {parser:ParserBusinessConfig;embedding:EmbeddingBusinessConfig}
export type TaskConcurrencyPreference={mode:'auto'}|{mode:'manual';limit:number}
export interface TaskConcurrencySettings {mode:'auto'|'manual';limit:number;automatic_limit:number;configured_limit:number|null;running_count:number;pending_count:number}
export interface PendingImportJob {job_id:number;lineage_id:number;kind:'ingest'|'reocr'|'embed'|'attach';title:string;status:string;created_at:string;interrupted:boolean;retryable:boolean;retry_blocked_reason?:string;file_count:number;summary:string;service_summary:string[];unknown_pages:number;content_error_pages:number;transport_error_pages:number;last_error:string|null;unknown_requests:number;missing_pages:number;issues:Array<{stage:'ocr'|'embedding'|'upload';message:string;pages?:number}>}
export interface PendingImportJobs {generation:string;total:number;offset:number;rows:PendingImportJob[]}
export interface TaskRetryOptions {mode:'snapshot'|'current';ingestion?:IngestionConfig;service_revisions?:Record<string,string>;remote_confirmed:true;resubmit_unknown?:boolean}
export type OcrScope='pending_only'|'failed_only'|'selected_pages'|'all'
export interface ProcessingSelection {ocr_preview_id?:string;embedding_page_range?:string;segment_model_id?:string;allow_segmentation?:boolean;ocr_reprocess?:{scope:OcrScope;include_corrected:boolean;confirmed:boolean};ingestion?:IngestionConfig;service_revisions?:Record<string,string>;remote_confirmed?:boolean;resume_job_id?:number;profile_id?:string;profile_revision?:string}
export type ModelServiceType='ocr'|'embedding'|'llm'|'multimodal_embedding'|'rerank'
export type ModelServiceProvider=string
export interface ModelCapabilities {supports_ocr_mode?:boolean;supported_ocr_modes?:string[];supports_language?:boolean;languages?:string[];supported_languages?:string[];supports_table?:boolean;supports_formula?:boolean;supports_page_range?:boolean;supported_dimensions?:number[];default_dimension?:number|null;max_input_tokens?:number|null;recommended_pages_per_request?:number;max_pages_per_request?:number;per_file_pages?:number;max_bytes?:number;[key:string]:unknown}
export interface ModelServiceInput {schema_version?:number;id?:string;name:string;type:ModelServiceType;provider:ModelServiceProvider;protocol?:string;model:string;base_url:string;workspace_id?:string;region?:string;bailian_direct?:boolean;mineru_direct?:boolean;enabled:boolean;capabilities?:{max_input_tokens?:number|null};query_prefix?:string;document_prefix?:string}
export interface ModelService extends Omit<ModelServiceInput,'id'|'capabilities'> {id:string;schema_version:number;protocol:string;capabilities:ModelCapabilities;key_set?:boolean;credential_present?:boolean;credential_source?:string;enabled:boolean;archived?:boolean;revision:string;file_revision:string;source_path?:string;created_at?:string;updated_at?:string;test?:Record<string,any>|null;[key:string]:unknown}
export interface ModelServicePreset {id:string;name:string;type:ModelServiceType;provider:ModelServiceProvider;protocol:string;model:string;base_url:string;region?:string;capabilities?:ModelCapabilities;hint?:string}
export interface ModelServiceList {services:ModelService[];errors:ModelProfileError[];presets?:ModelServicePreset[]}
export type ProcessingRole='vision'|'embedding'
export type ModelDeployment='local'|'cloud'
export interface ProcessingRuntime {python?:string;cache_dir?:string;device?:'auto'|'cpu'|'gpu';offline?:boolean;[key:string]:unknown}
export interface ProcessingModel {adapter:string;deployment?:ModelDeployment;provider?:string;model:string;device?:'auto'|'cpu'|'gpu';python?:string;cache_dir?:string;model_dir?:string;model_revision?:string;offline?:boolean;lang?:string;timeout:number;retries?:number;base_url?:string;key_ref?:string;key_env?:string;dim?:number;max_tokens?:number;query_prefix?:string;document_prefix?:string;det_model_dir?:string;rec_model_dir?:string;chunk_pages?:number;chunk_mb?:number;concurrency?:number;batch_size?:number;cpu_threads?:number;det_limit_side_len?:number;render_dpi?:number;options?:Record<string,unknown>;[key:string]:unknown}
export interface ProcessingProfile {id:string;name:string;workers:number;revision?:string;file_revision?:string;source_path?:string;schema_version?:number;runtime?:ProcessingRuntime;local_instances?:number;vectorize:boolean;vision?:ProcessingModel;embedding?:ProcessingModel;remote?:boolean;role_remote?:Record<string,boolean>;role_paused?:Record<string,boolean>;paused?:boolean;key_set?:Record<string,boolean>;available?:boolean;message?:string;[key:string]:unknown}
export interface ModelAdapterDescriptor {roles?:Array<'ocr'|'vision'|'embedding'>;role?:'ocr'|'vision'|'embedding';label?:string;execution:'python'|'http';transport?:string;fields:string[];options?:string[];capabilities?:Record<string,unknown>;defaults?:Record<string,unknown>;alias_of?:string}
export interface ModelProfileError {id?:string;source_path:string;message:string}
export interface ModelListResponse {profiles:ProcessingProfile[];providers:Record<string,{kind:string;role:string}>;adapters?:Record<string,ModelAdapterDescriptor>;default_id?:string|null;configuration_file?:string;errors?:ModelProfileError[]}
export interface DeletePreview {
  token: string
  rows: { id: number; title: string; page_count: number }[]
  pages: number
  draftCount: number
  keep_files: boolean
  confirmation_required: boolean
}
export interface RecentLibrary extends PathGrant {available?:boolean;unavailableReason?:string}
export interface LibrarySnapshot {mode:'none'|'demo'|'ready'|'needs_upgrade';generation:string;path:string|null;name:string;schema_version:number|null;target_schema:number|null;pending_migrations:number[];counts:Record<string,number>;deferredCounts?:string[];warnings:string[];indexWarnings?:string[];libraryUuid?:string|null}
export interface LibraryIndexStatus {
  missing_indexes: string[]
  legacy_pages: number
  pages: number
  database_bytes: number
  free_bytes: number
  optimizeToken?: string
  rebuildToken: string
}
export type FolderMode = 'by_subfolder' | 'by_file' | 'single_doc'
export type ImportMetadata = Partial<Record<'author'|'doc_type'|'pub_year'|'publisher'|'source_archive'|'identifier',string>> & {tags?:string[]}
export interface ImportUnit {id:string;grant_id?:string|null;source_label?:string;title:string;existing_title:boolean;files:number;pages:number;bytes:number;duplicate:number;unsupported:number;needs_ocr:boolean;formats:string[];errors:string[]}
export interface ImportPlan {id:string;generation:string;files:number;duplicate:number;unsupported:number;new_bytes:number;free_bytes?:number;total_units:number;offset:number;units:ImportUnit[];excluded_total?:number;excluded?:Array<{path:string;reason:string}>}
export interface ImportAssignment {id:string;title:string;metadata?:ImportMetadata;source_id?:string;file_ids?:string[];group_id?:string;body_source?:'text'|'ocr'}
export interface ImportPlanFile {id:string;name:string;relative:string;format:string;pages:number;bytes:number;status:string;error?:string|null}
export interface ImportPlanFiles {plan_id:string;unit_id:string;total:number;offset:number;rows:ImportPlanFile[]}
export interface ImportReviewUnit extends ImportUnit {status:'ready'|'blocked'|'duplicate';reasons:string[];route:'text'|'ocr'|'store';document_id?:number|null;body_source?:'text'|'ocr';requires_body_source?:boolean}
export interface OcrEstimate {
  selected: number; local: number; planned: number; fragments: number
  model: string | null; seconds: number | null
  embedding?: {
    model: string; dimension: number; eligible_pages: number; unknown_pages: number
    skipped_empty: number; estimated_chunks: number; estimated_batches: number
    characters: number; budget_limited: boolean
  }
}
export interface OcrPreview extends OcrEstimate {
  generation: string
  token: string
  eligible_documents: number
  skipped_documents: number
  excluded_documents: number
  excluded: Array<{ id: number; reason: string }>
  target_pages: number
  protected: number
  cached: number
  resumable: number
  unknown: number
}
export interface OcrPending {
  generation: string
  epoch: string
  ids: number[]
  pending_pages: number
  failed_pages: number
}
export interface TaskFailures {
  generation: string
  submission_id: string
  offset: number
  total: number
  rows: Array<{
    job_id: number
    status: 'failed' | 'partial'
    title: string
    page_no: number | null
    stage: string
    reason: string
  }>
}
export interface EmbeddingPreview {
  segmentation_pages?: number; segmentation_characters?: number; requires_selection?: boolean
  generation: string; epoch: string; model: string; dim: number
  switches_index: boolean; excluded_documents: number; source_files: number
  eligible_pages: number; unavailable_pages: number; skipped_empty: number
  total_chunks: number; reused_chunks: number; pending_chunks: number
  pending_characters: number; estimated_batches: number; batch_size: number
}
export interface OcrBatchUsage {
  measured_fragments?: number; file_bytes?: number; largest_file_bytes?: number
  review_pages?: number; note_blocks?: number; first_review?: { doc_id: number; page: number } | null
  documents?: number; done_documents?: number; problem_documents?: number; cancelled_documents?: number
  recorded: boolean
  submission_id: string; number: number; title: string; models: string[]; attempts: number; pages: number
  reused: number; reused_fragments: number; resumed: number; failed: number; unknown: number
  completed: number; active: boolean; planned: number; remaining_seconds: number | null
}
export interface ImportReview {estimated_body_seconds?:number;plan_id:string;generation:string;revision:string;total:number;offset:number;units:ImportReviewUnit[];ready_count:number;blocked_count:number;duplicate_count:number;usage?:OcrEstimate;space?:Array<{volume:string;required_bytes:number;free_bytes:number}>}
export interface ImportSubmission {skipped_count?:number;skipped_ids?:string[];window_count?:number;submission_id:string;state:'accepted';accepted_count:number;rejected_count:number;accepted_ids:string[];tasks:TaskSnapshot[];rejected:Array<{id:string;reason:string}>;task_count:number;task_total:number;total:number;task_offset:number}
export type DocumentTaskStatus='all'|'pending'|'running'|'paused'|'attention'
export interface DocumentTaskPage {generation:string;total:number;offset:number;rows:TaskSnapshot[];counts:Record<DocumentTaskStatus,number>;session_id:string;sequence:number}
export type TaskBatchAction = 'pause' | 'resume' | 'cancel' | 'recover' | 'retry_failed'
export interface DocumentTaskBatch {
  service_paused?: number
  submission_id: string
  number: number
  kind: 'ingest' | 'reocr' | 'embed'
  title: string
  models: string[]
  total: number
  done: number
  cancelled: number
  running: number
  pending: number
  interrupted: number
  stopping: number
  targets: Record<TaskBatchAction, number[]>
}
export interface TaskBatchResult {
  generation: string
  submission_id: string
  action: TaskBatchAction
  applied: number
  uncertain: number
  blocked: number
  skipped: number
}
export interface ImportEstimate {generation:string;plan_id:string;engine:ImportEngine;files:number;documents:number;pages:number;new_bytes?:number;rows:Array<{id:string;min_seconds:number;max_seconds:number;pages:number;needs_ocr?:boolean}>;min_seconds:number|null;max_seconds:number|null;calibrated:false;warnings:string[];blocked:string|null}
export interface OcrStatus {cpu_available:boolean;mode:string;loaded:boolean;message:string}
export interface JobHistoryRow {
  can_archive?: boolean
  id: number
  kind: string
  status: string
  title?: string
  engine?: string | null
  note?: string | null
  created_at: string
  done_items: number
  skipped_items: number
  failed_items: number
  logical_task_id?: string | null
  document_id?: number | null
  resumable?: boolean
  interrupted?: boolean
}
export interface JobHistory {
  generation: string
  total: number
  rows: JobHistoryRow[]
}
export interface JobDetail {
  generation: string
  job: JobHistoryRow
  total: number
  items: {
    id: number
    item_path: string
    status: string
    document_id?: number | null
    error?: string | null
    reason?: string | null
  }[]
  failed_pages: { document_id: number; page_no: number; ocr_status: string }[]
  failure_notes: { created_at: string; detail: string }[]
}
export interface CatalogueSortProgress { stage?: 'order' | 'rows'; completed: number; total: number; epoch: string }
export interface CatalogueResponse {sortPending?:CatalogueSortProgress;editionOccurrences?:number;generation:string;rows:import('../src/domain/catalogue').CatalogueDocument[];total:number;ids:number[];totalHits:number;hits:Record<string,{pages:number[];labels:Record<string,string>;snippet:string;segments:Array<{text:string;hit:boolean}>;previews?:import('../src/domain/catalogue').HitPreview[];count?:number;bestPage?:number|null}>;publication:Array<{year:number|null;count?:number}>;types:string[];tags:string[];statistics?:import('../src/hitStatistics').QueryStatistics;analysisPending?:import('../src/hitStatistics').QueryStatistics}
export interface PageResponse {generation:string;doc:import('../src/domain/catalogue').CatalogueDocument;page:number;label:string|null;status:string;segments:Array<{text:string;hit:boolean}>;totalChars:number;nextOffset:number;textVersion:string}

export interface VectorFilters {
  title?: string
  author?: string
  archive?: string
  identifier?: string
  publisher?: string
  pub_place?: string
  customConditions?: import('../src/catalogueAdmin').CustomCondition[]
  docType: string
  tag: string
  isbn: string
  pubFrom: string
  pubTo: string
  unknownYearOnly: boolean
  itemTimeFrom?: string
  itemTimeTo?: string
  timeFrom: string
  timeTo: string
  confirmedOnly: boolean
}
export interface VectorServiceInfo {
  serviceId: string | null
  serviceName: string
  provider: string
  protocol: string
  model: string
  dimension: number | null
  revision: string | null
  spaceId: string | null
  maxInputTokens: number | null
  queryPrefixBytes: number
}
export interface VectorCoverageSummary {
  totalDocs: number
  eligiblePages: number
  pendingOcrPages: number
  editionOnlyDocs?: number
  vectorUnits: number
  coveredDocs: number
  coveredPages: number
  partialPages?: number
  timeExcludedPages?: number
  timeExcludedDocs?: number
  uncoveredDocs: number
  partialCoverage: boolean
  libraryVectorUnits: number
  embedCandidateIds: number[]
  embedCandidatesTruncated: boolean
}
export type VectorIndexKind = 'chunk' | 'legacy_page' | 'legacy_paused' | 'none'
export interface VectorStatusProgress {
  generation: string
  cursor: string
  coverageProgress: { completed: number; total: number }
  queryBinding?: { spaceId: string; service: VectorServiceInfo }
}
export type VectorReadyState = 'ready' | 'no_index' | 'no_vectors_in_scope' | 'scope_empty' | 'legacy_paused' | 'service_disabled' | 'service_mismatch'
export interface VectorStatusResponse {
  generation: string
  state: VectorReadyState
  reason: string
  indexKind: VectorIndexKind
  spaceId: string | null
  dimension: number | null
  service: VectorServiceInfo | null
  coverage: VectorCoverageSummary
  scopeEmpty: boolean
  libraryUuid: string | null
  dbEpoch: string | null
}
export interface VectorSpanLocation {
  libraryUuid: string
  documentUuid: string
  pageUuid: string
  docId: number
  pageId: number
  pageNo: number
  bookPageLabel: string | null
  sourceFileId: number | null
  textVersion: string
  ranges: Array<{ start: number; end: number }>
}
export type VectorSearchMode = 'exact' | 'fast'
export type VectorRetrieval = 'vector' | 'hybrid' | 'fulltext'
export type VectorScoreKind = 'cosine' | 'rrf' | 'rerank'
interface VectorEvidence {
  scoreKind?: VectorScoreKind
  retrieval?: VectorRetrieval
  lexicalRank?: number | null
  vectorRank?: number | null
  vectorScore?: number | null
  fusionScore?: number
}
export interface VectorPassage extends VectorEvidence {
  chunkId: string | null
  granularity: 'chunk' | 'page'
  score: number
  text: string
  snippet: string
  pageNo: number
  bookPageLabel: string | null
  pageNos: number[]
  spans: VectorSpanLocation[]
}
export interface VectorDocumentHit extends VectorEvidence {
  /** Only passage rankings have separate hit and overlap-group identities. */
  hitId?: string
  groupId?: string
  rank: number
  docId: number
  score: number
  granularity: 'chunk' | 'page'
  passageCount: number
  document: import('../src/domain/catalogue').CatalogueDocument
  bestPassage: VectorPassage
}
export type VectorRankBy = 'document' | 'passage'
/** Existing document ID (number) or an overlap group ID (string) in this query. */
export type VectorPassageTarget = number | string
interface VectorRequestBase {
  generation: string
  requestId: string
  limit: 10 | 20 | 50
}
export interface VectorRescanRequest extends VectorRequestBase {
  rescanQueryId: string
  searchMode: VectorSearchMode
}
export interface VectorSearchRequest extends VectorRequestBase {
  query: string
  rankBy?: VectorRankBy
  searchMode?: VectorSearchMode
  retrieval?: 'vector' | 'hybrid'
  lexicalQuery?: string
  rerankServiceId?: string
  rerankRevision?: string
  allowRerank?: boolean
  rerankLimit?: 20 | 50
  filters: VectorFilters
  scope: number[] | null
  reuseQueryId?: string
  expectedSpaceId?: string | null
  expectedServiceId?: string | null
  expectedServiceRevision?: string | null
}
export interface VectorSearchResponse extends VectorEvidence {
  generation: string
  queryId: string
  query: string
  rankBy?: VectorRankBy
  requestedMode?: VectorSearchMode
  searchMode?: VectorSearchMode
  fallbackReason?: string | null
  rerankStatus?: 'off' | 'applied' | 'fallback'
  rerankReason?: string | null
  rerankCandidates?: number
  rerankChars?: number
  indexBackend?: string
  limit: 10 | 20 | 50
  total: number
  cachedTotal: number
  matchedDocsTotal: number
  scannedUnits: number
  encodeMs: number
  scanMs: number
  reusedCache: boolean
  stale: boolean
  emptyReason: 'scope_empty' | 'no_vectors_in_scope' | null
  indexKind: VectorIndexKind
  spaceId: string | null
  dbEpoch: string | null
  service: VectorServiceInfo | null
  /** Only an exact, current snapshot may supply counts. The status endpoint owns the supplement list. */
  coverage: VectorCoverageSummary | null
  rows: VectorDocumentHit[]
}
export interface VectorPassagesResponse {
  generation: string
  queryId: string
  docId: number
  groupId?: string
  granularity: 'chunk' | 'page'
  total: number
  offset: number
  limit: number
  hasMore: boolean
  stale: boolean
  passages: VectorPassage[]
}
export interface VectorErrorPayload {
  code: string
  message: string
  retryable: boolean
  details?: Record<string, unknown>
}
export interface VectorSpaceList {
  generation: string
  currentSpaceId: string | null
  spaces: Array<{
    spaceId: string; modelId: string; dimension: number; mode: string
    size: number; overlap: number; activeChunks: number
    selected: boolean; available: boolean; reason: string; assisted?: boolean
  }>
}
export interface FastIndexStatus {
  generation: string
  pendingCleanup?: number
  action: 'status' | 'estimate' | 'build' | 'verify' | 'remove'
  backend: string
  state: 'ready' | 'missing' | 'stale' | 'corrupt' | 'unsupported' | 'empty'
  ready: boolean
  spaceId: string | null
  dimension: number
  units: number
  indexBytes: number
  requiredBytes: number
  freeBytes: number
  verified: boolean
  reason: string
}
export type VectorMaintenanceAction = 'spaces' | 'select' | FastIndexStatus['action']
export interface VectorMaintenanceRequest {
  generation: string
  requestId: string
  action: VectorMaintenanceAction
  spaceId?: string
}
export type VectorResultEnvelope<T> = { ok: true; result: T } | { ok: false; error: VectorErrorPayload }

export interface ZoteroLibraryDescriptor {
  type: 'user' | 'group'
  groupID?: number | null
  name?: string
  editable?: boolean
}
export interface ZoteroCollection {
  key: string
  path: string[]
}
export interface ZoteroCreator {
  creatorType: string
  name?: string
  firstName?: string
  lastName?: string
}
export interface ZoteroWordHandoffStatus {
  requestId: string
  state: 'pending' | 'prefilled' | 'inserted' | 'canceled' | 'superseded' | 'revoked' | 'expired' | 'pending_verify'
  rawState?: string
  expiresAt?: string | null
  remainingSeconds: number
  updatedAt?: string
  detail?: Record<string, unknown>
  history?: Array<Record<string, unknown>>
  targets?: Array<{ docId: number; title: string; key: string; library: ZoteroLibraryDescriptor }>
  instruction?: string
  supersededRequestId?: string | null
}
export interface ZoteroBridgeStatus {
  connected: boolean
  collectionsEnabled?: boolean
  schema: number
  pluginVersion: string | null
  zoteroVersion: string | null
  verified: boolean
  writeEnabled: boolean
  prefillEnabled: boolean
  instanceId: string | null
  libraries: ZoteroLibraryDescriptor[]
  pendingHandoff: ZoteroWordHandoffStatus | null
  error: string | null
  errorCode: string | null
}
export interface ZoteroLinkRecord {
  documentUuid: string
  instanceId: string
  library: ZoteroLibraryDescriptor
  itemKey: string
  itemType: string
  lastDateModified: string | null
  lastSnapshot: Record<string, any>
  managedFields: string[]
  status: 'linked' | 'needs_review'
  createdAt: string
  updatedAt: string
}
export interface ZoteroDocumentLinkRow {
  docId: number
  documentUuid: string
  title: string
  author: string
  pubYear: number | null
  dateDisplay: string
  docType: string
  publisher: string
  pubPlace: string
  isbn: string
  sourceArchive: string
  sourceCollection: string
  identifier: string
  status: 'unlinked' | 'linked' | 'needs_review'
  reviewReason: string | null
  link: ZoteroLinkRecord | null
  uncertainWrites: Array<{
    requestId: string
    operation: 'create' | 'update'
    itemKey: string
    library: ZoteroLibraryDescriptor
    errorMessage: string | null
    updatedAt: string
  }>
}
export interface ZoteroCandidateItem {
  key: string
  itemType: string
  title: string
  creators: ZoteroCreator[]
  date: string
  dateModified: string
  matchReason: 'isbn' | 'query'
  alreadyBound: boolean
}
export interface ZoteroCreatePreviewItem {
  docId: number
  documentUuid: string
  title: string
  alreadyLinked: boolean
  membership?: 'included' | 'available' | 'missing' | 'other_library' | null
  existingItemKey: string | null
  blockedReason?: string | null
  itemType: string
  fields: Record<string, string>
  creators: ZoteroCreator[]
  warnings: string[]
  managedFields: string[]
}
export interface ZoteroCreatePreview {
  previewToken: string
  collection?: ZoteroCollection | null
  generation: string
  instanceId: string
  library: ZoteroLibraryDescriptor
  syncNotice: string
  itemTypeLabels: Record<string, string>
  items: ZoteroCreatePreviewItem[]
}
export interface ZoteroUpdateDiffField {
  field: string
  localValue: any
  zoteroValue: any
  lastConfirmedValue: any
  conflict: boolean
  selected: boolean
}
export interface ZoteroUpdatePreviewItem {
  docId: number
  documentUuid: string
  title: string
  status: 'ready' | 'up_to_date' | 'unlinked' | 'needs_review' | 'read_only' | 'missing' | 'deleted'
  message?: string
  itemKey?: string
  itemType?: string
  library?: ZoteroLibraryDescriptor
  dateModified?: string | null
  warnings?: string[]
  diffs: ZoteroUpdateDiffField[]
}
export interface ZoteroUpdatePreview {
  previewToken: string
  generation: string
  instanceId: string
  syncNotice: string
  items: ZoteroUpdatePreviewItem[]
}
export interface ZoteroCommitResult {
  cancelled: boolean
  interrupted?: boolean
  results: Array<{
    docId: number
    documentUuid: string
    title: string
    status: string
    itemKey?: string
    requestId?: string
    errorCode?: string
    conflicts?: Array<Record<string, unknown>>
    updatedFields?: string[]
    reusedExisting?: boolean
    message: string
  }>
}
export type ZoteroResultEnvelope<T> = { ok: true; result: T } | { ok: false; error: VectorErrorPayload }

export type WindowMenuAction =
  | 'undo' | 'redo' | 'cut' | 'copy' | 'paste' | 'selectAll'
  | 'zoomIn' | 'zoomOut' | 'resetZoom' | 'toggleFullscreen' | 'minimize' | 'close'

export interface ElectronApi {
  windowMenu?: {
    run(action: WindowMenuAction): Promise<void>
    isFullScreen(): Promise<boolean>
    onFullScreenChanged(callback: (full: boolean) => void): () => void
  }
  reader?: import('./reader-contracts').ReaderApi
  vector?: {
    status(generation: string, filters?: Partial<VectorFilters>, scope?: number[] | null): Promise<VectorResultEnvelope<VectorStatusResponse>>
    statusPage?(generation: string, filters: Partial<VectorFilters>, scope: number[] | null, cursor?: string): Promise<VectorResultEnvelope<VectorStatusResponse | VectorStatusProgress>>
    search(request: VectorSearchRequest | VectorRescanRequest): Promise<VectorResultEnvelope<VectorSearchResponse>>
    maintenance?(request: VectorMaintenanceRequest): Promise<VectorResultEnvelope<VectorSpaceList | FastIndexStatus>>
    passages(generation: string, queryId: string, target: VectorPassageTarget, offset?: number, limit?: number): Promise<VectorResultEnvelope<VectorPassagesResponse>>
    cancel(requestId: string): Promise<{ requestId: string; cancelled: boolean }>
  }
  zotero?: {
    status(): Promise<ZoteroResultEnvelope<ZoteroBridgeStatus>>
    collections(generation: string, library: ZoteroLibraryDescriptor, instanceId: string): Promise<ZoteroResultEnvelope<{
      generation: string; instanceId: string; library: ZoteroLibraryDescriptor; collections: ZoteroCollection[]
    }>>
    links(generation: string, ids: number[]): Promise<ZoteroResultEnvelope<{ generation: string; currentInstanceId: string | null; rows: ZoteroDocumentLinkRow[] }>>
    search(generation: string, docId: number, library?: ZoteroLibraryDescriptor, query?: string, limit?: number): Promise<ZoteroResultEnvelope<{ docId: number; documentUuid: string; instanceId: string; library: ZoteroLibraryDescriptor; query: string; candidates: ZoteroCandidateItem[] }>>
    bind(generation: string, docId: number, library: ZoteroLibraryDescriptor, itemKey: string): Promise<ZoteroResultEnvelope<{ docId: number; documentUuid: string; link: ZoteroLinkRecord }>>
    previewCreate(generation: string, ids: number[], library: ZoteroLibraryDescriptor, overrides?: Record<string, unknown>, collection?: ZoteroCollection): Promise<ZoteroResultEnvelope<ZoteroCreatePreview>>
    commitCreate(generation: string, previewToken: string, overrides?: Record<string, unknown>, requestId?: string, selectedIds?: number[]): Promise<ZoteroResultEnvelope<ZoteroCommitResult>>
    previewUpdate(generation: string, ids: number[]): Promise<ZoteroResultEnvelope<ZoteroUpdatePreview>>
    commitUpdate(generation: string, previewToken: string, selections: Record<string, string[]>, requestId?: string): Promise<ZoteroResultEnvelope<ZoteroCommitResult>>
    reconcile(generation: string, requestId: string): Promise<ZoteroResultEnvelope<{ requestId: string; found: boolean; state: string; itemKey?: string; message: string }>>
    open(generation: string, docId: number): Promise<ZoteroResultEnvelope<{ docId: number; itemKey: string; opened: boolean }>>
    unlink(generation: string, ids: number[]): Promise<ZoteroResultEnvelope<{ removed: number; docIds: number[] }>>
    wordPrepare(generation: string, ids: number[], ttlSeconds?: number): Promise<ZoteroResultEnvelope<ZoteroWordHandoffStatus>>
    wordStatus(requestId: string): Promise<ZoteroResultEnvelope<ZoteroWordHandoffStatus>>
    wordRevoke(requestId: string): Promise<ZoteroResultEnvelope<{ requestId: string; revoked: boolean; state: string }>>
    exportFile(generation: string, ids: number[], format: 'bibtex' | 'csl-json'): Promise<ZoteroResultEnvelope<{ format: string; path: string; count: number }>>
    cancel(requestId: string): Promise<{ requestId: string; cancelled: boolean }>
  }
  host: {
    bootstrap(): Promise<HostBootstrap>
    diagnostics(): Promise<Record<string, unknown>>
    reportReady(details: Record<string, unknown>): Promise<{ accepted: boolean }>
    quitForTest?(): Promise<boolean>
    closeForTest?(): Promise<boolean>
    registerPathsForTest?(paths:string[],kind:PathGrant['kind']):Promise<PathGrant[]>
    consumePendingLocate?(): Promise<string | null>
    onLocate?(callback: (uri: string) => void): () => void
    onChanged(callback:(state:HostBootstrap)=>void):()=>void
  }
  tasks: {
    start(): Promise<TaskSnapshot>
    snapshot(taskId?:string,offset?:number): Promise<TaskSnapshot>
    cancel(taskId?:string,fileId?:string): Promise<TaskSnapshot>
    pause?(taskId:string,fileId?:string):Promise<TaskSnapshot>
    resume?(taskId:string,fileId?:string):Promise<TaskSnapshot>
    list?():Promise<{session_id:string;sequence:number;rows:TaskSnapshot[];concurrency_limit?:number;running_count?:number;pending_count?:number}>
    documents?(generation:string,offset?:number,query?:string,status?:DocumentTaskStatus,submissionId?:string):Promise<DocumentTaskPage>
    failures?(generation:string,submissionId:string,offset?:number):Promise<TaskFailures>
    batches?(generation:string,offset?:number):Promise<{generation:string;offset:number;total:number;rows:DocumentTaskBatch[]}>
    usage?(generation:string,offset?:number):Promise<{offset:number;more:boolean;rows:OcrBatchUsage[]}>
    batch?(generation:string,submissionId:string,action:TaskBatchAction,jobIds:number[],confirmed:boolean):Promise<TaskBatchResult>
    concurrency?():Promise<TaskConcurrencySettings>
    setConcurrency?(settings:TaskConcurrencyPreference):Promise<TaskConcurrencySettings>
    onChanged(callback: (snapshot: TaskSnapshot) => void): () => void
  }
  workspace: {
    load(): Promise<{ values: ElectronWorkspacePayload | null; warning: string }>
    save(values: ElectronWorkspacePayload): Promise<{ saved: boolean }>
  }
  nativeViews: {
    reportBounds(rects: NativeViewRect[]): Promise<{ accepted: number }>
  }
  maintenance?: {
    pick(kind:'snapshot'|'archive'|'parent'|'archive-output'):Promise<{id:string;displayPath:string}|null>
    request<T>(generation:string,operation:string,args?:Record<string,unknown>):Promise<T>
  }
  cataloguing?: {
    chooseTables?(generation: string): Promise<TaskSnapshot | null>
    attachOriginal(generation: string, id: number, uuid: string): Promise<{attached:boolean;file_id:number}|null>
    request<T>(generation:string, operation:string, args:Record<string,unknown>):Promise<T>
    exportCsv(generation:string, args:Record<string,unknown>):Promise<TaskSnapshot|null>
  }
  libraries:{choose(mode:'create'|'open'):Promise<PathGrant|null>;create(parentId:string,name:string):Promise<LibrarySnapshot>;open(grantId:string):Promise<LibrarySnapshot>;snapshot():Promise<LibrarySnapshot>;recent():Promise<RecentLibrary[]>;forgetRecent(id:string):Promise<{removed:boolean}>;upgrade(generation:string):Promise<TaskSnapshot>;documents(generation:string,offset?:number):Promise<{total:number;rows:Array<Record<string,any>>}>}
  catalogue:{
    pendingOcr?(generation: string, ids: number[]): Promise<OcrPending>
    previewOcr?(generation: string, ids: number[], processing: ProcessingSelection): Promise<TaskSnapshot>
    previewEmbedding?(generation:string, ids:number[], processing:ProcessingSelection):Promise<EmbeddingPreview>;deletePreview?(generation:string,ids:number[]):Promise<DeletePreview>;deleteConfirm?(generation:string,token:string,confirmed:true):Promise<{deleted:number;recovery_database:string;library:LibrarySnapshot}>;sources?(generation:string,ids:number[],offset?:number):Promise<{total:number;offset:number;rows:SourceResource[]}>;metadata?(generation:string,id:number,fields?:Record<string,string>):Promise<any>;process?(generation:string,ids:number[],kind:"ocr"|"embed",processing:ProcessingSelection):Promise<TaskSnapshot>;submitProcess?(generation:string,ids:number[],kind:"ocr"|"embed",processing:ProcessingSelection,submissionId:string):Promise<ImportSubmission>;query(generation:string,query:import('../src/domain/catalogue').CatalogueQuery,scope:number[]|null,offset:number,limit:number,sort:string,descending:boolean,progressive?:boolean):Promise<CatalogueResponse>;records(generation:string,ids:number[]):Promise<{generation:string;rows:import('../src/domain/catalogue').CatalogueDocument[]}>;page(generation:string,docId:number,page:number,query:import('../src/domain/catalogue').CatalogueQuery,offset?:number,version?:string):Promise<PageResponse>}
  models?:{list():Promise<ModelListResponse>;save(profile:ProcessingProfile,keys:Record<string,string>,expectedRevision?:string,clearKeys?:ProcessingRole[]):Promise<ProcessingProfile>;importConfig():Promise<ProcessingProfile|null>;select(generation:string,profileId:string):Promise<{profile_id:string}>;test(profileId:string,role:ProcessingRole):Promise<TaskSnapshot>}
  modelServices?:{
    list():Promise<ModelServiceList>
    presets():Promise<ModelServicePreset[]>
    save(service:ModelServiceInput,apiKey?:string,expectedRevision?:string,clearKey?:boolean):Promise<ModelService>
    importConfig():Promise<{services:ModelService[];errors:ModelProfileError[]}|null>
    archive(id:string,expectedRevision?:string):Promise<{id:string;archived:true}>
    test(id:string):Promise<TaskSnapshot>
    checkBailianDirect?(baseUrl:string):Promise<{ok:boolean;message:string}>
    checkMineruDirect?(baseUrl:string):Promise<{ok:boolean;message:string}>
  }
  imports:{reviewPage?(planId:string,generation:string,revision:string,offset:number):Promise<ImportReview>;pdfMetadata?(planId:string,generation:string,unitId:string,fileId?:string):Promise<{title:string;author:string}>;review?(planId:string,generation:string,assignments:ImportAssignment[],engine:ImportEngine,processing?:ProcessingSelection,offset?:number):Promise<ImportReview>;files?(planId:string,generation:string,unitId:string,offset?:number):Promise<ImportPlanFiles>;submit?(planId:string,generation:string,revision:string,assignments:ImportAssignment[],engine:ImportEngine,processing:ProcessingSelection,submissionId:string):Promise<ImportSubmission>;submission?(generation:string,submissionId:string):Promise<ImportSubmission|null>;pending?(generation:string,offset?:number):Promise<PendingImportJobs>;retry?(generation:string,jobId:number,options:TaskRetryOptions):Promise<TaskSnapshot>;dismiss?(generation:string,jobId:number):Promise<{dismissed:boolean;job_id:number}>;defaults?(generation:string):Promise<{generation:string;config:IngestionConfig;index_space_id?:string|null;index_config?:Omit<EmbeddingBusinessConfig,"enabled">|null}>;choose(mode:'files'|'directory'):Promise<PathGrant[]>;drop(files:File[]):Promise<PathGrant[]>;preflight(grantIds:string[],generation:string,reusePlanId?:string,folderMode?:FolderMode,measureOcr?:boolean):Promise<TaskSnapshot>;plan(planId:string,generation:string,offset?:number):Promise<ImportPlan>;estimate(planId:string,generation:string,assignments:ImportAssignment[],engine:ImportEngine,processing?:ProcessingSelection):Promise<ImportEstimate>;start(planId:string,generation:string,assignments:ImportAssignment[],engine:ImportEngine,processing?:ProcessingSelection):Promise<TaskSnapshot>;resume(generation:string,engine:ImportEngine,processing?:ProcessingSelection):Promise<TaskSnapshot>;ocrStatus():Promise<OcrStatus>;history(generation:string,offset?:number,archived?:boolean):Promise<JobHistory>;archiveJob?(generation:string,jobId:number,restore:boolean,confirm?:string):Promise<{generation:string;job_id:number;restore:boolean;token:string;changed:number}>;detail(generation:string,jobId:number,offset?:number):Promise<JobDetail>}
}
