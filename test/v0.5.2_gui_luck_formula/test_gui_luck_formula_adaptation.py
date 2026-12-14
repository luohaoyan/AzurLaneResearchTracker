#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
╔══════════════════════════════════════════════════════════════╗
║      🧪 v0.5.2 GUI 欧非公式适配测试                         ║
║                                                              ║
║  【测试目标】确认 Wiki 统计学版欧气值能被配置、分析器和 GUI 正确承接。║
║  【类比理解】这组测试像检查新仪表盘：数字归数字，长评语归长评语。║
║  【数据流说明】luck_messages → ResearchProgressAnalyzer → ResearchProgressPage。║
╚══════════════════════════════════════════════════════════════╝
"""
from __future__ import annotations

# ============================================================
# 📦 第一部分：导入依赖
# ============================================================

import os
from typing import Generator

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from core.calculation.formula_manager import FormulaManager
from core.calculation.research_progress_analyzer import ResearchProgressAnalyzer
from ui.main_window import ResearchProgressPage


# ============================================================
# 🧩 第二部分：测试夹具
# ============================================================

@pytest.fixture(scope="session")
def qapp() -> Generator[QApplication, None, None]:
    """创建测试用 QApplication，避免 GUI 控件在无应用实例时崩溃。"""
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


# ============================================================
# 🧪 第三部分：测试用例
# ============================================================

def test_formula_manager_reads_new_luck_messages() -> None:
    """公式管理器应读取 luck_messages 新结构，而不是回退到旧 luck_levels。"""
    formula_manager = FormulaManager()
    formula_manager.refresh()

    levels = formula_manager.get_luck_levels()

    assert len(levels) >= 9
    assert {"min", "max", "message"} <= set(levels[0])
    assert "还算小欧" in formula_manager.get_luck_level_name(280)


def test_research_progress_analyzer_forwards_wiki_luck_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    """科研进度分析器应把 rank、期望值和公式标识透传给 GUI 与后续接口。"""
    analyzer = ResearchProgressAnalyzer()

    class DummyResearchManager:
        """提供稳定的科研期基础数据。"""

        def get_all(self) -> list[dict[str, object]]:
            return [{"phase_number": 2, "name": "科研2期"}]

        def get_by_phase(self, _phase_number: int) -> dict[str, object]:
            return {"phase_number": 2, "name": "科研2期"}

    class DummyFragmentCalculator:
        """提供稳定的彩装与金装碎片等值结果。"""

        def calculate_by_phase(
            self,
            _phase_number: int,
            _input_data: dict[str, dict[str, int]],
        ) -> dict[str, object]:
            return {
                "total_score": 170,
                "equipments": [
                    {
                        "equipment_id": "S2-001",
                        "equipment_name": "测试彩装",
                        "rarity_id": 5,
                        "rarity_name": "海上传奇",
                        "equipment_count": 1,
                        "fragment_count": 80,
                        "equivalent": 50,
                        "score": 130,
                    },
                    {
                        "equipment_id": "S2-002",
                        "equipment_name": "测试金装",
                        "rarity_id": 4,
                        "rarity_name": "超稀有",
                        "equipment_count": 0,
                        "fragment_count": 40,
                        "equivalent": 25,
                        "score": 40,
                    },
                ],
            }

    class DummyLuckCalculator:
        """模拟新版 LuckCalculator.calculate_phase_luck() 返回结构。"""

        def calculate_phase_luck(
            self,
            _phase_number: int,
            _input_data: dict[str, dict[str, int]],
        ) -> dict[str, object]:
            return {
                "rank": 276,
                "luck_value": 69.0,
                "luck_level": "还算小欧，不错嘛",
                "n": 170,
                "expected": 17.0,
                "std_dev": 15.3,
                "difference": 113.0,
                "luck_formula_used": "wiki_statistical_ranking",
            }

    monkeypatch.setattr(analyzer, "_research_manager", DummyResearchManager())
    monkeypatch.setattr(analyzer, "_fragment_calculator", DummyFragmentCalculator())
    monkeypatch.setattr(analyzer, "_luck_calculator", DummyLuckCalculator())

    progress = analyzer.get_phase_progress(2, input_data={})

    assert progress["luck_value"] == 69.0
    assert progress["luck_message"] == "还算小欧，不错嘛"
    assert progress["luck_rank"] == 276
    assert progress["luck_n"] == 170
    assert progress["luck_expected"] == 17.0
    assert progress["luck_std_dev"] == 15.3
    assert progress["luck_formula_used"] == "wiki_statistical_ranking"


def test_research_progress_page_splits_luck_value_and_message(qapp: QApplication) -> None:
    """科研进度页应让徽章只显示欧气值，长评价显示在徽章下方。"""
    page = ResearchProgressPage()
    long_message = "还算小欧，不错嘛，这条评价可以很长但不应该挤进徽章"

    page._update_summary({
        "phase_number": int(page.phase_combo.currentData() or 0),
        "overall_progress": 66.6,
        "rainbow_total": 130,
        "rainbow_target_fragments": 200,
        "rainbow_target_count": 4,
        "gold_rainbow_ratio": 0.308,
        "gold_total": 40,
        "luck_value": 69.0,
        "luck_message": long_message,
    })

    assert page.luck_value_label.text() == "欧气值 69.00"
    assert long_message not in page.luck_value_label.text()
    assert page.luck_message_label.text() == long_message
    assert page.luck_message_label.wordWrap() is True

    page.close()
