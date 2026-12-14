#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
╔══════════════════════════════════════════════════════════════════╗
║     🧪 v0.4.3 兼容性测试 — 新欧非值公式对 CLI/导出层的影响      ║
║                                                                  ║
║   【测试目标】                                                    ║
║   ① v0.3.0 欧非值公式重写后，CLI status/trend 仍能正确展示       ║
║   ② 导出层 luck_summary CSV 字段完整且非空                       ║
║   ③ 导出层 full_report Excel 包含 Luck Summary 工作表            ║
║                                                                  ║
║   【类比理解】                                                    ║
║   上游改了"运气算法"，但下游 CLI 和导出层依然能正常展示结果。     ║
╚══════════════════════════════════════════════════════════════════╝
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

import pytest
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.calculation.luck_calculator import get_luck_calculator
from core.calculation.user_data_manager import get_user_data_manager
from core.data.export_manager import get_export_manager


@pytest.fixture(autouse=True)
def isolated_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """每个兼容性用例独占一份空历史，导出和趋势均不读取个人记录。"""
    records = tmp_path / "user_records"
    records.mkdir()
    monkeypatch.setattr(get_user_data_manager(), "_records_dir", records)
    return records


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), list(reader)


def test_luck_summary_export_has_all_fields(tmp_path: Path) -> None:
    """导出 luck_summary CSV 应包含新公式的所有核心字段。"""
    export_mgr = get_export_manager()
    output = tmp_path / "luck.csv"
    path = export_mgr.export_luck_summary(str(output))

    fieldnames, rows = read_csv(Path(path))
    required = {"scope", "phase_number", "phase_name", "rainbow_count",
                "gold_count", "rainbow_total", "gold_total",
                "luck_value", "luck_level", "warnings"}
    assert required.issubset(set(fieldnames))
    assert len(rows) >= 1


def test_full_report_luck_sheet_exists(tmp_path: Path) -> None:
    """完整报告 Excel 应包含 Luck Summary 工作表。"""
    export_mgr = get_export_manager()
    result = export_mgr.export_full_report(str(tmp_path / "report"))
    wb_path = Path(result["workbook"])
    wb = load_workbook(wb_path)
    assert "Luck Summary" in wb.sheetnames
    wb.close()


@pytest.mark.parametrize("phase_number", [1, 2, 3, 4, 5, 6])
def test_phase_luck_return_has_required_fields(phase_number: int) -> None:
    """每期 calculate_phase_luck 应包含 CLI/导出层依赖的所有字段。"""
    luck_calc = get_luck_calculator()
    result = luck_calc.calculate_today_phase_luck(phase_number)

    assert "phase_number" in result
    assert "phase_name" in result
    assert "rainbow_equipments" in result
    assert "gold_equipments" in result
    assert "rainbow_total" in result
    assert "gold_total" in result
    assert "luck_value" in result
    assert "luck_level" in result
    assert "warnings" in result
    assert "rank" in result
    assert "luck_formula_used" in result


def test_luck_trend_has_compatible_structure(isolated_history: Path) -> None:
    """get_luck_trend 返回结构应与 CLI _show_luck_trend 兼容。"""
    for day, fragments in [("2026-01-02", 12), ("2026-01-01", 3)]:
        with (isolated_history / f"{day}.csv").open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["equipment_id", "equipment_count", "fragment_count"])
            writer.writerow(["S1-001", 0, fragments])

    trend = get_luck_calculator().get_luck_trend(1)
    assert [item["date"] for item in trend] == ["2026-01-01", "2026-01-02"]
    assert [item["gold_total"] for item in trend] == [3, 12]
    for item in trend:
        assert item["rainbow_total"] == 0
        assert "luck_value" in item
        assert "luck_level" in item


def test_luck_trend_without_history_is_empty() -> None:
    """没有历史记录时，CLI 应收到空趋势列表。"""
    assert get_luck_calculator().get_luck_trend(1) == []
