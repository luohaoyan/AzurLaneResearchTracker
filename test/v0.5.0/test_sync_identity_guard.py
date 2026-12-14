"""装备同步身份保护与特殊装备映射的离线回归测试。"""
from __future__ import annotations

import csv
import hashlib
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from core.data import crawler_sync as sync
from core.data import equipment_crawler as atlas
from core.data import equipment_identity, equipment_manager


# ============================================================
# 临时项目和 stage
# ============================================================

Pair = tuple[str, str]
AB = [("G0001", "A"), ("G0002", "B")]
HVAR = "F6F地狱猫(HVAR搭载型)"


def _csv(path: Path, header: list[str], rows: list[tuple[str, ...]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        writer.writerows(rows)


def _project(
    root: Path,
    current: list[Pair],
    stage: list[Pair],
    research: tuple[Pair, ...] = (),
    special: tuple[Pair, ...] = (),
) -> sync.CrawlerDataSynchronizer:
    """所有读写目标都在 tmp_path 内，图片内容用于识别误覆盖。"""
    data = root / "data"
    source = root / "stage"
    for folder, suffix, items in [(data, "", current), (source, "_stage", stage)]:
        _csv(folder / f"equipment_library{suffix}.csv", sync.CSV_LIBRARY_FIELDNAMES,
             [(eid, name, "4", "测试") for eid, name in items])
        images = []
        for eid, name in items:
            image = folder / "images" / "super_rare" / f"{eid}.jpg"
            image.parent.mkdir(parents=True, exist_ok=True)
            image.write_bytes(f"{folder.name}/{name}".encode())
            images.append((eid, image.relative_to(root).as_posix()))
        _csv(folder / f"equipment_images{suffix}.csv", sync.CSV_IMAGE_FIELDNAMES, images)

    _csv(data / "research_phases.csv", sync.CSV_PHASE_FIELDNAMES, [])
    _csv(data / "special_equipment.csv", sync.CSV_SPECIAL_FIELDNAMES,
         [(eid, name, "保留备注") for eid, name in special])
    _history(data, *(eid for eid, _ in current[:1]))
    if not current:
        equipment_identity.confirm_empty_history(data, new_install=False)
    _csv(source / "research_equipment_stage.csv", ["equipment_id", "name", "phase_number"],
         [(eid, name, eid[1:].split("-")[0]) for eid, name in research])
    phases: dict[str, list[str]] = {}
    for eid, _ in research:
        phases.setdefault(eid[1:].split("-")[0], []).append(eid)
    _csv(source / "research_phases_stage.csv", sync.CSV_PHASE_FIELDNAMES,
         [(phase, f"第{phase}期", ",".join(ids)) for phase, ids in phases.items()])
    return sync.CrawlerDataSynchronizer(
        config_data={"source": {"equipment_run_dir": "stage", "research_run_dir": "stage"}},
        project_root=root, data_root=data, workdir_root=root / "work",
    )


def _history(data: Path, *ids: str) -> None:
    _csv(data / "user_records/history.csv", ["equipment_id", "equipment_count", "fragment_count"],
         [(eid, "42", "0") for eid in ids])


def _snapshot(root: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


# ============================================================
# 编号与正式库保护
# ============================================================

def test_allocate_whole_batch_with_one_history_scan(tmp_path, monkeypatch):
    manager = Mock(data_dir=tmp_path)
    manager.get_all.return_value = [{"equipment_id": "G0752", "name": "old"}]
    monkeypatch.setattr(atlas, "get_equipment_manager", lambda: manager)
    _history(tmp_path, "G0756")
    cards = [atlas.EquipmentCard("", name, "金色", 4, "super_rare", "测试", "", "", i)
             for i, name in enumerate(["a", "old", "b", "c"])]
    with patch.object(equipment_identity, "_read_history", wraps=equipment_identity._read_history) as scan:
        assert [row.crawl_id for row in atlas.assign_crawl_ids(cards)] == ["G0753", "G0752", "G0755", "G0757"]
        scan.assert_called_once()


@pytest.mark.parametrize("eid", ["G0754", "S1-007", "G0009", "S0-003", "S2-007"])
def test_orphan_stage_rejected_with_valid_images(tmp_path, eid):
    item = (eid, "BRAND-NEW")
    task = _project(tmp_path, AB, AB + [("G0008", "safe"), item], (item,) if eid.startswith("S") else ())
    _history(task.data_root, eid)
    before = _snapshot(tmp_path)
    for run in (task.preflight, task.sync):
        with pytest.raises(ValueError, match=f"{eid}.*历史引用"):
            run()
        assert _snapshot(tmp_path) == before and not task.workdir_root.exists()


@pytest.mark.parametrize("eid", ["G0754", "S1-007"])
def test_unbound_reserved_without_reference(tmp_path, eid):
    item = (eid, "new")
    task = _project(tmp_path, AB, [item], (item,) if eid.startswith("S") else ())
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError, match=f"{eid}.*保留"):
        task.sync()
    assert _snapshot(tmp_path) == before


def test_only_persistent_id_is_claimed_for_research_and_replay(tmp_path):
    task = _project(tmp_path, AB, [("G0009", "new")], (("S3-002", "new"),))
    _history(task.data_root, "G0009")
    task.preflight()
    saved = task.sync()
    assert {row["equipment_id"] for row in saved.final_library_rows} == {"G0001", "G0002", "S3-002"}
    before = _snapshot(task.data_root)
    task.sync()
    assert _snapshot(task.data_root) == before


@pytest.mark.parametrize("eid", ["S1-007", "S0-009", "S3-002"])
def test_research_override_cannot_claim_orphan(tmp_path, eid):
    task = _project(tmp_path, AB, [("G0003", "new")], ((eid, "new"),))
    _history(task.data_root, eid)
    before = _snapshot(tmp_path)
    for run in (task.preflight, task.sync):
        with pytest.raises(ValueError, match=f"{eid}.*历史引用"):
            run()
        assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("when", ["after-preview", 86, 92, 100])
def test_history_appearing_during_sync_is_never_rolled_back(tmp_path, when):
    task = _project(tmp_path, AB, AB + [("G0009", "new")])
    task.preflight()
    data = task.data_root
    expected = _snapshot(data)
    history = data / "user_records/history.csv"

    def change(percent, *_):
        if percent == when:
            _history(data, "G0009")
            expected[history] = history.read_bytes()

    change("after-preview")
    with pytest.raises(ValueError, match="G0009.*历史引用"):
        task.sync("history-race", progress_callback=change)
    assert _snapshot(data) == expected
    workspace = task.workdir_root / "crawler/sync/latest/history-race"
    assert not (workspace / "crawler_sync_manifest.json").exists()
    if when in (92, 100):
        assert (workspace / "recovery.json").is_file()
        assert (workspace / "backups/equipment_library.csv").read_bytes() == expected[data / "equipment_library.csv"]


def test_changed_known_history_does_not_reject_stable_identity(tmp_path):
    known = [("G0754", "双联装152mm主炮Mk.XXVI#T3")]
    task = _project(tmp_path, known, known + [("G0009", "new")])
    _history(task.data_root, "G0754")
    task.sync()
    assert {row["equipment_id"] for row in task._load_current_library_rows()} == {"G0754", "G0009"}


def test_reorder_reuses_ids_and_only_allocates_for_new_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = Mock()
    manager.get_all.return_value = [{"equipment_id": eid, "name": name} for eid, name in AB]
    manager.data_dir = tmp_path / "data"
    (manager.data_dir / "user_records").mkdir(parents=True)
    equipment_identity.confirm_empty_history(manager.data_dir, new_install=False)
    monkeypatch.setattr(atlas, "get_equipment_manager", lambda: manager)
    cards = [atlas.EquipmentCard("", name, "金色", 4, "super_rare", "测试", "", "", i)
             for i, name in enumerate("BCA")]
    assigned = [(card.crawl_id, card.name) for card in atlas.assign_crawl_ids(cards)]
    assert assigned == [("G0002", "B"), ("G0003", "C"), ("G0001", "A")]
    result = _project(tmp_path, AB, assigned).sync()
    assert [(r["equipment_id"], r["name"]) for r in result.final_library_rows] == AB + [("G0003", "C")]
    for row in result.final_image_rows:
        assert not Path(row["image_path"]).is_absolute()
        assert (tmp_path / row["image_path"]).read_bytes() == f"stage/{dict(assigned)[row['equipment_id']]}".encode()


@pytest.mark.parametrize(("current", "stage", "research", "difference"), [
    (AB, [("G0001", "B"), ("G0002", "A")], (), "G0001: A -> B"),
    (AB, [("G0003", "A")], (), "A: G0001 -> G0003"),
    (AB, [("G0001", "A"), ("G0001", "C")], (), "重复 ID G0001"),
    (AB, [("G0003", "C"), ("G0004", " C ")], (), "重复装备 C"),
    (AB + [AB[0]], AB, (), "正式库"),
    (AB, [("G0003", "")], (), "身份无效"),
    (AB, AB, (("S1-001", "A"),), "A: G0001 -> S1-001"),
    (AB, [AB[1]], (("S0-001", "A"),), "A: G0001 -> S0-001"),
    (AB, [("G0001", "C")], (("S0-001", "C"),), "G0001: A -> C"),
    (AB, AB, (("S0-001", "C"), ("S1-001", "C")), "重复装备 C"),
    (AB, AB, (("S1-001", "C"), ("S1-001", "D")), "重复 ID S1-001"),
    ([("S0-001", "C"), ("S1-001", "D")], AB, (("S0-001", "D"), ("S1-001", "C")), "S0-001: C -> D"),
    ([("S2-001", "C")], AB, (("S2-002", "C"),), "C: S2-001 -> S2-002"),
    ([], [("S1-001", "A")], (("S1-001", "B"),), "S1-001"),
    ([("G0001", "A#T1")], [("G0001", "A#T2")], (), "A#T1 -> A#T2"),
    ([("G0001", "A(改)#T1")], [("G0001", "A#T1")], (), "A(改)#T1 -> A#T1"),
])
def test_conflict_stops_before_any_output(
    tmp_path: Path, current: list[Pair], stage: list[Pair], research: tuple[Pair, ...], difference: str,
) -> None:
    task = _project(tmp_path, current, stage, research)
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError) as error:
        task.sync()
    assert difference in str(error.value)
    assert _snapshot(tmp_path) == before
    assert not task.workdir_root.exists()


def test_new_research_and_retained_rows_are_special_candidates(tmp_path: Path) -> None:
    """新装备第一次入库可以分配科研号，缺抓的旧装备仍参与映射。"""
    task = _project(tmp_path, AB, [("G0003", "新装备(改)#T0")],
                    (("S9-003", "新装备（改）T0 }"),),
                    (("G0090", "新装备(改)"), ("G0091", "B")))
    result = task.sync()
    assert {row["equipment_id"] for row in result.final_library_rows} == {"G0001", "G0002", "S9-003"}
    rows = sync._load_csv_rows(task.data_root / "special_equipment.csv")
    assert [row["equipment_id"] for row in rows] == ["S9-003", "G0002"]
    assert all(row["notes"] == "保留备注" for row in rows)
    assert (task.data_root / "images/super_rare/S9-003.jpg").is_file()
    assert (task.data_root / "images/super_rare/G0002.jpg").read_bytes() == b"data/B"


@pytest.mark.parametrize("links", ["S1-001", "S0-001,S0-001", ""])
def test_phase_conflicts_stop_before_copy(tmp_path: Path, links: str) -> None:
    task = _project(tmp_path, AB, [("G0003", "C")], (("S0-001", "C"),))
    _csv(tmp_path / "stage/research_phases_stage.csv", sync.CSV_PHASE_FIELDNAMES, [("0", "通用", links)])
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError, match="科研期数.*S"):
        task.sync()
    assert _snapshot(tmp_path) == before


