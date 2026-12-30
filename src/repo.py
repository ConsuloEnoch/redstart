"""所有写操作收口于此。禁止其他模块散写裸 SQL（FTS 一致性保障，见大纲问题 6）。"""
from __future__ import annotations

from .edition_scope import adopted

from contextlib import nullcontext
import sqlite3
import hashlib
import json
from typing import Any

# 元数据白名单。
# META_FIELDS：元数据向导 / 网络补全用的常规字段（v0.3 起）
# META_FIELDS_ALL：apply_meta 可写的常规字段和档案字段（含全宗）
#   （source_archive/identifier/date_display 原先在 cli.py 走另一条裸 SQL，
#    v0.4 收口到 apply_meta，否则 GUI 改「档号」还得再开一条路径）
META_FIELDS = ("title", "author", "doc_type", "publisher",
               "pub_place", "pub_year", "isbn")
META_FIELDS_ALL = META_FIELDS + ("source_archive", "source_collection", "identifier", "date_display")


def apply_meta(conn: sqlite3.Connection, doc_id: int,
               fields: dict[str, str | None], source: str, *, commit: bool = True) -> list[str]:
    """把非空 fields 更新到 documents（含 meta_source），返回更新的列名。

    原 cli.py::_apply_meta 原样搬来并扩到 META_FIELDS_ALL——GUI 的 metadata
    表单要用同一条路径，避免两处各写一份 UPDATE。
    fields 中：键不在白名单里 → 忽略；值为 None → 不改；值为 "" → 清空。
    """
    sets, vals = [], []
    for col in META_FIELDS_ALL:
        if col in fields and fields[col] is not None:
            sets.append(f"{col}=?")
            vals.append(fields[col])
    if not sets:
        return []
    sets.append("meta_source=?")
    vals.append(source)
    with conn if commit else nullcontext():
        conn.execute(
            f"UPDATE documents SET {', '.join(sets)}, "
            "updated_at=datetime('now','localtime') WHERE id=?",
            (*vals, doc_id))
    return [s.split("=")[0] for s in sets[:-1]]


def list_source_files(conn: sqlite3.Connection,
                      doc_id: int) -> list[sqlite3.Row]:
    """该史料全部源文件（role 优先、id 升序）。

    ⚠ 已知缺口：多卷册只能靠 role/id 排序猜顺序，files 表没有 volume 字段。
      GUI 的「打开源文件」应把全部候选列出来让用户选，不要静默取第一条
      （真实版 cmd_open 当前是 ORDER BY id LIMIT 1）。
    """
    return conn.execute(
        """SELECT * FROM files WHERE document_id=?
           ORDER BY CASE role WHEN 'original' THEN 0 ELSE 1 END, id""",
        (doc_id,)).fetchall()


def find_source_file(conn: sqlite3.Connection, doc_id: int, *,
                     role: str | None = None,
                     ext: str | None = None) -> sqlite3.Row | None:
    """定位该史料的源文件记录（找不到返回 None）。

    role: 指定角色（'original' 等）；None = 按既有优先级（original 优先、id 升序）
    ext : 限定扩展名（如 '.pdf'）——多卷册/同书多格式时需要。
    """
    for r in list_source_files(conn, doc_id):
        if role is not None and r["role"] != role:
            continue
        if ext is not None and not (r["file_ext"] or "").lower().endswith(
                ext.lower()):
            continue
        return r
    return None


# ---------- documents ----------

