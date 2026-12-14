#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
╔══════════════════════════════════════════════════════════════════╗
║              🧪 导出层单元测试 (test_export.py)                  ║
║                                                                  ║
║   【测试目标】                                                   ║
║   ① ExportManager 能导出装备库、科研期数和用户记录 CSV          ║
║   ② ExportManager 能导出欧非汇总 CSV                            ║
║   ③ ExportManager 能导出包含 CSV + Excel 的完整报告             ║
║                                                                  ║
║   【类比理解】                                                    ║
║   这组测试像"文件验收员"，确认导出的每份文件都真实可打开。      ║
╚══════════════════════════════════════════════════════════════════╝
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from openpyxl import load_workbook


# ============================================================
# 📦 第一部分：导入依赖和准备路径
# ============================================================

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.data.export_manager import ExportManager, get_export_manager


# ============================================================
# 🧰 第二部分：pytest fixtures
# ============================================================

@pytest.fixture()
def export_manager() -> ExportManager:
    """返回全局导出管理器，保持和应用运行时一致的单例入口。"""
    return get_export_manager()


# ============================================================
# 🧪 第三部分：测试用例
# ============================================================

def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    """读取 CSV 表头和数据行，方便测试分别验证结构与内容。"""
    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), list(reader)


def export_csv(export_manager: ExportManager, kind: str, output_path: Path) -> Path:
    """按测试参数选择对应导出方法，避免测试中重复分支细节。"""
    if kind == "equipment":
        return Path(export_manager.export_equipment_library(str(output_path)))
    if kind == "research":
        return Path(export_manager.export_research_phases(str(output_path)))
    if kind == "today":
        return Path(export_manager.export_user_records(output_path=str(output_path)))
    if kind == "all":
        return Path(export_manager.export_all_user_records(str(output_path)))
    if kind == "luck":
        return Path(export_manager.export_luck_summary(str(output_path)))
    raise ValueError(f"未知导出类型: {kind}")


@pytest.mark.parametrize(
    ("kind", "filename", "expected_fields", "minimum_rows"),
    [
        ("equipment", "equipment_library.csv", {"equipment_id", "name", "rarity_name", "image_path"}, 14),
        ("research", "research_phases.csv", {"phase_number", "name", "equipment_details"}, 6),
        ("today", "today_records.csv", {"date", "equipment_id", "equipment_count", "fragment_count"}, 0),
        ("all", "all_records.csv", {"date", "equipment_id", "equipment_count", "fragment_count"}, 0),
        ("luck", "luck_summary.csv", {"scope", "phase_number", "luck_value", "luck_level"}, 1),
    ],
)
def test_export_manager_writes_csv(
    export_manager: ExportManager,
    tmp_path: Path,
    kind: str,
    filename: str,
    expected_fields: set[str],
    minimum_rows: int,
) -> None:
    """五类 CSV 导出都应生成文件，并包含约定表头。"""
    output_path = tmp_path / filename
    exported_path = export_csv(export_manager, kind, output_path)
    fieldnames, rows = read_csv(exported_path)

    assert exported_path.exists()
    assert exported_path.stat().st_size > 0
    assert expected_fields.issubset(set(fieldnames))
    assert len(rows) >= minimum_rows


def test_export_manager_writes_full_report(export_manager: ExportManager, tmp_path: Path) -> None:
    """完整报告应包含五份 CSV 和一个带固定工作表的 Excel 文件。"""
    result: dict[str, Any] = export_manager.export_full_report(str(tmp_path / "full_report"))
    output_dir = Path(result["output_dir"])
    workbook_path = Path(result["workbook"])

    assert output_dir.exists()
    assert workbook_path.exists()
    assert (output_dir / "equipment_library.csv").exists()
    assert (output_dir / "research_phases.csv").exists()
    assert any(path.name.startswith("today_") and path.suffix == ".csv" for path in output_dir.iterdir())
    assert any(path.name.startswith("all_records_") and path.suffix == ".csv" for path in output_dir.iterdir())
    assert any(path.name.startswith("luck_summary_") and path.suffix == ".csv" for path in output_dir.iterdir())

    workbook = load_workbook(workbook_path)
    expected_sheets = {"Equipment Library", "Research Phases", "Today Records", "All Records", "Luck Summary"}
    assert expected_sheets.issubset(set(workbook.sheetnames))
    workbook.close()


def test_export_user_records_rejects_invalid_date(export_manager: ExportManager, tmp_path: Path) -> None:
    """ExportManager 应拒绝非法日期，避免后续 GUI 绕过 CLI 校验。"""
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        export_manager.export_user_records("2026-99-99", str(tmp_path / "bad_date.csv"))


EQUIPMENT_HEADER = "equipment_id,name,rarity_id,rarity_name,rarity_color,type,image_path"
RESEARCH_HEADER = "phase_number,name,equipment_list,equipment_count,equipment_details"
RECORDS_HEADER = (
    "date,equipment_id,equipment_name,rarity_name,category,"
    "equipment_count,fragment_count,equivalent,score"
)
LUCK_HEADER = (
    "scope,phase_number,phase_name,rainbow_count,gold_count,"
    "rainbow_total,gold_total,luck_value,luck_level,warnings"
)


def _write_header_csv(path: Path, header: str) -> None:
    """写入带真实表头的程序风格 CSV，便于清理逻辑按签名识别。"""
    path.write_text(header + "\n", encoding="utf-8-sig")


