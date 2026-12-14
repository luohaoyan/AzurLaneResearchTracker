"""05-C：合成旧库、脱敏引用和离线 stage 的升级预检。"""

import hashlib
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from core.data import crawler_sync as sync
from core.data.equipment_identity import EquipmentIdentity, HistoryState


OLD_S = ("S1-007", "试作型三联装406mm主炮Mk6", "5", "x")
OLD_G = ("G0754", "试作型三联装152mm主炮Mk17", "4", "test")
OTHER_G = ("G0754", "双联装152mm主炮Mk.XXVI#T3", "4", "轻巡炮")
ITEM = ("G0155", "F6F地狱猫(HVAR搭载型)#T0", "4", "战斗机")
RESEARCH = ("S1-001", "科研样本#T0", "5", "样本")


def _snapshot(root: Path) -> dict:
    return {
        path.relative_to(root): hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        for path in root.rglob("*")
    }


def _table(path, fields, rows):
    sync._write_csv(path, [dict(zip(fields, row, strict=True)) for row in rows], fields)


def _setup(root: Path, *extra, history="G0155"):
    data, stage = root / "data", root / "stage"
    _table(data / "equipment_library.csv", sync.CSV_LIBRARY_FIELDNAMES, [ITEM, RESEARCH, *extra])
    _table(data / "equipment_images.csv", sync.CSV_IMAGE_FIELDNAMES, [
        ("G0155", "data/images/super_rare/G0155.jpg"),
        ("S1-001", "data/images/ultra_rare/S1-001.jpg"),
    ])
    _table(data / "special_equipment.csv", sync.CSV_SPECIAL_FIELDNAMES,
           [("G0151", "F6F地狱猫(HVAR搭载型)", "备注")])
    _table(data / "research_phases.csv", sync.CSV_PHASE_FIELDNAMES, [("1", "旧期", "S1-001")])
    if history is not None:
        fields = ["equipment_id", "equipment_count", "fragment_count"]
        _table(data / "user_records/2026-01-01.csv", fields, [(history, "12345", "67890")])
    old_image = data / "images/super_rare/G0155.jpg"
    old_image.parent.mkdir(parents=True)
    old_image.write_bytes(b"old")
    _table(stage / "equipment_library_stage.csv", sync.CSV_LIBRARY_FIELDNAMES, [ITEM, RESEARCH])
    _table(stage / "equipment_images_stage.csv", sync.CSV_IMAGE_FIELDNAMES, [("G0155", "stage/G0155.jpg")])
    (stage / "G0155.jpg").write_bytes(b"new")
    _table(stage / "research_equipment_stage.csv", ["equipment_id", "name", "phase_number"],
           [(RESEARCH[0], RESEARCH[1], "1")])
    _table(stage / "research_phases_stage.csv", sync.CSV_PHASE_FIELDNAMES, [("1", "第一期", "S1-001")])
    return sync.CrawlerDataSynchronizer(
        project_root=root, config_data={"source": {"equipment_run_dir": "stage", "research_run_dir": "stage"}},
    )


def _reject(task, match):
    before = _snapshot(task.project_root)
    with pytest.raises(ValueError, match=match) as preview:
        task.preflight()
    assert _snapshot(task.project_root) == before
    with pytest.raises(ValueError, match=match) as commit:
        task.sync()
    assert str(preview.value) == str(commit.value)
    assert _snapshot(task.project_root) == before
    return str(preview.value)


@pytest.mark.parametrize(("history", "expected"), [
    ("G0155", "G0754=0, S1-007=0"),
    ("S1-007", "G0754=0, S1-007=1"),
    ("G0754", "G0754=1, S1-007=0"),
    (None, "历史引用未知"),
    ("", "记录不完整"),
])
def test_legacy_preflight_is_diagnostic_only(tmp_path, history, expected):
    task = _setup(tmp_path, OLD_S, OLD_G, history=history)
    message = _reject(task, "科研 stage 缺少装备: S1-007.*LEGACY_UNASSIGNED")
    assert expected in message and "备份" in message and "请勿删除" in message
    assert all(",".join(row) in message for row in (OLD_S, OLD_G))
    assert not any(private in message for private in ("2026-01-01", "12345", "67890"))


