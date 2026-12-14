"""用独立解释器和可控提交点验证同一档案的跨进程互斥。"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import Mock, patch

import pytest

from core.calculation import user_data_manager as users
from core.data import equipment_identity as identity
from core.data.equipment_identity import EquipmentIdentity, HistoryState, confirm_empty_history


DAY = "2026-01-02"
OTHER = "2026-01-01"
ROOT = Path(__file__).resolve().parents[2]


def manager_at(data):
    with patch.object(users.UserDataManager, "_instance", None), \
            patch.object(users.PathManager, "get_data_dir", return_value=data), \
            patch.object(users, "get_logger", Mock()):
        return users.UserDataManager()


def wait_for(signal):
    deadline = time.monotonic() + 10
    while not signal.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError(signal.name)
        time.sleep(0.01)


def worker(root, operation, pause):
    data = root / "data"
    manager = manager_at(data)
    module, entry = users, "commit_history_write"
    if pause == "preflight":
        entry = "prepare_history_write"
    elif pause == "confirm":
        module, entry = identity, "_read_history"
    original = getattr(module, entry)

    def controlled_call(*args, **kwargs):
        if pause != "none":
            (root / "ready").touch()
            wait_for(root / "release")
            if pause == "crash":
                os._exit(75)
        return original(*args, **kwargs)

    with patch.object(module, entry, controlled_call):
        if operation == "confirm":
            return confirm_empty_history(data, new_install=True).name
        if operation == "first_write":
            saved = manager.update_record("G0009", 9, 10, DAY)
            return [saved, "请稍后重试" in str(manager.logger.error.call_args)]
        if operation == "delete":
            return manager.delete_record("G0001", DAY)
        if operation == "add":
            return manager.update_record("G0002", 2, 2, DAY)
        if operation == "modify":
            return manager.update_record("G0001", 7, 8, DAY)
        if operation == "orphan":
            return manager.update_record("G0009", 9, 10, DAY)
        if operation == "other_day":
            return manager.update_record("G0009", 9, 10, OTHER)
        if operation == "batch":
            return manager.update_batch({"G0009": {"equipment_count": 9}, "G0003": {}}, DAY)
        if operation == "other_archive":
            return manager_at(root / "other").update_record("G0009", 9, 10, DAY)
        raise ValueError(operation)


def command(root, operation, pause="none"):
    return [sys.executable, "-B", str(Path(__file__).resolve()), str(root), operation, pause]


def child_env(temp):
    return dict(os.environ, TEMP=temp, TMP=temp, PYTHONPATH=str(ROOT), PYTHONUTF8="1")


def run_child(root, operation):
    with tempfile.TemporaryDirectory() as temp:
        result = subprocess.run(command(root, operation), env=child_env(temp), cwd=root,
                                capture_output=True, text=True, timeout=8, check=True)
        return json.loads(result.stdout)


@pytest.fixture
def archive(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    confirm_empty_history(data, new_install=True)
    manager = manager_at(data)
    assert manager.update_record("G0001", 1, 1, DAY)
    return manager


def race(root, first, second, pause="commit"):
    with tempfile.TemporaryDirectory() as temp:
        with subprocess.Popen(command(root, first, pause), cwd=root, env=child_env(temp),
                              stdout=subprocess.PIPE, text=True) as process:
            try:
                wait_for(root / "ready")
                second_result = run_child(root, second)
            finally:
                (root / "release").touch()
                try:
                    output, _ = process.communicate(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                    raise
            if pause == "crash":
                assert process.returncode == 75
                return None, second_result
            assert process.returncode == 0
            return json.loads(output), second_result


@pytest.mark.parametrize("first", ["add", "delete"])
def test_same_day_commits(tmp_path, archive, first):
    first_ok, second_ok = race(tmp_path, first, "orphan")
    assert (first_ok, second_ok) == (True, False)
    assert run_child(tmp_path, "orphan")
    records = archive.get_data_by_date(DAY)
    expected = {"G0009"} if first == "delete" else {"G0001", "G0002", "G0009"}
    guard = EquipmentIdentity(tmp_path / "data", ["G0001"])
    assert set(records) == expected, (first_ok, second_ok, records, guard.state, guard.orphan_ids)
    assert guard.state == HistoryState.READY
    with pytest.raises(ValueError, match="历史引用"):
        guard.claim("G0009")


def test_lock_precedes_preflight_and_retry_preserves_edit(tmp_path, archive):
    assert race(tmp_path, "modify", "orphan", pause="preflight") == (True, False)
    assert run_child(tmp_path, "orphan")
    assert archive.get_data_by_date(DAY) == {
        "G0001": {"equipment_count": 7, "fragment_count": 8},
        "G0009": {"equipment_count": 9, "fragment_count": 10},
    }


def test_cross_day_last_delete(tmp_path, archive):
    assert race(tmp_path, "delete", "other_day") == (True, False)
    data = tmp_path / "data"
    assert EquipmentIdentity(data, []).state == HistoryState.EMPTY
    assert run_child(tmp_path, "other_day")
    assert archive.get_data_by_date(DAY) == {}
    assert set(archive.get_data_by_date(OTHER)) == {"G0009"}
    with pytest.raises(ValueError, match="历史引用"):
        EquipmentIdentity(data, []).claim("G0009")
    (data / "user_records" / f"{OTHER}.csv").rename(tmp_path / "offline.csv")
    assert EquipmentIdentity(data, []).state == HistoryState.UNVERIFIED


def test_busy_batch_can_retry(tmp_path, archive):
    success, result = race(tmp_path, "modify", "batch")
    assert success
    assert result == {"total": 2, "success": 0, "failed": 2, "failed_ids": ["G0009", "G0003"]}
    assert run_child(tmp_path, "batch") == {"total": 2, "success": 2, "failed": 0, "failed_ids": []}
    assert set(archive.get_data_by_date(DAY)) == {"G0001", "G0003", "G0009"}


def test_crashed_writer_releases_lock(tmp_path, archive):
    assert race(tmp_path, "delete", "orphan", pause="crash") == (None, False)
    assert run_child(tmp_path, "orphan")
    assert set(archive.get_data_by_date(DAY)) == {"G0001", "G0009"}
    with pytest.raises(ValueError, match="历史引用"):
        EquipmentIdentity(tmp_path / "data", ["G0001"]).claim("G0009")


def test_confirmation_excludes_first_write(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    assert race(tmp_path, "confirm", "first_write", pause="confirm") == ("NEW", [False, True])
    assert EquipmentIdentity(data, []).state == HistoryState.EMPTY
    assert run_child(tmp_path, "orphan")
    assert EquipmentIdentity(data, []).orphan_ids == {"G0009"}


def test_other_archive_is_independent(tmp_path, archive):
    other = tmp_path / "other"
    other.mkdir()
    confirm_empty_history(other, new_install=True)
    assert race(tmp_path, "add", "other_archive") == (True, True)
    assert set(archive.get_data_by_date(DAY)) == {"G0001", "G0002"}
    assert set(manager_at(other).get_data_by_date(DAY)) == {"G0009"}


if __name__ == "__main__":
    print(json.dumps(worker(Path(sys.argv[1]), sys.argv[2], sys.argv[3])))
