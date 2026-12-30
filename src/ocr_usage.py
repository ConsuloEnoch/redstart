"""Local OCR estimates and per-attempt history, never provider invoices."""
from __future__ import annotations

import json


def estimate_group(group, state, text_pages):
    from .ingest import IMAGE_EXTS, PDF_EXTS
    from .model_access.parser_jobs import pdf_upload_plan, source_pages
    parser = (state.get("profile") or {}).get("services", {}).get("parser")
    if state["status"] != "ready" or not parser or state["route"] != "ocr":
        return None
    config = state["profile"]["config"]["parser"]
    metrics = {"selected": 0, "local": 0, "planned": 0, "fragments": 0}
    effective = state["profile"].get("effective", {}).get("parser", {})
    per_request = 1
    if parser.get("protocol") in ("paddleocr-api", "mineru-api"):
        per_request = min((effective.get("request_chunking") or {}).get("pages_per_chunk") or 20,
                          (parser.get("capabilities") or {}).get("max_pages_per_request") or 200)
    for item in group["files"]:
        if item.digest not in group["body_hashes"] or item.path.suffix.lower() not in IMAGE_EXTS | PDF_EXTS:
            continue
        selected = source_pages(item.pages, config.get("page_range"))
        limit = per_request
        if item.path.suffix.lower() in PDF_EXTS:
            limit, _ = pdf_upload_plan(parser.get('protocol'), limit, item.size, item.pages)
        metrics["selected"] += len(selected)
        local = text_pages.get(item.digest, set()) if config.get("ocr_mode") != "force" else set()
        length = 0
        previous = None
        for number in selected:
            if number in local:
                metrics["local"] += 1
                continue
            if not length or length >= limit or number != previous + 1:
                metrics["fragments"] += 1
                length = 0
            length += 1
            metrics["planned"] += 1
            previous = number
    return metrics


def record(cursor, job_id, event, service, *, pages, fragments=1, request_id=None, elapsed_ms=None,
           file_bytes=None):
    if job_id is None:
        return
    # Deliberately no source paths, credentials, remote URLs, or recognized text.
    payload = {"event": event, "pages": pages, "fragments": fragments, "request": request_id}
    if type(file_bytes) is int and file_bytes >= 0:
        payload["file_bytes"] = file_bytes
    detail = json.dumps(payload, separators=(",", ":"))
    cursor.execute("""INSERT INTO ingest_log(action,engine,job_id,detail,elapsed_ms)
        VALUES ('ocr-usage',?,?,?,?)""", (service, job_id, detail, elapsed_ms))


def record_quality(conn, job_id, doc_id, page_no, result):
    """An observation belongs to a committed page, never to a failed write."""
    info = getattr(result, "metadata", None)
    if not job_id or not isinstance(info, dict) or info.get("provider") != "paddleocr":
        return
    review = bool(info.get("review_reasons"))
    notes = info.get("appended_note_blocks")
    count = len(notes) if isinstance(notes, list) else 0
    if not review and not count:
        return
    detail = json.dumps({"event": "quality", "pages": 1, "review": review, "notes": count})
    conn.execute("""INSERT INTO ingest_log(action,job_id,document_id,page_no,detail)
                    VALUES ('ocr-usage',?,?,?,?)""", (job_id, doc_id, page_no, detail))


def seconds_per_page(conn, service):
    samples = conn.execute("""
        SELECT elapsed_ms,json_extract(detail,'$.pages')
        FROM (SELECT id,elapsed_ms,detail,action,engine FROM ingest_log ORDER BY id DESC LIMIT 5000)
        WHERE action='ocr-usage' AND engine=? AND elapsed_ms>0 AND json_extract(detail,'$.event')='done'
        ORDER BY id DESC LIMIT 50""", (service,)).fetchall()
    count = sum(item[1] for item in samples)
    if len(samples) >= 3 and count:
        return sum(item[0] for item in samples) / count / 1000
    return None


def review_usage(conn, evaluated, text_pages):
    totals = dict(selected=0, local=0, planned=0, fragments=0)
    service = None
    for group, state in evaluated:
        stats = estimate_group(group, state, text_pages)
        if stats is not None:
            state["ocr_estimate"] = stats
            service = state["profile"]["services"]["parser"]
            for name in totals:
                totals[name] += stats[name]
    speed = seconds_per_page(conn, service["id"]) if service and conn else None
    return {**totals, "model": service["model"] if service else None,
            "seconds": round(speed * totals["planned"]) if speed is not None else None}


