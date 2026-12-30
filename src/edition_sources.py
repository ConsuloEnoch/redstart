"""Copy a registered original and write OCR exclusively into its frozen edition."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import secrets
import shutil

from . import repo, reader
from .db import LIB_DB_NAME, connect
from .editions import _new_version, refresh_document
from .ingest import SUPPORTED, sha256_of
from .library_inspection import library_file
from .library_lock import library_lock, source_scope_lock
from .maintenance_gate import access, is_reparse
from .textnorm import prepare_for_index


def managed(conn, doc_id):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='document_versions'").fetchone():
        return False
    return bool(conn.execute("""SELECT 1 FROM documents WHERE id=? AND (entry_origin='manual' OR
        (SELECT COUNT(*) FROM document_versions WHERE document_id=documents.id)>1)""",(doc_id,)).fetchone())


def attach_file(root, doc_id, document_uuid, source, *, job_id=None):
    root,source=Path(root).resolve(),Path(source)
    ext=source.suffix.lower()
    if ext not in SUPPORTED or not source.is_file() or is_reparse(source):
        raise ValueError("请选择支持格式的普通原件")
    folder=library_file(root,"storage/originals")
    folder.mkdir(exist_ok=True)
    tmp=folder/(".attach-"+secrets.token_hex(12)+".partial")
    digest=hashlib.sha256()
    try:
        with source.open("rb") as stream,tmp.open("xb") as out:
            for block in iter(lambda:stream.read(1<<20),b""):
                digest.update(block);out.write(block)
            out.flush();os.fsync(out.fileno())
        actual=digest.hexdigest()
        with library_lock(root),closing(connect(root/LIB_DB_NAME)) as conn,conn:
            conn.execute("BEGIN IMMEDIATE")
            doc=repo.get_document(conn,doc_id)
            if not doc or doc["uuid"]!=document_uuid:
                raise ValueError("目标文献已改变")
            old=repo.find_file_by_hash(conn,actual)
            if old:
                if old["document_id"]!=doc_id:
                    raise ValueError("同一原件已登记在其他文献")
                return {"attached":False,"file_id":old["id"],"digest":actual}
            rel=f"storage/originals/{actual[:2]}/{actual}{ext}"
            dest=library_file(root,rel)
            dest.parent.mkdir(exist_ok=True)
            if dest.exists():
                if sha256_of(dest)!=actual:raise ValueError("已有原件摘要不一致")
            else:
                os.replace(tmp,dest)
            fid=repo.add_file(conn,doc_id,"attachment",rel,ext,actual)
            repo.log(conn,"attach",document_id=doc_id,file_id=fid,job_id=job_id,detail=source.name)
            conn.execute("UPDATE documents SET delete_revision=delete_revision+1 WHERE id=?",(doc_id,))
            return {"attached":True,"file_id":fid,"digest":actual}
    finally:
        tmp.unlink(missing_ok=True)


def prepare_ocr(conn, doc_id, file, physical_pages, name, engine):
    vid=_new_version(conn,doc_id,"ocr",name,fid=file["id"],engine=engine)
    for number,physical in enumerate(physical_pages,1):
        pid=conn.execute("INSERT INTO pages(document_id,version_id,page_no,source_file_id) VALUES(?,?,?,?)",
                         (doc_id,vid,number,file["id"])).lastrowid
        reader.link_source(conn,pid,file["id"],physical,basis="version-file")
    refresh_document(conn,doc_id)
    return conn.execute("SELECT version_uuid FROM document_versions WHERE id=?",(vid,)).fetchone()[0]


def run_ocr(root, target, engine, *, cancel=lambda:False, progress=None, job_id=None):
    root=Path(root)
    fid,did=target["file_id"],target["doc_id"]
    with access(root),source_scope_lock(root,[fid],control=lambda:not cancel()),closing(connect(root/LIB_DB_NAME)) as conn:
        record=conn.execute("""SELECT f.*,v.id AS vid FROM files f JOIN documents d ON d.id=f.document_id
            JOIN document_versions v ON v.document_id=d.id AND v.source_file_id=f.id
            WHERE f.id=? AND d.id=? AND d.uuid=? AND v.version_uuid=? AND v.kind='ocr'""",
            (fid,did,target["doc_uuid"],target["version_uuid"])).fetchone()
        if not record or record["content_hash"]!=target["digest"]:
            raise ValueError("OCR 任务原件或版本归属已改变")
        path=library_file(root,record["file_path"])
        if sha256_of(path)!=target["digest"]:raise ValueError("原件内容与受理时不同")
        pages=conn.execute("""SELECT p.id,p.uuid,p.page_no,p.head_revision_id,p.ocr_status,l.source_page_no FROM pages p
            JOIN page_source_links l ON l.page_id=p.id AND l.role='body' AND l.file_id=?
            WHERE p.version_id=? ORDER BY p.page_no""",(fid,record["vid"])).fetchall()
        if [r["source_page_no"] for r in pages]!=target["physical_pages"]:
            raise ValueError("版本物理页范围已变化")
        pending=[p for p in pages if p["ocr_status"]!="done"]
        if hasattr(engine,"configure_file"):
            engine.configure_file(path,[p["source_page_no"] for p in pending])
        written=0
        for p in pending:
            if cancel():break
            physical=p["source_page_no"]
            if hasattr(engine,"ocr_file_page"):
                result=engine.ocr_file_page(path,physical)
            elif path.suffix.lower()==".pdf":
                from .ocr.pdf import render_pages
                source=render_pages(path)
                try:
                    image=next(image for number,image in source if number==physical)
                    result=engine.ocr_image(image)
                finally:
                    source.close()
            else:
                result=engine.ocr_image(path)
            if getattr(result,"status","done")!="done":raise ValueError("该页识别未成功")
            norm,seg=prepare_for_index(result.text)
            with library_lock(root),conn:
                conn.execute("BEGIN IMMEDIATE")
                current=conn.execute("SELECT uuid,head_revision_id FROM pages WHERE id=? AND version_id=?",(p["id"],record["vid"])).fetchone()
                if not current or tuple(current)!=(p["uuid"],p["head_revision_id"]):
                    raise ValueError("识别返回时目标页已改变，已保留较新修订")
                repo.fill_page(conn,p["id"],text=result.text,norm=norm,seg=seg,engine=engine.name,conf=result.conf,parse_result=result,
                               source={"file_id":fid,"page_no":physical,"document_page_no":p["page_no"]})
                refresh_document(conn,did)
                if job_id is not None:
                    repo.log(conn,"reocr",job_id=job_id,document_id=did,file_id=fid,
                             page_no=p["page_no"],engine=engine.name,detail="版本页识别完成")
            written+=1
            if progress:progress(written,len(pending))
        return {"processed":written,"failed_pages":0,"cancelled":cancel(),"versionUuid":target["version_uuid"]}
