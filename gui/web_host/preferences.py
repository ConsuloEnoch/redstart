"""Web GUI 界面偏好；严格白名单、原子写入、坏文件保留。"""
from __future__ import annotations

import json
from pathlib import Path


COLUMN_KEYS = ("checked", "title", "hits", "occurrences", "hitPages", "hitSnippet", "author", "publisher", "place", "type", "year", "pages",
               "ocr", "vector", "tag", "archive", "identifier", "isbn", "id")
SORT_KEYS = ("id", "title", "author", "publisher", "place", "type", "year", "pages", "ocr", "vector", "tag", "relevance", "hits", "occurrences")


def defaults() -> dict:
    return {"version": 1, "previewOpen": False, "previewWidth": 400, "readerFontSize": 18,
            "resultFontSize": 14, "resultLineSpacing": 170,
            "pageSize": 50, "hiddenColumns": ["archive", "identifier", "isbn", "id"],
            "columnOrder": list(COLUMN_KEYS), "columnWidths": {}, "sortKey": "id", "descending": False, "searchResultView": "table"}


class PreferenceError(ValueError):
    pass


def validate_preferences(raw) -> dict:
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise PreferenceError("界面偏好版本无效。")
    data = defaults()
    for key in ("previewOpen", "descending"):
        if key in raw and type(raw[key]) is not bool:
            raise PreferenceError(f"界面偏好 {key} 应为布尔值。")
        data[key] = raw.get(key, data[key])
    for key, low, high in (("previewWidth", 280, 800), ("readerFontSize", 14, 28),
                           ("resultFontSize", 12, 22), ("resultLineSpacing", 130, 240)):
        value = raw.get(key, data[key])
        if type(value) is not int or not low <= value <= high:
            raise PreferenceError(f"界面偏好 {key} 超出范围。")
        data[key] = value
    page_size = raw.get("pageSize", 50)
    if page_size not in (20, 50, 100) or type(page_size) is not int:
        raise PreferenceError("每页数量无效。")
    data["pageSize"] = page_size
    hidden = raw.get("hiddenColumns", data["hiddenColumns"])
    if not isinstance(hidden, list) or any(item not in COLUMN_KEYS or not isinstance(item, str) for item in hidden):
        raise PreferenceError("隐藏列设置无效。")
    data["hiddenColumns"] = list(dict.fromkeys(hidden))
    order = raw.get("columnOrder", list(COLUMN_KEYS))
    search_columns = ("hits", "occurrences", "hitPages", "hitSnippet")
    if isinstance(order, list) and len(order) == len(set(order)) and set(order) <= set(COLUMN_KEYS):
        missing = [key for key in search_columns if key not in order]
        if set(COLUMN_KEYS) - set(order) == set(missing):
            order = list(order)
            for index,key in enumerate(search_columns):
                if key in order:continue
                previous=next((value for value in reversed(search_columns[:index]) if value in order),'title')
                order.insert(order.index(previous)+1,key)
    if not isinstance(order, list) or len(order) != len(COLUMN_KEYS) or set(order) != set(COLUMN_KEYS):
        raise PreferenceError("列顺序无效。")
    data["columnOrder"] = order
    widths = raw.get("columnWidths", {})
    if not isinstance(widths, dict):
        raise PreferenceError("列宽设置无效。")
    clean_widths = {}
    for key, value in widths.items():
        if key not in COLUMN_KEYS or type(value) not in (int, float) or not 40 <= value <= 600:
            raise PreferenceError("列宽设置无效。")
        clean_widths[key] = round(value)
    data["columnWidths"] = clean_widths
    sort_key = raw.get("sortKey", "id")
    if sort_key not in SORT_KEYS:
        raise PreferenceError("排序列无效。")
    data["sortKey"] = sort_key
    if raw.get('searchResultView', 'groups') not in ('groups', 'table'):
        raise PreferenceError('检索结果视图无效。')
    data['searchResultView'] = 'table'
    for key in ('occurrenceSort','occurrenceDescending','occurrenceColumnHidden'):
        if key in raw:
            if type(raw[key]) is not bool:raise PreferenceError('词次界面偏好无效。')
            data[key]=raw[key]
    for key,low,high in (('occurrenceColumnIndex',1,len(COLUMN_KEYS)-1),('occurrenceColumnWidth',96,600)):
        if key in raw:
            if type(raw[key]) is not int or not low<=raw[key]<=high:raise PreferenceError('词次列偏好超出范围。')
            data[key]=raw[key]
    if 'resultSortKey' in raw:
        if raw['resultSortKey'] not in ('relevance','hits') or type(raw.get('resultSortDescending',False)) is not bool:
            raise PreferenceError('检索排序偏好无效。')
        data['resultSortKey'] = raw['resultSortKey']
        data['resultSortDescending'] = raw.get('resultSortDescending',False)
    return data


class PreferenceStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.error = ""

    def load(self) -> dict:
        if not self.path.exists():
            return {"values": defaults(), "warning": ""}
        try:
            values = validate_preferences(json.loads(self.path.read_text(encoding="utf-8")))
            return {"values": values, "warning": ""}
        except (OSError, ValueError) as exc:
            self.error = f"界面偏好读取失败，已保留原文件：{exc}"
            return {"values": defaults(), "warning": self.error}

    def save(self, raw) -> dict:
        values = validate_preferences(raw)
        if self.error:
            raise PreferenceError("原偏好文件无效；请修复或移走原文件后重试，程序不会自动覆盖。")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        partial = self.path.with_suffix(".partial")
        partial.write_text(json.dumps(values, ensure_ascii=False, indent=2), encoding="utf-8")
        partial.replace(self.path)
        return {"saved": True, "values": values}
