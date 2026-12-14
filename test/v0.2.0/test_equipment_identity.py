"""用临时装备库和合成历史验证编号保护，禁止依赖本机存档。"""

from unittest.mock import Mock, patch

import pytest

from core.data import equipment_identity
from core.data.equipment_identity import EquipmentIdentity, HistoryState
from core.data.equipment_manager import EquipmentManager
from core.utils.path_manager import PathManager


HEADER = "equipment_id,equipment_count,fragment_count\n"


def history(data_dir, *ids):
    folder = data_dir / "user_records"
    folder.mkdir(exist_ok=True)
    path = folder / "2026-01-01.csv"
    path.write_text(HEADER + "".join(f"{eid},1,0\n" for eid in ids), encoding="utf-8-sig")
    return path


def item(name, eid="", phase=0):
    return {"name": name, "equipment_id": eid, "rarity_id": 4, "type": "测试", "research_phase": phase}


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setattr(EquipmentManager, "_instance", None)
    monkeypatch.setattr(PathManager, "get_data_dir", lambda: tmp_path)
    monkeypatch.setattr("core.data.equipment_manager.get_logger", Mock())
    instance = EquipmentManager()
    instance._rarity_manager = Mock()
    equipment_identity.confirm_empty_history(tmp_path, new_install=True)
    return instance


@pytest.mark.parametrize("eid", ["S1-007", "G0754", "G0009"])
def test_explicit_orphan(manager, eid):
    record = history(manager.data_dir, eid)
    before = manager.csv_path.read_bytes(), record.read_bytes()
    assert not manager.add_equipment(item("新装备", f" {eid} "))
    assert not manager.get_all()
    assert before == (manager.csv_path.read_bytes(), record.read_bytes())


def test_update_cannot_change_id(manager):
    history(manager.data_dir, "G0009")
    assert manager.add_equipment(item("旧装备", "G0001"))
    assert not manager.update_equipment("G0001", {"equipment_id": "G0009", "name": "新装备"})
    assert manager.get_by_id("G0001")["name"] == "旧装备"


def test_batch_skips_reserved_and_orphans(manager):
    history(manager.data_dir, "G0756", "S2-007")
    rows = [item("起点", "G0752"), item("一期", "S1-006"), item("二期", "S2-006"),
            item("甲"), item("乙"), item("丙"), item("丁", phase=1), item("戊", phase=2)]
    assert manager.import_equipment_batch(rows)["added"] == len(rows)
    assert [row["equipment_id"] for row in manager.get_all()[3:]] == [
        "G0753", "G0755", "G0757", "S1-008", "S2-008",
    ]


def test_one_scan_per_import_then_refresh(manager):
    history(manager.data_dir, "G0009")
    with patch.object(equipment_identity, "_read_history", wraps=equipment_identity._read_history) as scan:
        result = manager.import_equipment_batch([item(str(number)) for number in range(9)])
        assert result["added"] == 9
        scan.assert_called_once()
    assert manager.get_by_name("8")["equipment_id"] == "G0010"
    history(manager.data_dir, "G0009", "G0011")
    assert manager._generate_id(False) == "G0012"


def test_occupied_and_free_reserved_ids(manager):
    batch = EquipmentIdentity(manager.data_dir, ["S1-006", "S2-006", "G0752"])
    assert batch.reserved_ids == {"S1-007", "G0754"}
    for eid in batch.reserved_ids:
        assert not manager.add_equipment(item("新装备", eid))
    assert batch.allocate(1) == "S1-008"
    assert batch.allocate(2) == "S2-007"
    assert batch.claim("G0753") == "G0753"
    with pytest.raises(ValueError, match="本批"):
        batch.claim("G0753")
    assert batch.allocate() == "G0755"
    assert batch.batch_ids == {"S1-008", "S2-007", "G0753", "G0755"}