def test_retained_tier_prevents_ambiguous_special_update(tmp_path: Path) -> None:
    task = _project(tmp_path, [("G0001", "A#T1")], [("G0002", "A#T2")], special=(("G0001", "A"),))
    result = task.sync()
    assert any("候选同分 G0001, G0002" in warning for warning in result.warnings)
    assert sync._load_csv_rows(task.data_root / "special_equipment.csv")[0]["equipment_id"] == "G0001"


@pytest.mark.parametrize(("current", "stage", "research", "error"), [
    (AB, AB + [("G0003", "C")], (("S9-003", "D"),), "不在最终库.*S9-003"),
    (AB, [], (), "装备 stage 为空"),
    (AB + [("S9-003", "C")], AB, (), "科研 stage 缺少装备.*S9-003"),
    ([("G0003", "D"), ("S9-003", "C")], [("G0003", "C")], (("S9-003", "C"),), "G0003: D -> C"),
    ([("S9-003", "C")], [("G0003", "C")], (("S9-003", "D"),), "S9-003: C -> D"),
    ([("S9-003", "C")], [("G0003", "C")], (("S8-003", "C"),), "S9-003 -> S8-003"),
])
def test_invalid_replay_keeps_originals(
    tmp_path: Path, current: list[Pair], stage: list[Pair], research: tuple[Pair, ...], error: str,
) -> None:
    task = _project(tmp_path, current, stage, research, (("G0099", "B"),))
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError, match=error):
        task.sync()
    assert _snapshot(tmp_path) == before


