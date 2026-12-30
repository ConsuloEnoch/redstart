from contextlib import closing
import hashlib
import json
import time

from openpyxl import Workbook
import pytest

from gui.catalogue_admin import action
from gui.desktop_service import DesktopService
from gui.tasks import TaskManager
from src import catalogue_exchange, archive_catalogue, repo, editions
from src.bulk_ingest import bulk_ingest
from src.catalogue_tables import read_table
from src.db import LIB_DB_NAME, connect
from src.search import search_total


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    svc = DesktopService(TaskManager())
    svc.create(str(tmp_path), "合成文库")
    return svc


def call(svc, op, **args):
    return action(svc, svc.generation, op, args)


def run(svc, op, **args):
    response = call(svc, op, **args)
    deadline = time.monotonic() + 15
    while svc.tasks.active and time.monotonic() < deadline:
        time.sleep(.01)
    result = svc.tasks.get(response["task_id"])
    assert result.state == "done", result.error
    return result.result


def sheet(path, lines):
    wb = Workbook()
    for row in lines:
        wb.active.append(row)
    wb.active["A2"].number_format = "000"
    wb.save(path)
    return str(path)


def test_cross_sheet_labels_conflicts_and_idempotent_archive(desk, tmp_path):
    cols = ["档号", "全宗", "题名", "目录号", "案卷", "收件人", "规范日期"]
    rows = [[1,"一全宗","同名公文","二","卷一","合成接收方","1933-01"],[2,"二全宗","同名公文","二","卷二","乙","1934"]]
    a = sheet(tmp_path / "one.xlsx", [cols, *rows, ["003","乙","冲突","一","卷三"], ["004","乙","单边","二"]])
    b = sheet(tmp_path / "two.xlsx", [cols, *rows, ["003","乙","冲突的改名","一","卷三"]])
    ticket = run(desk, "table-select", paths=[a,b])
    preview = run(desk, "table-review", handle=ticket["handle"], mappings=[{}, {}])
    assert preview["counts"] == {"add": 2, "conflict": 1, "unmatched": 1}
    assert desk.snapshot()["counts"]["documents"] == 0
    args = dict(handle=ticket["handle"], token=preview["token"])
    assert call(desk, "table-page", status="unmatched", **args)["total"] == 1
    with pytest.raises(ValueError):
        call(desk, "table-apply", **args)
    assert run(desk, "table-apply", confirmed=True, **args)["written"] == 2
    with pytest.raises(ValueError):
        call(desk, "table-apply", confirmed=True, **args)
    assert desk.snapshot()["counts"]["documents"] == 2
    view = call(desk, "archive-browse", trail=[])
    assert sorted(row["count"] for row in view["rows"]) == [1,1]
    rows = call(desk, "archive-browse", trail=["一全宗","二","卷一"])["rows"]
    assert len(rows) == 1 and rows[0]["identifier"] == "001" and not rows[0]["originals"]
    assert call(desk, "archive-browse", keyword="同名")["rows"][1]["title"] == "同名公文"
    again = run(desk, "table-select", paths=[a,b])
    check = run(desk, "table-review", handle=again["handle"], mappings=[{}, {}])
    assert check["counts"] == {"same": 2, "conflict": 1, "unmatched": 1}


def test_review_changes_unpaired_and_file_identity(desk, tmp_path):
    doc = call(desk,"create",requestId="entry-one",metadata={"title":"原题","identifier":"R1"})
    with closing(connect(desk.root / LIB_DB_NAME)) as c, c:
        digest = "d"*64
        repo.add_file(c,doc["id"],"body","storage/originals/missing.txt",".txt",digest)
    rows = [{"外部标识":digest,"出版地":"北京"}, {"档号":"其他","题名":"未记录","原件摘要":"e"*64}]
    file = tmp_path / "other.json"
    file.write_text(json.dumps(rows),encoding="utf8")
    mapping = [{"外部标识":"sha256"}]
    with closing(connect(desk.root / LIB_DB_NAME)) as c:
        plan = catalogue_exchange.compare(c,[file],mapping)
    assert plan["counts"] == {"fill":1,"unmatched":1}
    with closing(connect(desk.root / LIB_DB_NAME)) as c,c:
        repo.apply_meta(c,doc["id"],{"pub_place":"天津"},"manual")
    with pytest.raises(ValueError,match="变化"):
        catalogue_exchange.apply(desk.root,[file],mapping,plan["signature"])
    assert call(desk,"read",id=doc["id"])["metadata"]["pub_place"]=="天津"
    old=run(desk,"table-select",paths=[file])
    file.write_text('[{"题名":"更改"}]',encoding="utf8")
    with pytest.raises(AssertionError,match="变化"):
        run(desk,"table-review",handle=old["handle"],mappings=mapping)


