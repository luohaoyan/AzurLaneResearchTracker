"""在独立配置目录验证并发提交、失败隔离和缓存一致性。"""

import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock

import pytest

from core.utils import config_loader
from core.utils.config_loader import ConfigLoader, ConfigSaveError
from core.utils.path_manager import PathManager


@pytest.fixture
def loader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ConfigLoader:
    """在初始化前隔离默认配置、单例和日志。"""
    monkeypatch.setattr(PathManager, "_project_root", tmp_path)
    monkeypatch.setattr(ConfigLoader, "_instance", None)
    monkeypatch.setattr(config_loader, "get_logger", lambda: logging.getLogger(__name__))
    return ConfigLoader()


def test_concurrent_saves_commit_complete_snapshots(loader: ConfigLoader, monkeypatch: pytest.MonkeyPatch) -> None:
    """同一目标的所有写入都应成功，缓存与最后一次完整提交一致。"""
    target = loader.config_dir / "ui" / "appearance.json"
    payloads = [{"writer": index, "text": str(index) * 4096} for index in range(8)]
    start = Barrier(len(payloads), timeout=10)
    replace = os.replace
    sources = []

    def record_replace(source: str, destination: str) -> None:
        sources.append(Path(source))
        replace(source, destination)

    def save(payload: dict) -> bool:
        start.wait()
        return loader.save_config("ui", "appearance", payload)

    monkeypatch.setattr(os, "replace", record_replace)
    with ThreadPoolExecutor(max_workers=len(payloads)) as pool:
        assert all(pool.map(save, payloads))

    assert len(set(sources)) == len(payloads)
    assert all(source.parent == target.parent for source in sources)
    assert list(target.parent.iterdir()) == [target]
    saved = json.loads(target.read_bytes())
    assert saved in payloads
    assert loader.cache["ui/appearance"] == saved


def test_concurrent_main_updates_keep_disjoint_keys(loader: ConfigLoader) -> None:
    """主配置的读取、合并和提交必须作为一个操作完成。"""
    updates = {f"field_{index}": index for index in range(6)}
    start = Barrier(len(updates), timeout=10)

    def update(key: str) -> None:
        start.wait()
        loader.update_main_config({"nested": {key: updates[key]}})

    with ThreadPoolExecutor(max_workers=len(updates)) as pool:
        list(pool.map(update, updates))
    saved = json.loads((loader.config_dir / "config.json").read_bytes())
    assert saved["nested"] == updates
    assert loader.get_main_config() == saved


def test_exhausted_replace_keeps_old_main_config(loader: ConfigLoader, monkeypatch: pytest.MonkeyPatch) -> None:
    """替换耗尽五次重试后，原文件和嵌套缓存均保留旧值。"""
    target = loader.config_dir / "config.json"
    original = target.read_bytes()
    loader.get_main_config()
    before = set(loader.config_dir.iterdir())
    denied = Mock(side_effect=PermissionError("locked"))
    monkeypatch.setattr(os, "replace", denied)
    with pytest.raises(ConfigSaveError) as failure:
        loader.update_main_config({"ui": {"theme": "uncommitted"}})
    assert isinstance(failure.value.__cause__, PermissionError)
    assert denied.call_count == 6
    assert target.read_bytes() == original
    assert loader.cache["config"] == json.loads(original)
    assert set(loader.config_dir.iterdir()) == before


@pytest.mark.parametrize("fail", [False, True])
def test_legacy_temp_file_is_not_owned(loader: ConfigLoader, monkeypatch: pytest.MonkeyPatch, fail: bool) -> None:
    """已有的同名 .tmp 不属于本次保存，成功和失败都不得覆盖或删除它。"""
    other = loader.config_dir / "config.json.tmp"
    other.write_bytes(b"another writer")
    if fail:
        monkeypatch.setattr(os, "replace", Mock(side_effect=OSError("replace failed")))
        with pytest.raises(ConfigSaveError):
            loader.save_config("", "config", {"new": True})
    else:
        assert loader.save_config("", "config", {"new": True})
    assert other.read_bytes() == b"another writer"
    assert list(loader.config_dir.glob("*.tmp")) == [other]


def test_retry_publishes_only_after_success(loader: ConfigLoader, monkeypatch: pytest.MonkeyPatch) -> None:
    """短暂占用解除后提交同一份候选内容，重试期间旧值仍可用。"""
    target = loader.config_dir / "config.json"
    original = target.read_bytes()
    loader.get_main_config()
    replace = os.replace
    attempts = []

    def transient_lock(source: str, destination: str) -> None:
        attempts.append(source)
        assert target.read_bytes() == original
        assert loader.cache["config"] == json.loads(original)
        if len(attempts) < 3:
            raise PermissionError("busy")
        replace(source, destination)

    monkeypatch.setattr(os, "replace", transient_lock)
    loader.update_main_config({"ui": {"theme": "new"}})
    assert len(attempts) == 3 and len(set(attempts)) == 1
    assert loader.get_main_config()["ui"]["theme"] == "new"
    assert loader.cache["config"] == json.loads(target.read_bytes())


def test_failed_candidate_verification_keeps_previous_file(loader: ConfigLoader, monkeypatch: pytest.MonkeyPatch) -> None:
    """校验失败必须发生在替换前，不能把已提交的新配置报告为失败。"""
    target = loader.config_dir / "config.json"
    original = target.read_bytes()
    loader.get_main_config()
    before = set(loader.config_dir.iterdir())
    monkeypatch.setattr(json, "load", Mock(side_effect=OSError("read failed")))
    with pytest.raises(ConfigSaveError):
        loader.save_config("", "config", {"new": True})
    assert target.read_bytes() == original
    assert loader.cache["config"] == json.loads(original)
    assert set(loader.config_dir.iterdir()) == before


def test_unsaved_edits_cannot_leak_into_cache(loader: ConfigLoader) -> None:
    """调用方修改首次加载和缓存命中的结果后，序列化失败不得污染缓存。"""
    target = loader.config_dir / "config.json"
    original = target.read_bytes()
    for _ in range(2):
        draft = loader.get_main_config()
        draft["ui"]["theme"] = object()
        with pytest.raises(ConfigSaveError):
            loader.save_config("", "config", draft)
        assert loader.cache["config"] == json.loads(original)
        assert target.read_bytes() == original
