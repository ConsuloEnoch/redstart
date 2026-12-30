-- v0.3.5 页面级时间标注：每页覆盖的公元年（年谱/档案类编年文献的检索维度）
-- 与 page_labels 同构：source（regex/llm/manual）+ confidence（pending/confirmed）流转，
-- confirmed 永不被 scan 覆盖；year_int 存换算后的公元年（过滤与排序用），time_label 存原文。
CREATE TABLE page_times (
  id INTEGER PRIMARY KEY,
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  scan_page_no INTEGER NOT NULL,     -- 物理扫描页序（对应 pages.page_no）
  year_int INTEGER,                  -- 换算后的公元年（如民国二十年=1931）
  time_label TEXT,                   -- 原文时间串（如"民国二十年一月"）
  source TEXT NOT NULL DEFAULT 'manual',   -- regex（正则扫描）/ llm（LLM 补漏）/ manual
  confidence TEXT NOT NULL DEFAULT 'pending',
  created_at TEXT DEFAULT (datetime('now','localtime')),
  updated_at TEXT DEFAULT (datetime('now','localtime')),
  UNIQUE(document_id, scan_page_no)
);
CREATE INDEX idx_page_times_year ON page_times(document_id, year_int);
