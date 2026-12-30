-- Store switchable recipes separately from daily import preferences.
-- Only the pre-upgrade selection has a verified model binding. Historical
-- text_chunk_sets without a known recipe/service stay untouched.
CREATE TABLE vector_spaces (
  space_id TEXT PRIMARY KEY,
  config_json TEXT NOT NULL
);
INSERT INTO vector_spaces(space_id,config_json)
  SELECT index_space_id,index_config_json FROM library_ingestion_defaults
  WHERE index_space_id IS NOT NULL AND index_config_json IS NOT NULL;

CREATE TRIGGER remember_vector_selection_insert AFTER INSERT ON library_ingestion_defaults
WHEN NEW.index_space_id IS NOT NULL AND NEW.index_config_json IS NOT NULL
BEGIN
  INSERT INTO vector_spaces VALUES(NEW.index_space_id,NEW.index_config_json)
    ON CONFLICT(space_id) DO UPDATE SET config_json=excluded.config_json;
END;
CREATE TRIGGER remember_vector_selection_update AFTER UPDATE OF index_space_id,index_config_json ON library_ingestion_defaults
WHEN NEW.index_space_id IS NOT NULL AND NEW.index_config_json IS NOT NULL
BEGIN
  INSERT INTO vector_spaces VALUES(NEW.index_space_id,NEW.index_config_json)
    ON CONFLICT(space_id) DO UPDATE SET config_json=excluded.config_json;
END;

-- The optional local accelerator creates one row per indexed space. A
-- generation change is atomic with the mutation and never rewrites vectors.
CREATE TABLE vector_index_generation (
  space_id TEXT PRIMARY KEY,
  token TEXT NOT NULL,
  manifest_json TEXT
);
CREATE INDEX vector_sets_version_space ON text_chunk_sets(version_id,space_id);

-- A published snapshot is patched by the exact changed IDs in its WAL
-- snapshot. An empty ID disables patching after an ambiguous or broad edit.
CREATE TABLE vector_index_delta (
  space_id TEXT NOT NULL REFERENCES vector_index_generation(space_id) ON DELETE CASCADE,
  chunk_id TEXT NOT NULL,
  PRIMARY KEY(space_id,chunk_id)
) WITHOUT ROWID;
CREATE VIEW vector_index_changes AS SELECT space_id,chunk_id FROM vector_index_delta;
CREATE TRIGGER record_vector_change INSTEAD OF INSERT ON vector_index_changes
WHEN EXISTS(SELECT 1 FROM vector_index_generation WHERE space_id=NEW.space_id AND manifest_json IS NOT NULL)
 AND NOT EXISTS(SELECT 1 FROM vector_index_delta WHERE space_id=NEW.space_id AND chunk_id='')
BEGIN
  INSERT INTO vector_index_delta(space_id,chunk_id) VALUES(NEW.space_id,NEW.chunk_id)
    ON CONFLICT(space_id,chunk_id) DO NOTHING;
END;
CREATE TRIGGER limit_vector_changes AFTER INSERT ON vector_index_delta
WHEN NEW.chunk_id='' OR EXISTS(
  SELECT 1 FROM vector_index_delta WHERE space_id=NEW.space_id LIMIT 1 OFFSET 1024
)
BEGIN
  DELETE FROM vector_index_delta WHERE space_id=NEW.space_id AND chunk_id<>'';
  INSERT INTO vector_index_delta VALUES(NEW.space_id,'') ON CONFLICT(space_id,chunk_id) DO NOTHING;
END;

CREATE TRIGGER generation_chunk_vectors_insert AFTER INSERT ON chunk_vectors
WHEN EXISTS(SELECT 1 FROM vector_index_generation)
BEGIN
  UPDATE vector_index_generation SET token=lower(hex(randomblob(16)))
    WHERE space_id IN (NEW.space_id);
  INSERT INTO vector_index_changes VALUES(NEW.space_id,NEW.chunk_id);
END;
CREATE TRIGGER generation_chunk_vectors_update AFTER UPDATE ON chunk_vectors
WHEN EXISTS(SELECT 1 FROM vector_index_generation)
BEGIN
  UPDATE vector_index_generation SET token=lower(hex(randomblob(16)))
    WHERE space_id IN (OLD.space_id,
           NEW.space_id);
  INSERT INTO vector_index_changes VALUES(OLD.space_id,OLD.chunk_id);
  INSERT INTO vector_index_changes VALUES(NEW.space_id,NEW.chunk_id);
END;
CREATE TRIGGER generation_chunk_vectors_delete BEFORE DELETE ON chunk_vectors
WHEN EXISTS(SELECT 1 FROM vector_index_generation)
BEGIN
  UPDATE vector_index_generation SET token=lower(hex(randomblob(16)))
    WHERE space_id IN (OLD.space_id);
  INSERT INTO vector_index_changes VALUES(OLD.space_id,OLD.chunk_id);
