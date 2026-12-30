"""Selected operations shared with sk. No tool accepts a command, flags, or an output path."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import subprocess

from .codex_plugin import cli_launcher
from .library_inspection import readonly_database, safe_relative
from .maintenance_gate import is_reparse
from .service_errors import ServiceError


def _select(data, *fields):
    return {k: data[k] for k in fields if k in data}


def run_cli(argv):
    # Keep large payloads (including annotations) out of the process command line.
    args = list(argv)
    stdin = ""
    for flag in ("--payload-json", "--meta-json"):
        if flag in args:
            index = args.index(flag) + 1
            stdin, args[index] = args[index], "-"
            break
    command, cwd = cli_launcher()
    proc = subprocess.run(
        [*command, *args, "--json"],
        input=stdin, capture_output=True, encoding="utf-8", cwd=cwd,
        env={**os.environ, "PYTHONIOENCODING": "utf-8", "SK_PLAIN": "1"},
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        raise ServiceError("invalid_receipt", "未收到有效回执，请核对当前状态，勿自动重试。") from None
    if proc.returncode:
        detail = data.get("error_detail", {}) if isinstance(data, dict) else {}
        code = detail.get("code", "command_failed")
        if code == "check_failed" and args[0] == "doctor":
            return data
        public = _select(data, "job_id", "submission_id", "accepted_count", "rejected_count",
                         "outcomes", "state", "status") if isinstance(data, dict) else {}
        raise ServiceError(code, "操作未全部完成，请核对当前状态、授权及目标版本，勿自动重试。",
                           details=public, retryable=bool(detail.get("retryable"))) from None
    return data


ID = {"type": "integer", "minimum": 1, "maximum": 2**63 - 1}
IDS = {"type": "array", "items": ID, "minItems": 1, "maxItems": 500, "uniqueItems": True}
SCHEMAS = {
    "import_documents": {
        "description": "本机导入授权来源目录下的文件或文件夹，无远端 OCR 和向量化。传相对路径，整个授权目录用 .。",
        "properties": {"source": {"type": "string", "minLength": 1, "maxLength": 512},
                       "split_mode": {"type": "string", "enum": ["by_file", "by_subfolder", "single_doc"]}},
        "required": ["source"],
    },
    "export_catalogue": {
        "description": "将所选文献的题录导出为库内新的 CSV 文件，默认防表格公式注入。",
        "properties": {"doc_ids": IDS}, "required": ["doc_ids"],
    },
    "backup": {
        "description": "估算空间后创建并校验本库完整快照。",
        "properties": {}, "required": [],
    },
    "task_control": {
        "description": "按提交编号暂停、继续或取消正在运行的前台 CLI 批次中的指定作业。",
        "properties": {"submission_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"},
                       "operation": {"type": "string", "enum": ["pause", "resume", "cancel"]},
                       "jobs": IDS},
        "required": ["submission_id", "operation", "jobs"],
    },
}


def _ids(values):
    if (not isinstance(values, list) or not 1 <= len(values) <= 500
            or any(type(x) is not int or not 1 <= x < 2**63 for x in values)
            or len(set(values)) != len(values)):
        raise ValueError("请选择 1 到 500 个不同的有效编号。")
    return ",".join(map(str, values))


def _source(inbox, relative):
    if not isinstance(relative, str) or not 1 <= len(relative) <= 512:
        raise ValueError("请指定有效的相对路径。")
    if not inbox or not inbox.is_dir() or inbox.resolve() != inbox or is_reparse(inbox):
        raise ValueError("导入来源目录已改变。")
    path = inbox
    if relative != ".":
        for part in safe_relative(relative).parts:
            path /= part
            if is_reparse(path) or not path.resolve(strict=True).is_relative_to(inbox):
                raise ValueError("来源不在授权目录内或含链接。")
    if path.is_dir():
        for parent, folders, files in os.walk(path, followlinks=False):
            if any(is_reparse(Path(parent) / item) for item in folders + files):
                raise ValueError("来源目录中含有链接，请选择普通文件或子目录。")
    return path


def _import(binding, params, run):
    rel = params["source"]
    mode = params.get("split_mode", "by_file")
    if mode not in ("by_file", "by_subfolder", "single_doc"):
        raise ValueError("请选择有效分篇方式。")
    path = _source(binding.inbox, rel)
    args = ["import", str(binding.path)]
    plan = run([*args, "plan", "--path", str(path), "--split-mode", mode])
    preview = _select(plan, "total", "ready_count", "blocked_count", "duplicate_count")
    units = []
    for row in plan["units"]:
        item = _select(row, "title", "status", "pages", "files", "needs_ocr", "duplicate", "unsupported", "reasons")
        files = row["relative_files"]
        # A single grouped document can itself contain thousands of files.
        for start in range(0, max(1, len(files)), 50):
            units.append({**item, "file_offset": start, "relative_files": files[start:start + 50]})
    preview.update(source=rel, split_mode=mode, remote=False, units=units)

    def commit(check):
        if path != _source(binding.inbox, rel):
            raise ValueError("来源目录已改变。")
        check()
        # The CLI checks every original's digest and the library identity in the saved plan.
        report = run([*args, "submit", "--payload-json", json.dumps(plan["submit_payload"])])
        return _select(report, "submission_id", "accepted_count", "rejected_count", "outcomes", "state")
    return preview, commit if plan["ready_count"] else None


def _export(root, params, run):
    ids = _ids(params["doc_ids"])
    def selection():
        with readonly_database(root) as db:
            return [tuple(row) for row in db.execute(
                "SELECT id,uuid,title FROM documents WHERE id IN (SELECT value FROM json_each(?)) ORDER BY id",
                (json.dumps(params["doc_ids"]),))]
    rows = selection()
    if len(rows) != len(params["doc_ids"]):
        raise ValueError("选定的文献已不存在。")
    folder = root / "export"
    output = folder / ("catalogue-" + secrets.token_hex(8) + ".csv")
    preview = {"doc_ids": params["doc_ids"], "file": output.relative_to(root).as_posix()}
    def commit(check):
        if rows != selection() or folder.is_symlink() or (folder.exists() and is_reparse(folder)):
            raise ValueError("所选文献或导出目录已变化。")
        check()
        folder.mkdir(exist_ok=True)
        if folder.resolve() != folder or output.is_symlink() or output.exists():
            raise ValueError("导出文件已存在或目录无效。")
        result = run(["catalogue", str(root), "export", "--scope", "selected",
                      "--docs", ids, "--out", str(output)])
        return {"file": preview["file"], "count": result["result"]["count"]}
    return preview, commit


def _task(root, params, run):
    jobs = _ids(params["jobs"])
    sid, op = params["submission_id"], params["operation"]
    if not isinstance(sid, str) or not re.fullmatch("[0-9a-f]{32}", sid) or op not in ("pause", "resume", "cancel"):
        raise ValueError("请指定已受理的提交编号与操作。")
    def check_jobs():
        with readonly_database(root) as db:
            n = db.execute("SELECT count(*) FROM job_history WHERE submission_id=? "
                           "AND job_id IN (SELECT value FROM json_each(?))",
                           (sid, json.dumps(params["jobs"]))).fetchone()[0]
            if n != len(params["jobs"]):
                raise ValueError("作业与提交编号不匹配。")
    check_jobs()
    def commit(check):
        check_jobs()
        check()
        result = run(["task", str(root), "batch-op", "--submission-id", sid,
                      "--jobs", jobs, "--op", op, "--confirm"])
        return {k: v for k, v in result.items() if type(v) in (int, bool)}
    return dict(params), commit


def prepare(binding, action, params, run):
    root = binding.path
    if action == "import_documents":
        return _import(binding, params, run)
    if action == "export_catalogue":
        return _export(root, params, run)
    if action == "task_control":
        return _task(root, params, run)
    if action != "backup":
        raise ValueError("未开放的操作。")
    estimate = run(["backup", str(root), "--estimate"])
    preview = {"enough": estimate["enough"],
               "space": [_select(row, "required_bytes", "free_bytes") for row in estimate["space"]]}
    def commit(check):
        check()
        result = run(["backup", str(root)])
        return {"snapshot": Path(result["snapshot"]).relative_to(root).as_posix(),
                **_select(result, "files", "bytes", "verified")}
    return preview, commit if estimate["enough"] else None


def catalogue_receipt(result):
    if result.get("conflict") or result.get("saved") is False:
        raise ServiceError("conflict", "正文或标注已变化，未保存，请重新读取。")
    receipt = _select(result, "id", "uuid", "doc_id", "doc_ids", "saved", "deleted", "keep_files", "version")
    if result.get("row"):
        receipt["annotation"] = _select(result["row"], "id", "kind", "ranges")
    return receipt
