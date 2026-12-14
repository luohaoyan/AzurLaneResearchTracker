"""离线验证同步事务与用户录入之间的提交边界。"""

import os
from pathlib import Path
import runpy
import subprocess
import sys
from unittest.mock import Mock, patch

import pytest

from core.calculation import user_data_manager as users
from core.cli import app
from core.data import crawler_sync, equipment_identity as identity
from core.data.equipment_manager import EquipmentManager


ROOT = Path(__file__).resolve().parents[2]
SETUP = runpy.run_path(str(Path(__file__).with_name("test_sync_identity_guard.py")))
BASE = SETUP["AB"]
NEW = ("G0009", "new")


@pytest.fixture
def task(tmp_path):
    return SETUP["_project"](tmp_path, BASE, BASE + [NEW])


def manager_at(data):
    with patch.object(users.UserDataManager, "_instance", None), \
            patch.object(users.PathManager, "get_data_dir", return_value=data), \
            patch.object(users, "get_logger", Mock()):
        return users.UserDataManager()


@pytest.fixture
def manager(task, monkeypatch):
    manager = manager_at(task.data_root)
    monkeypatch.setattr(app, "get_user_data_manager", lambda: manager)
    monkeypatch.setattr(app, "_print_record_summary", Mock())
    equipment = Mock()
    equipment.parse_research_id = EquipmentManager.parse_research_id
    equipment.get_by_id.side_effect = lambda eid: next(
        (row for row in task._load_current_library_rows() if row["equipment_id"] == eid), None
    )
    monkeypatch.setattr(app, "get_equipment_manager", lambda: equipment)
    return manager


def test_cancel_at_100_blocks_foreign_cli_and_rollback_writer(task, manager, monkeypatch):
    data = task.data_root
    before = SETUP["_snapshot"](data)
    attempts = []
    restore = crawler_sync._restore_changes

    def check_restore(*args):
        attempts.append(manager.update_record("G0001", 1, 2))
        restore(*args)

    def cancel(percent, *_):
        if percent == 100:
            assert app.get_equipment_manager().get_by_id("G0009")["name"] == "new"
            child = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-c",
                 "from pathlib import Path\n"
                 "from core.utils.path_manager import PathManager\n"
                 "PathManager._project_root = Path.cwd()\n"
                 "from core.cli.app import command_record\n"
                 "raise SystemExit(command_record(['G0009', '9', '10']))"],
                cwd=data.parent, env=dict(os.environ, PYTHONPATH=str(ROOT), PYTHONUTF8="1"),
                capture_output=True, encoding="utf-8", timeout=15,
            )
            assert child.returncode == 1 and "请稍后重试" in child.stdout, (child.stdout, child.stderr)
            return False

    monkeypatch.setattr(crawler_sync, "_restore_changes", check_restore)
    with pytest.raises(RuntimeError, match="取消"):
        task.sync("cancel", progress_callback=cancel)
    assert attempts == [False]
    assert SETUP["_snapshot"](data) == before
    assert not identity.EquipmentIdentity(data, dict(BASE)).orphan_ids


@pytest.mark.parametrize("result", ["rollback", "reassigned", "success"])
def test_cli_selection_survives_only_matching_commit(task, manager, result, capsys):
    selections = []
    data = task.data_root

    def select(percent, *_):
        if percent == 100:
            selections.append(app._build_record_entry("G0009", 9, 10))
            return result == "success"

    if result == "success":
        task.sync("first", progress_callback=select)
    else:
        with pytest.raises(RuntimeError, match="取消"):
            task.sync("first", progress_callback=select)
        if result == "reassigned":
            SETUP["_csv"](data.parent / "stage/equipment_library_stage.csv", crawler_sync.CSV_LIBRARY_FIELDNAMES,
                          [(eid, name, "4", "测试") for eid, name in BASE + [("G0009", "different")]])
            task.sync("second")

    assert len(selections) == 1 and selections[0][0].expected_name == "new"
    with patch.object(app, "_build_record_entry", return_value=selections[0]):
        status = app.command_record(["G0009", "9", "10"])
    if result == "success":
        assert status == 0
        assert manager.get_today_data() == {"G0009": {"equipment_count": 9, "fragment_count": 10}}
    else:
        assert status == 1 and manager.get_today_data() == {}
        reason = "已不存在" if result == "rollback" else "名称已变化"
        assert reason in capsys.readouterr().out
        assert not list((data / "user_records").glob("20*.csv"))
    ids = [row["equipment_id"] for row in task._load_current_library_rows()]
    assert not identity.EquipmentIdentity(data, ids).orphan_ids


def test_manifest_publication_holds_archive_lock_but_preparation_does_not(task, manager, monkeypatch):
    replace = os.replace
    events = []

    def prepare(percent, *_):
        if percent == 80:
            with identity.history_write_lock(task.data_root):
                events.append("prepared")
            assert not manager.update_record("G0001", 2, 3, expected_name="A")
            assert "同步" in manager.last_save_error

    def publish(source, target):
        if Path(target).name == "crawler_sync_manifest.json":
            events.append(manager.update_record("G0009", 2, 3))
        return replace(source, target)

    monkeypatch.setattr(os, "replace", publish)
    task.sync("publish", progress_callback=prepare)
    assert events == ["prepared", False]
    assert manager.get_today_data() == {}
    assert manager.update_record("G0001", 2, 3, expected_name="A")
    assert manager.get_today_data()["G0001"]["fragment_count"] == 3


