"""Bounded local catalogue sources. Spreadsheets never execute formulas."""
from __future__ import annotations

import csv
from datetime import date, datetime
import json
from pathlib import Path
import re
import zipfile

from .catalogue_fields import META_LABELS
from .maintenance_gate import is_reparse


MAX_ROWS = 50_000
MAX_COLUMNS = 128
MAX_BYTES = 64 << 20
LABELS = {
    "doc_id": "文献 ID", "uuid": "文献 UUID", "sha256": "原件摘要",
    **META_LABELS, "item_time": "条目时间", "tags": "标签",
    **{"custom:" + label: label for label in ("目录", "案卷", "收文者", "发文者", "摘抄状态", "责任者角色", "规范日期")},
}
ALIASES = {
    **{label: key for key, label in LABELS.items()}, **{k: k for k in LABELS},
    "标题": "title", "作者": "author", "馆藏": "source_archive", "档案馆藏": "source_archive",
    "全宗号": "source_collection", "全宗名": "source_collection", "目录号": "custom:目录",
    "案卷号": "custom:案卷", "卷号": "custom:案卷", "原记日期": "date_display", "日期原文": "date_display",
    "收件人": "custom:收文者", "发件人": "custom:发文者", "文献类型": "doc_type",
    "文献ID": "doc_id", "文献UUID": "uuid", "UUID": "uuid", "content_hash": "sha256",
    "SHA256": "sha256", "SHA-256": "sha256", "原件SHA256": "sha256", "ISBN": "isbn",
    "fonds": "source_collection", "series": "custom:目录", "file_unit": "custom:案卷",
}


def _clean(value):
    if value is None:
        return ""
    if isinstance(value, datetime) and value.time() == datetime.min.time():
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, (int, float, str)) or isinstance(value, bool):
        raise ValueError("著录字段应为文字、数值或日期。")
    text = str(value).strip()
    if len(text) > 8192 or "\0" in text:
        raise ValueError("著录单元格过长或含无效字符。")
    return text


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON 题录含同名字段，请先处理重复键。")
        result[key] = value
    return result


def _yaml_fields(text):
    import yaml
    if len(text) > 65536:
        raise ValueError("YAML 题录头过长。")
    loader = getattr(yaml, "CBaseLoader", yaml.BaseLoader)
    try:
        # Preserve literal dates and zero-prefixed identifiers. No aliases,
        # custom tags, nested documents or construction of Python objects.
        if any(isinstance(token, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken, yaml.tokens.TagToken))
               for token in yaml.scan(text, Loader=loader)):
            raise ValueError("题录头不支持 YAML 引用、锚点和类型标记。")
        node = yaml.compose(text, Loader=loader)
    except (yaml.YAMLError, RecursionError) as exc:
        raise ValueError("YAML 题录头格式无效。") from exc
    if not isinstance(node, yaml.MappingNode):
        raise ValueError("YAML 题录头应为字段表。")
    row = {}
    for key, value in node.value:
        if not isinstance(key, yaml.ScalarNode):
            raise ValueError("YAML 字段名须为文本。")
        label = key.value.strip()
        if not label or label in row:
            raise ValueError("YAML 字段名为空或重复。")
        if isinstance(value, yaml.ScalarNode):
            row[label] = value.value
        elif isinstance(value, yaml.SequenceNode) and all(isinstance(e, yaml.ScalarNode) for e in value.value):
            row[label] = "、".join(e.value for e in value.value)
        else:
            raise ValueError("YAML 题录字段只支持单值及一层列表。")
    return row


def front_matter(text, *, required=False):
    if not required and not text.startswith(("---", "\ufeff---")):
        return {}, text
    lines = text[:65550].splitlines(keepends=True)
    if lines and lines[0].lstrip("\ufeff").strip() == "---":
        for index, line in enumerate(lines[1:], 1):
            if line.strip() not in ("---", "..."):
                continue
            try:
                row = _yaml_fields("".join(lines[1:index]))
            except ValueError:
                if required:
                    raise
                break
            if required or any(key in ALIASES for key in row):
                return row, text[len("".join(lines[:index + 1])):]
            break
    if required:
        raise ValueError("未找到有效的 Markdown YAML 题录头。")
    return {}, text


def markdown_metadata(text):
    row, body = front_matter(text)
    fields = map_record(row, {})
    standard = {key: value for key, value in fields.items() if key in META_LABELS or key in ("tags", "item_time")}
    if len(standard.get("title", "")) > 500 or any(len(v) > 2000 for v in standard.values() if isinstance(v, str)):
        raise ValueError("Markdown 题名超过 500 字或著录值超过 2000 字，请核对。")
    return standard, body


def _cell(cell):
    if cell.data_type in ("f", "e"):
        raise ValueError("目录表含公式或错误单元格，请将结果另存为纯值。")
    value = cell.value
    if type(value) is int and re.fullmatch("0{2,64}", cell.number_format or ""):
        return str(value).zfill(len(cell.number_format))
    return value


