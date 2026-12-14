#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
╔══════════════════════════════════════════════════════════════════╗
║         爬虫数据同步器 (CrawlerDataSynchronizer)                ║
║                                                                  ║
║   【一句话解释】把 equipment/research 两个爬虫的 stage 结果      ║
║   同步到项目正式的 data/ 目录，并保留特殊装备清单。             ║
║                                                                  ║
║   【类比理解】                                                   ║
║   这像是“总装车间”里的合并工位：先拿到装备爬虫的原始零件，      ║
║   再拿到科研爬虫的编号规则，最后把成品装回项目正式库。         ║
║                                                                  ║
║   【数据流】                                                     ║
║   workdir/crawler/runs          → equipment_library.csv          ║
║   workdir/crawler/research/runs → research_phases.csv            ║
║   source images                 → data/images/<rarity>/          ║
╚══════════════════════════════════════════════════════════════════╝
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import shutil
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple
from uuid import uuid4

from ..calculation.formula_manager import FormulaManager, preserve_committed_classifications
from ..utils.config_loader import get_config_loader
from ..utils.logger import get_logger
from ..utils.path_manager import PathManager
from .equipment_identity import SYNC_LOCK_NAME, EquipmentIdentity, history_write_lock


# ============================================================
# 第一部分：默认配置
# ============================================================

DEFAULT_CONFIG_NAME = "crawler_sync"
DEFAULT_WORKDIR_BASE = "workdir/crawler/sync"
DEFAULT_BACKUP_DIR_NAME = "backups"
DEFAULT_SYNC_OUTPUT_DIR_NAME = "latest"
DEFAULT_EQUIPMENT_RUNS_DIR = "workdir/crawler/runs"
DEFAULT_RESEARCH_RUNS_DIR = "workdir/crawler/research/runs"
DEFAULT_DATA_IMAGES_DIR_NAME = "images"
DEFAULT_CRAWLER_IMAGES_DIR_NAME = "images"

DEFAULT_RARITY_FOLDER_MAP = {
    "白色": "common",
    "蓝色": "rare",
    "紫色": "elite",
    "金色": "super_rare",
    "彩色": "ultra_rare",
}

CSV_LIBRARY_FIELDNAMES = ["equipment_id", "name", "rarity_id", "type"]
CSV_IMAGE_FIELDNAMES = ["equipment_id", "image_path"]
CSV_PHASE_FIELDNAMES = ["phase_number", "name", "equipment_list"]
CSV_SPECIAL_FIELDNAMES = ["equipment_id", "equipment_name", "notes"]
# 07-C 核实的旧版完整字段，仅作诊断，不授权隔离、改号或跳过校验。
_LEGACY_ROWS = {
    ("S1-007", "试作型三联装406mm主炮Mk6", "5", "x"),
    ("G0754", "试作型三联装152mm主炮Mk17", "4", "test"),
}
TABLE_FIELDS = {
    "equipment_library.csv": CSV_LIBRARY_FIELDNAMES,
    "equipment_images.csv": CSV_IMAGE_FIELDNAMES,
    "research_phases.csv": CSV_PHASE_FIELDNAMES,
    "special_equipment.csv": CSV_SPECIAL_FIELDNAMES,
}


# ============================================================
# 第二部分：数据结构
# ============================================================


@dataclass(frozen=True)
class CrawlerSyncSettings:
    """爬虫同步器运行参数。"""

    equipment_run_dir: Optional[str] = None
    research_run_dir: Optional[str] = None
    backup_dir_name: str = DEFAULT_BACKUP_DIR_NAME
    output_dir_name: str = DEFAULT_SYNC_OUTPUT_DIR_NAME
    workdir_base_dir: str = DEFAULT_WORKDIR_BASE
    data_images_dir_name: str = DEFAULT_DATA_IMAGES_DIR_NAME
    crawler_images_dir_name: str = DEFAULT_CRAWLER_IMAGES_DIR_NAME

    @classmethod
    def from_mapping(cls, payload: Optional[Dict[str, Any]] = None) -> "CrawlerSyncSettings":
        """从 JSON 映射构建同步参数。"""
        data = payload or {}
        source_cfg = data.get("source", {})
        output_cfg = data.get("output", {})

        return cls(
            equipment_run_dir=_coerce_optional_text(source_cfg.get("equipment_run_dir")),
            research_run_dir=_coerce_optional_text(source_cfg.get("research_run_dir")),
            backup_dir_name=_coerce_text(output_cfg.get("backup_dir_name"), DEFAULT_BACKUP_DIR_NAME),
            output_dir_name=_coerce_text(output_cfg.get("output_dir_name"), DEFAULT_SYNC_OUTPUT_DIR_NAME),
            workdir_base_dir=_coerce_text(output_cfg.get("workdir_base_dir"), DEFAULT_WORKDIR_BASE),
            data_images_dir_name=_coerce_text(output_cfg.get("data_images_dir_name"), DEFAULT_DATA_IMAGES_DIR_NAME),
            crawler_images_dir_name=_coerce_text(
                output_cfg.get("crawler_images_dir_name"),
                DEFAULT_CRAWLER_IMAGES_DIR_NAME,
            ),
        )


@dataclass(frozen=True)
class CrawlerSyncResult:
    """同步完成后的结果摘要。"""

    workspace_dir: Path
    backup_dir: Path
    equipment_library_path: Path
    equipment_images_path: Path
    research_phases_path: Path
    data_images_dir: Path
    final_library_rows: List[Dict[str, str]]
    final_image_rows: List[Dict[str, str]]
    final_phase_rows: List[Dict[str, str]]
    copied_image_paths: List[Path]
    warnings: List[str]

    def to_manifest(self) -> Dict[str, Any]:
        """整理成可写入 JSON 的摘要。"""
        return {
            "workspace_dir": str(self.workspace_dir),
            "backup_dir": str(self.backup_dir),
            "equipment_library_path": str(self.equipment_library_path),
            "equipment_images_path": str(self.equipment_images_path),
            "research_phases_path": str(self.research_phases_path),
            "data_images_dir": str(self.data_images_dir),
            "equipment_count": len(self.final_library_rows),
            "image_count": len(self.final_image_rows),
            "phase_count": len(self.final_phase_rows),
            "copied_image_count": len(self.copied_image_paths),
            "warnings": list(self.warnings),
        }


