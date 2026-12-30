"""阶段 1 会话约定；无 Qt、真实资料库和模型依赖。"""
from dataclasses import replace
import json
import pytest
from gui.workbench.state import Condition, DemoCatalog, Query, Session, ReaderMode, Preferences


@pytest.fixture
def session(): return Session(DemoCatalog())


def test_current_checked_reader_and_scope_independent(session):
    session.toggle(1, True); session.activate(2); session.open_document(3)
    assert session.checked_ids == {1} and session.active_id == 2 and session.reader_id == 3
    assert session.scope_ids is None


def test_page_select_sort_and_global_select(session):
    session.select_page(True); assert len(session.checked_ids) == 50
    session.page_index = 1; session.select_page(True); assert len(session.checked_ids) == 100
    session.sort("title", True); assert len(session.checked_ids) == 100
    session.select_all_results(); assert len(session.checked_ids) == 123


def test_scope_is_immutable_snapshot_and_query_clears_checks(session):
    session.checked_ids.update([1, 3, 8]); session.scope_selected(Query())
    assert session.scope_ids == frozenset([1, 3, 8]) and not session.checked_ids
    session.toggle(2, True)
    assert session.scope_ids == frozenset([1, 3, 8])
    assert [d.id for d in session.results] == [1, 3, 8]


def test_empty_scope_and_intersection_never_turn_into_full_library(session):
    session.apply(Query(), frozenset()); assert not session.results
    session.apply(Query(conditions=(Condition("title", "contains", "铁路"),)), frozenset([2, 3]))
    assert not session.results


@pytest.mark.parametrize("query", [Query(pub_from="bad"), Query(pub_from="0"),
    Query(pub_from="1940", pub_to="1930"), Query(time_to="10000"), Query(isbn="abc"),
    Query(conditions=(Condition("title", "contains", ""),)), Query(near=0), Query(mode="invalid")])
def test_failed_query_preserves_all_previous_state(session, query):
    session.toggle(1, True); old_results = session.results; old_revision = session.query_revision
    with pytest.raises(ValueError): session.apply(query, frozenset([2]))
    assert session.results is old_results and session.checked_ids == {1}
    assert session.scope_ids is None and session.query_revision == old_revision


@pytest.mark.parametrize("op,value", [("contains", "演示"), ("not", "不存在"), ("eq", "演示馆藏"), ("prefix", "演示")])
def test_field_operations(op, value):
    docs = DemoCatalog().query(Query(conditions=(Condition("archive", op, value),)), None)
    assert len(docs) == 123


def test_field_and_keyword_and_year_intersect(session):
    session.apply(Query(keyword="铁路", pub_from="1930", pub_to="1938",
                        conditions=(Condition("pub_place", "eq", "上海"),)))
    assert session.results
    assert all(d.pub_place == "上海" and 1930 <= d.pub_year <= 1938 and "铁路" in d.body for d in session.results)


def test_clear_advanced_preserves_keyword_and_scope(session):
    query = Query(keyword="铁路", tag="铁路", pub_from="1920", confirmed=True)
    session.apply(query, frozenset([1, 5, 9])); session.apply(query.without_advanced())
    assert session.applied.keyword == "铁路" and session.scope_ids == frozenset([1, 5, 9])
    assert len(session.results) == 3


def test_reader_closed_click_does_not_open_and_expand_restores(session):
    session.activate(1); assert session.reader_mode == ReaderMode.CLOSED and session.reader_id is None
    session.expand(1); session.reader_page = 7; session.return_to_catalog()
    assert session.reader_mode == ReaderMode.CLOSED and session.reader_page == 7
    session.reader_mode = ReaderMode.PREVIEW; session.activate(2); session.expand(2); session.return_to_catalog()
    assert session.reader_mode == ReaderMode.PREVIEW


def test_targets_ignore_current_reader_and_scope(session):
    session.scope_ids = frozenset([2]); session.active_id = 2; session.reader_id = 3
    session.checked_ids.update([1, 4]); targets = session.targets(); session.checked_ids.clear()
    assert tuple(d.id for d in targets) == (1, 4)


def test_completion_states_require_all_pages():
    d = DemoCatalog().by_id[1]; assert d.ocr_complete and d.vector_complete
    assert not replace(d, ocr_done=d.pages-1).ocr_complete
    assert not replace(d, ocr_done=d.pages-1).vector_complete
    assert not replace(d, vector_done=d.pages-1).vector_complete
    assert not replace(d, pages=0, ocr_done=0, vector_done=0).ocr_complete


def test_preferences_bad_json_and_future_version_are_preserved(tmp_path):
    path = tmp_path/"gui.json"
    for raw in ("broken", json.dumps({"version": 2})):
        path.write_text(raw, encoding="utf-8"); prefs = Preferences(path)
        assert prefs.error and not prefs.save({"version": 1})
        assert path.read_text(encoding="utf-8") == raw


def test_preferences_atomic_save_has_no_partial_file(tmp_path):
    path = tmp_path/"gui.json"; prefs = Preferences(path)
    assert prefs.save({"version": 1, "preview_open": True})
    assert Preferences(path).data["preview_open"] is True
    assert not path.with_suffix(".partial").exists()
