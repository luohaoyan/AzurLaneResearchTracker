"""装备编号保护。每次预检或提交用目标库的当前编号新建一个批次。"""

import csv
import os
import re
import stat
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from enum import StrEnum
from pathlib import Path


RESERVED_IDS = frozenset({"S1-007", "G0754"})
_FIELDS = {"equipment_id", "equipment_count", "fragment_count"}
_SERIAL = re.compile(r"G([0-9]+)|S([1-9][0-9]*)-([0-9]{3})")
_EMPTY_MARKER = ".confirmed-empty-v1"
_EMPTY_CONTENT = b"AzurLaneResearchTracker:confirmed-empty:1\n"
_PENDING = ".history-write-pending"
_BUSY = "历史档案正在写入，请稍后重试"
SYNC_LOCK_NAME = ".crawler-sync.lock"
_held_archives = threading.local()


@contextmanager
def history_write_lock(data_dir: Path) -> Iterator[None]:
    """按数据根目录互斥，覆盖所有日期和空档案确认。进程退出由系统释放锁。"""
    info = data_dir.stat()
    key = info.st_dev, info.st_ino
    active = getattr(_held_archives, "active", frozenset())
    if key in active:
        raise BlockingIOError(_BUSY)
    _held_archives.active = active | {key}
    try:
        with _process_lock(data_dir, info):
            yield
    finally:
        _held_archives.active = active


@contextmanager
def _process_lock(data_dir: Path, info: os.stat_result) -> Iterator[None]:
    if os.name != "nt":
        import fcntl

        descriptor = os.open(data_dir, os.O_RDONLY | os.O_DIRECTORY)
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise BlockingIOError(_BUSY) from exc
            yield
        finally:
            os.close(descriptor)
        return

    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)

    # 使用目录身份，避免路径大小写或别名将同一个档案分成两把锁。
    name = rf"Global\AzurLaneHistory-{info.st_dev:x}-{info.st_ino:x}"
    handle = kernel.CreateMutexW(None, False, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        result = kernel.WaitForSingleObject(handle, 0)
        if result == 0x102:  # WAIT_TIMEOUT
            raise BlockingIOError(_BUSY)
        # WAIT_ABANDONED 已取得所有权；仍须正常预检，不能跳过中断标记。
        if result not in (0, 0x80):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            kernel.ReleaseMutex(handle)
    finally:
        kernel.CloseHandle(handle)


class EquipmentBindingError(ValueError):
    """当前正式库不能证明用户选中的装备身份。"""


def verify_equipment_binding(data_dir: Path, equipment_id: str, expected_name: str) -> None:
    """调用方必须持有档案锁，并保持到历史写入结束。"""
    try:
        (data_dir / SYNC_LOCK_NAME).lstat()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise EquipmentBindingError("无法核对同步状态，请检查权限后刷新装备库") from exc
    else:
        raise EquipmentBindingError("装备库正在同步或上次同步中断，请确认同步或恢复完成后刷新重试")

    library = data_dir / "equipment_library.csv"
    fields = {"equipment_id", "name", "rarity_id", "type"}
    bindings = {}
    names = set()
    try:
        if not stat.S_ISREG(library.lstat().st_mode):
            raise ValueError("装备库不是普通文件")
        with library.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream, strict=True)
            header = reader.fieldnames or []
            if len(header) != len(fields) or set(header) != fields:
                raise ValueError("装备库表头异常")
            for row in reader:
                if None in row or any(value is None or "\x00" in value for value in row.values()):
                    raise ValueError("装备库行格式异常")
                eid = row["equipment_id"]
                if (not re.fullmatch(r"G[0-9]{4,}|S[0-9]+-[0-9]{3}", eid)
                        or not row["name"].strip() or not row["rarity_id"].isdecimal()):
                    raise ValueError("装备库字段异常")
                if eid in bindings:
                    raise EquipmentBindingError("正式装备库编号重复，请核对并刷新装备库")
                if row["name"] in names:
                    raise EquipmentBindingError("正式装备库名称重复，请核对并刷新装备库")
                names.add(row["name"])
                bindings[eid] = row["name"]
    except EquipmentBindingError:
        raise
    except (OSError, csv.Error, ValueError) as exc:
        raise EquipmentBindingError("正式装备库缺失、损坏或无法读取，请检查并刷新装备库") from exc
    if equipment_id not in bindings:
        raise EquipmentBindingError("所选装备编号已不存在，请刷新装备库后重新选择")
    if bindings[equipment_id] != expected_name:
        raise EquipmentBindingError("所选装备编号对应的名称已变化，请刷新装备库后重新选择")


