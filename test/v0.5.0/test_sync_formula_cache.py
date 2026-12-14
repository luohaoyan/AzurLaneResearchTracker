"""爬虫提交后，已经持有的计算器必须使用本目录的新分类。"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest

from core.calculation import formula_manager as formulas, fragment_calculator as fragments
from core.data import crawler_sync as sync, crawler_update as update
from core.data import equipment_manager, rarity_manager, research_manager, special_equipment_manager
from core.data.equipment_identity import confirm_empty_history
from ui.automation_bridge import AutomationBridge


ITEMS = [
    ("G0151", "F6F地狱猫#T3", "4"),
    ("G0155", "F6F地狱猫(HVAR搭载型)#T0", "4"),
    ("S7-001", "第七期彩装", "5"),
    ("S7-002", "第七期金装", "4"),
    ("S8-001", "第八期金装", "4"),
]
OLD = [53, 33, None, 33, 33]
NEW = [33, 53, 103, 53, 53]


def _project(root: Path):
    data, stage = root / "data", root / "stage"
    library = [dict(equipment_id=eid, name=name, rarity_id=rarity, type="测试") for eid, name, rarity in ITEMS]
    sync._write_csv(data / "equipment_library.csv", library, sync.CSV_LIBRARY_FIELDNAMES)
    sync._write_csv(data / "equipment_images.csv", [], sync.CSV_IMAGE_FIELDNAMES)
    sync._write_csv(data / "research_phases.csv", [], sync.CSV_PHASE_FIELDNAMES)
    sync._write_csv(data / "special_equipment.csv", [
        dict(equipment_id="G0151", equipment_name="F6F地狱猫(HVAR搭载型)", notes="保留"),
    ], sync.CSV_SPECIAL_FIELDNAMES)
    sync._write_csv(stage / "equipment_library_stage.csv", library, sync.CSV_LIBRARY_FIELDNAMES)
    images = []
    for eid, _, _ in ITEMS:
        path = stage / f"{eid}.jpg"
        path.write_bytes(eid.encode())
        images.append(dict(equipment_id=eid, image_path=str(path)))
    sync._write_csv(stage / "equipment_images_stage.csv", images, sync.CSV_IMAGE_FIELDNAMES)
    sync._write_csv(stage / "research_equipment_stage.csv", [
        dict(equipment_id=eid, name=name, phase_number=eid[1]) for eid, name, _ in ITEMS[2:]
    ], ["equipment_id", "name", "phase_number"])
    sync._write_csv(stage / "research_phases_stage.csv", [
        dict(phase_number="7", name="第七期", equipment_list="S7-001,S7-002"),
        dict(phase_number="8", name="第八期", equipment_list="S8-001"),
    ], sync.CSV_PHASE_FIELDNAMES)
    return sync.CrawlerDataSynchronizer(
        project_root=root, config_data={"source": {"equipment_run_dir": "stage", "research_run_dir": "stage"}},
    )


@pytest.fixture
def task(tmp_path, monkeypatch):
    for module, cls in (
        (equipment_manager, equipment_manager.EquipmentManager),
        (research_manager, research_manager.ResearchManager),
        (special_equipment_manager, special_equipment_manager.SpecialEquipmentManager),
        (rarity_manager, rarity_manager.RarityManager),
        (formulas, formulas.FormulaManager),
        (fragments, fragments.FragmentCalculator),
    ):
        monkeypatch.setattr(module, "_instance_cache", None)
        monkeypatch.setattr(cls, "_instance", None)
    target = _project(tmp_path)
    monkeypatch.setattr(sync.PathManager, "get_data_dir", lambda: target.data_root)
    return target


def _scores(calc):
    return [calc.calculate_single(eid, 2, 3)["score"] for eid, _, _ in ITEMS]


def _offline_update(task, monkeypatch):
    stage = task.project_root / "stage"
    for factory in ("get_equipment_crawler", "get_research_crawler"):
        crawler = Mock()
        crawler.crawl_all.return_value = Mock(
            workspace_dir=stage, warnings=[], selected_count=5, total_equipment_count=3,
            parsed_phase_count=2, common_equipment_count=0,
        )
        monkeypatch.setattr(update, factory, Mock(return_value=crawler))
    monkeypatch.setattr(update, "get_crawler_data_synchronizer", lambda: task)


@pytest.mark.parametrize("entry", ["sync", "update", "bridge"])
def test_held_calculator_sees_committed_classification(task, monkeypatch, entry):
    calc = fragments.get_fragment_calculator()
    fm = calc.formula_manager
    assert _scores(calc) == OLD
    task.preflight()
    assert _scores(calc) == OLD
    _offline_update(task, monkeypatch)
    if entry == "sync":
        task.sync()
    elif entry == "update":
        assert update.run_update()["phase_count"] == 2
    else:
        assert AutomationBridge().run_crawler_update().success
    assert sync._load_csv_rows(task.data_root / "special_equipment.csv")[0]["equipment_id"] == "G0155"
    assert _scores(calc) == NEW
    assert not fm.is_special_equipment("G0151") and fm.is_special_equipment("G0155")
    assert all(fm.is_research_equipment(eid) for eid, _, _ in ITEMS[2:])
    counts = {eid: dict(equipment_count=2, fragment_count=3) for eid, _, _ in ITEMS}
    assert calc.calculate_all_phases(counts)["overall_total_score"] == 209
    task.sync()
    assert calc.formula_manager is fm and _scores(calc) == NEW


@pytest.mark.parametrize("failure", ["invalid", "replace", "cancel"])
def test_failed_sync_never_publishes_classification(task, monkeypatch, failure):
    calc = fragments.get_fragment_calculator()
    assert _scores(calc) == OLD
    before = sync._snapshot(task.data_root, "images")
    if failure == "invalid":
        sync._write_csv(task.project_root / "stage/research_phases_stage.csv", [], sync.CSV_PHASE_FIELDNAMES)
        with pytest.raises(ValueError, match="缺少关联"):
            task.sync()
    elif failure == "replace":
        replace = sync.os.replace

        def fail(source, dest):
            if dest == task.data_root / "special_equipment.csv":
                raise PermissionError("替换失败")
            replace(source, dest)

        monkeypatch.setattr(sync.os, "replace", fail)
        with pytest.raises(PermissionError, match="替换失败"):
            task.sync()
    else:
        def cancel(percent, *_):
            if percent == 100:
                assert _scores(calc) == OLD
                return False

        with pytest.raises(RuntimeError, match="已取消"):
            task.sync(progress_callback=cancel)
    assert sync._snapshot(task.data_root, "images") == before
    assert _scores(calc) == OLD


def test_cold_update_keeps_singletons_lazy(task, monkeypatch):
    _offline_update(task, monkeypatch)
    update.run_update()
    assert formulas.FormulaManager._instance is None
    assert fragments.FragmentCalculator._instance is None
    assert special_equipment_manager.SpecialEquipmentManager._instance is None
    assert research_manager.ResearchManager._instance is None
    assert _scores(fragments.get_fragment_calculator()) == NEW


def test_other_root_and_direct_formula_instance(task):
    fm = formulas.FormulaManager()
    assert not fm.is_research_equipment("S8-001")
    _project(task.project_root / "other").sync()
    assert not fm.is_research_equipment("S8-001")
    task.sync()
    assert fm.is_research_equipment("S8-001")
    assert special_equipment_manager.SpecialEquipmentManager._instance is None
    assert fm.is_special_equipment("G0155")


def test_other_root_does_not_reload_held_managers(task, monkeypatch):
    calc = fragments.get_fragment_calculator()
    assert _scores(calc) == OLD
    reloads = Mock()
    for manager in (calc.equip_manager, calc.formula_manager.research_manager, calc.formula_manager.special_manager):
        monkeypatch.setattr(manager, "reload", reloads)
    _offline_update(_project(task.project_root / "other"), monkeypatch)
    update.run_update()
    reloads.assert_not_called()
    assert _scores(calc) == OLD


@pytest.mark.parametrize("warm", [False, True])
def test_first_special_lookup_before_cancellation(task, warm):
    calc = fragments.get_fragment_calculator()
    if warm:
        assert not calc.formula_manager.is_research_equipment("S7-001")
    observed = []

    def cancel(percent, *_):
        if percent == 100:
            observed.extend(_scores(calc))
            return False

    with pytest.raises(RuntimeError, match="已取消"):
        task.sync(progress_callback=cancel)
    assert observed == OLD
    assert _scores(calc) == OLD
    task.sync()
    assert _scores(calc) == NEW


def test_first_phase_summary_during_cancel_does_not_keep_candidate_rows(task):
    calc = fragments.get_fragment_calculator()
    counts = {eid: dict(equipment_count=2, fragment_count=3) for eid, _, _ in ITEMS}
    observed = []

    def cancel(percent, *_):
        if percent == 100:
            observed.append(calc.calculate_all_phases(counts)["total_phases"])
            return False

    with pytest.raises(RuntimeError, match="已取消"):
        task.sync(progress_callback=cancel)
    assert observed == [0]
    assert calc.calculate_all_phases(counts)["total_phases"] == 0
    task.sync()
    assert calc.calculate_all_phases(counts)["overall_total_score"] == 209


def test_first_equipment_read_during_cancel_does_not_cache_new_id(task):
    confirm_empty_history(task.data_root, new_install=True)
    library = task.data_root / "equipment_library.csv"
    sync._write_csv(library, sync._load_csv_rows(library)[:-1], sync.CSV_LIBRARY_FIELDNAMES)
    calc = fragments.get_fragment_calculator()
    observed = []

    def cancel(percent, *_):
        if percent == 100:
            observed.append(calc.calculate_single("S8-001", 2, 3)["category"])
            return False

    with pytest.raises(RuntimeError, match="已取消"):
        task.sync(progress_callback=cancel)
    assert observed == ["不存在"]
    assert calc.calculate_single("S8-001", 2, 3)["category"] == "不存在"
    task.sync()
    assert calc.calculate_single("S8-001", 2, 3)["score"] == 53


def test_update_forwards_cancellation_before_commit(task, monkeypatch):
    _offline_update(task, monkeypatch)
    calc = fragments.get_fragment_calculator()
    assert _scores(calc) == OLD
    before = sync._snapshot(task.data_root, "images")
    with pytest.raises(RuntimeError, match="已取消"):
        update.run_update(progress_callback=lambda percent, *_: percent != 95)
    assert sync._snapshot(task.data_root, "images") == before
    assert _scores(calc) == OLD


def test_reader_during_background_sync(task):
    calc = fragments.get_fragment_calculator()
    assert _scores(calc) == OLD
    ready, resume = Event(), Event()

    def pause(percent, *_):
        if percent == 100:
            ready.set()
            assert resume.wait(5)

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(task.sync, progress_callback=pause)
        try:
            assert ready.wait(5)
            assert _scores(calc) == OLD
        finally:
            resume.set()
        future.result(timeout=5)
    assert _scores(calc) == NEW


def test_reader_waits_for_reload_to_finish(task, monkeypatch):
    calc = fragments.get_fragment_calculator()
    assert _scores(calc) == OLD
    reloading, reading, resume = Event(), Event(), Event()
    reload_equipment = calc.equip_manager.reload

    def pause():
        reloading.set()
        assert resume.wait(5)
        reload_equipment()

    def read():
        reading.set()
        return _scores(calc)

    monkeypatch.setattr(calc.equip_manager, "reload", pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(task.sync)
        try:
            assert reloading.wait(5)
            reader = pool.submit(read)
            assert reading.wait(5)
            assert not reader.done()
        finally:
            resume.set()
        writer.result(timeout=5)
        assert reader.result(timeout=5) == NEW
