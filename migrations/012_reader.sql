-- Reader identity, source locations, one previous text and persistent annotations.
-- Identity-only UPDATEs must not run the legacy unconditional FTS update before
-- the INSERT trigger has installed its initial external-content row.
DROP TRIGGER pages_au;
CREATE TRIGGER pages_au AFTER UPDATE OF ocr_text_seg ON pages
WHEN OLD.ocr_text_seg IS NOT NEW.ocr_text_seg
BEGIN
  INSERT INTO pages_fts(pages_fts,rowid,ocr_text_seg) VALUES('delete',OLD.id,OLD.ocr_text_seg);
  INSERT INTO pages_fts(rowid,ocr_text_seg) VALUES(NEW.id,NEW.ocr_text_seg);
END;
CREATE TABLE library_identity (
  singleton INTEGER PRIMARY KEY CHECK(singleton=1),
  library_uuid TEXT NOT NULL UNIQUE
);
INSERT INTO library_identity VALUES(1,lower(hex(randomblob(16))));
ALTER TABLE documents ADD COLUMN uuid TEXT;
ALTER TABLE documents ADD COLUMN reader_revision INTEGER NOT NULL DEFAULT 0;
UPDATE documents SET uuid=lower(hex(randomblob(16)));
CREATE UNIQUE INDEX documents_uuid ON documents(uuid);
ALTER TABLE pages ADD COLUMN uuid TEXT;
UPDATE pages SET uuid=lower(hex(randomblob(16)));
CREATE UNIQUE INDEX pages_uuid ON pages(uuid);
CREATE TRIGGER reader_document_identity AFTER INSERT ON documents WHEN NEW.uuid IS NULL
BEGIN UPDATE documents SET uuid=lower(hex(randomblob(16))) WHERE id=NEW.id; END;
CREATE TRIGGER reader_page_identity AFTER INSERT ON pages WHEN NEW.uuid IS NULL
BEGIN UPDATE pages SET uuid=lower(hex(randomblob(16))) WHERE id=NEW.id; END;
CREATE TRIGGER reader_document_identity_immutable BEFORE UPDATE OF uuid ON documents
WHEN OLD.uuid IS NOT NULL AND NEW.uuid IS NOT OLD.uuid
BEGIN SELECT RAISE(ABORT,'document identity is immutable'); END;
CREATE TRIGGER reader_page_identity_immutable BEFORE UPDATE OF uuid ON pages
WHEN OLD.uuid IS NOT NULL AND NEW.uuid IS NOT OLD.uuid
BEGIN SELECT RAISE(ABORT,'page identity is immutable'); END;

CREATE TABLE page_source_links (
  page_id INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
  file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
  source_page_no INTEGER NOT NULL CHECK(source_page_no>0),
  role TEXT NOT NULL DEFAULT 'body' CHECK(role IN ('body','comparison')),
  basis TEXT NOT NULL,
  confirmed INTEGER NOT NULL DEFAULT 1 CHECK(confirmed IN (0,1)),
  source_hash TEXT NOT NULL,
  PRIMARY KEY(page_id,file_id,source_page_no,role)
);
CREATE INDEX page_source_links_file ON page_source_links(file_id,source_page_no);
CREATE TRIGGER reader_source_owner BEFORE INSERT ON page_source_links
WHEN NOT EXISTS(SELECT 1 FROM pages p JOIN files f ON f.document_id=p.document_id
                WHERE p.id=NEW.page_id AND f.id=NEW.file_id AND f.content_hash=NEW.source_hash)
BEGIN SELECT RAISE(ABORT,'source identity does not belong to page'); END;

-- Only explicit, non-stale parser provenance may backfill an old page mapping.
INSERT OR IGNORE INTO page_source_links(page_id,file_id,source_page_no,role,basis,confirmed,source_hash)
SELECT p.id,f.id,json_extract(CASE WHEN json_valid(r.result_json) THEN r.result_json ELSE '{}' END,'$.source.page_no'),'body','parse-result',1,f.content_hash
FROM page_parse_results r JOIN pages p ON p.id=r.page_id JOIN files f ON f.id=p.source_file_id
WHERE r.stale=0 AND f.document_id=p.document_id AND json_valid(r.result_json)
AND json_extract(CASE WHEN json_valid(r.result_json) THEN r.result_json ELSE '{}' END,'$.source.file_id')=f.id
AND json_type(CASE WHEN json_valid(r.result_json) THEN r.result_json ELSE '{}' END,'$.source.page_no')='integer'
AND json_extract(CASE WHEN json_valid(r.result_json) THEN r.result_json ELSE '{}' END,'$.source.page_no')>0
AND json_extract(CASE WHEN json_valid(r.result_json) THEN r.result_json ELSE '{}' END,'$.source.document_page_no')=p.page_no;

-- Directory entries and personal bookmarks are independent namespaces. Rebuild
-- the legacy unique key instead of keeping a title/page collision across kinds.
ALTER TABLE bookmarks RENAME TO reader_legacy_bookmarks;
CREATE TABLE bookmarks (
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
  UNIQUE(document_id,kind,title,scan_page_no)
);
INSERT INTO bookmarks(id,document_id,level,title,scan_page_no,book_page_label,created_at,kind,sort_order)
SELECT id,document_id,level,title,scan_page_no,book_page_label,created_at,'outline',id
FROM reader_legacy_bookmarks;
-- The old CLI stored hierarchy only as levels in page/id order. Preserve that
-- order and attach each child to its closest preceding lower-level chapter.
UPDATE bookmarks AS child SET parent_id=(
  SELECT parent.id FROM bookmarks AS parent
  WHERE parent.document_id=child.document_id AND parent.level<child.level
    AND (COALESCE(parent.scan_page_no,9223372036854775807)<COALESCE(child.scan_page_no,9223372036854775807)
      OR (parent.scan_page_no IS child.scan_page_no AND parent.id<child.id))
  ORDER BY COALESCE(parent.scan_page_no,9223372036854775807) DESC,parent.id DESC LIMIT 1
);
DROP TABLE reader_legacy_bookmarks;
CREATE INDEX idx_bookmarks_doc ON bookmarks(document_id);

CREATE TABLE reader_annotations (
  id TEXT PRIMARY KEY,
  page_id INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
  text_version TEXT NOT NULL,
  ranges_json TEXT NOT NULL,
  exact TEXT NOT NULL,
  display_exact TEXT,
  prefix TEXT NOT NULL DEFAULT '',
  suffix TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL CHECK(status IN ('resolved','needs_review','orphaned')),
  kind TEXT NOT NULL CHECK(kind IN ('highlight','underline','note')),
  color TEXT,
  note TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX reader_annotations_page ON reader_annotations(page_id,id);
CREATE TABLE page_previous_text (
  page_id INTEGER PRIMARY KEY REFERENCES pages(id) ON DELETE CASCADE,
  text TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE reader_commits (
  commit_id TEXT PRIMARY KEY,
  page_id INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
  request_hash TEXT NOT NULL,
  result_hash TEXT NOT NULL,
  expected_version TEXT NOT NULL,
  draft_id TEXT,
  draft_seq INTEGER,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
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
