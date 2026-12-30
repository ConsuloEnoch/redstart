-- Edition-scoped pages. The migration runner disables foreign keys only while
-- replacing these five tables, then checks the entire graph before committing.
CREATE TABLE document_versions (
  id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  version_uuid TEXT NOT NULL UNIQUE, kind TEXT NOT NULL CHECK(kind IN ('manual','ocr','imported_text','curated')),
  name TEXT NOT NULL, source_file_id INTEGER REFERENCES files(id) ON DELETE SET NULL, engine TEXT,
  is_adopted INTEGER NOT NULL CHECK(is_adopted IN (0,1)),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(id,document_id)
);
CREATE UNIQUE INDEX document_adopted_version ON document_versions(document_id) WHERE is_adopted=1;
INSERT INTO document_versions(document_id,version_uuid,kind,name,is_adopted)
SELECT d.id,lower(hex(randomblob(16))),
 CASE WHEN NOT EXISTS(SELECT 1 FROM pages p LEFT JOIN files f ON f.id=p.source_file_id
   WHERE p.document_id=d.id AND coalesce(lower(f.file_ext),'') NOT IN ('.txt','.md','.docx'))
 THEN 'imported_text' ELSE 'curated' END,'原有正文',1
FROM documents d WHERE EXISTS(SELECT 1 FROM pages p WHERE p.document_id=d.id);

CREATE TABLE edition_chunks(hash TEXT PRIMARY KEY, data BLOB NOT NULL, byte_count INTEGER NOT NULL,
  char_count INTEGER NOT NULL, compressed INTEGER NOT NULL);
