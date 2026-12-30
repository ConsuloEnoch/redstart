-- Independent business defaults, resumable cloud requests and cross-page chunks.
CREATE TABLE library_ingestion_defaults (
  singleton INTEGER PRIMARY KEY CHECK(singleton=1),
  config_json TEXT NOT NULL,
  index_space_id TEXT,
  index_config_json TEXT,
  accepted_job_id INTEGER REFERENCES jobs(id),
  updated_at TEXT NOT NULL
);

CREATE TABLE parse_requests (
  id TEXT PRIMARY KEY,
  job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
  file_id INTEGER REFERENCES files(id) ON DELETE SET NULL,
  request_key TEXT NOT NULL UNIQUE,
  source_sha256 TEXT NOT NULL,
  service_id TEXT NOT NULL,
  service_revision TEXT NOT NULL,
  source_pages_json TEXT NOT NULL,
  state TEXT NOT NULL,
  remote_id TEXT,
  remote_json TEXT,
  result_json TEXT,
  error TEXT,
  updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX parse_requests_job ON parse_requests(job_id);

CREATE TABLE text_chunk_sets (
  id TEXT PRIMARY KEY,
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  source_file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
  space_id TEXT NOT NULL,
  scope_json TEXT NOT NULL,
  recipe_json TEXT NOT NULL,
  source_manifest_json TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'building',
  job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX text_chunk_sets_space ON text_chunk_sets(space_id);
CREATE TABLE text_chunks (
  id TEXT PRIMARY KEY,
  set_id TEXT NOT NULL REFERENCES text_chunk_sets(id) ON DELETE CASCADE,
  ordinal INTEGER NOT NULL,
  text TEXT NOT NULL,
  text_hash TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'pending',
  UNIQUE(set_id,ordinal)
);
CREATE TABLE chunk_spans (
  chunk_id TEXT NOT NULL REFERENCES text_chunks(id) ON DELETE CASCADE,
  ordinal INTEGER NOT NULL,
  page_id INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
  page_start INTEGER NOT NULL,
  page_end INTEGER NOT NULL,
  chunk_start INTEGER NOT NULL,
  chunk_end INTEGER NOT NULL,
  page_text_hash TEXT NOT NULL,
  PRIMARY KEY(chunk_id,ordinal),
  CHECK(page_start>=0 AND page_end>page_start),
  CHECK(chunk_start>=0 AND chunk_end>chunk_start)
);
CREATE INDEX chunk_spans_page ON chunk_spans(page_id);
CREATE TABLE chunk_vectors (
  chunk_id TEXT NOT NULL REFERENCES text_chunks(id) ON DELETE CASCADE,
  space_id TEXT NOT NULL,
  dim INTEGER NOT NULL,
  vec BLOB NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  PRIMARY KEY(chunk_id,space_id)
);

-- A shared vector must become invalid when any contributing page changes.
CREATE TRIGGER chunk_page_text_changed AFTER UPDATE OF ocr_text,ocr_status ON pages
WHEN OLD.ocr_text IS NOT NEW.ocr_text OR NEW.ocr_status!='done'
BEGIN
  UPDATE text_chunks SET state='stale'
  WHERE id IN (SELECT chunk_id FROM chunk_spans WHERE page_id=NEW.id);
END;
CREATE TRIGGER chunk_page_deleted BEFORE DELETE ON pages
BEGIN
  UPDATE text_chunks SET state='stale'
  WHERE id IN (SELECT chunk_id FROM chunk_spans WHERE page_id=OLD.id);
END;
