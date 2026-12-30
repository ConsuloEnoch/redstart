"""模型配置、角色授权与真实业务入口的回归。"""
from argparse import Namespace
import json

import numpy as np
import pytest

from src import cli, processing, repo
from src.db import LIB_DB_NAME, connect, init_library
from src.ingest import ingest
from src.ocr.mock import MockEngine


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR', str(tmp_path / 'runtime'))
    root = tmp_path / 'library'
    conn, _ = init_library(root)
    conn.close()
    return root


def embedding_profile():
    return {'id':'embedding-only','name':'测试向量配置','vectorize':False,
            'embedding':{'adapter':'openai-compatible','deployment':'cloud',
                         'model':'synthetic-embedding','base_url':'https://synthetic.invalid/v1',
                         'dim':3,'max_tokens':64,'timeout':5}}


def test_cli_embed_flag_checks_actual_embedding_role_consent(library):
    processing.save_profile(embedding_profile(), {'vision':'', 'embedding':''})
    args = Namespace(library=library, engine='ppocr', processing_profile='embedding-only',
                     embed=True, allow_remote=False, dry_run=False)
    with pytest.raises(SystemExit, match='明确确认'):
        cli._processing_args(args, needs_ocr=False)
    args.allow_remote = True
    assert cli._processing_args(args, needs_ocr=False)['vectorize']


def test_text_only_import_with_embedding_profile_never_loads_ocr(library, monkeypatch):
    processing.save_profile(embedding_profile())
    (library / 'consume' / '纯文本.txt').write_text('正文保留，无需 OCR', encoding='utf-8')
    monkeypatch.setattr(processing, 'create_vision_pool', lambda *a, **k: pytest.fail('文本导入加载了 OCR'))
    args = Namespace(library=str(library), engine='ppocr', device='auto', workers=1,
                     processing_profile='embedding-only', processing_config=None,
                     embed=False, allow_remote=False, dry_run=False, time_scan=False)
    cli.cmd_ingest(args)
    with connect(library / LIB_DB_NAME) as conn:
        assert conn.execute('SELECT ocr_text FROM pages').fetchone()[0] == '正文保留，无需 OCR'


def test_ask_uses_current_space_before_any_http_request(library, monkeypatch):
    (library / 'consume' / '旧空间.txt').write_text('合成史料', encoding='utf-8')
    ingest(library, MockEngine())
    with connect(library / LIB_DB_NAME) as conn:
        with conn:
            repo.set_page_vector(conn, 1, 'unrelated-legacy-space', 3,
                                 np.asarray([1,0,0], dtype=np.float32).tobytes(), 4)
    processing.save_profile(embedding_profile())
    monkeypatch.setattr(processing.requests, 'post', lambda *a, **k: pytest.fail('未建当前空间索引却发送了请求'))
    args = Namespace(library=library, processing_profile='embedding-only',
                     processing_config=None, mock=False, allow_remote=True)
    with pytest.raises(SystemExit, match='无向量索引'):
        cli.cmd_ask(args)
    with connect(library / LIB_DB_NAME) as conn:
        assert conn.execute('SELECT model FROM page_vectors').fetchone()[0] == 'unrelated-legacy-space'


def test_cli_old_library_stops_before_consuming_files_and_upgrades_safely(library):
    with connect(library / LIB_DB_NAME) as conn:
        with conn:
            conn.execute('DROP TRIGGER page_parse_results_text_changed')
            conn.execute('DROP TABLE page_parse_results')
            conn.execute('DELETE FROM schema_migrations WHERE version=10')
    source = library / 'consume' / '需要升级.txt'
    source.write_text('完整原文', encoding='utf-8')
    with pytest.raises(SystemExit, match='sk init'):
        cli.cmd_ingest(Namespace(library=library, dry_run=False))
    assert source.read_text('utf-8') == '完整原文'
    with connect(library / LIB_DB_NAME) as conn:
        assert conn.execute('SELECT COUNT(*) FROM jobs').fetchone()[0] == 0
    conn, applied = init_library(library)
    conn.close()
    assert applied == [10]
    assert list((library / 'backups' / 'release').glob('*.zip'))


def test_schema_check_does_not_create_an_implicit_library(tmp_path):
    root = tmp_path / 'not-initialized'
    root.mkdir()
    with pytest.raises(SystemExit, match='sk init'):
        cli._require_parse_storage(root)
    assert not (root / LIB_DB_NAME).exists()


def test_cli_stats_and_list_count_only_current_space(library, capsys):
    from src.config import save_config
    from src.vectors import current_vector_space
    (library / 'consume' / '统计.txt').write_text('合成正文', encoding='utf-8')
    ingest(library, MockEngine())
    processing.save_profile(embedding_profile())
    save_config(library, {'processing':{'profile':'embedding-only'}})
    current = current_vector_space(library)
    with connect(library / LIB_DB_NAME) as conn:
        with conn:
            for name in ('old-a', 'old-b', current):
                repo.set_page_vector(conn, 1, name, 3, np.asarray([1,0,0], dtype=np.float32).tobytes(), 4)
    capsys.readouterr()
    cli.cmd_stats(Namespace(library=library, json=True))
    assert json.loads(capsys.readouterr().out)['vector']['vectorized_pages'] == 1
    cli.cmd_list(Namespace(library=library, json=True, limit=20, offset=0))
    assert json.loads(capsys.readouterr().out)['rows'][0]['vector_ratio'] == 1
    with connect(library / LIB_DB_NAME) as conn:
        with conn:
            repo.clear_page_vectors(conn, current)
    cli.cmd_stats(Namespace(library=library, json=True))
    assert json.loads(capsys.readouterr().out)['vector']['vectorized_pages'] == 0


def test_ocr_only_profile_and_bad_model_config_do_not_block_catalogue(library):
    from src.config import save_config
    from gui.catalogue_service import metadata
    (library / 'consume' / '浏览.txt').write_text('仍可检索的正文', encoding='utf-8')
    ingest(library, MockEngine())
    p = processing.default_profile()
    p.pop('embedding')
    p['id']='ocr-only'
    processing.save_profile(p)
    save_config(library, {'processing':{'profile':'ocr-only'}})
    with connect(library / LIB_DB_NAME) as conn:
        assert len(metadata(conn)) == 1
    (library / 'config.toml').write_text('[processing\n', encoding='utf-8')
    with connect(library / LIB_DB_NAME) as conn:
        assert len(metadata(conn)) == 1
