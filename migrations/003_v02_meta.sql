-- 003_v02_meta.sql — v0.2 引用管理所需元数据字段（GB/T 7714 / Chicago / BibTeX）
ALTER TABLE documents ADD COLUMN author TEXT;      -- 主要责任者（可多人，逗号分隔）
ALTER TABLE documents ADD COLUMN publisher TEXT;   -- 出版者（出版社/机构）
ALTER TABLE documents ADD COLUMN pub_place TEXT;   -- 出版地
ALTER TABLE documents ADD COLUMN pub_year TEXT;    -- 出版/形成年份（引用用，区别于 date_sort）