CREATE TABLE edition_revisions(id TEXT PRIMARY KEY,version_id INTEGER NOT NULL REFERENCES document_versions(id) ON DELETE CASCADE,
  page_uuid TEXT NOT NULL,parent_id TEXT,content_hash TEXT NOT NULL,char_count INTEGER NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX edition_revision_page ON edition_revisions(version_id,page_uuid);
CREATE TABLE edition_parts(revision_id TEXT NOT NULL REFERENCES edition_revisions(id) ON DELETE CASCADE,
  ordinal INTEGER NOT NULL,hash TEXT NOT NULL REFERENCES edition_chunks(hash),start_char INTEGER NOT NULL,
  PRIMARY KEY(revision_id,ordinal));
CREATE INDEX edition_parts_hash ON edition_parts(hash);
CREATE TABLE edition_mark_history(revision_id TEXT NOT NULL REFERENCES edition_revisions(id) ON DELETE CASCADE,
  mark_id TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(revision_id,mark_id));
CREATE TABLE edition_adoptions(revision_id TEXT REFERENCES edition_revisions(id) ON DELETE CASCADE,
  ordinal INTEGER NOT NULL, source_revision TEXT NOT NULL REFERENCES edition_revisions(id),
  PRIMARY KEY(revision_id,ordinal));
CREATE TABLE legacy_edition_jobs (
  job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
  binding_json TEXT
);
INSERT INTO legacy_edition_jobs(job_id) SELECT id FROM jobs
WHERE status IN ('pending','running','failed','partial','cancelled') AND kind IN ('ingest','reocr','embed');
CREATE TABLE edition_receipts(request_id TEXT PRIMARY KEY,request_hash TEXT NOT NULL,document_id INTEGER NOT NULL
  REFERENCES documents(id) ON DELETE CASCADE,result_json TEXT NOT NULL);

CREATE TABLE pages_new (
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
  review_status TEXT DEFAULT 'pending', uuid TEXT,
  version_id INTEGER REFERENCES document_versions(id) ON DELETE CASCADE,
  head_revision_id TEXT,
  UNIQUE(version_id,page_no),
  FOREIGN KEY(version_id,document_id) REFERENCES document_versions(id,document_id)
);
INSERT INTO pages_new(id,document_id,source_file_id,page_no,ocr_text,ocr_text_norm,ocr_text_seg,ocr_engine,ocr_conf,ocr_status,review_status,uuid,version_id)
SELECT t.id,t.document_id,t.source_file_id,t.page_no,t.ocr_text,t.ocr_text_norm,t.ocr_text_seg,t.ocr_engine,t.ocr_conf,t.ocr_status,t.review_status,t.uuid,(SELECT id FROM document_versions v WHERE v.document_id=t.document_id AND v.is_adopted=1) FROM pages t;
DROP TABLE pages;
ALTER TABLE pages_new RENAME TO pages;
CREATE INDEX idx_pages_doc ON pages(document_id);
CREATE UNIQUE INDEX pages_uuid ON pages(uuid);

CREATE TABLE page_labels_new (
  id INTEGER PRIMARY KEY,
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  scan_page_no INTEGER NOT NULL,     -- 物理扫描页序（对应 pages.page_no）
  book_page_label TEXT,              -- 原书标注页码，如 "p.123" / "上卷 p.45"
  volume TEXT,                       -- 卷
  issue TEXT,                        -- 册/期
  source TEXT NOT NULL DEFAULT 'manual',
  confidence TEXT NOT NULL DEFAULT 'pending',
  created_at TEXT DEFAULT (datetime('now','localtime')),
  updated_at TEXT DEFAULT (datetime('now','localtime')),
  version_id INTEGER REFERENCES document_versions(id) ON DELETE CASCADE,
  page_id INTEGER REFERENCES pages(id) ON DELETE CASCADE,
  scope_key INTEGER NOT NULL DEFAULT 0,
  UNIQUE(document_id,scope_key, scan_page_no)
);
INSERT INTO page_labels_new(id,document_id,scan_page_no,book_page_label,volume,issue,source,confidence,created_at,updated_at,version_id,page_id)
SELECT t.id,t.document_id,t.scan_page_no,t.book_page_label,t.volume,t.issue,t.source,t.confidence,t.created_at,t.updated_at,(SELECT id FROM document_versions v WHERE v.document_id=t.document_id AND v.is_adopted=1),(SELECT id FROM pages p WHERE p.document_id=t.document_id AND p.page_no=t.scan_page_no) FROM page_labels t;
DROP TABLE page_labels;
ALTER TABLE page_labels_new RENAME TO page_labels;
CREATE INDEX idx_page_labels_doc ON page_labels(document_id);

CREATE TABLE page_times_new (
  id INTEGER PRIMARY KEY,
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  scan_page_no INTEGER NOT NULL,     -- 物理扫描页序（对应 pages.page_no）
  year_int INTEGER,                  -- 换算后的公元年（如民国二十年=1931）
  time_label TEXT,                   -- 原文时间串（如"民国二十年一月"）
  source TEXT NOT NULL DEFAULT 'manual',   -- regex（正则扫描）/ llm（LLM 补漏）/ manual
  confidence TEXT NOT NULL DEFAULT 'pending',
  created_at TEXT DEFAULT (datetime('now','localtime')),
  updated_at TEXT DEFAULT (datetime('now','localtime')), date_start TEXT, date_end TEXT, year_end_int INTEGER,
  version_id INTEGER REFERENCES document_versions(id) ON DELETE CASCADE,
  page_id INTEGER REFERENCES pages(id) ON DELETE CASCADE,
  scope_key INTEGER NOT NULL DEFAULT 0,
  UNIQUE(document_id,scope_key, scan_page_no)
);
INSERT INTO page_times_new(id,document_id,scan_page_no,year_int,time_label,source,confidence,created_at,updated_at,date_start,date_end,year_end_int,version_id,page_id)
SELECT t.id,t.document_id,t.scan_page_no,t.year_int,t.time_label,t.source,t.confidence,t.created_at,t.updated_at,t.date_start,t.date_end,t.year_end_int,(SELECT id FROM document_versions v WHERE v.document_id=t.document_id AND v.is_adopted=1),(SELECT id FROM pages p WHERE p.document_id=t.document_id AND p.page_no=t.scan_page_no) FROM page_times t;
DROP TABLE page_times;
ALTER TABLE page_times_new RENAME TO page_times;
CREATE INDEX idx_page_times_year ON page_times(document_id, year_int);

CREATE TABLE bookmarks_new (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  level INTEGER NOT NULL DEFAULT 1,
  title TEXT NOT NULL,
  scan_page_no INTEGER,
  book_page_label TEXT,
  created_at TEXT DEFAULT (datetime('now','localtime')),
  kind TEXT NOT NULL DEFAULT 'outline' CHECK(kind IN ('outline','bookmark')),
  parent_id INTEGER REFERENCES bookmarks(id) ON DELETE CASCADE,
  sort_order INTEGER NOT NULL DEFAULT 0,
  version_id INTEGER REFERENCES document_versions(id) ON DELETE CASCADE,
  page_id INTEGER REFERENCES pages(id) ON DELETE CASCADE,
  scope_key INTEGER NOT NULL DEFAULT 0,
  UNIQUE(document_id,scope_key,kind,title,scan_page_no)
);
INSERT INTO bookmarks_new(id,document_id,level,title,scan_page_no,book_page_label,created_at,kind,parent_id,sort_order,version_id,page_id)
SELECT t.id,t.document_id,t.level,t.title,t.scan_page_no,t.book_page_label,t.created_at,t.kind,t.parent_id,t.sort_order,(SELECT id FROM document_versions v WHERE v.document_id=t.document_id AND v.is_adopted=1),(SELECT id FROM pages p WHERE p.document_id=t.document_id AND p.page_no=t.scan_page_no) FROM bookmarks t;
DROP TABLE bookmarks;
ALTER TABLE bookmarks_new RENAME TO bookmarks;
CREATE INDEX idx_bookmarks_doc ON bookmarks(document_id);

CREATE TABLE text_chunk_sets_new (
  id TEXT PRIMARY KEY,
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  version_id INTEGER REFERENCES document_versions(id) ON DELETE CASCADE,
  source_file_id INTEGER REFERENCES files(id) ON DELETE CASCADE,
  space_id TEXT NOT NULL,
  scope_json TEXT NOT NULL,
  recipe_json TEXT NOT NULL,
  source_manifest_json TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'building',
  job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
INSERT INTO text_chunk_sets_new(id,document_id,source_file_id,space_id,scope_json,recipe_json,source_manifest_json,state,job_id,created_at,version_id)
SELECT t.id,t.document_id,t.source_file_id,t.space_id,t.scope_json,t.recipe_json,t.source_manifest_json,t.state,t.job_id,t.created_at,(SELECT id FROM document_versions v WHERE v.document_id=t.document_id AND v.is_adopted=1) FROM text_chunk_sets t;
DROP TABLE text_chunk_sets;
ALTER TABLE text_chunk_sets_new RENAME TO text_chunk_sets;
CREATE INDEX text_chunk_sets_space ON text_chunk_sets(space_id);

CREATE TRIGGER chunk_page_deleted BEFORE DELETE ON pages
BEGIN
  UPDATE text_chunks SET state='stale'
  WHERE id IN (SELECT chunk_id FROM chunk_spans WHERE page_id=OLD.id);
END;

CREATE TRIGGER chunk_page_text_changed AFTER UPDATE OF ocr_text,ocr_status ON pages
WHEN OLD.ocr_text IS NOT NEW.ocr_text OR NEW.ocr_status!='done'
BEGIN
  UPDATE text_chunks SET state='stale'
  WHERE id IN (SELECT chunk_id FROM chunk_spans WHERE page_id=NEW.id);
END;

CREATE TRIGGER page_parse_results_text_changed
AFTER UPDATE OF ocr_text ON pages
WHEN OLD.ocr_text IS NOT NEW.ocr_text
BEGIN
    UPDATE page_parse_results SET stale = 1 WHERE page_id = NEW.id;
END;

CREATE TRIGGER pages_ad AFTER DELETE ON pages BEGIN
  INSERT INTO pages_fts(pages_fts, rowid, ocr_text_seg) VALUES('delete', old.id, old.ocr_text_seg);
END;

CREATE TRIGGER pages_ai AFTER INSERT ON pages BEGIN
  INSERT INTO pages_fts(rowid, ocr_text_seg) VALUES (new.id, new.ocr_text_seg);
END;

CREATE TRIGGER pages_au AFTER UPDATE OF ocr_text_seg ON pages
WHEN OLD.ocr_text_seg IS NOT NEW.ocr_text_seg
BEGIN
  INSERT INTO pages_fts(pages_fts,rowid,ocr_text_seg) VALUES('delete',OLD.id,OLD.ocr_text_seg);
  INSERT INTO pages_fts(rowid,ocr_text_seg) VALUES(NEW.id,NEW.ocr_text_seg);
END;

CREATE TRIGGER reader_page_identity_immutable BEFORE UPDATE OF uuid ON pages
WHEN OLD.uuid IS NOT NULL AND NEW.uuid IS NOT OLD.uuid
BEGIN SELECT RAISE(ABORT,'page identity is immutable'); END;

CREATE TRIGGER reader_previous_text BEFORE UPDATE OF ocr_text ON pages
WHEN OLD.ocr_status='done' AND COALESCE(OLD.ocr_text,'') IS NOT COALESCE(NEW.ocr_text,'')
BEGIN
  INSERT INTO page_previous_text(page_id,text) VALUES(OLD.id,COALESCE(OLD.ocr_text,''))
  ON CONFLICT(page_id) DO UPDATE SET text=excluded.text,created_at=datetime('now');
END;

CREATE TRIGGER reader_text_revision AFTER UPDATE OF ocr_text ON pages
WHEN COALESCE(OLD.ocr_text,'') IS NOT COALESCE(NEW.ocr_text,'')
BEGIN
  UPDATE documents SET reader_revision=reader_revision+1,updated_at=datetime('now','localtime') WHERE id=NEW.document_id;
  UPDATE reader_annotations SET status='needs_review' WHERE page_id=NEW.id;
END;

CREATE TRIGGER edition_existing_page BEFORE INSERT ON pages WHEN NEW.version_id IS NULL AND EXISTS (
 SELECT 1 FROM pages p JOIN document_versions v ON v.id=p.version_id
 WHERE v.document_id=NEW.document_id AND v.is_adopted=1 AND p.page_no=NEW.page_no)
BEGIN SELECT RAISE(IGNORE); END;
CREATE TRIGGER edition_page_identity AFTER INSERT ON pages BEGIN
 INSERT INTO document_versions(document_id,version_uuid,kind,name,source_file_id,is_adopted)
 SELECT NEW.document_id,lower(hex(randomblob(16))),
 CASE WHEN lower(f.file_ext) IN ('.md','.txt','.docx') THEN 'imported_text' ELSE 'ocr' END,
 '导入正文',NEW.source_file_id,1 FROM (SELECT 1) dummy LEFT JOIN files f ON f.id=NEW.source_file_id
 WHERE NEW.version_id IS NULL AND NOT EXISTS(SELECT 1 FROM document_versions WHERE document_id=NEW.document_id AND is_adopted=1);
 UPDATE pages SET uuid=coalesce(NEW.uuid,lower(hex(randomblob(16)))),version_id=coalesce(NEW.version_id,
  (SELECT id FROM document_versions WHERE document_id=NEW.document_id AND is_adopted=1)) WHERE id=NEW.id;
END;
CREATE TABLE version_page_links(
  a INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,b INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
  CHECK(a<b),PRIMARY KEY(a,b));
CREATE TRIGGER edition_link_owner BEFORE INSERT ON version_page_links WHEN NOT EXISTS(
 SELECT 1 FROM pages x JOIN pages y ON x.document_id=y.document_id AND x.version_id<>y.version_id
 WHERE x.id=NEW.a AND y.id=NEW.b) BEGIN SELECT RAISE(ABORT,'Invalid version alignment'); END;
CREATE VIEW adopted_pages AS SELECT p.* FROM pages p JOIN document_versions v ON v.id=p.version_id WHERE v.is_adopted=1;
CREATE TRIGGER edition_set_owner AFTER INSERT ON text_chunk_sets WHEN NEW.version_id IS NULL BEGIN
 UPDATE text_chunk_sets SET version_id=(SELECT id FROM document_versions WHERE document_id=NEW.document_id AND is_adopted=1) WHERE id=NEW.id;
END;
CREATE VIEW adopted_page_labels AS SELECT * FROM page_labels WHERE scope_key=0;
CREATE TRIGGER edition_anchor_page_labels AFTER INSERT ON page_labels WHEN NEW.page_id IS NULL BEGIN
 UPDATE page_labels SET version_id=coalesce(NEW.version_id,(SELECT id FROM document_versions WHERE document_id=NEW.document_id AND is_adopted=1)),
  page_id=(SELECT p.id FROM pages p WHERE p.document_id=NEW.document_id AND p.page_no=NEW.scan_page_no
   AND p.version_id=coalesce(NEW.version_id,(SELECT id FROM document_versions WHERE document_id=NEW.document_id AND is_adopted=1)))
 WHERE id=NEW.id;
END;
CREATE VIEW adopted_page_times AS SELECT * FROM page_times WHERE scope_key=0;
CREATE TRIGGER edition_anchor_page_times AFTER INSERT ON page_times WHEN NEW.page_id IS NULL BEGIN
 UPDATE page_times SET version_id=coalesce(NEW.version_id,(SELECT id FROM document_versions WHERE document_id=NEW.document_id AND is_adopted=1)),
  page_id=(SELECT p.id FROM pages p WHERE p.document_id=NEW.document_id AND p.page_no=NEW.scan_page_no
   AND p.version_id=coalesce(NEW.version_id,(SELECT id FROM document_versions WHERE document_id=NEW.document_id AND is_adopted=1)))
 WHERE id=NEW.id;
END;
CREATE VIEW adopted_bookmarks AS SELECT * FROM bookmarks WHERE scope_key=0;
CREATE TRIGGER edition_anchor_bookmarks AFTER INSERT ON bookmarks WHEN NEW.page_id IS NULL BEGIN
 UPDATE bookmarks SET version_id=coalesce(NEW.version_id,(SELECT id FROM document_versions WHERE document_id=NEW.document_id AND is_adopted=1)),
  page_id=(SELECT p.id FROM pages p WHERE p.document_id=NEW.document_id AND p.page_no=NEW.scan_page_no
   AND p.version_id=coalesce(NEW.version_id,(SELECT id FROM document_versions WHERE document_id=NEW.document_id AND is_adopted=1)))
 WHERE id=NEW.id;
END;
CREATE TRIGGER edition_guard_document_versions_insert AFTER INSERT ON document_versions BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=NEW.document_id;
END;
CREATE TRIGGER edition_guard_document_versions_update AFTER UPDATE ON document_versions BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=NEW.document_id;
END;
CREATE TRIGGER edition_guard_document_versions_delete AFTER DELETE ON document_versions BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=OLD.document_id;
END;
CREATE TRIGGER edition_guard_pages_insert AFTER INSERT ON pages BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=NEW.document_id;
END;
CREATE TRIGGER edition_guard_pages_update AFTER UPDATE ON pages BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=NEW.document_id;
END;
CREATE TRIGGER edition_guard_pages_delete AFTER DELETE ON pages BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=OLD.document_id;
END;
CREATE TRIGGER edition_guard_page_labels_insert AFTER INSERT ON page_labels BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=NEW.document_id;
END;
CREATE TRIGGER edition_guard_page_labels_update AFTER UPDATE ON page_labels BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=NEW.document_id;
END;
CREATE TRIGGER edition_guard_page_labels_delete AFTER DELETE ON page_labels BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=OLD.document_id;
END;
CREATE TRIGGER edition_guard_page_times_insert AFTER INSERT ON page_times BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=NEW.document_id;
END;
CREATE TRIGGER edition_guard_page_times_update AFTER UPDATE ON page_times BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=NEW.document_id;
END;
CREATE TRIGGER edition_guard_page_times_delete AFTER DELETE ON page_times BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=OLD.document_id;
END;
CREATE TRIGGER edition_guard_bookmarks_insert AFTER INSERT ON bookmarks BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=NEW.document_id;
END;
CREATE TRIGGER edition_guard_bookmarks_update AFTER UPDATE ON bookmarks BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=NEW.document_id;
END;
CREATE TRIGGER edition_guard_bookmarks_delete AFTER DELETE ON bookmarks BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=OLD.document_id;
END;
CREATE TRIGGER edition_guard_reader_annotations_insert AFTER INSERT ON reader_annotations BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=(SELECT document_id FROM pages WHERE id=NEW.page_id);
END;
CREATE TRIGGER edition_guard_reader_annotations_update AFTER UPDATE ON reader_annotations BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=(SELECT document_id FROM pages WHERE id=NEW.page_id);
END;
CREATE TRIGGER edition_guard_reader_annotations_delete AFTER DELETE ON reader_annotations BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=(SELECT document_id FROM pages WHERE id=OLD.page_id);
END;
CREATE TRIGGER edition_guard_version_page_links_insert AFTER INSERT ON version_page_links BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=(SELECT document_id FROM pages WHERE id=NEW.a);
END;
CREATE TRIGGER edition_guard_version_page_links_update AFTER UPDATE ON version_page_links BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=(SELECT document_id FROM pages WHERE id=NEW.a);
END;
CREATE TRIGGER edition_guard_version_page_links_delete AFTER DELETE ON version_page_links BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=(SELECT document_id FROM pages WHERE id=OLD.a);
END;
CREATE TRIGGER edition_guard_edition_revisions_insert AFTER INSERT ON edition_revisions BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=(SELECT document_id FROM document_versions WHERE id=NEW.version_id);
END;
CREATE TRIGGER edition_guard_edition_revisions_update AFTER UPDATE ON edition_revisions BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=(SELECT document_id FROM document_versions WHERE id=NEW.version_id);
END;
CREATE TRIGGER edition_guard_edition_revisions_delete AFTER DELETE ON edition_revisions BEGIN
 UPDATE documents SET delete_revision=delete_revision+1 WHERE id=(SELECT document_id FROM document_versions WHERE id=OLD.version_id);
END;
