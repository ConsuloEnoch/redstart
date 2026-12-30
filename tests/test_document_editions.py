from contextlib import closing
import hashlib

import pytest

from gui import edition_admin
from gui.desktop_service import DesktopService
from gui.tasks import TaskManager
from src import edition_history, edition_sources, editions, reader, repo
from src.chunk_index import coverage, embed_missing
from src.db import LIB_DB_NAME, connect
from src.ingest import sha256_of
from src.model_access.contracts import ParseResult


@pytest.fixture
def project(tmp_path):
    service=DesktopService(TaskManager())
    service.create(str(tmp_path),"版本验证")
    with closing(connect(service.root/LIB_DB_NAME)) as conn,conn:
        did=repo.create_document(conn,"测试文献")
        doc=dict(repo.get_document(conn,did))
    return service,doc


def command(service,doc,op,**args):
    return edition_admin.action(service,service.generation,op,{"id":doc["id"],"uuid":doc["uuid"],**args})


def test_independent_ocr_pages_do_not_create_cross_version_match(project,tmp_path):
    svc,doc=project
    manual=command(svc,doc,"manual",name="手录稿",requestId="manual-v1",pages=[
        {"text":"原页一","label":"原1"},{"text":"原页二","label":"原2"}])["versionUuid"]
    source=tmp_path/"扫描.png";source.write_bytes(b"synthetic bytes; a file-backed mock parser reads it")
    attached=command(svc,doc,"attach",path=str(source))
    target={"file_id":attached["file_id"],"doc_id":doc["id"],"doc_uuid":doc["uuid"],
            "digest":sha256_of(source),"physical_pages":[1,2,3]}
    class Parser:
        def __init__(self,name):self.name=name
        def ocr_file_page(self,_path,n):
            return ParseResult(("金属" if self.name=="甲" else "木头") if n==1 else
                               "共同第二页" if n==2 else "地方教育 地方教育")
    keys=[]
    for name in ("甲","乙"):
        with closing(connect(svc.root/LIB_DB_NAME)) as c,c:
            row=c.execute("SELECT * FROM files WHERE id=?",(target["file_id"],)).fetchone()
            key=edition_sources.prepare_ocr(c,doc["id"],row,target["physical_pages"],name,name)
        assert edition_sources.run_ocr(svc.root,target|{"version_uuid":key},Parser(name))["processed"]==3
        keys.append(key)
    cond={"keyword":"地方教育","textSource":"ocr"}
    result=svc.catalogue(svc.generation,cond,sort="occurrences",descending=True)
    assert result["total"]==1
    row=result["rows"][0]
    assert (row["highestPages"],row["highestOccurrences"])==(1,2)
    assert {(h["version"],h["hitPages"],h["count"]) for h in row["versionHits"]}=={(key,1,2) for key in keys}
    assert svc.catalogue(svc.generation,{"keyword":"金属 AND 木头","textSource":"ocr"})["total"]==0
    assert svc.catalogue(svc.generation,{"keyword":"地方教育"})["total"]==0
    first=command(svc,doc,"pages",version=manual)["rows"][0]
    for h in result["rows"][0]["versionHits"]:
        q=command(svc,doc,"read",version=h["version"],page=h["firstPage"],revision=h["revision"])
        assert q["source"]["source_page_no"]==3 and q["links"]==[]
        command(svc,doc,"mark",requestId="mark-"+h["version"],version=h["version"],page=q["pageUuid"],expected=q["head"],
                annotation={"kind":"note","note":"版本独立","ranges":[{"start":0,"end":4}]})
    scan=command(svc,doc,"pages",version=keys[0])["rows"][0]
    command(svc,doc,"link",requestId="test-link",version=manual,page=first["pageUuid"],expected=first["head"],
            otherVersion=keys[0],otherPage=scan["pageUuid"])
    assert command(svc,doc,"read",version=manual,page=first["pageUuid"])["links"][0]["versionUuid"]==keys[0]
    def check_scope(expected, count):
        from gui.recoverable_tasks import _page_scope
        from src.business_pipeline import ocr_page_locations
        with closing(connect(svc.root / LIB_DB_NAME)) as conn, conn:
            repo.update_document_status(conn, doc["id"])
            assert repo.get_document(conn, doc["id"])["page_count"] == count
            rows, _ = repo.list_documents(conn)
            assert rows[0]["pages_done"] == count
            assert len(repo.missing_vector_pages(conn, "unused")) == count
            locations = ocr_page_locations(conn, target["file_id"])
            assert len(locations) == expected
            wanted, done, missing = _page_scope(conn, [target["digest"]], {"config":{"parser":{"enabled":False}}})
            assert len(wanted[target["digest"]]) == len(done) == expected
            assert missing == 0
    check_scope(0, 2)
    command(svc,doc,"adopt",requestId="new-adopt",version=keys[0],expected=manual)
    assert svc.catalogue(svc.generation,{"keyword":"地方教育"})["totalHits"]==1
    check_scope(3, 3)


