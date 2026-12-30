import csv
import time
from contextlib import closing

import pytest

from gui.catalogue_admin import action, csv_text
from gui.desktop_service import DesktopService
from gui.tasks import TaskManager
from src.catalogue_fields import date_value, number_value
from src.db import connect, LIB_DB_NAME


@pytest.fixture
def desktop(tmp_path):
    svc=DesktopService(TaskManager())
    svc.create(str(tmp_path),"合成编目")
    return svc


def call(svc, op, **args):
    return action(svc,svc.generation,op,args)


def test_manual_creation_edit_and_receipts(desktop):
    payload=dict(requestId="manual-request-1",metadata={"title":"同题","identifier":"0031"},values={})
    result=call(desktop,"create",**payload)
    assert call(desktop,"create",**payload)==result
    other=call(desktop,"create",**(payload|{"requestId":"manual-request-2"}))
    assert result["uuid"]!=other["uuid"]
    assert desktop.catalogue_records(desktop.generation,[result["id"]])["rows"][0]["entryOrigin"]=="manual"
    with pytest.raises(ValueError):
        call(desktop,"create",**(payload|{"metadata":{"title":"其他"}}))
    with pytest.raises(ValueError):
        call(desktop,"create",**(payload|{"requestId":"bad-request-1","values":{"missing":"v"}}))
    with closing(connect(desktop.root/LIB_DB_NAME)) as db:
        assert tuple(db.execute("SELECT (SELECT COUNT(*) FROM documents),(SELECT COUNT(*) FROM pages),(SELECT COUNT(*) FROM files),(SELECT COUNT(*) FROM jobs)").fetchone())==(2,0,0,0)
    entry=call(desktop,"read",id=result["id"])
    call(desktop,"edit",id=result["id"],uuid=result["uuid"],expected=entry["version"],metadata={"title":"新题"})
    with pytest.raises(ValueError):
        call(desktop,"edit",id=result["id"],uuid=result["uuid"],expected=entry["version"],metadata={"title":"过期"})


def test_types_filters_sort_and_field_delete(desktop):
    ids={}
    for kind in ("number","date","text","choice"):
        ids[kind]=call(desktop,"field-save",name=kind,kind=kind,options=[{"name":"已核"}] if kind=="choice" else [])["id"]
    schema=call(desktop,"fields")["fields"]
    choice=next(f for f in schema if f["id"]==ids["choice"])
    oid=choice["options"][0]["id"]
    for i, number in enumerate(("9"*38,"-0.000000000001","-2")):
        call(desktop,"create",requestId=f"request-{i}",metadata={"title":f"史料{i}"},values={ids["number"]:number,ids["date"]:["前221","410-02","1949-10-01"][i],
             ids["text"]:"考证"+str(i),ids["choice"]:oid})
    result=desktop.catalogue(desktop.generation,{},sort="custom."+ids["number"])
    assert result["ids"]==[3,2,1]
    assert result["rows"][0]["customValues"][ids["choice"]]["display"]=="已核"
    conditions=[{"fieldId":ids["number"],"op":"range","min":"-2","max":"0"},{"fieldId":ids["date"],"op":"range","min":"400","max":"420"}]
    assert desktop.catalogue(desktop.generation,{"customConditions":conditions})["ids"]==[2]
    call(desktop,"field-save",**(choice|{"name":"核验","options":[choice["options"][0]|{"name":"已校"}]}))
    assert call(desktop,"read",id=1)["custom"][ids["choice"]]["display"]=="已校"
    entry=call(desktop,"read",id=1)
    preview=call(desktop,"field-preview",id=ids["number"])
    call(desktop,"edit",id=1,uuid=entry["uuid"],expected=entry["version"],metadata={},values={ids["number"]:"0"})
    with pytest.raises(ValueError,match="变化"):
        call(desktop,"field-delete",token=preview["token"],confirmed=True)
    preview=call(desktop,"field-preview",id=ids["number"])
    assert preview["affected"]==3
    assert call(desktop,"field-delete",token=preview["token"],confirmed=True)["recoveryDatabase"].endswith(".sqlite3")
    with pytest.raises(ValueError):
        desktop.catalogue(desktop.generation,{"customConditions":conditions})


def test_number_and_date_boundaries():
    assert number_value("-0.0000")==number_value("0")
    assert len(number_value("9"*38)[1])==24
    for bad in ("1e38","9"*39,"1.0000000000001"):
        with pytest.raises(ValueError):number_value(bad)
    assert date_value("前1")[2]+1==date_value("1")[1]
    assert date_value("1949年10月")[1:]==(date_value("1949-10-01")[1],date_value("1949-10-31")[1])
    with pytest.raises(ValueError):date_value("1900-02-29")


def test_export_all_rows_and_safe_text(desktop,tmp_path):
    with closing(connect(desktop.root/LIB_DB_NAME)) as conn, conn:
        conn.executemany("INSERT INTO documents(title,identifier) VALUES(?,?)", [("史料,样本 "+str(n),"0012") for n in range(104)])
        conn.execute("UPDATE documents SET title='=sample' WHERE id=1")
    output=tmp_path/"目录.csv"
    task=call(desktop,"export",scope="filtered",query={},ids=None,sort="id",columns=["id","title","identifier"],destination=str(output),destinationIdentity=None)
    deadline=time.monotonic()+10
    while desktop.tasks.active and time.monotonic()<deadline:
        time.sleep(.01)
    state=desktop.tasks.get(task["task_id"])
    assert state.state=="done",state.error
    with output.open(encoding="utf-8-sig",newline="") as stream: rows=list(csv.reader(stream))
    assert len(rows)==105 and rows[1]==["1","'=sample","0012"] and rows[-1][1]=="史料,样本 103"
    assert csv_text("- 123 -")=="- 123 -" and csv_text("-4",numeric=True)=="-4"
