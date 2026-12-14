"""01-E 基础库的显式离线迁移。普通爬虫同步不调用本模块。"""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
from typing import Callable

from . import crawler_sync as sync
from .equipment_identity import SYNC_LOCK_NAME, EquipmentIdentity, HistoryState


# 发布包的信任锚。替换发布包时须重新审核清单，不从待迁移库推断授权。
SEED_MANIFEST_SHA256 = "2243175773ba6b305fff03fc662e85f27038d4236169b300a51b73451c1965cc"
_LEGACY = {row[0]: row for row in sync._LEGACY_ROWS}
_OLD_IMAGE_PATHS = {"S1-001": "", "S1-002": "img/b.png"}


def _table(data: Path, name: str) -> list[dict[str, str]]:
    fields = sync.TABLE_FIELDS[name]
    with (data / name).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if reader.fieldnames != fields:
            raise ValueError(f"迁移表头异常: {name}")
        rows = list(reader)
    if any(None in row or None in row.values() for row in rows):
        raise ValueError(f"迁移记录不完整: {name}")
    return rows


def _retained(library: list[dict[str, str]]) -> list[dict[str, str]]:
    sync._identity_index(library, "迁移前装备库")
    found = set()
    retained = []
    for row in library:
        eid = row["equipment_id"]
        if eid not in _LEGACY:
            retained.append(row)
        elif tuple(row[key] for key in sync.CSV_LIBRARY_FIELDNAMES) != _LEGACY[eid]:
            raise ValueError(f"迁移冲突，旧编号身份不符: {eid}={row['name']}")
        else:
            found.add(eid)
    if found and found != _LEGACY.keys():
        raise ValueError("迁移冲突，旧版残留指纹不完整，请人工核对")
    return retained


def _check_history(data: Path, retained_ids: frozenset[str]) -> None:
    # 按移除后的绑定集检查保留号，不能拿当前仍绑定的两个编号自证安全。
    batch = EquipmentIdentity(data, retained_ids)
    if batch.state not in (HistoryState.EMPTY, HistoryState.READY):
        raise ValueError(f"迁移停止，历史状态无法确认: {batch.state}")
    conflicts = batch.referenced_ids.intersection(_LEGACY)
    if conflicts:
        raise ValueError("迁移冲突，存在历史引用，保留原库: " + ", ".join(sorted(conflicts)))
    if not _LEGACY.keys() <= batch.reserved_ids:
        raise ValueError("迁移停止，旧编号保护未生效")


