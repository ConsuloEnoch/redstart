"""Only a locally confirmed blank can resolve a quarantined provider echo."""
import json
from contextlib import closing
from pathlib import Path

import numpy as np
import pymupdf
import pytest

from src.db import init_library,connect,LIB_DB_NAME
from src.model_access.blank_pages import _blank_raster,source_is_blank,resolve_blank_echo
from src.model_access.contracts import ParseResult
from src.model_access.normalizers import normalize_result
from src.model_access.cloud_protocols import create_parser
from src.model_access.parser_jobs import file_digest
from test_parser_output_quality import EMPTY_INSTRUCTION
from test_cloud_protocols import service,business


def echo():return normalize_result(ParseResult(EMPTY_INSTRUCTION,metadata={'provider':'mineru'},source={'page_no':1}))


def raster_pdf(path,text=None,*,size=8,color=0):
    with pymupdf.open() as source:
        page=source.new_page(width=300,height=400)
        if text:page.insert_text((130,180),text,fontsize=size,color=(color,color,color))
        image=page.get_pixmap(dpi=180).tobytes('png')
    with pymupdf.open() as target:
        page=target.new_page(width=300,height=400);page.insert_image(page.rect,stream=image);target.save(path)
    return path


def test_blank_echo_resolves_empty_but_preserves_raw_and_structured_diagnosis(tmp_path):
    source=raster_pdf(tmp_path/'blank.pdf');raw=echo();fixed=resolve_blank_echo(raw,source,1)
    assert fixed.status=='done' and fixed.text=='' and not fixed.blocks
    assert fixed.metadata['blank_verification']['raw_output_preserved'] is True
    assert fixed.metadata['quality_issue']['action']=='confirmed_blank'
    assert raw.status=='error' and raw.text==EMPTY_INSTRUCTION


@pytest.mark.parametrize('size,color',[(8,0),(1.5,0),(8,.94)])
def test_small_and_faint_scanned_text_never_becomes_blank(tmp_path,size,color):
    source=raster_pdf(tmp_path/'text.pdf','source',size=size,color=color)
    assert source_is_blank(source,1) is False
    assert resolve_blank_echo(echo(),source,1).status=='error'


def test_text_layer_even_single_period_and_normal_provider_text_are_preserved(tmp_path):
    source=tmp_path/'period.pdf'
    with pymupdf.open() as doc:doc.new_page().insert_text((80,80),'.',fontsize=1);doc.save(source)
    assert not source_is_blank(source,1)
    normal=ParseResult('Some valid source text',metadata={'provider':'mineru'})
    assert resolve_blank_echo(normal,tmp_path/'missing.pdf',1) is normal
    assert resolve_blank_echo(echo(),tmp_path/'missing.pdf',1).status=='error'


def test_sparse_ratio_is_insufficient_and_only_straight_edge_artifacts_are_ignored():
    image=np.full((1000,750),255,dtype=np.uint8);image[100:900,0]=0;image[500,400]=0
    image[-31:,200:204]=0  # Thin cropped scanner edge, touching the actual edge.
    assert _blank_raster(image)
    image[400:410,400]=0  # Very little ink, but a clear interior stroke.
    assert not _blank_raster(image)


def test_existing_cached_echo_is_verified_locally_without_new_cloud_request(tmp_path,monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'))
    library=tmp_path/'lib';conn,_=init_library(library);conn.close()
    source=raster_pdf(tmp_path/'blank.pdf');model=service({'url':'http://127.0.0.1:1'},'mineru')
    parser=create_parser(model,business()['parser'],library)
    try:
        row=parser.store.ensure(source=source,source_hash=file_digest(source),service=model,revision=parser.revision,pages=[1],recipe=parser.recipe)
        parser.store.update(row['id'],state='done',results={'1':echo().to_dict()})
        result=parser.ocr_file_page(source,1)
        assert result.status=='done' and result.text==''
        stored=parser.store.get(row['id'])
        assert json.loads(stored['result_json'])['1']['text']==EMPTY_INSTRUCTION
        with closing(connect(library/LIB_DB_NAME)) as conn:assert conn.execute('SELECT COUNT(*) FROM parse_requests').fetchone()[0]==1
    finally:parser.close()