@pytest.mark.parametrize("extra", [
    (*OLD_S[:3], "定制"),
    ("S1-007", "另一件装备", "5", "x"),
    ("S9-006", "漏抓装备", "4", "test"),
])
def test_custom_or_missing_research_is_not_a_legacy_match(tmp_path, extra):
    message = _reject(_setup(tmp_path, extra, OTHER_G), "未知缺项.*重新获取")
    assert extra[0] in message and "LEGACY_UNASSIGNED" not in message
    assert "G0754" not in message


def test_mixed_missing_research_reports_both_reasons(tmp_path):
    task = _setup(tmp_path, OLD_S, ("S9-006", "缺项", "4", "样本"))
    _reject(task, "S1-007, S9-006.*LEGACY_UNASSIGNED.*未知缺项")


@pytest.mark.parametrize("extra", [OLD_G, OTHER_G])
def test_unmapped_id_and_missing_file_survive_replay(tmp_path, extra):
    task = _setup(tmp_path, extra, history="G0754")
    before = _snapshot(tmp_path)
    result = task.preflight()
    assert _snapshot(tmp_path) == before
    assert (result["equipment_count"], result["image_count"], result["planned_image_count"]) == (3, 2, 1)
    assert (result["phase_count"], result["special_count"]) == (1, 1)
    warnings = " ".join(result["warnings"])
    assert "已有图片缺失: S1-001" in warnings and "已有装备缺少图片映射: G0754" in warnings
    assert ("匹配旧库指纹" in warnings) == (extra == OLD_G)
    saved = task.sync()
    assert saved.warnings == result["warnings"]
    assert dict(zip(sync.CSV_LIBRARY_FIELDNAMES, extra)) in saved.final_library_rows
    assert all(not Path(row["image_path"]).is_absolute() for row in saved.final_image_rows)
    assert sync._load_csv_rows(task.data_root / "special_equipment.csv")[0]["equipment_id"] == "G0155"
    after = _snapshot(task.data_root)
    history = Path("user_records/2026-01-01.csv")
    assert after[history] == before[Path("data") / history]
    task.sync()
    assert _snapshot(task.data_root) == after


def test_preflight_does_not_grant_permission_to_changed_stage(tmp_path):
    task = _setup(tmp_path, OTHER_G)
    task.preflight()
    _table(tmp_path / "stage/equipment_library_stage.csv", sync.CSV_LIBRARY_FIELDNAMES, [ITEM, RESEARCH, OLD_G])
    _reject(task, "身份冲突.*G0754")


def test_cancel_after_replacement_restores_tables_images_and_history(tmp_path):
    task = _setup(tmp_path)
    before = _snapshot(task.data_root)
    task.preflight()
    with pytest.raises(RuntimeError, match="已取消"):
        task.sync(progress_callback=lambda percent, *_: percent != 100)
    assert _snapshot(task.data_root) == before


def test_preflight_respects_unresolved_lock(tmp_path):
    task = _setup(tmp_path)
    (task.data_root / ".crawler-sync.lock").write_bytes(b"locked")
    before = _snapshot(tmp_path)
    with pytest.raises(RuntimeError, match="锁与备份"):
        task.preflight()
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("history", [None, "", "invalid-count"])
def test_unknown_history_rejects_new_identity_but_allows_known_preview(tmp_path, history):
    task = _setup(tmp_path, history=history)
    if history == "invalid-count":
        (task.data_root / "user_records/2026-01-01.csv").write_bytes(
            b"equipment_id,equipment_count,fragment_count\nG0001,?,0\n"
        )
    assert task.preflight()["equipment_count"] == 2
    _table(tmp_path / "stage/equipment_library_stage.csv", sync.CSV_LIBRARY_FIELDNAMES,
           [ITEM, RESEARCH, ("G0009", "new", "4", "sample")])
    _reject(task, "G0009.*历史.*无法确认")


def _source_hashes(data):
    return {name: sync._digest(data / name) for name in sync.TABLE_FIELDS}


