from contextlib import closing
import json
from pathlib import Path
import sqlite3

import pytest

from gui.desktop_service import DesktopService
from gui.reader_service import dispatch, close_monitor
from gui.tasks import TaskManager
from src import reader, reader_drafts, repo
from src.db import LIB_DB_NAME, connect, init_library, run_migrations, MIGRATIONS_DIR
from src.textnorm import prepare_for_index


@pytest.fixture
def library(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    monkeypatch.setenv('SK_RUNTIME_DIR', str(runtime))
    root = tmp_path / 'library'
    conn, _ = init_library(root)
    try:
        with conn:
            did = repo.create_document(conn, 'Synthetic reader')
            original = root / 'storage' / 'originals' / 'source.txt'
            original.write_text('原件不改写', encoding='utf-8')
            fid = repo.add_file(conn, did, 'original', 'storage/originals/source.txt', '.txt', reader.text_hash('原件不改写'))
            repo.ensure_page_placeholder(conn, did, 1, fid)
            page = repo.get_page(conn, did, 1)
            text = '甲𠮷乙\n铁路运输史料。'
            norm, seg = prepare_for_index(text)
            repo.fill_page(conn, page['id'], text=text, norm=norm, seg=seg, engine='synthetic', conf=1)
            reader.link_source(conn, page['id'], fid, 1)
            repo.update_document_status(conn, did)
    finally:
        conn.close()
    return root


@pytest.fixture
def desktop(library):
    service = DesktopService(TaskManager())
    service.open(str(library))
    yield service
    close_monitor(service)


def request(desktop, method, **params):
    return dispatch(desktop, 'reader.' + method, {'generation': desktop.generation, 'doc_id': 1, 'page_id': 1, **params})


def test_hit_preview_reads_are_scoped_to_library_and_document_identity(desktop):
    identity=request(desktop,'identity')
    result=request(desktop,'hit-pages',pages=[1],query={'keyword':'铁路'},document_uuid=identity['doc']['uuid'],library_uuid=identity['libraryUuid'])
    assert result['rows'][0]['pageNo']==1
    assert any(segment['hit'] and segment['text']=='铁路' for segment in result['rows'][0]['segments'])
    with pytest.raises(ValueError,match='资料库'):
        request(desktop,'hit-pages',pages=[1],query={},library_uuid='other-library')
    with pytest.raises(ValueError,match='身份'):
        request(desktop,'hit-pages',pages=[1],query={},document_uuid='old-document')


def test_identity_is_persistent_not_reused_and_insert_fts_safe(library):
    from gui.catalogue_service import metadata
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        first = reader.page_identity(conn, 1, 1)
        first_catalogue = metadata(conn, 1)[1]
        assert first_catalogue['uuid'] == first['documentUuid']
        assert first['libraryUuid'] and first['pageUuid'] and first['textFormat'] == 'plain'
        assert first['sourceRefs'] == [{'fileId': 1, 'sourcePageNo': 1, 'role': 'body'}]
        assert conn.execute('SELECT count(*) FROM pages_fts WHERE pages_fts MATCH ?', ('铁路',)).fetchone()[0] == 1
        conn.execute('DELETE FROM documents WHERE id=1')
        assert repo.create_document(conn, 'Replacement') == 1
        repo.ensure_page_placeholder(conn, 1, 1, None)
        replacement = reader.page_identity(conn, 1, 1)
        replacement_catalogue = metadata(conn, 1)[1]
        assert replacement_catalogue['uuid'] == replacement['documentUuid']
        assert replacement_catalogue['uuid'] != first_catalogue['uuid']
        assert replacement['documentUuid'] != first['documentUuid']
        assert replacement['pageUuid'] != first['pageUuid']
        assert replacement['libraryUuid'] == first['libraryUuid']
        with pytest.raises(sqlite3.IntegrityError, match='immutable'):
            conn.execute("UPDATE pages SET uuid='reused' WHERE id=1")


def test_navigation_writes_reject_a_reused_document_id(desktop, library):
    old_uuid = request(desktop, 'identity')['doc']['uuid']
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        conn.execute('DELETE FROM documents WHERE id=1')
        assert repo.create_document(conn, 'Replacement document') == 1
        repo.ensure_page_placeholder(conn, 1, 1, None)
    for method, values in [('labels-set', {'scan_page_no': 1, 'label': 'wrong target'}),
                           ('outline-upsert', {'title': 'wrong target', 'page_no': 1})]:
        with pytest.raises(ValueError, match='身份已改变'):
            request(desktop, method, document_uuid=old_uuid, **values)
    with closing(connect(library / LIB_DB_NAME)) as conn:
        assert conn.execute('SELECT COUNT(*) FROM bookmarks').fetchone()[0] == 0
        assert conn.execute('SELECT COUNT(*) FROM page_labels').fetchone()[0] == 0


def test_discard_keeps_only_a_tombstone_not_draft_extracts(desktop):
    identity = request(desktop, 'identity')['pages'][0]
    mark = {'id': 'draft-note', 'kind': 'note', 'note': 'synthetic note', 'exact': '待',
            'ranges': [{'start': 0, 'end': 1}], 'prefix': '', 'suffix': '',
            'textVersion': identity['textVersion'], 'status': 'resolved'}
    assert request(desktop, 'draft-put', draft_id='discarded-note', seq=1, text='待丢弃草稿',
                   base_version=identity['textVersion'], annotations=[mark])['saved']
    assert request(desktop, 'draft-discard', draft_id='discarded-note', seq=1)['discarded']
    with closing(sqlite3.connect(reader_drafts.store_path())) as conn:
        row = conn.execute('SELECT text,annotations_json,state FROM drafts WHERE draft_id=?', ('discarded-note',)).fetchone()
        assert row == ('', '[]', 'closed')
    late = request(desktop, 'draft-put', draft_id='discarded-note', seq=2, text='迟到的草稿', base_version=identity['textVersion'])
    assert late['closed'] and not late['saved']


def test_commit_conflict_idempotency_previous_and_restore(desktop, library):
    base = request(desktop, 'identity')['pages'][0]['textVersion']
    first = request(desktop, 'commit', expected_version=base, commit_id='save1', text='新正文铁路')
    assert first['saved'] and first['previousAvailable']
    repeated = request(desktop, 'commit', expected_version=base, commit_id='save1', text='新正文铁路')
    assert repeated['replayed']
    with pytest.raises(ValueError, match='不同内容'):
        request(desktop, 'commit', expected_version=base, commit_id='save1', text='不同')
    conflict = request(desktop, 'commit', expected_version=base, commit_id='save2', text='迟到覆盖')
    assert conflict['conflict'] and conflict['text'] == '新正文铁路'
    previous = request(desktop, 'previous')
    assert previous['text'] == '甲𠮷乙\n铁路运输史料。'
    restored = request(desktop, 'restore', expected_version=first['textVersion'], previous_version=previous['textVersion'], commit_id='restore1')
    assert restored['text'] == previous['text']
    assert request(desktop, 'restore', expected_version=first['textVersion'], previous_version=previous['textVersion'], commit_id='restore1')['replayed']
    with closing(connect(library / LIB_DB_NAME)) as conn:
        assert conn.execute('SELECT count(*) FROM page_previous_text').fetchone()[0] == 1
        assert conn.execute('SELECT text FROM page_previous_text').fetchone()[0] == '新正文铁路'


def test_save_rollback_keeps_fts_previous_and_annotations(library):
    with closing(connect(library / LIB_DB_NAME)) as conn:
        page = reader.target_page(conn, 1, page_id=1)
        with pytest.raises(RuntimeError):
            with conn:
                reader.save_text(conn, page, '撤销的修改', expected_version=reader.text_hash(page['ocr_text']), commit_id='rollback')
                raise RuntimeError('abort')
        assert repo.get_page(conn, 1, 1)['ocr_text'] == page['ocr_text']
        assert conn.execute('SELECT count(*) FROM page_previous_text').fetchone()[0] == 0
        assert conn.execute('SELECT count(*) FROM reader_commits').fetchone()[0] == 0
        assert conn.execute('SELECT count(*) FROM pages_fts WHERE pages_fts MATCH ?', ('铁路',)).fetchone()[0] == 1


def test_annotations_count_codepoints_reanchor_and_invalidate_vectors(desktop, library):
    base = request(desktop, 'identity')['pages'][0]['textVersion']
    mark = request(desktop, 'annotations-upsert', annotation={'ranges': [{'start': 1, 'end': 2}], 'exact': '𠮷', 'textVersion': base, 'kind': 'underline', 'color': 'yellow'})
    assert mark['row']['exact'] == '𠮷'
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        conn.execute("INSERT INTO page_vectors(page_id,model,dim,vec,text_len) VALUES(1,'test',1,?,3)", (b'\0' * 4,))
    saved = request(desktop, 'commit', expected_version=base, commit_id='change-mark', text='甲𠮷乙\n铁路运输史料。附记')
    assert saved['annotations'][0]['status'] == 'resolved'
    with closing(connect(library / LIB_DB_NAME)) as conn:
        assert conn.execute('SELECT count(*) FROM page_vectors').fetchone()[0] == 0
        assert conn.execute('SELECT stale FROM page_parse_results').fetchone()[0] == 1
    removed = request(desktop, 'commit', expected_version=saved['textVersion'], commit_id='remove-quote', text='无旧摘录')
    assert removed['annotations'][0]['status'] == 'orphaned'
    stale = request(desktop, 'annotations-upsert', annotation={'ranges': [{'start': 0, 'end': 1}], 'exact': '无', 'textVersion': base})
    assert stale['conflict']


def test_selector_never_guesses_repeated_quote():
    assert reader.resolve_selector('同文同文', {'exact': '同文', 'ranges': [{'start': 0, 'end': 2}]})['status'] == 'needs_review'
    assert reader.resolve_selector('前同文后', {'exact': '同文', 'prefix': '前', 'suffix': '后', 'ranges': []}) == {'status': 'resolved', 'ranges': [{'start': 1, 'end': 3}]}


def test_draft_chunk_staging_seq_tombstone_and_formal_isolation(desktop, library):
    base = request(desktop, 'identity')['pages'][0]['textVersion']
    assert request(desktop, 'draft-put', draft_id='draft1', seq=1, base_version=base, text='第一草稿')['saved']
    assert request(desktop, 'draft-put', draft_id='draft1', seq=2, base_version=base, text='甲𠮷', complete=False, total_chars=4)['staged']
    assert request(desktop, 'draft-get', draft_id='draft1')['draft']['text'] == '第一草稿'
    assert request(desktop, 'draft-put', draft_id='draft1', seq=2, base_version=base, text='乙丙', offset=2, total_chars=4)['saved']
    assert request(desktop, 'draft-get', draft_id='draft1')['draft']['text'] == '甲𠮷乙丙'
    assert request(desktop, 'draft-discard', draft_id='draft1', seq=1)['stale']
    assert request(desktop, 'draft-discard', draft_id='draft1', seq=2)['discarded']
    assert request(desktop, 'draft-put', draft_id='draft1', seq=3, base_version=base, text='迟到')['closed']
    assert request(desktop, 'draft-discard', draft_id='not-yet-received', seq=4)['discarded']
    assert request(desktop, 'draft-put', draft_id='not-yet-received', seq=1, base_version=base, text='迟到')['closed']
    with closing(connect(library / LIB_DB_NAME)) as conn:
        assert reader.text_hash(repo.get_page(conn, 1, 1)['ocr_text']) == base
        assert conn.execute('SELECT count(*) FROM page_previous_text').fetchone()[0] == 0


def test_commit_from_draft_closes_only_committed_sequence(desktop):
    base = request(desktop, 'identity')['pages'][0]['textVersion']
    request(desktop, 'draft-put', draft_id='commit-draft', seq=1, base_version=base, text='手动提交')
    saved = request(desktop, 'commit', expected_version=base, commit_id='draft-commit', draft_id='commit-draft', seq=1)
    assert saved['saved'] and saved['draftClosed']
    assert request(desktop, 'draft-get', draft_id='commit-draft')['draft'] is None
    assert request(desktop, 'commit', expected_version=base, commit_id='draft-commit', draft_id='commit-draft', seq=1)['replayed']


def test_commit_rejects_mixed_text_and_foreign_draft_before_formal_write(desktop, library, tmp_path):
    other = tmp_path / 'other-library'
    conn, _ = init_library(other)
    try:
        with conn:
            doc = repo.create_document(conn, 'Other library')
            repo.ensure_page_placeholder(conn, doc, 1, None)
        identity = reader.page_identity(conn, doc, 1) | {'docId': doc}
    finally:
        conn.close()
    reader_drafts.put(identity, other, 'foreign-draft', 1, 'Other unsaved draft', reader.text_hash(''))
    base = request(desktop, 'identity')['pages'][0]['textVersion']
    with pytest.raises(ValueError, match='不能同时'):
        request(desktop, 'commit', expected_version=base, commit_id='mixed-input', text='Must not commit', draft_id='foreign-draft', seq=1)
    assert request(desktop, 'identity')['pages'][0]['textVersion'] == base
    with closing(connect(library / LIB_DB_NAME)) as conn:
        assert conn.execute('SELECT count(*) FROM reader_commits WHERE commit_id=?', ('mixed-input',)).fetchone()[0] == 0
    assert reader_drafts.get(identity['libraryUuid'], other, 'foreign-draft')['draft']['text'] == 'Other unsaved draft'


@pytest.mark.parametrize('failure', [ValueError('cleanup conflict'), RuntimeError('recovery store unavailable')])
def test_post_commit_draft_cleanup_failure_still_reports_saved(desktop, monkeypatch, failure):
    base = request(desktop, 'identity')['pages'][0]['textVersion']
    request(desktop, 'draft-put', draft_id='cleanup-draft', seq=1, base_version=base, text='Committed independently')
    def fail_cleanup(*args, **kwargs):
        raise failure
    monkeypatch.setattr(reader_drafts, 'discard', fail_cleanup)
    saved = request(desktop, 'commit', expected_version=base, commit_id='cleanup-commit', draft_id='cleanup-draft', seq=1)
    assert saved['saved'] and saved['draftClosed'] is False and saved['draftWarning']
    assert saved['text'] == 'Committed independently'
    replayed = request(desktop, 'commit', expected_version=base, commit_id='cleanup-commit', draft_id='cleanup-draft', seq=1)
    assert replayed['saved'] and replayed['replayed'] and replayed['draftClosed'] is False


def test_draft_restores_mapped_annotations_and_publishes_atomically(desktop):
    base = request(desktop, 'identity')['pages'][0]['textVersion']
    mapped = [{'id': 'draft-mark', 'ranges': [{'start': 1, 'end': 3}], 'exact': '𠮷新', 'kind': 'highlight', 'draftOnly': True,
               'note': '草稿注', 'status': 'resolved'}]
    request(desktop, 'draft-put', draft_id='annotated-draft', seq=1, base_version=base, text='甲𠮷新乙', annotations=mapped)
    assert request(desktop, 'annotations-list')['total'] == 0
    assert request(desktop, 'draft-get', draft_id='annotated-draft')['draft']['annotations'] == mapped
    saved = request(desktop, 'commit', expected_version=base, commit_id='annotated-save', draft_id='annotated-draft', seq=1)
    assert saved['annotations'][0]['exact'] == '𠮷新'
    assert saved['annotations'][0]['ranges'] == [{'start': 1, 'end': 3}]
    # Bad mapped selectors roll back text, prior slot, FTS, and every mark together.
    with pytest.raises(ValueError, match='摘录'):
        request(desktop, 'commit', expected_version=saved['textVersion'], commit_id='bad-mark', text='再改',
                annotations=[{'ranges': [{'start': 0, 'end': 1}], 'exact': '不存在', 'draftOnly': True}])
    assert request(desktop, 'identity')['pages'][0]['textVersion'] == saved['textVersion']


def test_detached_new_draft_note_is_retained_for_review(desktop):
    base = request(desktop, 'identity')['pages'][0]['textVersion']
    saved = request(desktop, 'commit', expected_version=base, commit_id='detached-note', text='改过的短文',
        annotations=[{'id': 'detached', 'ranges': [{'start': 100, 'end': 102}], 'exact': '旧文', 'draftOnly': True,
                      'displayExact': '旧文显示', 'status': 'orphaned', 'kind': 'note', 'note': '这条注释不能丢'}])
    assert saved['annotations'][0]['status'] == 'needs_review'
    assert saved['annotations'][0]['note'] == '这条注释不能丢'
    assert request(desktop, 'annotations-list')['rows'][0]['displayExact'] == '旧文显示'


def test_text_draft_mapping_preserves_other_tabs_newer_annotation_metadata(desktop):
    from copy import deepcopy
    identity = request(desktop, 'identity')['pages'][0]
    base = identity['textVersion']
    original = request(desktop, 'annotations-upsert', annotation={'id': 'shared-mark', 'ranges': [{'start': 1, 'end': 2}],
        'exact': '𠮷', 'textVersion': base, 'kind': 'highlight', 'color': 'yellow', 'note': 'Original note'})['row']
    stale = deepcopy(original)
    request(desktop, 'annotations-upsert', annotation=original | {'note': 'Newer note from another tab', 'kind': 'underline', 'color': 'green'})
    stale.update(ranges=[{'start': 2, 'end': 3}])
    saved = request(desktop, 'commit', expected_version=base, commit_id='shared-mark-save', text='前甲𠮷乙\n铁路运输史料。', annotations=[stale])
    mark = saved['annotations'][0]
    assert mark['ranges'] == [{'start': 2, 'end': 3}]
    assert mark['note'] == 'Newer note from another tab' and mark['kind'] == 'underline' and mark['color'] == 'green'


def test_text_draft_does_not_resurrect_other_tabs_deleted_mark(desktop):
    base = request(desktop, 'identity')['pages'][0]['textVersion']
    original = request(desktop, 'annotations-upsert', annotation={'id': 'deleted-shared-mark', 'ranges': [{'start': 1, 'end': 2}],
        'exact': '𠮷', 'textVersion': base, 'kind': 'note', 'note': 'Must stay deleted'})['row']
    request(desktop, 'annotations-remove', id=original['id'])
    original['ranges'] = [{'start': 2, 'end': 3}]
    fresh = {'id': 'new-draft-mark', 'draftOnly': True, 'ranges': [{'start': 0, 'end': 1}], 'exact': '前',
             'kind': 'highlight', 'note': 'Explicitly created in the text draft'}
    saved = request(desktop, 'commit', expected_version=base, commit_id='deleted-mark-save', text='前甲𠮷乙\n铁路运输史料。', annotations=[original, fresh])
    assert [mark['id'] for mark in saved['annotations']] == ['new-draft-mark']
    assert 'draftOnly' not in saved['annotations'][0]


def test_citation_uses_stable_location_and_editable_page_label(desktop):
    request(desktop, 'labels-set', scan_page_no=1, label='卷一·三')
    result = request(desktop, 'citation')
    assert '卷一·三' in result['text']
    location = result['location']
    assert location['libraryUuid'] and location['documentUuid'] and location['pageUuid']
    assert location['page'] == 1


def test_empty_pending_page_can_be_confirmed_without_previous_snapshot(desktop, library):
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        repo.ensure_page_placeholder(conn, 1, 2, 1)
        page_id = repo.get_page(conn, 1, 2)['id']
    result = request(desktop, 'commit', page_id=page_id, expected_version=reader.text_hash(''), commit_id='blank', text='')
    assert result['saved'] and not result['previousAvailable']
    with closing(connect(library / LIB_DB_NAME)) as conn:
        page = repo.get_page(conn, 1, 2)
        assert page['ocr_status'] == 'done' and page['review_status'] == 'corrected'


def test_source_map_requires_explicit_confirmation_and_real_source_bounds(desktop, library):
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        conn.execute('DELETE FROM page_source_links')
    assert request(desktop, 'sources')['total'] == 0
    with pytest.raises(ValueError, match='确认'):
        request(desktop, 'source-map', file_id=1, source_page_no=1)
    with pytest.raises(ValueError, match='范围'):
        request(desktop, 'source-map', file_id=1, source_page_no=2, confirmed=True)
    mapped = request(desktop, 'source-map', file_id=1, source_page_no=1, confirmed=True)
    assert mapped['sourceRefs'] == [{'fileId': 1, 'sourcePageNo': 1, 'role': 'body'}]
    reverse = request(desktop, 'resolve', page_id=None, file_id=1, source_page_no=1)
    assert reverse['resolved'] and reverse['pageId'] == 1
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        repo.ensure_page_placeholder(conn, 1, 2, 1)
        reader.link_source(conn, repo.get_page(conn, 1, 2)['id'], 1, 1)
    assert request(desktop, 'resolve', page_id=None, file_id=1, source_page_no=1)['status'] == 'needs_review'


def test_commits_validate_unicode_and_reader_frames_stay_bounded(desktop):
    base = request(desktop, 'identity')['pages'][0]['textVersion']
    with pytest.raises(ValueError, match='Unicode'):
        request(desktop, 'commit', expected_version=base, commit_id='surrogate', text='\ud800')
    large = '\U00020bb7' * (reader.TEXT_WINDOW + 3)
    request(desktop, 'draft-put', draft_id='large', seq=1, base_version=base,
            text=large[:reader.TEXT_WINDOW], total_chars=len(large), complete=False)
    request(desktop, 'draft-put', draft_id='large', seq=1, base_version=base,
            text=large[reader.TEXT_WINDOW:], total_chars=len(large), offset=reader.TEXT_WINDOW)
    saved = request(desktop, 'commit', expected_version=base, commit_id='large-save', draft_id='large', seq=1)
    assert saved['totalChars'] == len(large) and len(saved['text']) == reader.TEXT_WINDOW
    assert len(json.dumps(saved, ensure_ascii=False).encode()) < 4 * 1024 * 1024


def test_new_import_registers_mapping_before_ocr(tmp_path, monkeypatch):
    from src.ingest import ingest
    from src.ocr.mock import MockEngine
    monkeypatch.setenv('SK_RUNTIME_DIR', str(tmp_path / 'runtime'))
    root = tmp_path / 'store-only'
    conn, _ = init_library(root)
    conn.close()
    (root / 'consume' / 'scan.png').write_bytes(b'synthetic-image')
    # register_only preserves a pending page while creating its physical mapping.
    engine = MockEngine()
    engine.skip_ocr = True
    ingest(root, engine, register_only=True)
    with closing(connect(root / LIB_DB_NAME)) as conn:
        page = repo.get_page(conn, 1, 1)
        assert page['ocr_status'] == 'pending'
        assert reader.page_identity(conn, 1, 1)['sourceRefs'][0]['sourcePageNo'] == 1


def test_outline_tree_ownership_cycles_and_stable_remove(desktop, library):
    a = request(desktop, 'outline-upsert', title='章', page_id=1)['row']
    b = request(desktop, 'outline-upsert', title='节', page_id=1, parent_id=a['id'])['row']
    assert b['level'] == 2
    with pytest.raises(ValueError, match='循环'):
        request(desktop, 'outline-upsert', id=a['id'], title='章', parent_id=b['id'])
    assert request(desktop, 'outline-upsert', id=b['id'], title='修订节', parent_id=a['id'])['row']['id'] == b['id']
    assert request(desktop, 'outline-remove', id=a['id'])['removed'] == 2
    assert request(desktop, 'outline-list')['total'] == 0


def test_directory_and_personal_bookmark_have_independent_namespaces(desktop, library):
    from src.bookmark import add_bookmark, list_bookmarks, remove_bookmark
    directory = request(desktop, 'outline-upsert', title='Same chapter', kind='outline', page_id=1)['row']
    personal = request(desktop, 'outline-upsert', title='Same chapter', kind='bookmark', page_id=1)['row']
    assert directory['id'] != personal['id']
    assert request(desktop, 'outline-list')['total'] == 2
    # The established CLI namespace remains directories and cannot remove a
    # personal bookmark just because its label and page match an outline entry.
    add_bookmark(library, 1, 'Same chapter', 1, level=2)
    assert [row['id'] for row in list_bookmarks(library, 1)] == [directory['id']]
    assert remove_bookmark(library, 1, 'Same chapter')['removed'] == 1
    remaining = request(desktop, 'outline-list')['rows']
    assert len(remaining) == 1 and remaining[0]['id'] == personal['id'] and remaining[0]['kind'] == 'bookmark'
    # A stale GUI command must not accidentally target a newly re-used row ID.
    request(desktop, 'outline-remove', id=personal['id'])
    new = request(desktop, 'outline-upsert', title='New bookmark', kind='bookmark', page_id=1)['row']
    assert new['id'] > personal['id']


def test_parent_type_change_cannot_leave_cross_kind_children(desktop):
    parent = request(desktop, 'outline-upsert', title='Parent', kind='outline', page_id=1)['row']
    child = request(desktop, 'outline-upsert', title='Child', kind='outline', page_id=1, parent_id=parent['id'])['row']
    with pytest.raises(ValueError, match='含子项'):
        request(desktop, 'outline-upsert', id=parent['id'], title='Parent', kind='bookmark', page_id=1)
    rows = request(desktop, 'outline-list')['rows']
    assert {row['kind'] for row in rows} == {'outline'}
    assert next(row for row in rows if row['id'] == child['id'])['parentId'] == parent['id']


def test_outline_move_orders_siblings_and_rejects_stale_or_cyclic_moves(desktop):
    def chapter(title, **fields):
        return request(desktop, 'outline-upsert', title=title, **fields)['row']['id']

    def move(ident, old_parent, old_siblings, parent, new_siblings, before=None):
        return request(desktop, 'outline-move', id=ident, parent_id=parent, before_id=before,
                       expected_source_parent_id=old_parent, expected_source_ids=old_siblings,
                       expected_target_ids=new_siblings)

    a, b, c = (chapter(title) for title in ('第一章', '第二章', '第三章'))
    child = chapter('第二章第一节', parent_id=b)
    assert move(c, None, [a, b, c], None, [a, b, c], a)['saved']
    roots = [row for row in request(desktop, 'outline-list')['rows'] if row['parentId'] is None]
    assert [(row['id'], row['order']) for row in roots] == [(c, 1), (a, 2), (b, 3)]
    with pytest.raises(ValueError, match='顺序已改变'):
        move(b, None, [a, b, c], c, [])
    assert move(b, None, [c, a, b], c, [])['saved']
    expected = request(desktop, 'outline-list')['rows']
    by_id = {row['id']: row for row in expected}
    assert (by_id[b]['parentId'], by_id[b]['level'], by_id[child]['level']) == (c, 2, 3)
    with pytest.raises(ValueError, match='父级已改变'):
        move(b, a, [b], None, [c, a])
    with pytest.raises(ValueError, match='循环'):
        move(c, None, [c, a], child, [])
    assert request(desktop, 'outline-list')['rows'] == expected


def test_flat_bookmark_edits_preserve_legacy_children_and_hidden_order(desktop):
    def bookmark(title, **fields):
        return request(desktop, 'outline-upsert', title=title, kind='bookmark', **fields)['row']

    root = bookmark('旧父书签')
    nested = bookmark('旧子书签', parent_id=root['id'], order=29)
    leaf = bookmark('旧孙书签', parent_id=nested['id'], order=31)
    edited = bookmark('编辑后书签', id=nested['id'])
    assert (edited['id'], edited['parentId'], edited['order']) == (nested['id'], root['id'], 29)
    assert request(desktop, 'outline-remove', id=root['id'])['removed'] == 1
    by_id = {row['id']: row for row in request(desktop, 'outline-list')['rows']}
    assert set(by_id) == {nested['id'], leaf['id']}
    assert (by_id[nested['id']]['parentId'], by_id[nested['id']]['level']) == (None, 1)
    assert (by_id[leaf['id']]['parentId'], by_id[leaf['id']]['level']) == (nested['id'], 2)


def test_page_label_writes_keep_hidden_volume_and_issue(desktop):
    def saved_label():
        row = request(desktop, 'labels-list')['rows'][0]
        return row['label'], row['volume'], row['issue']

    request(desktop, 'labels-set', scan_page_no=1, label='ii', volume='二', issue='第三期')
    request(desktop, 'labels-set', scan_page_no=1, label='iii')
    assert saved_label() == ('iii', '二', '第三期')
    preview = request(desktop, 'labels-preview', mode='anchor', scan_page=1, book_page=12)
    request(desktop, 'labels-apply', token=preview['token'])
    assert saved_label() == ('12', '二', '第三期')
    request(desktop, 'labels-set', scan_page_no=1, label='13', issue=None)
    assert saved_label() == ('13', '二', None)


def test_labels_preview_rejects_changed_targets_and_preserves_original(desktop, library):
    preview = request(desktop, 'labels-preview', mode='anchor', scan_page=1, book_page=12)
    request(desktop, 'labels-set', scan_page_no=1, label='手填页')
    with pytest.raises(ValueError, match='改变'):
        request(desktop, 'labels-apply', token=preview['token'])
    preview = request(desktop, 'labels-preview', mode='anchor', scan_page=1, book_page=12)
    assert request(desktop, 'labels-apply', token=preview['token']) == {'applied': 1, 'skipped': 0, 'generation': desktop.generation}
    assert request(desktop, 'labels-list')['rows'][0]['label'] == '12'
    assert (library / 'storage/originals/source.txt').read_text('utf-8') == '原件不改写'


def test_label_hint_uses_the_entered_scan_page_and_bounded_pagination(desktop, library):
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        for number in range(2, 124):
            repo.ensure_page_placeholder(conn, 1, number, 1)
            reader.label_set(conn, 1, number, str(number + 20))
    result = request(desktop, 'labels-list', scan_page_no=123, limit=1)
    assert result['total'] == 1 and result['rows'][0]['label'] == '143'
    assert result['rows'][0]['scanPageNo'] == 123
    assert request(desktop, 'labels-list', scan_page_no=1)['rows'] == []
    assert len(request(desktop, 'labels-list')['rows']) == 100
    with pytest.raises(ValueError, match='扫描页'):
        request(desktop, 'labels-list', scan_page_no=1.5)


def test_batch_labels_range_retry_and_rollback(desktop, library, monkeypatch):
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        for number in range(2, 4101):
            repo.ensure_page_placeholder(conn, 1, number, 1)
        reader.label_set(conn, 1, 4099, '旧值', volume='卷甲', issue='期乙')
    with pytest.raises(ValueError, match='4096'):
        request(desktop, 'labels-preview', mode='anchor', scan_page=4098, book_page=1)
    preview = request(desktop, 'labels-preview', mode='anchor', scan_page=4098, book_page=1,
                      from_scan_page=4098, to_scan_page=4100)
    assert (preview['total'], preview['updates']) == (3, 3)
    assert [row['newLabel'] for row in preview['rows']] == ['1', '2', '3']
    original = reader.label_set
    def fail_second(conn, doc_id, scan_page_no, label):
        if scan_page_no == 4099:
            raise RuntimeError('Synthetic write failure')
        return original(conn, doc_id, scan_page_no, label)
    with monkeypatch.context() as patch:
        patch.setattr(reader, 'label_set', fail_second)
        with pytest.raises(RuntimeError, match='Synthetic'):
            request(desktop, 'labels-apply', token=preview['token'])
    assert request(desktop, 'labels-list', scan_page_no=4098)['rows'] == []
    assert request(desktop, 'labels-list', scan_page_no=4099)['rows'][0]['label'] == '旧值'
    result = request(desktop, 'labels-apply', token=preview['token'])
    assert result['applied'] == 3
    row = request(desktop, 'labels-list', scan_page_no=4099)['rows'][0]
    assert (row['label'], row['volume'], row['issue']) == ('2', '卷甲', '期乙')
    request(desktop, 'labels-set', scan_page_no=4099, label='较新的手工修改')
    assert request(desktop, 'labels-apply', token=preview['token']) == result
    assert request(desktop, 'labels-list', scan_page_no=4099)['rows'][0]['label'] == '较新的手工修改'


def test_batch_labels_preview_cannot_be_reused_by_another_document(desktop, library):
    preview = request(desktop, 'labels-preview', mode='anchor', scan_page=1, book_page=12)
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        other = repo.create_document(conn, 'Synthetic other document')
        repo.ensure_page_placeholder(conn, other, 1, None)
    for operation in ('labels-preview', 'labels-apply'):
        with pytest.raises(ValueError, match='目标'):
            request(desktop, operation, doc_id=other, token=preview['token'])


def test_markdown_scan_alignment_is_automatic_and_leaves_mapping_data_alone(desktop, library):
    import pymupdf
    from src.ingest import sha256_of

    md_path = library / 'storage/originals/derived.md'
    md_path.write_text('第1张扫描的 OCR\f第2张扫描的 OCR\f第3张扫描的 OCR', encoding='utf-8')
    pdf_path = library / 'storage/originals/scans.pdf'
    with pymupdf.open() as pdf:
        for _ in range(3):
            pdf.new_page()
        pdf.save(pdf_path)
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        conn.execute('DELETE FROM pages')
        conn.execute('DELETE FROM files')
        md_id = repo.add_file(conn, 1, 'ocr_md', 'storage/originals/derived.md', '.md', sha256_of(md_path))
        pdf_id = repo.add_file(conn, 1, 'original', 'storage/originals/scans.pdf', '.pdf', sha256_of(pdf_path))
        for number in range(1, 4):
            repo.ensure_page_placeholder(conn, 1, number, md_id)
    result = request(desktop, 'source-alignment')['alignment']
    assert result['fileId'] == pdf_id and result['pageCount'] == 3
    with closing(connect(library / LIB_DB_NAME)) as conn:
        assert conn.execute('SELECT COUNT(*) FROM page_source_links').fetchone()[0] == 0
    md_path.write_text('分页不同', encoding='utf-8')
    assert request(desktop, 'source-alignment')['alignment'] is None
    md_path.write_text('第1张扫描的 OCR\f第2张扫描的 OCR\f第3张扫描的 OCR', encoding='utf-8')
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        reader.link_source(conn, repo.get_page(conn, 1, 1)['id'], pdf_id, 2, role='comparison')
    assert request(desktop, 'source-alignment')['alignment'] is None
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        conn.execute('DELETE FROM page_source_links')
        repo.add_file(conn, 1, 'original', 'storage/originals/second.pdf', '.pdf', 'different-synthetic-digest')
    assert request(desktop, 'source-alignment')['alignment'] is None


def test_legacy_pdf_ocr_recovers_its_recorded_source_without_markdown(desktop, library):
    import pymupdf
    from src.ingest import sha256_of

    pdf_path = library / 'storage/originals/legacy.pdf'
    with pymupdf.open() as pdf:
        for _ in range(3):
            pdf.new_page()
        pdf.save(pdf_path)
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        conn.execute('DELETE FROM pages')
        conn.execute('DELETE FROM files')
        source_id = repo.add_file(conn, 1, 'original', 'storage/originals/legacy.pdf', '.pdf', sha256_of(pdf_path))
        for number in range(1, 4):
            repo.ensure_page_placeholder(conn, 1, number, source_id)
        conn.execute("UPDATE pages SET ocr_engine='legacy-synthetic-ocr',ocr_status='done'")
        assert conn.execute('SELECT COUNT(*) FROM page_parse_results').fetchone()[0] == 0
    alignment = request(desktop, 'source-alignment')['alignment']
    assert alignment['fileId'] == source_id and alignment['pageCount'] == 3
    page = request(desktop, 'identity')['pages'][0]
    assert page['textFormat'] == 'plain' and page['sourceRefs'] == []
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        assert conn.execute('SELECT COUNT(*) FROM page_source_links').fetchone()[0] == 0
        repo.ensure_page_placeholder(conn, 1, 4, source_id)
    assert request(desktop, 'source-alignment')['alignment'] is None


def test_numbering_preview_preserves_equal_and_conflicting_labels(desktop, library):
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        for number in (2, 3):
            repo.ensure_page_placeholder(conn, 1, number, 1)
    request(desktop, 'labels-set', scan_page_no=1, label='9')
    request(desktop, 'labels-set', scan_page_no=2, label='87')
    values = {'mode': 'anchor', 'scan_page': 1, 'book_page': 9, 'from_scan_page': 1, 'to_scan_page': 3}
    preview = request(desktop, 'labels-preview', **values, overwrite=False)
    assert (preview['updates'], preview['added'], preview['unchanged'], preview['conflicts']) == (1, 1, 1, 1)
    assert [row['action'] for row in preview['samples']] == ['unchanged', 'conflict', 'add']
    request(desktop, 'labels-apply', token=preview['token'])
    assert request(desktop, 'labels-list', scan_page_no=2)['rows'][0]['label'] == '87'
    preview = request(desktop, 'labels-preview', **values, overwrite=True)
    assert (preview['updates'], preview['replaced'], preview['unchanged']) == (1, 1, 2)
    request(desktop, 'labels-apply', token=preview['token'])
    assert request(desktop, 'labels-list', scan_page_no=2)['rows'][0]['label'] == '10'


def test_annotation_creation_is_idempotent_by_position_and_kind(desktop):
    base = request(desktop, 'identity')['pages'][0]['textVersion']
    values = {'kind': 'highlight', 'textVersion': base, 'ranges': [{'start': 0, 'end': 3}]}
    first = request(desktop, 'annotations-upsert', annotation={**values, 'id': 'first'})['row']
    again = request(desktop, 'annotations-upsert', annotation={**values, 'id': 'again',
        'ranges': [{'start': 0, 'end': 1}, {'start': 1, 'end': 3}]})
    assert again['duplicate'] and again['row']['id'] == first['id']
    assert request(desktop, 'annotations-list')['total'] == 1
    for note in ('备注甲', '备注乙', '备注甲'):
        request(desktop, 'annotations-upsert', annotation={**values, 'kind': 'note', 'note': note})
    assert request(desktop, 'annotations-list')['total'] == 3
    saved = request(desktop, 'commit', expected_version=base, commit_id='repeated-words', text='同词与同词')
    for start in (0, 3):
        request(desktop, 'annotations-upsert', annotation={'kind': 'underline', 'textVersion': saved['textVersion'],
            'ranges': [{'start': start, 'end': start + 2}]})
    assert len([row for row in request(desktop, 'annotations-list')['rows'] if row['kind'] == 'underline']) == 2


def test_context_removal_checks_version_and_removes_all_selected_ids(desktop):
    base = request(desktop, 'identity')['pages'][0]['textVersion']
    for kind in ('highlight', 'underline'):
        request(desktop, 'annotations-upsert', annotation={'id': kind, 'kind': kind, 'textVersion': base,
            'ranges': [{'start': 0, 'end': 3}]})
    assert request(desktop, 'annotations-remove', ids=['highlight', 'underline'], expected_version='stale')['conflict']
    assert request(desktop, 'annotations-list')['total'] == 2
    assert request(desktop, 'annotations-remove', ids=['highlight', 'underline'], expected_version=base)['removed'] == 2
    assert request(desktop, 'annotations-remove', ids=['highlight'], expected_version=base)['removed'] == 0


def test_draft_mark_removal_recovers_and_commits_with_text(desktop):
    base = request(desktop, 'identity')['pages'][0]['textVersion']
    mark = request(desktop, 'annotations-upsert', annotation={'id': 'note-to-remove', 'kind': 'note',
        'note': '随草稿取消的备注', 'ranges': [{'start': 0, 'end': 3}], 'textVersion': base})['row']
    removed = {**mark, 'deleted': True}
    request(desktop, 'draft-put', draft_id='remove-note', seq=1, text='新的校对文字', base_version=base, annotations=[removed])
    assert request(desktop, 'annotations-list')['total'] == 1
    assert request(desktop, 'draft-get', draft_id='remove-note')['draft']['annotations'][0]['deleted']
    saved = request(desktop, 'commit', draft_id='remove-note', seq=1, expected_version=base, commit_id='remove-note-commit')
    assert saved['saved'] and request(desktop, 'annotations-list')['total'] == 0
    assert request(desktop, 'commit', draft_id='remove-note', seq=1, expected_version=base, commit_id='remove-note-commit')['replayed']


def test_draft_removal_does_not_erase_a_concurrently_edited_note(desktop):
    base = request(desktop, 'identity')['pages'][0]['textVersion']
    mark = request(desktop, 'annotations-upsert', annotation={'id': 'shared-note', 'kind': 'note',
        'note': '原备注', 'ranges': [{'start': 0, 'end': 3}], 'textVersion': base})['row']
    request(desktop, 'draft-put', draft_id='remove-shared', seq=1, text='不能静默覆盖', base_version=base,
            annotations=[{**mark, 'deleted': True}])
    request(desktop, 'annotations-upsert', annotation={**mark, 'note': '另一标签更新的备注'})
    with pytest.raises(ValueError, match='其他标签修改'):
        request(desktop, 'commit', draft_id='remove-shared', seq=1, expected_version=base, commit_id='conflicting-removal')
    assert request(desktop, 'annotations-list')['rows'][0]['note'] == '另一标签更新的备注'
    assert request(desktop, 'draft-get', draft_id='remove-shared')['draft']['text'] == '不能静默覆盖'
    assert request(desktop, 'identity')['pages'][0]['textVersion'] == base


def test_existing_duplicate_marks_can_still_be_saved_and_cancelled(desktop, library):
    base = request(desktop, 'identity')['pages'][0]['textVersion']
    mark = request(desktop, 'annotations-upsert', annotation={'id': 'old-mark', 'kind': 'highlight',
        'ranges': [{'start': 0, 'end': 3}], 'textVersion': base})['row']
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        conn.execute('''INSERT INTO reader_annotations(id,page_id,text_version,ranges_json,exact,status,kind,color,note)
            SELECT 'old-duplicate',page_id,text_version,ranges_json,exact,status,kind,color,note
            FROM reader_annotations WHERE id='old-mark' ''')
    marks = request(desktop, 'annotations-list')['rows']
    request(desktop, 'commit', expected_version=base, commit_id='save-legacy-mark', text='甲𠮷乙\n铁路运输史料。', annotations=marks)
    assert request(desktop, 'annotations-remove', ids=[mark['id'], 'old-duplicate'])['removed'] == 2


def test_delete_preview_detects_same_second_text_change_and_unopened_drafts(desktop, library):
    from gui.delete_preview import preview, confirm
    token = preview(desktop, desktop.generation, [1])['token']
    base = request(desktop, 'identity')['pages'][0]['textVersion']
    request(desktop, 'commit', expected_version=base, commit_id='before-delete', text='刚改变')
    with pytest.raises(ValueError, match='修改'):
        confirm(desktop, desktop.generation, token, True)
    request(desktop, 'draft-put', draft_id='unopened', seq=1, base_version=reader.text_hash('刚改变'), text='不许删除未提交草稿')
    preview_result = preview(desktop, desktop.generation, [1])
    assert preview_result['draftCount'] == 1
    with pytest.raises(ValueError, match='草稿'):
        confirm(desktop, desktop.generation, preview_result['token'], True)


def test_change_monitor_detects_external_cli_and_close(desktop, library):
    before = request(desktop, 'changes')['token']
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        conn.execute("UPDATE pages SET ocr_text='CLI changed',ocr_text_seg='CLI' WHERE id=1")
    assert request(desktop, 'changes')['token'] != before
    close_monitor(desktop)
    assert desktop._reader_monitor is None


def test_page_identity_rejects_cross_document_and_generation(desktop, library):
    with closing(connect(library / LIB_DB_NAME)) as conn, conn:
        repo.create_document(conn, 'Other')
    with pytest.raises(ValueError, match='不匹配'):
        request(desktop, 'previous', doc_id=2)
    with pytest.raises(ValueError, match='改变'):
        request(desktop, 'identity', generation='old-generation')


def test_old_library_explicit_migration_backfills_only_proven_source(tmp_path):
    from gui.catalogue_service import metadata
    folder = tmp_path / 'migrations11'
    folder.mkdir()
    for migration in MIGRATIONS_DIR.glob('*.sql'):
        if int(migration.name.split('_')[0]) <= 11:
            (folder / migration.name).write_bytes(migration.read_bytes())
    conn = connect(tmp_path / 'old.sqlite3')
    try:
        run_migrations(conn, folder)
        with conn:
            doc = repo.create_document(conn, 'Old')
            file = repo.add_file(conn, doc, 'original', 'old.pdf', '.pdf', 'a' * 64)
            repo.ensure_page_placeholder(conn, doc, 1, file)
            page = repo.get_page(conn, doc, 1)
            norm, seg = prepare_for_index('old')
            repo.fill_page(conn, page['id'], text='old', norm=norm, seg=seg, engine='test', conf=1,
                source={'file_id': file, 'page_no': 4, 'document_page_no': 1})
            repo.ensure_page_placeholder(conn, doc, 2, file)
        assert reader.page_identity(conn, doc, 1)['pageUuid'] == ''
        assert 'uuid' not in metadata(conn, doc)[doc]
        migration=MIGRATIONS_DIR/'012_reader.sql'
        (folder/migration.name).write_bytes(migration.read_bytes())
        assert run_migrations(conn,folder) == [12]
        assert run_migrations(conn) == [13, 14, 15, 16, 17, 18, 19]
        assert reader.page_identity(conn, doc, 1)['sourceRefs'][0]['sourcePageNo'] == 4
        assert metadata(conn, doc)[doc]['uuid'] == reader.page_identity(conn, doc, 1)['documentUuid']
        assert reader.page_identity(conn, doc, 2)['sourceRefs'] == []
    finally:
        conn.close()


def test_reader_migration_preserves_legacy_directory_ids_and_hierarchy(tmp_path):
    folder = tmp_path / 'legacy-migrations'
    folder.mkdir()
    for migration in MIGRATIONS_DIR.glob('*.sql'):
        if int(migration.name.split('_')[0]) <= 11:
            (folder / migration.name).write_bytes(migration.read_bytes())
    with closing(connect(tmp_path / 'legacy.sqlite3')) as conn:
        run_migrations(conn, folder)
        with conn:
            doc = repo.create_document(conn, 'Legacy outline')
            conn.executemany('INSERT INTO bookmarks(id,document_id,level,title,scan_page_no,created_at) VALUES(?,?,?,?,?,?)', [
                (7, doc, 1, 'Chapter', 1, '2000-01-01'), (8, doc, 2, 'Section', 2, '2000-01-02'),
                (9, doc, 3, 'Subsection', 2, '2000-01-03'), (10, doc, 1, 'Next', 3, '2000-01-04'),
            ])
        migration=MIGRATIONS_DIR/'012_reader.sql'
        (folder/migration.name).write_bytes(migration.read_bytes())
        assert run_migrations(conn,folder) == [12]
        assert run_migrations(conn) == [13, 14, 15, 16, 17, 18, 19]
        rows = conn.execute('SELECT id,title,level,parent_id,created_at FROM bookmarks ORDER BY id').fetchall()
        assert [tuple(row) for row in rows] == [
            (7, 'Chapter', 1, None, '2000-01-01'), (8, 'Section', 2, 7, '2000-01-02'),
            (9, 'Subsection', 3, 8, '2000-01-03'), (10, 'Next', 1, None, '2000-01-04'),
        ]
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []


def test_legacy_cli_remove_promotes_children_without_deleting_personal_bookmarks(tmp_path):
    from src.bookmark import remove_bookmark
    root = tmp_path / 'legacy-library'
    root.mkdir()
    migrations = tmp_path / 'old-migrations'
    migrations.mkdir()
    for migration in MIGRATIONS_DIR.glob('*.sql'):
        if int(migration.name.split('_')[0]) <= 11:
            (migrations / migration.name).write_bytes(migration.read_bytes())
    with closing(connect(root / LIB_DB_NAME)) as conn:
        run_migrations(conn, migrations)
        with conn:
            doc = repo.create_document(conn, 'Legacy CLI hierarchy')
            for page_no in range(1, 4):
                repo.ensure_page_placeholder(conn, doc, page_no, None)
            conn.executemany('INSERT INTO bookmarks(id,document_id,level,title,scan_page_no) VALUES(?,?,?,?,?)', [
                (7, doc, 1, '章', 1), (8, doc, 2, '节', 2), (9, doc, 3, '小节', 3),
                (10, doc, 1, '另章', 3),
            ])
        run_migrations(conn)
        with conn:
            personal = reader.outline_upsert(conn, doc, {'title': '章', 'kind': 'bookmark', 'page_no': 1})['row']
    assert remove_bookmark(root, doc, '章') == {'removed': 1}
    with closing(connect(root / LIB_DB_NAME)) as conn:
        rows = {row['id']: dict(row) for row in conn.execute('SELECT * FROM bookmarks ORDER BY id')}
        assert 7 not in rows
        assert (rows[8]['parent_id'], rows[8]['level']) == (None, 1)
        assert (rows[9]['parent_id'], rows[9]['level']) == (8, 2)
        assert rows[10]['title'] == '另章' and rows[10]['level'] == 1
        assert rows[personal['id']]['kind'] == 'bookmark' and rows[personal['id']]['title'] == '章'
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
