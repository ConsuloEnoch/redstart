-- Zotero bibliographic links and pre-allocated write log (schema 13).
-- Links use immutable document UUIDs rather than numeric row IDs.
CREATE TABLE zotero_links (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  document_uuid TEXT NOT NULL UNIQUE REFERENCES documents(uuid) ON DELETE CASCADE,
  instance_id TEXT NOT NULL,
  library_type TEXT NOT NULL CHECK(library_type IN ('user','group')),
  group_id INTEGER,
  item_key TEXT NOT NULL,
  item_type TEXT NOT NULL,
  last_snapshot_json TEXT NOT NULL,
  last_date_modified TEXT,
  managed_fields_json TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'linked' CHECK(status IN ('linked','needs_review')),
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  CHECK(
    (library_type = 'user' AND group_id IS NULL)
    OR (library_type = 'group' AND group_id IS NOT NULL AND group_id > 0)
  )
);
CREATE INDEX idx_zotero_links_target ON zotero_links(instance_id, library_type, group_id, item_key);

CREATE TABLE zotero_write_log (
  request_id TEXT PRIMARY KEY,
  document_uuid TEXT NOT NULL,
  operation TEXT NOT NULL CHECK(operation IN ('create','update')),
  instance_id TEXT NOT NULL,
  library_type TEXT NOT NULL CHECK(library_type IN ('user','group')),
  group_id INTEGER,
  item_key TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('pending','succeeded','conflict','failed','uncertain','cancelled')),
  error_code TEXT,
  error_message TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  CHECK(
    (library_type = 'user' AND group_id IS NULL)
    OR (library_type = 'group' AND group_id IS NOT NULL AND group_id > 0)
  )
);
CREATE INDEX idx_zotero_write_log_doc ON zotero_write_log(document_uuid, created_at);
CREATE INDEX idx_zotero_write_log_state ON zotero_write_log(state, updated_at);
