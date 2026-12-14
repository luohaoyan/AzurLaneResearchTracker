"""两页人工编辑不得截断既有装备数或碎片数。"""

import shutil
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox

from core.calculation.user_data_manager import get_user_data_manager
from core.data.equipment_identity import confirm_empty_history
from ui import main_window as ui


DAY = "2026-07-11"
LARGE = 2**63 + 1


@pytest.fixture(scope="module")
def window():
    app = QApplication.instance() or QApplication([])
    window = ui.MainWindow()
    yield window
    window.close()
    app.processEvents()


@pytest.fixture(params=["user_data", "research_progress"])
def entry(request, window, tmp_path, monkeypatch):
    manager = get_user_data_manager()
    shutil.copyfile(manager._records_dir.parent / "equipment_library.csv", tmp_path / "equipment_library.csv")
    confirm_empty_history(tmp_path, new_install=True)
    monkeypatch.setattr(manager, "_records_dir", tmp_path / "user_records")
    monkeypatch.setattr(manager, "_today_str", lambda: "2026-07-12")
    monkeypatch.setattr(window, "refresh_data_dependent_pages", Mock())
    progress = window.pages["research_progress"]
    progress.refresh_progress()
    table = progress.progress_table
    role = Qt.ItemDataRole.UserRole
    item = next(table.item(row, 0) for row in range(table.rowCount()) if table.item(row, 0).data(role))
    eid, name = item.data(role), item.text()
    if request.param == "user_data":
        page = window.pages["user_data"]
        refresh, edit, status = page.refresh_equipment_table, page._edit_user_equipment_record, page.user_data_status_label
    else:
        refresh, edit, status = progress.refresh_progress, progress._edit_progress_equipment_record, progress.notice_label

    def run(original, interact):
        assert manager.update_record(eid, *original, DAY, expected_name=name)
        refresh()
        status.clear()
        path = manager._records_dir / f"{DAY}.csv"
        opened = []

        def execute(dialog):
            opened.append(dialog.values())
            buttons = dialog.findChild(QDialogButtonBox)
            interact(dialog, buttons, manager, eid, path)
            return dialog.result()

        monkeypatch.setattr(ui.EquipmentCountEditDialog, "exec", execute)
        edit(eid, name, *original)
        assert opened == [original]
        assert not manager.get_today_data()
        record = manager.get_data_by_date(DAY)[eid]
        return (record["equipment_count"], record["fragment_count"]), status.text(), path.read_bytes()

    return run


@pytest.mark.parametrize("large", [999999, 1000000, 2**31, LARGE])
@pytest.mark.parametrize("field", ["equipment", "fragment"])
def test_edit_other_count_preserves_original(entry, field, large):
    original = (large, 2) if field == "equipment" else (1, large)

    def change(dialog, buttons, *_):
        if field == "equipment":
            dialog.fragment_count_spin.setValue(4)
        else:
            dialog.equipment_count_spin.setValue(3)
        buttons.button(QDialogButtonBox.StandardButton.Save).click()

    saved, message, _ = entry(original, change)
    assert saved == ((large, 4) if field == "equipment" else (3, large))
    assert "已修改" in message and DAY in message


def test_edit_both_large_counts(entry):
    def change(dialog, buttons, *_):
        assert dialog.equipment_count_spin.text() == str(LARGE)
        assert dialog.fragment_count_spin.text() == "1000000"
        dialog.equipment_count_spin.setText("0")
        dialog.fragment_count_spin.setText(str(LARGE + 2))
        buttons.button(QDialogButtonBox.StandardButton.Save).click()

    saved, message, _ = entry((LARGE, 1000000), change)
    assert saved == (0, LARGE + 2)
    assert "已修改" in message


@pytest.mark.parametrize("scenario", ["cancel", "conflict", "invalid"])
def test_unsaved_large_counts_preserve_csv(entry, window, scenario):
    original = (1000000, LARGE)
    before = []

    def change(dialog, buttons, manager, eid, path):
        dialog.equipment_count_spin.setText("3")
        if scenario == "conflict":
            assert manager.update_record(eid, 1000000, LARGE + 1, DAY)
        before.append(path.read_bytes())
        if scenario == "invalid":
            for text in ("", "-1", "1.5", "1e3", "1_000"):
                dialog.fragment_count_spin.setText(text)
                buttons.button(QDialogButtonBox.StandardButton.Save).click()
                assert dialog.result() != QDialog.DialogCode.Accepted
                assert "碎片数" in dialog.hint.text() and "尚未保存" in dialog.hint.text()
        button = QDialogButtonBox.StandardButton.Save if scenario == "conflict" else QDialogButtonBox.StandardButton.Cancel
        buttons.button(button).click()

    saved, message, contents = entry(original, change)
    assert before == [contents]
    assert saved == ((1000000, LARGE + 1) if scenario == "conflict" else original)
    assert "已修改" not in message
    if scenario == "conflict":
        assert "刷新" in message
    window.refresh_data_dependent_pages.assert_not_called()