class HistoryState(StrEnum):
    NEW = "明确新装"
    EMPTY = "历史为空"
    READY = "历史已核对"
    MISSING = "历史目录缺失，无法确认引用。请恢复原目录；仅首次安装可确认新装"
    UNVERIFIED = "空历史来源未确认，请恢复原记录或核实后确认空档案"
    UNKNOWN = "历史读取失败或格式异常，无法确认引用，请检查权限或恢复备份"
    INTERRUPTED = "历史提交中断，请先核对原记录和备份，确认恢复后再清除未完成标记"


def _read_history(data_dir: Path, allow_new: bool, *,
                  populated: set[Path] | None = None) -> tuple[HistoryState, frozenset[str]]:
    """只保留编号。任一文件无法核对时丢弃部分结果，禁止将其当作完整历史。"""
    folder = data_dir / "user_records"
    ids = set()
    try:
        try:
            mode = folder.lstat().st_mode
        except FileNotFoundError:
            if allow_new and data_dir.is_dir():
                return HistoryState.NEW, frozenset()
            return HistoryState.MISSING, frozenset()
        if not stat.S_ISDIR(mode) or folder.is_junction():
            return HistoryState.UNKNOWN, frozenset()
        confirmed = False
        for path in folder.iterdir():
            if path.name == _PENDING:
                return HistoryState.INTERRUPTED, frozenset()
            if path.name == _EMPTY_MARKER:
                if not stat.S_ISREG(path.lstat().st_mode) or path.read_bytes() != _EMPTY_CONTENT:
                    return HistoryState.UNKNOWN, frozenset()
                confirmed = True
                continue
            if path.suffix.lower() != ".csv":
                continue
            if not stat.S_ISREG(path.lstat().st_mode):
                return HistoryState.UNKNOWN, frozenset()
            with path.open(encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream, strict=True)
                fields = reader.fieldnames or []
                if len(fields) != len(_FIELDS) or set(fields) != _FIELDS:
                    return HistoryState.UNKNOWN, frozenset()
                for row in reader:
                    if None in row or None in row.values():
                        return HistoryState.UNKNOWN, frozenset()
                    eid = row["equipment_id"].strip()
                    if not eid or "\x00" in eid or any(
                        int(row[key]) < 0 for key in ("equipment_count", "fragment_count")
                    ):
                        return HistoryState.UNKNOWN, frozenset()
                    ids.add(eid)
                    if populated is not None:
                        populated.add(path)
    except (OSError, csv.Error, ValueError):
        return HistoryState.UNKNOWN, frozenset()
    if ids:
        return HistoryState.READY, frozenset(ids)
    return (HistoryState.EMPTY if confirmed else HistoryState.UNVERIFIED), frozenset()


def get_history_state(data_dir: Path) -> HistoryState:
    """只读检查本地档案。目录缺失时由启动入口确认是否首次使用。"""
    return _read_history(data_dir, False)[0]


def confirm_empty_history(data_dir: Path, *, new_install: bool) -> HistoryState:
    """仅在上层独立确认后调用。新装独占创建目录，旧空档案须已存在并通过校验。

    不依据装备表判断安装来源。凭据随目录移动，重新创建的空目录不能继承确认。
    """
    data_dir = Path(data_dir)
    with history_write_lock(data_dir):
        folder = data_dir / "user_records"
        state, _ = _read_history(data_dir, False)
        if new_install is True and state == HistoryState.MISSING:
            folder.mkdir()
        elif new_install is not False or state != HistoryState.UNVERIFIED:
            raise ValueError(f"不能确认空历史：{state}")
        with (folder / _EMPTY_MARKER).open("xb") as stream:
            stream.write(_EMPTY_CONTENT)
        return HistoryState.NEW if new_install else HistoryState.EMPTY