def batch_usage(conn, offset=0):
    """Keep retries in the submitting batch and count each new creation attempt once."""
    if type(offset) is not int or offset < 0:
        raise ValueError("用量分页无效。")
    groups = conn.execute("""
        SELECT submission_id, min(job_id) AS number, max(job_id) AS latest
        FROM job_history WHERE submission_id IS NOT NULL AND kind IN ('ingest','reocr')
        AND json_extract(summary,'$.model_business.services.parser.model') IS NOT NULL
        GROUP BY submission_id ORDER BY latest DESC LIMIT 11 OFFSET ?
    """, (offset,)).fetchall()
    rows = []
    for sid, number, _latest in groups[:10]:
        jobs = conn.execute("""SELECT h.job_id, h.status, h.lineage_id,
            json_extract(h.summary,'$.titles[0]'),json_extract(h.summary,'$.model_business.services.parser.model')
            FROM job_history h WHERE h.submission_id=? AND h.kind IN ('ingest','reocr')
            ORDER BY h.job_id""", (sid,)).fetchall()
        current = {row[2]: row[1] for row in jobs}
        item = dict(submission_id=sid, number=number, title=jobs[0][3] or "文献任务", recorded=False,
                    documents=len(current),done_documents=sum(s=='done' for s in current.values()),
                    problem_documents=sum(s in ('partial','failed') for s in current.values()),
                    cancelled_documents=sum(s=='cancelled' for s in current.values()),
                    models=list(dict.fromkeys(j[4] for j in jobs if j[4])), attempts=0, pages=0,
                    reused=0, reused_fragments=0, resumed=0, failed=0, unknown=0, completed=0,
                    measured_fragments=0, file_bytes=0, largest_file_bytes=0,
                    review_pages=0, note_blocks=0, first_review=None,
                    planned=0, samples=0, remaining_seconds=None,
                    active=any(status in ("running", "pending") for status in current.values()))
        attempts = {}
        elapsed = observed = 0
        for job, raw, millis, doc, page in conn.execute("""
            SELECT l.job_id, l.detail, l.elapsed_ms, l.document_id, l.page_no FROM job_history h
            JOIN ingest_log l ON l.job_id=h.job_id
            WHERE h.submission_id=? AND l.action='ocr-usage' ORDER BY l.id""", (sid,)):
            item["recorded"] = True
            usage = json.loads(raw)
            event, count = usage["event"], usage["pages"]
            if event == "quality":
                item["note_blocks"] += usage["notes"]
                if usage["review"]:
                    item["review_pages"] += 1
                    if not item["first_review"]:
                        item["first_review"] = {"doc_id": doc, "page": page}
            elif event == "plan":
                item["planned"] += count
            elif event == "reuse":
                item["reused"] += count
                item["reused_fragments"] += usage["fragments"]
            elif event == "resume":
                item["resumed"] += usage["fragments"]
            elif event == "submit":
                item["attempts"] += 1
                item["pages"] += count
                if "file_bytes" in usage:
                    item["measured_fragments"] += 1
                    item["file_bytes"] += usage["file_bytes"]
                    item["largest_file_bytes"] = max(item["largest_file_bytes"], usage["file_bytes"])
                attempts[job, usage["request"]] = (event, count)
            elif (job, usage["request"]) in attempts:
                attempts[job, usage["request"]] = (event, count)
                if event == "done" and millis:
                    elapsed += millis
                    observed += count
                    item["samples"] += 1
        # A later resume can finish a previously submitted request without
        # a second POST. Only reconcile the last attempt for this request ID.
        # Never transfer usage between batches or consult the result bodies.
        last = {request: job for job, request in attempts if request}
        unresolved = [request for request, job in last.items()
                      if attempts[job, request][0] in ('unknown', 'submit', 'submitted', 'recoverable')]
        if unresolved:
            for request, state in conn.execute("""
                SELECT id, state FROM parse_requests WHERE id IN (SELECT value FROM json_each(?))
                  AND state IN ('done', 'remote_failed')""", (json.dumps(unresolved),)):
                key = last[request], request
                attempts[key] = (state, attempts[key][1])
        for event, count in attempts.values():
            if event == "done":
                item["completed"] += count
            elif event in ("remote_failed", "failed"):
                item["failed"] += 1
            elif event == "unknown" or (event == "submit" and not item["active"]):
                item["unknown"] += 1
        if item["active"] and item["samples"] >= 3 and observed and item["planned"]:
            remaining = max(0, item["planned"] - item["completed"] - item["reused"])
            item["remaining_seconds"] = round(remaining * elapsed / observed / 1000)
        rows.append(item)
    return dict(rows=rows, offset=offset, more=len(groups) > 10)
