"""Transactions for document versions, adoption, stable anchors and migrations."""
from __future__ import annotations

import hashlib
import json
import uuid

from . import reader, repo, edition_history
from .edition_scope import available
from .textnorm import prepare_for_index


def _new_version(conn, doc_id, kind, name, *, fid=None, engine=None):
    if not isinstance(name,str) or not name.strip() or len(name)>160:
        raise ValueError("版本名称应为 1–160 个字符")
    adopted=not conn.execute("SELECT 1 FROM document_versions WHERE document_id=? AND is_adopted=1",(doc_id,)).fetchone()
    ident=uuid.uuid4().hex
    cur=conn.execute("""INSERT INTO document_versions(document_id,version_uuid,kind,name,source_file_id,engine,is_adopted)
        VALUES(?,?,?,?,?,?,?)""",(doc_id,ident,kind,name.strip(),fid,engine,int(adopted)))
    return cur.lastrowid


def version_row(conn, doc_id, ident):
    row=conn.execute("SELECT * FROM document_versions WHERE document_id=? AND version_uuid=?", (doc_id,ident)).fetchone()
    if not row:
        raise ValueError("目标文献版本不存在")
    return row


def page_row(conn, vid, ident):
    row=conn.execute("SELECT * FROM pages WHERE version_id=? AND uuid=?",(vid,ident)).fetchone()
    if not row:
        raise ValueError("目标版本的页面不存在")
    return row


def _new_page(conn, doc_id, vid, number, text, fid=None, physical=None, engine="manual"):
    norm,seg=prepare_for_index(text)
    cur=conn.execute("""INSERT INTO pages(document_id,version_id,page_no,source_file_id,ocr_engine,ocr_text,ocr_text_norm,
        ocr_text_seg,ocr_status,review_status) VALUES(?,?,?,?,?,?,?,?,'done',?)""",
        (doc_id,vid,number,fid,engine,text,norm,seg,"corrected" if engine=="manual" else "pending"))
    pid=cur.lastrowid
    edition_history.append(conn,pid,text)
    if fid and physical:
        reader.link_source(conn,pid,fid,physical,basis="version-file")
    return conn.execute("SELECT * FROM pages WHERE id=?",(pid,)).fetchone()


def _label(conn, page, label, *, clear=False):
    if not label:
        if clear:
            conn.execute("DELETE FROM page_labels WHERE page_id=?",(page["id"],))
        return
    reader._string(label,"原书页码",200)
    vid=page["version_id"]
    adopted=conn.execute("SELECT is_adopted FROM document_versions WHERE id=?",(vid,)).fetchone()[0]
    conn.execute("""INSERT INTO page_labels(document_id,version_id,scope_key,page_id,scan_page_no,book_page_label,source,confidence)
        VALUES(?,?,?,?,?,?,'manual','confirmed') ON CONFLICT DO UPDATE SET book_page_label=excluded.book_page_label""",
                 (page["document_id"],vid,0 if adopted else vid,page["id"],page["page_no"],label))


def refresh_document(conn, doc_id):
    conn.execute("""UPDATE documents SET page_count=(SELECT count(*) FROM adopted_pages WHERE document_id=?),
        reader_revision=reader_revision+1,ocr_status=CASE WHEN NOT EXISTS(SELECT 1 FROM adopted_pages WHERE document_id=?) THEN 'pending'
        WHEN NOT EXISTS(SELECT 1 FROM adopted_pages WHERE document_id=? AND ocr_status!='done') THEN 'done' ELSE 'pending' END
        WHERE id=?""",(doc_id,doc_id,doc_id,doc_id))


def new_manual(conn, doc_id, name, pages):
    if not isinstance(pages,list) or not pages or len(pages)>10000:
        raise ValueError("请提供至少一页手录正文")
    vid=_new_version(conn,doc_id,"manual",name)
    for number,entry in enumerate(pages,1):
        text=reader._string(entry["text"],"正文",reader.MAX_PAGE_TEXT)
        page=_new_page(conn,doc_id,vid,number,text)
        _label(conn,page,entry.get("label"))
    refresh_document(conn,doc_id)
    return vid


def adopt(conn, doc_id, target, expected):
    old=conn.execute("SELECT * FROM document_versions WHERE document_id=? AND is_adopted=1",(doc_id,)).fetchone()
    if old and old["version_uuid"]!=expected:
        raise ValueError("已采用版本发生变化，请重新核对")
    if old and old["id"]==target["id"]:
        return
    for table in ("page_labels","page_times","bookmarks"):
        if old:
            conn.execute(f"UPDATE {table} SET scope_key=version_id WHERE version_id=?",(old["id"],))
        conn.execute(f"UPDATE {table} SET scope_key=0 WHERE version_id=?",(target["id"],))
    conn.execute("UPDATE document_versions SET is_adopted=0 WHERE document_id=? AND is_adopted=1",(doc_id,))
    conn.execute("UPDATE document_versions SET is_adopted=1 WHERE id=?",(target["id"],))
    invalidate(conn,doc_id)
    refresh_document(conn,doc_id)


