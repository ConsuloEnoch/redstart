"""Desktop catalogue authoring, typed fields and directory export."""
from __future__ import annotations

from contextlib import closing
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time

from src import catalogue_fields as fields, item_time, repo
from src.db import LIB_DB_NAME, connect
from src.library_lock import library_lock
from src.maintenance_gate import is_reparse
from .desktop_service import readonly


def _record(conn, doc_id):
    row = repo.get_document(conn, doc_id)
    if not row:
        raise ValueError("文献已删除")
    meta = {key: row[key] or "" for key in fields.META_LABELS}
    custom = fields.document_values(conn, [doc_id]).get(doc_id, {})
    doc_time = item_time.get_item_time(conn, doc_id)
    time_sig = None if doc_time is None else [
        doc_time["rawText"], doc_time["calendar"], doc_time["precision"],
        doc_time["startDay"], doc_time["endDay"],
    ]
    content = json.dumps([row["uuid"], meta, custom, time_sig], sort_keys=True, ensure_ascii=False)
    return {"id": row["id"],"uuid": row["uuid"],"metadata": meta,"custom": custom,
            "itemTime": doc_time,
            "origin": row["entry_origin"],"version": hashlib.sha256(content.encode()).hexdigest()}


def _field_impact(conn, key):
    field = conn.execute("SELECT * FROM catalogue_fields WHERE id=?", (key,)).fetchone()
    if not field:
        raise ValueError("字段已删除")
    digest = hashlib.sha256(str(field["revision"]).encode())
    count = 0
    for row in conn.execute("SELECT document_id,value FROM catalogue_values WHERE field_id=? ORDER BY document_id", (key,)):
        digest.update(json.dumps(tuple(row), ensure_ascii=False).encode())
        count += 1
    return {"id":key, "name":field["name"], "affected":count, "signature":digest.hexdigest()}


def _field_confirm(service, root, generation, args):
    ticket = getattr(service, "_field_previews", {}).get(args.get("token"))
    if not ticket or ticket[0] != generation or ticket[1] < time.monotonic() or args.get("confirmed") is not True:
        raise ValueError("删除预览已失效，请重新核对")
    impact = ticket[2]
    with library_lock(root, timeout=0), closing(connect(root / LIB_DB_NAME)) as conn:
        if _field_impact(conn,impact["id"]) != impact:
            raise ValueError("字段或取值已变化，请重新预览")
        folder = root / "backups"
        if folder.is_symlink() or folder.exists() and is_reparse(folder):
            raise ValueError("备份目录无效")
        folder.mkdir(exist_ok=True)
        output = folder / ("before-delete-field-"+secrets.token_hex(16)+".sqlite3")
        with closing(sqlite3.connect(output)) as dst:
            conn.backup(dst)
            if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or dst.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("字段删除前的数据库副本未通过检查")
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if _field_impact(conn,impact["id"]) != impact:
                raise ValueError("字段或取值已变化，请重新预览")
            conn.execute("DELETE FROM catalogue_fields WHERE id=?",(impact["id"],))
        service._field_previews.pop(args["token"],None)
        return {"recoveryDatabase": str(output)}


