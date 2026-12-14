"""人工编辑使用表格展示时的日期、装备身份和原值。"""

import csv
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock, patch

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QDialog, QMenu

from core.calculation import user_data_manager as users
from core.data.equipment_identity import confirm_empty_history, history_write_lock
from ui import main_window as ui


DAY = "2026-07-11"
TODAY = "2026-07-12"
ROOT = Path(__file__).resolve().parents[2]
PEER = """
from pathlib import Path
import sys
from core.utils.path_manager import PathManager
PathManager._project_root = Path.cwd()
from core.calculation.user_data_manager import get_user_data_manager
assert get_user_data_manager().update_record(sys.argv[1], 77, 88, sys.argv[3], expected_name=sys.argv[2])
"""


@pytest.fixture(scope="module")
def window():
    app = QApplication.instance() or QApplication([])
    window = ui.MainWindow()
    yield window
    window.close()
    app.processEvents()


def counts(equipment, fragments):
    return {"equipment_count": equipment, "fragment_count": fragments}


@pytest.fixture
def archive(window, tmp_path, monkeypatch):
    progress = window.pages["research_progress"]
    progress.refresh_progress()
    table = progress.progress_table
    items = [table.item(row, 0) for row in range(table.rowCount())]
    pairs = [(item.data(Qt.ItemDataRole.UserRole), item.text()) for item in items
             if item.data(Qt.ItemDataRole.UserRole)]
    first, second = pairs[:2]
    data = tmp_path / "data"
    data.mkdir()
    confirm_empty_history(data, new_install=True)
    with (data / "equipment_library.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["equipment_id", "name", "rarity_id", "type"])
        writer.writerows((eid, name, 4, "测试") for eid, name in pairs)
    with patch.object(users.UserDataManager, "_instance", None), \
            patch.object(users.PathManager, "get_data_dir", return_value=data), \
            patch.object(users, "get_logger", Mock()):
        manager = users.UserDataManager()
    monkeypatch.setattr(manager, "_today_str", lambda: TODAY)
    monkeypatch.setattr(ui, "get_user_data_manager", lambda: manager)
    user = window.pages["user_data"]
    monkeypatch.setattr(user, "user_data_manager", manager)
    monkeypatch.setattr(user, "all_equipment_rows", [
        row for row in user.all_equipment_rows if row["equipment_id"] in {first[0], second[0]}
    ])
    monkeypatch.setattr(window, "refresh_data_dependent_pages", Mock())
    assert manager.update_record(second[0], 5, 6, DAY)
    return manager, first, second


@pytest.mark.parametrize("page_key", ["user_data", "research_progress"])
@pytest.mark.parametrize("scenario", [
    "normal", "new_day", "new_day_refresh", "same_day", "menu_move", "menu_conflict",
    "delete", "missing_to_zero", "zero_deleted", "missing", "zero", "other_changed",
])
def test_edit_through_menu(window, archive, tmp_path, monkeypatch, page_key, scenario):
    manager, (eid, name), (other_id, _) = archive
    original = (0, 0) if scenario in {"missing", "missing_to_zero", "zero", "zero_deleted"} else (1, 2)
    if scenario not in {"missing", "missing_to_zero"}:
        assert manager.update_record(eid, *original, DAY)
    page = window.pages[page_key]
    if page_key == "user_data":
        table, refresh = page.table, page.refresh_equipment_table
        menu_handler, status = page._show_user_table_context_menu, page.user_data_status_label
    else:
        table, refresh = page.progress_table, page.refresh_progress
        menu_handler, status = page._show_progress_table_context_menu, page.notice_label
    refresh()
    selected = next(row for row in range(table.rowCount())
                    if table.item(row, 0).data(Qt.ItemDataRole.UserRole) == eid)
    position = QPoint(1, table.rowViewportPosition(selected) + 1)
    status.setText("")
    opened = []

    def choose(menu, *_):
        with history_write_lock(tmp_path / "data"):
            assert table.item(selected, 0).text() == name
        if scenario in {"menu_move", "menu_conflict"}:
            if scenario == "menu_conflict":
                assert manager.update_record(eid, 1, 88, DAY)
            refresh()
            for order in (Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder):
                table.sortItems(3, order)
                if table.item(selected, 0).data(Qt.ItemDataRole.UserRole) != eid:
                    break
            assert table.item(selected, 0).data(Qt.ItemDataRole.UserRole) != eid
        return next(action for action in menu.actions() if "修改装备" in action.text())

    def accept(dialog):
        opened.append(dialog.values())
        if scenario in {"new_day", "new_day_refresh", "same_day"}:
            day = DAY if scenario == "same_day" else TODAY
            subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", PEER, eid, name, day],
                           cwd=tmp_path, env=dict(os.environ, PYTHONPATH=str(ROOT)),
                           timeout=12, check=True, capture_output=True)
            assert manager.get_data_by_date(day)[eid] == counts(77, 88)
            if scenario == "new_day_refresh":
                refresh()
        elif scenario in {"delete", "zero_deleted"}:
            assert manager.delete_record(eid, DAY)
        elif scenario == "missing_to_zero":
            assert manager.update_record(eid, 0, 0, DAY)
        elif scenario == "other_changed":
            assert manager.update_record(other_id, 7, 8, DAY)
        dialog.equipment_count_spin.setValue(3)
        dialog.fragment_count_spin.setValue(4)
        return QDialog.DialogCode.Accepted

    class EditMenu(QMenu):
        def exec(self, *_):
            return choose(self)

    monkeypatch.setattr(ui, "QMenu", EditMenu)
    monkeypatch.setattr(ui.EquipmentCountEditDialog, "exec", accept)
    menu_handler(position)
    assert opened == [original]
    previous = manager.get_data_by_date(DAY)
    assert previous[other_id] == (counts(7, 8) if scenario == "other_changed" else counts(5, 6))
    today = {eid: counts(77, 88)} if scenario in {"new_day", "new_day_refresh"} else {}
    assert manager.get_today_data() == today
    conflicts = {"same_day": counts(77, 88), "menu_conflict": counts(1, 88),
                 "delete": None, "zero_deleted": None, "missing_to_zero": counts(0, 0)}
    if scenario in conflicts:
        assert previous.get(eid) == conflicts[scenario]
        assert "刷新" in status.text() and "已修改" not in status.text()
        window.refresh_data_dependent_pages.assert_not_called()
    else:
        assert previous[eid] == counts(3, 4)
        assert "已修改" in status.text() and DAY in status.text() and name in status.text()
        assert window.refresh_data_dependent_pages.call_count == 2


def test_filtered_deferred_user_table_keeps_snapshot(window, archive, monkeypatch):
    manager, (eid, name), _ = archive
    assert manager.update_record(eid, 1, 2, DAY)
    page = window.pages["user_data"]
    monkeypatch.setattr(page, "_table_refresh_chunk_size", 1)
    page.search_input.setText(name)
    try:
        page.refresh_equipment_table(deferred=True)
        assert manager.update_record(eid, 77, 88, TODAY)
        page._pending_player_table_refresh()
        assert page.table.rowCount() == 1
        snapshot = page.table.item(0, 0).data(ui._RECORD_SNAPSHOT_ROLE)
        assert snapshot == ui.RecordEditSnapshot(DAY, eid, name, 1, 2, True)
        assert page._apply_user_equipment_record_update(snapshot, 3, 4)
        assert manager.get_data_by_date(DAY)[eid] == counts(3, 4)
        assert manager.get_today_data()[eid] == counts(77, 88)
    finally:
        page.search_input.clear()
