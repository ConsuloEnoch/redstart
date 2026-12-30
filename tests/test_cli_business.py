"""CLI shares frozen service snapshots, library defaults and scoped chunk vectors."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src import business_pipeline, cli, cli_business
from src.db import LIB_DB_NAME, connect, init_library
from src.ingest import ingest
from src.model_access import business, services
from src.model_access.contracts import ModelError
from src.ocr.base import PageResult
from src.ocr.mock import MockEngine


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR', str(tmp_path / 'runtime'))
    monkeypatch.setenv('PADDLE_PDX_CACHE_HOME', str(tmp_path / 'paddle-cache'))
    monkeypatch.setenv('FASTEMBED_CACHE_PATH', str(tmp_path / 'embed-cache'))
    monkeypatch.setattr(cli, '_prewarm_jieba', lambda: None)
    root = tmp_path / 'library'
    conn, _ = init_library(root);conn.close()
    return root


def args(root, **values):
    defaults = dict(library=str(root), engine='profile', processing_profile=None,
                    processing_config=None, parser_model_id=None, embedding_model_id=None,
                    ingestion_config=None, vector_dimension=None, no_ocr=False,
                    allow_remote=False, resume_job=None, dry_run=False, embed=False,
                    time_scan=False, doc=None, docs=None, doc_id=None, all=False,
                    mock=False, rebuild=False, batch=None, json=True)
    return SimpleNamespace(**(defaults | values))


def save_model(reference, kind='embedding', **values):
    return services.save_service(dict(schema_version=3, id=reference, name=reference,
        type=kind, provider='qwen' if kind == 'embedding' else 'paddleocr',
        model='text-embedding-v4' if kind == 'embedding' else 'PP-StructureV3',
        base_url='https://synthetic.invalid/v1') | values)


def save_defaults(root, config):
    with connect(root / LIB_DB_NAME) as conn:
        with conn:business.save_library_defaults(conn, config)


def load_defaults(root):
    with connect(root / LIB_DB_NAME) as conn:return business.load_library_defaults(conn)


def add_text(root, name='old', text='完全合成的旧文献内容'):
    (root / 'consume' / f'{name}.txt').write_text(text, encoding='utf-8')
    ingest(root, MockEngine())
    with connect(root / LIB_DB_NAME) as conn:
        return conn.execute('SELECT id FROM documents WHERE title=?', (name,)).fetchone()[0]


def pdf(path, pages=3):
    import pymupdf
    doc = pymupdf.open()
    for number in range(1, pages + 1):doc.new_page().insert_text((20, 20), f'Synthetic page {number}')
    doc.save(path);doc.close()
    return path


class Raw:
    def __init__(self, dimension, calls):self.dimension, self.calls = dimension, calls
    def raw(self, texts, query=False):
        self.calls.append((query, list(texts)))
        return [[1.0] + [0.0] * (self.dimension - 1) for _ in texts]
    def close(self):pass
    def set_control(self, control):self.control = control


@pytest.fixture
def cloud(monkeypatch):
    from src.model_access import cloud_protocols
    calls = {'embedding': [], 'parser': [], 'configured': [], 'destinations': []}
    class Parser:
        name = 'synthetic-parser'
        def configure_file(self, file, pages):calls['configured'].append((Path(file).name, list(pages)))
        def ocr_file_page(self, file, page):
            calls['parser'].append((Path(file).name, page))
            return PageResult(text=f'合成 OCR 第{page}页', conf=0.99)
        def close(self):pass
        def set_control(self, control):self.control = control
    def parser(service, *_args, **_kwargs):
        calls['destinations'].append(service['base_url']);return Parser()
    monkeypatch.setattr(cloud_protocols, 'create_parser', parser)
    monkeypatch.setattr(cloud_protocols, 'create_raw_embedder', lambda service, dimension, **kwargs: Raw(dimension, calls['embedding']))
    return calls


def test_new_flags_and_legacy_cannot_mix(library):
    with pytest.raises(ModelError, match='不能.*混用'):
        cli_business.uses_business(args(library, parser_model_id='ocr', processing_profile='old'))
    assert not cli_business.uses_business(args(library, engine='mock'))
    assert cli_business.uses_business(args(library, vector_dimension=64))
    assert cli_business.uses_business(args(library, vector_dimension=0))
    with pytest.raises(ModelError, match='正整数'):
        cli.cmd_ingest(args(library, resume_job=0))


@pytest.mark.parametrize('content', ['parser="wrong type"', 'ingestion="wrong type"', 'embedding="wrong type"'])
def test_invalid_recipe_shape_reports_model_error(library, tmp_path, content):
    source = tmp_path / 'invalid.toml';source.write_text(content, encoding='utf-8')
    with pytest.raises(ModelError, match='TOML 表'):
        cli.cmd_ingest(args(library, ingestion_config=str(source), no_ocr=True))


def test_defaults_row_routes_to_business_without_auto_select(library):
    save_model('unused', 'ocr')
    save_defaults(library, business.default_ingestion_config())
    assert cli_business.uses_business(args(library))
    assert not cli_business.uses_business(args(library, processing_profile='legacy'))
    pdf(library / 'consume' / 'unconfigured.pdf', 1)
    with pytest.raises(ModelError, match='先选择解析模型'):
        cli.cmd_ingest(args(library, allow_remote=True))
    assert (library / 'consume' / 'unconfigured.pdf').exists()
    with connect(library / LIB_DB_NAME) as conn:assert conn.execute('SELECT COUNT(*) FROM jobs').fetchone()[0] == 0


def test_puretext_with_unselected_parser_remembers_business_without_cloud(library, capsys, monkeypatch):
    save_defaults(library, business.default_ingestion_config())
    monkeypatch.setattr(business_pipeline, 'BusinessParser', lambda *a, **kw: cli._TextImportEngine())
    (library / 'consume' / 'synthetic.txt').write_text('合成纯文本资料', encoding='utf-8')
    cli.cmd_ingest(args(library))
    result = json.loads(capsys.readouterr().out)
    assert result['processed'] == 1 and result['status'] == 'done'
    default = load_defaults(library)
    assert default['config']['parser']['enabled'] and default['config']['parser']['model_id'] is None
    with connect(library / LIB_DB_NAME) as conn:
        snapshot = json.loads(conn.execute('SELECT params FROM jobs').fetchone()[0])['model_business']
    assert snapshot['services'] == {}


def test_ingest_scope_does_not_send_unrelated_pending_or_existing_text(library, cloud, capsys):
    old = add_text(library, 'existing', '不应向云端发送的既有正文')
    pdf(library / 'consume' / 'pending.pdf', 2)
    ingest(library, cli._TextImportEngine(), register_only=True)
    save_model('parser', 'ocr');save_model('embedding')
    pdf(library / 'consume' / 'new.pdf', 3)
    cli.cmd_ingest(args(library, parser_model_id='parser', embedding_model_id='embedding', allow_remote=True))
    result = json.loads(capsys.readouterr().out)
    assert result['processed'] == 3 and result['embedding']['embedded']
    assert len(cloud['parser']) == 3
    assert all('不应' not in text for _, batch in cloud['embedding'] for text in batch)
    with connect(library / LIB_DB_NAME) as conn:
        pending = conn.execute("SELECT COUNT(*) FROM pages WHERE ocr_status='pending'").fetchone()[0]
        sent_docs = {r[0] for r in conn.execute('SELECT DISTINCT cs.document_id FROM text_chunks c JOIN text_chunk_sets cs ON cs.id=c.set_id JOIN chunk_vectors v ON v.chunk_id=c.id')}
        params = json.loads(conn.execute('SELECT params FROM jobs').fetchone()[0])
    assert pending == 2 and old not in sent_docs
    assert len(params['source_hashes']) == 1
    assert load_defaults(library)['config']['parser']['model_id'] == 'parser'


def test_range_only_selected_ocr_pages_can_be_embedded(library, cloud, tmp_path, capsys):
    save_model('parser', 'ocr');save_model('embedding')
    config = tmp_path / 'recipe.toml'
    config.write_text('[parser]\nmodel_id="parser"\npage_range="1,3"\n[embedding]\nenabled=true\nmodel_id="embedding"\ndimension=64\n', encoding='utf-8')
    pdf(library / 'consume' / 'synthetic.pdf', 3)
    cli.cmd_ingest(args(library, ingestion_config=str(config), allow_remote=True))
    result = json.loads(capsys.readouterr().out)
    assert result['processed'] == 2
    assert [page for _, page in cloud['parser']] == [1, 3]
    assert len(cloud['embedding']) == 2  # An unselected page is a hard chunk boundary.
    with connect(library / LIB_DB_NAME) as conn:
        spans = {r[0] for r in conn.execute('SELECT p.page_no FROM chunk_spans s JOIN pages p ON p.id=s.page_id')}
    assert spans == {1, 3}


def test_preflight_range_rejects_before_acceptance(library, cloud, tmp_path):
    save_model('parser', 'ocr')
    config = tmp_path / 'recipe.toml'
    config.write_text('[parser]\nmodel_id="parser"\npage_range="4"\n', encoding='utf-8')
    source = pdf(library / 'consume' / 'synthetic.pdf', 3)
    with pytest.raises(ModelError, match='页码'):
        cli.cmd_ingest(args(library, ingestion_config=str(config), allow_remote=True))
    assert source.exists() and not cloud['parser']
    with connect(library / LIB_DB_NAME) as conn:assert conn.execute('SELECT COUNT(*) FROM jobs').fetchone()[0] == 0


def test_dry_run_no_remote_and_no_default_write(library, tmp_path, capsys):
    save_model('parser', 'ocr')
    source = pdf(library / 'consume' / 'synthetic.pdf', 2)
    cli.cmd_ingest(args(library, parser_model_id='parser', dry_run=True))
    result = json.loads(capsys.readouterr().out)
    assert result['dry_run'] and result['source_files'] == 1 and source.exists()
    with connect(library / LIB_DB_NAME) as conn:
        assert conn.execute('SELECT COUNT(*) FROM jobs').fetchone()[0] == 0
        assert conn.execute('SELECT COUNT(*) FROM library_ingestion_defaults').fetchone()[0] == 0


def test_remote_consent_precedes_file_move_and_defaults(library, cloud):
    save_model('parser', 'ocr')
    source = pdf(library / 'consume' / 'synthetic.pdf', 1)
    with pytest.raises(ModelError, match='allow-remote'):
        cli.cmd_ingest(args(library, parser_model_id='parser'))
    assert source.exists() and cloud['parser'] == []
    with connect(library / LIB_DB_NAME) as conn:assert conn.execute('SELECT COUNT(*) FROM jobs').fetchone()[0] == 0


def test_embed_uses_shared_defaults_but_preserves_import_switches(library, cloud, capsys):
    save_model('embedding')
    add_text(library)
    saved = business.default_ingestion_config()
    saved['parser']['enabled'] = False
    saved['embedding'].update(model_id='embedding', enabled=False, dimension=64)
    save_defaults(library, saved)
    cli.cmd_embed(args(library, allow_remote=True))
    result = json.loads(capsys.readouterr().out)
    assert result['embedded'] == 1 and result['status'] == 'done'
    default = load_defaults(library)
    assert default['config'] == saved
    assert default['index_config']['model_id'] == 'embedding' and default['index_config']['dimension'] == 64
    assert default['index_space_id'].startswith('space-v3:')


def test_toml_business_budget_drives_auto_chunks_and_saved_index(library,cloud,tmp_path,capsys):
    save_model('embedding');add_text(library,text='合成文本预算验收'*45)
    source=tmp_path/'budget.toml'
    source.write_text('[embedding]\nmodel_id="embedding"\ndimension=64\nmax_input_tokens=64\n[embedding.text_chunking]\nmode="auto"\n',encoding='utf-8')
    cli.cmd_embed(args(library,ingestion_config=str(source),allow_remote=True))
    result=json.loads(capsys.readouterr().out)
    assert result['status']=='done' and result['embedded']>1
    assert all(len(text.encode('utf-8'))+16<=64 for _,batch in cloud['embedding'] for text in batch)
    saved=load_defaults(library)['index_config']
    assert saved['max_input_tokens']==64 and saved['text_chunking']=={'mode':'auto','size':12,'overlap':1}
    with connect(library/LIB_DB_NAME) as conn:
        snapshot=json.loads(conn.execute("SELECT params FROM jobs WHERE kind='embed'").fetchone()[0])['model_business']
    assert snapshot['config']['embedding']['max_input_tokens']==64
    assert snapshot['effective']['embedding']['max_input_tokens']==64


def test_explicit_embedding_dimension_invalid_is_not_silently_changed(library, cloud):
    save_model('embedding')
    add_text(library)
    with pytest.raises(ModelError, match='向量维度'):
        cli.cmd_embed(args(library, embedding_model_id='embedding', vector_dimension=7, allow_remote=True))
    assert not cloud['embedding']


def test_empty_consume_pending_notice_and_scope(library, cloud, capsys):
    save_model('parser', 'ocr')
    pdf(library / 'consume' / 'pending.pdf', 2)
    ingest(library, cli._TextImportEngine(), register_only=True)
    saved = business.default_ingestion_config();saved['parser']['model_id'] = 'parser'
    save_defaults(library, saved)
    cli.cmd_ingest(args(library, allow_remote=True))
    output = capsys.readouterr()
    assert 'consume 为空' in output.err
    assert json.loads(output.out)['processed'] == 2 and len(cloud['parser']) == 2


def test_resume_freezes_old_endpoint_and_does_not_send_new_consume(library, cloud, capsys):
    saved = save_model('parser', 'ocr')
    source = pdf(library / 'consume' / 'original.pdf', 1)
    from src.ingest import sha256_of
    digest = sha256_of(source)
    config = business.default_ingestion_config();config['parser']['model_id'] = 'parser'
    snapshot = business.resolve_ingestion_config(config)
    with connect(library / LIB_DB_NAME) as conn:
        job_id = business_pipeline.accept_job(conn, 'ingest', snapshot, params={'source_hashes': [digest]})
    services.save_service(saved | {'base_url': 'https://changed.invalid/v1'})
    unrelated = pdf(library / 'consume' / 'unrelated.pdf', 1)
    (library / 'consume' / 'unrelated-corrupt.pdf').write_bytes(b'not-a-pdf')
    cli.cmd_ingest(args(library, resume_job=job_id, allow_remote=True))
    result = json.loads(capsys.readouterr().out)
    assert result['job_id'] == job_id and result['processed'] == 1
    assert cloud['destinations'] == ['https://synthetic.invalid/v1']
    assert unrelated.exists() and len(cloud['parser']) == 1
    assert load_defaults(library)['config'] == config
    with connect(library / LIB_DB_NAME) as conn:assert conn.execute('SELECT COUNT(*) FROM jobs').fetchone()[0] == 1


def test_resume_rejects_new_overrides_or_unscoped_old_job(library):
    with pytest.raises(ModelError, match='不能同时传'):
        cli.cmd_ingest(args(library, resume_job=1, parser_model_id='new'))
    with connect(library / LIB_DB_NAME) as conn:
        job_id = business_pipeline.accept_job(conn, 'ingest', {'config': business.default_ingestion_config(), 'services': {}})
    with pytest.raises(ModelError, match='缺少可核验'):
        cli.cmd_ingest(args(library, resume_job=job_id, allow_remote=True))


def test_recipe_new_custom_model_uses_measured_default_when_dimension_omitted(library, cloud, tmp_path, capsys):
    value = save_model('measured', provider='custom', model='synthetic', capabilities={'max_input_tokens': 8192})
    services.record_test_result(value['id'], {'success': True, 'actual_dim': 3})
    saved = business.default_ingestion_config();saved['parser']['enabled'] = False
    save_defaults(library, saved)
    add_text(library)
    config = tmp_path / 'custom.toml'
    config.write_text('[embedding]\nmodel_id="measured"\n', encoding='utf-8')
    cli.cmd_embed(args(library, ingestion_config=str(config), allow_remote=True))
    result = json.loads(capsys.readouterr().out)
    assert result['dim'] == 3 and load_defaults(library)['index_config']['dimension'] == 3


def test_ocr_failure_is_partial_and_no_failed_text_is_embedded(library, cloud, monkeypatch, capsys):
    save_model('parser', 'ocr');save_model('embedding')
    pdf(library / 'consume' / 'synthetic.pdf', 1)
    from src.model_access import cloud_protocols
    class FailedParser:
        name = 'synthetic-failure'
        def configure_file(self, file, pages):pass
        def ocr_file_page(self, file, page):raise ModelError('合成解析失败')
        def close(self):pass
    monkeypatch.setattr(cloud_protocols, 'create_parser', lambda *a, **kw: FailedParser())
    with pytest.raises(SystemExit) as exc:
        cli.cmd_ingest(args(library, parser_model_id='parser', embedding_model_id='embedding', allow_remote=True))
    assert exc.value.code == 2 and not cloud['embedding']
    assert json.loads(capsys.readouterr().out)['status'] == 'partial'


def test_keyboard_interrupt_preserves_cancelled_job(library, cloud, monkeypatch):
    save_model('embedding');add_text(library)
    monkeypatch.setattr(business_pipeline, 'embed_business', lambda *a, **kw: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(SystemExit) as exc:
        cli.cmd_embed(args(library, embedding_model_id='embedding', allow_remote=True))
    assert exc.value.code == 130
    with connect(library / LIB_DB_NAME) as conn:
        assert conn.execute('SELECT status FROM jobs').fetchone()[0] == 'cancelled'
        assert conn.execute('SELECT COUNT(*) FROM pages WHERE ocr_status="done"').fetchone()[0] == 1


def test_embed_failure_marks_parent_partial_and_keeps_text(library, cloud, monkeypatch):
    save_model('embedding')
    (library / 'consume' / 'synthetic.txt').write_text('模型失败前已入库的正文', encoding='utf-8')
    monkeypatch.setattr(business_pipeline, 'embed_business', lambda *a, **kw: (_ for _ in ()).throw(ModelError('合成失败')))
    with pytest.raises(ModelError, match='合成失败'):
        cli.cmd_ingest(args(library, embedding_model_id='embedding', no_ocr=True, allow_remote=True))
    with connect(library / LIB_DB_NAME) as conn:
        assert conn.execute('SELECT status FROM jobs').fetchone()[0] == 'partial'
        assert conn.execute('SELECT ocr_text FROM pages').fetchone()[0] == '模型失败前已入库的正文'


def test_ask_follows_current_index_even_when_import_embedding_off(library, cloud, monkeypatch, capsys):
    save_model('embedding');save_model('unused')
    add_text(library)
    cli.cmd_embed(args(library, embedding_model_id='embedding', vector_dimension=64, allow_remote=True))
    capsys.readouterr()
    saved = load_defaults(library)['config'];saved['embedding'].update(enabled=False, model_id='unused')
    save_defaults(library, saved)
    seen = []
    monkeypatch.setattr(cli, '_ask_with_embedder', lambda args, embedder: seen.append((embedder.service['id'], embedder.dim)))
    cli.cmd_ask(args(library, cmd='ask', allow_remote=True))
    assert seen == [('embedding', 64)]
    with pytest.raises(ModelError, match='当前检索索引一致'):
        cli.cmd_ask(args(library, cmd='ask', embedding_model_id='unused', allow_remote=True))
    with pytest.raises(ModelError, match='allow-remote'):
        cli.cmd_ask(args(library, cmd='ask'))


def test_ask_can_retrieve_surviving_chunks_when_all_pages_only_partly_covered(library, cloud, monkeypatch, capsys):
    from src.llm.mock import MockLLM
    from src.vectors import vector_stats
    save_model('embedding');add_text(library, text='合成正文ABC' * 180)
    cli.cmd_embed(args(library, embedding_model_id='embedding', vector_dimension=64, allow_remote=True))
    capsys.readouterr()
    with connect(library / LIB_DB_NAME) as conn:
        conn.execute("UPDATE text_chunks SET state='stale' WHERE id=(SELECT id FROM text_chunks ORDER BY ordinal LIMIT 1)")
    assert vector_stats(library)['vectorized_pages'] == 0
    assert vector_stats(library)['partial_pages'] == 1
    monkeypatch.setattr(cli, '_provider_or_exit', lambda _: MockLLM(['根据保留的正文证据作答 [1]。']))
    cli.cmd_ask(args(library, cmd='ask', allow_remote=True, question='合成正文', top_k=8,
                     tag=None, type=None, year=None, confirmed_only=False))
    result = json.loads(capsys.readouterr().out)
    assert result['sources'] and result['sources'][0]['chunk_id']
    assert result['sources'][0]['page_nos'] == [1]


def test_attach_new_service_updates_index_not_import_defaults(library, cloud, tmp_path, capsys):
    doc = add_text(library)
    save_model('embedding')
    before = business.default_ingestion_config();before['parser']['enabled'] = False
    save_defaults(library, before)
    source = tmp_path / 'attachment.txt';source.write_text('挂载的合成正文', encoding='utf-8')
    cli.cmd_attach(args(library, doc_id=doc, file=str(source), embedding_model_id='embedding', vector_dimension=64, allow_remote=True))
    result = json.loads(capsys.readouterr().out)
    assert result['attached'] and result['embedding']['embedded']
    assert load_defaults(library)['config'] == before
    assert load_defaults(library)['index_config']['model_id'] == 'embedding'


def test_reocr_does_not_turn_on_import_parser(library, cloud, capsys):
    pdf(library / 'consume' / 'old.pdf', 1)
    ingest(library, MockEngine())
    save_model('parser', 'ocr')
    before = business.default_ingestion_config();before['parser']['enabled'] = False
    save_defaults(library, before)
    with connect(library / LIB_DB_NAME) as conn:doc = conn.execute('SELECT id FROM documents').fetchone()[0]
    cli.cmd_reocr(args(library, doc_id=doc, parser_model_id='parser', allow_remote=True))
    assert json.loads(capsys.readouterr().out)['processed'] == 1
    assert load_defaults(library)['config'] == before


def test_services_import_list_test_archive_no_private_output(library, tmp_path, monkeypatch, capsys):
    source = tmp_path / 'model.toml'
    source.write_text('schema_version=3\nid="imported"\nname="Synthetic"\ntype="embedding"\nprovider="qwen"\nmodel="text-embedding-v4"\nbase_url="https://synthetic.invalid/v1"\nkey_env="SYNTHETIC_PRIVATE_ENV_NAME"\n', encoding='utf-8')
    base = dict(source=str(source), json=True, allow_remote=False)
    cli.cmd_models(SimpleNamespace(action='service-import', **base))
    imported = json.loads(capsys.readouterr().out)
    assert imported['services'][0]['key_set']
    cli.cmd_models(SimpleNamespace(action='services', **base))
    public = capsys.readouterr().out
    assert 'SYNTHETIC_PRIVATE_ENV_NAME' not in public and 'key_ref' not in public
    from src import service_test
    seen = []
    monkeypatch.setattr(service_test, 'test_service', lambda value: seen.append(value) or {'success': True, 'actual_dim': 1024})
    with pytest.raises(ModelError, match='allow-remote'):
        cli.cmd_models(SimpleNamespace(action='service-test', source='imported', json=True))
    cli.cmd_models(SimpleNamespace(action='service-test', source='imported', json=True, allow_remote=True))
    assert json.loads(capsys.readouterr().out)['success'] and seen[0]['capabilities']['default_dimension'] == 1024
    cli.cmd_models(SimpleNamespace(action='service-archive', source='imported', json=True))
    assert json.loads(capsys.readouterr().out)['archived']


def test_argparse_accepts_refs_and_resume_without_old_profile(monkeypatch, library):
    seen = []
    monkeypatch.setattr(cli, 'cmd_ingest', lambda values: seen.append(values))
    monkeypatch.setattr('sys.argv', ['sk', 'ingest', str(library), '--parser-model-id', 'parser', '--embedding-model-id', 'embedding', '--vector-dimension', '64', '--allow-remote'])
    cli.main()
    assert seen[0].parser_model_id == 'parser' and seen[0].embedding_model_id == 'embedding'
    monkeypatch.setattr('sys.argv', ['sk', 'ingest', str(library), '--resume-job', '12', '--allow-remote'])
    cli.main()
    assert seen[-1].resume_job == 12
