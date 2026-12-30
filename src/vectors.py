"""嵌入与向量检索：页级语义向量（numpy 暴力扫）。

设计上限（经验证适用于 ≤10 万页）：全量加载 + 点积——1 万页 ≈ 20MB 向量、
10 万页 ≈ 200MB、10 万×512 点积 <100ms；个人库规模（几千页，上限 5 万页）
远未触及。超出后应换 sqlite-vec 或分块索引，semantic_search 超限时会告警。

向量一致性只有一条规则（全幂等，无脏标记/状态机/触发器）：
「ocr_status='done' 且该 model 无向量行 = 待嵌入」——
- 新 ingest 页天然无向量行 → sk embed 自动补（OCR 关键路径不加载 onnxruntime）
- ocr-edit 校对 → ocredit 层显式 DELETE 该页向量 → 下次 embed 重算
- reocr/delete → pages 级联删除（ON DELETE CASCADE）自动清向量
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Protocol

import numpy as np

from . import repo
from .db import LIB_DB_NAME, connect
from .filters import DocFilter, resolve_doc_ids
from .log import get_logger
from .textnorm import normalize

_log = get_logger()

TRUNCATE_CHARS = 400  # BPE 混合文本 1 字可 >1 token；400 字符为 bge 512 token 上限留足余量
SCALE_WARN_PAGES = 100_000  # 暴力扫设计上限告警线

# fastembed 模型名映射（短名 → fastembed 支持的模型标识）
FASTEMBED_MODELS = {
    "bge-small-zh-v1.5": "BAAI/bge-small-zh-v1.5",
}


class Embedder(Protocol):
    name: str  # 模型短名，如 "bge-small-zh-v1.5"（DB 存短名）
    dim: int   # 512

    def embed_passages(self, texts: list[str]) -> list[np.ndarray]:
        """批量嵌入文档段（已 L2 归一）。"""
        ...

    def embed_query(self, text: str) -> np.ndarray:
        """嵌入查询（已 L2 归一）。"""
        ...


class MockEmbedder:
    """测试用确定性伪向量：字符袋（每字符 hash 到 dim 维之一 +1，L2 归一）。

    效果：字符重叠大的文本余弦高 → 语义检索排序在离线测试中可断言。
    """
    name = "mock-embed"
    dim = 512

    def _bag(self, text: str) -> np.ndarray:
        v = np.zeros(self.dim, dtype=np.float32)
        for ch in text:
            v[hash(ch) % self.dim] += 1.0
        n = np.linalg.norm(v)
        return v / n if n > 0 else v

    def embed_passages(self, texts: list[str]) -> list[np.ndarray]:
        return [self._bag(t) for t in texts]

    def embed_query(self, text: str) -> np.ndarray:
        return self._bag(text)


class FastembedEmbedder:
    """bge-small-zh-v1.5 via fastembed（ONNX runtime，CPU 零显存）。

    fastembed 惰性 import（模块顶层只依赖 numpy）——测试路径永不触达。
    输入统一截断 TRUNCATE_CHARS=400 字符（调用方负责计数）。
    """
    name = "bge-small-zh-v1.5"
    dim = 512

    def __init__(self, cache_dir: str | Path | None = None) -> None:
        cache = Path(cache_dir) if cache_dir else _ensure_ascii_cache()
        cache.mkdir(parents=True, exist_ok=True)
        # 必须在 import fastembed 前设置缓存路径（hf_hub 下载与本地模型加载都用它）
        import os
        os.environ.setdefault("FASTEMBED_CACHE_PATH", str(cache))
        from fastembed import TextEmbedding
        model_id = FASTEMBED_MODELS.get(self.name, self.name)
        self._model = TextEmbedding(model_name=model_id, cache_dir=str(cache))

    def _l2(self, vec: np.ndarray) -> np.ndarray:
        n = np.linalg.norm(vec)
        return (vec / n).astype(np.float32) if n > 0 else vec.astype(np.float32)

    def embed_passages(self, texts: list[str]) -> list[np.ndarray]:
        # fastembed 0.4：passage 用 embed()（0.3 的 passage_embed 已改名）
        out = self._model.embed([t[:TRUNCATE_CHARS] for t in texts])
        return [self._l2(np.asarray(v, dtype=np.float32)) for v in out]

    def embed_query(self, text: str) -> np.ndarray:
        out = list(self._model.query_embed([text[:TRUNCATE_CHARS]]))
        return self._l2(np.asarray(out[0], dtype=np.float32))


def _ensure_ascii_cache() -> Path:
    """fastembed 缓存目录：始终位于用户可写运行目录。"""
    from .runtime_paths import cache_dir
    return cache_dir("fastembed")


def current_vector_space(library) -> str | None:
    """Resolve the selected space without starting a model or blocking browsing."""
    from .processing import resolve_profile, vector_space, ModelError
    try:
        with connect(Path(library)/LIB_DB_NAME) as conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='library_ingestion_defaults'").fetchone():
                row=conn.execute('SELECT index_space_id FROM library_ingestion_defaults WHERE singleton=1').fetchone()
                if row is not None:return row[0]
    except sqlite3.Error:pass
    try:
        settings = resolve_profile(library=library).get('embedding')
        return vector_space(settings) if settings else None
    except (ModelError, OSError):
        return None


def get_embedder(library, *, mock: bool = False) -> Embedder:
    if mock:
        return MockEmbedder()
    if (current_vector_space(library) or '').startswith('space-v3:'):
        from .business_pipeline import current_embedder
        return current_embedder(library)
    from .processing import resolve_profile,create_embedder
    profile=resolve_profile(library=library)
    return create_embedder(profile)


def embed_missing(library, embedder: Embedder, *, doc_ids: list[int] | None = None,
                  batch: int = 16, progress=None, should_cancel=None,file_ids:list[int]|None=None,
                  job_id: int | None = None) -> dict:
    """批量为 done 且该 model 无向量的页生成向量（幂等、逐批 commit 可续传）。

    返回 {embedded, skipped_empty, truncated, model, dim}：
    truncated = 原文超 400 字符被截断的页数（进 CLI 输出与文件日志，可回溯）。
    """
    if getattr(embedder,'is_chunk_embedder',False):
        from .chunk_index import embed_missing as embed_chunks
        return embed_chunks(library,embedder,doc_ids=doc_ids,file_ids=file_ids,progress=progress,should_cancel=should_cancel,job_id=job_id)
    library = Path(library)
    conn = connect(library / LIB_DB_NAME)
    embedded = skipped = truncated = 0
    cancelled=False
    file_aware=bool(progress and hasattr(progress,'file_stopped'))
    if file_aware:batch=1 # Bind every cloud request to one physical source file.
    current_file=None
    def global_cancelled():
        callback=getattr(should_cancel,'cancel_only',should_cancel)
        return bool(callback and callback())
    def page_cancelled():
        return global_cancelled() or bool(file_aware and current_file is not None and progress.file_stopped(current_file))
    def request_cancelled():
        if page_cancelled():return True
        if file_aware and current_file is not None:return not progress.before_page(current_file)
        return bool(should_cancel and should_cancel())
    request_cancelled.cancel_only=page_cancelled
    if hasattr(embedder,'set_cancel'):embedder.set_cancel(request_cancelled)
    try:
        rows = repo.missing_vector_pages(conn, embedder.name, doc_ids=doc_ids,file_ids=file_ids)
        # 空文本页跳过（ocr_text_norm 为空串）
        rows = [r for r in rows]
        if progress:
            progress.start(1, total_pages=len(rows))
        for i in range(0, len(rows), batch):
            current_file=None
            if global_cancelled():cancelled=True;break
            chunk = rows[i:i + batch]
            if progress and hasattr(progress,'before_page'):chunk=[r for r in chunk if progress.before_page(r['source_file_id'])]
            if file_aware and chunk:current_file=chunk[0]['source_file_id']
            texts, kept = [], []
            for r in chunk:
                text = (r["ocr_text_norm"] or "").strip()
                if not text:
                    skipped += 1
                    continue
                if not getattr(embedder,'full_text',False) and len(text) > TRUNCATE_CHARS:
                    truncated += 1
                    text = text[:TRUNCATE_CHARS]
                texts.append(text)
                kept.append((r, len(text)))
            if not texts:
                continue
            from .processing import ProcessingCancelled
            try:
                from .processing import validate_vectors
                vecs=validate_vectors(embedder.embed_passages(texts),len(texts),embedder.dim)
            except ProcessingCancelled:
                if file_aware and current_file is not None and progress.file_stopped(current_file) and not global_cancelled():continue
                cancelled=True;break
            except Exception as exc:
                if job_id is not None:
                    with conn:
                        for row,_ in kept:
                            repo.log(conn,'embed_failed',document_id=row['document_id'],file_id=row['source_file_id'],
                                     job_id=job_id,page_no=row['page_no'],detail=f"页面向量失败（{type(exc).__name__}）")
                raise
            with conn:
                for (row, tlen), vec in zip(kept, vecs):
                    repo.set_page_vector(
                        conn, row["id"], embedder.name, embedder.dim,
                        vec.astype(np.float32).tobytes(), tlen)
                    if job_id is not None:
                        repo.log(conn,'embed',document_id=row['document_id'],file_id=row['source_file_id'],
                                 job_id=job_id,page_no=row['page_no'],detail="页面向量已保存")
            embedded += len(texts)
            if progress:
                if hasattr(progress,'file_page_done'):
                    for r in chunk:progress.file_page_done(r['source_file_id'],False)
                for _ in texts:
                    progress.page_done()
        if truncated:
            _log.info("embed: %d 页超 %d 字符被截断（sk embed 可用 sk show 查看全文）",
                      truncated, TRUNCATE_CHARS)
    finally:
        conn.close()
    return {"embedded": embedded, "skipped_empty": skipped,
            "truncated": truncated, "model": embedder.name, "dim": embedder.dim,"cancelled":cancelled}


def _vector_rows(conn: sqlite3.Connection, model: str, *, tag: str | None,
                 doc_type: str | None, doc_ids: list[int] | None,
                 year: tuple[int, int] | None = None,
                 confirmed_only: bool = False):
    """载入该 model 全部向量（带过滤），返回 (rows, N×dim 矩阵)。

    字段条件不在此处理：统一由调用方先走 filters.resolve_doc_ids 折叠成
    doc_ids（与 search.py 三入口同一入口，防漂移）。

    下方 year/confirmed 的 SQL 仍与 search.py::_filter_sql 重复，
    是历史遗留的两份实现——任何改动必须通过
    tests/test_field_filter.py::test_filter_parity。
    （彻底消除需要让本函数直接复用 _filter_sql，属 v0.5 重构范围。）
    """
    from .edition_scope import adopted
    pages_tbl = adopted(conn, "pages")
    sql = f"""SELECT v.page_id, v.dim, v.vec
             FROM page_vectors v
             JOIN {pages_tbl} p ON p.id = v.page_id
             JOIN documents d ON d.id = p.document_id
             WHERE v.model = ?"""
    params: list = [model]
    if tag:
        sql += """ AND d.id IN (SELECT dt.document_id FROM document_tags dt
                      JOIN tags t ON t.id = dt.tag_id WHERE t.name = ?)"""
        params.append(tag)
    if doc_type:
        sql += " AND d.doc_type = ?"
        params.append(doc_type)
    if doc_ids:
        sql += f" AND d.id IN ({','.join('?' * len(doc_ids))})"
        params.extend(doc_ids)
    if year is not None or confirmed_only:
        year = year or (1, 9999)
        conf = "= 'confirmed'" if confirmed_only else "IN ('confirmed', 'pending')"
        # 区间相交（与 search.py _filter_sql 逐字一致）
        sql += f"""
            AND EXISTS (SELECT 1 FROM page_times pt
                        WHERE pt.document_id = d.id
                          AND pt.scan_page_no = p.page_no
                          AND pt.year_int <= ?
                          AND COALESCE(pt.year_end_int, pt.year_int) >= ?
                          AND pt.confidence {conf})"""
        params.extend([year[1], year[0]])   # (hi, lo)
    rows = conn.execute(sql, params).fetchall()
    if not rows:
        return [], None
    dim = rows[0]["dim"]
    mat = np.frombuffer(b"".join(r["vec"] for r in rows),
                        dtype=np.float32).reshape(len(rows), dim)
    return rows, mat


def semantic_search(library, query: str, *, embedder: Embedder | None = None,
                    top_k: int = 8, tag: str | None = None,
                    doc_type: str | None = None,
                    doc_ids: list[int] | None = None,
                    year: tuple[int, int] | None = None,
                    confirmed_only: bool = False,
                    fields: DocFilter | None = None) -> list[dict]:
    """语义检索：query 归一简体 → embed → 与该 model 全量向量点积 → top-k 回表。

    fields：文献字段条件（见 filters.py）——必须走与 search.py 相同的
    resolve_doc_ids，否则 ask 与 search 的召回范围会漂移。
    """
    if embedder is None:
        embedder = get_embedder(library)
    if getattr(embedder,'is_chunk_embedder',False):
        from .chunk_index import search
        return search(library,query,embedder,top_k=top_k,tag=tag,doc_type=doc_type,doc_ids=doc_ids,
                      year=year,confirmed_only=confirmed_only,fields=fields)
    library = Path(library)
    conn = connect(library / LIB_DB_NAME)
    try:
        doc_ids = resolve_doc_ids(conn, fields, doc_ids)
        if doc_ids is not None and not doc_ids:
            return []                       # 字段条件已排除全部文献
        vrows, mat = _vector_rows(conn, embedder.name, tag=tag,
                                  doc_type=doc_type, doc_ids=doc_ids,
                                  year=year, confirmed_only=confirmed_only)
        if not vrows:
            return []
        if len(vrows) > SCALE_WARN_PAGES:
            _log.warning("向量规模 %d 页超设计上限 %d，内存/耗时将增长，"
                         "考虑分块索引或 sqlite-vec", len(vrows), SCALE_WARN_PAGES)
        qvec = embedder.embed_query(normalize(query))
        from .processing import cosine_scores
        scores = cosine_scores(mat, qvec)
        k = min(top_k, len(vrows))
        top = np.argpartition(-scores, k - 1)[:k]
        top = top[np.argsort(-scores[top])]  # 降序
        out = []
        for idx in top:
            page_id = vrows[idx]["page_id"]
            row = conn.execute(
                """SELECT p.id AS page_id, d.id AS doc_id, d.title, p.page_no,
                          p.ocr_text
                   FROM pages p JOIN documents d ON d.id = p.document_id
                   WHERE p.id = ?""", (page_id,)).fetchone()
            if row is None:
                continue  # 向量行与页不一致的边角（理论不可达，外键保证）
            out.append({"page_id": page_id, "doc_id": row["doc_id"],
                        "title": row["title"], "page_no": row["page_no"],
                        "ocr_text": row["ocr_text"],
                        "score": float(scores[idx])})
        return out
    finally:
        conn.close()


def vector_stats(library,model:str|None=None) -> dict:
    """{done_pages, vectorized_pages, model, dim}——ask 前置检查用。"""
    if model is None:
        selected = current_vector_space(library)
        if (selected or '').startswith('space-v3:'):model = selected
    conn = connect(Path(library) / LIB_DB_NAME)
    try:
        if (model or '').startswith('space-v3:'):
            from .chunk_index import coverage
            result=coverage(conn,model)
            row=conn.execute('SELECT dim FROM chunk_vectors WHERE space_id=? LIMIT 1',(model,)).fetchone()
            return result|{'dim':row[0] if row else None}
        from .edition_scope import adopted
        done = conn.execute(
            f"SELECT COUNT(*) c FROM {adopted(conn, 'pages')} WHERE ocr_status='done'").fetchone()["c"]
        r = conn.execute(
            """SELECT model, dim, COUNT(*) c FROM page_vectors
               WHERE (? IS NULL OR model=?) GROUP BY model ORDER BY c DESC LIMIT 1""",(model,model)).fetchone()
        return {"done_pages": done,
                "vectorized_pages": r["c"] if r else 0,
                "model": r["model"] if r else None,
                "dim": r["dim"] if r else None}
    finally:
        conn.close()