def test_one_item_two_different_origins_reopen_and_export(desk):
    with closing(connect(desk.root / LIB_DB_NAME)) as c,c:
        doc = repo.create_document(c, "合成抄件")
        editions.new_manual(c,doc,"采用版",[{"text":"甲"},{"text":"乙"}])
        uid = c.execute("SELECT uuid FROM documents WHERE id=?",(doc,)).fetchone()[0]
        for n in range(2):
            rel=f"storage/originals/source-{n}.txt"
            data=f"文本{n}\f原件第二页".encode()
            (desk.root/rel).write_bytes(data)
            repo.add_file(c,doc,"comparison",rel,".txt",hashlib.sha256(data).hexdigest())
    ref=dict(id=doc,uuid=uid)
    item=call(desk,"archive-detail",**ref)["item"]
    entry=call(desk,"archive-levels",**ref,signature=item["signature"],levels=["甲全宗","一目录","一卷","001"])
    with pytest.raises(ValueError,match="变化"):
        call(desk,"archive-levels",**ref,signature=item["signature"],levels=["","","",""])
    sources=call(desk,"archive-detail",**ref)["sources"]
    assert len(sources) == 2
    for i, file in enumerate(sources):
        call(desk,"archive-link",**ref,signature=entry["signature"],fileId=file["fileId"],hash=file["hash"],
             page=1,physical=i+1,basis=("摘录","补录")[i])
    reopened=DesktopService(TaskManager())
    reopened.open(str(desk.root))
    rows=call(reopened,"archive-detail",**ref)["sources"]
    assert [(r["page"],r["physical"],r["basis"]) for r in rows]==[(1,1,"archive:摘录"),(1,2,"archive:补录")]
    assert call(reopened,"archive-browse",trail=[])["rows"]==[dict(label="甲全宗",count=1)]
    with closing(connect(desk.root/LIB_DB_NAME)) as c:
        links=json.loads(archive_catalogue.export_links(c,[doc])[doc])
    assert [item["source_page"] for item in links]==[1,2]
    with pytest.raises(ValueError,match="超出"):
        call(reopened,"archive-link",**ref,signature=entry["signature"],fileId=rows[0]["fileId"],
             hash=rows[0]["hash"],page=1,physical=3,basis="摘录")
    (desk.root/"storage/originals/source-0.txt").unlink()
    assert call(reopened,"archive-detail",**ref)["sources"][0]["missing"]
    (desk.root/"storage/originals/source-1.txt").write_text("已更改",encoding="utf8")
    with pytest.raises(ValueError,match="内容已变化"):
        call(reopened,"archive-link",**ref,signature=entry["signature"],fileId=rows[1]["fileId"],
             hash=rows[1]["hash"],page=1,physical=1,basis="摘录")


def test_markdown_fields_not_in_body_original_untouched(desk, tmp_path):
    path = tmp_path / "record.md"
    text = "---\n全宗: 专属全宗关键词\n题名: 抄录\n档号: 001\n标签: [纸本, 原件]\n---\n正文唯一检索词"
    path.write_text(text,encoding="utf8")
    before = path.read_bytes()
    assert bulk_ingest(desk.root,path,workers=1)["docs_inserted"]==1
    assert not search_total(desk.root,"专属全宗关键词") and search_total(desk.root,"正文唯一检索词")==1
    with closing(connect(desk.root / LIB_DB_NAME)) as c:
        assert tuple(c.execute("SELECT title,identifier,source_collection FROM documents").fetchone())==("抄录","001","专属全宗关键词")
        stored=c.execute("SELECT file_path FROM files").fetchone()[0]
    assert (desk.root/stored).read_bytes()==before


def test_reject_formula_duplicate_header_and_aliases(tmp_path):
    xlsx=sheet(tmp_path/"formulas.xlsx",[["档号","题名"],["X","=1+2"]])
    with pytest.raises(ValueError,match="公式"):
        read_table(xlsx)
    dup=tmp_path/"dup.csv"
    dup.write_text("档号,档号\nX,Y",encoding="utf8")
    with pytest.raises(ValueError,match="表头"):
        read_table(dup)
    alias=tmp_path/"alias.yaml"
    alias.write_text("a: &a nested\nb: *a",encoding="utf8")
    with pytest.raises(ValueError,match="引用"):
        read_table(alias)
    sidecar=tmp_path/"same.json"
    sidecar.write_text('{"档号":"A1","档号":"A2"}',encoding="utf8")
    with pytest.raises(ValueError,match="同名"):
        read_table(sidecar)
