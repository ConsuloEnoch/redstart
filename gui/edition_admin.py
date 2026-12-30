"""Edition commands bound to one library generation and stable document identity."""
from contextlib import closing
import hashlib
import json
import re
import secrets
import tempfile
from pathlib import Path

from src import edition_history, editions, reader, repo
from src.db import LIB_DB_NAME,connect
from src.edition_scope import read_scope
from src.library_inspection import library_file
from src.library_lock import library_lock
from .desktop_service import readonly


def _doc(conn, args):
    doc=repo.get_document(conn,args["id"])
    if not doc or doc["uuid"]!=args.get("uuid"):
        raise ValueError("文献身份已改变")
    return doc


def _page_info(page):
    return {"pageUuid":page["uuid"],"pageId":page["id"],"pageNo":page["page_no"],
            "head":page["head_revision_id"],"status":page["ocr_status"]}


def _listing(conn, doc):
    versions=[dict(r) for r in conn.execute("""SELECT v.*, (SELECT count(*) FROM main.pages p WHERE p.version_id=v.id) AS pages
        FROM document_versions v WHERE v.document_id=? ORDER BY v.id""",(doc["id"],))]
    files=[{"id":r["id"],"name":Path(r["file_path"]).name,"file_ext":r["file_ext"]}
           for r in conn.execute("SELECT id,file_path,file_ext FROM files WHERE document_id=? ORDER BY id",(doc["id"],))]
    jobs=[]
    for row in conn.execute("""SELECT id,kind,status,params FROM jobs WHERE kind IN ('edition-ocr','edition-embed')
            AND status IN ('pending','running','failed','partial','cancelled') AND json_extract(params,'$.edition.doc_uuid')=?
            ORDER BY id DESC LIMIT 30""",(doc["uuid"],)):
        jobs.append({"id":row["id"],"kind":row["kind"],"status":row["status"],"version":json.loads(row["params"])["edition"]["version_uuid"]})
    return {"versions":versions,"files":files,"jobs":jobs}


def _read(conn, doc, args, op):
    if op=="list":
        return _listing(conn,doc)
    if op=="locate":
        address=args["address"]
        if address.get("libraryUuid")!=reader.library_uuid(conn) or address.get("documentUuid")!=doc["uuid"]:
            raise ValueError("链接不属于当前库的当前文献")
        v=editions.version_row(conn,doc["id"],address["versionUuid"])
        p=conn.execute("SELECT * FROM main.pages WHERE version_id=? AND uuid=?",(v["id"],address["pageUuid"])).fetchone()
        if p is None:raise ValueError("链接页面已不存在")
        if address.get("revisionId"):
            edition_history.read(conn,p,address["revisionId"],limit=1)
        return {**address,"pageUuid":p["uuid"]}
    version=editions.version_row(conn,doc["id"],args["version"])
    read_scope(conn,{doc["id"]:version["id"]})
    if op=="pages":
        offset,limit=reader.pagination(args.get("offset",0),args.get("limit",100))
        rows=[_page_info(r) for r in conn.execute("SELECT * FROM pages WHERE version_id=? ORDER BY page_no LIMIT ? OFFSET ?",(version["id"],limit,offset))]
        return {"rows":rows,"total":conn.execute("SELECT count(*) FROM pages WHERE version_id=?",(version["id"],)).fetchone()[0]}
    page=editions.page_row(conn,version["id"],args["page"])
    if op=="revisions":
        offset,limit=reader.pagination(args.get("offset",0),args.get("limit",100))
        return {"rows":[dict(r) for r in conn.execute("SELECT id,content_hash,char_count,created_at FROM edition_revisions WHERE version_id=? AND page_uuid=? ORDER BY rowid DESC LIMIT ? OFFSET ?",
            (version["id"],page["uuid"],limit,offset))]}
    rid=args.get("revision") or page["head_revision_id"]
    data=edition_history.read(conn,page,rid,args.get("offset",0)) if rid else {"text":"","totalChars":0,"nextOffset":0,"revisionId":None,"contentHash":reader.text_hash("")}
    if args.get("offset",0):
        return data
    label=conn.execute("SELECT book_page_label FROM page_labels WHERE page_id=?",(page["id"],)).fetchone()
    source=conn.execute("SELECT file_id,source_page_no FROM page_source_links WHERE page_id=? ORDER BY confirmed DESC LIMIT 1",(page["id"],)).fetchone()
    notes=(reader.annotations(conn,page["id"])["rows"] if rid==page["head_revision_id"] else
           [reader.annotation_json(json.loads(r[0])) for r in conn.execute("SELECT payload FROM edition_mark_history WHERE revision_id=? ORDER BY mark_id LIMIT 100",(rid,))])
    linked=[dict(r) for r in conn.execute("""SELECT p.uuid AS pageUuid,v.version_uuid AS versionUuid,p.page_no AS pageNo
        FROM version_page_links l JOIN main.pages p ON p.id=CASE WHEN l.a=? THEN l.b ELSE l.a END
        JOIN document_versions v ON v.id=p.version_id WHERE l.a=? OR l.b=? ORDER BY v.id,p.page_no""",(page["id"],)*3)]
    location={"libraryUuid":reader.library_uuid(conn),"documentUuid":doc["uuid"],"versionUuid":version["version_uuid"],
              "pageUuid":page["uuid"],"revisionId":rid}
    return data|_page_info(page)|{"notes":notes,"links":linked,"label":label[0] if label else None,"source":dict(source) if source else None,"location":location}


