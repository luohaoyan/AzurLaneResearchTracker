#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
╔══════════════════════════════════════════════════════════════════╗
║              📤 数据导出管理器 (ExportManager)                   ║
║                                                                  ║
║   【一句话解释】把装备库、科研期数、用户记录和欧非汇总统一导出。 ║
║   支持 CSV 和 Excel 两种格式，给 CLI 和后续 GUI 共用。           ║
║                                                                  ║
║   【类比理解】                                                    ║
║   导出管理器就像"整理文件的秘书"。                                ║
║   平时散在各个管理器里的数据，最后由它统一排版并写成文件。       ║
║                                                                  ║
║   【输出目录】                                                    ║
║   data/exports/                                                   ║
║   ├── equipment_library_YYYYMMDD_HHMMSS.csv                       ║
║   ├── research_phases_YYYYMMDD_HHMMSS.csv                         ║
║   ├── today_YYYYMMDD.csv                                          ║
║   ├── all_records_YYYYMMDD.csv                                    ║
║   ├── luck_summary_YYYYMMDD.csv                                   ║
║   └── full_report_YYYYMMDD_HHMMSS.xlsx                            ║
╚══════════════════════════════════════════════════════════════════╝
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import shutil
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from openpyxl import Workbook
from openpyxl.styles import Font

from ..calculation.fragment_calculator import get_fragment_calculator
from ..calculation.luck_calculator import get_luck_calculator
from ..calculation.user_data_manager import get_user_data_manager
from ..utils.logger import get_logger
from ..utils.path_manager import PathManager
from .equipment_manager import EquipmentManager, get_equipment_manager
from .research_manager import get_research_manager


