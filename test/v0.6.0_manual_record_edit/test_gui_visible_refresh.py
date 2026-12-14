"""在可见的用户数据主表上检查批量布局、保存和刷新生命周期。"""

import shutil
from time import perf_counter
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QHeaderView

from core.calculation.user_data_manager import get_user_data_manager
from core.data.equipment_identity import confirm_empty_history
from ui import main_window as ui


@pytest.fixture
def page(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    manager = get_user_data_manager()
    shutil.copyfile(manager._records_dir.parent / "equipment_library.csv", tmp_path / "equipment_library.csv")
    confirm_empty_history(tmp_path, new_install=True)
    monkeypatch.setattr(manager, "_records_dir", tmp_path / "user_records")
    window = ui.MainWindow()
    try:
        window.show()
        window.switch_to_page("user_data")
        app.processEvents()
        page = window.pages["user_data"]
        assert page.table.isVisible()
        assert page.table.rowCount() == len(page.all_equipment_rows) > 700
        yield page
    finally:
        window.close()


def modes(table):
    return tuple(table.horizontalHeader().sectionResizeMode(column) for column in range(table.columnCount()))


def assert_idle(page):
    assert page.table.updatesEnabled()
    assert page.refresh_user_table_button.isEnabled()
    assert page.busy_overlay.isHidden()
    assert page._pending_player_table_refresh is None


def test_visible_full_save_defers_auto_sizing(page, monkeypatch):
    table = page.table
    initial = modes(table)
    assert initial == (QHeaderView.ResizeMode.Stretch,) + (QHeaderView.ResizeMode.ResizeToContents,) * 4
    snapshot = table.item(0, 0).data(ui._RECORD_SNAPSHOT_ROLE)
    assert not snapshot.exists
    writes = []
    durations = []
    set_item = table.setItem
    refresh = page.refresh_equipment_table

    def observe(row, column, item):
        if column == 0:
            writes.append(modes(table))
        set_item(row, column, item)

    def measure():
        start = perf_counter()
        refresh()
        durations.append(perf_counter() - start)

    monkeypatch.setattr(table, "setItem", observe)
    monkeypatch.setattr(page, "refresh_equipment_table", measure)
    ticks = []
    start = perf_counter()
    QTimer.singleShot(0, lambda: ticks.append(perf_counter() - start))
    assert page._apply_user_equipment_record_update(snapshot, 3, 4)
    elapsed = perf_counter() - start
    QApplication.processEvents()
    assert ticks and ticks[0] >= elapsed
    assert len(writes) == table.rowCount()
    assert all(QHeaderView.ResizeMode.ResizeToContents not in state for state in writes)
    assert modes(table) == initial
    assert_idle(page)
    record = page.user_data_manager.get_data_by_date(snapshot.record_date)[snapshot.equipment_id]
    assert record == {"equipment_count": 3, "fragment_count": 4}
    item = table.item(0, 0)
    assert item.data(ui._RECORD_SNAPSHOT_ROLE).expected_record == record
    assert not item.icon().isNull()
    assert (table.item(0, 3).text(), table.item(0, 4).text()) == ("3", "4")
    print(f"rows={table.rowCount()} fill={durations} save={elapsed} first_tick={ticks} record={record}")


def test_visible_sorted_deferred_refresh_and_filters(page, monkeypatch):
    table = page.table
    table.setSortingEnabled(True)
    table.sortItems(0, Qt.SortOrder.DescendingOrder)
    table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
    initial = modes(table)
    snapshot = table.item(0, 0).data(ui._RECORD_SNAPSHOT_ROLE)
    assert page.user_data_manager.update_record(snapshot.equipment_id, 17, 23, snapshot.record_date,
                                                expected_name=snapshot.equipment_name)
    set_item = table.setItem
    observed = []

    def observe(row, column, item):
        if column == 0:
            observed.append((table.isSortingEnabled(), modes(table)))
        set_item(row, column, item)

    monkeypatch.setattr(table, "setItem", observe)
    page.refresh_user_table_button.click()
    assert not page.refresh_user_table_button.isEnabled()
    assert not page.busy_overlay.isHidden()
    for _ in range(200):
        if page.refresh_user_table_button.isEnabled():
            break
        QTest.qWait(25)
    assert_idle(page)
    assert "已刷新用户数据表" in page.user_data_status_label.text()
    assert len(observed) == table.rowCount()
    assert all(not sorting and QHeaderView.ResizeMode.ResizeToContents not in state
               for sorting, state in observed)
    assert table.isSortingEnabled() and modes(table) == initial
    assert table.horizontalHeader().sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
    assert table.item(0, 0).data(Qt.ItemDataRole.UserRole) == snapshot.equipment_id
    assert table.item(0, 3).text() == "17" and table.item(0, 4).text() == "23"
    page.search_input.setText(snapshot.equipment_name)
    assert 0 < table.rowCount() < len(page.all_equipment_rows)
    assert table.item(0, 0).data(ui._RECORD_SNAPSHOT_ROLE).equipment_count == 17
    page.search_input.clear()
    assert table.rowCount() == len(page.all_equipment_rows)
    assert modes(table) == initial and table.isSortingEnabled()


def test_cancel_or_replace_pending_work_keeps_latest_table(page, monkeypatch):
    original = page.table.item(0, 0).data(ui._RECORD_SNAPSHOT_ROLE)
    initial = modes(page.table)
    monkeypatch.setattr(page, "_table_refresh_chunk_size", 1)
    monkeypatch.setattr(page.user_data_manager, "get_today_or_latest_data", lambda: ("2026-01-01", {}))
    page.refresh_user_table_button.click()
    page._pending_player_table_refresh()
    page._pending_player_table_refresh()
    stale = page._pending_player_table_refresh
    page._cancel_player_table_refresh()
    stale()
    assert_idle(page)
    assert page.table.item(0, 0).data(ui._RECORD_SNAPSHOT_ROLE) == original
    assert page._active_user_record_date == original.record_date
    assert modes(page.table) == initial

    done = Mock()
    page.refresh_equipment_table(deferred=True, finished_callback=done)
    stale = page._pending_player_table_refresh
    page.refresh_equipment_table(deferred=True, finished_callback=done)
    replacement = page._pending_player_table_refresh
    stale()
    assert page._pending_player_table_refresh is replacement
    page.search_input.setText("不存在的测试装备")
    replacement()
    QApplication.processEvents()
    done.assert_not_called()
    assert page.table.rowCount() == 0
    assert_idle(page)
    page.refresh_user_table_button.click()
    delayed = page._pending_player_table_refresh
    page.search_input.clear()
    delayed()
    assert_idle(page)
    assert page.table.rowCount() == len(page.all_equipment_rows)
    assert modes(page.table) == initial


@pytest.mark.parametrize("deferred", [False, True])
def test_fill_exception_restores_table_and_allows_retry(page, monkeypatch, deferred):
    table = page.table
    table.setSortingEnabled(True)
    initial = modes(table)
    with monkeypatch.context() as failure:
        failure.setattr(table, "setItem", Mock(side_effect=RuntimeError("模拟填表失败")))
        if deferred:
            failure.setattr(page, "_table_refresh_chunk_size", table.rowCount())
            page.refresh_user_table_button.click()
            page._pending_player_table_refresh()
            page._pending_player_table_refresh()
            assert "模拟填表失败" in page.user_data_status_label.text()
            assert "已刷新" not in page.user_data_status_label.text()
        else:
            with pytest.raises(RuntimeError, match="模拟填表失败"):
                page.refresh_equipment_table()
    assert_idle(page)
    assert modes(table) == initial and table.isSortingEnabled()
    page.refresh_equipment_table()
    assert table.rowCount() == len(page.all_equipment_rows)
    assert table.item(0, 0).data(ui._RECORD_SNAPSHOT_ROLE)


def test_saved_record_survives_view_failure(page, monkeypatch):
    snapshot = page.table.item(0, 0).data(ui._RECORD_SNAPSHOT_ROLE)
    related = Mock()
    monkeypatch.setattr(page, "_refresh_related_pages_after_user_record_edit", related)
    with monkeypatch.context() as failure:
        failure.setattr(page, "_build_player_table_row", Mock(side_effect=RuntimeError("模拟加载失败")))
        assert page._apply_user_equipment_record_update(snapshot, 2, 7)
    assert "记录已保存" in page.user_data_status_label.text()
    assert "刷新失败" in page.user_data_status_label.text()
    assert [call.args[0] for call in related.call_args_list] == ["research_progress", "trend"]
    assert_idle(page)
    page.refresh_equipment_table()
    current = page.table.item(0, 0).data(ui._RECORD_SNAPSHOT_ROLE)
    assert current.expected_record == {"equipment_count": 2, "fragment_count": 7}
    assert not page._apply_user_equipment_record_update(snapshot, 9, 9)
    assert "未覆盖" in page.user_data_status_label.text()
    assert page.user_data_manager.get_data_by_date(snapshot.record_date)[snapshot.equipment_id] == current.expected_record


@pytest.mark.parametrize("phase_index", [0, 1], ids=["latest", "selected-history"])
def test_save_refreshes_selected_research_phase(page, phase_index):
    window = page.window()
    progress = window.pages["research_progress"]
    window.switch_to_page("research_progress")
    assert progress.phase_combo.count() > phase_index
    progress.phase_combo.setCurrentIndex(phase_index)
    phase = progress.phase_combo.currentData()
    target = progress.target_combo.currentData()
    table = progress.progress_table
    rainbow = table.item(0, 0).data(ui._RECORD_SNAPSHOT_ROLE)
    manager = page.user_data_manager
    assert manager.update_record(rainbow.equipment_id, 1, 2, rainbow.record_date, expected_name=rainbow.equipment_name)
    progress.refresh_progress()
    assert progress.progress_detail_label.text() == f"彩装碎片 52 / {target * 50}"

    window.switch_to_page("user_data")
    page.refresh_equipment_table()
    snapshot = ui.RecordEditSnapshot.find_in_table(page.table, rainbow.equipment_id, rainbow.equipment_name, 1, 2)
    assert snapshot is not None
    assert page._apply_user_equipment_record_update(snapshot, 3, 4)
    window.switch_to_page("research_progress")
    QApplication.processEvents()

    expected = ui.RecordEditSnapshot(snapshot.record_date, rainbow.equipment_id, rainbow.equipment_name, 3, 4, True)
    assert manager.get_data_by_date(snapshot.record_date)[rainbow.equipment_id] == expected.expected_record
    assert progress.phase_combo.currentData() == phase
    assert progress.target_combo.currentData() == target
    assert table.item(0, 0).data(ui._RECORD_SNAPSHOT_ROLE) == expected
    assert [table.item(0, column).text() for column in (3, 2, 4)] == ["3", "4", "154"]
    assert progress.progress_detail_label.text() == f"彩装碎片 154 / {target * 50}"
    assert progress.overall_percent_label.text() == f"{min(100, 154 / (target * 50) * 100):.2f}%"
