from contextlib import closing
import hashlib
import os
import sqlite3
import time

import pytest

from gui.desktop_service import DesktopService
from gui.library_maintenance import action
from gui.tasks import TaskManager
from src import repo
from src.db import LIB_DB_NAME, connect, init_library
from src.library_archive import read_archive, write_archive
from src.library_lifecycle import _members, execute,preview
from src.maintenance_gate import journal_path


def run(kind, source, destination, **args):
    data,_=preview(kind,source,{"destination":str(destination),**args})
    return execute(kind,source,data,check=lambda:None,committing=lambda:None)


@pytest.fixture
def library(tmp_path):
    path=tmp_path/"资料"
    conn,_=init_library(path)
    with closing(conn),conn:
        did=repo.create_document(conn,"样本")
        for filename,content in (("a.txt",b"real bytes"),("orphan.txt",b"not filed")):
            (path/"storage"/"originals"/filename).write_bytes(content)
        repo.add_file(conn,did,"original","storage/originals/a.txt",".txt",hashlib.sha256(b"real bytes").hexdigest())
        (path/"consume"/"waiting.txt").write_text("待整理",encoding="utf-8")
        conn.execute("""INSERT INTO zotero_links(document_uuid,instance_id,library_type,item_key,item_type,last_snapshot_json)
            SELECT uuid,'synthetic','user','ABC123','book','{}' FROM documents WHERE id=?""",(did,))
    (path/"config.toml").write_text('[llm]\napi_key="synthetic-key"\n',encoding="utf-8")
    return path


def test_copy_preserves_addresses_and_clears_credentials_and_zotero(library,tmp_path):
    target=tmp_path/"副本"
    result=run("copy",library,target)
    with closing(connect(library/LIB_DB_NAME)) as original,closing(connect(target/LIB_DB_NAME)) as clone:
        assert result["libraryUuid"]!=original.execute("SELECT library_uuid FROM library_identity").fetchone()[0]
        assert clone.execute("SELECT uuid FROM documents").fetchone()[0]==original.execute("SELECT uuid FROM documents").fetchone()[0]
        assert clone.execute("SELECT count(*) FROM zotero_links").fetchone()[0]==0
        assert original.execute("SELECT count(*) FROM zotero_links").fetchone()[0]==1
        assert not clone.execute("PRAGMA foreign_key_check").fetchall()
    assert (target/"storage/originals/a.txt").read_bytes()==b"real bytes"
    assert not (target/"storage/originals/orphan.txt").exists()
    assert not (target/"consume/waiting.txt").exists()
    assert "synthetic-key" not in (target/"config.toml").read_text(encoding="utf-8")


def test_migration_keeps_nonindexed_files_and_original_uuid(library,tmp_path):
    with closing(connect(library/LIB_DB_NAME)) as conn:
        uid=conn.execute("SELECT library_uuid FROM library_identity").fetchone()[0]
    with pytest.raises(ValueError,match="重叠"):
        preview("copy",library,{"destination":str(library/"nested")})
    dest=tmp_path/"新位置"
    moved=run("migrate",library,dest)
    assert not library.exists() and moved["residue"] is None and not journal_path(library).exists()
    assert (dest/"consume/waiting.txt").read_text(encoding="utf-8")=="待整理"
    assert (dest/"storage/originals/orphan.txt").is_file()
    with closing(connect(dest/LIB_DB_NAME)) as conn:
        assert conn.execute("SELECT library_uuid FROM library_identity").fetchone()[0]==uid


