"""离屏原生控件测试，不自动化或读写用户桌面/资料库。"""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
pytest.importorskip("PySide6")
from PySide6.QtCore import Qt, QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QCheckBox
from gui.app import create_app
from gui.workbench.window import MainWindow
from gui.workbench.state import Query, Condition, ReaderMode, Preferences


@pytest.fixture(scope="module")
def app(): return create_app([])


@pytest.fixture
def window(app):
    win = MainWindow(preferences=Preferences()); win.show(); app.processEvents()
    yield win
    if win.last_dialog:
        try: win.last_dialog.reject()
        except RuntimeError: pass
    win.close(); app.processEvents()


def test_native_sidebar_and_first_run_closed(window):
    assert window.windowTitle().startswith("水渠（Redstart）")
    assert [b.text() for b in window.nav_buttons.values()] == ["全目", "文献管理", "库管理", "设置"]
    assert window.preview_reader.isHidden() and window.session.reader_mode == ReaderMode.CLOSED
    assert window.table.width() >= window.splitter.width()-2


def test_draft_and_collapsed_panel_do_not_change_applied_results(window, app):
    window.execute_query(Query(keyword="铁路")); old_ids = [d.id for d in window.session.results]
    window.toggle_advanced(); window.advanced.add_condition(condition=Condition("title", "contains", "银行"))
    window.toggle_advanced(); app.processEvents()
    assert window.draft_notice.text() == "条件尚未应用"
    assert [d.id for d in window.session.results] == old_ids
    assert window.session.applied.conditions == ()


