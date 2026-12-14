"""05-F 迁移验证。所有目标库、备份和历史均位于 tmp_path。"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from zipfile import ZipFile

import pytest
from PIL import Image

from core.data import crawler_sync as sync, seed_migration as migration
from core.data.equipment_identity import EquipmentIdentity, confirm_empty_history


LEGACY = [
    ("S1-007", "试作型三联装406mm主炮Mk6", "5", "x"),
    ("G0754", "试作型三联装152mm主炮Mk17", "4", "test"),
]
COMMON = [
    ("G0151", "F6F地狱猫#T3", "4", "战斗机"),
    ("G0155", "F6F地狱猫(HVAR搭载型)#T0", "4", "战斗机"),
    ("S1-001", "科研样本#T0", "4", "设备"),
]


def _write(data, name, records):
    fields = sync.TABLE_FIELDS[name]
    sync._write_csv(data / name, [dict(zip(fields, row, strict=True)) for row in records], fields)


def _history(data, eid):
    sync._write_csv(data / "user_records/2026-01-02.csv", [
        dict(equipment_id=eid, equipment_count="2", fragment_count="3"),
    ], ["equipment_id", "equipment_count", "fragment_count"])


def _hashes(root):
    return {p.relative_to(root).as_posix(): sync._digest(p) for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def pair(tmp_path, monkeypatch):
    root, seed = tmp_path / "target", tmp_path / "seed"
    for project in (root, seed):
        data = project / "data"
        old = project == root
        _write(data, "equipment_library.csv", COMMON + LEGACY if old else COMMON)
        _write(data, "research_phases.csv", [] if old else [("1", "第一期", "S1-001")])
        _write(data, "special_equipment.csv", [
            ("G0151" if old else "G0155", "F6F地狱猫(HVAR搭载型)", "备注"),
        ])
        images = []
        for eid, *_ in COMMON:
            rel = f"data/images/super_rare/{eid}.jpg"
            images.append((eid, "" if old and eid == "S1-001" else rel))
            if not old or eid == "G0151":
                (project / rel).parent.mkdir(parents=True, exist_ok=True)
                (project / rel).write_bytes(b"old" if old else eid.encode())
        _write(data, "equipment_images.csv", images)
    manifest = sync._write_json(seed / "seed_manifest.json", {"files": _hashes(seed)})
    monkeypatch.setattr(migration, "SEED_MANIFEST_SHA256", sync._digest(manifest))
    return root, seed


@pytest.mark.parametrize("existing", [True, False])
def test_preview_migrate_and_repeat(pair, existing):
    root, seed = pair
    data = root / "data"
    if existing:
        _history(data, "G0151")
    else:
        confirm_empty_history(data, new_install=True)
    original = _hashes(root)
    history = _hashes(data / "user_records")
    assert migration.migrate_legacy_seed(root, seed)["planned_ids"] == ["G0754", "S1-007"]
    assert _hashes(root) == original
    result = migration.migrate_legacy_seed(root, seed, apply=True)
    assert result["removed_ids"] == ["G0754", "S1-007"]
    assert _hashes(Path(result["backup_dir"])) == {
        k.removeprefix("data/"): v for k, v in original.items() if not k.startswith("data/user_records/")
    }
    assert _hashes(data / "user_records") == history
    for rel, digest in _hashes(seed / "data").items():
        assert sync._digest(data / rel) == digest
    migrated = _hashes(root)
    assert migration.migrate_legacy_seed(root, seed, apply=True)["status"] == "no_legacy"
    assert _hashes(root) == migrated
    batch = EquipmentIdentity(data, [row[0] for row in COMMON] + ["G0753", "S1-006"])
    assert batch.allocate() == "G0755"
    assert batch.allocate(1) == "S1-008"
    for eid, *_ in LEGACY:
        with pytest.raises(ValueError, match="已保留"):
            batch.claim(eid)


@pytest.mark.parametrize("case", [
    "G0754", "S1-007", "missing", "empty", "broken", "pending", "other", "type", "rarity", "partial",
    "common", "phase", "special", "image", "manifest", "damaged", "busy",
])
def test_reject_without_changing_source(pair, case):
    root, seed = pair
    data = root / "data"
    folder = data / "user_records"
    match = "迁移冲突"
    if case in ("G0754", "S1-007"):
        _history(data, case)
        match = f"历史引用.*{case}"
    elif case in ("missing", "empty", "broken", "pending"):
        match = "历史状态无法确认"
        if case != "missing":
            folder.mkdir()
        if case == "broken":
            (folder / "history.csv").write_bytes(b"invalid\n")
        if case == "pending":
            (folder / ".history-write-pending").touch()
    else:
        _history(data, "G0151")
        if case == "other":
            _write(data, "equipment_library.csv", COMMON + [LEGACY[0], ("G0754", "另一件装备", "4", "test")])
        elif case == "type":
            _write(data, "equipment_library.csv", COMMON + [(*LEGACY[0][:3], "自定义"), LEGACY[1]])
        elif case == "rarity":
            _write(data, "equipment_library.csv", COMMON + [LEGACY[0], (*LEGACY[1][:2], "5", "test")])
        elif case == "partial":
            _write(data, "equipment_library.csv", COMMON + LEGACY[:1])
        elif case == "common":
            _write(data, "equipment_library.csv", COMMON[1:] + LEGACY)
        elif case == "phase":
            _write(data, "research_phases.csv", [("1", "第一期", "S1-007")])
        elif case == "special":
            _write(data, "special_equipment.csv", [("G0754", "历史装备", "")])
        elif case == "image":
            _write(data, "equipment_images.csv", [("G0754", "data/images/super_rare/G0754.jpg")])
        elif case == "manifest":
            (seed / "seed_manifest.json").write_bytes(b"{}")
            match = "清单"
        elif case == "damaged":
            (seed / "data/images/super_rare/G0155.jpg").write_bytes(b"broken")
            match = "清单"
        elif case == "busy":
            (data / sync.SYNC_LOCK_NAME).touch()
            match = "中断"
    before = _hashes(root)
    for apply in (False, True):
        with pytest.raises((ValueError, RuntimeError), match=match):
            migration.migrate_legacy_seed(root, seed, apply=apply)
        assert _hashes(root) == before


@pytest.mark.parametrize("failure", ["special_equipment.csv", "crawler_sync_manifest.json", "cancel", "late_history"])
def test_rollback_and_retry(pair, monkeypatch, failure):
    root, seed = pair
    data = root / "data"
    _history(data, "G0151")
    before = _hashes(data)
    replace = sync.os.replace

    def interrupt(source, target):
        if target.name == failure and source.parent.name == "candidate":
            raise PermissionError("替换失败")
        replace(source, target)

    def callback(percent, *_):
        if percent == 100 and failure == "cancel":
            return False
        if percent == 100 and failure == "late_history":
            _history(data, "G0754")

    with monkeypatch.context() as patch:
        patch.setattr(sync.os, "replace", interrupt)
        with pytest.raises((PermissionError, RuntimeError, ValueError), match="替换失败|已取消|历史引用"):
            migration.migrate_legacy_seed(root, seed, apply=True, progress_callback=callback)
    if failure == "late_history":
        # 外部新增的引用必须保留，恢复逻辑不得倒写用户记录。
        assert sync._load_csv_rows(data / "user_records/2026-01-02.csv")[0]["equipment_id"] == "G0754"
        before["user_records/2026-01-02.csv"] = sync._digest(data / "user_records/2026-01-02.csv")
    assert _hashes(data) == before
    recovery, = root.rglob("recovery.json")
    assert not (recovery.parent / "crawler_sync_manifest.json").exists()
    assert (recovery.parent / "backups/equipment_library.csv").is_file()
    if failure != "late_history":
        assert migration.migrate_legacy_seed(root, seed, apply=True)["status"] == "migrated"


@pytest.fixture
def offline_files():
    work = Path(__file__).resolve().parents[2] / "workdir"
    seed = work / "v0.5.2_seed_candidate"
    archive = work / "v0.5.2-01E-876b65b63a6c.zip"
    equipment = work / "crawler/runs/20260726_062307"
    research = work / "crawler/research/runs/20260726_062307"
    if not all(p.exists() for p in (seed, archive, equipment, research)):
        pytest.skip("缺少 05-F 离线验收包")
    return seed, archive, equipment, research


@pytest.mark.parametrize("history", [None, "G0151", "S1-007", "G0754"])
def test_offline_release_upgrade_and_replay(tmp_path, offline_files, history):
    """发布验收仅提取 01-E 四表，不读取或复制旧用户档案。"""
    seed, archive, equipment, research = offline_files
    data = tmp_path / "data"
    with ZipFile(archive) as package:
        for name in sync.TABLE_FIELDS:
            package.extract("data/" + name, tmp_path)
    if history is None:
        confirm_empty_history(data, new_install=True)
    else:
        _history(data, history)
    before = _hashes(data / "user_records")
    library = "equipment_library.csv"
    old = sync._load_csv_rows(data / library)
    assert len(old) == 754
    retained = {row["equipment_id"]: row for row in old if tuple(row.values()) not in LEGACY}
    task = sync.CrawlerDataSynchronizer(project_root=tmp_path)
    if history in ("S1-007", "G0754"):
        raw = _hashes(tmp_path)
        with pytest.raises(ValueError, match=f"历史引用.*{history}"):
            migration.migrate_legacy_seed(tmp_path, seed, apply=True)
        assert _hashes(tmp_path) == raw
        return
    with pytest.raises(ValueError, match="LEGACY_UNASSIGNED"):
        task.preflight(equipment, research)
    assert migration.migrate_legacy_seed(tmp_path, seed)["status"] == "preview"
    result = migration.migrate_legacy_seed(tmp_path, seed, apply=True)
    assert result["equipment_count"] == result["image_count"] == len(retained) == 752
    assert result["phase_count"] == 10
    files = json.loads((seed / "seed_manifest.json").read_bytes())["files"]
    assert all(sync._digest(tmp_path / path) == digest for path, digest in files.items())
    assert {r["equipment_id"]: r for r in sync._load_csv_rows(data / library)} == retained
    for row in sync._load_csv_rows(data / "equipment_images.csv"):
        path = Path(row["image_path"])
        assert not path.is_absolute() and path.stem == row["equipment_id"]
        with Image.open(tmp_path / path) as image:
            image.load()
    assert [r["equipment_id"] for r in sync._load_csv_rows(data / "special_equipment.csv")] == [
        "G0182", "G0042", "G0155",
    ]
    phases = sync._load_csv_rows(data / "research_phases.csv")
    assert sum(len(row["equipment_list"].split(",")) for row in phases) == 61
    assert migration.migrate_legacy_seed(tmp_path, seed, apply=True)["status"] == "no_legacy"
    # stage 中图片相对项目根定位，复制到本例自己的工作目录。
    local = tmp_path / "workdir/crawler/runs" / equipment.name
    for folder in ("manifests", "images"):
        shutil.copytree(equipment / folder, local / folder)
    for run in ("first", "second"):
        saved = task.sync(run, local, research)
        assert {r["equipment_id"]: r for r in saved.final_library_rows} == retained
        assert all((tmp_path / r["image_path"]).is_file() for r in saved.final_image_rows)
        assert _hashes(data / "user_records") == before
        if run == "first":
            snapshot = _hashes(data)
        else:
            assert _hashes(data) == snapshot


def test_offline_new_install_zero_inventory_and_formulas(tmp_path, offline_files, monkeypatch):
    from core.calculation import formula_manager, fragment_calculator, user_data_manager
    from core.data import equipment_manager, rarity_manager, research_manager, special_equipment_manager

    seed = offline_files[0]
    data = shutil.copytree(seed / "data", tmp_path / "data")
    assert not (data / "user_records").exists()
    confirm_empty_history(data, new_install=True)
    monkeypatch.setattr(sync.PathManager, "get_data_dir", lambda: data)
    for module, cls in (
        (equipment_manager, equipment_manager.EquipmentManager),
        (rarity_manager, rarity_manager.RarityManager),
        (research_manager, research_manager.ResearchManager),
        (special_equipment_manager, special_equipment_manager.SpecialEquipmentManager),
        (formula_manager, formula_manager.FormulaManager),
        (fragment_calculator, fragment_calculator.FragmentCalculator),
        (user_data_manager, user_data_manager.UserDataManager),
    ):
        monkeypatch.setattr(module, "_instance_cache", None)
        monkeypatch.setattr(cls, "_instance", None)
    calc = fragment_calculator.get_fragment_calculator()
    library = calc.equip_manager.get_all()
    assert len(library) == 752
    assert calc.user_data_manager.get_today_or_latest_data()[1] == {}
    for row in library:
        result = calc.calculate_from_user_data(row["equipment_id"])
        assert result["equipment_count"] == result["fragment_count"] == 0
    assert not list((data / "user_records").glob("*.csv"))
    assert sum(calc.formula_manager.is_research_equipment(row["equipment_id"]) for row in library) == 61
    expected = {"G0151": 33, "G0155": 53, "G0182": 53, "G0042": 53, "S7-001": 103, "S7-002": 53, "S8-001": 53}
    for eid, score in expected.items():
        assert calc.calculate_single(eid, 2, 3)["score"] == score
