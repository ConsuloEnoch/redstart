"""Single-page LlamaParse v2 upload and resumable inline Markdown retrieval.

https://developers.llamaindex.ai/llamaparse/parse/guides/api-reference/
https://developers.llamaindex.ai/llamaparse/parse/guides/response-format/
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import time

from .contracts import ModelError, ParseResult


LLAMA_TIERS = ("fast", "cost_effective", "agentic", "agentic_plus")
_MIME = {".pdf": "application/pdf", ".png": "image/png", ".jpeg": "image/jpeg",
         ".jpg": "image/jpeg", ".tif": "image/tiff", ".tiff": "image/tiff"}


def _job_id(value):
    # Only a single path segment may come from the remote job or a saved row.
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,255}", value):
        raise ModelError("LlamaParse 任务 ID 缺失或无效，不能确认提交结果。")
    return value


def _page_result(parser, result, physical_page):
    from .cloud_protocols import RemoteTaskFailed

    markdown = result.get("markdown")
    pages = markdown.get("pages") if isinstance(markdown, dict) else None
    if not isinstance(pages, list) or len(pages) != 1 or not isinstance(pages[0], dict):
        raise ModelError("LlamaParse 返回的页数与单页分片不一致。")
    page = pages[0]
    # Page numbers refer to the uploaded fragment, not the original PDF.
    if type(page.get("page_number")) is not int or page["page_number"] != 1:
        raise ModelError("LlamaParse 返回的分片页号无效。")
    if page.get("success") is False:
        raise RemoteTaskFailed({}, parser.service)
    if page.get("success") is not True or not isinstance(page.get("markdown"), str):
        raise ModelError("LlamaParse 缺少成功标记或逐页 Markdown 正文。")
    parsed = ParseResult(page["markdown"], engine=parser.name, source={"page_no": physical_page})
    return {str(physical_page): parsed.to_dict()}


def parse_llama(parser, source, part, row) -> dict:
    """Claim a new upload once, then only poll the saved id on recovery."""
    from .cloud_protocols import RemotePollTimeout, RemoteTaskFailed, _check, _wait

    pages = part["source_pages"]
    if len(pages) != 1 or type(pages[0]) is not int or pages[0] < 1:
        raise ModelError("LlamaParse 每次只能上传一个物理页。")
    tier = parser.service["model"]
    if tier not in LLAMA_TIERS:
        raise ModelError("不支持该 LlamaParse 解析档位。")
    base = parser.service["base_url"].rstrip("/") + "/parse"
    if not row["remote_id"]:
        if row["state"] in {"unknown", "submitting"}:
            raise ModelError("LlamaParse 提交状态不确定且缺少任务 ID，不会自动再次上传。")
        if not part.get("path"):
            raise ModelError("LlamaParse 单页分片未就绪。")
        path = Path(part["path"])
        suffix = path.suffix.lower()
        if suffix not in _MIME:
            raise ModelError("LlamaParse 不支持该分片格式。")
        _check(parser.control, source)
        parser._report(source, "parser_submit", "正在上传单页并提交 LlamaParse 解析。", part)
        with path.open("rb") as stream:
            response = parser.http.json(
                "POST", base + "/upload", creation=True, phase="submit",
                control=parser.control, source=source, before_send=lambda: parser._claim(row),
                data={"configuration": json.dumps({"tier": tier, "version": "latest"})},
                files={"file": ("page" + suffix, stream, _MIME[suffix])},
            )
        # Persist the id before observing a cancellation or inspecting status.
        row = parser.store.update(row["id"], state="submitted", remote_id=_job_id(response.get("id")))
        if response.get("status") in ("FAILED", "CANCELLED"):
            raise RemoteTaskFailed({}, parser.service)

    job_id = _job_id(row["remote_id"])
    url = base + "/" + job_id + "?expand=markdown"
    deadline = time.monotonic() + parser.poll_timeout
    while True:
        _check(parser.control, source, cancel_only=True)
        if time.monotonic() >= deadline:
            raise RemotePollTimeout()
        result = parser.http.json("GET", url, phase="poll", poll_deadline=deadline,
                                  control=parser.continuing_control, source=source)
        job = result.get("job")
        if not isinstance(job, dict) or job.get("id") != job_id:
            raise ModelError("LlamaParse 查询结果与已保存的任务 ID 不匹配。")
        status = job.get("status")
        if status == "COMPLETED":
            return _page_result(parser, result, pages[0])
        if status in ("FAILED", "CANCELLED"):
            raise RemoteTaskFailed({}, parser.service)
        if status not in ("PENDING", "RUNNING"):
            raise ModelError("LlamaParse 返回未知任务状态，已保留任务 ID。")
        if row["state"] != "running":
            row = parser.store.update(row["id"], state="running")
        parser._report(source, "parser_poll", "LlamaParse 正在排队或解析。", part)
        _wait(min(parser.runtime.get("poll_interval", 5), max(0, deadline - time.monotonic())),
              parser.control, source)