@dataclass
class _SyncPlan:
    """预检与正式提交共享的内存计划。"""

    library: List[Dict[str, str]]
    images: List[Dict[str, str]]
    phases: List[Dict[str, str]]
    special: List[Dict[str, str]]
    copies: List[Tuple[Path, Path]]
    warnings: List[str]
    bound_ids: frozenset[str]
    new_ids: tuple[str, ...]


# ============================================================
# 第三部分：辅助函数
# ============================================================


def _coerce_text(value: Any, default: str) -> str:
    """把配置项统一转成普通字符串。"""
    if value is None:
        return default
    text = str(value).strip()
    return text or default


def _coerce_optional_text(value: Any) -> Optional[str]:
    """把配置项统一转成可空字符串。"""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _coerce_optional_path(value: Any) -> Optional[Path]:
    """????????? Path????????????? Path?"""
    text = _coerce_optional_text(value)
    if text is None:
        return None
    return Path(text)


def _sanitize_text(value: Any) -> str:
    """去掉多余空白，保留用于匹配的核心文本。"""
    return " ".join(str(value or "").split()).strip()


def _normalize_equipment_name(value: Any) -> str:
    """只去掉首尾杂字符，保留型号括号及等级，兼容科研表的 T0 写法。"""
    text = _sanitize_text(value).strip(" ,，。;；:：、{}")
    text = text.replace("（", "(").replace("）", ")")
    text = re.sub(r"#?[Tt](\d+)$", r"#T\1", text.replace(" ", ""))
    return text.lower()


# 仅用于特殊表的历史全称，不参与正式装备身份校验。
_SPECIAL_ALIASES = {
    "br.810剑鱼(810中队)": "br.810#t0",
    "双联装130mm主炮b-2lm#t3": "b-13双联装130mm主炮b-2lm#t3",
}


def _score_equipment_name_match(source_name: Any, candidate_name: Any) -> int:
    """精确全名优先；仅未指定等级的名称允许匹配相同型号的不同等级。"""
    source_full = _normalize_equipment_name(source_name)
    candidate_full = _normalize_equipment_name(candidate_name)
    if not source_full or not candidate_full:
        return 0

    if source_full == candidate_full:
        return 300
    if source_full == re.sub(r"#t\d+$", "", candidate_full):
        return 280
    if _SPECIAL_ALIASES.get(source_full) == candidate_full:
        return 260
    return 0


def _load_csv_rows(csv_path: Path) -> List[Dict[str, str]]:
    """读取 CSV 为字典行列表。"""
    if not csv_path.exists():
        raise FileNotFoundError(f"找不到 CSV 文件: {csv_path}")
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _write_csv(csv_path: Path, rows: Sequence[Dict[str, Any]], fieldnames: Sequence[str]) -> Path:
    """把数据写回 UTF-8-SIG CSV。"""
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(fieldnames))
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fieldnames})
    return csv_path


def _write_json(json_path: Path, payload: Dict[str, Any]) -> Path:
    """把字典写入 JSON 文件。"""
    json_path.parent.mkdir(parents=True, exist_ok=True)
    with json_path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    return json_path


def _discover_latest_directory(root: Path, required_files: Sequence[str]) -> Path:
    """从目录中找到最新且包含目标文件的子目录。"""
    if not root.exists():
        raise FileNotFoundError(f"目录不存在: {root}")

    candidates = [item for item in root.iterdir() if item.is_dir()]
    candidates.sort(key=lambda item: (item.stat().st_mtime, item.name), reverse=True)
    for candidate in candidates:
        if all((candidate / required).exists() for required in required_files):
            return candidate
        manifests_dir = candidate / "manifests"
        if all((manifests_dir / required).exists() for required in required_files):
            return candidate

    raise FileNotFoundError(f"在目录中找不到可用的爬虫结果: {root}")


def _resolve_existing_path(raw_path: str, project_root: Path) -> Path:
    """把配置中的相对路径解析成真实路径。"""
    path = Path(raw_path)
    if path.is_absolute():
        return path
    return project_root / path


def _resolve_stage_csv(run_dir: Path, filename: str) -> Path:
    """兼容直接放在目录下和放在 manifests/ 里的两种结构。"""
    direct_csv = run_dir / filename
    if direct_csv.exists():
        return direct_csv
    nested_csv = run_dir / "manifests" / filename
    if nested_csv.exists():
        return nested_csv
    raise FileNotFoundError(f"找不到阶段 CSV: {filename} ({run_dir})")


def _parse_research_id(equipment_id: str) -> Optional[Tuple[int, int]]:
    """解析 Sx-xxx 形式的科研 ID。"""
    text = _sanitize_text(equipment_id)
    if not text.startswith("S") or "-" not in text:
        return None
    phase_text, seq_text = text[1:].split("-", 1)
    if not phase_text.isdigit() or not seq_text.isdigit():
        return None
    return int(phase_text), int(seq_text)


def _sort_equipment_key(equipment_id: str, special_ids: Sequence[str]) -> Tuple[int, int, int, str]:
    """让科研装备排在前面，特殊装备次之，其余 G 装备最后。"""
    parsed = _parse_research_id(equipment_id)
    if parsed:
        phase_number, sequence = parsed
        return (0, phase_number, sequence, equipment_id)

    if equipment_id in special_ids:
        digits = equipment_id[1:]
        return (1, int(digits) if digits.isdigit() else 0, 0, equipment_id)

    if equipment_id.startswith("G") and equipment_id[1:].isdigit():
        return (2, int(equipment_id[1:]), 0, equipment_id)

    return (3, 0, 0, equipment_id)


class SyncRecoveryError(RuntimeError):
    """无法证明已恢复原状，必须保留锁和备份供人工核对。"""