def _make_report_dir(root: Path, stamp: str) -> Path:
    """构造内容完整、带校验清单的合成 full_report 目录。"""
    report_dir = root / f"full_report_{stamp}"
    report_dir.mkdir()
    files: dict[str, str] = {}

    def _write_tracked(path: Path, header: str) -> None:
        _write_header_csv(path, header)
        files[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()

    _write_tracked(report_dir / "equipment_library.csv", EQUIPMENT_HEADER)
    _write_tracked(report_dir / "research_phases.csv", RESEARCH_HEADER)
    _write_tracked(report_dir / f"today_{stamp[:8]}.csv", RECORDS_HEADER)
    _write_tracked(report_dir / f"all_records_{stamp[:8]}.csv", RECORDS_HEADER)
    _write_tracked(report_dir / f"luck_summary_{stamp[:8]}.csv", LUCK_HEADER)
    workbook = report_dir / f"full_report_{stamp}.xlsx"
    workbook.write_bytes(b"xlsx")
    files[workbook.name] = hashlib.sha256(workbook.read_bytes()).hexdigest()
    manifest = {"schema": 1, "kind": "full_report", "files": files}
    (report_dir / ".export_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report_dir


def test_cleanup_exports_removes_old_files(
    export_manager: ExportManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_dir = export_manager.export_dir
    try:
        export_manager.export_dir = tmp_path / "exports"
        export_manager.export_dir.mkdir(parents=True, exist_ok=True)

        for i in range(15):
            stamp = f"20260701_{i:06d}"
            monkeypatch.setattr(export_manager, "_timestamp", lambda s=stamp: s)
            export_manager.export_equipment_library()

        removed = export_manager.cleanup_exports(max_single_csv=10, max_full_reports=5)
        assert removed == 5

        remaining = sorted(
            p for p in export_manager.export_dir.iterdir() if p.suffix == ".csv"
        )
        assert len(remaining) == 10
        assert remaining[0].name == "equipment_library_20260701_000005.csv"
        assert remaining[-1].name == "equipment_library_20260701_000014.csv"
    finally:
        export_manager.export_dir = original_dir


def test_cleanup_exports_removes_old_full_reports(export_manager: ExportManager, tmp_path: Path) -> None:
    original_dir = export_manager.export_dir
    try:
        export_manager.export_dir = tmp_path / "exports"
        export_manager.export_dir.mkdir(parents=True, exist_ok=True)

        for i in range(8):
            _make_report_dir(export_manager.export_dir, f"20260701_{i:06d}")

        removed = export_manager.cleanup_exports(max_single_csv=10, max_full_reports=5)
        assert removed == 3

        remaining = sorted(d for d in export_manager.export_dir.iterdir() if d.is_dir())
        assert len(remaining) == 5
        assert remaining[0].name == "full_report_20260701_000003"
        assert remaining[-1].name == "full_report_20260701_000007"
    finally:
        export_manager.export_dir = original_dir


def test_cleanup_exports_never_touches_other_dirs(export_manager: ExportManager, tmp_path: Path) -> None:
    original_dir = export_manager.export_dir
    try:
        export_manager.export_dir = tmp_path / "exports"
        export_manager.export_dir.mkdir(parents=True, exist_ok=True)

        for day in range(1, 16):
            export_manager.export_user_records(f"2026-07-{day:02d}")

        safe_file = export_manager.export_dir / "my_notes.txt"
        safe_file.write_text("keep me", encoding="utf-8")

        removed = export_manager.cleanup_exports(max_single_csv=10, max_full_reports=5)
        assert removed == 5
        assert safe_file.exists()
        assert len(list(export_manager.export_dir.glob("today_*.csv"))) == 10
    finally:
        export_manager.export_dir = original_dir


def test_cleanup_preserves_invalid_date_dummy_and_notes(
    export_manager: ExportManager, tmp_path: Path
) -> None:
    """非法日期、含 dummy.csv 的报告目录、用户笔记都必须保留。"""
    original_dir = export_manager.export_dir
    try:
        export_manager.export_dir = tmp_path / "exports"
        export_manager.export_dir.mkdir(parents=True, exist_ok=True)

        export_manager.export_user_records("2026-07-10")
        export_manager.export_user_records("2026-07-11")
        invalid_date = export_manager.export_dir / "today_99999999.csv"
        _write_header_csv(invalid_date, RECORDS_HEADER)
        wrong_header = export_manager.export_dir / "today_20260720.csv"
        wrong_header.write_text("foo,bar\n", encoding="utf-8-sig")
        same_header_private = export_manager.export_dir / "today_20260721.csv"
        _write_header_csv(same_header_private, RECORDS_HEADER)
        notes = export_manager.export_dir / "today_20260720_notes.txt"
        notes.write_text("my notes", encoding="utf-8")

        mixed_dir = _make_report_dir(export_manager.export_dir, "20260710_101010")
        (mixed_dir / "dummy.csv").write_text("x", encoding="utf-8")

        removed = export_manager.cleanup_exports(max_single_csv=1, max_full_reports=0)

        assert invalid_date.exists()
        assert wrong_header.exists()
        assert same_header_private.exists()
        assert notes.exists()
        assert mixed_dir.exists()
        assert (mixed_dir / "dummy.csv").exists()
        assert removed == 1
    finally:
        export_manager.export_dir = original_dir


def test_cleanup_exports_handles_empty_dir(export_manager: ExportManager, tmp_path: Path) -> None:
    original_dir = export_manager.export_dir
    try:
        export_manager.export_dir = tmp_path / "empty_exports"
        export_manager.export_dir.mkdir(parents=True, exist_ok=True)

        removed = export_manager.cleanup_exports()
        assert removed == 0
    finally:
        export_manager.export_dir = original_dir

