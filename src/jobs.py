"""批量作业框架：jobs/job_items 落库、去重预检、进度查询。

执行模式（v0.2 确认）：**前台 + 进度持久化**——
`sk ingest` 前台运行，进度逐项写入 jobs / job_items 表；
Ctrl+C 中断即标记 cancelled（已完成页已逐页落库），重跑自动断点续传；
`sk job list / status / cancel` 查询历史与进度。
无后台进程管理复杂度。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path

from .db import LIB_DB_NAME, connect
from .ingest import scan_plan
from .library_lock import library_lock
from . import repo

JOB_KINDS = ("ingest", "reocr")
JOB_STATUSES = ("pending", "running", "done", "partial", "cancelled", "failed")
ITEM_STATUSES = ("pending", "running", "done", "skipped", "failed")


# ---------- 作业生命周期 ----------

@contextmanager
def job_write(library):
    with library_lock(library, timeout=60), closing(connect(Path(library) / LIB_DB_NAME)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        yield conn


def update_job_params(library, job_id, mutate):
    """Read and merge with the latest control intent and progress in one write transaction."""
    with job_write(library) as conn:
        row = conn.execute("SELECT params FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise ValueError(f"作业 {job_id} 不存在")
        params = json.loads(row[0] or "{}")
        mutate(params)
        conn.execute("UPDATE jobs SET params=? WHERE id=?", (json.dumps(params, ensure_ascii=False), job_id))


def create_job(library: str | Path, kind: str, engine: str = "",
               params: dict | None = None) -> int:
    with job_write(library) as conn:
        return conn.execute(
            "INSERT INTO jobs(kind, status, engine, params) VALUES (?, 'running', ?, ?)",
            (kind, engine, json.dumps(params, ensure_ascii=False) if params else None),
        ).lastrowid


def _finish_items(conn, job_id, status, note):
    """Store outcomes for operations that don't pass through ingest registration.

    Use only this attempt's frozen file list, persisted progress and logs. A
    document's current OCR status is not proof of a previous job's result.
    """
    job = conn.execute("SELECT kind,params FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not job or job["kind"] not in {"ingest","attach","ocr","reocr","embed","resume","edition-ocr","edition-embed"}:
        return
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='job_history'").fetchone():
        return
    try:
        params = json.loads(job["params"] or "{}")
    except (TypeError, ValueError):
        params = {}
    if not isinstance(params, dict):
        params = {}
    progress = {r["file_id"]:r for r in (params.get("file_progress") or [])
                if isinstance(r,dict) and type(r.get("file_id")) is int}
    edition = params.get("edition") or {}
    if edition.get("file_id"):
        progress.setdefault(edition["file_id"], {})
    # Recovery may supply hashes instead of file progress. Do not expand a
    # plain import's duplicate entries into supplemental work.
    hashes = params.get("body_hashes") or params.get("source_hashes") or []
    if job["kind"] == "ingest" and not (params.get("scope") == "resume" or params.get("resume_of")):
        hashes = []
    events = {row["file_id"]:row for row in conn.execute("""
        SELECT file_id,document_id,count(*) AS attempts,
               max(CASE WHEN action IN ('failed','reocr_failed','embed_failed') THEN detail END) AS error,
               max(CASE WHEN action='embed_skipped' THEN detail END) AS skipped,
               max(CASE WHEN action='embed' THEN detail END) AS embedding
        FROM ingest_log WHERE job_id=? AND (file_id IS NOT NULL OR document_id IS NOT NULL)
        GROUP BY file_id
    """,(job_id,))}
    ids = {key for key in (*progress,*events) if key is not None}
    files = conn.execute("""
        SELECT id,document_id,content_hash,file_path FROM files
        WHERE id IN (SELECT value FROM json_each(?))
           OR content_hash IN (SELECT value FROM json_each(?)) ORDER BY id
    """, (json.dumps(sorted(ids)),json.dumps(hashes))).fetchall()
    existing = {row["file_id"]:row for row in conn.execute(
        "SELECT id,file_id FROM job_items WHERE job_id=?", (job_id,))}
    targets = [dict(row) for row in files]
    if job["kind"]=="edition-embed" and edition.get("doc_id"):
        targets.append(dict(id=None,document_id=edition["doc_id"],content_hash=None,
                            file_path="正文版本 " + str(edition.get("version_uuid",""))))
    if not targets and not existing and (params.get("doc_id") or edition.get("doc_id")):
        doc = params.get("doc_id") or edition.get("doc_id")
        targets.append(dict(id=None,document_id=doc,content_hash=None,file_path=f"文献 #{doc}"))
    if status in {"failed","partial"} and note and not any(row["error"] for row in events.values()):
        repo.log(conn,"embed_failed" if job["kind"].endswith("embed") else "failed",
                 job_id=job_id,detail=note[:500])
    for file in targets:
        fid = file["id"]
        if fid in existing and job["kind"] == "ingest":
            continue  # The registration item is already authoritative.
        record = progress.get(fid, {})
        event = events.get(fid, {})
        error = event["error"] if event else None
        reason = (event["embedding"] or event["skipped"]) if event else None
        state = record.get("state")
        if error or state in {"partial","failed"} or record.get("failed"):
            outcome = "failed"
            error = error or record.get("ocr_error") or record.get("message") or note or "部分内容未完成"
        elif state in {"skipped","cancelled"} or (event and event["skipped"]):
            outcome = "skipped"
            reason = record.get("message") or reason or "已跳过"
        elif status=="failed" and state!="done":
            outcome, error = "failed", note or "任务失败"
        elif state=="done" or event:
            outcome = "done"
        elif status=="partial" and len(targets)==1:
            outcome, error = "failed", note or "部分内容未完成"
        else:
            outcome, reason = "skipped", "已取消" if status=="cancelled" else "无待处理内容"
        if not reason and not error and record.get("total"):
            unit = "块" if record.get("unit")=="chunk" else "页"
            reason = f"{record.get('completed',0)} / {record['total']} {unit}"
        if fid in existing:
            conn.execute("""UPDATE job_items SET status=?,reason=?,error=?,updated_at=datetime('now','localtime')
                            WHERE id=?""",(outcome,reason,error,existing[fid]["id"]))
        else:
            record_item(conn,job_id,record.get("name") or file["file_path"],file["content_hash"],outcome,
                        reason,file["document_id"],fid,error,commit=False)


def finish_job(library: str | Path, job_id: int, status: str, note: str | None = None,
               *, connection: sqlite3.Connection | None = None) -> None:
    """Finish one job, optionally inside the caller's existing job_write transaction."""
    if status not in JOB_STATUSES:
        raise ValueError(f"未知作业状态: {status}")
    with job_write(library) if connection is None else nullcontext(connection) as conn:
        _finish_items(conn, job_id, status, note)
        conn.execute(
            """UPDATE jobs
               SET status=?, note=COALESCE(?, note),
                   finished_at=datetime('now','localtime'),
                   total_items=(SELECT COUNT(*) FROM job_items WHERE job_id=?),
                   done_items=(SELECT COUNT(*) FROM job_items WHERE job_id=? AND status='done'),
                   failed_items=(SELECT COUNT(*) FROM job_items WHERE job_id=? AND status='failed'),
                   skipped_items=(SELECT COUNT(*) FROM job_items WHERE job_id=? AND status='skipped')
               WHERE id=?""",
            (status, note, job_id, job_id, job_id, job_id, job_id),
        )