def prepare_history_write(data_dir: Path) -> set[Path]:
    """只读预检。按非空文件判断是否删除全档最后一条，同一编号可跨日重复。"""
    populated: set[Path] = set()
    state, _ = _read_history(data_dir, False, populated=populated)
    if state not in (HistoryState.EMPTY, HistoryState.READY):
        raise ValueError(str(state))
    return populated


def commit_history_write(staged: Path, target: Path, *, last_delete: bool) -> bool:
    """提交失败抛异常；提交成功后返回中断标记是否清理完成。"""
    marker = target.parent / _EMPTY_MARKER
    pending = target.parent / _PENDING
    had_marker = marker.exists()
    if had_marker == last_delete:
        os.replace(staged, target)
        return True

    # 先阻止其他读取方信任过渡中的凭据，再切换凭据，最后提交 CSV。
    pending.touch(exist_ok=False)
    try:
        if last_delete:
            with marker.open("xb") as stream:
                stream.write(_EMPTY_CONTENT)
                stream.flush()
                os.fsync(stream.fileno())
        else:
            marker.unlink()
        os.replace(staged, target)
    except Exception:
        if not staged.exists():
            # 无法证明替换没有发生，不恢复旧凭据，保留中断标记供核查。
            raise
        if last_delete:
            marker.unlink(missing_ok=True)
        elif not marker.exists():
            with marker.open("xb") as stream:
                stream.write(_EMPTY_CONTENT)
        pending.unlink()
        raise
    try:
        pending.unlink()
    except OSError:
        return False
    return True


class EquipmentIdentity:
    """bound_ids 必须来自目标现库，不能传入待写入的 stage。

    旧参数 confirmed_new_install 仅供无绑定新装的单次预览，不持久化。
    安装流程请先调用 confirm_empty_history，预置库和空库都可使用。
    复用旧编号前由调用方核实装备身份；claim 和 allocate 仅供新增。
    """

    def __init__(self, data_dir: Path, bound_ids: Iterable[str], *,
                 confirmed_new_install: bool = False) -> None:
        self.bound_ids = frozenset(eid.strip() for eid in bound_ids)
        self.reserved_ids = RESERVED_IDS - self.bound_ids
        self.state, self.referenced_ids = _read_history(
            Path(data_dir), confirmed_new_install is True and not self.bound_ids
        )
        self.orphan_ids = self.referenced_ids - self.bound_ids
        self.batch_ids: set[str] = set()
        self._max_seq: dict[int, int] = {}
        for eid in self.bound_ids:
            self._track(eid)

    def _track(self, eid: str) -> None:
        match = _SERIAL.fullmatch(eid)
        if match:
            phase = int(match[2] or 0)
            seq = int(match[1] or match[3])
            self._max_seq[phase] = max(self._max_seq.get(phase, 0), seq)

    def _require_history(self) -> None:
        if self.state not in (HistoryState.NEW, HistoryState.EMPTY, HistoryState.READY):
            raise ValueError(f"{self.state}，停止分配新装备编号")

    def claim(self, equipment_id: str) -> str:
        """检查并占用指定新编号；拒绝时不自动换号。"""
        self._require_history()
        eid = equipment_id.strip()
        if not eid or "\x00" in eid:
            raise ValueError("装备编号无效")
        if eid in self.bound_ids:
            raise ValueError("装备编号已绑定")
        if eid in self.batch_ids:
            raise ValueError("装备编号已在本批占用")
        if eid in self.orphan_ids:
            raise ValueError("装备编号仍有历史引用")
        if eid in self.reserved_ids:
            raise ValueError("装备编号已保留")
        self._track(eid)
        self.batch_ids.add(eid)
        return eid

    def allocate(self, phase: int = 0) -> str:
        """0 为通用，正整数为科研期数。从本期最大已用序号后连续寻找空位。"""
        if type(phase) is not int or phase < 0:
            raise ValueError(f"装备期数无效: {phase}")
        self._require_history()
        seq = self._max_seq.get(phase, 0) + 1
        while not phase or seq <= 999:
            eid = f"S{phase}-{seq:03d}" if phase else f"G{seq:04d}"
            if eid not in self.reserved_ids and eid not in self.orphan_ids:
                return self.claim(eid)
            seq += 1
        raise ValueError("该期科研装备三位序号已用尽")
