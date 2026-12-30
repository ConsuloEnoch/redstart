-- 005_v03.sql — v0.3 AI 检索：页级向量存储（bge-small-zh-v1.5，512 维）
-- 设计：独立表而非 pages 加列——向量是可整体重建的派生数据（同 FTS 的定位），
-- 换嵌入模型时按 model 列隔离新旧向量（复合主键 page_id+model，同页可存多模型），
-- pages 表保持瘦。
-- BLOB 布局：L2 归一化后的 float32 小端序列，dim*4 字节（512 维 = 2048 字节/页，
-- 1 万页 ≈ 20MB）。归一化后余弦相似度 = 纯点积，检索无需再除模长。
-- ON DELETE CASCADE：reocr 的 DELETE FROM pages 自动清向量（connect 已开 foreign_keys=ON）。
CREATE TABLE page_vectors (
  page_id  INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
  model    TEXT NOT NULL,                 -- 嵌入模型短名，如 "bge-small-zh-v1.5"
  dim      INTEGER NOT NULL,              -- 512
  vec      BLOB NOT NULL,                 -- float32 小端，dim*4 字节
  text_len INTEGER NOT NULL DEFAULT 0,    -- 嵌入时文本字符数（截断审计）
  created_at TEXT DEFAULT (datetime('now','localtime')),
  PRIMARY KEY (page_id, model)
);
CREATE INDEX idx_page_vectors_model ON page_vectors(model);
