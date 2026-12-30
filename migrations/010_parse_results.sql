-- 页级模型解析结构。正文仍由 pages 管理，结构与正文一起提交。
CREATE TABLE page_parse_results (
    page_id INTEGER PRIMARY KEY REFERENCES pages(id) ON DELETE CASCADE,
    schema_version INTEGER NOT NULL DEFAULT 1,
    result_json TEXT NOT NULL,
    source_text_sha256 TEXT NOT NULL,
    stale INTEGER NOT NULL DEFAULT 0 CHECK (stale IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 覆盖人工校对和其他正文更新入口；成功重解析随后在同一事务中替换结构。
CREATE TRIGGER page_parse_results_text_changed
AFTER UPDATE OF ocr_text ON pages
WHEN OLD.ocr_text IS NOT NEW.ocr_text
BEGIN
    UPDATE page_parse_results SET stale = 1 WHERE page_id = NEW.id;
END;
