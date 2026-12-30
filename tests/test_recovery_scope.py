"""Synthetic restart and source-ownership checks for batch and single retry."""
from contextlib import closing
import uuid

import pytest

from gui import document_imports
from gui.desktop_service import DesktopService, StoreOnlyEngine
from gui.task_batches import operate
from gui.tasks import TaskManager
from src.db import connect, LIB_DB_NAME
from src.ingest import ingest
from src.model_access import business, services
from src.model_access.contracts import ModelError
from test_cloud_protocols import pdf, server
from test_desktop_service import finish, plan
from test_document_imports import submit
from test_recoverable_tasks import desktop


def defer(app, monkeypatch, sources, options=None):
    """Leave the original admission committed, as after losing a dispatcher."""
    preview = plan(app, app.tasks, sources)
    assignments = [{'id': row['id'], 'title': 'Original', 'group_id': 'one',
                    **({'body_source': 'ocr'} if options else {})} for row in preview['units']]
    with monkeypatch.context() as patch:
        patch.setattr(document_imports, '_schedule', lambda *args: [])
        receipt = submit(app, preview, assignments, 'profile' if options else 'text', options)
    return receipt['submission_id'], receipt['tasks'][0]['job_id']


@pytest.mark.parametrize('batch', [True, False])
def test_resume_unregistered_pdf_uses_original_range_and_ignores_attachment_pages(tmp_path, monkeypatch, batch):
    app, _ = desktop(tmp_path, monkeypatch)
    attachment = tmp_path / 'note.txt'
    attachment.write_text('Only one attachment page', encoding='utf-8')
    with server() as state:
        model = services.save_service({'id': 'range-parser', 'name': 'Synthetic parser', 'type': 'ocr',
                                       'provider': 'paddleocr', 'model': 'PP-StructureV3', 'base_url': state['url']})
        config = business.default_ingestion_config()
        config['parser'].update(model_id=model['id'], page_range='2')
        sid, job = defer(app, monkeypatch, [pdf(tmp_path / 'book.pdf', 3), attachment],
                         {'ingestion': config, 'remote_confirmed': True})
        cold = DesktopService(TaskManager())
        cold.open(str(app.root))
        row = cold.pending_imports(cold.generation)['rows'][0]
        assert row['retryable'] and row['missing_pages'] == 1
        assert not state['calls']
        if batch:
            result = operate(cold, cold.generation, sid, 'recover', [job], True)
            assert result['applied'] == 1 and result['blocked'] == 0
        else:
            cold.retry_import(cold.generation, job, {'remote_confirmed': True})
        finish(cold.tasks)
        assert [item['values'] for item in state['jobs'].values()] == [['Physical 2']]
        with closing(connect(app.root / LIB_DB_NAME)) as conn:
            assert [row[0] for row in conn.execute('SELECT ocr_status FROM pages ORDER BY page_no')] == [
                'pending', 'done', 'pending']
        with pytest.raises(ModelError, match='刷新'):
            cold.retry_import(cold.generation, job, {'remote_confirmed': True})
        assert len(state['jobs']) == 1


def assert_blocked(app, sid, job):
    row = next(item for item in app.pending_imports(app.generation)['rows'] if item['job_id'] == job)
    assert not row['retryable']
    before = app.history(app.generation)['total']
    result = operate(app, app.generation, sid, 'recover', [job], True)
    assert result['blocked'] == 1 and result['applied'] == 0
    with pytest.raises(ModelError):
        app.retry_import(app.generation, job, {'remote_confirmed': True})
    assert not app.tasks.active
    assert app.history(app.generation)['total'] == before


@pytest.mark.parametrize('condition', ['removed', 'other_owner'])
def test_recovery_does_not_append_a_partially_colliding_manifest_to_another_document(tmp_path, monkeypatch, condition):
    app, _ = desktop(tmp_path, monkeypatch)
    first, second = tmp_path / 'first.txt', tmp_path / 'second.txt'
    first.write_text('First synthetic body')
    second.write_text('Second synthetic body')
    sid, job = defer(app, monkeypatch, [first, second])
    if condition == 'removed':
        first.unlink()
    else:
        (app.root / 'consume' / 'other.txt').write_bytes(first.read_bytes())
        ingest(app.root, StoreOnlyEngine(), register_only=True)
    assert_blocked(app, sid, job)
    assert app.snapshot()['counts']['files'] == int(condition == 'other_owner')


