#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
╔══════════════════════════════════════════════════════════════════╗
║   🧪 用户快照跨天回退测试 (test_user_snapshot_fallback.py)        ║
║                                                                  ║
║  【测试目标】验证 UserDataManager.get_today_or_latest_data 的语义：║
║   今天有非空记录 → 用今天；今天缺失/空表 → 向过去查找最近非空记录；║
║   跳过无效文件名、未来日期、空表；全无数据 → 返回(今天, {})。      ║
║  【类比理解】像自动翻到“最近真正写过字的日记页”，但绝不篡改旧页。 ║
║  【数据流说明】临时 user_records 目录 → UserDataManager → 断言。   ║
╚══════════════════════════════════════════════════════════════════╝
"""
from __future__ import annotations

# ============================================================
# 📦 第一部分：导入依赖
# ============================================================

import csv
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

from core.calculation.user_data_manager import UserDataManager
from core.utils.path_manager import PathManager

# 固定的“今天”，让跨天测试不受机器真实日期影响（可复现）
TODAY = "2026-07-12"

# CSV 表头，与 UserDataManager.FIELDNAMES 保持一致
HEADER = ["equipment_id", "equipment_count", "fragment_count"]


# ============================================================
# 🧩 第二部分：辅助函数 & pytest fixtures
# ============================================================

def _write_csv(rec_dir: Path, filename: str, rows: List[List[object]]) -> Path:
    """在隔离目录里写入一份 CSV；rows 为空则等价于“空表”（只有表头）。"""
    filepath = rec_dir / filename
    with open(filepath, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(HEADER)
        for row in rows:
            writer.writerow(row)
    return filepath


def _write_day(rec_dir: Path, date_str: str, mapping: Dict[str, Tuple[int, int]]) -> Path:
    """按 {装备ID: (件数, 碎片)} 写入某一天的 CSV（date_str 即文件名主干）。"""
    rows: List[List[object]] = [
        [eq_id, counts[0], counts[1]] for eq_id, counts in mapping.items()
    ]
    return _write_csv(rec_dir, f"{date_str}.csv", rows)


@pytest.fixture()
def isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Tuple[UserDataManager, Path]:
    """把 UserDataManager 指向临时目录并固定“今天”，避免污染真实用户数据。"""
    # 只读初始化不再创建历史目录，存量档案由夹具准备。
    monkeypatch.setattr(PathManager, "_project_root", tmp_path)
    monkeypatch.setattr(UserDataManager, "_instance", None)
    monkeypatch.setattr(UserDataManager, "_today_str", staticmethod(lambda: TODAY))
    manager = UserDataManager()
    manager._records_dir.mkdir()
    return manager, manager._records_dir


# ============================================================
# 🧪 第三部分：测试用例
# ============================================================

def test_today_has_records_returns_today(isolated) -> None:
    """今天有非空记录时，应直接返回今天的数据。"""
    manager, rec_dir = isolated
    _write_day(rec_dir, TODAY, {"S1-001": (2, 30)})

    record_date, data = manager.get_today_or_latest_data()

    assert record_date == TODAY
    assert data == {"S1-001": {"equipment_count": 2, "fragment_count": 30}}


def test_today_missing_falls_back_to_latest_past(isolated) -> None:
    """今天缺失时，应回退到最近一份有数据的过去记录。"""
    manager, rec_dir = isolated
    _write_day(rec_dir, "2026-07-10", {"S1-001": (1, 10)})
    _write_day(rec_dir, "2026-07-11", {"S1-002": (3, 45)})

    record_date, data = manager.get_today_or_latest_data()

    assert record_date == "2026-07-11"
    assert data == {"S1-002": {"equipment_count": 3, "fragment_count": 45}}


def test_today_empty_table_falls_back(isolated) -> None:
    """今天文件只有表头（空表）时，应视为“空”并回退到过去记录。"""
    manager, rec_dir = isolated
    _write_csv(rec_dir, f"{TODAY}.csv", [])  # 只有表头
    _write_day(rec_dir, "2026-07-11", {"S1-001": (2, 30)})

    record_date, data = manager.get_today_or_latest_data()

    assert record_date == "2026-07-11"
    assert data == {"S1-001": {"equipment_count": 2, "fragment_count": 30}}


def test_today_explicit_zero_not_missing(isolated) -> None:
    """今天显式写入零值（0 件 0 碎片）属于“有记录”，不能当作缺失回退。"""
    manager, rec_dir = isolated
    _write_day(rec_dir, TODAY, {"S1-001": (0, 0)})        # 显式零值
    _write_day(rec_dir, "2026-07-11", {"S1-001": (5, 100)})

    record_date, data = manager.get_today_or_latest_data()

    assert record_date == TODAY
    assert data == {"S1-001": {"equipment_count": 0, "fragment_count": 0}}


def test_skip_future_dates(isolated) -> None:
    """回退只向过去查找，未来日期的记录必须被跳过。"""
    manager, rec_dir = isolated
    _write_day(rec_dir, "2026-07-20", {"S1-001": (9, 900)})  # 未来日期
    _write_day(rec_dir, "2026-07-11", {"S1-002": (1, 5)})

    record_date, data = manager.get_today_or_latest_data()

    assert record_date == "2026-07-11"
    assert data == {"S1-002": {"equipment_count": 1, "fragment_count": 5}}
    assert manager.get_latest_record_date() == "2026-07-11"


def test_skip_invalid_filenames(isolated) -> None:
    """无效文件名（非 YYYY-MM-DD）必须被跳过，不能当作记录日期。"""
    manager, rec_dir = isolated
    _write_day(rec_dir, "notes", {"S1-001": (9, 900)})        # 完全不是日期
    _write_day(rec_dir, "2026-13-40", {"S1-001": (8, 800)})  # 形似日期但非法
    _write_day(rec_dir, "2026-7-9", {"S1-001": (7, 700)})
    _write_day(rec_dir, "2026-07-9", {"S1-001": (6, 600)})
    _write_day(rec_dir, "2026-07-11", {"S1-002": (1, 5)})

    record_date, data = manager.get_today_or_latest_data()

    assert record_date == "2026-07-11"
    assert data == {"S1-002": {"equipment_count": 1, "fragment_count": 5}}
    assert manager.get_latest_record_date() == "2026-07-11"


def test_skip_empty_past_tables(isolated) -> None:
    """过去的空表（只有表头）应被跳过，继续找更早的非空记录。"""
    manager, rec_dir = isolated
    _write_csv(rec_dir, "2026-07-11.csv", [])  # 空表
    _write_day(rec_dir, "2026-07-10", {"S1-001": (1, 10)})

    record_date, data = manager.get_today_or_latest_data()

    assert record_date == "2026-07-10"
    assert data == {"S1-001": {"equipment_count": 1, "fragment_count": 10}}


def test_no_data_returns_today_and_empty(isolated) -> None:
    """完全没有数据时，返回 (今天, {})。"""
    manager, rec_dir = isolated

    record_date, data = manager.get_today_or_latest_data()

    assert record_date == TODAY
    assert data == {}
    assert not list(rec_dir.iterdir())


def test_no_usable_snapshot(isolated: Tuple[UserDataManager, Path]) -> None:
    """仅有无效日期、未来记录和空文件时，不创建或填充今天的文件。"""
    manager, rec_dir = isolated
    _write_day(rec_dir, "2026-02-29", {"S1-001": (1, 5)})
    _write_day(rec_dir, "2026-07-13", {"S1-001": (2, 10)})
    _write_day(rec_dir, "2026-07-11", {})
    today_file = rec_dir / f"{TODAY}.csv"
    today_file.touch()

    assert manager.get_today_or_latest_data() == (TODAY, {})
    assert manager.get_latest_record_date() is None
    assert today_file.read_bytes() == b""


def test_read_does_not_create_files_or_modify(isolated) -> None:
    """读取只读：不新建任何文件（尤其今天的），也不改动已有记录。"""
    manager, rec_dir = isolated
    past_file = _write_day(rec_dir, "2026-07-11", {"S1-001": (2, 30)})
    before_files = {p.name for p in rec_dir.iterdir()}
    before_bytes = past_file.read_bytes()
    before_mtime = past_file.stat().st_mtime_ns

    manager.get_today_or_latest_data()
    manager.get_latest_record_date()

    after_files = {p.name for p in rec_dir.iterdir()}
    assert after_files == before_files                 # 未新建任何文件
    assert f"{TODAY}.csv" not in after_files           # 尤其没有生成今天的文件
    assert past_file.read_bytes() == before_bytes      # 旧记录内容未变
    assert past_file.stat().st_mtime_ns == before_mtime  # 旧记录未被触碰


def test_fallback_does_not_copy_whole_day(isolated) -> None:
    """回退只做只读展示，不得把整日数据复制写回今天（手动修正语义）。"""
    manager, rec_dir = isolated
    _write_day(rec_dir, "2026-07-11", {"S1-001": (2, 30), "S1-002": (1, 15)})

    record_date, data = manager.get_today_or_latest_data()

    assert record_date == "2026-07-11"
    assert set(data.keys()) == {"S1-001", "S1-002"}
    # 不得在今天生成一份“复制过来的”整天数据
    assert not (rec_dir / f"{TODAY}.csv").exists()


def test_manual_correction_uses_record_date(isolated: Tuple[UserDataManager, Path]) -> None:
    """按展示日期修正单件装备；省略日期的新增记录仍只写今天。"""
    manager, rec_dir = isolated
    yesterday = _write_day(rec_dir, "2026-07-11", {"S1-001": (2, 30), "S1-002": (1, 15)})
    record_date, _ = manager.get_today_or_latest_data()

    assert manager.update_record("S1-001", 0, 0, target_date=record_date)
    assert manager.get_data_by_date("2026-07-11") == {
        "S1-001": {"equipment_count": 0, "fragment_count": 0},
        "S1-002": {"equipment_count": 1, "fragment_count": 15},
    }
    assert not (rec_dir / f"{TODAY}.csv").exists()

    corrected = yesterday.read_bytes()
    assert manager.update_record("S1-002", 3, 4)
    assert manager.get_today_or_latest_data() == (
        TODAY, {"S1-002": {"equipment_count": 3, "fragment_count": 4}}
    )
    assert yesterday.read_bytes() == corrected
