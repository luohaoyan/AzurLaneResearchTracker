#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
╔══════════════════════════════════════════════════════════════════╗
║            📋 用户数据管理器 (UserDataManager)                    ║
║                                                                  ║
║   【一句话解释】管理用户每日的装备数量 & 碎片数量记录。           ║
║   每天一个 CSV 文件，修改只对当天文件进行，隔天自动新建。        ║
║                                                                  ║
║   【类比理解】                                                    ║
║   用户数据管理器 = "科研进度日记本"                               ║
║   每天一页，记录当天每种装备有多少件、多少碎片。                  ║
║   想翻看过去某天？直接翻到那一页。想统计趋势？把所有页汇总。     ║
║                                                                  ║
║   【目录结构】                                                    ║
║   data/user_records/                                             ║
║       ├── 2026-07-06.csv    ← 已归档，不再修改                    ║
║       ├── 2026-07-07.csv    ← 今天的记录（可修改）                ║
║       └── 2026-07-08.csv    ← 还没到呢                            ║
║                                                                  ║
║   【CSV 格式】equipment_id, equipment_count, fragment_count       ║
║   示例: S1-001,2,30  → 第1期第1件装备，拥有2件成品+30碎片        ║
╚══════════════════════════════════════════════════════════════════╝
"""
import csv
import os
from datetime import date, datetime
from pathlib import Path
from threading import local
from typing import Any, Dict, List, Optional
from uuid import uuid4

from ..data.equipment_identity import (
    EquipmentBindingError, commit_history_write, history_write_lock, prepare_history_write,
    verify_equipment_binding,
)
from ..utils.logger import get_logger
from ..utils.path_manager import PathManager


class RecordConflictError(ValueError):
    """人工修改所依据的原记录已经变化。"""


class UserDataManager:
    """📋 用户数据管理器 — 管理 data/user_records/ 下的每日 CSV"""
    _instance = None

    # ── CSV 字段名 ──
    FIELDNAMES = ["equipment_id", "equipment_count", "fragment_count"]

    def __new__(cls, *args, **kwargs):
        """单例模式：全局唯一实例（每个人的日记本只有一本）"""
        if not cls._instance:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if hasattr(self, "_initialized"):
            return
        self.logger = get_logger()
        self._save_status = local()
        # ── 用户数据根目录: data/user_records/ ──
        self._records_dir = PathManager.get_data_dir() / "user_records"
        self._initialized = True

    # ──────────────────────────────────────────────────────────────
    #  内部方法 — 目录 & 文件管理
    # ──────────────────────────────────────────────────────────────

    def _get_filepath(self, target_date: Optional[str] = None) -> str:
        """【内部】根据日期获取对应的 CSV 文件路径
        
        Args:
            target_date: 日期字符串 "YYYY-MM-DD"，不传则使用今天
        
        Returns:
            完整文件路径，如 "data/user_records/2026-07-07.csv"
        """
        date_str = target_date if target_date else self._today_str()
        return os.path.join(str(self._records_dir), f"{date_str}.csv")

    @staticmethod
    def _today_str() -> str:
        """【内部】获取今天的日期字符串 "YYYY-MM-DD" """
        return date.today().isoformat()

    # ──────────────────────────────────────────────────────────────
    #  读取方法
    # ──────────────────────────────────────────────────────────────

    def get_today_data(self) -> Dict[str, Dict[str, int]]:
        """📖 读取今天的装备数据记录
        
        Returns:
            {
                "S1-001": {"equipment_count": 2, "fragment_count": 30},
                "S1-002": {"equipment_count": 1, "fragment_count": 15},
                ...
            }
            如果今天还没有记录文件，返回空字典 {}
        """
        return self.get_data_by_date(self._today_str())

    def get_today_or_latest_data(self) -> tuple[str, Dict[str, Dict[str, int]]]:
        """📖 优先读取今天记录，今天为空时回退到最近一份可用记录

        Returns:
            (date_str, data)，其中 date_str 是实际采用的数据日期。
            例如今天是 2026-07-12，但只有 2026-07-11.csv 有记录，
            则返回 ("2026-07-11", {...})，避免 GUI 跨天后突然显示全 0。
        """
        today = self._today_str()
        today_data = self.get_data_by_date(today)
        if today_data:
            return today, today_data
        latest_date = self.get_latest_record_date()
        if latest_date is None:
            return today, {}
        return latest_date, self.get_data_by_date(latest_date)

    def get_data_by_date(self, target_date: str) -> Dict[str, Dict[str, int]]:
        """📖 读取指定日期的装备数据记录
        
        Args:
            target_date: 日期字符串 "YYYY-MM-DD"
        
        Returns:
            同 get_today_data() 格式。文件不存在或为空则返回 {}
        """
        filepath = self._get_filepath(target_date)
        if not os.path.exists(filepath):
            return {}
        try:
            result: Dict[str, Dict[str, int]] = {}
            with open(filepath, "r", encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    eq_id = row.get("equipment_id", "").strip()
                    if not eq_id:
                        continue
                    result[eq_id] = {
                        "equipment_count": int(row.get("equipment_count", 0)),
                        "fragment_count": int(row.get("fragment_count", 0)),
                    }
            return result
        except Exception as e:
            self.logger.error(f"读取用户数据失败 ({target_date}): {e}")
            return {}

    def get_latest_record_date(self) -> Optional[str]:
        """📅 获取“今天之前”最近一份包含记录的用户数据日期

        仅在“今天缺失或为空”时用于跨天回退，因此会：
        - 只向过去查找（跳过今天及未来日期）
        - 跳过无效文件名（不是合法的 YYYY-MM-DD）
        - 跳过空表（只有表头、没有数据行的 CSV）

        Returns:
            日期字符串；如果没有可用的过去记录则返回 None。
        """
        today_obj = datetime.strptime(self._today_str(), "%Y-%m-%d").date()
        for date_str in reversed(self.list_available_dates()):
            # ① 跳过无效文件名（非合法 YYYY-MM-DD 日期）
            try:
                record_date = datetime.strptime(date_str, "%Y-%m-%d").date()
            except (ValueError, TypeError):
                continue
            # strptime 允许省略前导零，但只有标准日期的文件名顺序才等于时间顺序。
            if record_date.isoformat() != date_str or record_date >= today_obj:
                continue
            # ③ 跳过空表；取最近一份非空记录
            if self.get_data_by_date(date_str):
                return date_str
        return None

    def get_history(self, equipment_id: str) -> List[Dict[str, Any]]:
        """📊 获取某件装备的历史数据（遍历所有日期文件，按时间排序）
        
        Args:
            equipment_id: 装备 ID，如 "S1-001"
        
        Returns:
            [
                {"date": "2026-07-06", "equipment_count": 1, "fragment_count": 20},
                {"date": "2026-07-07", "equipment_count": 2, "fragment_count": 30},
                ...
            ]
            按日期升序排列（旧 → 新）
        """
        eq_id = str(equipment_id).strip()
        history: List[Dict[str, Any]] = []

        # 列出 user_records 目录下所有 CSV 文件
        if not os.path.exists(str(self._records_dir)):
            return history
        for filename in os.listdir(str(self._records_dir)):
            if not filename.endswith(".csv"):
                continue
            date_str = filename[:-4]  # 去掉 .csv 后缀 → "2026-07-07"
            filepath = os.path.join(str(self._records_dir), filename)
            try:
                with open(filepath, "r", encoding="utf-8-sig") as f:
                    for row in csv.DictReader(f):
                        if row.get("equipment_id", "").strip() == eq_id:
                            history.append({
                                "date": date_str,
                                "equipment_count": int(row.get("equipment_count", 0)),
                                "fragment_count": int(row.get("fragment_count", 0)),
                            })
                            break  # 每天只取第一条匹配
            except Exception as e:
                self.logger.warning(f"读取历史文件失败 ({filename}): {e}")

        # 按日期升序排序（旧在前，新在后）
        history.sort(key=lambda x: x["date"])
        return history

    def get_all_history(self) -> Dict[str, Dict[str, Dict[str, int]]]:
        """📊 获取全部装备的完整历史数据
        
        Returns:
            {
                "2026-07-06": {"S1-001": {"equipment_count": 1, "fragment_count": 20}, ...},
                "2026-07-07": {"S1-001": {"equipment_count": 2, "fragment_count": 30}, ...},
            }
            按日期键排序
        """
        result: Dict[str, Dict[str, Dict[str, int]]] = {}
        if not os.path.exists(str(self._records_dir)):
            return result
        for filename in sorted(os.listdir(str(self._records_dir))):
            if not filename.endswith(".csv"):
                continue
            date_str = filename[:-4]
            result[date_str] = self.get_data_by_date(date_str)
        return result

    def list_available_dates(self) -> List[str]:
        """📅 列出所有有记录的日期（按日期升序排列）
        
        Returns:
            ["2026-07-06", "2026-07-07", ...]
        """
        dates: List[str] = []
        if not os.path.exists(str(self._records_dir)):
            return dates
        for filename in os.listdir(str(self._records_dir)):
            if filename.endswith(".csv"):
                dates.append(filename[:-4])
        dates.sort()
        return dates

    # ──────────────────────────────────────────────────────────────
    #  写入方法
    # ──────────────────────────────────────────────────────────────

    @classmethod
    def _read_for_write(cls, path: Path) -> Dict[str, Dict[str, int]]:
        """写入时必须读到完整表格，禁止用只读查询的空字典兜底。"""
        records = {}
        with open(path, "r", newline="", encoding="utf-8-sig") as stream:
            reader = csv.DictReader(stream, strict=True)
            if sorted(reader.fieldnames or []) != sorted(cls.FIELDNAMES):
                raise ValueError("历史表头异常")
            for row in reader:
                if None in row or None in row.values():
                    raise ValueError("历史记录字段不完整")
                eid = row["equipment_id"].strip()
                if not eid or "\x00" in eid or eid in records:
                    raise ValueError("历史记录编号异常或重复")
                counts = {key: int(row[key]) for key in ("equipment_count", "fragment_count")}
                if min(counts.values()) < 0:
                    raise ValueError("历史数量异常")
                records[eid] = counts
        return records

    def _save_change(self, equipment_id: str, counts: Optional[Dict[str, int]],
                     target_date: Optional[str], expected_name: Optional[str] = None,
                     expected_record: Optional[Dict[str, int]] = None) -> bool:
        """counts 为 None 表示删除。只有确认日期文件不存在时才从空表开始。"""
        day = target_date or self._today_str()
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError("记录日期应为 YYYY-MM-DD")
        target = Path(self._get_filepath(day))
        data_dir = target.parent.parent
        with history_write_lock(data_dir):
            if expected_name is not None:
                verify_equipment_binding(data_dir, equipment_id, expected_name)
            return self._save_locked(target, equipment_id, counts, expected_record)

    def _save_locked(self, target: Path, equipment_id: str, counts: Optional[Dict[str, int]],
                     expected_record: Optional[Dict[str, int]]) -> bool:
        """持锁后再读取档案，避免以另一进程提交前的旧快照覆盖新记录。"""
        populated = prepare_history_write(target.parent.parent)
        try:
            target.lstat()
        except FileNotFoundError:
            if target in populated or counts is None:
                return False
            records = {}
        else:
            records = self._read_for_write(target)
            if bool(records) != (target in populated):
                raise ValueError("预检后历史内容发生变化，请重新核对")
        if expected_record is not None and records.get(equipment_id, {}) != expected_record:
            raise RecordConflictError(f"{target.stem} 的该装备记录已变化，未覆盖，请刷新后重试")
        if counts is None:
            if equipment_id not in records:
                return False
            del records[equipment_id]
        else:
            records[equipment_id] = counts

        staged = target.with_name(f".history-{uuid4().hex}.tmp")
        temp_stream = open(staged, "x", newline="", encoding="utf-8-sig")
        try:
            with temp_stream as stream:
                writer = csv.DictWriter(stream, fieldnames=self.FIELDNAMES)
                writer.writeheader()
                for eid, values in records.items():
                    writer.writerow({"equipment_id": eid, **values})
                stream.flush()
                os.fsync(stream.fileno())
            if self._read_for_write(staged) != records:
                raise ValueError("历史临时文件回读不一致")
            cleaned = commit_history_write(staged, target, last_delete=not records and populated == {target})
        except Exception:
            staged.unlink(missing_ok=True)
            raise
        if not cleaned:
            self.logger.warning("历史已保存，但未完成标记未清除，请核对记录后再恢复写入")
        return True

    @property
    def last_save_error(self) -> str:
        """当前线程最近一次 update_record 的失败提示。"""
        return getattr(self._save_status, "error", "")

    def update_record(self, equipment_id: str, equipment_count: int, fragment_count: int,
                      target_date: Optional[str] = None, *, expected_name: Optional[str] = None,
                      expected_record: Optional[Dict[str, int]] = None) -> bool:
        """✏️ 更新单件装备的拥有数量 & 碎片数量（只修改当天文件）
        
        Args:
            equipment_id: 装备 ID，如 "S1-001"
            equipment_count: 拥有该装备的件数
            fragment_count: 拥有的该装备碎片数
            target_date: 指定日期（不传则默认今天）
            expected_name: 人工录入必须传入选择时的原名；历史恢复可省略。
            expected_record: None 不比较原值；空字典要求缺行；非空字典要求两项数量完全一致。
        
        Returns:
            True 表示写入成功，False 表示失败
        """
        self._save_status.error = "装备编号或数量无效"
        eq_id = str(equipment_id).strip()
        if not eq_id:
            self.logger.warning("装备 ID 不能为空")
            return False
        try:
            counts = int(equipment_count), int(fragment_count)
            if min(counts) < 0 or "\x00" in eq_id:
                return False
            saved = self._save_change(eq_id, {
                "equipment_count": counts[0],
                "fragment_count": counts[1],
            }, target_date, expected_name, expected_record)
            self._save_status.error = "" if saved else "历史记录发生变化，请重新核对"
            return saved
        except (BlockingIOError, EquipmentBindingError, RecordConflictError) as exc:
            self._save_status.error = str(exc)
            self.logger.error(f"更新记录被拒绝 ({eq_id}): {exc}")
            return False
        except Exception as e:
            self._save_status.error = "用户记录写入失败，请检查历史档案、文件权限和日志"
            self.logger.error(f"更新记录失败 ({eq_id}): {e}")
            return False

    def update_batch(self, records: Dict[str, Dict[str, int]],
                     target_date: Optional[str] = None, *,
                     expected_names: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """📦 批量更新多件装备的记录
        
        Args:
            records: {
                "S1-001": {"equipment_count": 2, "fragment_count": 30},
                "S1-002": {"equipment_count": 1, "fragment_count": 15},
            }
            target_date: 指定日期（不传则默认今天）
            expected_names: 录入时的编号与名称快照。提供后缺少名称的条目也必须拒绝。
        
        Returns:
            {"total": 总数, "success": 成功数, "failed": 失败数, "failed_ids": [...]}
        """
        total = len(records)
        success = 0
        failed = 0
        failed_ids: List[str] = []
        errors = {}

        for eq_id, data in records.items():
            if self.update_record(
                eq_id,
                data.get("equipment_count", 0),
                data.get("fragment_count", 0),
                target_date,
                expected_name=None if expected_names is None else (expected_names.get(eq_id) or ""),
            ):
                success += 1
            else:
                failed += 1
                failed_ids.append(eq_id)
                errors[eq_id] = self.last_save_error

        return {
            "total": total,
            "success": success,
            "failed": failed,
            "failed_ids": failed_ids,
            **({"errors": errors} if expected_names is not None else {}),
        }

    def delete_record(self, equipment_id: str, target_date: Optional[str] = None) -> bool:
        """🗑️ 从当日记录中删除某件装备（不是删除历史文件，而是把这条装备从今日CSV中移除）
        
        Args:
            equipment_id: 装备 ID
            target_date: 指定日期（不传则默认今天）
        
        Returns:
            True 表示确实删除了记录，False 表示记录不存在或删除失败
        """
        eq_id = str(equipment_id).strip()
        if not eq_id:
            self.logger.warning("装备 ID 不能为空")
            return False

        try:
            return self._save_change(eq_id, None, target_date)
        except Exception as e:
            self.logger.error(f"删除记录失败 ({eq_id}): {e}")
            return False


# ──────────────────────────────────────────────────────────────
#  全局访问函数
# ──────────────────────────────────────────────────────────────

_instance_cache: Optional[UserDataManager] = None


def get_user_data_manager() -> UserDataManager:
    """获取全局唯一的 UserDataManager 实例"""
    global _instance_cache
    if _instance_cache is None:
        _instance_cache = UserDataManager()
    return _instance_cache
