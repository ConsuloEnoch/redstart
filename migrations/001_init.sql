-- 001_init.sql — v0.1.1 schema
CREATE TABLE IF NOT EXISTS schema_migrations (
  version INTEGER PRIMARY KEY,
  applied_at TEXT DEFAULT (datetime('now','localtime'))
);

CREATE TABLE documents (
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,
  doc_type TEXT,
  source_archive TEXT,
  source_collection TEXT,
  identifier TEXT,
  date_display TEXT,
  date_sort TEXT,
  page_count INTEGER DEFAULT 0,
  ocr_status TEXT DEFAULT 'pending',
  created_at TEXT DEFAULT (datetime('now','localtime')),
  updated_at TEXT DEFAULT (datetime('now','localtime'))
);

CREATE TABLE files (
  id INTEGER PRIMARY KEY,
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  role TEXT NOT NULL,
  file_path TEXT NOT NULL,
  file_ext TEXT,
  content_hash TEXT UNIQUE NOT NULL,
  created_at TEXT DEFAULT (datetime('now','localtime'))
);
CREATE INDEX idx_files_doc ON files(document_id);

CREATE TABLE tags (
  id INTEGER PRIMARY KEY,
  name TEXT UNIQUE NOT NULL
);
CREATE TABLE document_tags (
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
  PRIMARY KEY (document_id, tag_id)
);

CREATE TABLE pages (
  id INTEGER PRIMARY KEY,
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  source_file_id INTEGER REFERENCES files(id),
  page_no INTEGER NOT NULL,
  ocr_text TEXT,
  ocr_text_norm TEXT,
  ocr_text_seg TEXT,
  ocr_engine TEXT,
  ocr_conf REAL,
  ocr_status TEXT DEFAULT 'pending',
  review_status TEXT DEFAULT 'pending',
  UNIQUE(document_id, page_no)
);
CREATE INDEX idx_pages_doc ON pages(document_id);

CREATE VIRTUAL TABLE pages_fts USING fts5(
  ocr_text_seg,
  content='pages', content_rowid='id',
  tokenize='unicode61'
);
CREATE TRIGGER pages_ai AFTER INSERT ON pages BEGIN
  INSERT INTO pages_fts(rowid, ocr_text_seg) VALUES (new.id, new.ocr_text_seg);
END;
CREATE TRIGGER pages_ad AFTER DELETE ON pages BEGIN
  INSERT INTO pages_fts(pages_fts, rowid, ocr_text_seg) VALUES('delete', old.id, old.ocr_text_seg);
END;
CREATE TRIGGER pages_au AFTER UPDATE ON pages BEGIN
  INSERT INTO pages_fts(pages_fts, rowid, ocr_text_seg) VALUES('delete', old.id, old.ocr_text_seg);
  INSERT INTO pages_fts(rowid, ocr_text_seg) VALUES (new.id, new.ocr_text_seg);
END;

CREATE TABLE ingest_log (
  id INTEGER PRIMARY KEY,
  document_id INTEGER,
  file_id INTEGER,
  action TEXT,
  engine TEXT,
  detail TEXT,
  elapsed_ms INTEGER,
  created_at TEXT DEFAULT (datetime('now','localtime'))
);
