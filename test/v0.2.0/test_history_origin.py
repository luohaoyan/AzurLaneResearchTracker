"""历史离线、新装和存量空档案的跨入口验证。"""

import hashlib
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

import pytest

from core.calculation import user_data_manager as users
from core.data import equipment_crawler as atlas
from core.data import equipment_manager as equipment
from core.data.equipment_identity import EquipmentIdentity, HistoryState, confirm_empty_history
from core.utils.path_manager import PathManager


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(PathManager, "_project_root", tmp_path)
    for module, cls in [(users, users.UserDataManager), (equipment, equipment.EquipmentManager)]:
        monkeypatch.setattr(module, "_instance_cache", None)
        monkeypatch.setattr(cls, "_instance", None)
    return runpy.run_path(str(ROOT / "test/v0.5.0/test_sync_identity_guard.py"))


def hashes(root):
    return {path.relative_to(root): hashlib.sha256(path.read_bytes()).digest()
            for path in root.rglob("*") if path.is_file()}


def crawl(name):
    card = atlas.EquipmentCard("", name, "金色", 4, "super_rare", "测试", "", "", 1)
    return atlas.assign_crawl_ids([card])[0].crawl_id


def restart(root, expected, *, gui=False):
    """使用同一份合成档案，但让模块缓存、Qt 和单例从头初始化。"""
    code = """
import sys
from pathlib import Path
from core.utils.path_manager import PathManager
PathManager._project_root = Path(sys.argv[1])
from core.calculation.user_data_manager import get_user_data_manager
from core.data.equipment_identity import EquipmentIdentity
from core.data.equipment_manager import get_equipment_manager
manager = get_equipment_manager()
def check():
    guard = EquipmentIdentity(manager.data_dir, [row['equipment_id'] for row in manager.get_all()])
    assert guard.state.name == sys.argv[2], guard.state
    if guard.state.name == 'READY':
        assert 'G0009' in guard.orphan_ids
check()
if sys.argv[3] == 'True':
    from PySide6.QtWidgets import QApplication
    from ui.main_window import MainWindow
    app = QApplication([])
    window = MainWindow()
    app.processEvents()
    window.close()
get_user_data_manager().get_today_or_latest_data()
check()
"""
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", TEMP=tmp, TMP=tmp,
                   MPLCONFIGDIR=tmp, PYTHONPATH=str(ROOT))
        subprocess.run([sys.executable, "-B", "-c", code, str(root), expected.name, str(gui)],
                       env=env, cwd=root, timeout=35, check=True)


def test_offline_gui_restart_and_restore(tmp_path, project):
    current = project["AB"]
    task = project["_project"](tmp_path, current, current + [("G0009", "NEW")])
    data = task.data_root
    project["_csv"](data / "rarities.csv", ["rarity_id", "name", "color_hex", "sort_order"],
                    [("4", "测试", "#ffffff", "4")])
    project["_history"](data, "G0009")
    folder = data / "user_records"
    original = hashes(data)
    with pytest.raises(ValueError, match="历史引用"):
        task.preflight()
    offline = folder.rename(data / "records_offline")
    before = hashes(data)
    manager = users.get_user_data_manager()
    assert manager.get_today_or_latest_data()[1] == {}
    assert manager.get_all_history() == {}
    assert manager.get_history("G0009") == []
    assert not manager.update_record("G0001", 1, 0)
    assert crawl("A") == "G0001"
    restart(tmp_path, HistoryState.MISSING, gui=True)
    assert not folder.exists()
    for action in (lambda: crawl("NEW"), task.preflight, task.sync):
        with pytest.raises(ValueError, match="缺失"):
            action()
        assert hashes(data) == before
    offline.rename(folder)
    restart(tmp_path, HistoryState.READY)
    for action in (task.preflight, task.sync):
        with pytest.raises(ValueError, match="历史引用"):
            action()
        assert hashes(data) == original


@pytest.mark.parametrize("seed", [[], [("G0753", "seed")]])
def test_explicit_install_with_or_without_seed(tmp_path, project, seed):
    task = project["_project"](tmp_path, seed, seed + [("G0009", "NEW")])
    data = task.data_root
    (data / "user_records").rename(tmp_path / "fixture-records")
    with pytest.raises(ValueError, match="缺失"):
        crawl("NEW")
    assert confirm_empty_history(data, new_install=True) == HistoryState.NEW
    restart(tmp_path, HistoryState.EMPTY)
    assert crawl("NEW") == ("G0755" if seed else "G0001")
    task.preflight()
    result = task.sync()
    assert any(row["equipment_id"] == "G0009" for row in result.final_library_rows)


def test_legacy_empty_first_write_loss_and_restore(tmp_path, project):
    data = PathManager.get_data_dir()
    folder = data / "user_records"
    folder.mkdir()
    manager = users.get_user_data_manager()
    assert not manager.update_record("G0001", 1, 0)
    with pytest.raises(ValueError, match="来源未确认"):
        crawl("NEW")
    with pytest.raises(ValueError):
        confirm_empty_history(data, new_install=True)
    assert confirm_empty_history(data, new_install=False) == HistoryState.EMPTY
    assert manager.update_record("G0009", 1, 0)
    restart(tmp_path, HistoryState.READY)
    assert manager.update_record("G0009", 2, 0)
    assert manager.get_today_data()["G0009"]["equipment_count"] == 2
    offline = folder.rename(data / "offline")
    assert not manager.update_record("G0002", 1, 0)
    assert not folder.exists()
    folder.mkdir()
    restart(tmp_path, HistoryState.UNVERIFIED)
    assert not manager.update_record("G0002", 1, 0)
    folder.rmdir()
    offline.rename(folder)
    with pytest.raises(ValueError, match="历史引用"):
        EquipmentIdentity(data, []).claim("G0009")


def test_damaged_history_cannot_be_confirmed_or_overwritten(tmp_path, project):
    data = PathManager.get_data_dir()
    manager = users.get_user_data_manager()
    folder = data / "user_records"
    folder.mkdir()
    (folder / f"{manager._today_str()}.csv").write_bytes(b"\xff")
    before = hashes(data)
    for new in (True, False):
        with pytest.raises(ValueError):
            confirm_empty_history(data, new_install=new)
    assert not manager.update_record("G0001", 1, 0)
    assert EquipmentIdentity(data, []).state == HistoryState.UNKNOWN
    assert hashes(data) == before


def test_header_only_needs_confirmation_and_invalid_marker_blocks(tmp_path, project):
    data = PathManager.get_data_dir()
    project["_history"](data)
    before = hashes(data)
    assert EquipmentIdentity(data, []).state == HistoryState.UNVERIFIED
    assert hashes(data) == before
    confirm_empty_history(data, new_install=False)
    marker, = hashes(data).keys() - before.keys()
    (data / marker).write_bytes(b"invalid")
    assert EquipmentIdentity(data, []).state == HistoryState.UNKNOWN
    with pytest.raises(ValueError, match="无法确认"):
        crawl("NEW")


def test_first_write_then_loss_of_only_csv(tmp_path, project):
    data = PathManager.get_data_dir()
    confirm_empty_history(data, new_install=True)
    manager = users.get_user_data_manager()
    assert manager.update_record("G0009", 0, 0)
    assert EquipmentIdentity(data, []).orphan_ids == {"G0009"}
    record, = (data / "user_records").glob("*.csv")
    record.rename(tmp_path / "offline.csv")
    assert EquipmentIdentity(data, []).state == HistoryState.UNVERIFIED
