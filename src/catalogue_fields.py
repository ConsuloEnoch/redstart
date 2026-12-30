"""Per-library catalogue definitions and lossless typed field values."""
from __future__ import annotations

import calendar
import hashlib
import json
import re
import uuid

from . import repo
from .textnorm import normalize


META_LABELS = {"title": "题名", "author": "责任者", "doc_type": "类型", "publisher": "出版社",
               "pub_place": "出版地", "pub_year": "出版年", "isbn": "ISBN", "source_archive": "档案馆",
               "source_collection": "全宗", "identifier": "档号", "date_display": "日期"}
KINDS = ("text", "number", "date", "choice")
PREFIX = "custom."


def _label(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 80 or "\0" in value:
        raise ValueError("名称应为 1–80 个字符")
    return value.strip()


def number_value(raw):
    if not isinstance(raw, str) or len(raw) > 256:
        raise ValueError("数值应使用普通十进制文本")
    m = re.fullmatch(r"([+-]?)([0-9]+)(?:\.([0-9]+))?", raw.strip())
    if not m:
        raise ValueError("请输入普通十进制数值")
    sign, integer, fraction = m.groups()
    integer = integer.lstrip("0") or "0"
    fraction = (fraction or "").rstrip("0")
    if len(integer) > 38 or len(fraction) > 12 or len((integer + fraction).lstrip("0")) > 38:
        raise ValueError("数值超过 38 位有效数字或 12 位小数")
    scaled = int(integer + fraction.ljust(12, "0"))
    if sign == "-":
        scaled = -scaled
    value = ("-" if scaled < 0 else "") + integer + ("." + fraction if fraction else "")
    return value, (scaled + (1 << 191)).to_bytes(24, "big")


def _day(year, month, day):
    y = year - int(month <= 2)
    m = month - 3 if month > 2 else month + 9
    return 365*y + y//4 - y//100 + y//400 + (153*m+2)//5 + day-1


def date_value(raw):
    if not isinstance(raw, str) or len(raw) > 80:
        raise ValueError("日期无效")
    display = raw.strip()
    value = display.replace("年", "-").replace("月", "-").removesuffix("日")
    if display.endswith(("年","月")):
        value = value.removesuffix("-")
    m = re.fullmatch(r"(公元前|前|BCE|公元|CE)?\s*([0-9]{1,4})(?:-([0-9]{1,2})(?:-([0-9]{1,2}))?)?", value, re.I)
    if not m or not int(m[2]):
        raise ValueError("请输入年、年月或年月日，例如 公元前221、1949-10")
    year = 1-int(m[2]) if (m[1] or "").upper() in ("BCE", "前", "公元前") else int(m[2])
    month = int(m[3]) if m[3] else 1
    if not 1 <= month <= 12:
        raise ValueError("月份无效")
    day = int(m[4]) if m[4] else 1
    if not 1 <= day <= calendar.monthrange(year, month)[1]:
        raise ValueError("日期无效")
    last_month = month if m[3] else 12
    last_day = day if m[4] else calendar.monthrange(year, last_month)[1]
    return display, _day(year, month, day), _day(year, last_month, last_day)


def definitions(conn):
    fields = {r["id"]: dict(r) | {"active": bool(r["active"]), "options": []}
              for r in conn.execute("SELECT * FROM catalogue_fields ORDER BY rowid")}
    for row in conn.execute("SELECT * FROM catalogue_options ORDER BY field_id, ordinal"):
        fields[row["field_id"]]["options"].append(dict(row) | {"active": bool(row["active"])})
    return list(fields.values())


def save_definition(conn, data):
    name = _label(data.get("name"))
    kind, field_id = data.get("kind"), data.get("id")
    active = data.get("active", True)
    if kind not in KINDS or type(active) is not bool or name in {*META_LABELS.values(),"文献 UUID","文献 ID","全宗","标签"}:
        raise ValueError("字段类型、名称或启用状态无效")
    previous = conn.execute("SELECT * FROM catalogue_fields WHERE id=?", (field_id,)).fetchone()
    if field_id is not None and (not previous or previous["revision"] != data.get("revision")):
        raise ValueError("字段已变更，请刷新后编辑")
    if previous and previous["kind"] != kind:
        raise ValueError("已有字段类型不可更改")
    if not previous and conn.execute("SELECT COUNT(*) FROM catalogue_fields").fetchone()[0] >= 64:
        raise ValueError("每库最多 64 个自定义字段")
    field_id = field_id or uuid.uuid4().hex
    if conn.execute("SELECT 1 FROM catalogue_fields WHERE name=? AND id<>?", (name, field_id)).fetchone():
        raise ValueError("已有同名字段")
    conn.execute("""INSERT INTO catalogue_fields(id,name,kind,active) VALUES(?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET name=excluded.name,active=excluded.active,revision=revision+1""",
                 (field_id, name, kind, int(active)))
    options = data.get("options", [])
    if not isinstance(options, list) or len(options) > 256 or kind != "choice" and options:
        raise ValueError("选项无效或超过 256 个")
    old_ids = {r[0] for r in conn.execute("SELECT id FROM catalogue_options WHERE field_id=?", (field_id,))}
    seen, names = set(), set()
    for ordinal, item in enumerate(options):
        label = _label(item.get("name"))
        key = item.get("id")
        enabled = item.get("active", True)
        if (key is not None and (key not in old_ids or key in seen)) or label.casefold() in names or type(enabled) is not bool:
            raise ValueError("选项名称重复或身份无效")
        key = key or uuid.uuid4().hex
        seen.add(key)
        names.add(label.casefold())
        conn.execute("""INSERT INTO catalogue_options(id,field_id,name,ordinal,active) VALUES(?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET name=excluded.name,ordinal=excluded.ordinal,active=excluded.active""",
                     (key, field_id, label, ordinal, int(enabled)))
    if not old_ids <= seen:
        raise ValueError("已有选项请停用，以保留旧值")
    return field_id


def document_values(conn, ids, *, brief=False):
    if not ids:
        return {}
    found = {}
    for row in conn.execute("""SELECT v.document_id,v.field_id,v.value,coalesce(o.name,v.value) AS display
            FROM catalogue_values v LEFT JOIN catalogue_options o ON o.id=v.option_id
            WHERE v.document_id IN (SELECT value FROM json_each(?))""", (json.dumps(ids),)):
        display=row["display"]
        if brief:
            preview=display[:80]+"…" if len(display)>80 else display
            value={"display":preview}
        else:
            value={"value":row["value"],"display":display}
        found.setdefault(row["document_id"], {})[row["field_id"]] = value
    return found


def prepare_values(values, fields):
    """Validate all custom values without writing, including the dry-run path."""
    if not isinstance(values, dict) or len(values) > 64:
        raise ValueError("自定义字段值无效")
    prepared = []
    for key, val in values.items():
        field = fields.get(key)
        if not field or not field["active"] or not isinstance(val, str) or len(val) > 8192 or "\0" in val:
            raise ValueError("字段已停用、值无效或过长")
        if not val.strip():
            prepared.append((key, None))
            continue
        text = number = start = end = option = None
        if field["kind"] == "number":
            val, number = number_value(val)
        elif field["kind"] == "date":
            val, start, end = date_value(val)
        elif field["kind"] == "choice":
            if not any(o["id"] == val and o["active"] for o in field["options"]):
                raise ValueError("选项已停用或不存在")
            option = val
        else:
            text = normalize(val)
        prepared.append((key, (val, text, number, start, end, option)))
    return prepared


def set_values(conn, doc_id, values, *, fields=None):
    if fields is None:
        fields = {f["id"]: f for f in definitions(conn)}
    for key, data in prepare_values(values, fields):
        if data is None:
            conn.execute("DELETE FROM catalogue_values WHERE document_id=? AND field_id=?", (doc_id, key))
            continue
        conn.execute("""INSERT INTO catalogue_values(document_id,field_id,value,text_key,number_key,date_start,date_end,option_id)
            VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(document_id,field_id) DO UPDATE SET value=excluded.value,
            text_key=excluded.text_key,number_key=excluded.number_key,date_start=excluded.date_start,
            date_end=excluded.date_end,option_id=excluded.option_id WHERE value IS NOT excluded.value""",
                     (doc_id, key, *data))


def create_entry(conn, request_id, meta, values):
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}",request_id):
        raise ValueError("创建请求标识无效")
    if (not isinstance(meta, dict) or set(meta) - set(repo.META_FIELDS_ALL)
            or any(not isinstance(v,str) or len(v)>2000 or "\0" in v for v in meta.values())
            or not meta.get("title","").strip() or len(meta["title"].strip())>500):
        raise ValueError("请填写 1–500 字符的题名及有效著录字段")
    digest = hashlib.sha256(json.dumps([meta, values], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    prior = conn.execute("SELECT * FROM catalogue_create_receipts WHERE request_id=?", (request_id,)).fetchone()
    if prior:
        row = conn.execute("SELECT id,uuid FROM documents WHERE uuid=?", (prior["document_uuid"],)).fetchone()
        if prior["request_hash"] != digest or row is None:
            raise ValueError("请求已使用或原文献已删除")
        return dict(row)
    names = list(meta)
    fields = [meta[key].strip() for key in names]
    doc_id = conn.execute(f"INSERT INTO documents({','.join(names)},entry_origin,meta_source) VALUES({','.join('?' for _ in names)},'manual','manual')", fields).lastrowid
    set_values(conn, doc_id, values)
    row = conn.execute("SELECT id,uuid FROM documents WHERE id=?", (doc_id,)).fetchone()
    conn.execute("INSERT INTO catalogue_create_receipts VALUES(?,?,?)", (request_id,digest,row["uuid"]))
    return dict(row)


def matching_ids(conn, conditions):
    if not isinstance(conditions, list) or len(conditions)>32:
        raise ValueError("自定义筛选条件无效")
    fields = {f["id"]: f for f in definitions(conn)}
    result = None
    for rule in conditions:
        key = rule.get("fieldId")
        field = fields.get(key)
        if not field or not field["active"]:
            raise ValueError("筛选引用的字段已停用或已删除，请调整条件")
        kind, op = field["kind"], rule.get("op")
        val = rule.get("value","")
        params = [key]
        if kind == "text" and op in ("eq","contains","prefix") and isinstance(val,str) and val:
            predicate = {"eq":"text_key=?","contains":"instr(text_key,?)>0","prefix":"instr(text_key,?)=1"}[op]
            params.append(normalize(val))
        elif kind == "choice" and op == "eq" and any(o["active"] and o["id"]==val for o in field["options"]):
            predicate = "option_id=?"
            params.append(val)
        elif kind in ("number","date") and op in ("eq","range"):
            low, high = (val,val) if op=="eq" else (rule.get("min"),rule.get("max"))
            terms = []
            def bound(v, upper):
                return number_value(v)[1] if kind=="number" else date_value(v)[2 if upper else 1]
            if low:
                terms.append(("number_key" if kind=="number" else "date_end")+">=?")
                params.append(bound(low,False))
            if high:
                terms.append(("number_key" if kind=="number" else "date_start")+"<=?")
                params.append(bound(high,True))
            if not terms or low and high and params[1]>params[-1]:
                raise ValueError("区间端点无效")
            predicate = " AND ".join(terms)
        else:
            raise ValueError("自定义字段筛选条件无效")
        ids = {r[0] for r in conn.execute("SELECT document_id FROM catalogue_values WHERE field_id=? AND "+predicate,params)}
        result = ids if result is None else result & ids
    return result


def sort_ids(conn, ids, key, descending):
    field = conn.execute("SELECT kind,active FROM catalogue_fields WHERE id=?", (key,)).fetchone()
    if not field or not field["active"]:
        raise ValueError("排序字段已停用或删除")
    column = {"text":"v.text_key","choice":"o.ordinal","number":"v.number_key","date":"v.date_start"}[field["kind"]]
    direction = "DESC" if descending else "ASC"
    query = f"""SELECT d.value FROM json_each(?) d LEFT JOIN catalogue_values v ON v.document_id=d.value AND v.field_id=?
        LEFT JOIN catalogue_options o ON o.id=v.option_id
        ORDER BY {column} IS NULL,{column} {direction},v.date_end {direction},d.value ASC"""
    return [r[0] for r in conn.execute(query, (json.dumps(sorted(ids)),key))]