def _upload(service,generation,doc,args):
    uploads=getattr(service,"_edition_uploads",{})
    service._edition_uploads=uploads
    for token,rec in list(uploads.items()):
        if rec["generation"]!=generation:
            rec["stream"].close();del uploads[token]
    key=args.get("upload")
    if args.get("discard"):
        rec=uploads.get(key)
        if rec and rec["doc"]==doc["uuid"]:
            rec["stream"].close();del uploads[key]
        return {}
    text=reader._string(args["text"],"正文分块",reader.TEXT_WINDOW)
    if key is None:
        if len(uploads)>=16:raise ValueError("待提交的正文过多，请关闭旧编辑")
        key=secrets.token_hex(16)
        uploads[key]={"doc":doc["uuid"],"generation":generation,"stream":tempfile.TemporaryFile(),
                      "next":0,"complete":False}
    rec=uploads.get(key)
    if not rec or rec["doc"]!=doc["uuid"] or rec["next"]!=args["offset"] or rec["complete"]:
        raise ValueError("正文分块已过期或顺序错误")
    if rec["next"]+len(text)>reader.MAX_PAGE_TEXT:
        raise ValueError("单页正文超过上限")
    rec["stream"].write(text.encode("utf-8"))
    rec["next"]+=len(text);rec["complete"]=args.get("complete") is True
    return {"upload":key,"next":rec["next"]}


def _text(service,doc,generation,entry):
    if "upload" not in entry:
        return reader._string(entry.get("text",""),"正文",reader.MAX_PAGE_TEXT)
    rec=getattr(service,"_edition_uploads",{}).get(entry["upload"])
    if not rec or not rec["complete"] or rec["doc"]!=doc["uuid"] or rec["generation"]!=generation:
        raise ValueError("未取得完整的正文分块")
    rec["stream"].seek(0)
    return rec["stream"].read().decode("utf-8")