def test_retained_research_row_proves_phase_link(tmp_path: Path) -> None:
    task = _project(tmp_path, AB + [("S9-003", "D")], AB, (("S9-003", "D"),))
    result = task.sync()
    assert any(r["equipment_id"] == "S9-003" and r["name"] == "D" for r in result.final_library_rows)
    assert (task.data_root / "images/super_rare/S9-003.jpg").read_bytes() == b"data/D"


def test_same_batch_replay_and_fresh_assignment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    task = _project(tmp_path, AB, AB + [("G0003", "C")], (("S9-003", "C"),), (("G0099", "C"),))
    monkeypatch.setattr(equipment_manager.EquipmentManager, "_instance", None)
    monkeypatch.setattr(equipment_manager, "_instance_cache", None)
    monkeypatch.setattr(sync.PathManager, "get_data_dir", lambda: task.data_root)
    manager = equipment_manager.get_equipment_manager()
    assert manager.get_by_name("C") is None

    def hashes() -> dict[str, str]:
        return {p.relative_to(task.data_root).as_posix(): hashlib.sha256(data).hexdigest()
                for p, data in _snapshot(task.data_root).items()}

    task.sync("first")
    before = hashes()
    task.sync("replay")
    assert hashes() == before
    assert manager.get_by_name("C")["equipment_id"] == "S9-003"
    cards = [atlas.EquipmentCard("", name, "金色", 4, "super_rare", "测试", "", "", i)
             for i, name in enumerate("CAB")]
    assigned = atlas.assign_crawl_ids(cards)
    assert [c.crawl_id for c in assigned] == ["S9-003", "G0001", "G0002"]
    fresh = tmp_path / "fresh"
    sync._write_csv(fresh / "equipment_library_stage.csv", [c.to_library_row() for c in assigned],
                    sync.CSV_LIBRARY_FIELDNAMES)
    _csv(fresh / "equipment_images_stage.csv", sync.CSV_IMAGE_FIELDNAMES,
         [(c.crawl_id, f"stage/images/super_rare/G000{i}.jpg") for c, i in zip(assigned, [3, 1, 2])])
    task.sync("fresh", equipment_run_dir=fresh)
    assert hashes() == before