@contextmanager
def _sync_lock(data_root: Path) -> Iterator[Path]:
    """独占创建跨进程锁。异常退出遗留的锁不按时间自动抢占。"""
    data_root.mkdir(parents=True, exist_ok=True)
    lock = data_root / SYNC_LOCK_NAME
    try:
        handle = lock.open("x", encoding="utf-8")
    except FileExistsError as exc:
        raise RuntimeError(f"同步正在进行或上次中断，先核对锁与备份: {lock}") from exc
    try:
        with handle:
            handle.write(f"pid={os.getpid()}\n")
        yield lock
    except SyncRecoveryError:
        raise
    except BaseException:
        lock.unlink()
        raise
    else:
        lock.unlink()


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _snapshot(root: Path, image_dir: str) -> Dict[str, str]:
    """只核对四张表与图片树，不遍历用户历史。拒绝链接或目录联接。"""
    files: Dict[str, str] = {}

    def visit(path: Path) -> None:
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"同步目标不能是链接: {path}")
        if path.is_dir():
            for child in path.iterdir():
                visit(child)
        elif path.is_file():
            files[path.relative_to(root).as_posix()] = _digest(path)
        elif path.exists():
            raise ValueError(f"未知同步目标: {path}")

    for name in TABLE_FIELDS:
        visit(root / name)
    visit(root / image_dir)
    return files


def _restore_changes(
    root: Path, backup: Path, before: Dict[str, str], after: Dict[str, str],
    attempted: List[str], created_dirs: List[Path], image_dir: str,
) -> None:
    """仅撤销本次写入。外部改动或备份损坏时不覆盖现场。"""
    errors: List[str] = []
    for name in reversed(attempted):
        target = root / name
        try:
            current = _digest(target) if target.exists() else None
            if current == before.get(name):
                continue
            if current != after[name]:
                raise RuntimeError("目标已被其他写入修改")
            temp = backup.parent / "restore" / name
            temp.parent.mkdir(parents=True, exist_ok=True)
            if name not in before:
                os.replace(target, temp)
            else:
                shutil.copy2(backup / name, temp)
                if _digest(temp) != before[name]:
                    raise RuntimeError("备份校验失败")
                os.replace(temp, target)
        except Exception as exc:
            errors.append(f"{name}: {exc}")
    for directory in reversed(created_dirs):
        if directory.exists() and not any(directory.iterdir()):
            directory.rmdir()
    if errors or _snapshot(root, image_dir) != before:
        raise SyncRecoveryError(f"恢复校验失败，保留锁及备份 {backup}: {'；'.join(errors)}")


def _copy_image(source_path: Path, destination_path: Path) -> Path:
    """复制单张图片到最终位置。"""
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_path, destination_path)
    return destination_path


def _relative_text(path: Path, project_root: Path) -> str:
    """把绝对路径转成相对项目根目录的文本。"""
    try:
        return path.relative_to(project_root).as_posix()
    except ValueError:
        return path.as_posix()


def _load_json_config() -> Dict[str, Any]:
    """加载同步器专用配置。"""
    loader = get_config_loader()
    config = loader.get_config("crawler", DEFAULT_CONFIG_NAME)
    return config or {}


