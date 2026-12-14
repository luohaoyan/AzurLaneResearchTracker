"""离线故障注入：四张表与图片必须一起提交或恢复。"""
from __future__ import annotations

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from core.data import crawler_sync as sync


def _hashes(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def task(tmp_path: Path) -> sync.CrawlerDataSynchronizer:
    """两件旧装备和一件新科研，四表以及所有对应图均有变化。"""
    data = tmp_path / "data"
    stage = tmp_path / "stage"
    library = [{"equipment_id": f"G000{i}", "name": name, "rarity_id": "4", "type": "设备"}
               for i, name in enumerate("ABC", 1)]
    for folder, suffix, rows in [(data, "", library[:2]), (stage, "_stage", library)]:
        sync._write_csv(folder / f"equipment_library{suffix}.csv", rows, sync.CSV_LIBRARY_FIELDNAMES)
        images = []
        for row in rows:
            eid = row["equipment_id"]
            path = folder / "images/super_rare" / f"{eid}.jpg"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f"{folder.name}:{eid}".encode())
            images.append({"equipment_id": eid, "image_path": path.relative_to(tmp_path).as_posix()})
        sync._write_csv(folder / f"equipment_images{suffix}.csv", images, sync.CSV_IMAGE_FIELDNAMES)
    sync._write_csv(data / "research_phases.csv", [], sync.CSV_PHASE_FIELDNAMES)
    sync._write_csv(data / "special_equipment.csv", [
        {"equipment_id": "G0001", "equipment_name": "C", "notes": "不应丢失"},
    ], sync.CSV_SPECIAL_FIELDNAMES)
    sync._write_csv(stage / "research_equipment_stage.csv", [
        {"equipment_id": "S9-003", "name": "C", "phase_number": "9"},
    ], ["equipment_id", "name", "phase_number"])
    sync._write_csv(stage / "research_phases_stage.csv", [
        {"phase_number": "9", "name": "第九期", "equipment_list": "S9-003"},
    ], sync.CSV_PHASE_FIELDNAMES)
    (data / "images/extra.txt").write_bytes(b"unrelated")
    (data / "user_records").mkdir()
    (data / "user_records/history.csv").write_bytes(b"equipment_id,equipment_count,fragment_count\nG0088,1,0\n")
    return sync.CrawlerDataSynchronizer(
        config_data={"source": {"equipment_run_dir": "stage", "research_run_dir": "stage"}},
        project_root=tmp_path, data_root=data, workdir_root=tmp_path / "work",
    )


def _workspace(task: sync.CrawlerDataSynchronizer) -> Path:
    return task.workdir_root / "crawler/sync/latest/batch"


def _assert_restored(task: sync.CrawlerDataSynchronizer, before: dict[str, str]) -> None:
    assert _hashes(task.data_root) == before
    workspace = _workspace(task)
    assert not (workspace / "crawler_sync_manifest.json").exists()
    assert _hashes(workspace / "backups") == {
        k: v for k, v in before.items() if not k.startswith("user_records/")
    }


@pytest.mark.parametrize("name", [*sync.TABLE_FIELDS, "G0002.jpg", "crawler_sync_manifest.json"])
def test_replace_failure(
    task: sync.CrawlerDataSynchronizer, monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:
    before = _hashes(task.data_root)
    replace = os.replace

    def fail(source: Path, target: Path) -> None:
        if target.name == name:
            raise PermissionError(f"拒绝替换 {name}")
        replace(source, target)

    monkeypatch.setattr(sync.os, "replace", fail)
    with pytest.raises(PermissionError, match=name):
        task.sync("batch")
    _assert_restored(task, before)


@pytest.mark.parametrize("step", ["image-copy", "bad-image", "manifest", "bad-table"])
def test_copy_and_validation_failures(
    task: sync.CrawlerDataSynchronizer, monkeypatch: pytest.MonkeyPatch, step: str,
) -> None:
    before = _hashes(task.data_root)
    write = sync._write_json
    csv = sync._write_csv

    def broken_image(source: Path, dest: Path) -> Path:
        if step == "image-copy":
            raise OSError("copy interrupted")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"truncated")
        return dest

    def broken_manifest(path: Path, payload: dict) -> Path:
        if path.name == "crawler_sync_manifest.json":
            assert (task.data_root / "images/super_rare/S9-003.jpg").exists()
            assert sync._load_csv_rows(task.data_root / "special_equipment.csv")[0]["equipment_id"] == "S9-003"
            raise OSError("manifest interrupted")
        return write(path, payload)

    if step == "manifest":
        monkeypatch.setattr(sync, "_write_json", broken_manifest)
    elif step == "bad-table":
        monkeypatch.setattr(sync, "_write_csv", lambda path, rows, fields: csv(path, [], fields))
    else:
        monkeypatch.setattr(sync, "_copy_image", broken_image)
    with pytest.raises((OSError, ValueError), match="interrupted|候选"):
        task.sync("batch")
    _assert_restored(task, before)


@pytest.mark.parametrize("cancel_at", [80, 92, 100])
def test_cancellation(task: sync.CrawlerDataSynchronizer, cancel_at: int) -> None:
    before = _hashes(task.data_root)

    def cancel(percent: int, message: str, detail: str) -> bool:
        if percent == cancel_at and percent != 80:
            raise InterruptedError("请求取消")
        return percent != cancel_at

    with pytest.raises((RuntimeError, InterruptedError), match="取消"):
        task.sync("batch", progress_callback=cancel)
    _assert_restored(task, before)


