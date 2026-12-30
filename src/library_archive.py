"""Streaming, authenticated same-user library archives.

The encrypted format has one bounded record per entry descriptor, 4 MiB of
payload, file digest, or terminal commitment. Only verified records reach disk.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import secrets
import struct
import uuid

from .library_inspection import safe_relative
from .windows_archive_crypto import AesGcm, available

MAGIC=b"SLKARC01"
BLOCK=4<<20
HEADER=struct.Struct(">8s16s4sII")
RECORD=struct.Struct(">IBQ")
ENTRY, DATA, DIGEST, FINISH=1,2,3,4
TAG=16


def _read_exact(stream, count):
    value=stream.read(count)
    if len(value)!=count:
        raise ValueError("归档被截断")
    return value


def _headers(stream, key_provider):
    raw=_read_exact(stream,HEADER.size)
    magic,_,prefix,chunk_size,key_size=HEADER.unpack(raw)
    if magic!=MAGIC or chunk_size!=BLOCK or not 0<key_size<=65536:
        raise ValueError("无法识别本机归档格式")
    protected=_read_exact(stream,key_size)
    key=key_provider(protected,decode=True)
    return raw+protected,prefix,key


def _provider(data, *, decode=False):
    if not available():
        raise ValueError("本机可撤销删除归档需要 Windows")
    from .processing import _protect
    try:
        return _protect(data,decode=decode)
    except (ValueError,RuntimeError) as exc:
        raise ValueError("当前 Windows 用户无法解封归档密钥") from exc


def _json(data):
    return json.dumps(data,ensure_ascii=False,separators=(",",":")).encode("utf-8")


def write_archive(root, output, entries, *, check=lambda:None, key_provider=_provider):
    raw_key=secrets.token_bytes(32)
    key_wrap=key_provider(raw_key)
    prefix=secrets.token_bytes(4)
    header=HEADER.pack(MAGIC,uuid.uuid4().bytes,prefix,BLOCK,len(key_wrap))+key_wrap
    with output.open("xb") as stream, AesGcm(raw_key) as cipher:
        stream.write(header)
        chain=hashlib.sha256()
        serial=0
        def record(kind, data, *, terminal=False):
            nonlocal serial
            check()
            head=RECORD.pack(len(data),kind,serial)
            nonce=prefix+serial.to_bytes(8,"big")
            encrypted,tag=cipher.encrypt(data,nonce,header+head)
            stream.write(head)
            stream.write(encrypted)
            stream.write(tag)
            if not terminal:
                chain.update(head)
                chain.update(tag)
            serial+=1
        for item in entries:
            record(ENTRY,_json({"name":item.name,"directory":item.directory,"size":item.size}))
            if item.directory:
                continue
            digest=hashlib.sha256();count=0
            with (root / item.name).open("rb") as src:
                for block in iter(lambda:src.read(BLOCK),b""):
                    if count+len(block)>item.size:
                        raise ValueError("归档期间源文件变长")
                    record(DATA,block)
                    count+=len(block);digest.update(block)
            if count!=item.size:
                raise ValueError("归档期间源文件长度改变")
            record(DIGEST,digest.digest())
        record(FINISH,chain.digest()+len(entries).to_bytes(8,"big"),terminal=True)
        stream.flush();os.fsync(stream.fileno())


def read_archive(path, target=None, *, check=lambda:None, key_provider=_provider):
    result={}
    with path.open("rb") as stream:
        header,prefix,key=_headers(stream,key_provider)
        chain=hashlib.sha256()
        with AesGcm(key) as cipher:
            serial=0
            def read_record():
                nonlocal serial
                check()
                head=_read_exact(stream,RECORD.size)
                count,kind,number=RECORD.unpack(head)
                if count>BLOCK or number!=serial or kind not in {ENTRY,DATA,DIGEST,FINISH}:
                    raise ValueError("归档记录身份或长度无效")
                data=_read_exact(stream,count)
                tag=_read_exact(stream,TAG)
                plain=cipher.decrypt(data,prefix+serial.to_bytes(8,"big"),header+head,tag)
                if kind!=FINISH:
                    chain.update(head);chain.update(tag)
                serial+=1
                return kind,plain
            seen=set()
            while True:
                kind,raw=read_record()
                if kind==FINISH:
                    if raw!=chain.digest()+len(result).to_bytes(8,"big") or stream.read(1):
                        raise ValueError("归档终止记录或清单不匹配")
                    return result
                if kind!=ENTRY or len(raw)>131072:
                    raise ValueError("归档缺少文件描述")
                item=json.loads(raw)
                relative=safe_relative(item["name"])
                name=relative.as_posix()
                marker=name.casefold()
                if marker in seen or type(item["directory"]) is not bool or type(item["size"]) is not int or item["size"]<0:
                    raise ValueError("归档清单中有无效或重复路径")
                seen.add(marker)
                parent_name=relative.parent.as_posix()
                if parent_name != "." and (parent_name not in result or result[parent_name] is not None):
                    raise ValueError("归档路径缺少有效的父目录")
                dest=target / relative if target is not None else None
                if item["directory"]:
                    if item["size"]!=0:raise ValueError("归档目录长度无效")
                    if dest is not None:dest.mkdir()
                    result[name]=None
                    continue
                digest, count=hashlib.sha256(),0
                output=dest.open("xb") if dest is not None else None
                try:
                    while count<item["size"]:
                        k,block=read_record()
                        if k!=DATA or not block or count+len(block)>item["size"]:
                            raise ValueError("文件分块与归档清单不匹配")
                        digest.update(block)
                        count+=len(block)
                        if output:output.write(block)
                    k, recorded=read_record()
                    if k!=DIGEST or digest.digest()!=recorded:
                        raise ValueError("归档文件摘要不一致")
                    if output:
                        output.flush();os.fsync(output.fileno())
                    result[name]=recorded.hex()
                finally:
                    if output:output.close()
