"""Freeze a version, original, selection and model before accepting edition work."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re

from src import editions, edition_sources
from src.business_pipeline import BusinessParser, bind_index, make_embedder, physical_page_count, start_accepted_job
from src.chunk_index import embed_missing, page_range
from src.db import LIB_DB_NAME, connect
from src.ingest import sha256_of
from src.jobs import finish_job
from src.library_inspection import library_file
from src.library_lock import library_lock
from src.maintenance_gate import access
from .desktop_service import readonly


def start(service, root, generation, doc, op, args):
    key=args.get("requestId","")
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}",key):
        raise ValueError("模型任务提交标识无效")
    digest=hashlib.sha256(json.dumps([op,args],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    did=doc["id"]
    resume=op=="resume"
    with readonly(root) as conn:
        prior=conn.execute("SELECT * FROM edition_receipts WHERE request_id=?",(key,)).fetchone()
        if prior:
            if prior["request_hash"]!=digest:raise ValueError("提交标识已用于其他任务")
            return json.loads(prior["result_json"])
        if resume:
            job=conn.execute("SELECT kind,status,params FROM jobs WHERE id=?",(args["jobId"],)).fetchone()
            if not job or job["kind"] not in {"edition-ocr","edition-embed"} or job["status"]=="done":
                raise ValueError("原版本任务不可续传")
            frozen=json.loads(job["params"])
            target=frozen["edition"]
            if target["doc_uuid"]!=doc["uuid"] or args.get("remoteConfirmed") is not True:
                raise ValueError("请确认原版本及远端模型调用")
            op=job["kind"].split("-")[1];snapshot=frozen["model_business"]
            editions.version_row(conn,did,target["version_uuid"])
        else:
            snapshot=service._processing("profile",args["processing"],roles=["vision" if op=="ocr" else "embedding"])
            role="parser" if op=="ocr" else "embedding"
            if not snapshot or not snapshot.get("services",{}).get(role):raise ValueError("请选择并授权所需模型服务")
            target={"doc_id":did,"doc_uuid":doc["uuid"]}
            if op=="ocr":
                file=conn.execute("SELECT * FROM files WHERE id=? AND document_id=?",(args["fileId"],did)).fetchone()
                if not file or file["file_ext"].lower() not in {".pdf",".jpg",".jpeg",".png",".tif",".tiff"}:
                    raise ValueError("请选择本篇文献的扫描原件")
                path=library_file(root,file["file_path"])
                if sha256_of(path)!=file["content_hash"]:raise ValueError("原件摘要不符")
                pages=sorted(page_range(snapshot["config"]["parser"].get("page_range"),physical_page_count(path)))
                if not pages:raise ValueError("OCR 物理页范围为空")
                target.update(file_id=file["id"],digest=file["content_hash"],physical_pages=pages)
            else:
                v=editions.version_row(conn,did,args["version"])
                if not v["is_adopted"]:raise ValueError("请选择当前已采用版本进行向量化")
                target["version_uuid"]=v["version_uuid"]
    state={}
    def accepted(task_id):
        with library_lock(root),closing(connect(root/LIB_DB_NAME)) as conn,conn:
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute("SELECT 1 FROM documents WHERE id=? AND uuid=?",(did,doc["uuid"])).fetchone():
                raise ValueError("受理目标已改变")
            if op=="ocr" and not resume:
                target["version_uuid"]=edition_sources.prepare_ocr(conn,did,file,target["physical_pages"],
                    args.get("name") or "OCR "+snapshot["services"]["parser"]["model"],snapshot["services"]["parser"]["model"])
            if op=="embed":
                bind_index(conn,snapshot)
            params={"edition":target,"model_business":snapshot,"parent_job_id":args.get("jobId"),"doc_ids":[did]}
            jid=conn.execute("INSERT INTO jobs(kind,status,engine,params) VALUES(?,'pending','model-services-v3',?)",
                             ("edition-"+op,json.dumps(params,ensure_ascii=False))).lastrowid
            result={"task_id":task_id,"job_id":jid,"versionUuid":target["version_uuid"]}
            conn.execute("INSERT INTO edition_receipts VALUES(?,?,?,?)",(key,digest,did,json.dumps(result)))
            state.update(result)
            return {"job_id":jid}
    def run(progress,cancel):
        job_id=state["job_id"]
        with access(root):
            start_accepted_job(root,job_id)
            try:
                if op=="ocr":
                    engine=BusinessParser(root,snapshot,job_id=job_id,allowed_hashes=[target["digest"]],control=lambda:not cancel.is_set())
                    try:
                        result=edition_sources.run_ocr(root,target,engine,job_id=job_id,cancel=cancel.is_set,
                                  progress=lambda n,total:progress.update(completed=n,total=total,message="正在保存 OCR 来源页"))
                    finally:engine.close()
                else:
                    embedder=make_embedder(snapshot)
                    try:result=embed_missing(root,embedder,doc_ids=[did],version_uuid=target["version_uuid"],job_id=job_id,should_cancel=cancel.is_set)
                    finally:embedder.close()
                status="cancelled" if cancel.is_set() else "partial" if result.get("failed_chunks") or result.get("failed_stages") else "done"
                finish_job(root,job_id,status)
                return result | {"versionUuid":target["version_uuid"]}
            except BaseException as exc:
                finish_job(root,job_id,"cancelled" if cancel.is_set() else "failed",str(exc)[:400])
                raise
    service.tasks.start_operation("edition-"+op,run,on_accept=accepted,generation=generation,title="版本 OCR" if op=="ocr" else "版本向量化")
    return state