@pytest.mark.parametrize('condition', ['missing_file', 'missing_page', 'deleted_document', 'reimported'])
def test_registered_source_cannot_be_replaced_by_the_original_external_copy(tmp_path, monkeypatch, condition):
    app, tasks = desktop(tmp_path, monkeypatch)
    source = tmp_path / 'external.txt'
    source.write_text('First page\fSecond page')

    def register():
        preview = plan(app, tasks, [source])
        receipt = submit(app, preview, [{'id': preview['units'][0]['id'], 'title': 'Example'}])
        finish(tasks)
        return receipt['submission_id'], receipt['tasks'][0]['job_id']

    sid, job = register()
    with closing(connect(app.root / LIB_DB_NAME)) as conn, conn:
        conn.execute("UPDATE jobs SET status='partial' WHERE id=?", (job,))
        if condition == 'missing_file':
            (app.root / conn.execute('SELECT file_path FROM files').fetchone()[0]).unlink()
        elif condition == 'missing_page':
            conn.execute('DELETE FROM pages WHERE page_no=1')
        else:
            conn.execute('DELETE FROM documents')
    if condition == 'reimported':
        register()
    assert source.is_file()
    assert_blocked(app, sid, job)


def test_supplement_does_not_treat_a_missing_target_as_success(tmp_path, monkeypatch):
    from gui.business_actions import submit_process
    app, tasks = desktop(tmp_path, monkeypatch)
    pdf(app.root / 'consume' / 'original.pdf', 3)
    ingest(app.root, StoreOnlyEngine(), register_only=True)
    model = services.save_service({'id': 'target-parser', 'name': 'Synthetic parser', 'type': 'ocr',
                                   'provider': 'paddleocr', 'model': 'PP-StructureV3',
                                   'base_url': 'https://synthetic.invalid'})
    config = business.default_ingestion_config()
    config['parser'].update(model_id=model['id'], page_range='2')
    sid = uuid.uuid4().hex
    with monkeypatch.context() as patch:
        patch.setattr(tasks, 'start_durable_batch', lambda _: [])
        receipt = submit_process(app, app.generation, [1], 'ocr', {
            'ingestion': config, 'remote_confirmed': True, 'ocr_reprocess': {'scope': 'selected_pages'},
        }, sid)
    with closing(connect(app.root / LIB_DB_NAME)) as conn, conn:
        conn.execute('DELETE FROM pages WHERE page_no=2')
    assert_blocked(app, sid, receipt['tasks'][0]['job_id'])


def test_registration_racing_with_queued_recovery_is_not_adopted(tmp_path, monkeypatch):
    app, tasks = desktop(tmp_path, monkeypatch)
    source = tmp_path / 'source.txt'
    source.write_text('Duplicated after confirmation')
    sid, job = defer(app, monkeypatch, [source])
    schedule = document_imports._schedule
    originals = []

    def insert_first(*args):
        (app.root / 'consume' / 'other.txt').write_bytes(source.read_bytes())
        ingest(app.root, StoreOnlyEngine(), register_only=True)
        with closing(connect(app.root / LIB_DB_NAME)) as conn:
            originals.extend(map(dict, conn.execute('SELECT * FROM pages')))
        return schedule(*args)

    monkeypatch.setattr('gui.task_batches._schedule', insert_first)
    assert operate(app, app.generation, sid, 'recover', [job], True)['applied'] == 1
    finish(tasks)
    with closing(connect(app.root / LIB_DB_NAME)) as conn:
        assert conn.execute("SELECT status FROM jobs WHERE kind='ingest' ORDER BY id DESC").fetchone()[0] == 'failed'
        assert len(originals) == 1 and list(map(dict, conn.execute('SELECT * FROM pages'))) == originals
