"""首次建档只使用临时档案，后台更新只读取测试提供的资料。"""

import shutil
from datetime import date, timedelta
from threading import get_ident
from time import monotonic
from unittest.mock import Mock

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from core.data.equipment_identity import HistoryState, get_history_state
from ui import main_window as ui


@pytest.fixture
def startup(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    equipment = ui.get_equipment_manager()
    records = ui.get_user_data_manager()
    shutil.copyfile(equipment.csv_path, tmp_path / "equipment_library.csv")
    monkeypatch.setattr(records, "_records_dir", tmp_path / "user_records")
    question = Mock(return_value=QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "question", question)
    window = ui.MainWindow()
    monkeypatch.setattr(ui.PathManager, "get_data_dir", lambda: tmp_path)
    page = window.pages["user_data"]
    update = Mock(return_value={"success": True, "message": "更新成功"})
    monkeypatch.setattr(page.automation_bridge, "run_crawler_update", update)
    try:
        yield window, page, question, update
    finally:
        wait_idle(page)
        window.close()
        app.processEvents()


def wait_idle(page):
    deadline = monotonic() + 8
    while page.task_manager.is_running():
        assert monotonic() < deadline
        QTest.qWait(10)


@pytest.mark.parametrize("existing_folder", [False, True])
def test_first_run_then_first_edit(startup, tmp_path, existing_folder):
    window, page, question, update = startup
    folder = tmp_path / "user_records"
    if existing_folder:
        folder.mkdir()
    observed = []

    def download(*args, **kwargs):
        observed.append((get_ident(), get_history_state(tmp_path)))
        return {"success": True, "message": "更新成功"}

    update.side_effect = download
    window.initialize_user_profile()
    wait_idle(page)
    assert len(observed) == 1
    assert observed[0][0] != get_ident()
    assert observed[0][1] == HistoryState.EMPTY
    assert not list(folder.glob("*.csv"))
    assert page.table.rowCount() == len(page.all_equipment_rows) > 0
    for row in range(page.table.rowCount()):
        assert (page.table.item(row, 3).text(), page.table.item(row, 4).text()) == ("0", "0")
    window.initialize_user_profile()
    snapshot = page.table.item(0, 0).data(ui._RECORD_SNAPSHOT_ROLE)
    assert not snapshot.exists
    assert page._apply_user_equipment_record_update(snapshot, 2, 7)
    assert get_history_state(tmp_path) == HistoryState.READY
    assert page.user_data_manager.get_today_data() == {
        snapshot.equipment_id: {"equipment_count": 2, "fragment_count": 7}
    }
    window.initialize_user_profile()
    question.assert_called_once()
    update.assert_called_once()


def test_offline_then_retry(startup, tmp_path):
    window, page, question, update = startup
    update.side_effect = [{"success": False, "message": "离线"}, {"success": True, "message": "成功"}]
    window.initialize_user_profile()
    wait_idle(page)
    assert not window.library_retry_button.isHidden()
    assert "本地装备库" in window.statusBar().currentMessage()
    assert page.table.rowCount() > 0
    window.library_retry_button.click()
    wait_idle(page)
    question.assert_called_once()
    assert update.call_count == 2
    assert window.library_retry_button.isHidden()
    assert get_history_state(tmp_path) == HistoryState.EMPTY


def test_decline_keeps_missing_directory(startup, tmp_path):
    window, page, question, update = startup
    question.return_value = QMessageBox.StandardButton.No
    window.initialize_user_profile()
    question.assert_called_once()
    update.assert_not_called()
    assert not (tmp_path / "user_records").exists()


@pytest.mark.parametrize("case", ["interrupted", "invalid", "existing", "restored"])
def test_other_histories_never_trigger_download(startup, tmp_path, case):
    window, page, question, update = startup
    folder = tmp_path / "user_records"
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    target = folder / f"{yesterday}.csv"
    equipment_id = page.table.item(0, 0).data(ui._RECORD_SNAPSHOT_ROLE).equipment_id

    def restore(*args):
        folder.mkdir()
        target.write_text(f"equipment_id,equipment_count,fragment_count\n{equipment_id},3,8\n", encoding="utf-8")
        return QMessageBox.StandardButton.Yes

    if case == "restored":
        question.side_effect = restore
    else:
        restore()
        if case == "interrupted":
            (folder / ".history-write-pending").touch()
        elif case == "invalid":
            target.write_text("broken\n", encoding="utf-8")
    window.initialize_user_profile()
    assert question.call_count == int(case == "restored")
    update.assert_not_called()
    assert not (folder / ".confirmed-empty-v1").exists()
    if case in ("existing", "restored"):
        assert page.user_data_manager.get_today_or_latest_data() == (
            yesterday, {equipment_id: {"equipment_count": 3, "fragment_count": 8}}
        )
