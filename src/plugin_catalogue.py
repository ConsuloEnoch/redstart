"""Prepare narrowly scoped CLI calls for the Redstart plugin's confirmation step."""
from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import re
import secrets

from .catalogue_fields import META_LABELS
from .service_errors import ServiceError


_DOC_ID = {"type": "integer", "minimum": 1, "maximum": 2**63 - 1}
_METADATA = {
    "type": "object", "minProperties": 1, "additionalProperties": False,
    "properties": {
        name: {"type": "string", "description": label, "maxLength": 500 if name == "title" else 2000}
        for name, label in META_LABELS.items()
    },
}
SCHEMAS = {
    "entry_edit": {
        "description": "编辑一篇文献的内置题录字段。只传需要改动的字段，空字符串清空该字段，题名不可清空。",
        "properties": {"doc_id": _DOC_ID, "metadata": _METADATA},
        "required": ["doc_id", "metadata"],
    },
    "create_entry": {
        "description": "手工新建一条仅含题录的文献，metadata.title 必填。",
        "properties": {"metadata": {**_METADATA, "required": ["title"]}},
        "required": ["metadata"],
    },
    "tag_add": {
        "description": "给一篇文献添加一个标签。同名标签自动去重。",
        "properties": {"doc_id": _DOC_ID, "tag": {"type": "string", "minLength": 1, "maxLength": 128}},
        "required": ["doc_id", "tag"],
    },
    "add_note": {
        "description": "在采用版正文的一段原文上添加备注。先用 read_page 核对版本、页内起点及逐字摘录。",
        "properties": {
            "doc_id": _DOC_ID,
            "page_no": {"type": "integer", "minimum": 1, "maximum": 2**63 - 1},
            "start": {"type": "integer", "minimum": 0, "maximum": 2**63 - 1,
                      "description": "从页首按 Unicode 码点计数，首字为 0。读取窗口时加上 offset。"},
            "quote": {"type": "string", "minLength": 1, "maxLength": 8192},
            "note": {"type": "string", "minLength": 1, "maxLength": 4000},
            "expected_text_version": {"type": "string", "pattern": "^[0-9a-f]{64}$",
                                      "description": "read_page 返回的 textVersion"},
        },
        "required": ["doc_id", "page_no", "start", "quote", "note", "expected_text_version"],
    },
    "delete_document": {
        "description": "删除单篇文献及其库内关联记录，保留磁盘原件。确认时先生成数据库副本。",
        "properties": {"doc_id": _DOC_ID},
        "required": ["doc_id"],
    },
}

Runner = Callable[[list[str]], dict]


def _invalid(message: str) -> ServiceError:
    return ServiceError("invalid_input", message, exit_code=2)


def _check_text(value: str, maximum: int, *, allow_empty: bool = False) -> None:
    if not isinstance(value, str) or len(value) > maximum or "\0" in value or (not allow_empty and not value.strip()):
        raise _invalid(f"请提供有效文本，最多 {maximum} 个字符。")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise _invalid("文本包含无效 Unicode 字符。") from None


def _validate(action: str, params: dict) -> None:
    if not isinstance(action, str) or action not in SCHEMAS or not isinstance(params, dict):
        raise _invalid("未知操作或参数格式错误。")
    schema = SCHEMAS[action]
    if set(params) != set(schema["required"]):
        raise _invalid("请仅提供操作所需字段：" + "、".join(schema["required"]))
    for name, value in params.items():
        spec = schema["properties"][name]
        if spec["type"] == "integer":
            if type(value) is not int or not spec["minimum"] <= value <= spec["maximum"]:
                raise _invalid(f"请核对 {name} 的整数范围。")
        elif name == "metadata":
            if not isinstance(value, dict) or not value or value.keys() - META_LABELS.keys():
                raise _invalid("请提供至少一个有效的内置题录字段。")
            if action == "create_entry" and "title" not in value:
                raise _invalid("新建条目需要题名。")
            for key, text in value.items():
                _check_text(text, spec["properties"][key]["maxLength"], allow_empty=key != "title")
        elif name == "expected_text_version":
            if not isinstance(value, str) or not re.fullmatch(spec["pattern"], value):
                raise _invalid("请提供 read_page 返回的 textVersion。")
        else:
            _check_text(value, spec["maxLength"])
    if action == "tag_add" and (params["tag"].strip().startswith("-") or len(params["tag"].splitlines()) != 1):
        raise _invalid("标签必须为单行文本，且不能以短横线开头。")


