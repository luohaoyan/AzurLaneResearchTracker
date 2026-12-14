"""两个手动修改入口都必须使用弹窗打开时的装备身份。"""

from unittest.mock import Mock, patch

import pytest
from PySide6.QtWidgets import QApplication, QDialog

from core.calculation import user_data_manager as users
from core.data.equipment_identity import confirm_empty_history, history_write_lock
from ui import main_window as ui


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("page_key", ["user_data", "research_progress"])
def test_edit_checks_original_selection_and_retains_record_date(qapp, page_key, tmp_path, monkeypatch):
    day = "2026-07-11"
    library = tmp_path / "equipment_library.csv"
    header = "equipment_id,name,rarity_id,type\n"
    library.write_text(header + "S1-001,原装备,4,测试\n", encoding="utf-8-sig")
    confirm_empty_history(tmp_path, new_install=True)
    with patch.object(users.UserDataManager, "_instance", None), \
            patch.object(users.PathManager, "get_data_dir", return_value=tmp_path), \
            patch.object(users, "get_logger", Mock()):
        manager = users.UserDataManager()
    monkeypatch.setattr(manager, "_today_str", lambda: "2026-07-12")
    assert manager.update_record("S1-001", 1, 2, day)
    original = manager.get_data_by_date(day)

    window = ui.MainWindow()
    try:
        page = window.pages[page_key]
        refresh = Mock()
        related = Mock()
        monkeypatch.setattr(window, "refresh_data_dependent_pages", related)
        if page_key == "user_data":
            monkeypatch.setattr(page, "user_data_manager", manager)
            page._active_user_record_date = day
            monkeypatch.setattr(page, "refresh_equipment_table", refresh)
            edit = page._edit_user_equipment_record
            save = page._apply_user_equipment_record_update
            status = page.user_data_status_label
        else:
            monkeypatch.setattr(ui, "get_user_data_manager", lambda: manager)
            monkeypatch.setattr(page, "refresh_progress", refresh)
            edit = page._edit_progress_equipment_record
            save = page._apply_progress_equipment_record_update
            status = page.notice_label

        def accept(dialog):
            with history_write_lock(tmp_path):
                library.write_text(header + "S1-001,新装备,4,测试\n", encoding="utf-8-sig")
            dialog.equipment_count_spin.setValue(3)
            dialog.fragment_count_spin.setValue(4)
            return QDialog.DialogCode.Accepted

        monkeypatch.setattr(ui.EquipmentCountEditDialog, "exec", accept)
        selected = ui.RecordEditSnapshot(day, "S1-001", "原装备", 1, 2, True)
        edit("S1-001", "原装备", 1, 2, snapshot=selected)
        assert "名称已变化" in status.text() and "刷新" in status.text()
        assert manager.get_data_by_date(day) == original
        refreshed = ui.RecordEditSnapshot(day, "S1-001", "新装备", 1, 2, True)
        with history_write_lock(tmp_path):
            assert not save(refreshed, 3, 4)
        assert "请稍后重试" in status.text()
        with patch.object(users, "commit_history_write", side_effect=PermissionError("模拟文件占用")):
            assert not save(refreshed, 3, 4)
        assert "写入失败" in status.text()
        assert manager.get_data_by_date(day) == original
        refresh.assert_not_called()
        related.assert_not_called()
        assert save(refreshed, 3, 4)
        assert manager.get_data_by_date(day) == {"S1-001": {"equipment_count": 3, "fragment_count": 4}}
        assert not manager.get_today_data()
        refresh.assert_called_once()
        assert related.call_count == 2
    finally:
        window.close()