def test_split_retains_original_revision_and_anchor(project):
    svc,doc=project
    made=command(svc,doc,"manual",name="稿本",requestId="manual-v1",pages=[
        {"text":"甲𠮷右侧","label":"扉页"},{"text":"后面","label":"2"}])
    vid=made["versionUuid"]
    old,next_page=command(svc,doc,"pages",version=vid)["rows"]
    for i,start,end in [(1,2,4),(2,1,3)]:
        command(svc,doc,"mark",requestId=f"remark-{i}",version=vid,page=old["pageUuid"],expected=old["head"],
                annotation={"id":f"mark{i}","kind":"note","ranges":[{"start":start,"end":end}]})
    split=command(svc,doc,"split",requestId="split-page-1",version=vid,page=old["pageUuid"],expected=old["head"],offset=2)
    left=command(svc,doc,"read",version=vid,page=old["pageUuid"])
    right=command(svc,doc,"read",version=vid,page=split["rightPage"])
    shifted=command(svc,doc,"read",version=vid,page=next_page["pageUuid"])
    assert {m["id"] for m in left["notes"]}=={"mark2"}
    assert next(m for m in left["notes"] if m["id"]=="mark2")["status"]=="needs_review"
    assert right["notes"][0]["id"]=="mark1" and right["notes"][0]["ranges"]==[{"start":0,"end":2}]
    assert shifted["pageNo"]==3 and shifted["label"]=="2"
    history=command(svc,doc,"read",version=vid,page=old["pageUuid"],revision=old["head"])
    assert history["text"]=="甲𠮷右侧"
    assert len(history["notes"])==2
    with closing(connect(svc.root/LIB_DB_NAME)) as conn:
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_long_revisions_reuse_blocks(project):
    svc,doc=project
    original="".join(f"第{i:08d}段旧史料。\n" for i in range(100000))
    with closing(connect(svc.root/LIB_DB_NAME)) as c,c:
        vid=editions._new_version(c,doc["id"],"manual","长稿")
        pid=c.execute("INSERT INTO pages(document_id,version_id,page_no) VALUES(?,?,1)",(doc["id"],vid)).lastrowid
        first=edition_history.append(c,pid,original)
        second=edition_history.append(c,pid,original[:900000]+"新"+original[900001:])
        shared=c.execute("SELECT count(*) FROM edition_parts a JOIN edition_parts b ON a.hash=b.hash WHERE a.revision_id=? AND b.revision_id=?",(first,second)).fetchone()[0]
        assert shared>1
        row=c.execute("SELECT * FROM pages WHERE id=?",(pid,)).fetchone()
        excerpt=edition_history.read(c,row,first,899998,10)
        assert excerpt["text"]==original[899998:900008]
        assert excerpt["contentHash"]==hashlib.sha256(original.encode()).hexdigest()


def test_fileless_adopted_text_builds_vectors(project):
    svc,doc=project
    ver=command(svc,doc,"manual",name="手录稿",requestId="manual-v1",pages=[{"text":"上海交通站。"},{"text":"南京铁路局。"}])["versionUuid"]
    class Fake:
        business={"text_chunking":{"size":80,"overlap":0}}
        document_budget=800
        service={"capabilities":{}}
        dim=2
        name="mock-edition-vector"
        batch=16
        def set_cancel(self,_callback):pass
        def embed_passages(self,texts):return [[1.0,0.0] for _ in texts]
    result=embed_missing(svc.root,Fake(),doc_ids=[doc["id"]],version_uuid=ver)
    assert result["embedded"]>0
    with closing(connect(svc.root/LIB_DB_NAME)) as c:
        state=coverage(c,Fake.name)
        assert len(state["page_coverage"])==2
        saved=c.execute("SELECT version_id,source_file_id FROM text_chunk_sets").fetchone()
        assert saved["version_id"] and saved["source_file_id"] is None
