-- Per-document historical item time (0..1 per catalogue entry).
-- Shared across all pages, source files and text versions; independent of
-- documents.pub_year, documents.date_display and version-scoped page_times.
-- Only explicit dates/years with computable Gregorian Rata Die bounds are stored.
CREATE TABLE document_times (
  document_id INTEGER PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
  raw_text TEXT NOT NULL CHECK(length(trim(raw_text)) BETWEEN 1 AND 120),
  calendar TEXT NOT NULL CHECK(calendar IN ('gregorian','lunar','unspecified')),
  precision TEXT NOT NULL CHECK(precision IN ('year','month','day','range')),
  start_day INTEGER NOT NULL,
  end_day INTEGER NOT NULL CHECK(end_day >= start_day),
  start_iso TEXT NOT NULL,
  end_iso TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'manual' CHECK(source = 'manual'),
  updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX document_times_span ON document_times(start_day, end_day);

CREATE TRIGGER document_times_insert AFTER INSERT ON document_times BEGIN
  UPDATE documents SET delete_revision=delete_revision+1 WHERE id=NEW.document_id;
END;
CREATE TRIGGER document_times_update AFTER UPDATE ON document_times BEGIN
  UPDATE documents SET delete_revision=delete_revision+1 WHERE id IN (NEW.document_id,OLD.document_id);
END;
CREATE TRIGGER document_times_delete AFTER DELETE ON document_times BEGIN
  UPDATE documents SET delete_revision=delete_revision+1 WHERE id=OLD.document_id;
END;
