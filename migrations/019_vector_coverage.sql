-- The cache lives outside the library. A token belongs to the same commit as
-- the data it describes. Random tokens also distinguish diverging snapshots.
CREATE TABLE vector_coverage_revision (
  document_id INTEGER PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
  token BLOB NOT NULL CHECK(typeof(token)='blob' AND length(token)=16)
);
INSERT INTO vector_coverage_revision(document_id,token)
  SELECT id,randomblob(16) FROM documents;
CREATE TRIGGER coverage_document_insert AFTER INSERT ON documents BEGIN
  INSERT INTO vector_coverage_revision(document_id,token) VALUES(NEW.id,randomblob(16));
END;

-- Query filters resolve document membership afresh. Only the coverage of a
-- selected document is cached, so titles, tags and bookmarks need no trigger.
CREATE TRIGGER coverage_pages_insert AFTER INSERT ON pages BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16) WHERE document_id=NEW.document_id;
END;
CREATE TRIGGER coverage_pages_update AFTER UPDATE OF
    id,document_id,version_id,source_file_id,page_no,ocr_status,ocr_text ON pages
WHEN OLD.id IS NOT NEW.id OR OLD.document_id IS NOT NEW.document_id
  OR OLD.version_id IS NOT NEW.version_id OR OLD.source_file_id IS NOT NEW.source_file_id
  OR OLD.page_no IS NOT NEW.page_no OR OLD.ocr_status IS NOT NEW.ocr_status
  OR OLD.ocr_text IS NOT NEW.ocr_text
BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16) WHERE document_id IN (OLD.document_id,NEW.document_id);
END;
CREATE TRIGGER coverage_pages_delete BEFORE DELETE ON pages BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16) WHERE document_id=OLD.document_id;
END;

CREATE TRIGGER coverage_version_insert AFTER INSERT ON document_versions WHEN NEW.is_adopted=1 BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16) WHERE document_id=NEW.document_id;
END;
CREATE TRIGGER coverage_version_update AFTER UPDATE OF id,document_id,is_adopted ON document_versions
WHEN OLD.is_adopted<>NEW.is_adopted OR OLD.document_id<>NEW.document_id OR OLD.id<>NEW.id
BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16) WHERE document_id IN (OLD.document_id,NEW.document_id);
END;
CREATE TRIGGER coverage_version_delete BEFORE DELETE ON document_versions WHEN OLD.is_adopted=1 BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16) WHERE document_id=OLD.document_id;
END;

CREATE TRIGGER coverage_times_insert AFTER INSERT ON page_times BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16) WHERE document_id=NEW.document_id;
END;
CREATE TRIGGER coverage_times_update AFTER UPDATE OF
    document_id,scan_page_no,scope_key,year_int,year_end_int,confidence ON page_times
BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16) WHERE document_id IN (OLD.document_id,NEW.document_id);
END;
CREATE TRIGGER coverage_times_delete BEFORE DELETE ON page_times BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16) WHERE document_id=OLD.document_id;
END;

-- Attachment-only text is ineligible for ordinary file-based supplement jobs.
CREATE TRIGGER coverage_file_insert AFTER INSERT ON files BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16) WHERE document_id=NEW.document_id;
END;
CREATE TRIGGER coverage_file_update AFTER UPDATE OF id,document_id,role ON files
WHEN OLD.role<>NEW.role OR OLD.document_id<>NEW.document_id OR OLD.id<>NEW.id
BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16) WHERE document_id IN (OLD.document_id,NEW.document_id);
END;
CREATE TRIGGER coverage_file_delete BEFORE DELETE ON files BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16) WHERE document_id=OLD.document_id;
END;

-- Capture parent ownership before a cascade removes the lookup path. The
-- (set_id,ordinal) index supports the child existence checks.
CREATE TRIGGER coverage_set_insert AFTER INSERT ON text_chunk_sets
WHEN EXISTS(SELECT 1 FROM text_chunks WHERE set_id=NEW.id AND state='active')
BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16) WHERE document_id=NEW.document_id;
END;
CREATE TRIGGER coverage_set_update AFTER UPDATE OF id,document_id,version_id,space_id,source_file_id ON text_chunk_sets
WHEN EXISTS(SELECT 1 FROM text_chunks WHERE set_id=NEW.id AND state='active')
BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16) WHERE document_id IN (OLD.document_id,NEW.document_id);
END;
CREATE TRIGGER coverage_set_delete BEFORE DELETE ON text_chunk_sets
WHEN EXISTS(SELECT 1 FROM text_chunks WHERE set_id=OLD.id AND state='active')
BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16) WHERE document_id=OLD.document_id;
END;