def test_header_only_current_page_and_preserves_other_pages(window, app):
    pos = QPoint(window.header.sectionViewportPosition(0)+20, window.header.height()//2)
    QTest.mouseClick(window.header.viewport(), Qt.LeftButton, pos=pos); app.processEvents()
    assert len(window.session.checked_ids) == 50
    window.go_page(1); assert len(window.session.checked_ids) == 50
    window.toggle_page_checks(); assert len(window.session.checked_ids) == 100
    window.go_page(-1); window.toggle_page_checks(); assert len(window.session.checked_ids) == 50
    assert all(i > 50 for i in window.session.checked_ids)


def test_checkbox_shift_and_space_separate_current_row(window, app):
    window.table.setCurrentIndex(window.model.index(1, 1)); app.processEvents()
    pos = window.table.visualRect(window.model.index(0, 0)).center()
    QTest.mouseClick(window.table.viewport(), Qt.LeftButton, pos=pos)
    assert window.session.active_id == 2 and window.session.checked_ids == {1}
    pos = window.table.visualRect(window.model.index(3, 0)).center()
    QTest.mouseClick(window.table.viewport(), Qt.LeftButton, Qt.ShiftModifier, pos)
    assert window.session.checked_ids == {1, 2, 3, 4}
    QTest.keyClick(window.table, Qt.Key_Space)
    assert window.session.checked_ids == {1, 3, 4} and window.session.active_id == 2
    assert window.session.reader_mode == ReaderMode.CLOSED


def test_sort_and_page_keep_checked_and_ignore_unapplied_draft(window):
    window.session.toggle(1, True); window.keyword.setText("不存在")
    window.sort_column(6); window.go_page(1)
    assert window.session.checked_ids == {1} and len(window.session.results) == 123
    assert window.session.applied.keyword == ""


def test_successful_new_query_clears_checks_invalid_keeps(window):
    window.session.checked_ids.update([1, 3]); old_ids = [d.id for d in window.session.results]
    assert not window.execute_query(Query(pub_from="bad"), frozenset([2]))
    assert window.session.checked_ids == {1, 3} and [d.id for d in window.session.results] == old_ids
    assert window.session.scope_ids is None and window.query_error.isVisible()
    assert window.execute_query(Query(keyword="铁路")) and not window.session.checked_ids


def test_scope_snapshot_and_empty_intersection(window):
    window.session.checked_ids.update([1, 3]); assert window.scope_selected()
    assert window.session.scope_ids == frozenset([1, 3]) and not window.session.checked_ids
    window.session.toggle(2, True); assert window.session.scope_ids == frozenset([1, 3])
    assert window.execute_query(Query(keyword="教育"))
    assert not window.session.results and not window.empty_state.isHidden()


def test_all_result_select_is_explicit(window):
    window.toggle_page_checks(); assert len(window.session.checked_ids) == 50
    window.select_all_button.click(); assert len(window.session.checked_ids) == 123


def test_clear_advanced_keeps_keyword_scope_and_summary(window):
    window.execute_query(Query(keyword="铁路", pub_from="1930"), frozenset([1, 5, 9]))
    window.clear_advanced()
    assert window.session.applied.keyword == "铁路" and window.session.scope_ids == frozenset([1, 5, 9])
    assert len(window.session.results) == 3


def test_preview_expansion_context_and_manual_close(window, app):
    window.table.setCurrentIndex(window.model.index(1, 1)); window.session.toggle(1, True)
    window.toggle_preview(); window.preview_reader.page_spin.setValue(7); app.processEvents()
    window.expand_current(); window.expanded_reader.page_spin.setValue(13); app.processEvents()
    assert window.session.reader_mode == ReaderMode.EXPANDED
    window.return_reader(); app.processEvents()
    assert window.session.reader_mode == ReaderMode.PREVIEW and window.session.reader_page == 13
    assert window.session.checked_ids == {1} and window.session.reader_id == 2
    window.close_preview(); window.table.setCurrentIndex(window.model.index(2, 1)); app.processEvents()
    assert window.preview_reader.isHidden() and window.session.reader_id == 2 and window.session.reader_page == 13
    assert window.table.width() >= window.splitter.width()-2


def test_double_click_enters_reader_and_returns_closed(window, app):
    pos = window.table.visualRect(window.model.index(0, 1)).center()
    QTest.mouseDClick(window.table.viewport(), Qt.LeftButton, pos=pos); app.processEvents()
    assert window.session.reader_mode == ReaderMode.EXPANDED and window.session.reader_id == 1
    window.return_reader(); app.processEvents(); assert window.session.reader_mode == ReaderMode.CLOSED


@pytest.mark.parametrize("kind", ["cite", "delete", "export", "tags"])
def test_batch_preview_only_checked_targets_cancel_no_mutation(window, app, kind):
    window.session.scope_ids = frozenset([2]); window.session.active_id = 2; window.session.reader_id = 4
    window.session.checked_ids.update([1, 3]); before = tuple(window.session.catalog.documents)
    dialog = window.preview_targets(kind); app.processEvents()
    assert dialog.target_ids == (1, 3)
    if kind == "delete": assert dialog.findChild(QCheckBox).isChecked()
    dialog.reject(); app.processEvents()
    assert window.session.checked_ids == {1, 3} and tuple(window.session.catalog.documents) == before


def test_preferences_restore_columns_sort_width_and_preview(app, tmp_path):
    path = tmp_path/"prefs.json"; first = MainWindow(preferences=Preferences(path)); first.show(); app.processEvents()
    first.table.setColumnHidden(4, True); first.table.setColumnWidth(3, 188); first.sort_column(6)
    first.toggle_preview(); first.set_font_size(24); first.close(); app.processEvents()
    second = MainWindow(preferences=Preferences(path)); second.show(); app.processEvents()
    assert second.table.isColumnHidden(4) and second.table.columnWidth(3) == 188
    assert second.session.sort_key == "pub_year" and second.font_size == 24
    assert second.session.reader_mode == ReaderMode.PREVIEW
    assert second.session.reader_id is None and not second.session.checked_ids
    second.close(); app.processEvents()


def test_bad_preferences_survive_close_without_overwrite(app, tmp_path):
    path = tmp_path/"bad.json"; path.write_text('{"reader_font_size":"bad"}', encoding="utf-8")
    before = path.read_bytes(); win = MainWindow(preferences=Preferences(path)); win.close(); app.processEvents()
    assert path.read_bytes() == before


def test_gui_entry_ignores_real_library_and_creates_no_sqlite(app, monkeypatch, tmp_path):
    import gui.app as entry
    root = tmp_path/"must-not-open"; monkeypatch.setenv("SK_LIBRARY", str(root))
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path/"runtime")); monkeypatch.setattr(app, "exec", lambda: 0)
    assert entry.main(["--library", str(root)]) == 0
    assert not root.exists() and not list(tmp_path.rglob("*.sqlite3"))
    for widget in app.topLevelWidgets(): widget.close()
    app.processEvents()


def test_short_window_reader_controls_and_outer_scroll_return(window, app):
    from PySide6.QtCore import QRect
    window.resize(911, 512); window.toggle_advanced(); window.advanced.add_condition(condition=Condition("title", "contains", "铁路"))
    window.apply_draft(); window.table.setCurrentIndex(window.model.index(1, 1)); window.toggle_preview(); app.processEvents()
    window.splitter.setSizes([400, 270]); app.processEvents()
    reader = window.preview_reader
    assert reader.height() >= 320
    for widget in (reader.mode, reader.page_spin, reader.previous, reader.next, reader.ocr):
        assert reader.rect().contains(QRect(widget.mapTo(reader, QPoint(0, 0)), widget.size()))
    window.catalog_scroll.verticalScrollBar().setValue(window.catalog_scroll.verticalScrollBar().maximum())
    value = window.catalog_scroll.verticalScrollBar().value(); assert value > 0
    window.expand_current(); app.processEvents(); window.return_reader(); app.processEvents(); app.processEvents()
    assert window.catalog_scroll.verticalScrollBar().value() == value


def test_ocr_html_highlight_escapes_raw_text():
    from gui.workbench.controls import text_html
    html = text_html("铁路 <script>测试</script>", "铁路 <script>", 18)
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert html.count("background:#FEF3C7") == 2
