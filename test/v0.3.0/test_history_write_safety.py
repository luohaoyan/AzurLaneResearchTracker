"""只在合成档案中注入读取、写入和提交故障。"""

import builtins
import csv
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import Mock, patch

import pytest

from core.calculation import user_data_manager as users
from core.data.equipment_identity import EquipmentIdentity, HistoryState, confirm_empty_history


DAY = "2026-01-02"
OTHER = "2026-01-01"


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setattr(users.PathManager, "get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(users.UserDataManager, "_instance", None)
    monkeypatch.setattr(users, "get_logger", Mock())
    return users.UserDataManager()


def snapshot(folder):
    return {path.name: path.read_bytes() for path in folder.iterdir()}


def guard(manager):
    return EquipmentIdentity(manager._records_dir.parent, ["G0001"])


def assert_protected(manager):
    current = guard(manager)
    assert current.state == HistoryState.READY
    with pytest.raises(ValueError, match="历史引用"):
        current.claim("G0009")


@pytest.fixture
def populated(manager, tmp_path):
    confirm_empty_history(tmp_path, new_install=True)
    assert manager.update_record("G0001", 2, 3, DAY)
    assert manager.update_record("G0009", 4, 5, DAY)
    assert manager.update_record("G0001", 6, 7, OTHER)
    return manager


def fail_row(writer, row):
    if row["equipment_id"] == "G0009":
        raise OSError("模拟写行失败")
    return original_row(writer, row)


original_row = csv.DictWriter.writerow


@pytest.mark.parametrize("delete", [False, True])
def test_interrupted_row(populated, delete):
    before = snapshot(populated._records_dir)
    with patch.object(csv.DictWriter, "writerow", fail_row):
        assert not change(populated, delete)
    assert snapshot(populated._records_dir) == before
    assert_protected(populated)
    assert change(populated, delete)
    assert_protected(populated)


def change(manager, delete):
    if delete:
        return manager.delete_record("G0001", DAY)
    return manager.update_record("G0002", 1, 0, DAY)


@pytest.mark.parametrize("delete", [False, True])
def test_failed_business_read(populated, delete):
    before = snapshot(populated._records_dir)
    original_open = builtins.open

    def fail_read(path, mode="r", *args, **kwargs):
        if "r" in mode and Path(path) == populated._records_dir / f"{DAY}.csv":
            raise OSError("模拟预检后业务读取失败")
        return original_open(path, mode, *args, **kwargs)

    with patch("builtins.open", fail_read):
        assert populated.get_data_by_date(DAY) == {}
        assert not change(populated, delete)
    assert snapshot(populated._records_dir) == before
    assert_protected(populated)
    assert change(populated, delete)


def test_first_save_failure_can_retry(manager, tmp_path):
    confirm_empty_history(tmp_path, new_install=True)
    before = snapshot(manager._records_dir)
    with patch("builtins.open", side_effect=OSError("模拟打开失败")):
        assert not manager.update_record("G0009", 1, 0, DAY)
    assert guard(manager).state == HistoryState.EMPTY
    assert snapshot(manager._records_dir) == before
    assert manager.update_record("G0009", 1, 0, DAY)
    assert_protected(manager)


def test_absent_delete_keeps_legacy_confirmation(manager, tmp_path):
    manager._records_dir.mkdir()
    path = manager._records_dir / f"{DAY}.csv"
    path.write_text(",".join(manager.FIELDNAMES) + "\n", encoding="utf-8-sig")
    confirm_empty_history(tmp_path, new_install=False)
    before = snapshot(manager._records_dir)
    assert not manager.delete_record("G0009", DAY)
    assert guard(manager).state == HistoryState.EMPTY
    assert snapshot(manager._records_dir) == before
    assert manager.update_record("G0009", 1, 0, DAY)


def test_last_delete_allows_next_write(manager, tmp_path):
    confirm_empty_history(tmp_path, new_install=True)
    assert manager.update_record("G0009", 1, 0, DAY)
    assert manager.delete_record("G0009", DAY)
    assert guard(manager).state == HistoryState.EMPTY
    assert manager.update_record("G0001", 1, 0, DAY)
    assert manager.get_data_by_date(DAY) == {"G0001": {"equipment_count": 1, "fragment_count": 0}}


@pytest.mark.parametrize("delete", [False, True])
@pytest.mark.parametrize("failure", ["close", "replace", "validation"])
def test_commit_failures(populated, delete, failure):
    before = snapshot(populated._records_dir)
    real_open = builtins.open

    class BrokenClose:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self.stream

        def __exit__(self, *args):
            self.stream.close()
            raise OSError("模拟关闭失败")

    def fail_close(path, mode="r", *args, **kwargs):
        stream = real_open(path, mode, *args, **kwargs)
        return BrokenClose(stream) if "x" in mode else stream

    def lose_row(writer, row):
        if row["equipment_id"] != "G0009":
            return original_row(writer, row)

    faults = {
        "close": patch("builtins.open", fail_close),
        "replace": patch("os.replace", side_effect=OSError("模拟替换失败")),
        "validation": patch.object(csv.DictWriter, "writerow", lose_row),
    }
    with faults[failure]:
        assert not change(populated, delete)
    assert snapshot(populated._records_dir) == before
    assert_protected(populated)
    assert change(populated, delete)
    assert_protected(populated)


@pytest.mark.parametrize("delete", [False, True])
def test_replace_failure_during_confirmation_transition(manager, tmp_path, delete):
    confirm_empty_history(tmp_path, new_install=True)
    if delete:
        assert manager.update_record("G0009", 1, 0, DAY)

    def transition():
        if delete:
            return manager.delete_record("G0009", DAY)
        return manager.update_record("G0009", 1, 0, DAY)

    before = snapshot(manager._records_dir)
    with patch("os.replace", side_effect=OSError("模拟提交失败")):
        assert not transition()
    assert snapshot(manager._records_dir) == before
    if delete:
        assert_protected(manager)
    else:
        assert guard(manager).state == HistoryState.EMPTY
    assert transition()
    assert guard(manager).state == (HistoryState.EMPTY if delete else HistoryState.READY)


def test_other_day_keeps_same_orphan(manager, tmp_path):
    confirm_empty_history(tmp_path, new_install=True)
    for day in (DAY, OTHER):
        assert manager.update_record("G0009", 1, 0, day)
    assert manager.delete_record("G0009", DAY)
    assert_protected(manager)
    (manager._records_dir / f"{OTHER}.csv").rename(tmp_path / "offline.csv")
    assert guard(manager).state == HistoryState.UNVERIFIED
    with pytest.raises(ValueError, match="恢复"):
        guard(manager).claim("G0009")


def test_batch_reports_only_committed_changes(populated):
    replace = os.replace

    def fail_second(source, target):
        if "G0003" in source.read_text(encoding="utf-8-sig"):
            raise PermissionError("模拟文件占用")
        replace(source, target)

    with patch("os.replace", fail_second):
        result = populated.update_batch({eid: {"equipment_count": 1}
                                         for eid in ("G0002", "G0003", "G0004")}, DAY)
    assert result == {"total": 3, "success": 2, "failed": 1, "failed_ids": ["G0003"]}
    assert set(populated.get_data_by_date(DAY)) == {"G0001", "G0009", "G0002", "G0004"}
    assert_protected(populated)


def test_cleanup_failure_after_commit_keeps_count_and_blocks_reuse(manager, tmp_path):
    confirm_empty_history(tmp_path, new_install=True)
    unlink = Path.unlink

    def fail_cleanup(path, *args, **kwargs):
        if path.name == ".history-write-pending":
            raise PermissionError("模拟清理失败")
        return unlink(path, *args, **kwargs)

    with patch.object(Path, "unlink", fail_cleanup):
        result = manager.update_batch({"G0009": {"equipment_count": 1}, "G0002": {}}, DAY)
    assert result == {"total": 2, "success": 1, "failed": 1, "failed_ids": ["G0002"]}
    assert set(manager.get_data_by_date(DAY)) == {"G0009"}
    assert guard(manager).state == HistoryState.INTERRUPTED
    with pytest.raises(ValueError, match="恢复"):
        guard(manager).claim("G0009")


@pytest.mark.parametrize("operation", ["first", "last"])
def test_hard_exit_during_marker_transition(manager, tmp_path, operation):
    confirm_empty_history(tmp_path, new_install=True)
    if operation == "last":
        assert manager.update_record("G0009", 1, 0, DAY)
    child = """
import os
import sys
from pathlib import Path
from unittest.mock import Mock, patch
from core.calculation import user_data_manager as users

data = Path(sys.argv[1])
with patch.object(users.PathManager, "get_data_dir", return_value=data), patch.object(users, "get_logger", Mock()):
    manager = users.UserDataManager()
replace = os.replace

def interrupt(source, target):
    if sys.argv[2] == "first":
        replace(source, target)
    os._exit(75)

with patch("os.replace", interrupt):
    if sys.argv[2] == "first":
        manager.update_record("G0009", 1, 0, sys.argv[3])
    else:
        manager.delete_record("G0009", sys.argv[3])
"""
    with tempfile.TemporaryDirectory() as temp:
        env = dict(os.environ, TEMP=temp, TMP=temp, PYTHONPATH=str(Path(__file__).resolve().parents[2]))
        result = subprocess.run([sys.executable, "-B", "-c", child, str(tmp_path), operation, DAY],
                                cwd=tmp_path, env=env, timeout=20)
    assert result.returncode == 75
    assert "G0009" in manager.get_data_by_date(DAY)
    assert guard(manager).state == HistoryState.INTERRUPTED
    (manager._records_dir / f"{DAY}.csv").rename(tmp_path / "offline.csv")
    with pytest.raises(ValueError, match="恢复"):
        guard(manager).claim("G0009")
    assert not manager.update_record("G0001", 1, 0, DAY)
