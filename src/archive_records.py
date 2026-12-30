"""Bounded agent transcripts. JSONL and inline records use the same validation."""
from __future__ import annotations

from itertools import chain
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat

from .maintenance_gate import is_reparse


MAX_BYTES = 32 << 20
MAX_TOTAL_BYTES = 64 << 20
MAX_RECORDS = 50_000
MAX_PAGES = 10_000
_LABEL = re.compile(r"^<!--[ \t]*page:(.*)-->[ \t]*$", re.M)
_INVALID_TEXT = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f\ud800-\udfff]")
_KEYS = {"identifier", "title", "uuid", "text", "pages"}


def unique_object(pairs):
    """Use as JSON object_pairs_hook, including when decoding inline CLI payloads."""
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("JSON 字段重复。")
        obj[key] = value
    return obj


def _field(value, name, limit):
    if (not isinstance(value, str) or not value or len(value) > limit or value != value.strip()
            or _INVALID_TEXT.search(value) or re.search(r"[\t\n\r\f\u2028\u2029]", value)):
        raise ValueError(f"{name}须为 1 至 {limit} 字的单行文本，首尾不能有空白。")
    return value


def plain_pages(body):
    """Yield the logical pages of a newline-normalized plain transcript."""
    if body.count("\f") >= MAX_PAGES:
        raise ValueError("单件超过一万页。")
    count = 0
    for block in body.split("\f"):
        start, label = 0, ""
        for marker in chain(_LABEL.finditer(block), (None,)):
            text = block[start:marker.start() if marker else None].strip("\n")
            if text.strip():
                count += 1
                if count > MAX_PAGES:
                    raise ValueError("单件超过一万页。")
                yield text, label
            elif marker is None:
                raise ValueError("补录文件含空页或没有正文。")
            elif start:
                raise ValueError("页码标记后缺少正文。")
            if marker:
                start, label = marker.end(), marker[1].strip()
                if not label or len(label) > 200:
                    raise ValueError("页码标记为空或超过 200 字。")


def _body(text):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("正文须为非空文本。")
    if len(text) > MAX_BYTES:
        raise ValueError("单件正文超过 32 MiB。")
    if _INVALID_TEXT.search(text) or text.startswith("\ufeff"):
        raise ValueError("正文含无效字符或起始 BOM。")
    return text


def _encode(record):
    if "pages" in record:
        pages = record["pages"]
        if not isinstance(pages, list) or not 1 <= len(pages) <= MAX_PAGES:
            raise ValueError("pages 须为一至一万页的数组。")
        parts, size = [], 0
        for index, page in enumerate(pages, 1):
            if not isinstance(page, dict) or set(page) - {"text", "label"}:
                raise ValueError(f"第 {index} 页须为仅含 text 和可选 label 的对象。")
            text = _body(page.get("text"))
            # Preserve every supplied character. Plain text normalizes CR, strips
            # boundary newlines and recognizes page markers and form feeds.
            if ("\r" in text or "\f" in text or text.startswith("\n") or text.endswith("\n")
                    or _LABEL.search(text)):
                raise ValueError(f"第 {index} 页含换页符、回车、首尾换行或内嵌页码标记。")
            if "label" in page:
                label = _field(page["label"], "页码", 200)
                if "-->" in label:
                    raise ValueError(f"第 {index} 页的页码含结束标记。")
                text = f"<!-- page: {label} -->\n{text}"
            if index == 1:
                first = text
            part = text.encode("utf-8")
            size += len(part) + int(index > 1)
            if size > MAX_BYTES:
                raise ValueError("单件正文超过 32 MiB。")
            parts.append(part)
        raw = b"\f".join(parts)
    else:
        text = _body(record["text"])
        first = text
        raw = text.encode("utf-8")
        if len(raw) > MAX_BYTES:
            raise ValueError("单件正文超过 32 MiB。")
        for _ in plain_pages(text.replace("\r\n", "\n").replace("\r", "\n")):
            pass
    if b"<!-- source:" in raw:
        raise ValueError("纯正文不能含来源标记。")
    if re.match(r"---(?:\r\n?|\n)[\w.-]+:\s*", first.lstrip()):
        raise ValueError("纯正文不能含 YAML 题录头。")
    return raw