def _identity_index(
    rows: Sequence[Dict[str, str]],
    label: str,
    current: Optional[Dict[str, str]] = None,
    research_index: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """先验证双向唯一性，再建索引，避免字典覆盖掩盖冲突。"""
    current = current or {}
    current_names = {_normalize_equipment_name(name): eid for eid, name in current.items()}
    by_id: Dict[str, str] = {}
    by_name: Dict[str, str] = {}
    differences: List[str] = []
    for line, row in enumerate(rows, start=2):
        eid = _sanitize_text(row.get("equipment_id"))
        name = _sanitize_text(row.get("name"))
        key = _normalize_equipment_name(name)
        if not key or not re.fullmatch(r"G[0-9]{4,}|S[0-9]+-[0-9]{3}", eid):
            differences.append(f"第{line}行身份无效: {eid}={name}")
            continue
        if eid in by_id:
            differences.append(f"重复 ID {eid}: {by_id[eid]} / {name}")
        if key in by_name:
            differences.append(f"重复装备 {name}: {by_name[key]} / {eid}")
        if eid in current and _normalize_equipment_name(current[eid]) != key:
            differences.append(f"{eid}: {current[eid]} -> {name}")
        if key in current_names and current_names[key] != eid:
            # 旧批次里的空闲 G 号只用于找源图，最终 S 号必须由现库与科研表共同确认。
            replay = (
                eid.startswith("G") and eid not in current
                and research_index is not None and research_index.get(key) == current_names[key]
            )
            if not replay:
                differences.append(f"{name}: {current_names[key]} -> {eid}")
        by_id[eid] = name
        by_name[key] = eid
    if differences:
        raise ValueError(f"{label} 装备身份冲突，停止同步: " + "；".join(differences))
    return by_id


def _build_research_index(
    research_equipment_rows: Sequence[Dict[str, str]],
    current: Dict[str, str],
) -> Dict[str, str]:
    """科研编号也必须对照正式库，不能按当次页面顺序覆盖已有身份。"""
    by_id = _identity_index(research_equipment_rows, "科研 stage", current)
    for row in research_equipment_rows:
        eid = _sanitize_text(row["equipment_id"])
        phase = _sanitize_text(row.get("phase_number"))
        if not phase or not eid.startswith(f"S{phase}-"):
            raise ValueError(f"科研期数冲突: {eid}={by_id[eid]}，期数={phase}")
    return {_normalize_equipment_name(name): eid for eid, name in by_id.items()}


def _history_summary(data_root: Path, ids: set[str]) -> str:
    """只有身份待复核时才汇总引用，不泄露文件名、日期及玩家数量。"""
    folder = data_root / "user_records"
    counts = dict.fromkeys(sorted(ids), 0)
    try:
        if folder.is_symlink() or folder.is_junction() or not folder.is_dir():
            return "历史引用未知（未找到可核对的记录目录）"
        for path in folder.iterdir():
            if path.suffix.lower() != ".csv":
                continue
            if path.is_symlink() or not path.is_file():
                return "历史引用未知（记录来源异常）"
            with path.open("r", encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream, strict=True)
                if not reader.fieldnames or reader.fieldnames.count("equipment_id") != 1:
                    return "历史引用未知（记录格式异常）"
                for row in reader:
                    eid = _sanitize_text(row.get("equipment_id"))
                    if not eid or None in row or None in row.values():
                        return "历史引用未知（记录不完整）"
                    if eid in counts:
                        counts[eid] += 1
    except (OSError, UnicodeError, csv.Error):
        return "历史引用未知（记录读取失败）"
    summary = "本地历史引用行数: " + ", ".join(f"{eid}={n}" for eid, n in counts.items())
    return summary + ("，已有引用，必须人工复核" if any(counts.values()) else "，零引用不代表可以删除")


def _missing_research_message(data_root: Path, missing: set[str]) -> str:
    """从原库核对字段，不能把当次 stage 中的同号装备当作旧版证据。"""
    library = data_root / "equipment_library.csv"
    rows = _load_csv_rows(library) if library.is_file() else []
    fingerprints = {tuple(row.get(field) for field in CSV_LIBRARY_FIELDNAMES) for row in rows}
    legacy = sorted(_LEGACY_ROWS & fingerprints)
    message = f"科研 stage 缺少装备: {', '.join(sorted(missing))}"
    if any(row[0] in missing for row in legacy):
        message += "；LEGACY_UNASSIGNED 旧版未归属行，匹配旧库指纹: "
        message += " / ".join(",".join(row) for row in legacy)
        message += "；先备份四表、图片和历史，核对谱系与引用，提交人工隔离或退役评审"
    if missing - {row[0] for row in legacy}:
        message += "；未知缺项，请重新获取完整科研批次并核对自定义装备"
    references = _history_summary(data_root, missing | {row[0] for row in legacy})
    return f"{message}；{references}。已停止同步，请勿删除、改号或复用旧 ID。"


def _check_phase_links(
    phase_rows: Sequence[Dict[str, str]],
    research_rows: Sequence[Dict[str, str]],
    final_rows: Sequence[Dict[str, str]],
    data_root: Path,
) -> None:
    """期数表不能把同一编号重复挂载、挂到其他期或漏掉已知科研身份。"""
    known = {row["equipment_id"] for row in final_rows if row["equipment_id"].startswith("S")}
    declared = {_sanitize_text(row["equipment_id"]) for row in research_rows}
    if declared - known:
        raise ValueError(f"科研装备不在最终库: {', '.join(sorted(declared - known))}")
    if known - declared:
        raise ValueError(_missing_research_message(data_root, known - declared))
    phases: set[str] = set()
    linked: set[str] = set()
    for row in phase_rows:
        phase = _sanitize_text(row.get("phase_number"))
        if not phase.isdigit() or phase in phases:
            raise ValueError(f"科研期数无效或重复: {phase}")
        phases.add(phase)
        for item in _sanitize_text(row.get("equipment_list")).split(","):
            eid = item.strip()
            if not eid:
                missing = sorted(key for key in known - linked if key.startswith(f"S{phase}-"))
                raise ValueError(f"科研期数 S{phase} 关联为空，待核对: {', '.join(missing)}")
            if eid in linked or eid not in known or not eid.startswith(f"S{phase}-"):
                raise ValueError(f"科研期数关联冲突: 第{phase}期 -> {eid}")
            linked.add(eid)
    if known - linked:
        raise ValueError(f"科研期数缺少关联: {', '.join(sorted(known - linked))}")


def _build_image_source_index(
    source_library_rows: Sequence[Dict[str, str]],
    source_image_rows: Sequence[Dict[str, str]],
    project_root: Path,
    source_run_dir: Path,
) -> Dict[str, Dict[str, str]]:
    """把装备名称映射到它的来源图片和来源 ID。"""
    id_to_name: Dict[str, str] = {}
    for row in source_library_rows:
        equipment_id = _sanitize_text(row.get("equipment_id", ""))
        name = _sanitize_text(row.get("name", ""))
        if equipment_id and name:
            id_to_name[equipment_id] = name

    id_to_image: Dict[str, Path] = {}
    for row in source_image_rows:
        equipment_id = _sanitize_text(row.get("equipment_id", ""))
        image_path = _sanitize_text(row.get("image_path", ""))
        if equipment_id in id_to_image:
            raise ValueError(f"图片 stage 重复 ID {equipment_id}: {id_to_image[equipment_id]} / {image_path}")
        if not equipment_id or not image_path:
            continue
        image_file = Path(image_path)
        if not image_file.is_absolute():
            candidates = [
                project_root / image_file,
                source_run_dir / image_file,
                source_run_dir / "manifests" / image_file,
            ]
            image_file = next((item for item in candidates if item.exists()), candidates[0])
        id_to_image[equipment_id] = image_file

    result: Dict[str, Dict[str, str]] = {}
    for equipment_id, equipment_name in id_to_name.items():
        image_path = id_to_image.get(equipment_id)
        if image_path is None:
            continue
        result[_normalize_equipment_name(equipment_name)] = {
            "source_equipment_id": equipment_id,
            "source_image_path": str(image_path),
        }
    return result


# ============================================================
# 第四部分：同步器
# ============================================================


class CrawlerDataSynchronizer:
    """把爬虫 stage 结果同步到项目正式 data/ 目录。"""

    def __init__(
        self,
        config_data: Optional[Dict[str, Any]] = None,
        project_root: Optional[Path] = None,
        data_root: Optional[Path] = None,
        workdir_root: Optional[Path] = None,
    ) -> None:
        self.logger = get_logger()
        self.project_root = project_root or PathManager.get_project_root()
        # PathManager 的目录获取器会创建目录，预检不能改变待检查的目录树。
        self.data_root = data_root or self.project_root / "data"
        self.workdir_root = workdir_root or self.project_root / "workdir"
        self.settings = CrawlerSyncSettings.from_mapping(config_data or _load_json_config())

    def _resolve_equipment_run_dir(self, explicit_run_dir: Optional[Path] = None) -> Path:
        """????????????????"""
        if explicit_run_dir is not None:
            return explicit_run_dir
        if self.settings.equipment_run_dir:
            return _resolve_existing_path(self.settings.equipment_run_dir, self.project_root)
        return _discover_latest_directory(
            self.project_root / DEFAULT_EQUIPMENT_RUNS_DIR,
            ["equipment_library_stage.csv", "equipment_images_stage.csv"],
        )

    def _resolve_research_run_dir(self, explicit_run_dir: Optional[Path] = None) -> Path:
        """????????????????"""
        if explicit_run_dir is not None:
            return explicit_run_dir
        if self.settings.research_run_dir:
            return _resolve_existing_path(self.settings.research_run_dir, self.project_root)
        return _discover_latest_directory(
            self.project_root / DEFAULT_RESEARCH_RUNS_DIR,
            ["research_phases_stage.csv", "research_equipment_stage.csv"],
        )

    def _prepare_workspace(self, workspace_name: Optional[str] = None) -> Path:
        """创建本次同步的存档目录。"""
        timestamp = workspace_name or datetime.now().strftime("%Y%m%d_%H%M%S")
        parent = self.workdir_root / self.settings.workdir_base_dir.split("/", 1)[-1] / self.settings.output_dir_name
        if not parent.resolve().is_relative_to(self.workdir_root.resolve()):
            raise ValueError("工作目录越界")
        for name in (timestamp, self.settings.backup_dir_name, self.settings.data_images_dir_name):
            if Path(name).name != name or name in ("", ".", ".."):
                raise ValueError(f"无效同步目录名: {name}")
        workspace_dir = parent / timestamp
        try:
            workspace_dir.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            workspace_dir = parent / f"{timestamp}_{uuid4().hex}"
            workspace_dir.mkdir()
        return workspace_dir

    def _load_current_library_rows(self) -> List[Dict[str, str]]:
        """读取当前正式装备表，用于 stage 缺行时兜底保留旧数据。"""
        library_path = self.data_root / "equipment_library.csv"
        return _load_csv_rows(library_path) if library_path.exists() else []

    def _load_current_image_rows_list(self) -> List[Dict[str, str]]:
        """读取当前正式图片表原始行顺序，便于完整保留遗漏项。"""
        image_path = self.data_root / "equipment_images.csv"
        return _load_csv_rows(image_path) if image_path.exists() else []

    def _collect_final_rows(
        self,
        current_library_rows: Sequence[Dict[str, str]],
        source_library_rows: Sequence[Dict[str, str]],
        source_image_rows: Sequence[Dict[str, str]],
        research_equipment_rows: Sequence[Dict[str, str]],
        source_run_dir: Path,
    ) -> Tuple[List[Dict[str, str]], List[Dict[str, str]], List[Tuple[Path, Path]], List[str]]:
        """只生成合并行和图片复制计划，所有身份检查通过前不动正式文件。"""
        current = _identity_index(current_library_rows, "正式库")
        if not source_library_rows:
            raise ValueError("装备 stage 为空，停止同步")
        research_index = _build_research_index(research_equipment_rows, current)
        _identity_index(source_library_rows, "装备 stage", current, research_index)
        image_source_index = _build_image_source_index(
            source_library_rows=source_library_rows,
            source_image_rows=source_image_rows,
            project_root=self.project_root,
            source_run_dir=source_run_dir,
        )
        current_image_row_list = self._load_current_image_rows_list()

        final_library_rows: List[Dict[str, str]] = []
        final_image_rows: List[Dict[str, str]] = []
        copy_plan: List[Tuple[Path, Path]] = []
        warnings: List[str] = []

        seen_ids: set[str] = set()
        research_ids = {eid: name for name, eid in research_index.items()}

        rarity_folder_map = _load_rarity_folder_map()

        for row in source_library_rows:
            old_equipment_id = _sanitize_text(row.get("equipment_id", ""))
            equipment_name = _sanitize_text(row.get("name", ""))
            normalized_name = _normalize_equipment_name(equipment_name)
            final_equipment_id = research_index.get(normalized_name, old_equipment_id)
            if old_equipment_id.startswith("S"):
                if old_equipment_id != final_equipment_id:
                    raise ValueError(f"科研编号冲突: {equipment_name} {old_equipment_id} -> {final_equipment_id}")
                if old_equipment_id in research_ids and research_ids[old_equipment_id] != normalized_name:
                    raise ValueError(f"科研编号冲突: {old_equipment_id} {equipment_name} / {research_ids[old_equipment_id]}")
            seen_ids.add(final_equipment_id)

            final_row = dict(row)
            final_row["equipment_id"] = final_equipment_id
            final_library_rows.append(final_row)

            source_entry = image_source_index.get(normalized_name)
            if source_entry is None:
                warnings.append(f"未找到源图片: {equipment_name} -> {final_equipment_id}")
                continue

            source_image_path = Path(source_entry["source_image_path"])
            if not source_image_path.exists():
                warnings.append(f"源图片不存在: {source_image_path.as_posix()}")
                continue

            rarity_name = self._rarity_name_from_id(final_row.get("rarity_id", ""))
            rarity_folder = rarity_folder_map.get(rarity_name, "unknown")
            suffix = source_image_path.suffix.lower() or ".jpg"
            destination_path = self.data_root / self.settings.data_images_dir_name / rarity_folder / f"{final_equipment_id}{suffix}"
            copy_plan.append((source_image_path, destination_path))

            final_image_rows.append(
                {
                    "equipment_id": final_equipment_id,
                    "image_path": _relative_text(destination_path, self.project_root),
                }
            )

        for row in current_library_rows:
            equipment_id = _sanitize_text(row["equipment_id"])
            if tuple(row.get(field) for field in CSV_LIBRARY_FIELDNAMES) in _LEGACY_ROWS:
                warnings.append(f"匹配旧库指纹: {equipment_id}={row['name']}，保留原身份，请核对谱系与历史引用")
            if equipment_id not in seen_ids:
                final_library_rows.append(dict(row))
                warnings.append(f"保留旧行: {equipment_id}={row['name']}")
        _identity_index(final_library_rows, "合并库", current)

        image_ids = {row["equipment_id"] for row in final_image_rows}
        for row in current_image_row_list:
            equipment_id = _sanitize_text(row.get("equipment_id"))
            if equipment_id and equipment_id not in image_ids:
                final_image_rows.append(dict(row))
                warnings.append(f"保留旧图行: {equipment_id}")

        return final_library_rows, final_image_rows, copy_plan, warnings

    def _plan_special_equipment(
        self,
        final_library_rows: Sequence[Dict[str, str]],
        special_rows: Sequence[Dict[str, str]],
        warnings: List[str],
    ) -> List[Dict[str, str]]:
        """仅唯一强匹配可更新。歧义或缺失保留原值，不让遍历顺序决定映射。"""
        updated_rows: List[Dict[str, str]] = []
        assigned: Dict[str, str] = {}
        for row in special_rows:
            equipment_name = _sanitize_text(row.get("equipment_name", ""))
            old_id = _sanitize_text(row.get("equipment_id"))
            scores = {
                _sanitize_text(item["equipment_id"]): _score_equipment_name_match(equipment_name, item["name"])
                for item in final_library_rows
            }
            best = max(scores.values(), default=0)
            matches = sorted(eid for eid, score in scores.items() if score and score == best)
            updated_row = dict(row)
            if len(matches) != 1:
                reason = f"候选同分 {', '.join(matches)}" if matches else "无精确匹配"
                warnings.append(f"特殊装备 {equipment_name} {reason}，保留原 ID {old_id}")
            elif matches[0] != old_id:
                updated_row["equipment_id"] = matches[0]
                warnings.append(f"特殊装备 ID 更新: {equipment_name} {old_id} -> {matches[0]}")
            eid = _sanitize_text(updated_row.get("equipment_id"))
            if eid and eid in assigned:
                raise ValueError(f"特殊装备 ID 冲突: {eid}={assigned[eid]} / {equipment_name}")
            assigned[eid] = equipment_name
            updated_rows.append(updated_row)
        return updated_rows

    def _rarity_name_from_id(self, rarity_id: Any) -> str:
        """把 rarity_id 转成中文稀有度名。"""
        text = str(rarity_id).strip()
        rarity_map = {
            "1": "白色",
            "2": "蓝色",
            "3": "紫色",
            "4": "金色",
            "5": "彩色",
        }
        return rarity_map.get(text, "未知")

    def _refresh_loaded_managers(self, plan: _SyncPlan) -> None:
        """清单发布后，在同一个读写边界内更新数据层和计算层。"""
        from . import equipment_manager, research_manager, special_equipment_manager

        for cls in (equipment_manager.EquipmentManager, research_manager.ResearchManager,
                    special_equipment_manager.SpecialEquipmentManager):
            manager = cls._instance
            if manager is None or not getattr(manager, "_initialized", False):
                continue
            try:
                path = manager.csv_path
                if path.parent.resolve() == self.data_root.resolve() and path.is_file():
                    manager.reload()
            except Exception as exc:
                plan.warnings.append(f"正式数据已提交，{cls.__name__} 缓存刷新失败: {exc}")
        try:
            FormulaManager.refresh_loaded_classifications(self.data_root, plan.phases, plan.special)
        except Exception as exc:
            plan.warnings.append(f"正式数据已提交，FormulaManager 缓存刷新失败: {exc}")

    def _target_snapshot(self) -> Dict[str, str]:
        folder = self.settings.data_images_dir_name
        if Path(folder).name != folder or folder in ("", ".", ".."):
            raise ValueError("图片目录越界")
        return _snapshot(self.data_root, folder)

    def _check_new_bindings(self, plan: _SyncPlan) -> None:
        """只检查最终持久编号。提交期间也使用替换前的绑定集，不能让候选表自证身份。"""
        if not plan.new_ids:
            return
        batch = EquipmentIdentity(self.data_root, plan.bound_ids)
        for eid in plan.new_ids:
            try:
                batch.claim(eid)
            except ValueError as exc:
                raise ValueError(f"新增装备 {eid}: {exc}，停止同步，请核对现库与历史记录") from exc

    def _plan_sync(self, equipment_run_dir: Path, research_run_dir: Path) -> _SyncPlan:
        """仅在内存中合并，预检和持锁提交都必须经过相同的身份约束。"""
        research = _load_csv_rows(_resolve_stage_csv(research_run_dir, "research_equipment_stage.csv"))
        current = self._load_current_library_rows()
        library, images, copies, warnings = self._collect_final_rows(
            current_library_rows=current,
            source_library_rows=_load_csv_rows(_resolve_stage_csv(equipment_run_dir, "equipment_library_stage.csv")),
            source_image_rows=_load_csv_rows(_resolve_stage_csv(equipment_run_dir, "equipment_images_stage.csv")),
            research_equipment_rows=research,
            source_run_dir=equipment_run_dir,
        )
        phases = _load_csv_rows(_resolve_stage_csv(research_run_dir, "research_phases_stage.csv"))
        _check_phase_links(phases, research, library, self.data_root)
        special_path = self.data_root / "special_equipment.csv"
        special = self._plan_special_equipment(
            library, _load_csv_rows(special_path) if special_path.exists() else [], warnings,
        )
        special_ids = [row["equipment_id"] for row in special]
        for rows in (library, images):
            rows.sort(key=lambda item: _sort_equipment_key(item["equipment_id"], special_ids))
        bound_ids = frozenset(row["equipment_id"].strip() for row in current)
        new_ids = tuple(row["equipment_id"] for row in library if row["equipment_id"] not in bound_ids)
        plan = _SyncPlan(library, images, phases, special, copies, warnings, bound_ids, new_ids)
        self._check_new_bindings(plan)
        return plan

    def preflight(
        self, equipment_run_dir: Optional[Path | str] = None, research_run_dir: Optional[Path | str] = None,
    ) -> Dict[str, Any]:
        """只读核对升级来源和目标映射；冲突时抛出 ValueError。不能替代提交时的再次检查。"""
        lock = self.data_root / SYNC_LOCK_NAME
        if lock.exists() or lock.is_symlink():
            raise RuntimeError("同步进行中或上次中断，先核对锁与备份")
        before = self._target_snapshot()
        plan = self._plan_sync(
            self._resolve_equipment_run_dir(_coerce_optional_path(equipment_run_dir)),
            self._resolve_research_run_dir(_coerce_optional_path(research_run_dir)),
        )
        available = set(before)
        for source, dest in plan.copies:
            if not source.is_file() or not source.stat().st_size:
                raise ValueError(f"源图片无效: {dest.stem}")
            available.add(dest.relative_to(self.data_root).as_posix())
        self._validate_image_mappings(plan.library, plan.images, available, plan.warnings)
        return {
            "equipment_count": len(plan.library), "image_count": len(plan.images),
            "phase_count": len(plan.phases), "special_count": len(plan.special),
            "planned_image_count": len(plan.copies), "warnings": plan.warnings,
        }

    def sync(
        self,
        workspace_name: Optional[str] = None,
        equipment_run_dir: Optional[Path | str] = None,
        research_run_dir: Optional[Path | str] = None,
        progress_callback: Optional[Callable[[int, str, str], object]] = None,
    ) -> CrawlerSyncResult:
        """同一数据目录只允许一次同步。清单发布前的异常均视为未提交。"""
        def report(percent: int, message: str, detail: str) -> None:
            if progress_callback is not None and progress_callback(percent, message, detail) is False:
                raise RuntimeError(f"同步已取消: {message}")

        with _sync_lock(self.data_root) as lock:
            return self._sync_locked(lock, workspace_name, equipment_run_dir, research_run_dir, report)

    def _sync_locked(
        self, lock: Path, workspace_name: Optional[str], equipment_run_dir: Optional[Path | str],
        research_run_dir: Optional[Path | str], progress_callback: Callable[[int, str, str], None],
    ) -> CrawlerSyncResult:
        """预检、建立候选与备份、提交；锁覆盖整个读改写周期。"""
        progress_callback(5, "正在解析爬虫 stage 工作区。", "")
        explicit_equipment_run_dir = _coerce_optional_path(equipment_run_dir)
        explicit_research_run_dir = _coerce_optional_path(research_run_dir)
        equipment_run_dir = self._resolve_equipment_run_dir(explicit_equipment_run_dir)
        research_run_dir = self._resolve_research_run_dir(explicit_research_run_dir)
        equipment_library_path = self.data_root / "equipment_library.csv"
        equipment_images_path = self.data_root / "equipment_images.csv"
        research_phases_path = self.data_root / "research_phases.csv"
        special_equipment_path = self.data_root / "special_equipment.csv"
        data_images_dir = self.data_root / self.settings.data_images_dir_name
        before = self._target_snapshot()

        progress_callback(15, "正在读取 stage CSV。", f"{equipment_run_dir}；{research_run_dir}")
        plan = self._plan_sync(equipment_run_dir, research_run_dir)
        progress_callback(25, "正式库与爬虫装备身份核对通过。", f"装备={len(plan.library)}")

        workspace_dir = self._prepare_workspace(workspace_name)
        with lock.open("a", encoding="utf-8") as handle:
            handle.write(f"workspace={workspace_dir.resolve()}\n")
        if workspace_dir.stat().st_dev != self.data_root.stat().st_dev:
            raise ValueError("候选目录与正式数据必须在同一卷")
        backup_dir = workspace_dir / self.settings.backup_dir_name
        backup_dir.mkdir()
        progress_callback(35, "正在备份正式数据文件。", str(backup_dir))
        for name in before:
            saved = backup_dir / name
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.data_root / name, saved)
        if _snapshot(backup_dir, data_images_dir.name) != before:
            raise RuntimeError("备份校验失败，停止同步")

        result = CrawlerSyncResult(
            workspace_dir=workspace_dir,
            backup_dir=backup_dir,
            equipment_library_path=equipment_library_path,
            equipment_images_path=equipment_images_path,
            research_phases_path=research_phases_path,
            data_images_dir=data_images_dir,
            final_library_rows=plan.library,
            final_image_rows=plan.images,
            final_phase_rows=plan.phases,
            copied_image_paths=[dest for _, dest in plan.copies],
            warnings=plan.warnings,
        )
        manifest_payload = result.to_manifest() | {
            "source_equipment_run_dir": str(equipment_run_dir),
            "source_research_run_dir": str(research_run_dir),
        }
        tables = {
            equipment_library_path.name: plan.library,
            equipment_images_path.name: plan.images,
            research_phases_path.name: plan.phases,
        }
        if special_equipment_path.name in before:
            manifest_payload["special_equipment_path"] = str(special_equipment_path)
            tables[special_equipment_path.name] = plan.special
        candidate = workspace_dir / "candidate"
        candidate.mkdir()
        after = self._prepare_candidate(candidate, before, tables, plan.copies, plan.warnings, progress_callback)
        manifest_payload["warnings"] = list(plan.warnings)

        @cache
        def read_backup(name: str) -> List[Dict[str, str]]:
            return _load_csv_rows(backup_dir / name) if name in before else []

        with preserve_committed_classifications(self.data_root, read_backup, lambda: self._refresh_loaded_managers(plan)):
            with history_write_lock(self.data_root):
                self._commit_candidate(result, candidate, before, after, manifest_payload, progress_callback, plan)

        self.logger.info(
            "爬虫数据同步完成: 装备%s条, 图片%s条, 科研期数%s条, 工作区%s",
            len(plan.library),
            len(plan.images),
            len(plan.phases),
            workspace_dir.as_posix(),
        )
        return result

    def _prepare_candidate(
        self, candidate: Path, before: Dict[str, str], tables: Dict[str, List[Dict[str, str]]],
        copy_plan: List[Tuple[Path, Path]], warnings: List[str], report: Callable[[int, str, str], None],
    ) -> Dict[str, str]:
        """候选是增量：未覆盖的旧图片保留原位，且纳入最终哈希校验。"""
        after = dict(before)
        for name, rows in tables.items():
            path = _write_csv(candidate / name, rows, TABLE_FIELDS[name])
            if _load_csv_rows(path) != rows:
                raise ValueError(f"候选表回读不一致: {name}")
            after[name] = _digest(path)

        folder = self.settings.data_images_dir_name
        for index, (source, destination) in enumerate(copy_plan, 1):
            relative = destination.relative_to(self.data_root)
            if len(relative.parts) != 3 or ".." in relative.parts or relative.parts[0] != folder:
                raise ValueError(f"图片目标越界: {relative}")
            path = _copy_image(source, candidate / relative)
            digest = _digest(path)
            if not path.stat().st_size or digest != _digest(source):
                raise ValueError(f"候选图片校验失败: {relative}")
            after[relative.as_posix()] = digest
            if index == len(copy_plan) or index % 20 == 0:
                report(45 + round(index * 35 / len(copy_plan)), f"正在准备图片 {index}/{len(copy_plan)}。", path.stem)

        self._validate_image_mappings(tables["equipment_library.csv"], tables["equipment_images.csv"],
                                      set(after), warnings)
        return after

    def _validate_image_mappings(
        self, library: Sequence[Dict[str, str]], images: Sequence[Dict[str, str]],
        available: set[str], warnings: List[str],
    ) -> None:
        """校验最终库路径；历史缺图与新增装备没有来源图分别处理。"""
        folder = self.settings.data_images_dir_name
        ids = {row["equipment_id"] for row in library}
        mapped: set[str] = set()
        for row in images:
            eid = row["equipment_id"]
            path = Path(row["image_path"])
            if eid in mapped or eid not in ids or path.is_absolute() or ".." in path.parts or path.stem != eid:
                raise ValueError(f"图片映射冲突: {eid}={path}")
            mapped.add(eid)
            if not path.parts or path.parts[0] != folder:
                path = (self.project_root / path).relative_to(self.data_root)
            if not path.parts or path.parts[0] != folder:
                raise ValueError(f"图片映射越界: {eid}={path}")
            if path.as_posix() not in available:
                warnings.append(f"已有图片缺失: {eid}={path}")
        existing = {_sanitize_text(row["equipment_id"]) for row in self._load_current_library_rows()}
        missing = ids - mapped
        if missing - existing:
            raise ValueError(f"新装备缺少图片: {sorted(missing - existing)}")
        warnings.extend(f"已有装备缺少图片映射: {eid}" for eid in sorted(missing))

    def _commit_candidate(
        self, result: CrawlerSyncResult, candidate: Path, before: Dict[str, str], after: Dict[str, str],
        payload: Dict[str, Any], report: Callable[[int, str, str], None], plan: _SyncPlan,
    ) -> None:
        """清单是提交标志。中断时结合锁指向的恢复清单与备份核对现场。"""
        workspace = result.workspace_dir
        image_dir = result.data_images_dir.name
        manifest = workspace / "crawler_sync_manifest.json"
        pending = candidate / manifest.name
        targets = [p.relative_to(self.data_root).as_posix() for p in result.copied_image_paths]
        targets.extend(name for name in TABLE_FIELDS if name in after)
        _write_json(workspace / "recovery.json", {
            "before": before, "after": after, "targets": targets,
            "absent": sorted((set(targets) | set(TABLE_FIELDS)) - before.keys()),
            "backup": str(result.backup_dir.resolve()), "images_existed": result.data_images_dir.exists(),
        })
        report(86, "正在核对候选文件。", str(workspace))
        if _snapshot(self.data_root, image_dir) != before:
            raise RuntimeError("正式数据在准备期间发生变化，停止同步")
        self._check_new_bindings(plan)
        attempted: List[str] = []
        created_dirs: List[Path] = []
        try:
            for name in targets:
                source, target = candidate / name, self.data_root / name
                if name == "special_equipment.csv":
                    report(92, "正在同步特殊装备 ID。", name)
                if _digest(source) != after[name]:
                    raise RuntimeError(f"候选文件被修改: {name}")
                if (_digest(target) if target.exists() else None) != before.get(name):
                    raise RuntimeError(f"正式文件被修改: {name}")
                for parent in reversed(target.relative_to(self.data_root).parents):
                    directory = self.data_root / parent
                    if not directory.exists():
                        directory.mkdir()
                        created_dirs.append(directory)
                attempted.append(name)
                os.replace(source, target)
            _write_json(pending, payload)
            if json.loads(pending.read_text(encoding="utf-8")) != payload:
                raise RuntimeError("同步清单回读失败")
            report(100, "正在确认同步结果。", str(manifest))
            if _snapshot(self.data_root, image_dir) != after:
                raise RuntimeError("落盘哈希与候选不一致")
            self._check_new_bindings(plan)
            os.replace(pending, manifest)
        except BaseException as exc:
            # 替换完成后才收到异常时，已发布的清单仍是提交凭据。
            if manifest.exists():
                try:
                    if (not pending.exists() and json.loads(manifest.read_text(encoding="utf-8")) == payload
                            and _snapshot(self.data_root, image_dir) == after):
                        result.warnings.append(f"清单已发布，已确认提交成功: {exc}")
                        return
                except (OSError, ValueError):
                    pass
                raise SyncRecoveryError(f"提交状态不明确，保留锁与备份: {result.backup_dir}") from exc
            try:
                _restore_changes(self.data_root, result.backup_dir, before, after, attempted, created_dirs, image_dir)
            except BaseException as recovery:
                raise SyncRecoveryError(f"同步失败: {exc}；恢复失败: {recovery}；备份: {result.backup_dir}") from recovery
            raise


def _load_rarity_folder_map() -> Dict[str, str]:
    """从配置中读取稀有度文件夹映射，缺省时回退到默认值。"""
    loader = get_config_loader()
    config = loader.get_config("crawler", "equipment_crawler") or {}
    mapping = dict(DEFAULT_RARITY_FOLDER_MAP)
    mapping.update({str(key): str(value) for key, value in config.get("rarity_folder_map", {}).items()})
    return mapping


def get_crawler_data_synchronizer() -> CrawlerDataSynchronizer:
    """获取全局同步器实例。"""
    return CrawlerDataSynchronizer()