@pytest.mark.skipif(os.name!="nt",reason="Windows native AES-GCM")
def test_encrypted_frames_and_corrupt_recovery(library,tmp_path):
    identity=lambda k,**options:k  # Isolate native encryption from the sandbox's DPAPI profile.
    output=tmp_path/"synthetic.slarchive"
    members=_members(library,lambda:None)
    write_archive(library,output,members,key_provider=identity)
    assert b"synthetic-key" not in output.read_bytes()
    restored=tmp_path/"stage"
    restored.mkdir()
    found=read_archive(output,restored,key_provider=identity)
    assert found["storage/originals/a.txt"]==hashlib.sha256(b"real bytes").hexdigest()
    assert (restored/"consume/waiting.txt").read_text(encoding="utf-8")=="待整理"
    damaged=tmp_path/"damaged.slarchive"
    data=bytearray(output.read_bytes())
    data[len(data)//2]^=1
    damaged.write_bytes(data)
    with pytest.raises(ValueError):read_archive(damaged,key_provider=identity)
    damaged.write_bytes(output.read_bytes()[:-17])
    with pytest.raises(ValueError):read_archive(damaged,key_provider=identity)


def _await(service,response):
    deadline=time.monotonic()+20
    while service.tasks.active and time.monotonic()<deadline:
        time.sleep(.01)
    task=service.tasks.get(response["task_id"])
    assert task.state=="done",task.error
    return task.result


def test_desktop_snapshot_review_and_restore_from_welcome(library,tmp_path):
    svc=DesktopService(TaskManager())
    svc.open(str(library))
    current=svc.generation
    task=action(svc,current,"doctor",{"deep":False})
    assert _await(svc,task)["report"]["ok"]
    snap=_await(svc,action(svc,current,"backup",{"note":"人工复核"}))["snapshot"]
    assert action(svc,current,"list",{})["snapshots"][0]["note"]=="人工复核"
    welcome=DesktopService(TaskManager())
    generation=welcome.generation
    room=tmp_path/"恢复"
    prepared=_await(welcome,action(welcome,generation,"prepare-restore",{"snapshot":snap,"target":str(room)}))
    assert prepared["validation"]["valid"] and prepared["targetKind"]=="new"
    with pytest.raises(ValueError):
        action(welcome,generation,"confirm",{"token":prepared["token"],"confirmed":False})
    restored=_await(welcome,action(welcome,generation,"confirm",{"token":prepared["token"],"confirmed":True}))
    assert restored["library"]["mode"]=="ready" and welcome.root==room
    assert restored["library"]["generation"]!=generation


@pytest.mark.skipif(os.name!="nt" or os.environ.get("SK_VERIFY_NATIVE_ARCHIVE")!="1",
                    reason="Run separately with a Windows user profile that can use DPAPI")
def test_same_user_can_restore_deleted_library_from_native_archive(library,tmp_path):
    backup_folder=library/"backups"
    backup_folder.mkdir()
    (backup_folder/"old.zip").write_bytes(b"older user archive")
    archive=tmp_path/"本机保险箱.slarchive"
    deletion=run("delete",library,archive)
    assert deletion["residue"] is None and not library.exists()
    restored=tmp_path/"撤销删除"
    result=run("restore-archive",None,restored,archive=str(archive))
    assert result["path"]==str(restored)
    assert (restored/"backups/old.zip").read_bytes()==b"older user archive"
    assert (restored/"consume/waiting.txt").read_text(encoding="utf-8")=="待整理"


def test_published_migration_never_reactivates_residual_source(library,tmp_path,monkeypatch):
    from pathlib import Path
    from src.library_lifecycle import resume_open
    from src.maintenance_gate import LibraryBusyError, access
    out=tmp_path/"已迁移"
    rename=Path.rename
    def simulate_sharing_violation(self,destination):
        if self==library and destination.name.startswith(".shiliao-remove-"):
            raise PermissionError("合成源目录仍由其他程序占用")
        return rename(self,destination)
    monkeypatch.setattr(Path,"rename",simulate_sharing_violation)
    result=run("migrate",library,out)
    assert result["path"]==str(out) and result["residue"]==str(library)
    with pytest.raises(LibraryBusyError):
        with access(library):pass
    path,warning=resume_open(library)
    assert path==out and str(library) in warning