def action(service, generation, operation, args):
    if not isinstance(args,dict):
        raise ValueError("编目参数无效")
    if operation.startswith("edition-"):
        from .edition_admin import action as edition_action
        return edition_action(service,generation,operation[8:],args)
    with service._guard:
        root = service._library(generation)
        if operation in ("table-select", "table-review", "table-page", "table-apply"):
            from . import catalogue_exchange
            return catalogue_exchange.action(service, root, generation, operation, args)
        if operation in ("archive-browse", "archive-detail"):
            from src import archive_catalogue
            with readonly(root) as conn:
                conn.execute("BEGIN")
                return (archive_catalogue.browse(conn, args) if operation == "archive-browse"
                        else archive_catalogue.detail(conn, root, args))
        if operation in ("fields","read","field-preview"):
            with readonly(root) as conn:
                if operation == "fields":
                    offset = args.get("offset",0)
                    if type(offset) is not int or not 0 <= offset <= 64:
                        raise ValueError("字段分页无效")
                    items = fields.definitions(conn)
                    return {"fields":items[offset:offset+8], "labels":fields.META_LABELS,
                            "nextOffset":offset+8 if offset+8 < len(items) else None}
                if operation == "read":
                    return _record(conn,args["id"])
                impact = _field_impact(conn,args["id"])
                if not hasattr(service,"_field_previews"):
                    service._field_previews = {}
                token = secrets.token_hex(16)
                service._field_previews[token] = generation, time.monotonic()+300, impact
                while len(service._field_previews)>32:
                    del service._field_previews[next(iter(service._field_previews))]
                return {"token":token, "name":impact["name"],"affected":impact["affected"]}
        if operation == "export":
            return _start_export(service, root, generation, args)
        service._idle()
        if operation == "field-delete":
            return _field_confirm(service,root,generation,args)
        with library_lock(root,timeout=0), closing(connect(root/LIB_DB_NAME)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if operation in ("archive-levels", "archive-link"):
                from src import archive_catalogue
                return (archive_catalogue.update_levels(conn, args) if operation == "archive-levels"
                        else archive_catalogue.set_link(conn, root, args))
            if operation == "field-save":
                return {"id":fields.save_definition(conn,args)}
            if operation == "create":
                has_time = "itemTime" in args
                raw_time = args.get("itemTime") if has_time else None
                if has_time and raw_time is not None and not isinstance(raw_time, str):
                    raise ValueError("条目时间须为文本。")
                parsed_time = item_time.parse_item_time(raw_time) if (has_time and raw_time and raw_time.strip()) else None
                prior = conn.execute("SELECT document_uuid FROM catalogue_create_receipts WHERE request_id=?", (args["requestId"],)).fetchone()
                created = fields.create_entry(conn,args["requestId"],args["metadata"],args.get("values",{}))
                if prior is not None:
                    existing_time = item_time.get_item_time(conn, created["id"])
                    existing_raw = existing_time["rawText"] if existing_time else None
                    requested_raw = parsed_time.raw_text if parsed_time else None
                    if has_time and existing_raw != requested_raw:
                        raise ValueError("请求已使用且条目时间不一致，请换用新的请求标识。")
                elif parsed_time is not None:
                    item_time.set_item_time(conn, created["id"], parsed_time.raw_text)
                return created
            if operation == "edit":
                current = _record(conn,args["id"])
                if current["uuid"] != args.get("uuid") or current["version"] != args.get("expected"):
                    raise ValueError("文献已由其他操作更新，请重新打开")
                meta = args.get("metadata", {})
                if (not isinstance(meta,dict) or set(meta)-set(fields.META_LABELS)
                        or any(not isinstance(v,str) or len(v)>2000 or "\0" in v for v in meta.values())
                        or "title" in meta and not 0<len(meta["title"].strip())<=500):
                    raise ValueError("著录字段无效")
                if "itemTime" in args:
                    raw_time = args["itemTime"]
                    if raw_time is not None and not isinstance(raw_time, str):
                        raise ValueError("条目时间须为文本。")
                    item_time.set_item_time(conn, args["id"], raw_time)
                fields.set_values(conn,args["id"],args.get("values",{}))
                repo.apply_meta(conn,args["id"],meta,"manual")
                return _record(conn,args["id"])
    raise ValueError("未知编目操作")


_PAGE_MARK = re.compile(r"- [0-9]+ -\Z")
_FORMULA = re.compile(r"^[\s\ufeff]*[=+@\-]")


def csv_text(value, raw=False, numeric=False):
    text = "" if value is None else str(value)
    if not (raw or numeric or _PAGE_MARK.fullmatch(text)) and _FORMULA.match(text):
        return "'" + text
    return text


def _start_export(service, root, generation, args):
    from .catalogue_query import execute
    from .search_analysis import SynchronousAnalysis
    path = Path(args["destination"])
    if path.suffix.lower() != ".csv" or path.is_symlink():
        raise ValueError("目录导出目标必须是 CSV")
    scope_type = args.get("scope")
    if scope_type not in ("all","filtered","selected"):
        raise ValueError("请选择导出范围")
    headers = {"id":"文献 ID","uuid":"文献 UUID",**fields.META_LABELS, "item_time":"条目时间",
               "tags":"标签", "source_links":"原件页对应"}
    query = args.get("query",{}) if scope_type=="filtered" else {}
    ids = args.get("ids") if scope_type != "all" else None
    if scope_type=="selected" and not ids:
        raise ValueError("请先勾选文献")
    before = args.get("destinationIdentity")
    def identity():
        try:
            st=path.stat()
            return [st.st_size, int(st.st_mtime_ns//1_000_000)]
        except FileNotFoundError:
            return None
    if identity()!=before:
        raise ValueError("导出目标已变化，请重新选择")
    def run(task,cancel):
        def check():
            if cancel.is_set():
                raise InterruptedError("目录导出已取消")
        with readonly(root) as conn:
            conn.execute("BEGIN")
            defs={f["id"]:f for f in fields.definitions(conn) if f["active"]}
            labels = headers | {fields.PREFIX+k:f["name"] for k,f in defs.items()}
            columns=args.get("columns",[])
            if not isinstance(columns,list) or not columns or len(set(columns))!=len(columns) or set(columns)-set(labels):
                raise ValueError("导出列无效或字段已停用")
            ordered = execute(conn,query,ids,sort=args.get("sort","id"),descending=args.get("descending",False),
                              analysis=SynchronousAnalysis(conn, query, check), ids_only=True)
            partial=path.with_name("."+path.name+"."+secrets.token_hex(8)+".partial")
            try:
                with partial.open("x",encoding="utf-8-sig",newline="") as out:
                    writer=csv.writer(out)
                    writer.writerow([labels[k] for k in columns])
                    for offset in range(0,len(ordered),100):
                        check()
                        batch=ordered[offset:offset+100]
                        params=(json.dumps(batch),)
                        docs={r["id"]:dict(r) for r in conn.execute("SELECT * FROM documents WHERE id IN (SELECT value FROM json_each(?))",params)}
                        tags={}
                        for doc,tag in conn.execute("""SELECT dt.document_id,t.name FROM document_tags dt JOIN tags t ON t.id=dt.tag_id
                                WHERE dt.document_id IN (SELECT value FROM json_each(?)) ORDER BY t.name""",params):
                            tags.setdefault(doc,[]).append(tag)
                        values=fields.document_values(conn,batch)
                        times=item_time.get_item_times(conn,batch)
                        links = {}
                        if "source_links" in columns:
                            from src.archive_catalogue import export_links
                            links = export_links(conn, batch)
                        for doc in batch:
                            data=docs[doc] | {"tags":", ".join(tags.get(doc,[])), "item_time": (times[doc]["rawText"] if doc in times else ""),
                                              "source_links": links.get(doc, "")}
                            data.update({fields.PREFIX+k:v["display"] for k,v in values.get(doc,{}).items()})
                            writer.writerow([csv_text(data.get(k),args.get("raw") is True,
                                k.startswith(fields.PREFIX) and defs[k[len(fields.PREFIX):]]["kind"]=="number") for k in columns])
                        task.update(completed=min(offset+100,len(ordered)),total=len(ordered),message="正在写文献目录")
                    out.flush()
                    os.fsync(out.fileno())
                check()
                if identity()!=before:
                    raise ValueError("目标文件在导出期间发生变化，请另存")
                if before is None:
                    if os.name=='nt':
                        partial.rename(path)
                    else:
                        os.link(partial,path)
                else:
                    os.replace(partial,path)
            finally:
                partial.unlink(missing_ok=True)
        return {"path":str(path),"count":len(ordered)}
    return service.tasks.start_operation("catalogue-export",run,generation=generation,lane="read",title="导出文献目录").json()