def _lines(path):
    if path.suffix.lower() != ".jsonl" or ":" in path.name:
        raise ValueError("请选择 UTF-8 JSONL 文件。")
    try:
        path = path.absolute()
        if any(is_reparse(p) for p in (*reversed(path.parents), path)):
            raise ValueError("补录文件及上级目录不可使用链接。")
        before = path.stat()
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_TOTAL_BYTES:
            raise ValueError("请选择不超过 64 MiB 的普通补录文件。")
        with path.open("rb") as stream:
            if not os.path.samestat(before, os.fstat(stream.fileno())):
                raise ValueError("补录文件在打开时已变化。")
            size, line = 0, 0
            while raw := stream.readline(before.st_size - size + 1):
                size += len(raw)
                line += 1
                if size > before.st_size:
                    raise ValueError("补录文件大小在读取时已变化。")
                origin = f"{path.name} 第 {line} 行"
                try:
                    text = raw.decode("utf-8-sig" if line == 1 else "utf-8")
                    record = json.loads(text, object_pairs_hook=unique_object)
                except (UnicodeError, json.JSONDecodeError, RecursionError):
                    raise ValueError(f"{origin} 需要 UTF-8 编码的单个 JSON 对象。") from None
                except ValueError as exc:
                    raise ValueError(f"{origin} {exc}") from None
                yield origin, record
            if size != before.st_size:
                raise ValueError("补录文件大小在读取时已变化。")
    except OSError:
        raise ValueError("无法读取指定的 JSONL 补录文件。") from None


def load_records(value: Path | list[dict], *, first_index=1) -> list[tuple[str, str, str, bytes, str]]:
    """Return (identifier, optional title, optional UUID, plain UTF-8 payload, origin)."""
    if isinstance(value, Path):
        rows = _lines(value)
    elif isinstance(value, list):
        rows = ((f"records 第 {n} 项", v) for n, v in enumerate(value, first_index))
    else:
        raise ValueError("补录记录须为 JSON 数组或 JSONL 文件。")
    result, seen, total = [], set(), 0
    for origin, record in rows:
        try:
            if len(result) >= MAX_RECORDS:
                raise ValueError("补录最多五万件。")
            if not isinstance(record, dict) or set(record) - _KEYS:
                raise ValueError("补录记录须为对象，且不能包含未知字段。")
            if ("text" in record) == ("pages" in record):
                raise ValueError("须提供 text 或 pages，两者只能选一。")
            code = _field(record.get("identifier"), "档号", 2000)
            if re.search(r'[/\\:*?"<>|]', code) or code.endswith(".") or PureWindowsPath(code).is_reserved():
                raise ValueError("档号不能含路径字符或保留文件名。")
            if code.casefold() in seen:
                raise ValueError("档号重复。")
            seen.add(code.casefold())
            title = _field(record["title"], "题名", 500) if "title" in record else ""
            uid = _field(record["uuid"], "文献 UUID", 32) if "uuid" in record else ""
            if uid and not re.fullmatch("[0-9a-fA-F]{32}", uid):
                raise ValueError("文献 UUID 应为 32 位十六进制文本。")
            raw = _encode(record)
            total += len(raw) + len((code + title + uid).encode("utf-8"))
            if total > MAX_TOTAL_BYTES:
                raise ValueError("补录总量超过 64 MiB。")
            result.append((code, title, uid.lower(), raw, origin))
        except ValueError as exc:
            raise ValueError(f"{origin} {exc}") from None
    if not result:
        raise ValueError("补录记录不能为空。")
    return result