def list_documents(conn: sqlite3.Connection, *, limit: int = 20,
                   offset: int = 0, vector_model: str | None = None) -> tuple[list[sqlite3.Row], int]:
    """史料全目（含 tag 聚合与页级统计），返回 (行, 总数)。

    列集按 GUI「全目管理」书目表一次性取全（v0.4）：元数据全部字段 +
    files_count / pdf_path（打开源文件按钮）/ vector_pages（向量覆盖率）。
    ⚠ 已知缺口：pdf_path 多卷册时只能取 role 优先的第一条（files 无 volume 列）。
    """
    total = conn.execute("SELECT COUNT(*) c FROM documents").fetchone()["c"]
    rows = conn.execute(
        f"""SELECT d.id, d.title, d.doc_type, d.author, d.publisher, d.pub_place,
                  d.pub_year, d.isbn, d.source_archive, d.identifier,
                  d.date_display, d.ocr_status, d.page_count,
                  (SELECT COUNT(*) FROM {adopted(conn,'pages')} p
                    WHERE p.document_id=d.id AND p.ocr_status='done') AS pages_done,
                  (SELECT COUNT(*) FROM files f
                    WHERE f.document_id=d.id) AS files_count,
                  (SELECT f2.file_path FROM files f2
                    WHERE f2.document_id=d.id
                    ORDER BY CASE f2.role WHEN 'original' THEN 0
                                          WHEN 'derived'  THEN 1
                                          ELSE 2 END, f2.id
                    LIMIT 1) AS pdf_path,
                  (SELECT COUNT(DISTINCT v.page_id) FROM page_vectors v
                     JOIN {adopted(conn,'pages')} p2 ON p2.id = v.page_id
                    WHERE p2.document_id=d.id AND p2.ocr_status='done'
                      AND (? IS NULL OR v.model=?)
                      AND v.dim>0 AND length(v.vec)=v.dim*4) AS vector_pages,
                  (SELECT GROUP_CONCAT(t.name, ',') FROM document_tags dt
                    JOIN tags t ON t.id=dt.tag_id
                   WHERE dt.document_id=d.id) AS tags
           FROM documents d
           ORDER BY d.id LIMIT ? OFFSET ?""",
        (vector_model, vector_model, limit, offset),
    ).fetchall()
    if (vector_model or '').startswith('space-v3:'):
        from .chunk_index import coverage
        by_page=coverage(conn,vector_model)['page_coverage']
        documents={row['id']:dict(row,vector_pages=0,vector_partial_pages=0) for row in rows}
        for page in conn.execute(f"SELECT id,document_id FROM {adopted(conn,'pages')}"):
            target=documents.get(page['document_id'])
            if target is not None:
                value=by_page.get(page['id'],0)
                target['vector_pages']+=value==1
                target['vector_partial_pages']+=0<value<1
        rows=[documents[row['id']] for row in rows]
    return rows, total

def create_document(conn: sqlite3.Connection, title: str) -> int:
    cur = conn.execute(
        "INSERT INTO documents(title) VALUES (?)", (title,)
    )
    return int(cur.lastrowid)


def find_document_by_title(conn: sqlite3.Connection, title: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM documents WHERE title = ? ORDER BY id LIMIT 1", (title,)
    ).fetchone()


def get_document(conn: sqlite3.Connection, doc_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()


def update_document_status(conn: sqlite3.Connection, doc_id: int) -> None:
    """由页级状态汇总文档级 ocr_status，并刷新 page_count / updated_at。"""
    agg = conn.execute(
        f"""SELECT COUNT(*) AS total,
                  SUM(CASE WHEN ocr_status='done' THEN 1 ELSE 0 END) AS done,
                  SUM(CASE WHEN ocr_status='failed' THEN 1 ELSE 0 END) AS failed
           FROM {adopted(conn,'pages')} WHERE document_id = ?""",
        (doc_id,),
    ).fetchone()
    total, done, failed = agg["total"] or 0, agg["done"] or 0, agg["failed"] or 0
    if total == 0:
        status = "pending"
    elif failed > 0:
        status = "failed"
    elif done == total:
        status = "done"
    else:
        status = "processing"
    conn.execute(
        "UPDATE documents SET ocr_status=?, page_count=?, updated_at=datetime('now','localtime') WHERE id=?",
        (status, total, doc_id),
    )


# ---------- files ----------

def find_file_by_hash(conn: sqlite3.Connection, content_hash: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM files WHERE content_hash = ?", (content_hash,)
    ).fetchone()


def add_file(conn: sqlite3.Connection, document_id: int, role: str,
             file_path: str, file_ext: str, content_hash: str) -> int:
    cur = conn.execute(
        "INSERT INTO files(document_id, role, file_path, file_ext, content_hash) VALUES (?,?,?,?,?)",
        (document_id, role, file_path, file_ext, content_hash),
    )
    return int(cur.lastrowid)


# ---------- pages ----------

def ensure_page_placeholder(conn: sqlite3.Connection, document_id: int,
                            page_no: int, source_file_id: int | None) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO pages(document_id, page_no, source_file_id) VALUES (?,?,?)",
        (document_id, page_no, source_file_id),
    )


