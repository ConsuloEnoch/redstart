"""Offline, resumable archive registration and version-safe transcript backfill."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import uuid

from . import catalogue_fields, editions, item_time, jobs, originals, reader, repo
from .archive_sources import NUMBERS, Sources
from .db import LIB_DB_NAME, connect
from .library_inspection import latest_schema, library_file, readonly_database, validate_schema
from .library_lock import library_lock
from .maintenance_gate import access, disjoint
from .service_errors import ServiceError


@dataclass(frozen=True)
class Target:
    doc_id: int
    uuid: str
    title: str
    archive: str
    fonds: str
    adopted: str | None
    doc_type: str
    reader_revision: int


class ArchiveConflict(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class StalePlan(ValueError):
    pass


@dataclass(frozen=True)
class Step:
    path: Path
    digest: str
    code: str
    target: Target | None
    action: str
    signature: str


def _signature(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _check_schema(conn):
    if validate_schema(conn) != latest_schema():
        raise ValueError("请先备份并升级资料库。")


def _targets(conn):
    by_code = defaultdict(list)
    for row in conn.execute("""
        SELECT d.identifier,d.id,d.uuid,d.title,coalesce(d.source_archive,''),
               coalesce(d.source_collection,''),v.version_uuid,d.doc_type,d.reader_revision
        FROM documents d LEFT JOIN document_versions v ON v.document_id=d.id AND v.is_adopted=1
        WHERE d.identifier IS NOT NULL AND d.identifier<>''"""):
        by_code[row[0]].append(Target(*row[1:]))
    return by_code


def _action(conn, root, targets, linked_sources, digest, record, sources, new_edition):
    code = record.meta["identifier"]
    matches = targets.get(code, [])
    if len(matches) > 1:
        raise ArchiveConflict("ambiguous_identifier", "库内档号不唯一，请先消除歧义。")
    target = matches[0] if matches else None
    if target and target.doc_type != "档案":
        raise ArchiveConflict("wrong_type", "同档号条目未标为档案，请先核对类型。")
    if target and sources.archive and target.archive != sources.archive:
        raise ArchiveConflict("archive_mismatch", "档案馆与已有档号不一致。")
    old = repo.find_file_by_hash(conn, digest)
    if old:
        if not target or old["document_id"] != target.doc_id:
            raise ArchiveConflict("digest_owned", "原件已登记在其他档号下。")
        try:
            originals.verify_file(library_file(root, old["file_path"]), digest)
        except (OSError, ValueError) as exc:
            raise ArchiveConflict("invalid_original", "库内原件缺失或摘要不符。") from exc
        if record.pages and (target.doc_id, old["id"]) not in linked_sources:
            raise ArchiveConflict("unlinked_original", "原件已登记但未关联正文版本，请核实。")
        return target, "skip"
    if not target:
        if sources.text_only:
            raise ArchiveConflict("unknown_identifier", "没有唯一对应的已有档号，补录不能新建题录。")
        return None, "create"
    if not sources.text_only and (target.title != record.meta["title"] or
                                  target.fonds != record.meta["source_collection"]):
        raise ArchiveConflict("metadata_mismatch", "同档号的题名或全宗不一致。")
    if not record.pages:
        raise ArchiveConflict("metadata_changed", "同档号题录已有变动，请用目录表比对，不能自动替换。")
    if target.adopted:
        if not new_edition:
            raise ArchiveConflict("has_text", "已有正文。如需另存未采用版，请用 --new-edition。")
        return target, "candidate"
    return target, "fill"


def _validate(record, known):
    if len(record.meta.get("title", "")) > 500 or any(len(v) > 2000 for v in record.meta.values()):
        raise ValueError("题名或标准著录值过长。")
    for name in record.custom:
        kind = "number" if name in NUMBERS else "text"
        if name in known and (not known[name]["active"] or known[name]["kind"] != kind):
            raise ValueError(f"字段「{name}」已停用或类型不符。")
        known.setdefault(name, {"kind": kind, "active": True})
    if len(known) > 64:
        raise ValueError("自定义字段将超过每库 64 个的上限。")
    catalogue_fields.prepare_values(record.custom, known)


def _record_signature(record):
    # The file digest already covers transcript text. Include all derived values
    # that depend on the workbook and the separate source-page evidence.
    return _signature([record.meta, record.custom, record.date, [(p.label, p.inferred) for p in record.pages]])


def _plan(conn, root, sources, new_edition, progress, on_row, check_cancel, with_backup):
    targets = _targets(conn)
    # There is no (document_id, source_file_id) index for non-adopted editions.
    linked_sources = {tuple(r) for r in conn.execute(
        "SELECT document_id,source_file_id FROM document_versions WHERE source_file_id IS NOT NULL")}
    defs = {f["name"]: f for f in catalogue_fields.definitions(conn)}
    seen, digests = set(), set()
    steps, errors = [], []
    actions, issues = Counter(), Counter()
    stats = dict(files=len(sources.files), blank_rows=sources.blank_rows, text_items=0, pages=0, labelled_pages=0,
                 inferred_labels=0, different_pages=0,
                 item_times=0, nonspace_chars=0, review_items=0, error_count=0)
    signature = hashlib.sha256(reader.library_uuid(conn).encode())
    signature.update(_signature([defs, sources.text_only, sources.archive, new_edition, with_backup]).encode())

    def error(name, code, message, identifier, digest=None):
        row = {"file": name, "code": code, "message": message, "identifier": identifier}
        signature.update(_signature([row, digest]).encode())
        stats["error_count"] += 1
        if len(errors) < 50:
            errors.append(row)
        if on_row:
            on_row(dict(row, action="blocked"))

    for index, path in enumerate(sources.files, 1):
        if check_cancel:
            check_cancel()
        digest = None
        code = path.stem if sources.text_only or sources.inline else path.stem.split("_", 1)[0]
        try:
            raw, digest = sources.read(path)
            record = sources.parse(path, raw)
            code = record.meta["identifier"]
            if code in seen:
                raise ArchiveConflict("duplicate_identifier", "同一批次中档号重复。")
            seen.add(code)
            if digest in digests:
                raise ArchiveConflict("duplicate_digest", "不同档号提供了相同原件，请核实。")
            digests.add(digest)
            target, action = _action(conn, root, targets, linked_sources, digest, record, sources, new_edition)
            if sources.extracted and sources.text_only:
                _, title, uid, _ = sources.extracted[path]
                if (title and title != target.title) or (uid and uid != target.uuid):
                    raise ArchiveConflict("identity_mismatch", "补录记录的题名或文献 UUID 与目标档号不一致。")
                signature.update(_signature([title, uid, sources.origin(path)]).encode())
            if action == "create":
                _validate(record, defs)
            step = Step(path, digest, code, target, action, _record_signature(record))
            signature.update(_signature([path.name, digest, action, step.signature,
                                         vars(target) if target else None]).encode())
            actions[action] += 1
            if action != "skip":
                steps.append(step)
            stats["text_items"] += bool(record.pages)
            stats["pages"] += len(record.pages)
            stats["labelled_pages"] += sum(bool(p.label) for p in record.pages)
            stats["inferred_labels"] += sum(bool(p.label) and p.inferred for p in record.pages)
            stats["different_pages"] += sum(p.difference for p in record.pages)
            stats["nonspace_chars"] += sum(len("".join(p.text.split())) for p in record.pages)
            stats["item_times"] += bool(record.date)
            stats["review_items"] += bool(record.issues)
            issues.update(record.issues)
            if on_row:
                on_row({"file": sources.origin(path), "identifier": code, "action": action,
                        "doc_id": target.doc_id if target else None, "uuid": target.uuid if target else None,
                        "title": target.title if target else record.meta["title"],
                        "adopted_version_uuid": target.adopted if target else None,
                        "pages": len(record.pages), "issues": record.issues})
        except (ValueError, OSError) as exc:
            if isinstance(exc, OSError):
                error(sources.origin(path), "source_unavailable", "无法读取来源文件。", code, digest)
            else:
                error(sources.origin(path), getattr(exc, "code", "invalid_record"), str(exc), code, digest)
        if progress and (index % 250 == 0 or index == len(sources.files)):
            progress("预检", index, len(sources.files))
    if sources.table is not None:
        for code in sorted(sources.table.keys() - seen):
            error(code, "missing_source", "总目中的档号缺少有效逐件稿。", code)
    signature.update(_signature({p.name: value for p, value in sources.evidence.items()}).encode())
    # Re-registering identical source bytes after deleting a document is a new operation.
    while conn.execute("SELECT 1 FROM job_history WHERE submission_id=? LIMIT 1",
                       (signature.hexdigest()[:32],)).fetchone():
        signature.update(b"next")
    return steps, dict(**stats, actions=dict(actions), issues=dict(issues),
                       errors=errors, plan_hash=signature.hexdigest(), committed=0,
                       submission_id=signature.hexdigest()[:32] if steps and not stats["error_count"] else None)


def _write(conn, root, sources, step, fields, created, job_id):
    raw, digest = sources.read(step.path)
    if digest != step.digest:
        raise ValueError("逐件文件在预检后发生变化。")
    record = sources.parse(step.path, raw)
    if _record_signature(record) != step.signature:
        raise ValueError("来源页或题录在预检后发生变化。")
    if step.action == "create":
        for name in record.custom:
            if name not in fields:
                fields[name] = catalogue_fields.save_definition(conn, {
                    "name": name, "kind": "number" if name in NUMBERS else "text",
                })
        values = {fields[k]: v for k, v in record.custom.items()}
        entry = catalogue_fields.create_entry(conn, uuid.uuid4().hex, record.meta, values)
        did, uid = entry["id"], entry["uuid"]
        if record.date:
            item_time.set_item_time(conn, did, record.date)
    else:
        did = step.target.doc_id
        uid = step.target.uuid
    ext = step.path.suffix.lower()
    relative = f"storage/originals/{digest[:2]}/{digest}{ext}"
    if originals.store_copy(root, relative, digest, raw):
        created.append(root / relative)
    role = "ocr_md" if record.pages else "attachment"
    fid = repo.add_file(conn, did, role, relative, ext, digest)
    version_uuid = None
    if record.pages:
        name = "档案补录" if sources.text_only else "档案摘抄"
        if step.action == "candidate":
            name += " " + digest[:8]
        vid = editions._new_version(conn, did, "imported_text", name, fid=fid, engine="text-import")
        version_uuid = conn.execute("SELECT version_uuid FROM document_versions WHERE id=?", (vid,)).fetchone()[0]
        for number, value in enumerate(record.pages, 1):
            page = editions._new_page(conn, did, vid, number, value.text, fid, number, "text-import")
            if value.label:
                conn.execute("""INSERT INTO page_labels(document_id,version_id,scope_key,page_id,
                    scan_page_no,book_page_label,source,confidence) VALUES(?,?,?,?,?,?,?,?)""",
                    (did, vid, vid if step.action == "candidate" else 0, page["id"], number, value.label,
                     "archive-match" if value.inferred else "textmarker",
                     "pending" if value.inferred else "confirmed"))
        editions.refresh_document(conn, did)
    receipt = dict(identifier=step.code, uuid=uid, action=step.action,
                   pages=len(record.pages), version_uuid=version_uuid)
    jobs.record_item(conn, job_id, sources.origin(step.path), digest, "done", step.action, did, fid, commit=False)
    repo.log(conn, "archive-import", document_id=did, file_id=fid, job_id=job_id,
             detail=json.dumps(receipt, ensure_ascii=False))
    conn.execute("""UPDATE documents SET delete_revision=delete_revision+1,
                    updated_at=datetime('now','localtime') WHERE id=?""", (did,))


def archive_receipt(library, *, submission_id, after=0, limit=50):
    """Replay committed identities only. Historical IDs need not still refer to live rows."""
    if not isinstance(submission_id, str) or not re.fullmatch("[0-9a-f]{32}", submission_id):
        raise ValueError("请指定有效档案提交编号。")
    if type(after) is not int or not 0 <= after < 2**63 or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("档案回执游标或页长无效。")
    with readonly_database(Path(library)) as conn:
        _check_schema(conn)
        job = conn.execute("""SELECT j.id,j.status,j.total_items,j.done_items,j.skipped_items
            FROM job_history h JOIN jobs j ON j.id=h.job_id
            WHERE h.submission_id=? AND j.kind='archive-import'""", (submission_id,)).fetchone()
        if not job:
            return {"submission_id": submission_id, "status": "not_found", "rows": [], "more": False,
                    "next_after": None}
        rows = []
        for row in conn.execute("""SELECT id,document_id,detail FROM ingest_log WHERE job_id=?
                AND action='archive-import' AND id>? ORDER BY id LIMIT ?""", (job["id"], after, limit + 1)):
            info = json.loads(row["detail"])
            rows.append({"cursor": row["id"], "doc_id": row["document_id"],
                         **{k: info[k] for k in ("identifier", "uuid", "action", "pages", "version_uuid")}})
    return {"submission_id": submission_id, "job_id": job["id"], "status": job["status"],
            "total": job["total_items"], "committed": job["done_items"], "skipped": job["skipped_items"],
            "rows": rows[:limit], "more": len(rows) > limit,
            "next_after": rows[limit - 1]["cursor"] if len(rows) > limit else None}


def import_archives(library, source, *, archive="", text_only=False, new_edition=False,
                    dry_run=False, batch_docs=50, expect_plan=None, progress=None, on_row=None,
                    check_cancel=None, before_commit=None, with_backup=False):
    root = Path(library).resolve()
    if not (root / LIB_DB_NAME).is_file():
        raise ValueError("请选择已初始化的资料库。")
    if not source or type(batch_docs) is not int or not 1 <= batch_docs <= 1000:
        raise ValueError("请指定 --source 目录，每批篇数应在 1–1000 之间。")
    if not isinstance(source, list):
        disjoint(root, Path(source))
    reader._string(archive, "档案馆", 2000)
    sources = Sources(source, text_only=text_only, archive=archive.strip())
    with readonly_database(root) as conn:
        _check_schema(conn)
        identity = reader.library_uuid(conn)
        definitions = catalogue_fields.definitions(conn)
        steps, report = _plan(conn, root, sources, new_edition, progress, on_row, check_cancel, with_backup)
    report["dry_run"] = dry_run
    if expect_plan is not None and expect_plan != report["plan_hash"]:
        raise StalePlan("预检后来源或库内目标已变化，请重新预检。")
    if report["error_count"] or dry_run or not steps:
        report["status"] = "blocked" if report["error_count"] else "ready" if dry_run else "done"
        return report
    with access(root, exclusive=True), library_lock(root, timeout=60):
        with readonly_database(root) as check:
            _check_schema(check)
            targets = _targets(check)
            if (reader.library_uuid(check) != identity or definitions != catalogue_fields.definitions(check)
                    or check.execute("SELECT 1 FROM job_history WHERE submission_id=?", (report["submission_id"],)).fetchone()
                    or any(targets.get(s.code, []) != ([s.target] if s.target else [])
                           or repo.find_file_by_hash(check, s.digest) for s in steps)):
                raise StalePlan("来源、字段或库内目标已变化，请重新预检。")
        sources.verify_evidence()
        if before_commit:
            before_commit()
        if with_backup:
            from .backup import backup
            snap = backup(root, note="档案批量写入前", cancel=check_cancel, _locked=True)
            if not snap["verified"]:
                raise ValueError("快照校验失败，未写入。")
            report["backup"] = {"verified": True, "snapshot": Path(snap["snapshot"]).name}
            if before_commit:
                before_commit()
        with closing(connect(root / LIB_DB_NAME)) as conn:
            fields = {f["name"]: f["id"] for f in catalogue_fields.definitions(conn)}
            job_id = None
            for start in range(0, len(steps), batch_docs):
                batch = steps[start:start + batch_docs]
                created = []
                step = batch[0]
                try:
                    if check_cancel:
                        check_cancel()
                    with conn:
                        conn.execute("BEGIN IMMEDIATE")
                        if not job_id:
                            job_id = conn.execute("""INSERT INTO jobs(kind,status,engine,params,total_items,
                                skipped_items,started_at) VALUES('archive-import','partial',?,?,?,?,
                                datetime('now','localtime'))""",
                                ("archive-text" if text_only else "archives",
                                 json.dumps({"submission_id": report["submission_id"]}),
                                 report["files"], report["actions"].get("skip", 0))).lastrowid
                        for step in batch:
                            _write(conn, root, sources, step, fields, created, job_id)
                        # Publish progress with each batch. A killed process leaves an
                        # accurate partial receipt rather than an indefinitely running job.
                        completed = start + len(batch)
                        conn.execute("""UPDATE jobs SET done_items=?,status=?,finished_at=datetime('now','localtime')
                            WHERE id=?""", (completed, "done" if completed == len(steps) else "partial", job_id))
                except BaseException as exc:
                    # An interrupt can arrive just after SQLite has committed.
                    # Only reclaim a copy still unregistered and unchanged.
                    for path in created:
                        if repo.find_file_by_hash(conn, path.stem) is None:
                            copy = library_file(root, path.relative_to(root).as_posix())
                            if copy.exists():
                                originals.verify_file(copy, path.stem)
                                copy.unlink()
                    if isinstance(exc, ServiceError) and report["committed"]:
                        report["status"] = "cancelled" if exc.code == "cancelled" else "partial"
                        report["stop_code"] = exc.code
                        return report
                    if not isinstance(exc, (OSError, ValueError, sqlite3.Error)):
                        raise
                    report["error_count"] = 1
                    report["errors"] = [{"file": sources.origin(step.path), "identifier": step.code,
                                         "code": "write_failed", "message": str(exc)}]
                    report["status"] = "partial" if report["committed"] else "blocked"
                    return report
                report["job_id"] = job_id
                report["committed"] += len(batch)
                if progress:
                    progress("已提交", report["committed"], len(steps))
    report["status"] = "done"
    return report
