-- 004_v021_bookmarks.sql — v0.2.1 书签（目录/章节导航，对齐 PDF outline 概念）
-- 借鉴成熟书签软件（JPdfBookmarks 等）：层级 + 标题 + 页定位；
-- book_page_label 与 page_labels 映射联动，scan_page_no 永远指向物理扫描页。
CREATE TABLE bookmarks (
  id INTEGER PRIMARY KEY,
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  level INTEGER NOT NULL DEFAULT 1,     -- 层级：1 章 / 2 节 / 3 小节……
  title TEXT NOT NULL,
  scan_page_no INTEGER,                 -- 物理扫描页序（对应 pages.page_no）
  book_page_label TEXT,                 -- 原书页码（经 page_labels 换算，可空）
  created_at TEXT DEFAULT (datetime('now','localtime')),
  UNIQUE (document_id, title, scan_page_no)
);
CREATE INDEX idx_bookmarks_doc ON bookmarks(document_id);
