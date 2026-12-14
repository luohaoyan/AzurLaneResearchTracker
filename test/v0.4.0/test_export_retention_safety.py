#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
╔══════════════════════════════════════════════════════════════════╗
║    🧪 导出保留清理安全性测试 (test_export_retention_safety.py)    ║
║                                                                  ║
║   【测试目标】                                                    ║
║   ① 清理只删除“严格符合程序命名规则”的导出产物                   ║
║   ② 前缀相近的用户文件/目录、软链接、含额外文件目录一律保留      ║
║   ③ 0 / 负数保留数有明确且安全的约定                             ║
║   ④ 导出失败不触发清理、不掩盖原异常；用户自选目录不清理         ║
║   ⑤ CLI 指定日期 / 今日数据 / 长评价在 CSV、Excel 中不被截断     ║
║                                                                  ║
║   【数据安全】                                                    ║
║   所有读写、删除都发生在 pytest 提供的临时目录，不触碰真实数据。 ║
╚══════════════════════════════════════════════════════════════════╝
"""
from __future__ import annotations

import csv
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core.cli.app as cli_app
from core.data.export_manager import ExportManager


# ============================================================
# 第一部分：测试替身（只用合成数据，不读取真实表）
# ============================================================

class _NullLogger:
    """吞掉日志的假 logger，避免测试写入真实 Logs/ 目录。"""

    def info(self, *args: Any, **kwargs: Any) -> None:
        pass

    def warning(self, *args: Any, **kwargs: Any) -> None:
        pass

    def error(self, *args: Any, **kwargs: Any) -> None:
        pass

    def debug(self, *args: Any, **kwargs: Any) -> None:
        pass


# 刻意构造一个很长的评价，验证 CSV/Excel 不截断。
LONG_MESSAGE = "答应我别再偷了好吗" * 20

# 程序真实生成的表头签名（与 ExportManager 内部一致）。
HEADER_EQUIPMENT = "equipment_id,name,rarity_id,rarity_name,rarity_color,type,image_path"
HEADER_RESEARCH = "phase_number,name,equipment_list,equipment_count,equipment_details"
HEADER_RECORDS = (
    "date,equipment_id,equipment_name,rarity_name,category,"
    "equipment_count,fragment_count,equivalent,score"
)
HEADER_LUCK = (
    "scope,phase_number,phase_name,rainbow_count,gold_count,"
    "rainbow_total,gold_total,luck_value,luck_level,warnings"
)


def _write_generated(path: Path, header: str) -> None:
    """写入带真实表头的程序风格文件，使其可被清理逻辑识别。"""
    path.write_text(header + "\n", encoding="utf-8-sig")


class _FakeEquipment:
    def get_equipment_with_image(self) -> List[Dict[str, Any]]:
        return [{
            "equipment_id": "S1-001",
            "name": "测试主炮",
            "rarity_id": 5,
            "type": "战列炮",
            "image_path": "templates/S1-001.png",
        }]


class _FakeResearch:
    def get_all(self) -> List[Dict[str, Any]]:
        return [{"phase_number": 1, "name": "第一期", "equipment_list": "S1-001"}]

    def get_phase_equipment(self, phase_number: int) -> List[Dict[str, Any]]:
        return [{"equipment_id": "S1-001", "name": "测试主炮"}]

    def get_phase_equipment_count(self, phase_number: int) -> int:
        return 1


class _FakeUserData:
    def get_data_by_date(self, target_date: str) -> Dict[str, Dict[str, int]]:
        return {"S1-001": {"equipment_count": 2, "fragment_count": 30}}

    def get_today_data(self) -> Dict[str, Dict[str, int]]:
        return self.get_data_by_date("2026-12-11")

    def list_available_dates(self) -> List[str]:
        return ["2026-12-11"]


class _FakeFragment:
    def calculate_single(self, equipment_id: str, equipment_count: int, fragment_count: int) -> Dict[str, Any]:
        return {
            "equipment_name": "测试主炮",
            "rarity_name": "海上传奇",
            "category": "科研彩色",
            "equivalent": 50,
            "score": equipment_count * 50 + fragment_count,
        }

    def get_summary(self, data: Dict[str, Dict[str, int]]) -> Dict[str, Any]:
        return {"overview": {"total_score": 0, "total_equipments": 0}, "by_category": {}}


class _FakeLuck:
    def calculate_today_all_luck(self) -> Dict[str, Any]:
        return {
            "phases": [{
                "phase_number": 1,
                "phase_name": "第一期",
                "rainbow_equipments": [{"equipment_id": "S1-001"}],
                "gold_equipments": [{"equipment_id": "S1-002"}, {"equipment_id": "S1-003"}],
                "rainbow_total": 50,
                "gold_total": 50,
                "luck_value": 100.0,
                "luck_level": LONG_MESSAGE,
                "warnings": [],
            }],
            "overall_rainbow_total": 50,
            "overall_gold_total": 50,
            "overall_luck_value": 100.0,
            "overall_luck_level": LONG_MESSAGE,
            "total_phases": 1,
        }


def _make_isolated_manager(tmp_path: Path) -> ExportManager:
    """构造一个 export_dir 指向临时目录的隔离管理器。"""
    manager = object.__new__(ExportManager)
    manager.export_dir = tmp_path / "exports"
    manager.export_dir.mkdir(parents=True, exist_ok=True)
    manager.logger = _NullLogger()
    manager._equipment_manager = _FakeEquipment()
    manager._research_manager = _FakeResearch()
    manager._user_data_manager = _FakeUserData()
    manager._fragment_calculator = _FakeFragment()
    manager._luck_calculator = _FakeLuck()
    return manager


def _build_full_report_dir(manager: ExportManager, root: Path, stamp: str) -> Path:
    """构造一个内容完整、带校验清单的合成完整报告目录。"""
    report_dir = root / f"full_report_{stamp}"
    report_dir.mkdir()
    date_part = stamp[:8]
    _write_generated(report_dir / "equipment_library.csv", HEADER_EQUIPMENT)
    _write_generated(report_dir / "research_phases.csv", HEADER_RESEARCH)
    _write_generated(report_dir / f"today_{date_part}.csv", HEADER_RECORDS)
    _write_generated(report_dir / f"all_records_{date_part}.csv", HEADER_RECORDS)
    _write_generated(report_dir / f"luck_summary_{date_part}.csv", HEADER_LUCK)
    (report_dir / f"full_report_{stamp}.xlsx").write_bytes(b"xlsx")
    manager._write_report_manifest(report_dir)
    return report_dir


def _read_csv(path: Path) -> tuple[List[str], List[Dict[str, str]]]:
    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), list(reader)


# ============================================================
# 第二部分：清理安全 —— 不误删用户文件
# ============================================================

def test_private_files_with_similar_prefix_are_preserved(tmp_path: Path) -> None:
    """前缀相近但不符合程序命名规则的用户文件必须保留。"""
    manager = _make_isolated_manager(tmp_path)
    exports = manager.export_dir

    private_files = [
        "today_000_notes.txt",       # 后缀不是 .csv，且日期非法
        "today_笔记.txt",             # 无日期、非 .csv
        "equipment_library_备份.csv",  # 日期段不是 8 位数字
        "luck_summary_private.csv",
        "all_records_manual.csv",
    ]
    for name in private_files:
        (exports / name).write_text("user data", encoding="utf-8")

    # 两组真正的程序产物，各保留 1 个时应删掉更旧的一个
    manager.export_user_records("2026-12-10")
    manager.export_user_records("2026-12-11")

    removed = manager.cleanup_exports(max_single_csv=1, max_full_reports=1)

    for name in private_files:
        assert (exports / name).exists(), f"用户文件被误删: {name}"
    assert not (exports / "today_20261210.csv").exists()
    assert (exports / "today_20261211.csv").exists()
    assert removed == 1


def test_private_report_dir_is_preserved(tmp_path: Path) -> None:
    """full_report_个人资料 这类目录名不符合规则，必须保留。"""
    manager = _make_isolated_manager(tmp_path)
    exports = manager.export_dir

    private_dir = exports / "full_report_000_notes"
    private_dir.mkdir()
    (private_dir / "file.txt").write_text("user data", encoding="utf-8")

    # 两个合法生成目录，保留 1 个应删更旧的
    good_old = _build_full_report_dir(manager, exports, "20261210_101010")
    good_new = _build_full_report_dir(manager, exports, "20261211_102000")

    removed = manager.cleanup_exports(max_single_csv=1, max_full_reports=1)

    assert private_dir.exists()
    assert (private_dir / "file.txt").exists()
    assert not good_old.exists()
    assert good_new.exists()
    assert removed == 1


def test_report_dir_with_extra_file_is_preserved(tmp_path: Path) -> None:
    """合法命名但含额外用户文件的目录，保守地整目录保留。"""
    manager = _make_isolated_manager(tmp_path)
    exports = manager.export_dir

    mixed = _build_full_report_dir(manager, exports, "20261211_080000")
    (mixed / "user_notes.txt").write_text("keep me", encoding="utf-8")

    pure_old = _build_full_report_dir(manager, exports, "20261210_080000")
    pure_new = _build_full_report_dir(manager, exports, "20261212_080000")

    removed = manager.cleanup_exports(max_single_csv=1, max_full_reports=1)

    assert mixed.exists(), "含额外文件的目录不应被删除"
    assert (mixed / "user_notes.txt").exists()
    assert not pure_old.exists()
    assert pure_new.exists()
    assert removed == 1


def test_only_workbook_report_dirs_are_preserved(tmp_path: Path) -> None:
    """R3-08 复现：六份仅含私人 Excel 的同名目录必须全部保留。"""
    manager = _make_isolated_manager(tmp_path)
    exports = manager.export_dir
    for day in range(1, 7):
        stamp = f"202601{day:02d}_100000"
        directory = exports / f"full_report_{stamp}"
        directory.mkdir()
        (directory / f"full_report_{stamp}.xlsx").write_bytes(
            f"private workbook {day}".encode("utf-8")
        )

    removed = manager.cleanup_exports()  # 默认 max_full_reports=5

    assert removed == 0, "无清单的私人报告目录不应被清理"
    remaining = sorted(d.name for d in exports.iterdir() if d.is_dir())
    assert len(remaining) == 6


def test_empty_report_dir_is_preserved(tmp_path: Path) -> None:
    """空目录没有清单，必须保留。"""
    manager = _make_isolated_manager(tmp_path)
    empty_dir = manager.export_dir / "full_report_20260101_100000"
    empty_dir.mkdir()

    removed = manager.cleanup_exports(max_full_reports=0)

    assert empty_dir.exists()
    assert removed == 0


def test_incomplete_report_dir_is_preserved(tmp_path: Path) -> None:
    """残缺报告（清单缺少 today/all_records/luck/workbook 角色）必须保留。"""
    manager = _make_isolated_manager(tmp_path)
    report_dir = manager.export_dir / "full_report_20260101_100000"
    report_dir.mkdir()
    _write_generated(report_dir / "equipment_library.csv", HEADER_EQUIPMENT)
    _write_generated(report_dir / "research_phases.csv", HEADER_RESEARCH)
    manager._write_report_manifest(report_dir)  # 仅两份文件的清单

    removed = manager.cleanup_exports(max_full_reports=0)

    assert report_dir.exists()
    assert removed == 0


def test_abnormal_date_report_dir_is_preserved(tmp_path: Path) -> None:
    """日期非法的 full_report 目录即使名称形似也必须保留。"""
    manager = _make_isolated_manager(tmp_path)
    report_dir = manager.export_dir / "full_report_20261399_999999"
    report_dir.mkdir()

    removed = manager.cleanup_exports(max_full_reports=0)

    assert report_dir.exists()
    assert removed == 0


def test_modified_workbook_report_dir_is_preserved(tmp_path: Path) -> None:
    """真实生成后被用户改动过的工作簿，摘要不符，整目录保留。"""
    manager = _make_isolated_manager(tmp_path)
    report_dir = _build_full_report_dir(manager, manager.export_dir, "20260101_100000")
    workbook = next(report_dir.glob("full_report_*.xlsx"))
    workbook.write_bytes(workbook.read_bytes() + b"user-edit")

    removed = manager.cleanup_exports(max_full_reports=0)

    assert report_dir.exists(), "被改动过的报告目录不应清理"
    assert removed == 0


def test_real_full_report_rotation_keeps_five(tmp_path: Path) -> None:
    """真实导出方法生成 6 份完整报告，默认保留 5 份。"""
    manager = _make_isolated_manager(tmp_path)
    for day in range(1, 7):
        stamp = f"202601{day:02d}_100000"
        manager._timestamp = lambda s=stamp: s
        manager.export_full_report()

    assert len([d for d in manager.export_dir.iterdir() if d.is_dir()]) == 6
    removed = manager.cleanup_exports(max_full_reports=5)

    remaining = sorted(d.name for d in manager.export_dir.iterdir() if d.is_dir())
    assert removed == 1
    assert len(remaining) == 5
    assert "full_report_20260101_100000" not in remaining


def test_real_single_csv_rotation_keeps_ten(tmp_path: Path) -> None:
    """真实导出方法生成 12 份单 CSV，默认每类保留 10 份。"""
    manager = _make_isolated_manager(tmp_path)
    for i in range(12):
        stamp = f"20260701_{i:06d}"
        manager._timestamp = lambda s=stamp: s
        manager.export_equipment_library()

    removed = manager.cleanup_exports(max_single_csv=10)

    files = sorted(p.name for p in manager.export_dir.glob("equipment_library_*.csv"))
    assert removed == 2
    assert len(files) == 10
    assert files[0] == "equipment_library_20260701_000002.csv"
    assert files[-1] == "equipment_library_20260701_000011.csv"


def test_full_report_same_second_does_not_overwrite_private_dir(tmp_path: Path) -> None:
    """同秒默认完整导出遇到已有私人目录时，必须独占新目录且不改动私人工作簿。"""
    manager = _make_isolated_manager(tmp_path)
    stamp = "20260101_100000"
    manager._timestamp = lambda: stamp

    private_dir = manager.export_dir / f"full_report_{stamp}"
    private_dir.mkdir()
    private_workbook = private_dir / f"full_report_{stamp}.xlsx"
    private_workbook.write_bytes(b"private-workbook")
    original = private_workbook.read_bytes()

    result = manager.export_full_report()
    new_dir = Path(result["output_dir"])

    assert private_workbook.read_bytes() == original
    assert new_dir != private_dir
    assert new_dir.name == f"full_report_{stamp}_1"
    assert (new_dir / manager.MANIFEST_NAME).is_file()


def test_one_base_timestamp_for_report_dir_and_workbook(tmp_path: Path) -> None:
    """一次完整导出只取一个基准时间，目录与工作簿时间戳保持一致。"""
    manager = _make_isolated_manager(tmp_path)
    calls: List[int] = []

    def _fake_timestamp() -> str:
        calls.append(1)
        return "20260101_100000"

    manager._timestamp = _fake_timestamp

    result = manager.export_full_report()
    output_dir = Path(result["output_dir"])

    assert len(calls) == 1, "一次导出只应读取一次基准时间"
    assert output_dir.name == "full_report_20260101_100000"
    assert (output_dir / "full_report_20260101_100000.xlsx").is_file()


def test_corrupt_report_manifest_preserves_dir(tmp_path: Path) -> None:
    """报告清单损坏时无法确认归属，整目录保留。"""
    manager = _make_isolated_manager(tmp_path)
    result = manager.export_full_report()
    report_dir = Path(result["output_dir"])
    (report_dir / manager.MANIFEST_NAME).write_text("{broken", encoding="utf-8")

    removed = manager.cleanup_exports(max_full_reports=0)

    assert report_dir.exists()
    assert removed == 0


def test_corrupt_csv_manifest_preserves_files(tmp_path: Path) -> None:
    """CSV 归属清单损坏时无法确认归属，所有单 CSV 保留。"""
    manager = _make_isolated_manager(tmp_path)
    path = Path(manager.export_user_records("2026-06-01"))
    (manager.export_dir / manager.CSV_MANIFEST_NAME).write_text("{broken", encoding="utf-8")

    removed = manager.cleanup_exports(max_single_csv=0)

    assert path.exists()
    assert removed == 0


def test_partial_report_failure_leaves_uncleanable_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """半途失败不写清单，留下的残缺目录不会被自动清理。"""
    manager = _make_isolated_manager(tmp_path)
    manager._timestamp = lambda: "20260101_100000"

    def _boom(*args: Any, **kwargs: Any) -> str:
        raise RuntimeError("write-failed")

    monkeypatch.setattr(manager, "_write_excel", _boom)
    with pytest.raises(RuntimeError, match="write-failed"):
        manager.export_full_report()

    dirs = [d for d in manager.export_dir.iterdir() if d.is_dir()]
    assert len(dirs) == 1
    partial = dirs[0]
    assert not (partial / manager.MANIFEST_NAME).exists()

    removed = manager.cleanup_exports(max_full_reports=0)
    assert partial.exists()
    assert removed == 0


def test_user_selected_report_dir_keeps_existing_semantics(tmp_path: Path) -> None:
    """用户自选目录保留既有语义：可复用，不写清单、不动原有文件。"""
    manager = _make_isolated_manager(tmp_path)
    custom_dir = tmp_path / "custom_report"
    custom_dir.mkdir()
    keep = custom_dir / "keep.txt"
    keep.write_text("keep me", encoding="utf-8")

    result = manager.export_full_report(str(custom_dir))

    assert Path(result["output_dir"]) == custom_dir
    assert keep.exists()
    assert not (custom_dir / manager.MANIFEST_NAME).exists()


def test_same_second_report_rotation_with_suffix_keeps_five(tmp_path: Path) -> None:
    """连续同秒导出生成带序号目录，清理仍按基准时间+序号保留最近 5 份。"""
    manager = _make_isolated_manager(tmp_path)
    manager._timestamp = lambda: "20260101_100000"
    for _ in range(7):
        manager.export_full_report()

    removed = manager.cleanup_exports(max_full_reports=5)
    remaining = sorted(d.name for d in manager.export_dir.iterdir() if d.is_dir())

    assert removed == 2
    assert len(remaining) == 5
    assert "full_report_20260101_100000" not in remaining
    assert "full_report_20260101_100000_1" not in remaining
    assert "full_report_20260101_100000_2" in remaining


def test_symlink_is_skipped(tmp_path: Path) -> None:
    """软链接一律跳过，不跟随删除其指向内容。"""
    manager = _make_isolated_manager(tmp_path)
    exports = manager.export_dir

    real_target = tmp_path / "outside.csv"
    real_target.write_text("outside", encoding="utf-8")
    link = exports / "today_20261210.csv"
    try:
        link.symlink_to(real_target)
    except (OSError, NotImplementedError):
        pytest.skip("当前环境不支持创建符号链接")

    for name in ("today_20261209.csv", "today_20261211.csv"):
        _write_generated(exports / name, HEADER_RECORDS)
        manager._record_csv_export(name, exports / name)

    removed = manager.cleanup_exports(max_single_csv=1, max_full_reports=1)

    assert link.exists(), "软链接不应被清理"
    assert real_target.exists(), "软链接指向的真实文件不应受影响"
    assert removed == 1


def test_portable_link_branch_preserves_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """可移植地验证“识别为链接即保留”分支，不依赖创建真实链接的权限。"""
    manager = _make_isolated_manager(tmp_path)
    candidate = manager.export_dir / "today_20260710.csv"
    _write_generated(candidate, HEADER_RECORDS)
    manager._record_csv_export(candidate.name, candidate)

    monkeypatch.setattr(
        ExportManager,
        "_is_link_or_junction",
        staticmethod(lambda path: str(path).endswith("today_20260710.csv")),
    )

    removed = manager.cleanup_exports(max_single_csv=0)

    assert candidate.exists()
    assert removed == 0


# ============================================================
# 第三部分：0 / 负数保留数约定
# ============================================================

@pytest.mark.parametrize("bad_value", [-1, -10])
def test_negative_retention_raises(tmp_path: Path, bad_value: int) -> None:
    """负数保留数属于非法输入，必须抛 ValueError。"""
    manager = _make_isolated_manager(tmp_path)
    with pytest.raises(ValueError):
        manager.cleanup_exports(max_single_csv=bad_value)
    with pytest.raises(ValueError):
        manager.cleanup_exports(max_full_reports=bad_value)


def test_zero_retention_removes_all_generated_keeps_private(tmp_path: Path) -> None:
    """0 表示该类程序产物一个都不保留（全删），但绝不碰用户文件。"""
    manager = _make_isolated_manager(tmp_path)
    exports = manager.export_dir

    manager.export_user_records("2026-12-10")
    manager.export_user_records("2026-12-11")
    (exports / "today_000_notes.txt").write_text("keep", encoding="utf-8")
    report = _build_full_report_dir(manager, exports, "20261211_102000")

    removed = manager.cleanup_exports(max_single_csv=0, max_full_reports=0)

    assert not (exports / "today_20261210.csv").exists()
    assert not (exports / "today_20261211.csv").exists()
    assert not report.exists()
    assert (exports / "today_000_notes.txt").exists()
    assert removed == 3


@pytest.mark.parametrize(
    "name",
    [
        "today_99999999.csv",                       # 非法日期
        "all_records_20261399.csv",                 # 月份/日非法
        "luck_summary_20260000.csv",                # 0 月 0 日
        "equipment_library_20261399_999999.csv",    # 非法日期时间
        "research_phases_99999999_999999.csv",      # 非法日期时间
    ],
)
def test_invalid_calendar_stamp_is_preserved(tmp_path: Path, name: str) -> None:
    """命名形似程序产物但日期/时间非法的文件，按用户文件保留。"""
    manager = _make_isolated_manager(tmp_path)
    candidate = manager.export_dir / name
    candidate.write_text("not generated", encoding="utf-8")

    removed = manager.cleanup_exports(max_single_csv=0, max_full_reports=0)

    assert candidate.exists(), f"非法时间戳文件不应被当成导出产物: {name}"
    assert removed == 0


# ============================================================
# 第四部分：CLI 导出清理时机（失败不清理 / 用户目录不清理）
# ============================================================

class _RecordingManager:
    """记录 cleanup_exports 调用次数的假导出管理器。"""

    def __init__(self, raise_on_export: bool = False) -> None:
        self.cleanup_calls = 0
        self._raise_on_export = raise_on_export

    def export_equipment_library(self, path: Any = None) -> str:
        if self._raise_on_export:
            raise RuntimeError("boom-export")
        return "exported.csv"

    def cleanup_exports(self, *args: Any, **kwargs: Any) -> int:
        self.cleanup_calls += 1
        return 0


def test_export_failure_does_not_cleanup_or_mask(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """导出抛异常时：不触发清理，且原异常原样抛出。"""
    manager = _RecordingManager(raise_on_export=True)
    monkeypatch.setattr(cli_app, "get_export_manager", lambda: manager)

    with pytest.raises(RuntimeError, match="boom-export"):
        cli_app.command_export(kind="equipment")

    assert manager.cleanup_calls == 0


def test_user_selected_dir_is_not_cleaned(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """用户用 --output 指定目录时不触发默认目录清理。"""
    manager = _RecordingManager()
    monkeypatch.setattr(cli_app, "get_export_manager", lambda: manager)

    cli_app.command_export(kind="equipment", output=str(tmp_path / "custom.csv"))

    assert manager.cleanup_calls == 0


def test_default_dir_export_triggers_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    """导出到默认目录成功后触发一次清理。"""
    manager = _RecordingManager()
    monkeypatch.setattr(cli_app, "get_export_manager", lambda: manager)

    cli_app.command_export(kind="equipment")

    assert manager.cleanup_calls == 1


def test_cleanup_error_does_not_mask_successful_export(monkeypatch: pytest.MonkeyPatch) -> None:
    """清理阶段抛异常不应影响已成功的导出（不向上抛）。"""

    class _CleanupFailManager(_RecordingManager):
        def cleanup_exports(self, *args: Any, **kwargs: Any) -> int:
            self.cleanup_calls += 1
            raise RuntimeError("cleanup-boom")

    manager = _CleanupFailManager()
    monkeypatch.setattr(cli_app, "get_export_manager", lambda: manager)

    # 不应抛出，导出成功的路径继续走完
    cli_app.command_export(kind="equipment")
    assert manager.cleanup_calls == 1


# ============================================================
# 第四部分·补：真实 CLI 清理复现（默认目录保留上限 + 保护刚导出路径）
# ============================================================

def test_cli_export_protects_just_exported_old_date(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """08-B 复现：已有 10 份较新记录时，导出旧日期后文件不应立即消失。

    保留上限仍是 10，因此应淘汰最旧的非保护记录（20260701），
    而不是刚生成的 20260601。
    """
    manager = _make_isolated_manager(tmp_path)
    for day in range(1, 11):  # 10 份较新的日记录
        manager.export_user_records(f"2026-07-{day:02d}")
    monkeypatch.setattr(cli_app, "get_export_manager", lambda: manager)

    cli_app.command_export(kind="today", date_str="2026-06-01")

    target = manager.export_dir / "today_20260601.csv"
    assert target.exists(), "刚导出的旧日期文件成功后不应立即消失"
    today_files = sorted(p.name for p in manager.export_dir.glob("today_*.csv"))
    assert len(today_files) == 10, "仍应遵守保留上限 10"
    assert "today_20260601.csv" in today_files
    assert "today_20260701.csv" not in today_files, "应淘汰最旧的其它合法产物"


def test_cli_same_day_reexport_keeps_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """同日重导（同名覆盖）后文件仍在，且不因清理消失。"""
    manager = _make_isolated_manager(tmp_path)
    monkeypatch.setattr(cli_app, "get_export_manager", lambda: manager)

    cli_app.command_export(kind="today", date_str="2026-06-01")
    target = manager.export_dir / "today_20260601.csv"
    assert target.exists()

    cli_app.command_export(kind="today", date_str="2026-06-01")
    assert target.exists()
    assert len(list(manager.export_dir.glob("today_*.csv"))) == 1


def test_cli_empty_records_export_keeps_header_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """空记录导出仍生成表头文件，且清理后保留。"""

    class _EmptyUserData:
        def get_data_by_date(self, target_date: str) -> Dict[str, Dict[str, int]]:
            return {}

        def get_today_data(self) -> Dict[str, Dict[str, int]]:
            return {}

        def list_available_dates(self) -> List[str]:
            return []

    manager = _make_isolated_manager(tmp_path)
    manager._user_data_manager = _EmptyUserData()
    monkeypatch.setattr(cli_app, "get_export_manager", lambda: manager)

    cli_app.command_export(kind="today", date_str="2026-06-01")
    target = manager.export_dir / "today_20260601.csv"
    assert target.exists()
    assert target.read_text(encoding="utf-8-sig").strip() == HEADER_RECORDS


def test_same_name_with_wrong_header_is_preserved(tmp_path: Path) -> None:
    """同名但表头不符的用户文件，即使 0 保留也不删除。"""
    manager = _make_isolated_manager(tmp_path)
    decoy = manager.export_dir / "today_20260601.csv"
    decoy.write_text("foo,bar\n1,2\n", encoding="utf-8-sig")

    removed = manager.cleanup_exports(max_single_csv=0)

    assert decoy.exists(), "仅凭文件名不应把同名用户文件判为程序产物"
    assert removed == 0


def test_same_name_same_header_private_csv_is_preserved(tmp_path: Path) -> None:
    """同名且表头完全一致的私人 CSV，因无归属凭据仍必须保留。"""
    manager = _make_isolated_manager(tmp_path)
    decoy = manager.export_dir / "today_20260601.csv"
    _write_generated(decoy, HEADER_RECORDS)  # 名称、日期、表头都合法，但无清单记录

    removed = manager.cleanup_exports(max_single_csv=0)

    assert decoy.exists(), "无程序归属凭据的同名同表头文件不应被清理"
    assert removed == 0


def test_c_repro_eleven_same_header_private_csvs_preserved(tmp_path: Path) -> None:
    """C 复现：11 份同名同表头手工 CSV 超过保留上限也不得清理。"""
    manager = _make_isolated_manager(tmp_path)
    decoys = []
    for day in range(1, 12):
        path = manager.export_dir / f"today_202607{day:02d}.csv"
        _write_generated(path, HEADER_RECORDS)
        decoys.append(path)

    removed = manager.cleanup_exports(max_single_csv=10)

    assert removed == 0
    assert all(path.exists() for path in decoys)


def test_default_same_name_private_csv_refuses_overwrite(tmp_path: Path) -> None:
    """默认目录同名写入遇到无凭据文件时拒绝覆盖，且原内容不变。"""
    manager = _make_isolated_manager(tmp_path)
    decoy = manager.export_dir / "today_20260601.csv"
    _write_generated(decoy, HEADER_RECORDS)
    original = decoy.read_bytes()

    with pytest.raises(FileExistsError):
        manager.export_user_records("2026-06-01")

    assert decoy.read_bytes() == original, "拒绝覆盖时不得改动原文件"


def test_edited_program_csv_is_preserved(tmp_path: Path) -> None:
    """程序生成的 CSV 被用户改动后摘要不符，不应被自动清理。"""
    manager = _make_isolated_manager(tmp_path)
    path = Path(manager.export_user_records("2026-06-01"))
    path.write_text(
        path.read_text(encoding="utf-8-sig") + "user-edit\n",
        encoding="utf-8-sig",
    )

    removed = manager.cleanup_exports(max_single_csv=0)

    assert path.exists(), "被改动过的程序 CSV 应保留"
    assert removed == 0


def test_windows_junction_is_skipped(tmp_path: Path) -> None:
    """Windows 目录联接不得被 rmtree 跟随删除。"""
    if os.name != "nt":
        pytest.skip("仅 Windows 支持目录联接")
    manager = _make_isolated_manager(tmp_path)
    target = tmp_path / "real_report"
    target.mkdir()
    _write_generated(target / "equipment_library.csv", HEADER_EQUIPMENT)
    junction = manager.export_dir / "full_report_20261210_101010"

    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction), str(target)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0 or not junction.exists():
        pytest.skip("当前环境无法创建目录联接")

    removed = manager.cleanup_exports(max_full_reports=0)

    assert junction.exists(), "目录联接不应被清理"
    assert (target / "equipment_library.csv").exists(), "联接目标内容不应被删除"
    assert removed == 0


# ============================================================
# 第五部分：边界字段 —— 指定日期 / 今日数据 / 长评价 / CSV+Excel
# ============================================================

def test_cli_date_export_fields(tmp_path: Path) -> None:
    """指定日期的今日记录导出，字段与数据应完整正确。"""
    manager = _make_isolated_manager(tmp_path)
    path = manager.export_user_records("2026-12-11", str(tmp_path / "today.csv"))

    fieldnames, rows = _read_csv(Path(path))
    assert {"date", "equipment_id", "equipment_count", "fragment_count", "score"}.issubset(fieldnames)
    assert len(rows) == 1
    row = rows[0]
    assert row["date"] == "2026-12-11"
    assert row["equipment_id"] == "S1-001"
    assert row["equipment_count"] == "2"
    assert row["fragment_count"] == "30"
    assert row["score"] == "130"


def test_long_luck_message_not_truncated_in_csv(tmp_path: Path) -> None:
    """长评价写入 CSV 时不应被截断。"""
    manager = _make_isolated_manager(tmp_path)
    path = manager.export_luck_summary(str(tmp_path / "luck.csv"))

    _, rows = _read_csv(Path(path))
    assert any(row["luck_level"] == LONG_MESSAGE for row in rows)


def test_long_luck_message_not_truncated_in_excel(tmp_path: Path) -> None:
    """长评价写入 Excel 的 Luck Summary 工作表时不应被截断。"""
    manager = _make_isolated_manager(tmp_path)
    result = manager.export_full_report(str(tmp_path / "report"))
    workbook = load_workbook(result["workbook"])

    sheet = workbook["Luck Summary"]
    header = [cell.value for cell in sheet[1]]
    luck_level_col = header.index("luck_level") + 1
    values = [sheet.cell(row=r, column=luck_level_col).value for r in range(2, sheet.max_row + 1)]
    workbook.close()

    assert LONG_MESSAGE in values


def test_full_report_excel_has_all_expected_sheets(tmp_path: Path) -> None:
    """完整报告 Excel 应包含全部 5 个工作表。"""
    manager = _make_isolated_manager(tmp_path)
    result = manager.export_full_report(str(tmp_path / "report2"))
    workbook = load_workbook(result["workbook"])
    expected = {"Equipment Library", "Research Phases", "Today Records", "All Records", "Luck Summary"}
    assert expected.issubset(set(workbook.sheetnames))
    workbook.close()
