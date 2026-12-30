-- 006_v032_bookmeta.sql — v0.3.2 图书元数据与引注增强
-- isbn：--fetch 自动注入 / --manual 向导 / --isbn 手动存的 ISBN（民国史料多为 NULL）
-- meta_source：最近一次有效注入的来源审计（openlibrary / googlebooks / manual），
--               参数式 sk meta 编辑同样计 manual；元数据全空时为 NULL。
ALTER TABLE documents ADD COLUMN isbn TEXT;
ALTER TABLE documents ADD COLUMN meta_source TEXT;