def pending_pages(conn: sqlite3.Connection, document_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        f"SELECT * FROM {adopted(conn,'pages')} WHERE document_id=? AND ocr_status != 'done' ORDER BY page_no",
        (document_id,),
    ).fetchall()


def fill_page(conn: sqlite3.Connection, page_id: int, *, text: str, norm: str,
              seg: str, engine: str, conf: float | None, status: str = "done",
              parse_result: Any = None, source: dict | None = None) -> None:
    # 先验证结构，再写正文；调用方事务同时保护正文、结构和 FTS。
    payload = parse_result.to_dict() if hasattr(parse_result, "to_dict") else {
        "text": text, "conf": conf,
        "blocks": getattr(parse_result, "blocks", []) if parse_result else [],
        "engine": engine,
        "metadata": getattr(parse_result, "metadata", {}) if parse_result else {},
        "page_size": getattr(parse_result, "page_size", None) if parse_result else None,
    }
    payload["source"] = dict(payload.get("source") or {}) | dict(source or {})
    if status == "done" and payload.get("status", "done") != "done":
        raise ValueError("解析结果未成功完成，不能将该页标为完成。")
    serialized = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    from .edition_scope import available as has_versions
    tracking = has_versions(conn)
    if tracking:
        from . import edition_history
        old = conn.execute("SELECT head_revision_id,ocr_text FROM pages WHERE id=?",(page_id,)).fetchone()
        if old and old[0] and old[1] != text:
            edition_history.remember_marks(conn,page_id,old[0])
    conn.execute(
        """UPDATE pages SET ocr_text=?, ocr_text_norm=?, ocr_text_seg=?,
               ocr_engine=?, ocr_conf=?, ocr_status=? WHERE id=?""",
        (text, norm, seg, engine, conf, status, page_id),
    )
    if tracking and status == 'done':
        edition_history.append(conn,page_id,text)
    if status == "done":
        conn.execute(
            """INSERT INTO page_parse_results
               (page_id, schema_version, result_json, source_text_sha256, stale)
               VALUES (?, 1, ?, ?, 0)
               ON CONFLICT(page_id) DO UPDATE SET schema_version=1,
               result_json=excluded.result_json,
               source_text_sha256=excluded.source_text_sha256,
               stale=0, created_at=datetime('now')""",
            (page_id, serialized, hashlib.sha256(text.encode("utf-8")).hexdigest()),
        )


