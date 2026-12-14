#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
╔══════════════════════════════════════════════════════════╗
║ 欧非汇总单位：虚构碎片等值分 → 单期排名、欧气值与彩金比 ║
║ 只替换装备和期数来源，使用实际计算器、评语和消费方。     ║
╚══════════════════════════════════════════════════════════╝
"""
from __future__ import annotations

import csv
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.calculation.formula_manager import get_formula_manager
from core.calculation.luck_calculator import get_luck_calculator
from core.calculation.research_progress_analyzer import get_research_progress_analyzer
from core.calculation.trend_analyzer import get_trend_analyzer
from core.data import research_manager


def _phase(rainbow: int, gold: int, gold_count: int = 5) -> dict[str, Any]:
    """金装种类数取决于装备表，包括用户暂未取得碎片的种类。"""
    rows = [{"rarity_id": 5, "score": rainbow}]
    rows.extend({"rarity_id": 4, "score": gold if index == 0 else 0} for index in range(gold_count))
    return {"equipments": rows, "total_score": rainbow + gold}


@pytest.fixture
def phases(monkeypatch: pytest.MonkeyPatch) -> dict[int, dict[str, Any]]:
    """固定金彩等值分，避免读入今日记录或依赖正式装备编号。"""
    samples = {1: _phase(10, 90)}
    # 先让共享公式管理器从正常科研表建立缓存，避免把测试期数带入后续用例。
    calculator = get_luck_calculator()
    monkeypatch.setattr(calculator, "_formula_manager", get_formula_manager())
    research = SimpleNamespace(
        get_all=lambda: [{"phase_number": number} for number in samples],
        get_by_phase=lambda number: {"phase_number": number} if number in samples else None,
    )
    fragments = SimpleNamespace(calculate_by_phase=lambda number, data: samples[number])
    monkeypatch.setattr(research_manager, "get_research_manager", lambda: research)
    monkeypatch.setattr(calculator, "_fragment_calculator", fragments)
    progress = get_research_progress_analyzer()
    monkeypatch.setattr(progress, "_research_manager", research)
    monkeypatch.setattr(progress, "_fragment_calculator", fragments)
    return samples


def test_single_phase_summary_keeps_ratio_and_rank_message(phases: dict) -> None:
    """10/90 是比例；评语按排名 200 查询，不能拿比例或 50 分查表。"""
    calculator = get_luck_calculator()
    phase = calculator.calculate_phase_luck(1, {})
    assert (phase["n"], phase["expected"], phase["std_dev"], phase["difference"]) == (100, 10, 9, 0)
    assert (phase["rank"], phase["luck_value"]) == (200, 50.0)
    assert phase["luck_level"] == calculator.formula_manager.get_luck_level_name(200)
    assert phase["luck_level"] != calculator.get_luck_level(0)

    summary = calculator.calculate_all_luck({})
    assert summary["phases"] == [phase]
    assert summary["overall_luck_value"] == 0.111
    assert summary["overall_luck_level"] == phase["luck_level"]


def test_progress_and_trend_units(phases: dict) -> None:
    """进度的金彩比与全期趋势的彩金比方向相反，单期趋势用百分制。"""
    progress = get_research_progress_analyzer().get_phase_progress(1, input_data={})
    assert progress["luck_n"] == progress["rainbow_total"] + progress["gold_total"] == 100
    assert progress["gold_rainbow_ratio"] == 9.0
    assert (progress["luck_rank"], progress["luck_value"]) == (200, 50.0)
    trend = get_trend_analyzer()
    assert trend._calculate_luck({}, 1) == {"luck_value": 50.0, "luck_level": progress["luck_message"]}
    assert trend._calculate_luck({}, None) == {"luck_value": 0.111, "luck_level": progress["luck_message"]}


def test_cli_and_csv_keep_legacy_ratio(
    phases: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """录入摘要与 CSV 总行保留比例，单期行仍导出百分制分数。"""
    from core.cli import app
    from core.data.export_manager import get_export_manager

    today = SimpleNamespace(get_today_data=lambda: {})
    calculator = get_luck_calculator()
    monkeypatch.setattr(calculator, "_user_data_manager", today)
    monkeypatch.setattr(app, "get_fragment_calculator", lambda: SimpleNamespace(get_summary=lambda data: {}))
    displayed = {}
    monkeypatch.setattr(app, "_print_table", lambda title, headers, rows: displayed.update(rows))
    app._print_record_summary(today)
    assert displayed["整体欧非值"] == "0.111"
    assert displayed["整体等级"] == calculator.get_luck_level(200)

    output = get_export_manager().export_luck_summary(str(tmp_path / "luck.csv"))
    with open(output, encoding="utf-8-sig", newline="") as handle:
        single, overall = csv.DictReader(handle)
    assert single["scope"] == "phase" and float(single["luck_value"]) == 50.0
    assert overall["scope"] == "overall" and float(overall["luck_value"]) == 0.111
    assert overall["luck_level"] == single["luck_level"] == displayed["整体等级"]


@pytest.mark.parametrize("gold_count,rank", [(2, 160), (5, 200), (10, 253)])
def test_only_contributing_phase_uses_its_gold_count(phases: dict, gold_count: int, rank: int) -> None:
    """空期不稀释有效期；同一彩金比在不同金装种类数下有不同排名。"""
    phases[1] = _phase(0, 0)
    phases[2] = _phase(10, 90, gold_count)
    summary = get_luck_calculator().calculate_all_luck({})
    assert summary["phases"][1]["rank"] == rank
    assert summary["overall_luck_level"] == get_luck_calculator().get_luck_level(rank)
    assert summary["overall_luck_value"] == 0.111


@pytest.mark.parametrize("gold_count", [5, 2])
def test_multi_phase_weighting_is_undecided(phases: dict, gold_count: int) -> None:
    """同构和异构多期均保留分期结果与总比例，不替用户选择加权方式。"""
    phases[2] = _phase(50, 150, gold_count)
    summary = get_luck_calculator().calculate_all_luck({})
    assert [phase["n"] for phase in summary["phases"]] == [100, 200]
    assert (summary["overall_rainbow_total"], summary["overall_gold_total"]) == (60, 240)
    assert summary["overall_luck_value"] == 0.25
    assert summary["overall_luck_level"] == "未知"


@pytest.mark.parametrize(
    "number,rainbow,gold,count,ratio,rank",
    [
        (0, 10, 90, 5, 0.111, 200),
        (1, 10, 0, 0, float("inf"), None),
        (1, 0, 0, 5, None, None),
        (1, 10, 0, 5, float("inf"), 400),
        (1, 0, 90, 5, 0.0, 144),
    ],
)
def test_special_cases_preserve_phase_and_ratio(
    phases: dict, number: int, rainbow: int, gold: int, count: int,
    ratio: float | None, rank: int | None,
) -> None:
    """无金装类型不同于有金装但零分；S0 暂不定义总评。"""
    phases.clear()
    phases[number] = _phase(rainbow, gold, count)
    summary = get_luck_calculator().calculate_all_luck({})
    phase = summary["phases"][0]
    assert phase["rank"] == rank
    assert summary["overall_luck_value"] == ratio
    assert summary["overall_luck_level"] == (phase["luck_level"] if number and rank is not None else "未知")
