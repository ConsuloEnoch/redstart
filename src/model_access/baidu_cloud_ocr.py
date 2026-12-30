"""Baidu AI Cloud document parsers. Each paid task represents one physical page."""
from __future__ import annotations

import base64
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

from .contracts import ModelError, ParseResult


_PARSERS = {"PaddleOCR-VL-1.8": "paddle-vl-parser", "Unlimited-OCR 2": "unlimited-ocr-parser"}
BAIDU_MODELS = tuple(_PARSERS)
_REJECTIONS = {
    6: "无接口权限", 14: "鉴权失败", 17: "每日配额不足", 18: "请求过于频繁", 19: "调用额度不足",
    100: "鉴权参数无效", 110: "凭据无效", 111: "凭据已过期",
    216200: "缺少文件", 216201: "文件格式不支持", 216202: "文件大小超限",
    282003: "请求参数无效", 282005: "配额不足", 282006: "无接口权限", 282120: "文件编码无效",
}


def _result(response, service):
    from .cloud_protocols import NativeAPIError

    code = response.get("error_code")
    if type(code) is not int:
        raise ModelError("百度智能云响应缺少有效的错误码。")
    if code:
        # Do not relay error_msg or task_error, which may contain private URLs.
        message = _REJECTIONS.get(code, "接口调用失败，请检查权限与任务状态")
        error = NativeAPIError({"code": code}, service, summary=f"百度智能云{message}。")
        error.definite = code in _REJECTIONS
        error.service_blocked = code in {6,14,100,110,111,282006}
        error.quota_exhausted = code in {17,18,19,282005}
        raise error
    result = response.get("result")
    if not isinstance(result, dict):
        raise ModelError("百度智能云响应缺少任务结果。")
    return result


def _result_url(url, base):
    """Signed BOS downloads may change hosts. Proxies may serve files on their own origin."""
    if (not isinstance(url, str) or not url or any(ch.isspace() or ord(ch) < 32 for ch in url)
            or "\\" in url or "#" in url):
        raise ModelError("百度智能云返回的解析结果地址无效。")
    try:
        target, api = urlsplit(url), urlsplit(base)
        host = target.hostname or ""
        bos = re.fullmatch(r"(?:[a-z0-9-]+\.)+bcebos\.com", host) and target.port in (None, 443)
        same_origin = (api.scheme == "https" and host == api.hostname
                       and (443 if target.port is None else target.port) == (443 if api.port is None else api.port))
        if (target.scheme == "https" and host and target.username is None
                and target.path.strip("/") and (bos or same_origin)):
            return url
    except ValueError:
        pass
    raise ModelError("百度智能云解析结果须使用有效的 HTTPS 对象存储或同源地址。")


def _submit(parser, source, part, row, endpoint):
    from .cloud_protocols import _check

    if row["state"] in {"unknown", "submitting"}:
        raise ModelError("百度智能云提交结果不确定且缺少任务 ID，不会重复提交。")
    if not part.get("path"):
        raise ModelError("百度智能云解析分片未就绪。")
    _check(parser.control, source)
    path = Path(part["path"])
    suffix = path.suffix.lower()
    if suffix not in {".pdf", ".jpg", ".jpeg", ".png"}:
        raise ModelError("百度智能云单页解析仅支持 PDF、JPEG 和 PNG。")
    if suffix != ".pdf" and max(part["page_sizes"][0]) > 8192:
        raise ModelError("百度智能云图片最长边超过 8192 像素。")
    limit = 50_000_000 if suffix == ".pdf" else 10_000_000
    if not 0 < path.stat().st_size <= limit:
        raise ModelError("百度智能云解析分片为空或超过文件大小限制。")
    parser._report(source, "parser_submit", "正在向百度智能云提交单页解析。", part)
    response = parser.http.json(
        "POST", endpoint, creation=True, phase="submit", control=parser.control, source=source,
        before_send=lambda: parser._claim(row),
        data={"file_name": "fragment" + suffix, "file_data": base64.b64encode(path.read_bytes()).decode("ascii")},
    )
    task = _result(response, parser.service).get("task_id")
    if not isinstance(task, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", task):
        raise ModelError("百度智能云未返回有效任务 ID，提交状态不确定，不会重复提交。")
    # Persist the ID before observing late cancellation or starting the first poll.
    return parser.store.update(row["id"], state="submitted", remote_id=task)


def _download(parser, source, part, result):
    url = _result_url(result.get("parse_result_url"), parser.service["base_url"])
    parser._report(source, "parser_download", "百度智能云解析完成，正在读取逐页结果。", part)
    payload = parser.http.json("GET", url, auth=False, phase="download",
                               control=parser.continuing_control, source=source)
    pages = payload.get("pages")
    if not isinstance(pages, list) or len(pages) != 1 or not isinstance(pages[0], dict):
        raise ModelError("百度智能云解析结果与上传的单页分片不一致。")
    page = pages[0]
    if type(page.get("page_num")) is not int or page["page_num"] != 0:
        raise ModelError("百度智能云单页分片返回的页码无效。")
    text = page.get("text")
    if not isinstance(text, str):
        raise ModelError("百度智能云解析结果缺少有效正文。")
    physical = part["source_pages"][0]
    parsed = ParseResult(text, engine=parser.name, source={"page_no": physical},
                         page_size=part["page_sizes"][0])
    return {str(physical): parsed.to_dict()}


def parse_baidu_cloud(parser, source, part, row) -> dict:
    """Resume by task_id, never replay an unconfirmed creation."""
    from .cloud_protocols import RemoteTaskFailed, _check, _wait

    route = _PARSERS.get(parser.service["model"])
    if not route or len(part["source_pages"]) != 1 or len(part["page_sizes"]) != 1:
        raise ModelError("请使用支持的百度智能云型号和单页分片。")
    endpoint = parser.service["base_url"].rstrip("/") + "/" + route + "/task"
    if not row["remote_id"]:
        row = _submit(parser, source, part, row, endpoint)
    deadline = time.monotonic() + parser.poll_timeout
    while True:
        _check(parser.control, source, cancel_only=True)
        response = parser.http.json(
            "POST", endpoint + "/query", data={"task_id": row["remote_id"]}, phase="poll",
            control=parser.continuing_control, source=source, poll_deadline=deadline, replayable=True,
        )
        result = _result(response, parser.service)
        if result.get("task_id") != row["remote_id"]:
            raise ModelError("百度智能云查询结果与提交的任务 ID 不一致。")
        state = result.get("status")
        if state == "failed":
            raise RemoteTaskFailed({}, parser.service)
        if state == "success":
            parser.store.update(row["id"], state="downloading")
            return _download(parser, source, part, result)
        if state not in ("pending", "running"):
            raise ModelError("百度智能云返回未知任务状态。")
        parser.store.update(row["id"], state="running")
        parser._report(source, "parser_poll", "百度智能云排队中。" if state == "pending" else "百度智能云正在解析。", part)
        _wait(min(parser.runtime.get("poll_interval", 5), max(0, deadline - time.monotonic())),
              parser.control, source)