def invalidate(conn,doc_id):
    conn.execute("UPDATE text_chunks SET state='stale' WHERE set_id IN(SELECT id FROM text_chunk_sets WHERE document_id=?)",(doc_id,))
    conn.execute("UPDATE text_chunk_sets SET state='stale' WHERE document_id=?",(doc_id,))
    conn.execute("DELETE FROM page_vectors WHERE page_id IN (SELECT id FROM pages WHERE document_id=?)",(doc_id,))


def _shift(conn,vid,after):
    # Move through a disjoint positive range so the immediate UNIQUE constraint
    # also holds between individual SQLite row updates.
    maximum=conn.execute("SELECT coalesce(max(page_no),0) FROM pages WHERE version_id=?",(vid,)).fetchone()[0]+1
    conn.execute("UPDATE pages SET page_no=page_no+? WHERE version_id=? AND page_no>?",(maximum,vid,after))
    conn.execute("UPDATE pages SET page_no=page_no-?+1 WHERE version_id=? AND page_no>?",(maximum,vid,maximum))
    for table in ("page_labels","page_times","bookmarks"):
        conn.execute(f"UPDATE {table} SET scan_page_no=scan_page_no+? WHERE version_id=? AND page_id IS NOT NULL AND scan_page_no>?",(maximum,vid,after))
        conn.execute(f"UPDATE {table} SET scan_page_no=(SELECT page_no FROM pages WHERE id=page_id) WHERE version_id=? AND page_id IS NOT NULL AND scan_page_no>?",(vid,maximum))


def split(conn, page, offset, expected, commit_id):
    text=page["ocr_text"] or ""
    if page["head_revision_id"]!=expected or type(offset) is not int or not 0<offset<len(text):
        raise ValueError("拆页位置或基础修订已改变")
    vid,did=page["version_id"],page["document_id"]
    marks=list(conn.execute("SELECT * FROM reader_annotations WHERE page_id=?",(page["id"],)))
    edition_history.remember_marks(conn,page["id"],expected)
    _shift(conn,vid,page["page_no"])
    right=_new_page(conn,did,vid,page["page_no"]+1,text[offset:])
    reader.save_text(conn,page,text[:offset],expected_version=reader.text_hash(text),commit_id=commit_id)
    for mark in marks:
        spans=json.loads(mark["ranges_json"])
        if spans and all(s["start"]>=offset for s in spans):
            shifted=[{**s,"start":s["start"]-offset,"end":s["end"]-offset} for s in spans]
            conn.execute("UPDATE reader_annotations SET page_id=?,ranges_json=?,text_version=?,status=? WHERE id=?",
                         (right["id"],json.dumps(shifted),reader.text_hash(text[offset:]),mark["status"],mark["id"]))
        elif any(s["end"]>offset for s in spans):
            conn.execute("UPDATE reader_annotations SET status='needs_review',ranges_json=?,text_version=? WHERE id=?",
                         (mark["ranges_json"],mark["text_version"],mark["id"]))
    if conn.execute("SELECT is_adopted FROM document_versions WHERE id=?",(vid,)).fetchone()[0]:
        invalidate(conn,did)
    refresh_document(conn,did)
    return right["uuid"]


def _verified_payload(row):
    try:
        value=json.loads(row["result_json"]); source=value["source"]
        text=value["text"]
        if (type(text) is str and value.get("status","done")=="done" and source["file_id"]==row["source_file_id"]
                and type(source["page_no"]) is int and source["page_no"]>0 and source["document_page_no"]==row["page_no"]
                and reader.text_hash(text)==row["source_text_sha256"]):
            return text,source["page_no"]
    except (TypeError,ValueError,KeyError):
        pass
    return None


