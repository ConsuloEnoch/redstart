"""Agent supplements use synthetic identities and local temporary inputs."""
import json
from pathlib import Path

import pytest

from src import archive_records as ar
from src.archive_sources import _plain_pages, _text


def test_inline_jsonl_and_plain_roundtrip(tmp_path):
    pages = [
        {"text": "　首行\n  保持缩进\t正文  ", "label": "第一叶"},
        {"text": "未标页次"},
        {"text": "下页", "label": "乙 03"},
    ]
    rows = [
        {"identifier": "A-01-003-0007", "title": "同题", "uuid": "b" * 32, "pages": pages},
        {"identifier": "A-01-003-0008", "text": "第一段\r\n第二段\f<!-- page: 续页 -->\n后段"},
    ]
    file = tmp_path / "合成.jsonl"
    file.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows), encoding="utf-8-sig")
    result, other = ar.load_records(rows), ar.load_records(file)
    assert [row[:4] for row in result] == [row[:4] for row in other]
    assert other[1][-1] == "合成.jsonl 第 2 行"
    assert result[0][:3] == ("A-01-003-0007", "同题", "b" * 32)
    assert result[1][1:3] == ("", "")
    assert result[0][-1] == "records 第 1 项"
    decoded = _plain_pages(_text(result[0][3]))
    assert [(p.text, p.label) for p in decoded] == [(p["text"], p.get("label", "")) for p in pages]
    assert list(ar.plain_pages(_text(result[1][3]))) == [("第一段\n第二段", ""), ("后段", "续页")]
    assert ar.load_records([{"identifier": "01", "pages": [{"text": "正文"}]}])[0][3] == "正文".encode()


@pytest.mark.parametrize("bad", [
    {}, None, "path.jsonl", [],
    [{}], [False], [{"text": "正文"}],
    [{"identifier": "a", "text": "一"}, {"identifier": "A", "text": "二"}],
    [{"identifier": "A", "text": "正文", "unexpected": 1}],
    [{"identifier": "A", "text": "正文", "pages": [{"text": "内容"}]}],
    [{"identifier": "A", "pages": []}],
    [{"identifier": "A", "pages": {"text": "正文"}}],
    [{"identifier": "A", "pages": [{"label": "一"}]}],
    [{"identifier": "A", "pages": [{"text": "正文", "page": 2}]}],
    [{"identifier": "A", "pages": [None]}],
    [{"identifier": "A", "text": "正文", "uuid": "abc"}],
    [{"identifier": "A", "text": "正文", "uuid": False}],
    [{"identifier": "A", "text": "正文", "title": " "}],
    [{"identifier": "A", "text": "正文", "title": "甲" * 501}],
])
def test_strict_shape(bad):
    with pytest.raises(ValueError):
        ar.load_records(bad)


def test_record_index_and_inline_markers():
    row = {"identifier": "A", "title": "合成　题名", "text": "正文"}
    assert ar.load_records([row], first_index=8)[0][-1] == "records 第 8 项"
    for body in ["\u3000---\rtitle: X\r---\r正文", "正文\f", "正文\n<!-- page: -->\n下一页"]:
        with pytest.raises(ValueError, match="第 8 项"):
            ar.load_records([{**row, "text": body}], first_index=8)


@pytest.mark.parametrize("code", [
    "", 1, True, None, " .", "..", "../A", "a\\b", "/A", "A?", "B*", "a.", "NUL", "con.txt",
    "a:b", "A\0", "a\nb", "尾空格 ", " 行首", "b\udfff",
])
def test_reject_non_identifiers(code):
    with pytest.raises(ValueError, match="档号"):
        ar.load_records([{"identifier": code, "text": "正文"}])


@pytest.mark.parametrize("bad", [
    None, False, " ", "\ufeff正文", "A\fB", "A\0B", "A\r\nB", "\nB", "A\n", "A\ud800B",
    "<!-- source: 甲.pdf#p3 -->", "A\n<!-- page: 2 -->\nB", "<!--\tpage:\t页 -->\t\n正文",
])
def test_pages_cannot_change_boundaries(bad):
    with pytest.raises(ValueError, match="第 1 项"):
        ar.load_records([{"identifier": "A", "pages": [{"text": bad}]}])


@pytest.mark.parametrize("bad", ["", " 一", "1\f2", "1\n2", "a-->b", 0, False, "甲" * 201])
def test_labels_cannot_inject_markers(bad):
    with pytest.raises(ValueError):
        ar.load_records([{"identifier": "A", "pages": [{"text": "正文", "label": bad}]}])


@pytest.mark.parametrize("raw", [
    b'{"identifier":"A","identifier":"B","text":"body"}',
    b'{"identifier":"A","pages":[{"text":"one","text":"two"}]}',
    b'{"identifier":"A","text":"\xff"}', b"{", b"\n",
])
def test_jsonl_line_location_and_duplicate_keys(tmp_path, raw):
    path = tmp_path / "batch.jsonl"
    path.write_bytes(b'{"identifier":"X","text":"start"}\n' + raw)
    with pytest.raises(ValueError, match="batch.jsonl 第 2 行") as error:
        ar.load_records(path)
    assert str(tmp_path) not in str(error.value)
    with pytest.raises(ValueError, match="重复"):
        json.loads('{"outer":{"text":1,"text":2}}', object_pairs_hook=ar.unique_object)


def test_bounds_include_utf8_and_markers(monkeypatch, tmp_path):
    assert ar.MAX_PAGES == 10000 and ar.MAX_RECORDS == 50000
    assert ar.MAX_BYTES == 32 << 20 and ar.MAX_TOTAL_BYTES == 64 << 20
    one = {"identifier": "A", "text": "甲乙"}
    two = {"identifier": "B", "text": "丙丁"}
    with monkeypatch.context() as m:
        m.setattr(ar, "MAX_PAGES", 1)
        for fields in [{"pages": [{"text": "a"}] * 2}, {"text": "a\fb"}, {"text": "a\n<!-- page: b -->\nb"}]:
            with pytest.raises(ValueError, match="万页"):
                ar.load_records([{"identifier": "A", **fields}])
    with monkeypatch.context() as m:
        m.setattr(ar, "MAX_RECORDS", 1)
        with pytest.raises(ValueError, match="万件"):
            ar.load_records([one, two])
    monkeypatch.setattr(ar, "MAX_BYTES", 6)
    assert ar.load_records([one])[0][3] == "甲乙".encode()
    for fields in [{"pages": [{"text": "甲"}, {"text": "乙"}]}, {"text": "甲乙丙"}]:
        with pytest.raises(ValueError, match="32 MiB"):
            ar.load_records([{"identifier": "A", **fields}])
    monkeypatch.setattr(ar, "MAX_TOTAL_BYTES", 11)
    with pytest.raises(ValueError, match="64 MiB"):
        ar.load_records([one, two])
    file = tmp_path / "rows.jsonl"
    file.write_text(json.dumps(one), encoding="utf-8")
    with pytest.raises(ValueError, match="64 MiB"):
        ar.load_records(file)


def test_reparse_component_rejected_before_read(tmp_path, monkeypatch):
    folder = tmp_path / "nested"
    folder.mkdir()
    file = folder / "rows.jsonl"
    file.write_text('{"identifier":"A","text":"body"}', encoding="utf8")
    for fake_link in (tmp_path, folder, file):
        monkeypatch.setattr(ar, "is_reparse", lambda path: path == fake_link)
        with pytest.raises(ValueError, match="链接"):
            ar.load_records(file)
    with pytest.raises(ValueError):
        ar.load_records(Path(tmp_path))
