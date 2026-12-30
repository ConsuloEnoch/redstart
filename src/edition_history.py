"""Immutable, seekable UTF-8 history. Only current text lives in the FTS index."""
import hashlib
import json
import re
import uuid
import zlib

MIN_CHUNK, TARGET_CHUNK, MAX_CHUNK = 64 << 10, 256 << 10, 1 << 20
# Candidate bytes are intrinsic to the text. An insertion does not shift all
# subsequent anchors as it would with fixed-size offsets.
_ANCHORS = re.compile(rb"[\n\x20\x81\x9c\xb0]")


def _boundary(data):
    for match in _ANCHORS.finditer(data, MIN_CHUNK, MAX_CHUNK):
        offset = match.end()
        if zlib.crc32(data[offset-32:offset]) & 8191 == 0:
            break
    else:
        offset = MAX_CHUNK
    while offset > 0 and data[offset] & 0xc0 == 0x80:
        offset -= 1
    return offset


def content_chunks(text):
    data = bytearray()
    for i in range(0,len(text),16384):
        data.extend(text[i:i+16384].encode("utf-8"))
        while len(data)>MAX_CHUNK:
            offset = _boundary(data)
            yield bytes(data[:offset])
            del data[:offset]
    if data:
        yield bytes(data)


def remember_marks(conn, page_id, revision):
    if not revision:
        return
    conn.execute("DELETE FROM edition_mark_history WHERE revision_id=?", (revision,))
    for r in conn.execute("SELECT * FROM reader_annotations WHERE page_id=?", (page_id,)):
        conn.execute("INSERT INTO edition_mark_history VALUES(?,?,?)",
                     (revision,r["id"],json.dumps(dict(r),ensure_ascii=False)))


def append(conn, page_id, text, *, reuse=True):
    row=conn.execute("""SELECT p.uuid,p.version_id,p.head_revision_id,r.content_hash FROM pages p
        LEFT JOIN edition_revisions r ON r.id=p.head_revision_id WHERE p.id=?""",(page_id,)).fetchone()
    if row is None:
        raise ValueError("修订目标页已不存在")
    total=hashlib.sha256()
    parts=[]
    start=0
    for ordinal,data in enumerate(content_chunks(text)):
        total.update(data)
        key=hashlib.sha256(data).hexdigest()
        chars=len(data.decode("utf-8"))
        if not conn.execute("SELECT 1 FROM edition_chunks WHERE hash=?",(key,)).fetchone():
            compressed=zlib.compress(data,6)
            compress=len(compressed)<len(data)
            conn.execute("INSERT INTO edition_chunks VALUES(?,?,?,?,?)",
                         (key,compressed if compress else data,len(data),chars,int(compress)))
        parts.append((ordinal,key,start))
        start+=chars
    digest=total.hexdigest()
    if reuse and row["head_revision_id"] and digest == row["content_hash"]:
        return row["head_revision_id"]
    rid=uuid.uuid4().hex
    conn.execute("INSERT INTO edition_revisions(id,version_id,page_uuid,parent_id,content_hash,char_count) VALUES(?,?,?,?,?,?)",
                 (rid,row["version_id"],row["uuid"],row["head_revision_id"],digest,len(text)))
    conn.executemany("INSERT INTO edition_parts VALUES(?,?,?,?)", ((rid,*p) for p in parts))
    conn.execute("UPDATE pages SET head_revision_id=? WHERE id=?",(rid,page_id))
    return rid


def read(conn, page, revision, offset=0, limit=120000):
    if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=120000:
        raise ValueError("修订读取范围无效")
    row=conn.execute("SELECT * FROM edition_revisions WHERE id=? AND page_uuid=? AND version_id=?",
                     (revision,page["uuid"],page["version_id"])).fetchone()
    if not row or offset>row["char_count"]:
        raise ValueError("版本或页面修订不存在")
    end=min(row["char_count"],offset+limit)
    pieces=[]
    for block in conn.execute("""SELECT b.*,p.start_char FROM edition_parts p JOIN edition_chunks b ON b.hash=p.hash
           WHERE p.revision_id=? AND p.start_char<? AND p.start_char+b.char_count>? ORDER BY p.ordinal""",
                              (revision,end,offset)):
        data=zlib.decompress(block["data"]) if block["compressed"] else block["data"]
        if len(data)!=block["byte_count"] or hashlib.sha256(data).hexdigest()!=block["hash"]:
            raise ValueError("历史正文块校验失败")
        chars=data.decode("utf-8")
        pieces.append(chars[max(0,offset-block["start_char"]):end-block["start_char"]])
    result="".join(pieces)
    if len(result)!=end-offset:
        raise ValueError("历史正文缺少块")
    return {"revisionId":revision,"text":result,"contentHash":row["content_hash"],"totalChars":row["char_count"],
            "nextOffset":end}