END;
CREATE TRIGGER generation_text_chunks_insert AFTER INSERT ON text_chunks
WHEN EXISTS(SELECT 1 FROM vector_index_generation)
BEGIN
  UPDATE vector_index_generation SET token=lower(hex(randomblob(16)))
    WHERE space_id IN ((SELECT space_id FROM text_chunk_sets WHERE id=NEW.set_id));
  INSERT INTO vector_index_changes VALUES((SELECT space_id FROM text_chunk_sets WHERE id=NEW.set_id),NEW.id);
END;
CREATE TRIGGER generation_text_chunks_update AFTER UPDATE ON text_chunks
WHEN EXISTS(SELECT 1 FROM vector_index_generation)
BEGIN
  UPDATE vector_index_generation SET token=lower(hex(randomblob(16)))
    WHERE space_id IN ((SELECT space_id FROM text_chunk_sets WHERE id=OLD.set_id),
           (SELECT space_id FROM text_chunk_sets WHERE id=NEW.set_id));
  INSERT INTO vector_index_changes VALUES((SELECT space_id FROM text_chunk_sets WHERE id=OLD.set_id),OLD.id);
  INSERT INTO vector_index_changes VALUES((SELECT space_id FROM text_chunk_sets WHERE id=NEW.set_id),NEW.id);
END;
CREATE TRIGGER generation_text_chunks_delete BEFORE DELETE ON text_chunks
WHEN EXISTS(SELECT 1 FROM vector_index_generation)
BEGIN
  UPDATE vector_index_generation SET token=lower(hex(randomblob(16)))
    WHERE space_id IN ((SELECT space_id FROM text_chunk_sets WHERE id=OLD.set_id));
  INSERT INTO vector_index_changes VALUES((SELECT space_id FROM text_chunk_sets WHERE id=OLD.set_id),OLD.id);
END;
CREATE TRIGGER generation_chunk_spans_insert AFTER INSERT ON chunk_spans
WHEN EXISTS(SELECT 1 FROM vector_index_generation)
BEGIN
  UPDATE vector_index_generation SET token=lower(hex(randomblob(16)))
    WHERE space_id IN ((SELECT cs.space_id FROM text_chunks c JOIN text_chunk_sets cs ON cs.id=c.set_id WHERE c.id=NEW.chunk_id));
  INSERT INTO vector_index_changes VALUES((SELECT cs.space_id FROM text_chunks c JOIN text_chunk_sets cs ON cs.id=c.set_id WHERE c.id=NEW.chunk_id),NEW.chunk_id);
END;
CREATE TRIGGER generation_chunk_spans_update AFTER UPDATE ON chunk_spans
WHEN EXISTS(SELECT 1 FROM vector_index_generation)
BEGIN
  UPDATE vector_index_generation SET token=lower(hex(randomblob(16)))
    WHERE space_id IN ((SELECT cs.space_id FROM text_chunks c JOIN text_chunk_sets cs ON cs.id=c.set_id WHERE c.id=OLD.chunk_id),
           (SELECT cs.space_id FROM text_chunks c JOIN text_chunk_sets cs ON cs.id=c.set_id WHERE c.id=NEW.chunk_id));
  INSERT INTO vector_index_changes VALUES((SELECT cs.space_id FROM text_chunks c JOIN text_chunk_sets cs ON cs.id=c.set_id WHERE c.id=OLD.chunk_id),OLD.chunk_id);
  INSERT INTO vector_index_changes VALUES((SELECT cs.space_id FROM text_chunks c JOIN text_chunk_sets cs ON cs.id=c.set_id WHERE c.id=NEW.chunk_id),NEW.chunk_id);
END;
CREATE TRIGGER generation_chunk_spans_delete BEFORE DELETE ON chunk_spans
WHEN EXISTS(SELECT 1 FROM vector_index_generation)
BEGIN
  UPDATE vector_index_generation SET token=lower(hex(randomblob(16)))
    WHERE space_id IN ((SELECT cs.space_id FROM text_chunks c JOIN text_chunk_sets cs ON cs.id=c.set_id WHERE c.id=OLD.chunk_id));
  INSERT INTO vector_index_changes VALUES((SELECT cs.space_id FROM text_chunks c JOIN text_chunk_sets cs ON cs.id=c.set_id WHERE c.id=OLD.chunk_id),OLD.chunk_id);
END;
-- Initial edition binding happens before any chunks are inserted. A later
-- reassignment of a populated set requires a full refresh.
CREATE TRIGGER generation_set_move AFTER UPDATE OF space_id,version_id,document_id,source_file_id ON text_chunk_sets
WHEN (OLD.space_id IS NOT NEW.space_id OR OLD.version_id IS NOT NEW.version_id
      OR OLD.document_id IS NOT NEW.document_id OR OLD.source_file_id IS NOT NEW.source_file_id)
 AND EXISTS(SELECT 1 FROM vector_index_generation)
 AND EXISTS(SELECT 1 FROM text_chunks WHERE set_id=NEW.id)
