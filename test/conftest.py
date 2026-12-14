"""pytest 配置：统一导入路径，并忽略手工 smoke 脚本。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

collect_ignore = [
    "test_calculation.py",
    "test_data_layer.py",
    "v0.3.0/test_calculation.py",
    "v0.2.0/test_data_layer.py",
    "v0.3.0_calculation/test_calculation.py",
]


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """pytest 会先清空显式 basetemp，拒绝复用已有路径。"""
    basetemp = config.getoption("basetemp")
    if basetemp and os.path.lexists(basetemp):
        raise pytest.UsageError("请指定尚不存在的独立 --basetemp 路径，或省略该选项。")