class _SeedMigration(sync.CrawlerDataSynchronizer):
    """复用现有备份、恢复、发布清单和 05-E 缓存事务，仅替换计划来源。"""

    def __init__(self, project_root: Path, seed: Path):
        super().__init__(
            project_root=project_root, config_data={"output": {"workdir_base_dir": "workdir/seed_migration"}},
        )
        self.seed = seed
        self.expected: dict[str, str] = {}

    def _check_new_bindings(self, plan: sync._SyncPlan) -> None:
        # 父类在持有历史锁、首次替换前及发布清单前各调用一次。
        super()._check_new_bindings(plan)
        _check_history(self.data_root, plan.bound_ids)

    def _plan_sync(self, equipment_run_dir: Path, research_run_dir: Path) -> sync._SyncPlan:
        old = _table(self.data_root, "equipment_library.csv")
        retained = _retained(old)
        if len(retained) == len(old):
            raise ValueError("预检后旧库已变化，停止迁移")
        ids = frozenset(row["equipment_id"] for row in retained)
        _check_history(self.data_root, ids)

        manifest = (self.seed / "seed_manifest.json").read_bytes()
        if hashlib.sha256(manifest).hexdigest() != SEED_MANIFEST_SHA256:
            raise ValueError("基础库发布清单 SHA256 不符")
        self.expected = {key.removeprefix("data/"): value for key, value in json.loads(manifest)["files"].items()}
        source = self.seed / "data"
        if sync._snapshot(source, "images") != self.expected:
            raise ValueError("基础库四表或图片与发布清单不符")
        library = _table(source, "equipment_library.csv")
        images = _table(source, "equipment_images.csv")
        phases = _table(source, "research_phases.csv")
        special = _table(source, "special_equipment.csv")
        sync._identity_index(library, "发布库")
        if {r["equipment_id"]: r for r in library} != {r["equipment_id"]: r for r in retained}:
            raise ValueError("迁移冲突，共同装备身份或范围变化")

        research = [row for row in library if row["equipment_id"].startswith("S")]
        sync._check_phase_links(phases, research, library, self.data_root)
        old_phases = _table(self.data_root, "research_phases.csv")
        unique_phases = {p["phase_number"] for p in old_phases}
        if any(row not in phases for row in old_phases) or len(unique_phases) != len(old_phases):
            raise ValueError("迁移冲突，原有科研期关联变化")
        warnings = []
        previous = _table(self.data_root, "special_equipment.csv")
        if any(row["equipment_id"] in _LEGACY for row in previous) or (
            self._plan_special_equipment(library, previous, warnings) != special
        ):
            raise ValueError("迁移冲突，特殊装备清单存在自定义记录或关联")

        paths = {row["equipment_id"]: row["image_path"] for row in images}
        if paths.keys() != ids or len(images) != len(ids):
            raise ValueError("基础库图片与装备未一一对应")
        previous = _table(self.data_root, "equipment_images.csv")
        if len(previous) != len(ids) or {row["equipment_id"] for row in previous} != ids:
            raise ValueError("迁移冲突，原有图片关联范围变化")
        for row in previous:
            eid, path = row["equipment_id"], row["image_path"]
            if path not in (paths[eid], _OLD_IMAGE_PATHS.get(eid)):
                raise ValueError(f"迁移冲突，图片路径异常: {eid}")
        copies = []
        for eid, path in paths.items():
            rel = Path(path)
            if rel.parts[:2] != ("data", "images") or len(rel.parts) != 4 or ".." in rel.parts or rel.stem != eid:
                raise ValueError(f"基础库图片路径无效: {eid}")
            target = self.project_root / rel
            if not target.is_file() or sync._digest(target) != self.expected[rel.relative_to("data").as_posix()]:
                copies.append((self.seed / rel, target))
        warnings.append("旧版未归属行仅在备份校验通过后移除: " + ", ".join(sorted(_LEGACY)))
        return sync._SyncPlan(library, images, phases, special, copies, warnings, ids, ())

    def _prepare_candidate(self, *args, **kwargs) -> dict[str, str]:
        after = super()._prepare_candidate(*args, **kwargs)
        if any(after.get(name) != digest for name, digest in self.expected.items()):
            raise ValueError("迁移候选与已核准的基础库不一致")
        return after


def migrate_legacy_seed(
    project_root: Path, seed_dir: Path, *, apply: bool = False,
    progress_callback: Callable[[int, str, str], object] | None = None,
) -> dict:
    """默认只预检。确认后用相同参数并指定 apply=True，重新核查再提交。"""
    root, seed = Path(project_root).resolve(), Path(seed_dir).resolve()
    data = root / "data"
    if data.is_symlink() or data.is_junction() or root.is_relative_to(seed) or seed.is_relative_to(data):
        raise ValueError("迁移目标与发布包必须独立")
    lock = data / SYNC_LOCK_NAME
    if lock.exists() or lock.is_symlink():
        raise RuntimeError("同步进行中或上次中断，请先核对锁和备份")
    old = _table(data, "equipment_library.csv")
    if len(_retained(old)) == len(old):
        return {"status": "no_legacy", "removed_ids": []}
    task = _SeedMigration(root, seed)
    if apply is not True:
        return {"status": "preview", "planned_ids": sorted(_LEGACY), **task.preflight(seed, seed)}
    result = task.sync(equipment_run_dir=seed, research_run_dir=seed, progress_callback=progress_callback)
    return {"status": "migrated", "removed_ids": sorted(_LEGACY), **result.to_manifest()}
