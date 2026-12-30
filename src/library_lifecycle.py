"""Folder-level maintenance built around an outer gate and verified staging."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import stat
import tempfile

from .db import LIB_DB_NAME, connect
from .library_archive import available as archive_available, read_archive, write_archive
from .library_inspection import library_file, readonly_database, safe_relative, target_kind, validate_schema
from .library_lock import library_lock
from .maintenance_gate import access, disjoint, is_reparse, journal_path
from .snapshot_restore import _checkpoint, write_record
from .snapshot_verify import SECRET_PATHS
from .vector_acceleration import INDEX_DIR, is_index_file


_INTERNAL = {".shiliao.lock",".shiliao-source-locks",LIB_DB_NAME+"-wal",LIB_DB_NAME+"-shm"}
_DELETE_TEMP_PREFIX = ".shiliao-remove-"


@dataclass(frozen=True)
class Member:
    name: str
    directory: bool
    size: int
    mtime: int


def _members(root, check):
    entries = []
    def walk(parent):
        for path in sorted(parent.iterdir(), key=lambda p:p.name.casefold()):
            check()
            rel=path.relative_to(root)
            if len(rel.parts)==1 and path.name in _INTERNAL:
                continue
            safe_relative(rel.as_posix())
            st=path.lstat()
            if is_reparse(path) or not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
                raise ValueError(f"目录内有无法安全处理的文件或重解析点：{rel}")
            if len(rel.parts) == 2 and rel.parts[0] == INDEX_DIR and is_index_file(path):
                continue  # Derived data only. Preserve the directory and every unrelated file.
            folder=stat.S_ISDIR(st.st_mode)
            entries.append(Member(rel.as_posix(),folder,0 if folder else st.st_size,0 if folder else st.st_mtime_ns))
            if folder:
                walk(path)
    walk(root)
    if len({x.name.casefold() for x in entries})!=len(entries):
        raise ValueError("目录内存在 Windows 无法区分的重名文件")
    return entries


def _tree_signature(entries):
    fingerprint = hashlib.sha256()
    for item in entries:
        fingerprint.update(json.dumps([item.name,item.directory,item.size,item.mtime],ensure_ascii=False).encode("utf-8"))
        fingerprint.update(b"\n")
    return fingerprint.hexdigest()


def _file_identity(path):
    st=path.stat()
    return [st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns]


def _free(destination, size):
    margin=max(256<<20,(size+19)//20)
    if shutil.disk_usage(destination.parent).free<size+margin:
        raise OSError("目标盘剩余空间不足，需同时容纳临时产物和安全余量")


def _identity(root):
    with readonly_database(root) as conn:
        validate_schema(conn)
        row=conn.execute("SELECT library_uuid FROM library_identity WHERE singleton=1").fetchone()
        if not row:
            raise ValueError("资料库没有稳定身份")
        return row[0]


def _paths(source, destination, directory):
    dest=Path(destination)
    if not dest.is_absolute() or dest.is_symlink() or (dest.exists() and is_reparse(dest)):
        raise ValueError("目标路径无效")
    safe_relative(dest.name)
    if not dest.parent.is_dir():
        raise ValueError("请选择已存在的目标父目录")
    dest=dest.parent.resolve(strict=True)/dest.name
    if source is not None:
        disjoint(source,dest)
    if directory:
        dest_id=target_kind(dest)
        if dest_id[0] not in {"empty","new"}:
            raise ValueError("请选新目录或空目录")
    else:
        if dest.suffix.lower()!=".slarchive" or dest.exists():
            raise ValueError("请为本机归档选择新的 .slarchive 文件名")
        dest_id=("new-file",)
    return dest,dest_id,_file_identity(dest.parent)[:2]


def preview(operation, source, args, *, check=lambda:None):
    if operation not in {"migrate","copy","delete","restore-archive"}:
        raise ValueError("维护操作无效")
    if operation in {"delete","restore-archive"} and not archive_available():
        raise ValueError("本机可撤销删除归档需要 Windows")
    if operation!="restore-archive" and source is None:
        raise ValueError("请先打开来源库")
    # Restore may switch away from an open library but publishes to another path.
    out, dest_id, parent = _paths(source,args["destination"],operation!="delete")
    body={"destination":out,"destinationIdentity":dest_id,"parent":parent}
    public={"kind":operation,"destination":str(out)}
    if operation=="restore-archive":
        archive=Path(args["archive"])
        if not archive.is_absolute() or not archive.is_file() or is_reparse(archive):
            raise ValueError("请选择本机加密归档")
        if archive.exists() and archive.resolve().is_relative_to(out):
            raise ValueError("归档不能位于目标目录中")
        body.update(archive=archive,archiveIdentity=_file_identity(archive))
        public["archive"]=str(archive)
    else:
        with access(source):
            uid=_identity(source)
            tree=_members(source,check)
        total=sum(p.size for p in tree)
        if operation=="delete":
            _free(out,total+sum(len(p.name.encode("utf-8"))+256 for p in tree)+(total//(4<<20)+1)*40)
        body["uuid"]=uid
        body["sourceIdentity"]=_file_identity(source)[:2]
        body["treeSignature"]=_tree_signature(tree)
        public.update(source=str(source),name=source.name,bytes=total,backupBytes=sum(p.size for p in tree if Path(p.name).parts[0]=="backups"),
                      free=shutil.disk_usage(out.parent).free,entries=len(tree))
    return body,public


def _sha(path, check):
    with path.open("rb") as stream:
        digest=hashlib.sha256()
        for block in iter(lambda:stream.read(1<<20),b""):
            check()
            digest.update(block)
        return digest.hexdigest()


def _verify_tree(root, entries, digest, check):
    if _members(root,check)!=entries:
        raise ValueError("来源目录内容发生变化，请重新预检")
    for entry in entries:
        if not entry.directory and _sha(root/entry.name,check)!=digest.get(entry.name):
            raise ValueError(f"来源文件内容发生变化：{entry.name}")


def _copy_tree(source, dest, entries, check):
    digests={}
    for item in entries:
        check()
        target=dest/item.name
        if item.directory:
            target.mkdir(exist_ok=True)
            continue
        target.parent.mkdir(parents=True,exist_ok=True)
        digest=hashlib.sha256()
        with (source/item.name).open("rb") as src,target.open("xb") as out:
            for block in iter(lambda:src.read(1<<20),b""):
                check()
                out.write(block)
                digest.update(block)
            out.flush();os.fsync(out.fileno())
        if target.stat().st_size!=item.size or _sha(target,check)!=digest.hexdigest():
            raise ValueError(f"复制后的文件校验失败：{item.name}")
        shutil.copystat(source/item.name,target)
        digests[item.name]=digest.hexdigest()
    return digests


def _registered_files(conn, source):
    files={}
    for name,digest in conn.execute("SELECT file_path,content_hash FROM files"):
        path=library_file(source,name)
        if not path.is_file():
            raise ValueError(f"登记原件缺失：{name}")
        files[path.relative_to(source).as_posix()]=digest
    return files


def _prepare_copy(source, stage, check):
    with readonly_database(source) as original,closing(sqlite3.connect(stage/LIB_DB_NAME)) as target:
        original.backup(target,pages=256,progress=lambda *_:check())
        files=_registered_files(original,source)
    entries=[]
    for name in files:
        st=(source/name).stat()
        entries.append(Member(name,False,st.st_size,st.st_mtime_ns))
    digests=_copy_tree(source,stage,entries,check)
    if digests!=files:
        raise ValueError("副本原件和入库摘要不一致")
    (stage/"storage"/"originals").mkdir(parents=True,exist_ok=True)
    for local in ("consume","failed"):
        (stage/local).mkdir()
    with closing(connect(stage/LIB_DB_NAME)) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE library_identity SET library_uuid=lower(hex(randomblob(16)))")
        conn.execute("UPDATE library_ingestion_defaults SET accepted_job_id=NULL")
        tables={row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for name in ("job_items","parse_requests","page_ocr_attempts","ingest_log","reader_commits","catalogue_create_receipts",
                     "edition_receipts","legacy_edition_jobs","zotero_links","zotero_write_log","jobs",
                     "vector_index_generation"):
            if name in tables:
                conn.execute(f"DELETE FROM {name}")
        if conn.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("独立副本外键校验失败")
        if conn.execute("""SELECT 1 FROM page_source_links l JOIN files f ON f.id=l.file_id
                        WHERE l.source_hash!=f.content_hash LIMIT 1""").fetchone():
            raise ValueError("副本的原件来源摘要不符")
    if (source/"config.toml").is_file() and not is_reparse(source/"config.toml"):
        from .backup import _redacted_config
        (stage/"config.toml").write_bytes(_redacted_config(source))


def _publish(stage, out, identity, parent):
    if target_kind(out)!=identity or _file_identity(out.parent)[:2]!=parent:
        raise ValueError("目标目录或父目录在确认后发生变化")
    remove = identity[0]=="empty"
    if remove:
        out.rmdir()
    try:
        stage.rename(out)
    except OSError:
        if remove and not out.exists():
            out.mkdir()
        raise


def _relocate_drafts(uid, old, new):
    from .reader_drafts import connection, store_path
    file = store_path(create=False)
    if not file.is_file():
        return
    with connection(file) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        for row in conn.execute("SELECT draft_id,metadata FROM staging").fetchall():
            meta=json.loads(row["metadata"])
            if meta.get("library_uuid")==uid and meta.get("library_path")==str(old):
                meta["library_path"]=str(new)
                conn.execute("UPDATE staging SET metadata=? WHERE draft_id=?",(json.dumps(meta,ensure_ascii=False),row["draft_id"]))
        conn.execute("UPDATE drafts SET library_path=? WHERE library_uuid=? AND library_path=?",(str(new),uid,str(old)))


def _retire(source, record, entries, digests):
    # Once the successor has been verified we first rename the old directory.
    # A sharing violation therefore leaves one untouched original directory.
    obsolete=source.parent/(_DELETE_TEMP_PREFIX+record["token"])
    current=journal_path(source)
    try:
        if _file_identity(source)[:2]!=record["sourceIdentity"]:
            raise OSError("来源目录身份改变")
        source.rename(obsolete)
    except OSError:
        return str(source)
    record["retired"]=str(obsolete)
    try:
        write_record(current,record)
        _verify_tree(obsolete,entries,digests,lambda:None)
        shutil.rmtree(obsolete)
    except (OSError,ValueError):
        return str(obsolete)
    current.unlink()
    return None


def _move(source, out, stage, entries, args, check, committing):
    digest=_copy_tree(source,stage,entries,check)
    _verify_tree(source,entries,digest,check)
    if _identity(stage)!=args["uuid"]:
        raise ValueError("迁移后的资料库身份有误")
    committing()
    marker=journal_path(source)
    rec={"operation":"migrate","target":str(out),"libraryUuid":args["uuid"],"stage":str(stage),
         "sourceIdentity":args["sourceIdentity"],"token":secrets.token_hex(16),"phase":"prepared"}
    write_record(marker,rec)
    try:
        _publish(stage,out,args["destinationIdentity"],args["parent"])
    except OSError:
        marker.unlink()
        raise
    except ValueError:
        marker.unlink()
        raise
    rec["phase"]="published"
    write_record(marker,rec)
    try:
        _relocate_drafts(args["uuid"],source,out)
    except (ValueError,OSError,sqlite3.Error) as exc:
        return {"path":str(out),"residue":str(source),"warning":"资料库已经迁移，正在等待重新关联草稿："+str(exc)}
    return {"path":str(out),"residue":_retire(source,rec,entries,digest)}


def _delete(source, out, entries, args, check, committing):
    size=sum(p.size for p in entries)
    _free(out,size+sum(len(p.name.encode("utf-8"))+256 for p in entries)+(size//(4<<20)+1)*40)
    partial=out.with_name("."+out.name+"."+secrets.token_hex(8)+".partial")
    try:
        write_archive(source,partial,entries,check=check)
        digests=read_archive(partial,check=check)
        _verify_tree(source,entries,digests,check)
        if _file_identity(out.parent)[:2]!=args["parent"]:
            raise ValueError("归档目录身份改变")
        check()
        if os.name=="nt":
            partial.rename(out)
        else:
            os.link(partial,out)
        committing()
        rec={"operation":"delete","archive":str(out),"sourceIdentity":args["sourceIdentity"],
             "token":secrets.token_hex(16),"phase":"archived"}
        write_record(journal_path(source),rec)
        return {"archive":str(out),"residue":_retire(source,rec,entries,digests)}
    finally:
        partial.unlink(missing_ok=True)


def execute(operation, source, args, *, check, committing):
    out=args["destination"]
    with access(*([source,out] if source else [out]),exclusive=True,control=lambda:(check(),True)[1]):
        resolved, identity, parent = _paths(source,out,operation!="delete")
        if resolved!=out or identity!=args["destinationIdentity"] or parent!=args["parent"]:
            raise ValueError("维护目标已改变，请重新预检")
        if operation=="restore-archive":
            archive=args["archive"]
            if _file_identity(archive)!=args["archiveIdentity"]:
                raise ValueError("归档已改变，请重新选择")
            with tempfile.TemporaryDirectory(prefix=".sl-unarchive-",dir=out.parent) as temp:
                stage=Path(temp)/"library"
                stage.mkdir()
                read_archive(archive,stage,check=check)
                _identity(stage)
                committing()
                _publish(stage,out,identity,parent)
            return {"path":str(out)}
        if _file_identity(source)[:2]!=args["sourceIdentity"] or _identity(source)!=args["uuid"]:
            raise ValueError("来源库已改变")
        if operation in {"delete","migrate"}:
            if _tree_signature(_members(source,check))!=args["treeSignature"]:
                raise ValueError("来源目录在预检后发生变化，请重新核对")
            with library_lock(source,timeout=0):
                _checkpoint(source)
            entries=_members(source,check)
            if operation=="delete":
                return _delete(source,out,entries,args,check,committing)
            _free(out,sum(p.size for p in entries))
        elif operation=="copy":
            with readonly_database(source) as conn:
                file_bytes=sum((source/name).stat().st_size for name in _registered_files(conn,source))
                _free(out,file_bytes+max(0,(source/LIB_DB_NAME).stat().st_size))
        else:
            raise ValueError("维护操作无效")
        with tempfile.TemporaryDirectory(prefix=".sl-transfer-",dir=out.parent) as temp:
            stage=Path(temp)/"library"
            stage.mkdir()
            if operation=="migrate":
                return _move(source,out,stage,entries,args,check,committing)
            _prepare_copy(source,stage,check)
            verify_uid=_identity(stage)
            if verify_uid==args["uuid"]:
                raise ValueError("独立副本仍引用原库身份")
            committing()
            _publish(stage,out,identity,parent)
        return {"path":str(out),"libraryUuid":verify_uid}


def resume_open(path):
    """Replay only the address change. A stranded source remains protected."""
    source=Path(path).resolve()
    marker=journal_path(source)
    if not marker.is_file():
        return source, None
    if is_reparse(marker) or marker.stat().st_size>65536:
        raise ValueError("维护记录无法读取")
    record=json.loads(marker.read_text(encoding="utf-8"))
    operation=record.get("operation")
    if operation=="restore":
        from .snapshot_restore import recover_restore
        with access(source,exclusive=True,recovery=True):
            recover_restore(source)
        return source, None
    if operation!="migrate":
        raise ValueError("此位置的源库已退役，请使用已验证归档或新的资料库目录")
    out=Path(record["target"])
    disjoint(source,out)
    with access(source,out,exclusive=True,recovery=True):
        if record["phase"]=="prepared" and not out.exists():
            if _file_identity(source)[:2]!=record["sourceIdentity"]:
                raise ValueError("迁移记录的来源已改变")
            marker.unlink()
            return source, None
        if not out.is_absolute() or _identity(out)!=record["libraryUuid"]:
            raise ValueError("找不到与迁移记录相符的目标资料库")
        _relocate_drafts(record["libraryUuid"],source,out)
    residue=record.get("retired",str(source))
    return out, f"已重新连接迁移目标。旧目录受维护记录保护，残留位置：{residue}"