BEGIN
  UPDATE vector_index_generation SET token=lower(hex(randomblob(16)))
    WHERE space_id IN (OLD.space_id,NEW.space_id);
  INSERT INTO vector_index_changes VALUES(OLD.space_id,'');
  INSERT INTO vector_index_changes VALUES(NEW.space_id,'');
END;
CREATE TRIGGER generation_set_delete BEFORE DELETE ON text_chunk_sets
WHEN EXISTS(SELECT 1 FROM vector_index_generation WHERE space_id=OLD.space_id)
BEGIN
  UPDATE vector_index_generation SET token=lower(hex(randomblob(16))) WHERE space_id=OLD.space_id;
  INSERT INTO vector_index_changes SELECT OLD.space_id,id FROM text_chunks WHERE set_id=OLD.id LIMIT 1025;
END;
CREATE TRIGGER generation_adoption AFTER UPDATE OF is_adopted ON document_versions
WHEN OLD.is_adopted<>NEW.is_adopted AND EXISTS(SELECT 1 FROM vector_index_generation)
BEGIN
  UPDATE vector_index_generation SET token=lower(hex(randomblob(16)))
    WHERE space_id IN (SELECT space_id FROM text_chunk_sets WHERE version_id=NEW.id);
  INSERT INTO vector_index_changes SELECT DISTINCT space_id,'' FROM text_chunk_sets WHERE version_id=NEW.id;
END;
-- Text/status changes already invalidate text_chunks via chunk_page_text_changed.
CREATE TRIGGER generation_page_location AFTER UPDATE OF page_no,document_id,source_file_id,version_id,uuid ON pages
WHEN EXISTS(SELECT 1 FROM vector_index_generation)
 AND (OLD.page_no IS NOT NEW.page_no OR OLD.document_id IS NOT NEW.document_id
      OR OLD.source_file_id IS NOT NEW.source_file_id OR OLD.version_id IS NOT NEW.version_id OR OLD.uuid IS NOT NEW.uuid)
BEGIN
  UPDATE vector_index_generation SET token=lower(hex(randomblob(16)))
    WHERE space_id IN (
      SELECT cs.space_id FROM chunk_spans s
      CROSS JOIN text_chunks c ON c.id=s.chunk_id
      CROSS JOIN text_chunk_sets cs ON cs.id=c.set_id WHERE s.page_id=NEW.id
    );
  INSERT INTO vector_index_changes
    SELECT DISTINCT cs.space_id,'' FROM chunk_spans s
    CROSS JOIN text_chunks c ON c.id=s.chunk_id
    CROSS JOIN text_chunk_sets cs ON cs.id=c.set_id WHERE s.page_id=NEW.id;
END;

-- A replacement parse can move evidence boundaries without changing OCR
-- text. Invalidate just the affected structured segments, across all spaces.
CREATE TRIGGER invalidate_layout_insert AFTER INSERT ON page_parse_results
WHEN NEW.stale=0
BEGIN
  UPDATE text_chunks SET state='stale' WHERE state IN ('active','ready','pending')
    AND id IN (
      SELECT s.chunk_id FROM chunk_spans s
      CROSS JOIN text_chunks c ON c.id=s.chunk_id
      CROSS JOIN text_chunk_sets cs ON cs.id=c.set_id
      WHERE s.page_id IN (NEW.page_id)
        AND CASE WHEN json_valid(cs.recipe_json) THEN json_extract(cs.recipe_json,'$.mode') END='structured'
    );
END;
CREATE TRIGGER invalidate_layout_update AFTER UPDATE OF page_id,result_json,source_text_sha256,stale ON page_parse_results
WHEN (OLD.page_id IS NOT NEW.page_id OR OLD.stale IS NOT NEW.stale
      OR OLD.source_text_sha256 IS NOT NEW.source_text_sha256 OR OLD.result_json IS NOT NEW.result_json)
BEGIN
  UPDATE text_chunks SET state='stale' WHERE state IN ('active','ready','pending')
    AND id IN (
      SELECT s.chunk_id FROM chunk_spans s
      CROSS JOIN text_chunks c ON c.id=s.chunk_id
      CROSS JOIN text_chunk_sets cs ON cs.id=c.set_id
      WHERE s.page_id IN (OLD.page_id,NEW.page_id)
        AND CASE WHEN json_valid(cs.recipe_json) THEN json_extract(cs.recipe_json,'$.mode') END='structured'
    );
END;
CREATE TRIGGER invalidate_layout_delete BEFORE DELETE ON page_parse_results
WHEN OLD.stale=0
BEGIN
  UPDATE text_chunks SET state='stale' WHERE state IN ('active','ready','pending')
    AND id IN (
      SELECT s.chunk_id FROM chunk_spans s
      CROSS JOIN text_chunks c ON c.id=s.chunk_id
      CROSS JOIN text_chunk_sets cs ON cs.id=c.set_id
      WHERE s.page_id IN (OLD.page_id)
        AND CASE WHEN json_valid(cs.recipe_json) THEN json_extract(cs.recipe_json,'$.mode') END='structured'
    );
END;