def _rehearse_in_copy(task, approved_hashes, *, selected=False, progress=None):
    """仅用于离线副本的人工隔离演练，生产同步器没有绕过旧库拒绝的选项。"""
    data = task.data_root
    if not selected or _source_hashes(data) != approved_hashes:
        raise ValueError("人工复核：未明确选择或来源不符")
    rows = task._load_current_library_rows()
    fields = sync.CSV_LIBRARY_FIELDNAMES
    old = [row for row in rows if tuple(row.get(k) for k in fields) in (OLD_S, OLD_G)]
    if len(old) != 2 or {row["equipment_id"] for row in old} != {OLD_S[0], OLD_G[0]}:
        raise ValueError("人工复核：指纹不符")
    retained = [row for row in rows if row not in old]
    ids = {row["equipment_id"] for row in old}

    def verify():
        batch = EquipmentIdentity(data, (row["equipment_id"] for row in retained))
        if (batch.state not in (HistoryState.EMPTY, HistoryState.READY)
                or batch.referenced_ids & ids or not ids <= batch.reserved_ids):
            raise ValueError("人工复核：历史未知、有引用或旧编号未受保护")

    verify()
    # 先校验剩余科研归属和图片；其他漏抓不能随着两条旧行一起放行。
    with patch.object(task, "_load_current_library_rows", return_value=retained):
        task.preflight()
        backup = task.project_root / "verified-backup"
        shutil.copytree(data, backup)
        if _snapshot(backup) != _snapshot(data) or _source_hashes(backup) != approved_hashes:
            raise ValueError("人工复核：备份校验失败")
        archive = task.project_root / "isolated/legacy.csv"
        sync._write_csv(archive, old, fields)
        if sync._load_csv_rows(archive) != old:
            raise ValueError("人工复核：隔离记录不完整")

        def check(percent, *args):
            answer = progress(percent, *args) if progress else None
            if percent in (5, 86, 100):
                verify()
                if percent != 100 and _source_hashes(data) != approved_hashes:
                    raise ValueError("人工复核：来源已变化")
            return answer

        return task.sync(progress_callback=check)


@pytest.mark.parametrize("reason", [
    "not-selected", "wrong-source", "custom", "mixed", "G0754", "S1-007", "unknown", "broken",
])
def test_copy_rehearsal_requires_verified_source_and_history(tmp_path, reason):
    extra = [OLD_S, OTHER_G if reason == "custom" else OLD_G]
    if reason == "mixed":
        extra.append(("S9-006", "其他漏抓", "4", "样本"))
    history = {"unknown": None, "broken": "", "G0754": "G0754", "S1-007": "S1-007"}.get(reason, "G0155")
    task = _setup(tmp_path, *extra, history=history)
    trusted = _source_hashes(task.data_root)
    if reason == "wrong-source":
        trusted["equipment_library.csv"] = "not-the-approved-source"
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError, match="人工复核|未知缺项"):
        _rehearse_in_copy(task, trusted, selected=reason != "not-selected")
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("interrupt", [False, True])
def test_copy_rehearsal_retains_originals_and_recovers(tmp_path, interrupt):
    task = _setup(tmp_path, OLD_S, OLD_G)
    data = task.data_root
    trusted = _source_hashes(data)
    before = _snapshot(data)
    if interrupt:
        with pytest.raises(RuntimeError, match="已取消"):
            _rehearse_in_copy(task, trusted, selected=True, progress=lambda p, *_: p != 100)
        assert _snapshot(data) == before
    else:
        saved = _rehearse_in_copy(task, trusted, selected=True)
        assert {row["equipment_id"] for row in saved.final_library_rows} == {"G0155", "S1-001"}
        after = _snapshot(data)
        task.sync()
        assert _snapshot(data) == after
        assert _snapshot(data / "user_records") == _snapshot(tmp_path / "verified-backup/user_records")
    assert _snapshot(tmp_path / "verified-backup") == before
    archived = sync._load_csv_rows(tmp_path / "isolated/legacy.csv")
    assert {tuple(row.values()) for row in archived} == {OLD_S, OLD_G}