def cancel_job(library: str | Path, job_id: int) -> dict:
    """把作业标记为 cancelled（前台作业的实际中断靠 Ctrl+C，此处供补记/纠错）。"""
    with job_write(library) as conn:
        row = conn.execute("SELECT id, status FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            return {"cancelled": False, "reason": f"作业 {job_id} 不存在"}
        if row["status"] in ("done", "partial", "cancelled", "failed"):
            return {"cancelled": False, "reason": f"作业 {job_id} 已处于终态 {row['status']}"}
        conn.execute(
            "UPDATE jobs SET status='cancelled', finished_at=datetime('now','localtime') WHERE id=?",
            (job_id,),
        )
        return {"cancelled": True, "job_id": job_id}


def list_jobs(library: str | Path, limit: int = 20, *, archived: bool = False) -> list[sqlite3.Row]:
    conn = connect(Path(library) / LIB_DB_NAME)
    try:
        enabled = any(row[1] == "archived_at" for row in conn.execute("PRAGMA table_info(jobs)"))
        if archived and not enabled:
            raise ValueError("请先显式备份升级资料库，再查询任务归档。")
        where = " AND archived_at IS NOT NULL" if archived else " AND archived_at IS NULL" if enabled else ""
        return conn.execute("SELECT * FROM jobs WHERE kind!='gui-submission'" + where +
                            " ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    finally:
        conn.close()


# Keep interrupted rows in history. Only a *never started* queued attempt
# with no items or outbound work can be ignored after its successful retry.
# Locate the last descendant by the narrow lineage index before opening the
# old JSON snapshot. Running, unrelated and partially resolved jobs still count.
_SUPERSEDED = """
    a.status='pending' AND a.started_at IS NULL AND a.kind IN ('ingest','reocr','embed')
    AND EXISTS (
        SELECT 1 FROM job_history original
        JOIN job_history child ON child.job_id=(
            SELECT newer.job_id FROM job_history newer
            WHERE newer.lineage_id=original.lineage_id AND newer.job_id>original.job_id
            ORDER BY newer.job_id DESC LIMIT 1)
        WHERE original.job_id=a.id AND child.kind=original.kind AND child.status='done'
          AND child.submission_id IS original.submission_id
    )
    AND coalesce(json_extract(CASE WHEN json_valid(a.params) THEN a.params END,
                              '$.task_progress.interrupted'),0)=1
    AND NOT EXISTS (SELECT 1 FROM job_items i WHERE i.job_id=a.id)
    AND NOT EXISTS (SELECT 1 FROM parse_requests r WHERE r.job_id=a.id)
"""


def unfinished_count(conn):
    """Read-only, including on pre-history libraries inspected by doctor."""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    query = "SELECT count(*) FROM jobs a WHERE a.status IN ('pending','running')"
    if {'job_history', 'job_items', 'parse_requests'} <= tables:
        query += f" AND NOT ({_SUPERSEDED})"
    return conn.execute(query).fetchone()[0]


ARCHIVABLE_JOB = f"""
    j.archived_at IS NULL AND j.status='done' AND j.finished_at IS NOT NULL AND j.failed_items=0
    AND NOT EXISTS (SELECT 1 FROM parse_requests r WHERE r.job_id=j.id AND r.state!='done')
    AND NOT EXISTS (SELECT 1 FROM pending_jobs live WHERE live.lineage_id=h.lineage_id)
    AND NOT EXISTS (SELECT 1 FROM job_history running JOIN jobs a ON a.id=running.job_id
                    WHERE running.lineage_id=h.lineage_id AND running.status IN ('pending','running')
                      AND NOT ({_SUPERSEDED}))
"""


def archive_jobs(library: str | Path, job_id: int, *, restore=False, through=False, confirm=None) -> dict:
    """Reversible in-library archive. Keep source, retry and receipt relationships intact."""
    if type(job_id) is not int or not 0 < job_id < 2**63:
        raise ValueError("请指定有效的作业编号。")
    root = Path(library).resolve()
    if not (root / LIB_DB_NAME).is_file():
        raise ValueError("请选择已有资料库。")
    with job_write(root) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='job_history'").fetchone():
            raise ValueError("请先显式备份升级资料库，再进行任务归档。")
        owner = conn.execute("SELECT library_uuid FROM library_identity WHERE singleton=1").fetchone()[0]
        target = "j.id<=?" if through else "j.id=?"
        where = "j.archived_at IS NOT NULL" if restore else ARCHIVABLE_JOB
        # BEGIN IMMEDIATE in job_write serializes comparison and update with job transitions.
        rows = conn.execute(f"""
            SELECT j.id,j.finished_at,j.archived_at FROM jobs j JOIN job_history h ON h.job_id=j.id
            WHERE {target} AND {where} ORDER BY j.id
        """, (job_id,)).fetchall()
        ids = [r[0] for r in rows]
        if not through and not ids:
            raise ValueError("该作业不在归档中。" if restore else "只能归档已完成且无待恢复请求的作业。")
        token = hashlib.sha256(json.dumps([str(root),owner,job_id,through,restore,[list(r) for r in rows]]).encode()).hexdigest()
        result = {"action":"restore" if restore else "archive", "job_ids":ids, "count":len(ids), "token":token, "changed":0}
        if confirm is None:
            return result
        if confirm != token:
            raise ValueError("任务清单已改变，请重新预览并核对。")
        assignment = "NULL" if restore else "datetime('now','localtime')"
        result["changed"] = conn.execute(
            f"UPDATE jobs SET archived_at={assignment} WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(ids),)).rowcount
        return result


def job_detail(library: str | Path, job_id: int) -> dict | None:
    """作业详情 + 明细（done/skipped/failed 分类列表，供 sk job status 渲染）。"""
    conn = connect(Path(library) / LIB_DB_NAME)
    try:
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if job is None:
            return None
        items = conn.execute(
            "SELECT * FROM job_items WHERE job_id=? ORDER BY id", (job_id,)
        ).fetchall()
        return {"job": job, "items": items}
    finally:
        conn.close()


# ---------- job_items 落库（ingest 过程中调用） ----------

def record_item(conn: sqlite3.Connection, job_id: int, path: str, content_hash: str | None,
                status: str, reason: str | None = None, document_id: int | None = None,
                file_id: int | None = None, error: str | None = None, *, commit: bool = True) -> int:
    """写入/更新一条作业明细（ingest 主流程内直接复用已开的连接）。"""
    with conn if commit else nullcontext():
        cur = conn.execute(
            """INSERT INTO job_items(job_id, item_path, content_hash, status, reason,
                                     document_id, file_id, error)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (job_id, path, content_hash, status, reason, document_id, file_id, error),
        )
    return cur.lastrowid


def sync_job_counts(conn: sqlite3.Connection, job_id: int) -> None:
    """把 job_items 聚合计数回写 jobs 行（另一终端 sk job status 可见实时进度）。"""
    with conn:
        conn.execute(
            """UPDATE jobs SET
                 total_items=(SELECT COUNT(*) FROM job_items WHERE job_id=?),
                 done_items=(SELECT COUNT(*) FROM job_items WHERE job_id=? AND status='done'),
                 failed_items=(SELECT COUNT(*) FROM job_items WHERE job_id=? AND status='failed'),
                 skipped_items=(SELECT COUNT(*) FROM job_items WHERE job_id=? AND status='skipped')
               WHERE id=?""",
            (job_id, job_id, job_id, job_id, job_id),
        )


# ---------- 去重预检 ----------

@dataclass
class PreflightReport:
    new_files: list[tuple[str, str, str]] = field(default_factory=list)     # (unit, path, hash)
    dup_files: list[tuple[str, str, str]] = field(default_factory=list)     # (unit, path, hash)
    unsupported: list[tuple[str, str]] = field(default_factory=list)        # (unit, path)
    pending_pages: int = 0        # 库内尚未 OCR 完成的页（续传部分）
    est_pages: int = 0            # 新增文件预估页数（PDF 实页数+图片/文本各 1）
    new_bytes: int = 0            # 新增文件总体积（字节，硬件提醒用）

    def summary(self) -> dict:
        return {
            "new": len(self.new_files),
            "duplicate": len(self.dup_files),
            "unsupported": len(self.unsupported),
            "pending_pages_in_library": self.pending_pages,
            "est_pages": self.est_pages,
            "new_bytes": self.new_bytes,
        }


def preflight(library: str | Path, on_file=None) -> PreflightReport:
    """批量导入前扫描 consume：新增 / 重复 / 不支持 清单 + 页数/体积预估 + 库内待续传页。

    只读不动文件；与 ingest 共用 scan_plan，口径一致（on_file 逐文件回调供 CLI 反馈）。
    """
    from .ingest import scan_plan
    library = Path(library)
    report = PreflightReport()
    conn = connect(library / LIB_DB_NAME)
    try:
        plan = scan_plan(conn, library, on_file=on_file)
        for unit, entries in plan:
            for e in entries:
                if e.status == "unsupported":
                    report.unsupported.append((unit.title, str(e.src)))
                elif e.status == "dup":
                    report.dup_files.append((unit.title, str(e.src), e.digest))
                else:
                    report.new_files.append((unit.title, str(e.src), e.digest))
                    report.est_pages += e.pages
                    report.new_bytes += e.size
        report.pending_pages = conn.execute(
            "SELECT COUNT(*) c FROM pages WHERE ocr_status != 'done'"
        ).fetchone()["c"]
    finally:
        conn.close()
    return report