def _rows(path, *, sheet_name=None, required_header=None):
    suffix = path.suffix.lower()
    if suffix == ".xlsx":
        from openpyxl import load_workbook
        with zipfile.ZipFile(path) as book:
            if sum(info.file_size for info in book.infolist()) > 256 << 20:
                raise ValueError("工作簿解压后超过 256 MiB，请按表拆分。")
        book = load_workbook(path, read_only=True, data_only=False, keep_links=False)
        try:
            for sheet in book.worksheets:
                if sheet.sheet_state != "visible" or (sheet_name is not None and sheet.title != sheet_name):
                    continue
                if (sheet.max_column or 0) > MAX_COLUMNS or (sheet.max_row or 0) > MAX_ROWS + 1:
                    raise ValueError("工作表超出行列上限，请拆分后重试。")
                yield from _with_header(([_cell(c) for c in row] for row in sheet.iter_rows()),
                                        sheet.title, required_header)
        finally:
            book.close()
    elif suffix in (".csv", ".tsv"):
        with path.open(encoding="utf-8-sig", newline="") as stream:
            yield from _with_header(csv.reader(stream, delimiter="\t" if suffix == ".tsv" else ","),
                                    path.name, required_header)
    elif suffix in (".md", ".markdown", ".yaml", ".yml"):
        with path.open(encoding="utf-8-sig") as stream:
            text = stream.read(65551)
        row = front_matter(text, required=True)[0] if suffix in (".md", ".markdown") else _yaml_fields(text)
        yield path.name, 1, row
    elif suffix in (".json", ".jsonl"):
        with path.open(encoding="utf-8-sig") as stream:
            if suffix == ".json":
                values = json.load(stream, object_pairs_hook=_unique_fields)
                if isinstance(values, dict):
                    values = [values]
                if not isinstance(values, list):
                    raise ValueError("JSON 题录须为对象或对象数组。")
            else:
                values = (json.loads(line, object_pairs_hook=_unique_fields) for line in stream if line.strip())
            for i, record in enumerate(values, 1):
                yield path.name, i, record
    else:
        raise ValueError("请选择 XLSX、CSV、TSV、JSON、JSONL、YAML 或带题录头的 Markdown。")


def _with_header(rows, sheet, required_header=None):
    fields = None
    offset = 0
    for number, row in enumerate(rows, 1):
        if not any(v is not None and str(v).strip() for v in row):
            continue
        if fields is None:
            if required_header:
                if number > 10:
                    raise ValueError(f"{sheet} 前十行缺少档号、正文表头。")
                if not required_header.issubset(str(x).strip() for x in row):
                    continue
                offset = next(i for i, value in enumerate(row) if _clean(value))
                row = row[offset:]
            fields = [_clean(x) for x in row]
            while fields and not fields[-1]:
                fields.pop()
            if len(fields) > MAX_COLUMNS or not all(fields) or len(set(fields)) != len(fields):
                raise ValueError(f"{sheet} 表头重复、缺失或超过 {MAX_COLUMNS} 列。")
            continue
        if any(_clean(value) for value in row[:offset]):
            raise ValueError(f"{sheet} 第 {number} 行有未命名列。")
        row = row[offset:]
        if any(_clean(value) for value in row[len(fields):]):
            raise ValueError(f"{sheet} 第 {number} 行有未命名列。")
        yield sheet, number, dict(zip(fields, row))
    if required_header and not fields:
        raise ValueError(f"{sheet} 缺少档号、正文表头。")


def read_table(source, cancel=None, *, sheet_name=None):
    path = Path(source)
    if not path.is_file() or is_reparse(path) or path.stat().st_size > MAX_BYTES:
        raise ValueError("请选择不超过 64 MiB 的普通题录文件。")
    records, columns = [], {}
    for sheet, line, raw in _rows(path, sheet_name=sheet_name):
        if cancel:
            cancel()
        if not isinstance(raw, dict) or len(raw) > MAX_COLUMNS or len(records) >= MAX_ROWS:
            raise ValueError("每行须为字段对象，每份表最多 5 万行、128 列。")
        row = {}
        for name, value in raw.items():
            name = _clean(name)
            if not name or len(name) > 128 or name in row:
                raise ValueError(f"{sheet} 第 {line} 行字段名无效。")
            if isinstance(value, list) and ALIASES.get(name) == "tags":
                value = "、".join(_clean(v) for v in value)
            row[name] = _clean(value)
            columns.setdefault(name, ALIASES.get(name, ""))
        if len(columns) > MAX_COLUMNS:
            raise ValueError("不同字段超过 128 个，请拆分后重试。")
        records.append((sheet, line, row))
    if not records:
        raise ValueError("没有可比对的题录。")
    return records, columns


def map_record(row, mapping):
    mapped = {}
    for column, raw in row.items():
        key = mapping.get(column, ALIASES.get(column, ""))
        value = _clean(raw)
        if not key or not value:
            continue
        if key not in LABELS and not (key.startswith("custom:") and len(key) > 7):
            raise ValueError("未知映射字段。")
        if key == "tags":
            value = list(dict.fromkeys(t.strip() for t in re.split(r"[,;，；、]", value) if t.strip()))
        if key in mapped and mapped[key] != value:
            raise ValueError(f"多个来源列对同一字段提供了不同取值：{column}")
        mapped[key] = value
    return mapped