def test_writer_first_releases_sync_lock_without_replacing_tables(task, manager):
    before = SETUP["_snapshot"](task.data_root)
    with identity.history_write_lock(task.data_root):
        with pytest.raises(BlockingIOError, match="请稍后重试"):
            task.sync("busy")
    assert SETUP["_snapshot"](task.data_root) == before
    task.sync("retry")
    assert manager.update_record("G0009", 1, 2, expected_name="new")


def test_recursive_commit_rejects_same_archive_only(task, manager, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    identity.confirm_empty_history(other, new_install=True)
    independent = manager_at(other)
    commit = users.commit_history_write
    results = []

    def nested(*args, **kwargs):
        with patch.object(users, "commit_history_write", commit):
            results.append(manager.update_record("G0002", 4, 5))
            results.append(independent.update_record("G0002", 4, 5))
        return commit(*args, **kwargs)

    with patch.object(users, "commit_history_write", nested):
        assert manager.update_record("G0001", 2, 3, expected_name="A")
    assert results == [False, True]
    assert manager.last_save_error == ""
    assert manager.get_today_data() == {"G0001": {"equipment_count": 2, "fragment_count": 3}}
    assert independent.get_today_data() == {"G0002": {"equipment_count": 4, "fragment_count": 5}}
    assert manager.update_record("G0002", 4, 5, expected_name="B")


def test_failed_recovery_blocks_even_matching_selection(task, manager):
    with patch.object(crawler_sync, "_restore_changes", side_effect=OSError("模拟恢复失败")):
        with pytest.raises(crawler_sync.SyncRecoveryError, match="恢复失败"):
            task.sync("interrupted", progress_callback=lambda percent, *_: percent != 100)
    marker = task.data_root / identity.SYNC_LOCK_NAME
    evidence = marker.read_bytes()
    assert app.get_equipment_manager().get_by_id("G0009")["name"] == "new"
    assert app.command_record(["G0009", "2", "3"]) == 1
    assert "恢复" in manager.last_save_error
    assert marker.read_bytes() == evidence and manager.get_today_data() == {}


@pytest.mark.parametrize("damage", ["missing", "duplicate_id", "duplicate_name", "header", "short", "extra",
                                    "bad_quote", "bad_rarity", "nul"])
def test_formal_library_must_be_intact(task, manager, damage):
    library = task.data_root / "equipment_library.csv"
    contents = library.read_text(encoding="utf-8-sig")
    if damage == "missing":
        library.unlink()
    elif damage == "header":
        library.write_text(contents.replace("type", "name"), encoding="utf-8-sig")
    else:
        bad_row = {
            "duplicate_id": "G0001,A,4,测试", "duplicate_name": "G0003,A,4,测试",
            "short": "G0003,C,4", "extra": "G0003,C,4,测试,more", "bad_quote": 'G0003,"C,4,测试',
            "bad_rarity": "G0003,C,no,测试", "nul": "G0003,C,4,测\x00试",
        }[damage]
        library.write_text(contents + bad_row + "\n", encoding="utf-8-sig")
    history = task.data_root / "user_records"
    before = SETUP["_snapshot"](history)
    assert not manager.update_record("G0001", 1, 2, expected_name="A")
    assert "刷新" in manager.last_save_error
    assert SETUP["_snapshot"](history) == before


def test_cli_batch_checks_each_original_selection(task, manager, tmp_path, monkeypatch, capsys):
    batch = tmp_path / "batch.csv"
    SETUP["_csv"](batch, manager.FIELDNAMES, [("G0001", "4", "5"), ("G0002", "6", "7")])
    save = manager.update_record

    def change_between_rows(eid, *args, **kwargs):
        if eid == "G0002":
            SETUP["_csv"](task.data_root / "equipment_library.csv", crawler_sync.CSV_LIBRARY_FIELDNAMES,
                          [("G0001", "A", "4", "测试"), ("G0002", "changed", "4", "测试")])
        return save(eid, *args, **kwargs)

    monkeypatch.setattr(manager, "update_record", change_between_rows)
    assert app.command_record(batch_file=str(batch)) == 1
    output = capsys.readouterr().out
    assert "成功 1 条，失败 1 条" in output and "G0002" in output and "名称已变化" in output
    assert manager.get_today_data() == {"G0001": {"equipment_count": 4, "fragment_count": 5}}


def test_cli_interactive_rechecks_after_input(task, manager, monkeypatch, capsys):
    equipment = app.get_equipment_manager()
    equipment.get_all.return_value = [equipment.get_by_id("G0001")]
    equipment.get_with_rarity_name.return_value = {"rarity_name": "测试"}

    def enter(*_):
        with identity.history_write_lock(task.data_root):
            SETUP["_csv"](task.data_root / "equipment_library.csv", crawler_sync.CSV_LIBRARY_FIELDNAMES,
                          [("G0001", "changed", "4", "测试")])
        return "1 2"

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(app, "_safe_console_input", enter)
    assert app.command_record() == 1
    assert "名称已变化" in capsys.readouterr().out
    assert manager.get_today_data() == {}