-- Building a pending chunk, its spans and its vector is invisible until the
-- chunk is activated. Keep the activation path to indexed owner lookups.
CREATE TRIGGER coverage_chunk_insert AFTER INSERT ON text_chunks WHEN NEW.state='active' BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16)
    WHERE document_id=(SELECT document_id FROM text_chunk_sets WHERE id=NEW.set_id);
END;
CREATE TRIGGER coverage_chunk_update AFTER UPDATE OF id,set_id,state,text,text_hash ON text_chunks
WHEN OLD.state='active' OR NEW.state='active'
BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16)
    WHERE document_id=(SELECT document_id FROM text_chunk_sets WHERE id=NEW.set_id);
  UPDATE vector_coverage_revision SET token=randomblob(16)
    WHERE OLD.set_id<>NEW.set_id AND document_id=(SELECT document_id FROM text_chunk_sets WHERE id=OLD.set_id);
END;
CREATE TRIGGER coverage_chunk_delete BEFORE DELETE ON text_chunks WHEN OLD.state='active' BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16)
    WHERE document_id=(SELECT document_id FROM text_chunk_sets WHERE id=OLD.set_id);
END;

CREATE VIEW vector_coverage_active_chunks AS
  SELECT c.id AS chunk_id,cs.document_id FROM text_chunks c
  JOIN text_chunk_sets cs ON cs.id=c.set_id WHERE c.state='active';

CREATE TRIGGER coverage_span_insert AFTER INSERT ON chunk_spans BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16)
    WHERE document_id=(SELECT document_id FROM vector_coverage_active_chunks WHERE chunk_id=NEW.chunk_id);
END;
CREATE TRIGGER coverage_span_update AFTER UPDATE ON chunk_spans BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16)
    WHERE document_id IN (SELECT document_id FROM vector_coverage_active_chunks WHERE chunk_id IN (OLD.chunk_id,NEW.chunk_id));
END;
CREATE TRIGGER coverage_span_delete BEFORE DELETE ON chunk_spans BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16)
    WHERE document_id=(SELECT document_id FROM vector_coverage_active_chunks WHERE chunk_id=OLD.chunk_id);
END;

CREATE TRIGGER coverage_vector_insert AFTER INSERT ON chunk_vectors BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16)
    WHERE document_id=(SELECT document_id FROM vector_coverage_active_chunks WHERE chunk_id=NEW.chunk_id);
END;
CREATE TRIGGER coverage_vector_update AFTER UPDATE OF chunk_id,space_id,dim,vec ON chunk_vectors BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16)
    WHERE document_id IN (SELECT document_id FROM vector_coverage_active_chunks WHERE chunk_id IN (OLD.chunk_id,NEW.chunk_id));
END;
CREATE TRIGGER coverage_vector_delete BEFORE DELETE ON chunk_vectors BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16)
    WHERE document_id=(SELECT document_id FROM vector_coverage_active_chunks WHERE chunk_id=OLD.chunk_id);
END;

CREATE TRIGGER coverage_page_vector_insert AFTER INSERT ON page_vectors BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16)
    WHERE document_id=(SELECT document_id FROM pages WHERE id=NEW.page_id);
END;
CREATE TRIGGER coverage_page_vector_update AFTER UPDATE OF page_id,model,dim,vec ON page_vectors BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16)
    WHERE document_id IN (SELECT document_id FROM pages WHERE id IN (OLD.page_id,NEW.page_id));
END;
CREATE TRIGGER coverage_page_vector_delete BEFORE DELETE ON page_vectors BEGIN
  UPDATE vector_coverage_revision SET token=randomblob(16)
    WHERE document_id=(SELECT document_id FROM pages WHERE id=OLD.page_id);
END;
