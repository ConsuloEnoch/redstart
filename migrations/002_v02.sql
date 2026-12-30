-- 002_v02.sql — v0.2 schema：批量作业框架 + 页码映射
-- 依赖 001_init.sql（documents/files/pages 等已存在）

-- 批量作业（一次 ingest / reocr 等即一个 job）
CREATE TABLE jobs (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,                -- ingest / reocr / ...
  status TEXT NOT NULL DEFAULT 'pending',  -- pending/running/done/cancelled/failed
  engine TEXT,                       -- 使用的 OCR 引擎名
  params TEXT,                       -- 作业参数（JSON 文本，便于复现）
  total_items INTEGER NOT NULL DEFAULT 0,
  done_items INTEGER NOT NULL DEFAULT 0,
  failed_items INTEGER NOT NULL DEFAULT 0,
  skipped_items INTEGER NOT NULL DEFAULT 0,
  note TEXT,
  created_at TEXT DEFAULT (datetime('now','localtime')),
  started_at TEXT,
  finished_at TEXT
);

-- 作业明细（逐文件/逐文档一行，断点续传与去重预检的落点）
CREATE TABLE job_items (
  id INTEGER PRIMARY KEY,
  job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  item_path TEXT NOT NULL,           -- 源文件路径（consume 下的相对或绝对路径）
  content_hash TEXT,                 -- 预检时算好的 sha256（用于重复判定）
  status TEXT NOT NULL DEFAULT 'pending',  -- pending/running/done/skipped/failed
  reason TEXT,                       -- skipped/failed 原因（dup / unsupported / error...）
  document_id INTEGER,               -- 成功入库后回填（不设外键：job 生命周期独立于文档）
  file_id INTEGER,
  error TEXT,
  created_at TEXT DEFAULT (datetime('now','localtime')),
  updated_at TEXT DEFAULT (datetime('now','localtime'))
);
CREATE INDEX idx_job_items_job ON job_items(job_id);
CREATE INDEX idx_job_items_hash ON job_items(content_hash);

-- 页码映射：物理扫描页序 <-> 原书标注页码
-- source 三级来源：textlayer（PDF 原生文本层）/ regex（OCR 正则候选）/ manual（人工）
-- confidence：pending（候选待确认）/ confirmed（已确认）
CREATE TABLE page_labels (
  id INTEGER PRIMARY KEY,
  document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  scan_page_no INTEGER NOT NULL,     -- 物理扫描页序（对应 pages.page_no）
  book_page_label TEXT,              -- 原书标注页码，如 "p.123" / "上卷 p.45"
  volume TEXT,                       -- 卷
  issue TEXT,                        -- 册/期
  source TEXT NOT NULL DEFAULT 'manual',
  confidence TEXT NOT NULL DEFAULT 'pending',
  created_at TEXT DEFAULT (datetime('now','localtime')),
  updated_at TEXT DEFAULT (datetime('now','localtime')),
  UNIQUE (document_id, scan_page_no)
);
CREATE INDEX idx_page_labels_doc ON page_labels(document_id);
