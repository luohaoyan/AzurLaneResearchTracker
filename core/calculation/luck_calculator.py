#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
╔══════════════════════════════════════════════════════════════════╗
║             🎲 欧非值计算器 (LuckCalculator)                      ║
║                                                                  ║
║   【一句话解释】基于统计学排名算法，计算科研欧非值。             ║
║   排名越高越欧, 排名越低越非 (0~400 分)。                        ║
║                                                                  ║
║   【类比理解】                                                    ║
║   欧非值 = "运气排名分"                                           ║
║   彩碎片多 → 超出期望 → 排名高 → 你很欧                           ║
║   金碎片多 → 低于期望 → 排名低 → 你非了                           ║
║                                                                  ║
║   【核心公式 (wiki 统计公式)】                                    ║
║   n = 当期科研金碎片总分 + 彩碎片总分                             ║
║   p = 1 / (金装备个数 * 2)（理应比例=2）                              ║
║   期望 = n * p                                                   ║
║   标准差 = p * (1-p) * n                                         ║
║   差距 = 彩碎片总分 - 期望                                        ║
║   排名 = round((差距/标准差)*50 + 200)                            ║
║   欧非值 = 排名 / 4（保留2位小数）                                ║
║                                                                  ║
║   【等级判定】由 FormulaManager.get_luck_level_name(rank) 提供    ║
║   10档消息映射可在 azur_lane.json 中修改                         ║
╚══════════════════════════════════════════════════════════════════╝
"""
import math
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional

from ..utils.logger import get_logger
from .fragment_calculator import get_fragment_calculator
from .formula_manager import get_formula_manager


class LuckCalculator:
    """🎲 欧非值计算器 — 按期计算运气指数"""
    _instance = None

    def __new__(cls, *args, **kwargs):
        """单例模式：全局唯一欧非值计算器"""
        if not cls._instance:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if hasattr(self, "_initialized"):
            return
        self.logger = get_logger()
        # ── 延迟加载的资源 ──
        self._fragment_calculator = None     # 碎片计算器
        self._formula_manager = None          # 公式管理器
        self._user_data_manager = None        # 用户数据管理器
        self._initialized = True

    # ══════════════════════════════════════════════════════════════
    #  延迟加载属性
    # ══════════════════════════════════════════════════════════════

    @property
    def fragment_calc(self):
        """延迟加载碎片计算器"""
        if self._fragment_calculator is None:
            self._fragment_calculator = get_fragment_calculator()
        return self._fragment_calculator

    @property
    def formula_manager(self):
        """延迟加载公式管理器"""
        if self._formula_manager is None:
            self._formula_manager = get_formula_manager()
        return self._formula_manager

    @property
    def user_data_manager(self):
        """延迟加载用户数据管理器"""
        if self._user_data_manager is None:
            from .user_data_manager import get_user_data_manager
            self._user_data_manager = get_user_data_manager()
        return self._user_data_manager

    # ══════════════════════════════════════════════════════════════
    #  核心方法 — 单期欧非值计算
    # ══════════════════════════════════════════════════════════════

    def calculate_phase_luck(self, phase_number: int,
                              input_data: Optional[Dict[str, Dict[str, int]]] = None) -> Dict[str, Any]:
        """🎲 计算单期科研的欧非值
        
        工作流程:
        ① 调 FragmentCalculator.calculate_by_phase() → 拿到该期每件装备的等值分
        ② 将装备分为"彩虹装备组"和"金色装备组"
        ③ rainbow_total = 彩虹组等值总分
        ④ gold_total = 金色组等值总分
        ⑤ 按 Wiki 统计学公式计算排名 rank
        ⑥ luck_value = rank / 4，并用 rank 匹配欧非消息
        
        Args:
            phase_number: 科研期数 (1~6)
            input_data: 可选的显式传入数据，不传则从今日用户数据读取
        
        Returns:
            {
                "phase_number": 1,
                "phase_name": "科研1期(PR1)",
                "rainbow_equipments": [...], "gold_equipments": [...],
                "rainbow_total": 130,    "gold_total": 40,
                "n": 170,                ← 碎片总数 (虹+金)
                "expected": 68.0,        ← 期望值 (n * p)
                "std_dev": 40.8,         ← 标准差 (p*(1-p)*n)
                "difference": 62.0,      ← 差距 (虹-期望)
                "rank": 276,             ← 排名 0~400
                "luck_value": 69.0,      ← 欧非值 (rank/4, 2位小数)
                "luck_level": "还算小欧，不错嘛",
                "luck_formula_used": "wiki_statistical_ranking",
                "warnings": []
            }
        """
        warnings: List[str] = []

        # ── 步骤①: 获取该期所有装备的碎片等值计算结果 ──
        phase_result = self.fragment_calc.calculate_by_phase(phase_number, input_data)

        if phase_result.get("error"):
            return {
                "phase_number": phase_number,
                "phase_name": "未知",
                "rainbow_equipments": [],
                "gold_equipments": [],
                "rainbow_total": 0.0,
                "gold_total": 0.0,
                "luck_value": None,
                "luck_level": "未知",
                "luck_formula_used": "wiki_statistical_ranking",
                "warnings": [phase_result.get("error", "未知错误")],
            }

        phase_name = phase_result.get("phase_name", f"科研{phase_number}期")
        equipments = phase_result.get("equipments", [])

        # ── 步骤②: 按稀有度分组至彩虹组 vs 金色组 ──
        rainbow_equipments: List[Dict[str, Any]] = []  # 海上传奇(rarity_id=5)
        gold_equipments: List[Dict[str, Any]] = []     # 超稀有(rarity_id=4)

        for eq in equipments:
            rarity_id = eq.get("rarity_id")
            if rarity_id == 5:
                rainbow_equipments.append(eq)
            elif rarity_id == 4:
                gold_equipments.append(eq)
            # rarity_id=1/2/3 的装备不参与科研欧非值计算
            # 一期科研只含彩色+金色装备

        # ── 步骤③: 计算两组各自的等值总分 ──
        rainbow_total = sum(
            eq.get("score", 0) for eq in rainbow_equipments
            if eq.get("score") is not None
        )
        gold_total = sum(
            eq.get("score", 0) for eq in gold_equipments
            if eq.get("score") is not None
        )

        # ── 步骤④: Wiki 统计学排名公式 ──
        # 公式: n=碎片总数, p=1/(金装备个数*2), 期望=n*p
        #       标准差=p*(1-p)*n, 差距=虹总分-期望
        #       排名=round((差距/标准差)*50+200), 欧非值=排名/4
        luck_value: Optional[float] = None
        luck_level: str = "未知"
        n_val: int = 0
        expected: float = 0.0
        std_dev: float = 0.0
        diff_val: float = 0.0
        rank: Optional[int] = None

        gold_count = len(gold_equipments)  # 当期金装备类型数

        if len(rainbow_equipments) == 0:
            warnings.append("该科研期数没有彩虹装备")
        if gold_count == 0:
            warnings.append("该科研期数没有金色装备，无法计算欧非值")

        # 总碎片数 n = 虹总分 + 金总分
        n_val = int(rainbow_total + gold_total)

        if n_val == 0:
            # 两边都是0 → 无数据
            warnings.append("彩虹和金色装备总分均为0，无数据")
        elif gold_count == 0:
            # 无金色装备 → p 无法计算
            warnings.append("金色装备数为0，无法计算标准差")
        else:
            # p = 1/(金装备个数 * 2)（理应比例=2）
            p = Decimal('1') / (Decimal(str(gold_count)) * Decimal('2'))
            # 期望 = n * p
            expected = float(Decimal(str(n_val)) * p)
            # 标准差 = p * (1-p) * n
            one_minus_p = Decimal('1') - p
            std_dev = float(p * one_minus_p * Decimal(str(n_val)))

            if std_dev == 0:
                warnings.append("标准差为0，无法计算排名（所有碎片集中在同一稀有度）")
            else:
                # 差距 = 彩碎片总分 - 期望
                diff_val = float(Decimal(str(rainbow_total)) - Decimal(str(expected)))
                # 排名 = (差距/标准差) * 50 + 200，四舍五入取整
                # 使用 Decimal 保证精度
                rank_raw = (Decimal(str(diff_val)) / Decimal(str(std_dev))) * Decimal('50') + Decimal('200')
                rank = int(rank_raw.quantize(Decimal('1'), rounding=ROUND_HALF_UP))
                # 排名范围限制在 0~400
                rank = max(0, min(400, rank))
                # 欧非值 = 排名 / 4，保留2位小数
                luck_value = float((Decimal(str(rank)) / Decimal('4')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
                luck_level = self.get_luck_level(rank)

        return {
            "phase_number": phase_number,
            "phase_name": phase_name,
            "rainbow_equipments": rainbow_equipments,
            "gold_equipments": gold_equipments,
            "rainbow_total": int(rainbow_total),
            "gold_total": int(gold_total),
            "n": int(n_val),
            "expected": round(expected, 2) if expected else 0.0,
            "std_dev": round(std_dev, 2) if std_dev else 0.0,
            "difference": round(diff_val, 2) if diff_val else 0.0,
            "rank": rank,
            "luck_value": luck_value,
            "luck_level": luck_level,
            "luck_formula_used": "wiki_statistical_ranking",
            "warnings": warnings,
        }

    # ══════════════════════════════════════════════════════════════
    #  全期汇总
    # ══════════════════════════════════════════════════════════════

    def calculate_all_luck(self,
                           input_data: Optional[Dict[str, Dict[str, int]]] = None) -> Dict[str, Any]:
        """🎲 计算所有科研期数的欧非值
        
        Returns:
            {
                "phases": [
                    {phase_number: 1, rank: 276, luck_value: 69.0, luck_level: "还算小欧，不错嘛", ...},
                    ...
                ],
                "overall_luck_value": 彩总分 / 金总分（兼容旧比例，不是排名或百分制欧气值）,
                "overall_luck_level": "仅一个普通科研期贡献分数时沿用该期评语，否则未知",
                "total_phases": 6,
            }
        """
        from ..data.research_manager import get_research_manager
        research_mgr = get_research_manager()

        all_phases = research_mgr.get_all()
        phase_results: List[Dict[str, Any]] = []
        overall_rainbow = 0
        overall_gold = 0

        for phase in all_phases:
            phase_num = phase.get("phase_number", 0)
            luck_result = self.calculate_phase_luck(phase_num, input_data)
            phase_results.append(luck_result)
            if luck_result.get("rainbow_total", 0) is not None:
                overall_rainbow += luck_result.get("rainbow_total", 0)
            if luck_result.get("gold_total", 0) is not None:
                overall_gold += luck_result.get("gold_total", 0)

        # CLI、导出和全期趋势仍使用彩金比，不能把它当成 0~400 的排名。
        overall_luck: Optional[float] = None
        if overall_gold > 0:
            raw = Decimal(str(overall_rainbow)) / Decimal(str(overall_gold))
            overall_luck = float(raw.quantize(Decimal('0.001'), rounding=ROUND_HALF_UP))
        elif overall_rainbow > 0:
            overall_luck = float("inf")

        # 空期不影响单期评价；多期权重和 S0 参与规则尚未确定。
        contributing = [phase for phase in phase_results if phase.get("n", 0) > 0]
        overall_level = "未知"
        if len(contributing) == 1:
            phase = contributing[0]
            if phase["phase_number"] > 0 and phase.get("rank") is not None:
                overall_level = phase["luck_level"]

        return {
            "phases": phase_results,
            "overall_rainbow_total": int(overall_rainbow),
            "overall_gold_total": int(overall_gold),
            "overall_luck_value": overall_luck,
            "overall_luck_level": overall_level,
            "total_phases": len(all_phases),
        }

    # ══════════════════════════════════════════════════════════════
    #  欧非值等级判定
    # ══════════════════════════════════════════════════════════════

    def get_luck_level(self, rank: int) -> str:
        """🏷️ 将欧非排名映射为等级消息
        
        Args:
            rank: 欧非排名 (0~400 整数)
        
        Returns:
            对应的等级消息字符串
        
        特殊处理:
            - rank 为 None → "未知"
        """
        if rank is None:
            return "未知"
        return self.formula_manager.get_luck_level_name(int(rank))

    # ══════════════════════════════════════════════════════════════
    #  历史趋势
    # ══════════════════════════════════════════════════════════════

    def get_luck_trend(self, phase_number: int) -> List[Dict[str, Any]]:
        """📈 计算某期科研的欧非值历史趋势（按日期）
        
        遍历 data/user_records/ 下所有日期文件，
        对每一天的数据计算该期的欧非值，生成趋势数据。
        可以用于 UI 画折线图展示运气变化。
        
        Args:
            phase_number: 科研期数 (1~6)
        
        Returns:
            [
                {"date": "2026-07-06", "luck_value": 69.0, "luck_level": "还算小欧，不错嘛", "rainbow_total": 120, "gold_total": 40},
                {"date": "2026-07-07", "luck_value": 75.0, "luck_level": "这已经不是一点欧了，必须出重拳", "rainbow_total": 130, "gold_total": 40},
            ]
            按日期升序排列（旧 → 新）
        """
        trend: List[Dict[str, Any]] = []
        dates = self.user_data_manager.list_available_dates()

        for date_str in dates:
            date_data = self.user_data_manager.get_data_by_date(date_str)
            if not date_data:
                # 这天没数据，跳过
                continue

            luck_result = self.calculate_phase_luck(phase_number, date_data)
            luck_value = luck_result.get("luck_value")
            # 无限值在趋势图中不好展示，标记为 None
            if luck_value is not None and math.isinf(luck_value):
                luck_value = None

            trend.append({
                "date": date_str,
                "luck_value": luck_value,
                "luck_level": luck_result.get("luck_level", "未知"),
                "rainbow_total": luck_result.get("rainbow_total", 0),
                "gold_total": luck_result.get("gold_total", 0),
            })

        return trend

    def get_all_luck_trend(self) -> Dict[int, List[Dict[str, Any]]]:
        """📈 获取所有期数的欧非值历史趋势
        
        Returns:
            {
                1: [{date: "...", luck_value: 69.0, ...}, ...],
                2: [...],
                ...
            }
        """
        from ..data.research_manager import get_research_manager
        research_mgr = get_research_manager()

        all_trends: Dict[int, List[Dict[str, Any]]] = {}
        for phase in research_mgr.get_all():
            phase_num = phase.get("phase_number", 0)
            all_trends[phase_num] = self.get_luck_trend(phase_num)

        return all_trends

    # ══════════════════════════════════════════════════════════════
    #  便捷方法 — 从今日数据一键计算
    # ══════════════════════════════════════════════════════════════

    def calculate_today_all_luck(self) -> Dict[str, Any]:
        """📅 从今日用户数据一键计算所有科研期数的欧非值"""
        today_data = self.user_data_manager.get_today_data()
        return self.calculate_all_luck(today_data)

    def calculate_today_phase_luck(self, phase_number: int) -> Dict[str, Any]:
        """📅 从今日用户数据一键计算指定期数的欧非值"""
        today_data = self.user_data_manager.get_today_data()
        return self.calculate_phase_luck(phase_number, today_data)


# ──────────────────────────────────────────────────────────────
#  全局访问函数
# ──────────────────────────────────────────────────────────────

_instance_cache: Optional[LuckCalculator] = None


def get_luck_calculator() -> LuckCalculator:
    """获取全局唯一的 LuckCalculator 实例"""
    global _instance_cache
    if _instance_cache is None:
        _instance_cache = LuckCalculator()
    return _instance_cache