def get_page_parse_result(conn: sqlite3.Connection, page_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM page_parse_results WHERE page_id=?", (page_id,)).fetchone()
    if row is None:
        return None
    return {"schema_version": row["schema_version"], "stale": bool(row["stale"]),
            "source_text_sha256": row["source_text_sha256"],
            "result": json.loads(row["result_json"]), "created_at": row["created_at"]}


def mark_page_failed(conn: sqlite3.Connection, page_id: int, engine: str) -> None:
    conn.execute(
        "UPDATE pages SET ocr_status='failed', ocr_engine=? WHERE id=?",
        (engine, page_id),
    )


def delete_pages_of_document(conn: sqlite3.Connection, document_id: int) -> None:
    conn.execute("DELETE FROM pages WHERE document_id=?", (document_id,))


def get_page(conn: sqlite3.Connection, document_id: int, page_no: int) -> sqlite3.Row | None:
    return conn.execute(f"SELECT * FROM {adopted(conn, 'pages')} WHERE document_id=? AND page_no=?", (document_id,page_no)).fetchone()


# ---------- tags ----------

def add_tag(conn: sqlite3.Connection, document_id: int, tag_name: str) -> None:
    conn.execute("INSERT OR IGNORE INTO tags(name) VALUES (?)", (tag_name,))
    row = conn.execute("SELECT id FROM tags WHERE name=?", (tag_name,)).fetchone()
    conn.execute(
        "INSERT OR IGNORE INTO document_tags(document_id, tag_id) VALUES (?,?)",
        (document_id, row["id"]),
    )


def remove_tag(conn: sqlite3.Connection, document_id: int, tag_name: str) -> None:
    conn.execute(
        """DELETE FROM document_tags WHERE document_id=? AND tag_id IN
               (SELECT id FROM tags WHERE name=?)""",
        (document_id, tag_name),
    )


def list_tags(conn: sqlite3.Connection, document_id: int | None = None) -> list[sqlite3.Row]:
    if document_id is None:
        return conn.execute(
            """SELECT t.name, COUNT(dt.document_id) AS n FROM tags t
               LEFT JOIN document_tags dt ON dt.tag_id=t.id
               GROUP BY t.id ORDER BY t.name"""
        ).fetchall()
    return conn.execute(
        """SELECT t.name FROM tags t JOIN document_tags dt ON dt.tag_id=t.id
           WHERE dt.document_id=? ORDER BY t.name""",
        (document_id,),
    ).fetchall()


# ---------- ingest_log ----------

def log(conn: sqlite3.Connection, action: str, *, document_id: int | None = None,
        file_id: int | None = None, engine: str | None = None,
        detail: str | None = None, elapsed_ms: int | None = None,
        job_id: int | None = None, page_no: int | None = None) -> None:
    if job_id is not None and conn.execute("SELECT 1 FROM sqlite_master WHERE name='job_history'").fetchone():
        conn.execute("""INSERT INTO ingest_log(document_id,file_id,action,engine,detail,elapsed_ms,job_id,page_no)
                        VALUES(?,?,?,?,?,?,?,?)""",
                     (document_id,file_id,action,engine,detail,elapsed_ms,job_id,page_no))
        return
    conn.execute(
        "INSERT INTO ingest_log(document_id, file_id, action, engine, detail, elapsed_ms) VALUES (?,?,?,?,?,?)",
        (document_id, file_id, action, engine, detail, elapsed_ms),
    )


# ---------- stats ----------

def stats(conn: sqlite3.Connection) -> dict[str, Any]:
    pages_tbl = adopted(conn, "pages")
    times_tbl = adopted(conn, "page_times")
    docs = conn.execute("SELECT COUNT(*) c FROM documents").fetchone()["c"]
    files = conn.execute("SELECT COUNT(*) c FROM files").fetchone()["c"]
    # Single-pass aggregation over (ocr_status, ocr_engine) using covering index
    # idx_pages_meta instead of four full-table scans over inline OCR text blobs.
    pages = 0
    low_conf = 0
    by_status: dict[str, int] = {}
    engines: dict[str, int] = {}
    for r in conn.execute(
        f"""SELECT ocr_status, ocr_engine, COUNT(*) AS c,
                   SUM(CASE WHEN ocr_conf IS NOT NULL AND ocr_conf < 0.85 THEN 1 ELSE 0 END) AS low_c
            FROM {pages_tbl}
            GROUP BY ocr_status, ocr_engine"""
    ):
        c = int(r["c"] or 0)
        pages += c
        low_conf += int(r["low_c"] or 0)
        st = r["ocr_status"]
        by_status[st] = by_status.get(st, 0) + c
        eng = r["ocr_engine"] or "(none)"
        engines[eng] = engines.get(eng, 0) + c
    failed_files = conn.execute(
        "SELECT COUNT(*) c FROM ingest_log WHERE action='failed'"
    ).fetchone()["c"]
    # 年份跨度：与检索口径一致——跨年页取 year_end_int 当上界（缺失则退回 year_int）
    yr = conn.execute(
        f"SELECT MIN(year_int) AS lo, "
        f"       MAX(COALESCE(year_end_int, year_int)) AS hi FROM {times_tbl}"
    ).fetchone()
    pc = conn.execute("PRAGMA page_count").fetchone()[0]
    ps = conn.execute("PRAGMA page_size").fetchone()[0]
    return {
        "documents": docs, "files": files, "pages": pages,
        "pages_by_status": by_status, "low_conf_pages": low_conf,
        "engines": engines, "failed_ingests": failed_files,
        # GUI 配置页「库信息」要显示的项；year_range 为 None 表示库内无时间标注
        "year_range": {"min": yr["lo"], "max": yr["hi"]},
        "db_size_mb": round(pc * ps / 1048576, 1),
    }


# ---------- v0.3 页向量（page_vectors 收口：写库不散落裸 SQL） ----------

def set_page_vector(conn: sqlite3.Connection, page_id: int, model: str,
                    dim: int, vec: bytes, text_len: int) -> None:
    """写入/覆盖该页某 model 的向量（BLOB = L2 归一 float32 小端）。"""
    conn.execute(
        """INSERT OR REPLACE INTO page_vectors
           (page_id, model, dim, vec, text_len, created_at)
           VALUES (?, ?, ?, ?, ?, datetime('now','localtime'))""",
        (page_id, model, dim, vec, text_len),
    )


def invalidate_page_vector(conn: sqlite3.Connection, page_id: int) -> None:
    """失效页向量及所有依赖此页的文本块；重新解析同文也需显式失效。"""
    conn.execute("DELETE FROM page_vectors WHERE page_id=?", (page_id,))
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunk_spans'").fetchone():
        conn.execute("UPDATE text_chunks SET state='stale' WHERE id IN (SELECT chunk_id FROM chunk_spans WHERE page_id=?)", (page_id,))


def record_page_ocr_attempt(conn: sqlite3.Connection, page_id: int,
                            job_id: int | None, engine: str, status: str,
                            error: str | None = None) -> None:
    """记录一次重 OCR 页级结果；失败记录不改 pages 的旧文本。"""
    if status not in ("done", "failed", "cancelled"):
        raise ValueError(f"未知 OCR 尝试状态: {status}")
    conn.execute(
        """INSERT INTO page_ocr_attempts(page_id, job_id, engine, status, error)
           VALUES (?, ?, ?, ?, ?)""",
        (page_id, job_id, engine, status, error),
    )


def missing_vector_pages(conn: sqlite3.Connection, model: str,
                         doc_ids: list[int] | None = None,file_ids: list[int] | None = None) -> list[sqlite3.Row]:
    """待嵌入页清单：done 且该 model 无向量行（换 model 自动全量缺失）。"""
    sql = f"""SELECT p.id, p.document_id, p.page_no, p.source_file_id,p.ocr_text_norm
             FROM {adopted(conn,'pages')} p
             LEFT JOIN page_vectors v ON v.page_id = p.id AND v.model = ?
             WHERE p.ocr_status = 'done' AND v.page_id IS NULL
               AND p.ocr_text_norm IS NOT NULL AND p.ocr_text_norm != ''"""
    params: list = [model]
    if doc_ids:
        sql += " AND p.document_id IN (SELECT value FROM json_each(?))"
        params.append(json.dumps(list(doc_ids)))
    if file_ids is not None:
        if not file_ids:return []
        sql += " AND p.source_file_id IN (SELECT value FROM json_each(?))";params.append(json.dumps(list(file_ids)))
    return conn.execute(sql, params).fetchall()


def clear_page_vectors(conn: sqlite3.Connection, model: str) -> int:
    """清除该 model 全部向量（sk embed --rebuild 用），返回删除行数。"""
    cur = conn.execute("DELETE FROM page_vectors WHERE model=?", (model,))
    return cur.rowcount