def test_existing_ocr_identity_is_readable(manager):
    manager.csv_path.write_text("equipment_id,name,rarity_id,type\nG0754,合法图鉴装备,4,轻巡炮\n",
                                encoding="utf-8-sig")
    manager.reload()
    history(manager.data_dir, "G0754", " G0009 ")
    batch = EquipmentIdentity(manager.data_dir, ["G0754"])
    assert batch.state == HistoryState.READY
    assert batch.bound_ids == {"G0754"}
    assert batch.referenced_ids == {"G0754", "G0009"}
    assert batch.orphan_ids == {"G0009"}
    assert batch.reserved_ids == {"S1-007"}
    assert manager._generate_id(False) == "G0755"
    assert not manager.add_equipment(item("重绑", "G0754"))
    assert manager.get_by_id("G0754")["name"] == "合法图鉴装备"


def test_missing_history_requires_explicit_new_install(tmp_path):
    batch = EquipmentIdentity(tmp_path, [])
    assert batch.state == HistoryState.MISSING
    with pytest.raises(ValueError, match="缺失"):
        batch.allocate()
    fresh = EquipmentIdentity(tmp_path, [], confirmed_new_install=True)
    assert fresh.state == HistoryState.NEW
    assert fresh.allocate() == "G0001"
    assert fresh.allocate(1) == "S1-001"
    existing = EquipmentIdentity(tmp_path, ["G0001"], confirmed_new_install=True)
    assert existing.state == HistoryState.MISSING
    assert not (tmp_path / "user_records").exists()


def test_empty_directory_and_header_only(manager):
    assert EquipmentIdentity(manager.data_dir, []).state == HistoryState.EMPTY
    history(manager.data_dir)
    assert EquipmentIdentity(manager.data_dir, []).state == HistoryState.EMPTY
    assert manager._generate_id(False) == "G0001"
    assert manager._generate_id(True, 3) == "S3-001"


@pytest.mark.parametrize("content", [
    b"", b"\xff", b"equipment_id\nG0009\n", b"equipment_id,equipment_id,fragment_count\n",
    (HEADER + "G0009,1\n").encode(), (HEADER + "G0009,1,0,extra\n").encode(),
    (HEADER + '"G0009,1,0\n').encode(), (HEADER + ",1,0\n").encode(),
    (HEADER + "G0009,broken,0\n").encode(),
])
def test_bad_history_blocks_all_new_bindings(manager, content):
    assert manager.add_equipment(item("已有", "G0001"))
    before = manager.csv_path.read_bytes()
    history(manager.data_dir, "G0009")
    (manager.data_dir / "user_records" / "other.CSV").write_bytes(content)
    batch = EquipmentIdentity(manager.data_dir, [], confirmed_new_install=True)
    assert batch.state == HistoryState.UNKNOWN
    with pytest.raises(ValueError, match="无法确认"):
        batch.claim("G0002")
    assert not manager.add_equipment(item("显式", "G0002"))
    assert not manager.add_equipment(item("自动"))
    assert manager.get_by_id("G0001")["name"] == "已有"
    assert manager.csv_path.read_bytes() == before


def test_unreadable_history_does_not_leak_details(manager):
    record = history(manager.data_dir, "G0009")
    with patch.object(type(record), "open", side_effect=PermissionError(str(record))):
        assert not manager.add_equipment(item("新装备"))
    message = str(manager.logger.error.call_args)
    assert "无法确认" in message
    assert record.name not in message


@pytest.mark.parametrize("phase", [0, -1])
def test_invalid_research_phase(manager, phase):
    with pytest.raises(ValueError, match="phase"):
        manager._generate_id(True, phase)


def test_sequence_exhaustion(manager):
    history(manager.data_dir, "S3-999")
    batch = EquipmentIdentity(manager.data_dir, ["S3-998"])
    with pytest.raises(ValueError, match="用尽"):
        batch.allocate(3)
    assert batch.allocate(4) == "S4-001"
