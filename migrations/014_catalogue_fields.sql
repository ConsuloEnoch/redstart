-- Local catalogue definitions, exact sort keys and idempotent manual entries.
ALTER TABLE documents ADD COLUMN entry_origin TEXT NOT NULL DEFAULT 'import'
  CHECK(entry_origin IN ('import','manual'));
ALTER TABLE documents ADD COLUMN delete_revision INTEGER NOT NULL DEFAULT 0;

CREATE TABLE catalogue_fields (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL COLLATE NOCASE UNIQUE,
  kind TEXT NOT NULL CHECK(kind IN ('text','number','date','choice')),
  active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
  revision INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE catalogue_options (
  id TEXT PRIMARY KEY,
  field_id TEXT NOT NULL REFERENCES catalogue_fields(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  ordinal INTEGER NOT NULL,
  active INTEGER NOT NULL CHECK(active IN (0,1)),
  UNIQUE(field_id,id)
);
CREATE INDEX catalogue_options_field ON catalogue_options(field_id,ordinal);
CREATE TABLE catalogue_values (
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  field_id TEXT NOT NULL REFERENCES catalogue_fields(id) ON DELETE CASCADE,
  value TEXT NOT NULL,
  text_key TEXT,
  number_key BLOB CHECK(number_key IS NULL OR (typeof(number_key)='blob' AND length(number_key)=24)),
  date_start INTEGER, date_end INTEGER,
  option_id TEXT,
  PRIMARY KEY(document_id,field_id),
  FOREIGN KEY(field_id,option_id) REFERENCES catalogue_options(field_id,id)
);
CREATE INDEX catalogue_text_keys ON catalogue_values(field_id,text_key);
CREATE INDEX catalogue_number_keys ON catalogue_values(field_id,number_key);
CREATE INDEX catalogue_date_keys ON catalogue_values(field_id,date_start,date_end);
CREATE INDEX catalogue_choice_keys ON catalogue_values(field_id,option_id);
CREATE TABLE catalogue_create_receipts (
  request_id TEXT PRIMARY KEY, request_hash TEXT NOT NULL, document_uuid TEXT NOT NULL
);
CREATE TRIGGER catalogue_value_insert AFTER INSERT ON catalogue_values BEGIN
  UPDATE documents SET delete_revision=delete_revision+1 WHERE id=NEW.document_id;
END;
CREATE TRIGGER catalogue_value_update AFTER UPDATE ON catalogue_values BEGIN
  UPDATE documents SET delete_revision=delete_revision+1 WHERE id IN (NEW.document_id,OLD.document_id);
END;
CREATE TRIGGER catalogue_value_delete AFTER DELETE ON catalogue_values BEGIN
  UPDATE documents SET delete_revision=delete_revision+1 WHERE id=OLD.document_id;
END;