def migrate_history(conn):
    # Existing page UUIDs and active text remain the authority. Do not infer
    # an OCR original from corrected text, or from a text attachment.
    cursor=conn.execute("""SELECT p.*,v.kind AS version_kind,old.text AS previous FROM pages p
        JOIN document_versions v ON v.id=p.version_id LEFT JOIN page_previous_text old ON old.page_id=p.id ORDER BY p.id""")
    for page in cursor:
        if page["previous"] is not None:
            edition_history.append(conn,page["id"],page["previous"])
        if page["ocr_text"] is not None:
            edition_history.append(conn,page["id"],page["ocr_text"])
    sources=conn.execute("""SELECT p.*,r.result_json,r.source_text_sha256 FROM pages p
        JOIN page_parse_results r ON r.page_id=p.id AND r.stale=0
        JOIN files f ON f.id=p.source_file_id AND f.document_id=p.document_id
        WHERE lower(f.file_ext) IN ('.pdf','.png','.jpg','.jpeg','.tif','.tiff')
        AND coalesce(p.ocr_engine,'') NOT LIKE 'text-import%' ORDER BY p.document_id,f.id,p.page_no""").fetchall()
    groups={}
    for p in sources:
        verified=_verified_payload(p)
        if not verified:
            continue
        pair=(p["document_id"],p["source_file_id"])
        if pair not in groups:
            groups[pair]=[_new_version(conn,pair[0],"ocr","原始 OCR",fid=pair[1],engine=p["ocr_engine"]),0,set()]
        group=groups[pair]; text,physical=verified
        if physical in group[2]:
            continue
        group[1]+=1;group[2].add(physical)
        copy=_new_page(conn,pair[0],group[0],group[1],text,pair[1],physical,p["ocr_engine"])
        a,b=sorted((p["id"],copy["id"]))
        conn.execute("INSERT INTO version_page_links VALUES(?,?)",(a,b))


def bind_legacy_jobs(conn):
    """Freeze only page sets that the old task can be proven to own."""
    from .chunk_index import page_range
    for row in conn.execute("SELECT j.id,j.params FROM jobs j JOIN legacy_edition_jobs l ON l.job_id=j.id").fetchall():
        try:
            params=json.loads(row["params"] or "{}")
        except (TypeError,ValueError):
            continue
        hashes=params.get("source_hashes") or [r[0] for r in conn.execute(
            "SELECT DISTINCT content_hash FROM job_items WHERE job_id=? AND content_hash IS NOT NULL",(row["id"],))]
        if not isinstance(hashes,list) or not hashes or any(not isinstance(x,str) for x in hashes):
            continue
        recipe=params.get("model_business") or {}
        if not isinstance(recipe,dict):
            continue
        parser=(recipe.get("config") or {}).get("parser") or {}
        expression=recipe.get("source_page_range",parser.get("page_range") if parser.get("enabled") else None)
        binding={}
        for digest in set(hashes):
            file=conn.execute("""SELECT f.id,d.uuid,v.id AS version_id FROM files f
                JOIN documents d ON d.id=f.document_id JOIN document_versions v ON v.document_id=d.id AND v.is_adopted=1
                WHERE f.content_hash=? AND (SELECT count(*) FROM document_versions WHERE document_id=d.id)=1""",(digest,)).fetchone()
            if file is None:
                break
            pages=[p[0] for p in conn.execute("""SELECT p.uuid FROM pages p WHERE p.version_id=? AND p.source_file_id=?
                         ORDER BY p.page_no""",(file["version_id"],file["id"]))]
            try:
                selected=sorted(page_range(expression,len(pages))) if pages else []
            except ValueError:
                break
            except RuntimeError:
                break
            if not selected:
                break
            binding[digest]={"documentUuid":file["uuid"],"versionId":file["version_id"],
                             "pages":{str(n):pages[n-1] for n in selected}}
        else:
            conn.execute("UPDATE legacy_edition_jobs SET binding_json=? WHERE job_id=?",
                         (json.dumps(binding,sort_keys=True),row["id"]))


def check_legacy_job(conn, root, job_id, hashes):
    if not available(conn):
        return
    row=conn.execute("SELECT binding_json FROM legacy_edition_jobs WHERE job_id=?",(job_id,)).fetchone()
    if row is None:
        return
    from .ingest import sha256_of
    from .library_inspection import library_file
    from .model_access.contracts import ModelError
    message="原任务的初始版本、原件或物理页范围已改变，请从文献版本窗口重新发起"
    binding=json.loads(row[0]) if row[0] else {}
    if set(binding)!=set(hashes):
        raise ModelError(message)
    for digest, original in binding.items():
        file=conn.execute("""SELECT f.id,f.file_path,d.uuid,v.id AS version_id FROM files f
            JOIN documents d ON d.id=f.document_id JOIN document_versions v ON v.document_id=d.id AND v.is_adopted=1
            WHERE f.content_hash=? AND (SELECT count(*) FROM document_versions WHERE document_id=d.id)=1""",(digest,)).fetchone()
        if file is None or (file["uuid"],file["version_id"])!=(original["documentUuid"],original["versionId"]):
            raise ModelError(message)
        path=library_file(root,file["file_path"])
        pages=[p[0] for p in conn.execute("SELECT uuid FROM pages WHERE version_id=? AND source_file_id=? ORDER BY page_no",
                                          (file["version_id"],file["id"]))]
        if not path.is_file() or sha256_of(path)!=digest or any(
            int(number)>len(pages) or pages[int(number)-1]!=address for number,address in original["pages"].items()):
            raise ModelError(message)