def _note(root: Path, params: dict, run: Runner) -> tuple[dict, list[str]]:
    target = {"doc_id": params["doc_id"], "page_no": params["page_no"]}
    start, quote = params["start"], params["quote"]
    ranges = [{"start": start, "end": start + len(quote)}]
    selector = {"textVersion": params["expected_text_version"], "ranges": ranges, "exact": quote}
    args = ["mark", str(root)]
    check = run([*args, "resolve", "--payload-json", json.dumps({**target, "selector": selector}, ensure_ascii=False)])
    if check["textVersion"] != selector["textVersion"]:
        raise ServiceError("text_version_stale", "正文已改变，请重新读取后标注。")
    # resolve may relocate a unique quote. An explicit user span must never move.
    if check["status"] != "resolved" or check["ranges"] != ranges or not check.get("pageUuid"):
        raise _invalid("指定位置与摘录不一致，请核对扫描页和原文起点。")
    payload = {**target, "page_uuid": check["pageUuid"],
               "annotation": {**selector, "kind": "note", "note": params["note"]}}
    preview = {**target, "start": start, "quote": quote, "note": params["note"]}
    return preview, [*args, "upsert", "--payload-json", json.dumps(payload, ensure_ascii=False)]


def prepare(root: Path, action: str, params: dict, run: Runner) -> tuple[dict, list[str]]:
    """Return a public preview and private argv. Only the outer confirmation may run argv."""
    _validate(action, params)
    if action == "create_entry":
        metadata = {key: value.strip() for key, value in params["metadata"].items()}
        return {"metadata": metadata}, [
            "entry", str(root), "create", "--request-id", secrets.token_hex(16),
            "--meta-json", json.dumps(metadata, ensure_ascii=False),
        ]
    if action == "add_note":
        return _note(root, params, run)

    doc = str(params["doc_id"])
    if action == "delete_document":
        args = ["delete", str(root), doc, "--keep-files"]
        previous = run([*args, "--preview"])
        if previous["drafts"]:
            raise ServiceError("conflict", "文献尚有未提交草稿，请先处理草稿再预览删除。")
        if previous["doc_id"] != params["doc_id"] or previous["keep_files"] is not True:
            raise ServiceError("conflict", "删除预览与目标文献或原件保留要求不一致。")
        preview = {key: previous[key] for key in ("doc_id", "title", "pages", "file_rows", "keep_files")}
        return preview, [*args, "--confirm", previous["token"]]

    old = run(["entry", str(root), "get", doc])
    if old["id"] != params["doc_id"] or not old.get("uuid"):
        raise ServiceError("conflict", "无法确认文献身份。")
    target = {"doc_id": old["id"], "title": old["metadata"]["title"]}
    if action == "tag_add":
        tag = params["tag"].strip()
        return {**target, "tag": tag}, ["tag", str(root), "add", doc, tag, "--uuid=" + old["uuid"]]

    # entry edit applies a patch inside its version-checked transaction. Rewriting
    # the entire record would convert unrelated NULLs to empty strings.
    changes = {key: value for key, value in params["metadata"].items() if old["metadata"][key] != value}
    if not changes:
        raise _invalid("提供的题录内容与当前值相同。")
    preview = {**target, "before": {key: old["metadata"][key] for key in changes}, "after": changes}
    return preview, [
        "entry", str(root), "edit", doc, "--uuid=" + old["uuid"], "--expected=" + old["version"],
        "--meta-json", json.dumps(changes, ensure_ascii=False),
    ]