# ============================================================
# 特殊装备名称与候选顺序
# ============================================================

@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(("name", "candidates", "expected"), [
    (HVAR, [("G0151", "F6F地狱猫#T3"), ("G0155", f"{HVAR}#T0")], "G0155"),
    ("BR.810 剑鱼(810中队)", [("G0441", "剑鱼#T3"), ("G0182", "BR.810#T0")], "G0182"),
    ("双联装130mm主炮B-2LMT3", [("G0563", "B-13 双联装130mm主炮B-2LM#T1"),
                          ("G0042", "B-13 双联装130mm主炮B-2LM#T3")], "G0042"),
    ("B-13", [("G0001", "B-13改"), ("G0002", "B-13")], "G0002"),
    ("同名#T3", [("G0001", "同名#T1"), ("G0002", "同名#T3")], "G0002"),
    ("同名", [("G0001", "同名#T1"), ("G0002", "同名#T3")], None),
    ("同名#T3", [("G0001", "同名#T1")], None),
    (HVAR, [("G0151", "F6F地狱猫#T3")], None),
    ("剑鱼", [("G0001", "剑鱼改#T1")], None),
    ("缺失", AB, None),
])
def test_special_mapping_is_order_independent(
    tmp_path: Path, reverse: bool, name: str, candidates: list[Pair], expected: str | None,
) -> None:
    stage = candidates[::-1] if reverse else candidates
    task = _project(tmp_path, [], stage, special=(("G0099", name),))
    special = task.data_root / "special_equipment.csv"
    before = special.read_bytes()
    result = task.sync()
    assert sync._load_csv_rows(special) == [
        {"equipment_id": expected or "G0099", "equipment_name": name, "notes": "保留备注"}
    ]
    if expected is None:
        assert special.read_bytes() == before
        assert any("保留原 ID" in warning and name in warning for warning in result.warnings)


def test_duplicate_special_target_stops_before_copy(tmp_path: Path) -> None:
    task = _project(tmp_path, [], [("G0155", f"{HVAR}#T0")],
                    special=(("G0001", HVAR), ("G0002", f"{HVAR}#T0")))
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError, match="特殊装备 ID 冲突.*G0155"):
        task.sync()
    assert _snapshot(tmp_path) == before