def test_same_root_excludes_concurrent_sync(task: sync.CrawlerDataSynchronizer) -> None:
    entered, resume = Event(), Event()

    def wait(percent: int, message: str, detail: str) -> None:
        if percent == 92:
            entered.set()
            assert resume.wait(10)

    other = sync.CrawlerDataSynchronizer(
        config_data={"source": {"equipment_run_dir": "stage", "research_run_dir": "stage"}},
        project_root=task.project_root, data_root=task.data_root, workdir_root=task.project_root / "other",
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(task.sync, "batch", progress_callback=wait)
        try:
            assert entered.wait(10)
            with pytest.raises(RuntimeError, match="正在进行"):
                other.sync("batch")
            assert not other.workdir_root.exists()
        finally:
            resume.set()
        assert future.result().workspace_dir == _workspace(task)
    assert not (task.data_root / ".crawler-sync.lock").exists()


def test_repeated_name_and_missing_old_images(task: sync.CrawlerDataSynchronizer) -> None:
    for folder in ["data", "stage"]:
        (task.project_root / folder / "images/super_rare/G0002.jpg").unlink()
    (task.project_root / "stage/images/super_rare/G0001.jpg").unlink()
    first = task.sync("batch")
    hashes = _hashes(task.data_root)
    backup = _hashes(first.workspace_dir)
    assert any("已有图片缺失: G0002" in w for w in first.warnings)
    assert (task.data_root / "images/super_rare/G0001.jpg").read_bytes() == b"data:G0001"
    assert (task.data_root / "images/extra.txt").read_bytes() == b"unrelated"
    assert not (task.data_root / "images/super_rare/G0002.jpg").exists()
    assert sync._load_csv_rows(task.data_root / "special_equipment.csv")[0]["equipment_id"] == "S9-003"
    second = task.sync("batch")
    assert first.workspace_dir != second.workspace_dir
    assert _hashes(first.workspace_dir) == backup
    assert _hashes(task.data_root) == hashes
    assert (second.workspace_dir / "crawler_sync_manifest.json").is_file()


def test_new_item_needs_image(task: sync.CrawlerDataSynchronizer) -> None:
    (task.project_root / "stage/images/super_rare/G0003.jpg").unlink()
    before = _hashes(task.data_root)
    with pytest.raises(ValueError, match="新装备缺少图片.*S9-003"):
        task.sync("batch")
    _assert_restored(task, before)


def test_absent_files_not_restored_as_empty(task: sync.CrawlerDataSynchronizer) -> None:
    for name in sync.TABLE_FIELDS:
        (task.data_root / name).unlink()
    before = _hashes(task.data_root)
    with pytest.raises(RuntimeError, match="取消"):
        task.sync("batch", progress_callback=lambda p, *_: p != 100)
    _assert_restored(task, before)
    journal = json.loads((_workspace(task) / "recovery.json").read_text(encoding="utf-8"))
    assert set(sync.TABLE_FIELDS) <= set(journal["absent"])
    assert "images/super_rare/S9-003.jpg" in journal["absent"]


def test_restore_conflict_preserves_evidence(task: sync.CrawlerDataSynchronizer) -> None:
    original = (task.data_root / "equipment_library.csv").read_bytes()

    def interrupt(percent: int, message: str, detail: str) -> None:
        if percent == 92:
            (task.data_root / "equipment_library.csv").write_bytes(b"external edit")
            raise InterruptedError("写入冲突")

    with pytest.raises(sync.SyncRecoveryError, match="恢复失败.*equipment_library.csv"):
        task.sync("batch", progress_callback=interrupt)
    assert (task.data_root / "equipment_library.csv").read_bytes() == b"external edit"
    assert (_workspace(task) / "backups/equipment_library.csv").read_bytes() == original
    assert (_workspace(task) / "recovery.json").exists()
    assert not (_workspace(task) / "crawler_sync_manifest.json").exists()
    with pytest.raises(RuntimeError, match="上次中断"):
        task.sync("again")


def test_corrupt_backup_is_not_installed(task: sync.CrawlerDataSynchronizer) -> None:
    def cancel(percent: int, message: str, detail: str) -> bool:
        if percent == 100:
            (_workspace(task) / "backups/special_equipment.csv").write_bytes(b"corrupt")
            return False
        return True

    with pytest.raises(sync.SyncRecoveryError, match="备份校验失败"):
        task.sync("batch", progress_callback=cancel)
    assert (task.data_root / ".crawler-sync.lock").is_file()
    assert (task.data_root / "special_equipment.csv").read_bytes() != b"corrupt"


def test_interruption_after_manifest_is_already_committed(
    task: sync.CrawlerDataSynchronizer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    replace = os.replace

    def interrupt(source: Path, target: Path) -> None:
        replace(source, target)
        if target.name == "crawler_sync_manifest.json":
            raise InterruptedError("发布后中断")

    monkeypatch.setattr(sync.os, "replace", interrupt)
    result = task.sync("batch")
    journal = json.loads((result.workspace_dir / "recovery.json").read_text(encoding="utf-8"))
    assert any("已确认提交成功" in w for w in result.warnings)
    assert sync._snapshot(task.data_root, "images") == journal["after"]
    assert not (task.data_root / ".crawler-sync.lock").exists()
