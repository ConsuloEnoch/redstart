-- v0.3.6 页面时间精确到年月日 + 范围：一页可覆盖一段时间（年谱一页多条目，
-- 取页内最早~最晚时间）。date_start/date_end 为 ISO 字符串（"1931"、"1931-09"、
-- "1931-09-18"，精度随原文）；year_int/year_end_int 为起止公元年（过滤用，
-- 区间相交语义）。已有数据回填 date_start = year_int（单年精度）。
ALTER TABLE page_times ADD COLUMN date_start TEXT;
ALTER TABLE page_times ADD COLUMN date_end TEXT;
ALTER TABLE page_times ADD COLUMN year_end_int INTEGER;

UPDATE page_times SET date_start = CAST(year_int AS TEXT)
 WHERE date_start IS NULL;