class ExportManager:
    """📤 数据导出管理器 - 把现有管理器数据整理成文件。"""

    _instance = None

    # 各导出 CSV 的表头签名：仅靠文件名不足以证明来源，
    # 需再比对首行表头，降低“用户恰好同名文件”被误删的风险。
    _HEADER_EQUIPMENT = "equipment_id,name,rarity_id,rarity_name,rarity_color,type,image_path"
    _HEADER_RESEARCH = "phase_number,name,equipment_list,equipment_count,equipment_details"
    _HEADER_RECORDS = (
        "date,equipment_id,equipment_name,rarity_name,category,"
        "equipment_count,fragment_count,equivalent,score"
    )
    _HEADER_LUCK = (
        "scope,phase_number,phase_name,rainbow_count,gold_count,"
        "rainbow_total,gold_total,luck_value,luck_level,warnings"
    )

    # 程序自身生成的“单独 CSV”严格命名规则（前缀 + 合法日期/时间戳 + .csv + 表头签名）。
    # 只有三者全部匹配才算本程序产物，避免把 today_笔记.txt、
    # equipment_library_备份.csv、today_20260601.csv（用户同名不同表头）当成旧导出删掉。
    _GENERATED_CSV_RULES: Tuple[Tuple[str, Any, str], ...] = (
        ("equipment_library_", re.compile(r"^equipment_library_(\d{8})_(\d{6})\.csv$"), _HEADER_EQUIPMENT),
        ("research_phases_", re.compile(r"^research_phases_(\d{8})_(\d{6})\.csv$"), _HEADER_RESEARCH),
        ("today_", re.compile(r"^today_(\d{8})\.csv$"), _HEADER_RECORDS),
        ("all_records_", re.compile(r"^all_records_(\d{8})\.csv$"), _HEADER_RECORDS),
        ("luck_summary_", re.compile(r"^luck_summary_(\d{8})\.csv$"), _HEADER_LUCK),
    )

    # 程序自身生成的 full_report 目录命名规则：
    # full_report_YYYYMMDD_HHMMSS 或冲突时的 full_report_YYYYMMDD_HHMMSS_{seq}。
    _GENERATED_REPORT_DIR_RE = re.compile(r"^full_report_(\d{8})_(\d{6})(?:_(\d+))?$")

    # 成功生成完整报告后写入的可校验清单：记录每个文件的大小/摘要，
    # 清理时据此确认“目录是本次程序完整生成、且文件未被用户改动”。
    MANIFEST_NAME = ".export_manifest.json"
    MANIFEST_SCHEMA = 1

    # 单独 CSV 的归属清单：记录程序写出的文件名与 SHA256。
    # 只有“在清单中且摘要匹配”的文件才会被自动淘汰。
    CSV_MANIFEST_NAME = ".export_csv_manifest.json"

    def __new__(cls, *args, **kwargs):
        """单例模式：整个程序只保留一个导出管理器实例。"""
        if not cls._instance:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if hasattr(self, "_initialized"):
            return
        self.logger = get_logger()
        self._equipment_manager = None
        self._research_manager = None
        self._user_data_manager = None
        self._fragment_calculator = None
        self._luck_calculator = None
        self.export_dir = PathManager.get_data_dir() / "exports"
        self.export_dir.mkdir(parents=True, exist_ok=True)
        self._initialized = True

    # ══════════════════════════════════════════════════════════════
    #  延迟加载属性
    # ══════════════════════════════════════════════════════════════

    @property
    def equipment_manager(self):
        """延迟加载装备管理器。"""
        if self._equipment_manager is None:
            self._equipment_manager = get_equipment_manager()
        return self._equipment_manager

    @property
    def research_manager(self):
        """延迟加载科研管理器。"""
        if self._research_manager is None:
            self._research_manager = get_research_manager()
        return self._research_manager

    @property
    def user_data_manager(self):
        """延迟加载用户数据管理器。"""
        if self._user_data_manager is None:
            self._user_data_manager = get_user_data_manager()
        return self._user_data_manager

    @property
    def fragment_calculator(self):
        """延迟加载碎片计算器。"""
        if self._fragment_calculator is None:
            self._fragment_calculator = get_fragment_calculator()
        return self._fragment_calculator

    @property
    def luck_calculator(self):
        """延迟加载欧非值计算器。"""
        if self._luck_calculator is None:
            self._luck_calculator = get_luck_calculator()
        return self._luck_calculator

    # ══════════════════════════════════════════════════════════════
    #  内部工具
    # ══════════════════════════════════════════════════════════════

    @staticmethod
    def _timestamp() -> str:
        """获取用于文件名的时间戳。"""
        return datetime.now().strftime("%Y%m%d_%H%M%S")

    @staticmethod
    def _date_stamp() -> str:
        """获取仅包含日期的时间戳。"""
        return date.today().strftime("%Y%m%d")

    @staticmethod
    def _normalize_date_string(date_str: Optional[str] = None) -> str:
        """把日期统一校验成 YYYY-MM-DD，避免错误日期生成无意义导出。"""
        target = date_str or date.today().isoformat()
        try:
            return date.fromisoformat(target).isoformat()
        except ValueError as exc:
            raise ValueError("日期格式应为 YYYY-MM-DD，例如 2026-07-08") from exc

    def _resolve_file_path(self, output_path: Optional[str], default_filename: str) -> Path:
        """把用户传入路径规范化为最终文件路径。"""
        if output_path:
            candidate = Path(output_path).expanduser()
            if candidate.exists() and candidate.is_dir():
                candidate.mkdir(parents=True, exist_ok=True)
                return candidate / default_filename
            if candidate.suffix:
                candidate.parent.mkdir(parents=True, exist_ok=True)
                return candidate
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate / default_filename

        self.export_dir.mkdir(parents=True, exist_ok=True)
        return self.export_dir / default_filename

    @staticmethod
    def _ensure_parent_dir(file_path: Path) -> None:
        """确保文件上级目录存在。"""
        file_path.parent.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _safe_text(value: Any) -> str:
        """把任意值转成适合写入 CSV/Excel 的文本。"""
        if value is None:
            return ""
        if isinstance(value, list):
            return "；".join(str(item) for item in value)
        return str(value)

    def _write_csv(self, rows: Sequence[Dict[str, Any]], fieldnames: Sequence[str], file_path: Path) -> str:
        """统一写 CSV 的内部方法。"""
        self._ensure_parent_dir(file_path)
        with open(file_path, "w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(fieldnames))
            writer.writeheader()
            for row in rows:
                writer.writerow({key: self._safe_text(row.get(key, "")) for key in fieldnames})
        self.logger.info(f"已导出 CSV: {file_path}")
        return str(file_path)

    @staticmethod
    def _normalize_sheet_name(sheet_name: str) -> str:
        """Excel 的 sheet 名称最多 31 个字符。"""
        cleaned = sheet_name.strip() or "Sheet"
        return cleaned[:31]

    def _write_excel(self, sheets: Sequence[Tuple[str, Sequence[Dict[str, Any]], Sequence[str]]], file_path: Path) -> str:
        """统一写 Excel 的内部方法。"""
        self._ensure_parent_dir(file_path)
        workbook = Workbook()
        workbook.remove(workbook.active)
        header_font = Font(bold=True)

        for sheet_name, rows, fieldnames in sheets:
            worksheet = workbook.create_sheet(title=self._normalize_sheet_name(sheet_name))
            worksheet.append(list(fieldnames))
            for cell in worksheet[1]:
                cell.font = header_font
            for row in rows:
                worksheet.append([row.get(field, "") for field in fieldnames])
            worksheet.freeze_panes = "A2"

        workbook.save(file_path)
        self.logger.info(f"已导出 Excel: {file_path}")
        return str(file_path)

    @staticmethod
    def _sort_equipment_key(equipment_id: str) -> Tuple[int, int, int, str]:
        """尽量让科研装备排在前面，通用 G 前缀装备排在中间，其他 ID 排在后面。"""
        parsed = EquipmentManager.parse_research_id(equipment_id)
        if parsed:
            phase, seq = parsed
            return (0, phase, seq, equipment_id)
        # G 前缀通用装备：按序号排序
        if str(equipment_id).startswith("G") and str(equipment_id)[1:].isdigit():
            return (1, 0, int(str(equipment_id)[1:]), equipment_id)
        return (2, 0, 0, equipment_id)

    def _build_equipment_library_rows(self) -> List[Dict[str, Any]]:
        """整理装备库导出数据。"""
        rows: List[Dict[str, Any]] = []
        equipments = sorted(
            self.equipment_manager.get_equipment_with_image(),
            key=lambda item: self._sort_equipment_key(str(item.get("equipment_id", ""))),
        )
        for item in equipments:
            rows.append({
                "equipment_id": item.get("equipment_id", ""),
                "name": item.get("name", ""),
                "rarity_id": item.get("rarity_id", ""),
                "rarity_name": item.get("rarity_name", ""),
                "rarity_color": item.get("rarity_color", ""),
                "type": item.get("type", ""),
                "image_path": item.get("image_path", ""),
            })
        return rows

    def _build_research_phase_rows(self) -> List[Dict[str, Any]]:
        """整理科研期数导出数据。"""
        rows: List[Dict[str, Any]] = []
        phases = sorted(self.research_manager.get_all(), key=lambda item: int(item.get("phase_number", 0)))
        for phase in phases:
            phase_number = int(phase.get("phase_number", 0))
            equipment_details: List[str] = []
            for equipment in self.research_manager.get_phase_equipment(phase_number):
                equipment_details.append(f"{equipment.get('equipment_id', '')}:{equipment.get('name', '')}")
            rows.append({
                "phase_number": phase_number,
                "name": phase.get("name", ""),
                "equipment_list": phase.get("equipment_list", ""),
                "equipment_count": self.research_manager.get_phase_equipment_count(phase_number),
                "equipment_details": "；".join(equipment_details),
            })
        return rows

    def _build_user_record_rows(self, target_date: str) -> List[Dict[str, Any]]:
        """整理单日用户记录导出数据。"""
        target_date = self._normalize_date_string(target_date)
        rows: List[Dict[str, Any]] = []
        data = self.user_data_manager.get_data_by_date(target_date)
        for equipment_id in sorted(data.keys(), key=self._sort_equipment_key):
            record = data[equipment_id]
            calculated = self.fragment_calculator.calculate_single(
                equipment_id,
                record.get("equipment_count", 0),
                record.get("fragment_count", 0),
            )
            rows.append({
                "date": target_date,
                "equipment_id": equipment_id,
                "equipment_name": calculated.get("equipment_name", ""),
                "rarity_name": calculated.get("rarity_name", ""),
                "category": calculated.get("category", ""),
                "equipment_count": record.get("equipment_count", 0),
                "fragment_count": record.get("fragment_count", 0),
                "equivalent": calculated.get("equivalent", ""),
                "score": calculated.get("score", ""),
            })
        return rows

    def _build_all_user_record_rows(self) -> List[Dict[str, Any]]:
        """整理全部历史用户记录导出数据。"""
        rows: List[Dict[str, Any]] = []
        for record_date in self.user_data_manager.list_available_dates():
            try:
                rows.extend(self._build_user_record_rows(record_date))
            except ValueError:
                self.logger.warning(f"已跳过日期格式异常的历史记录文件: {record_date}")
        rows.sort(key=lambda item: (item.get("date", ""), self._sort_equipment_key(str(item.get("equipment_id", "")))))
        return rows

    def _build_luck_summary_rows(self) -> List[Dict[str, Any]]:
        """整理欧非汇总导出数据。"""
        result = self.luck_calculator.calculate_today_all_luck()
        rows: List[Dict[str, Any]] = []

        for phase in result.get("phases", []):
            rows.append({
                "scope": "phase",
                "phase_number": phase.get("phase_number", ""),
                "phase_name": phase.get("phase_name", ""),
                "rainbow_count": len(phase.get("rainbow_equipments", [])),
                "gold_count": len(phase.get("gold_equipments", [])),
                "rainbow_total": phase.get("rainbow_total", 0),
                "gold_total": phase.get("gold_total", 0),
                "luck_value": phase.get("luck_value", ""),
                "luck_level": phase.get("luck_level", ""),
                "warnings": "；".join(phase.get("warnings", [])),
            })

        rows.append({
            "scope": "overall",
            "phase_number": "",
            "phase_name": "全期汇总",
            "rainbow_count": "",
            "gold_count": "",
            "rainbow_total": result.get("overall_rainbow_total", 0),
            "gold_total": result.get("overall_gold_total", 0),
            "luck_value": result.get("overall_luck_value", ""),
            "luck_level": result.get("overall_luck_level", ""),
            "warnings": "",
        })
        return rows

    # ══════════════════════════════════════════════════════════════
    #  公开导出接口
    # ══════════════════════════════════════════════════════════════

    def export_equipment_library(self, output_path: Optional[str] = None) -> str:
        """导出装备库。"""
        default_filename = f"equipment_library_{self._timestamp()}.csv"
        return self._export_single_csv(
            output_path,
            default_filename,
            self._build_equipment_library_rows(),
            ["equipment_id", "name", "rarity_id", "rarity_name", "rarity_color", "type", "image_path"],
        )

    def export_research_phases(self, output_path: Optional[str] = None) -> str:
        """导出科研期数表。"""
        default_filename = f"research_phases_{self._timestamp()}.csv"
        return self._export_single_csv(
            output_path,
            default_filename,
            self._build_research_phase_rows(),
            ["phase_number", "name", "equipment_list", "equipment_count", "equipment_details"],
        )

    def export_user_records(self, date_str: Optional[str] = None, output_path: Optional[str] = None) -> str:
        """导出指定日期的用户记录。"""
        target_date = self._normalize_date_string(date_str)
        default_filename = f"today_{target_date.replace('-', '')}.csv"
        return self._export_single_csv(
            output_path,
            default_filename,
            self._build_user_record_rows(target_date),
            ["date", "equipment_id", "equipment_name", "rarity_name", "category", "equipment_count", "fragment_count", "equivalent", "score"],
        )

    def export_all_user_records(self, output_path: Optional[str] = None) -> str:
        """导出全部历史用户记录。"""
        default_filename = f"all_records_{self._date_stamp()}.csv"
        return self._export_single_csv(
            output_path,
            default_filename,
            self._build_all_user_record_rows(),
            ["date", "equipment_id", "equipment_name", "rarity_name", "category", "equipment_count", "fragment_count", "equivalent", "score"],
        )

    def export_luck_summary(self, output_path: Optional[str] = None) -> str:
        """导出今日欧非汇总。"""
        default_filename = f"luck_summary_{self._date_stamp()}.csv"
        return self._export_single_csv(
            output_path,
            default_filename,
            self._build_luck_summary_rows(),
            ["scope", "phase_number", "phase_name", "rainbow_count", "gold_count", "rainbow_total", "gold_total", "luck_value", "luck_level", "warnings"],
        )

    def export_full_report(self, output_dir: Optional[str] = None) -> Dict[str, str]:
        """一次性导出完整报告，包含 CSV 和 Excel。"""
        # 一次导出只取一个基准时间，避免目录与工作簿跨秒不一致。
        base_stamp = self._timestamp()
        if output_dir:
            export_dir = Path(output_dir).expanduser()
            if export_dir.suffix:
                export_dir = export_dir.parent
            # 用户显式指定目录：保留既有语义（允许复用）。
            export_dir.mkdir(parents=True, exist_ok=True)
        else:
            # 默认目录：独占创建新目录，绝不覆盖已有目录/文件/链接/联接。
            export_dir = self._create_unique_report_dir(base_stamp)

        equipment_rows = self._build_equipment_library_rows()
        research_rows = self._build_research_phase_rows()
        today_rows = self._build_user_record_rows(date.today().isoformat())
        all_rows = self._build_all_user_record_rows()
        luck_rows = self._build_luck_summary_rows()

        results: Dict[str, str] = {
            "equipment_library": self._write_csv(
                equipment_rows,
                ["equipment_id", "name", "rarity_id", "rarity_name", "rarity_color", "type", "image_path"],
                export_dir / "equipment_library.csv",
            ),
            "research_phases": self._write_csv(
                research_rows,
                ["phase_number", "name", "equipment_list", "equipment_count", "equipment_details"],
                export_dir / "research_phases.csv",
            ),
            "today_records": self._write_csv(
                today_rows,
                ["date", "equipment_id", "equipment_name", "rarity_name", "category", "equipment_count", "fragment_count", "equivalent", "score"],
                export_dir / f"today_{self._date_stamp()}.csv",
            ),
            "all_records": self._write_csv(
                all_rows,
                ["date", "equipment_id", "equipment_name", "rarity_name", "category", "equipment_count", "fragment_count", "equivalent", "score"],
                export_dir / f"all_records_{self._date_stamp()}.csv",
            ),
            "luck_summary": self._write_csv(
                luck_rows,
                ["scope", "phase_number", "phase_name", "rainbow_count", "gold_count", "rainbow_total", "gold_total", "luck_value", "luck_level", "warnings"],
                export_dir / f"luck_summary_{self._date_stamp()}.csv",
            ),
        }

        workbook_path = export_dir / f"full_report_{base_stamp}.xlsx"
        results["workbook"] = self._write_excel(
            [
                ("Equipment Library", equipment_rows, ["equipment_id", "name", "rarity_id", "rarity_name", "rarity_color", "type", "image_path"]),
                ("Research Phases", research_rows, ["phase_number", "name", "equipment_list", "equipment_count", "equipment_details"]),
                ("Today Records", today_rows, ["date", "equipment_id", "equipment_name", "rarity_name", "category", "equipment_count", "fragment_count", "equivalent", "score"]),
                ("All Records", all_rows, ["date", "equipment_id", "equipment_name", "rarity_name", "category", "equipment_count", "fragment_count", "equivalent", "score"]),
                ("Luck Summary", luck_rows, ["scope", "phase_number", "phase_name", "rainbow_count", "gold_count", "rainbow_total", "gold_total", "luck_value", "luck_level", "warnings"]),
            ],
            workbook_path,
        )
        # 仅在默认导出目录写清单：标志报告完整生成，供后续清理校验归属。
        # 用户自选目录不参与自动清理，避免向其写入额外隐藏文件。
        # 清单只记录本次成功生成的六个文件，不认领目录中其它内容。
        if not output_dir:
            generated_paths = [Path(results[key]) for key in (
                "equipment_library", "research_phases", "today_records",
                "all_records", "luck_summary", "workbook",
            )]
            results["manifest"] = str(self._write_report_manifest(export_dir, generated_paths))
        results["output_dir"] = str(export_dir)
        return results


    # ══════════════════════════════════════════════════════════════
    #  缓存清理（只管理本程序自己生成的导出产物）
    # ══════════════════════════════════════════════════════════════

    @staticmethod
    def _match_generated_stamp(match: "re.Match[str]") -> Optional[datetime]:
        """把正则命中的日期/时间片段解析成 datetime。

        输入:
            match: 由 _GENERATED_CSV_RULES 命中的 Match（2 组=日期时间，1 组=日期）。

        输出:
            解析成功返回 datetime；日期或时间非法（如 99999999）返回 None。

        使用示例:
            命中 "today_20261211.csv" 时返回 2026-12-11 00:00:00。
        """
        groups = match.groups()
        raw = "".join(groups)
        fmt = "%Y%m%d%H%M%S" if len(groups) == 2 else "%Y%m%d"
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            return None

    def _parse_report_dir_name(self, name: str) -> Optional[Tuple[datetime, int]]:
        """解析 full_report 目录名，返回 (基准时间, 冲突序号)。

        `full_report_YYYYMMDD_HHMMSS` 的序号为 0；
        冲突时生成的 `full_report_YYYYMMDD_HHMMSS_{seq}` 返回对应 seq。
        日期/时间非法（如 20261399）返回 None。
        """
        match = self._GENERATED_REPORT_DIR_RE.fullmatch(name)
        if not match:
            return None
        date_part, time_part, seq_part = match.groups()
        try:
            stamp = datetime.strptime(date_part + time_part, "%Y%m%d%H%M%S")
        except ValueError:
            return None
        seq = int(seq_part) if seq_part else 0
        return stamp, seq

    def _create_unique_report_dir(self, base_stamp: str) -> Path:
        """在默认导出目录中独占创建一个新的 full_report 目录。

        同一基准时间若已被占用（目录/文件/链接/联接），自动追加 _1、_2 … 序号，
        通过 mkdir(exist_ok=False) 原子保证绝不复用、绝不覆盖已有内容。
        """
        self.export_dir.mkdir(parents=True, exist_ok=True)
        for seq in range(0, 1000):
            name = f"full_report_{base_stamp}" if seq == 0 else f"full_report_{base_stamp}_{seq}"
            candidate = self.export_dir / name
            try:
                candidate.mkdir(parents=False, exist_ok=False)
                return candidate
            except FileExistsError:
                continue
        raise FileExistsError(f"无法为报告分配唯一目录: full_report_{base_stamp}")

    @staticmethod
    def _is_link_or_junction(path: Path) -> bool:
        """判断路径是否为符号链接或 Windows 目录联接（junction）。

        软链接/联接可能指向目录外部，清理时一律跳过，绝不跟随删除目标内容。
        无法判定时按“是链接”保守处理。
        """
        try:
            if path.is_symlink():
                return True
        except OSError:
            return True
        isjunction = getattr(os.path, "isjunction", None)
        if isjunction is not None:
            try:
                if isjunction(path):
                    return True
            except OSError:
                return True
        return False

    @staticmethod
    def _matches_csv_header(file_path: Path, expected_header: str) -> bool:
        """只读首行并比对表头签名；读取失败或表头不符一律视为非本程序产物。"""
        try:
            with open(file_path, "r", encoding="utf-8-sig", newline="") as handle:
                first_line = handle.readline().strip()
        except (OSError, UnicodeError):
            return False
        return first_line == expected_header

    @staticmethod
    def _sha256_file(file_path: Path) -> str:
        """计算文件 SHA256，用于确认清理前内容未被用户改动。"""
        digest = hashlib.sha256()
        with open(file_path, "rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _write_report_manifest(
        self,
        report_dir: Path,
        file_paths: Optional[Sequence[Path]] = None,
    ) -> Path:
        """为完整报告目录写入可校验清单（文件名 -> SHA256）。

        清单最后写入，表示报告已完整生成。清理逻辑只删除清单存在、
        文件集合一致且摘要全部匹配的目录；任何被用户改动或补删文件的
        目录都会被保守保留。

        参数:
            report_dir: 报告目录。
            file_paths: 本次成功生成的六个文件路径；传入时清单只记录这些文件，
                        绝不认领目录中其它文件。为 None 时（仅测试辅助）扫描目录。
        """
        files: Dict[str, str] = {}
        if file_paths is None:
            candidates = sorted(
                (p for p in report_dir.iterdir() if p.is_file()),
                key=lambda p: p.name,
            )
        else:
            candidates = list(file_paths)
        for child in candidates:
            if child.name == self.MANIFEST_NAME:
                continue
            files[child.name] = self._sha256_file(child)

        manifest = {
            "schema": self.MANIFEST_SCHEMA,
            "kind": "full_report",
            "files": files,
        }
        manifest_path = report_dir / self.MANIFEST_NAME
        temp_path = report_dir / (self.MANIFEST_NAME + ".tmp")
        temp_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp_path, manifest_path)
        return manifest_path

    # ── 单独 CSV 归属清单 ──

    @property
    def _csv_manifest_path(self) -> Path:
        return self.export_dir / self.CSV_MANIFEST_NAME

    def _load_csv_manifest(self) -> Dict[str, str]:
        """读取单 CSV 归属清单；损坏或不存在时返回空映射。"""
        path = self._csv_manifest_path
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            return {}
        files = data.get("files") if isinstance(data, dict) else None
        if not isinstance(files, dict):
            return {}
        return {name: digest for name, digest in files.items() if isinstance(name, str) and isinstance(digest, str)}

    def _save_csv_manifest(self, files: Dict[str, str]) -> None:
        """原子写回单 CSV 归属清单。"""
        self.export_dir.mkdir(parents=True, exist_ok=True)
        path = self._csv_manifest_path
        temp_path = self.export_dir / (self.CSV_MANIFEST_NAME + ".tmp")
        payload = {"schema": self.MANIFEST_SCHEMA, "kind": "single_csv", "files": files}
        temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp_path, path)

    def _record_csv_export(self, filename: str, file_path: Path) -> None:
        """记录一次默认目录单 CSV 导出的文件名与摘要。"""
        files = self._load_csv_manifest()
        files[filename] = self._sha256_file(file_path)
        self._save_csv_manifest(files)

    def _prepare_default_csv_target(self, default_filename: str) -> Path:
        """默认目录单 CSV 写入前校验：同名文件只能覆盖“程序自己且未改动”的文件。"""
        target = self.export_dir / default_filename
        if self._is_link_or_junction(target):
            raise FileExistsError(f"目标已存在链接/联接，拒绝覆盖: {target}")
        if target.exists():
            recorded = self._load_csv_manifest().get(default_filename)
            is_ours = (
                target.is_file()
                and recorded is not None
                and self._sha256_file(target) == recorded
            )
            if not is_ours:
                raise FileExistsError(f"目标已存在且无法确认是程序导出，拒绝覆盖: {target}")
        return target

    def _export_single_csv(
        self,
        output_path: Optional[str],
        default_filename: str,
        rows: Sequence[Dict[str, Any]],
        fieldnames: Sequence[str],
    ) -> str:
        """统一的单 CSV 导出：默认目录走归属校验，用户自选路径保持既有语义。"""
        if output_path:
            file_path = self._resolve_file_path(output_path, default_filename)
            return self._write_csv(rows, fieldnames, file_path)
        file_path = self._prepare_default_csv_target(default_filename)
        result = self._write_csv(rows, fieldnames, file_path)
        self._record_csv_export(default_filename, Path(result))
        return result

    def _is_generated_report_dir(self, path: Path) -> bool:
        """判断 full_report 目录是否“由本程序完整生成且未被改动”。

        仅当同时满足以下条件才返回 True（否则保守保留）：
            1. 目录存在本程序写入的清单 `.export_manifest.json`；
            2. 清单 schema/kind 正确，且包含完整报告六类角色：
               equipment_library.csv、research_phases.csv、
               today_*.csv、all_records_*.csv、luck_summary_*.csv、
               full_report_*.xlsx；
            3. 目录实际文件集合与清单完全一致（无多余/缺失）；
            4. 每个文件 SHA256 与清单一致（未被用户改动）；
            5. 目录内没有软链接/目录联接。

        空目录、只有 Excel、残缺报告、含额外文件、旧版无清单目录，
        以及被用户修改过的目录都会返回 False（保留）。
        """
        if self._is_link_or_junction(path):
            return False

        parsed = self._parse_report_dir_name(path.name)
        if parsed is None:
            return False
        expected_workbook = f"full_report_{parsed[0].strftime('%Y%m%d_%H%M%S')}.xlsx"

        manifest_path = path / self.MANIFEST_NAME
        if self._is_link_or_junction(manifest_path) or not manifest_path.is_file():
            return False
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            return False
        if not isinstance(manifest, dict):
            return False
        if manifest.get("schema") != self.MANIFEST_SCHEMA or manifest.get("kind") != "full_report":
            return False
        files = manifest.get("files")
        if not isinstance(files, dict) or not files:
            return False

        names = set(files.keys())
        if "equipment_library.csv" not in names or "research_phases.csv" not in names:
            return False
        role_counts = {"today": 0, "all_records": 0, "luck_summary": 0, "workbook": 0}
        for name in names:
            if name in {"equipment_library.csv", "research_phases.csv"}:
                continue
            if re.fullmatch(r"today_\d{8}\.csv", name):
                role_counts["today"] += 1
            elif re.fullmatch(r"all_records_\d{8}\.csv", name):
                role_counts["all_records"] += 1
            elif re.fullmatch(r"luck_summary_\d{8}\.csv", name):
                role_counts["luck_summary"] += 1
            elif name == expected_workbook:
                role_counts["workbook"] += 1
            else:
                return False
        if any(count != 1 for count in role_counts.values()):
            return False

        try:
            actual_names = set()
            for child in path.iterdir():
                if self._is_link_or_junction(child) or not child.is_file():
                    return False
                actual_names.add(child.name)
        except OSError:
            return False
        if actual_names != names | {self.MANIFEST_NAME}:
            return False

        for name, expected_hash in files.items():
            if not isinstance(expected_hash, str):
                return False
            try:
                if self._sha256_file(path / name) != expected_hash:
                    return False
            except OSError:
                return False
        return True

    def cleanup_exports(
        self,
        max_single_csv: int = 10,
        max_full_reports: int = 5,
        protect_path: Optional[str] = None,
    ) -> int:
        """清理 data/exports/ 中由本程序生成的历史导出产物。

        安全约定:
            - max_single_csv / max_full_reports 必须 >= 0，负数抛 ValueError。
            - 0 表示该类产物的保留上限为 0；但 protect_path 仍受保护。
            - 单 CSV 必须同时满足命名规则、日期合法、表头签名匹配，
              且在 `.export_csv_manifest.json` 中登记且 SHA256 与记录一致；
              无凭据、被编辑、凭据损坏或私人同名文件一律保留。
            - full_report 目录必须带 `.export_manifest.json`，六类文件齐全、
              文件集合一致、摘要全部匹配且无链接/联接。
            - 软链接、Windows 目录联接、含额外文件的目录、名称相近的
              用户文件一律保留。
            - protect_path（刚导出成功的文件/目录）永不被本次清理删除，
              需要腾出名额时改为淘汰更旧的其它合法产物，保证保留上限。

        输入:
            max_single_csv: 每种单独 CSV 保留的最近数量，默认 10。
            max_full_reports: full_report 目录保留的最近数量，默认 5。
            protect_path: 本次刚导出成功、必须保留的路径；默认 None。

        输出:
            int: 实际删除的文件/目录数量。

        使用示例:
            removed = export_manager.cleanup_exports(
                max_single_csv=5, max_full_reports=3,
                protect_path=just_exported_path,
            )
        """
        if max_single_csv < 0:
            raise ValueError("max_single_csv 不能为负数")
        if max_full_reports < 0:
            raise ValueError("max_full_reports 不能为负数")
        if not self.export_dir.exists():
            return 0

        protected_resolved: Optional[Path] = None
        if protect_path:
            try:
                protected_resolved = Path(protect_path).resolve()
            except OSError:
                protected_resolved = None

        def _is_protected(path: Path) -> bool:
            """刚导出的路径不能被本次清理删除。"""
            if protected_resolved is None:
                return False
            try:
                return path.resolve() == protected_resolved
            except OSError:
                return False

        try:
            children = list(self.export_dir.iterdir())
        except OSError as exc:
            self.logger.warning(f"扫描导出目录失败: {exc}")
            return 0

        removed = 0

        # ── 1. full_report 目录：严格命名 + 内容白名单 ──
        report_entries: List[Tuple[datetime, int, Path]] = []
        for child in children:
            if self._is_link_or_junction(child) or not child.is_dir():
                continue
            parsed = self._parse_report_dir_name(child.name)
            if parsed is None:
                continue
            if not self._is_generated_report_dir(child):
                continue
            report_entries.append((parsed[0], parsed[1], child))

        report_entries.sort(key=lambda item: (item[0], item[1], item[2].name))
        report_overflow = len(report_entries) - max_full_reports
        if report_overflow > 0:
            removed_dirs = 0
            # 从最旧往新删除；跳过刚导出的目录，改删更旧的其它合法目录。
            for _, _, old_dir in report_entries:
                if removed_dirs >= report_overflow:
                    break
                if _is_protected(old_dir):
                    continue
                try:
                    shutil.rmtree(old_dir)
                    removed_dirs += 1
                    removed += 1
                    self.logger.info(f"已清理过期导出目录: {old_dir.name}")
                except OSError as exc:
                    self.logger.warning(f"清理导出目录失败 {old_dir.name}: {exc}")

        # ── 2. 单独 CSV：按类别各自保留最近 max_single_csv 个 ──
        csv_manifest = self._load_csv_manifest()
        csv_manifest_changed = False
        for _, rule, expected_header in self._GENERATED_CSV_RULES:
            csv_entries: List[Tuple[datetime, Path]] = []
            for child in children:
                if self._is_link_or_junction(child) or not child.is_file():
                    continue
                csv_match = rule.fullmatch(child.name)
                if not csv_match:
                    continue
                stamp = self._match_generated_stamp(csv_match)
                if stamp is None:
                    continue
                # 必须存在程序归属凭据且摘要一致，否则视为私人/被改动文件保留。
                recorded = csv_manifest.get(child.name)
                if recorded is None:
                    continue
                try:
                    if self._sha256_file(child) != recorded:
                        continue
                except OSError:
                    continue
                if not self._matches_csv_header(child, expected_header):
                    continue
                csv_entries.append((stamp, child))

            csv_entries.sort(key=lambda item: (item[0], item[1].name))
            csv_overflow = len(csv_entries) - max_single_csv
            if csv_overflow <= 0:
                continue
            removed_files = 0
            # 从最旧往新删除；跳过刚导出的文件，改删更旧的其它合法文件。
            for _, old_file in csv_entries:
                if removed_files >= csv_overflow:
                    break
                if _is_protected(old_file):
                    continue
                try:
                    old_file.unlink()
                    removed_files += 1
                    removed += 1
                    csv_manifest.pop(old_file.name, None)
                    csv_manifest_changed = True
                    self.logger.info(f"已清理过期导出文件: {old_file.name}")
                except OSError as exc:
                    self.logger.warning(f"清理导出文件失败 {old_file.name}: {exc}")

        if csv_manifest_changed:
            # 顺便清理清单中已不存在的条目，再原子写回。
            csv_manifest = {
                name: digest
                for name, digest in csv_manifest.items()
                if (self.export_dir / name).is_file()
            }
            self._save_csv_manifest(csv_manifest)

        return removed


# ──────────────────────────────────────────────────────────────
#  全局访问函数
# ──────────────────────────────────────────────────────────────

_instance_cache: Optional[ExportManager] = None


def get_export_manager() -> ExportManager:
    """获取全局唯一的 ExportManager 实例。"""
    global _instance_cache
    if _instance_cache is None:
        _instance_cache = ExportManager()
    return _instance_cache