def _write(service,conn,doc,generation,op,args,request_id):
    did=doc["id"]
    if op=="manual":
        entries=[{"text":_text(service,doc,generation,e),"label":e.get("label")} for e in args["pages"]]
        if not any(e["text"].strip() for e in entries):raise ValueError("请填写手录正文")
        vid=editions.new_manual(conn,did,args["name"],entries)
        return {"versionUuid":conn.execute("SELECT version_uuid FROM document_versions WHERE id=?",(vid,)).fetchone()[0]}
    v=editions.version_row(conn,did,args["version"])
    if op=="adopt":
        editions.adopt(conn,did,v,args.get("expected"));return {"versionUuid":v["version_uuid"]}
    if op=="collate":
        texts=[];sources=[]
        for ref in args.get("sources",[]):
            base=editions.version_row(conn,did,ref["version"])
            p=editions.page_row(conn,base["id"],ref["page"])
            rev=ref["revision"];offset=0;parts=[]
            while True:
                out=edition_history.read(conn,p,rev,offset);parts.append(out["text"]);offset=out["nextOffset"]
                if offset>=out["totalChars"]:break
            texts.append("".join(parts));sources.append(rev)
        if not sources:raise ValueError("请选定来源页与修订")
        text=reader._string("\n\n".join(texts),"采纳正文",reader.MAX_PAGE_TEXT)
        if args.get("derive"):
            vid=editions._new_version(conn,did,"curated",args.get("name","校勘定稿"))
            for base in conn.execute("SELECT * FROM pages WHERE version_id=? ORDER BY page_no",(v["id"],)).fetchall():
                editions._new_page(conn,did,vid,base["page_no"],base["ocr_text"] or "")
            v=conn.execute("SELECT * FROM document_versions WHERE id=?",(vid,)).fetchone()
        if args.get("targetNo"):
            p=conn.execute("SELECT * FROM pages WHERE version_id=? AND page_no=?",(v["id"],args["targetNo"])).fetchone()
            if not p or (not args.get("derive") and p["head_revision_id"]!=args.get("expected")):
                raise ValueError("采纳目标修订已改变")
            reader.save_text(conn,p,text,expected_version=reader.text_hash(p["ocr_text"] or ""),commit_id=request_id)
            rid=conn.execute("SELECT head_revision_id FROM pages WHERE id=?",(p["id"],)).fetchone()[0]
        else:
            number=conn.execute("SELECT coalesce(max(page_no),0)+1 FROM pages WHERE version_id=?",(v["id"],)).fetchone()[0]
            rid=editions._new_page(conn,did,v["id"],number,text)["head_revision_id"]
        conn.executemany("INSERT OR IGNORE INTO edition_adoptions VALUES(?,?,?)",((rid,i,r) for i,r in enumerate(sources)))
        editions.refresh_document(conn,did)
        return {"versionUuid":v["version_uuid"],"revisionId":rid}
    p=editions.page_row(conn,v["id"],args["page"])
    if p["head_revision_id"]!=args.get("expected"):raise ValueError("页面修订已变化，请重新读取")
    if op=="edit":
        text=_text(service,doc,generation,args)
        reader.save_text(conn,p,text,expected_version=reader.text_hash(p["ocr_text"] or ""),commit_id=request_id)
        editions._label(conn,p,args.get("label"),clear=True)
    elif op=="split":
        return {"rightPage":editions.split(conn,p,args["offset"],args["expected"],request_id)}
    elif op=="link":
        other=editions.version_row(conn,did,args["otherVersion"])
        other_page=editions.page_row(conn,other["id"],args["otherPage"])
        a,b=sorted((other_page["id"],p["id"]))
        if args.get("remove"):
            conn.execute("DELETE FROM version_page_links WHERE a=? AND b=?",(a,b))
        else:conn.execute("INSERT OR IGNORE INTO version_page_links VALUES(?,?)",(a,b))
    elif op=="mark":
        result=reader.upsert_annotation(conn,p,args["annotation"])
        if not result.get("saved"):raise ValueError("标记修订冲突")
    elif op=="unmark":
        reader.remove_annotations(conn,p,args["ids"],expected_version=reader.text_hash(p["ocr_text"] or ""))
    else:raise ValueError("未知版本操作")
    return {"pageUuid":p["uuid"]}


def action(service,generation,op,args):
    with service._guard:
        root=service._library(generation)
        with readonly(root) as conn:
            doc=_doc(conn,args)
            if op in {"list","pages","read","revisions","locate"}:return _read(conn,doc,args,op)
        if op=="upload":return _upload(service,generation,doc,args)
        service._idle()
        if op=="attach":
            from src.edition_sources import attach_file
            return attach_file(root,doc["id"],doc["uuid"],args["path"])
        if op in {"ocr","embed","resume"}:
            from .edition_jobs import start
            return start(service,root,generation,doc,op,args)
        key=args.get("requestId")
        if not isinstance(key,str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}",key):raise ValueError("版本操作回执无效")
        digest=hashlib.sha256(json.dumps([op,args],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        with library_lock(root),closing(connect(root/LIB_DB_NAME)) as conn,conn:
            conn.execute("BEGIN IMMEDIATE")
            doc=_doc(conn,args)
            prior=conn.execute("SELECT * FROM edition_receipts WHERE request_id=?",(key,)).fetchone()
            if prior:
                if prior["request_hash"]!=digest:raise ValueError("重复请求参数发生变化")
                return json.loads(prior["result_json"])
            result=_write(service,conn,doc,generation,op,args,key)
            conn.execute("INSERT INTO edition_receipts VALUES(?,?,?,?)",(key,digest,doc["id"],json.dumps(result)))
        return result
