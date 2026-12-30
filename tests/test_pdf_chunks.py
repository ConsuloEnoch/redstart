from pathlib import Path

import pymupdf
import pytest

from src.pdf_chunks import split_pdf


def pdf(path, pages=7):
    with pymupdf.open() as doc:
        for number in range(pages):
            doc.new_page().insert_text((30, 40), f'Synthetic {number+1}')
        doc.save(path)
    return path


def test_ranges_actual_size_and_source_preserved(tmp_path):
    source=pdf(tmp_path/'合成.pdf');original=source.read_bytes()
    parts=split_pdf(source,tmp_path/'chunks',max_pages=3)
    assert [(p['start_page'],p['end_page']) for p in parts]==[(1,3),(4,6),(7,7)]
    for part in parts:
        with pymupdf.open(part['path']) as doc:
            assert doc.page_count==part['pages']
            assert f"Synthetic {part['start_page']}" in doc[0].get_text()
        assert part['bytes']==Path(part['path']).stat().st_size
    assert source.read_bytes()==original


def test_actual_byte_limit_splits_recursively(tmp_path):
    source=pdf(tmp_path/'synthetic.pdf',12)
    single=split_pdf(source,tmp_path/'single',max_pages=1)
    limit=max(p['bytes'] for p in single)+200
    parts=split_pdf(source,tmp_path/'bounded',max_pages=12,max_bytes=limit)
    assert len(parts)>1 and all(p['bytes']<=limit for p in parts)
    assert [n for p in parts for n in range(p['start_page'],p['end_page']+1)]==list(range(1,13))


def test_cancel_oversized_page_and_existing_target_protection(tmp_path):
    source=pdf(tmp_path/'source.pdf',3);completed=[]
    parts=split_pdf(source,tmp_path/'cancel',max_pages=1,should_cancel=lambda:bool(completed),on_chunk=lambda p,_:completed.append(p))
    assert len(parts)==1
    with pytest.raises(ValueError,match='单页'):split_pdf(source,tmp_path/'tiny',max_bytes=1)
    assert not list((tmp_path/'tiny').glob('*.pdf'))
    existing=tmp_path/'existing';existing.mkdir();target=existing/'chunk-1-3.pdf';target.write_bytes(b'preserve')
    with pytest.raises(ValueError,match='覆盖'):split_pdf(source,existing)
    assert target.read_bytes()==b'preserve'
