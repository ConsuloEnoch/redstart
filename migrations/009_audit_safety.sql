-- 009_audit_safety.sql — 可校验迁移 + 重 OCR 页级尝试审计
ALTER TABLE schema_migrations ADD COLUMN script_sha256 TEXT;

CREATE TABLE page_ocr_attempts (
  id INTEGER PRIMARY KEY,
  page_id INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
  job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
  engine TEXT,
  status TEXT NOT NULL CHECK (status IN ('done', 'failed', 'cancelled')),
  error TEXT,
  created_at TEXT DEFAULT (datetime('now','localtime'))
);
CREATE INDEX idx_page_ocr_attempts_page ON page_ocr_attempts(page_id, id);
CREATE INDEX idx_page_ocr_attempts_job ON page_ocr_attempts(job_id);
