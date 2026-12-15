"""High-speed queueable copy/move engine for SuperWagMak v1.3."""

from __future__ import annotations

import ctypes
import json
import os
import queue
import shutil
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Literal

from config import (
    AppConfig,
    CollisionPolicy,
    CopyEndAction,
    ErrorPolicy,
    resolve_unique_rename,
)

TaskMode = Literal["copy", "move"]
TaskState = Literal[
    "idle",
    "listing",
    "running",
    "paused",
    "cancelling",
    "done",
    "done_errors",
    "cancelled",
]


@dataclass
class CopyItem:
    source: Path
    dest: Path
    size: int = 0
    is_dir: bool = False
    status: str = "pending"  # pending | copying | done | skipped | error
    bad_bytes: int = 0


@dataclass
class ErrorLogEntry:
    timestamp: str
    action: str
    target: str
    error_text: str


@dataclass
class DiskSpaceIssue:
    volume: str
    required: int
    free: int
    missing: int


@dataclass
class CopyStats:
    state: TaskState = "idle"
    current_index: int = 0
    total_files: int = 0
    current_file_bytes: int = 0
    current_file_total: int = 0
    total_bytes_copied: int = 0
    total_bytes: int = 0
    speed_bps: float = 0.0
    eta_seconds: float | None = None
    current_source: str = ""
    current_dest: str = ""
    listing_folder: str = ""


@dataclass
class CollisionDecision:
    action: Literal[
        "skip",
        "resume",
        "overwrite",
        "overwrite_if_different",
        "rename_new",
        "rename_old",
        "custom_rename",
        "cancel",
    ]
    always: bool = False
    custom_dest: Path | None = None
    custom_rename_old: bool = False


@dataclass
class ErrorDecision:
    action: Literal["retry", "skip", "end_of_list", "cancel"]
    always: bool = False


def format_bytes(num_bytes: int | float, unit_mode: str = "auto") -> str:
    val = float(max(0, num_bytes))
    if unit_mode == "bytes":
        return f"{int(val):,} B"
    if unit_mode == "kb":
        return f"{val / 1024.0:,.1f} KB"
    if unit_mode == "mb":
        return f"{val / (1024.0 ** 2):,.2f} MB"
    if unit_mode == "gb":
        return f"{val / (1024.0 ** 3):,.2f} GB"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.0f} {unit}" if unit == "B" else f"{val:.2f} {unit}"
        val /= 1024.0
    return f"{val:.2f} TB"


def format_speed(bytes_per_sec: float) -> str:
    val = float(max(0.0, bytes_per_sec))
    if val < 1024.0:
        return f"{val:.0f} B/Sec"
    val /= 1024.0
    if val < 1024.0:
        return f"{val:.1f} KB/Sec" if val < 10.0 else f"{val:.0f} KB/Sec"
    val /= 1024.0
    if val < 1024.0:
        return f"{val:.1f} MB/Sec" if val < 100.0 else f"{val:.0f} MB/Sec"
    val /= 1024.0
    return f"{val:.2f} GB/Sec" if val < 10.0 else f"{val:.1f} GB/Sec"


def format_duration(seconds: float | None) -> str:
    if seconds is None or seconds < 0 or seconds > 86400 * 30:
        return "--:--:--"
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def _win_copy_attributes(src: Path, dst: Path) -> None:
    if os.name != "nt":
        return
    try:
        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(src))
        if attrs != -1:
            ctypes.windll.kernel32.SetFileAttributesW(str(dst), attrs)
    except Exception:
        pass


def _win_clear_attributes(path: Path) -> None:
    """Clear Hidden/System/ReadOnly attributes on Windows so overwrite/unlink succeeds on desktop.ini/.inf files."""
    if os.name != "nt":
        return
    try:
        if path.exists():
            ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x80)  # FILE_ATTRIBUTE_NORMAL
    except Exception:
        pass


def is_network_path(path: Path) -> bool:
    """Return True if path is a UNC share (\\\\server\\share) or a mapped network drive (DRIVE_REMOTE)."""
    s = str(path)
    if s.startswith("\\\\"):
        return True
    if os.name == "nt":
        drv = path.drive
        if drv and len(drv) >= 2 and drv[1] == ":":
            try:
                drive_type = ctypes.windll.kernel32.GetDriveTypeW(drv + "\\")
                return drive_type == 4  # DRIVE_REMOTE
            except Exception:
                pass
    return False


def _get_volume_free_space(path: Path) -> int:
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    if os.name == "nt":
        free_bytes = ctypes.c_ulonglong(0)
        total_bytes = ctypes.c_ulonglong(0)
        avail_bytes = ctypes.c_ulonglong(0)
        res = ctypes.windll.kernel32.GetDiskFreeSpaceExW(
            str(probe),
            ctypes.byref(avail_bytes),
            ctypes.byref(total_bytes),
            ctypes.byref(free_bytes),
        )
        if res:
            return avail_bytes.value
    return shutil.disk_usage(probe).free


class CopyEngine:
    """Thread-safe copy/move worker with pause, throttle, collision, and error handling."""

    def __init__(
        self,
        mode: TaskMode,
        sources: list[Path],
        dest_dir: Path,
        config: AppConfig,
        on_collision: Callable[[CopyItem, Path], CollisionDecision] | None = None,
        on_error: Callable[[CopyItem, str, str], ErrorDecision] | None = None,
        on_disk_space: Callable[[list[DiskSpaceIssue]], bool] | None = None,
    ) -> None:
        self.mode: TaskMode = mode
        self.initial_sources: list[Path] = [Path(s) for s in sources]
        self.dest_dir: Path = Path(dest_dir)
        self.config: AppConfig = config

        # Per-task policies (initialized from AppConfig defaults)
        self.collision_policy: CollisionPolicy = config.default_collision_policy
        self.error_policy: ErrorPolicy = config.default_error_policy
        self.copy_end_action: CopyEndAction = config.default_copy_end
        self.speed_limit_enabled: bool = config.speed_limit_enabled
        self.speed_limit_kbps: int = config.speed_limit_kbps
        self.bad_disk_recovery: bool = config.bad_disk_recovery
        self._reusable_buf: bytearray | None = None
        self._created_dirs: set[Path] = set()

        # Callbacks (may block waiting on UI thread)
        self.on_collision = on_collision
        self.on_error = on_error
        self.on_disk_space = on_disk_space

        self._lock = threading.RLock()
        self.items: list[CopyItem] = []
        self.error_log: list[ErrorLogEntry] = []
        self.stats = CopyStats(state="idle")
        self._speed_window_bytes: int = 0

        self._pause_event = threading.Event()
        self._pause_event.set()  # set = running, clear = paused
        self._cancel_event = threading.Event()
        self._skip_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._speed_samples: deque[tuple[float, int]] = deque()
        self._source_dirs_to_cleanup: list[Path] = []

    @property
    def is_paused(self) -> bool:
        return not self._pause_event.is_set()

    @property
    def is_finished(self) -> bool:
        return self.stats.state in ("done", "done_errors", "cancelled")

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, daemon=True, name="SuperWagMakCopyWorker")
        self._thread.start()

    def wait(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout=timeout)

    def pause(self) -> None:
        self._pause_event.clear()
        with self._lock:
            if self.stats.state == "running":
                self.stats.state = "paused"

    def resume(self) -> None:
        with self._lock:
            if self.stats.state == "paused":
                self.stats.state = "running"
        self._pause_event.set()

    def toggle_pause(self) -> bool:
        if self.is_paused:
            self.resume()
            return False
        self.pause()
        return True

    def skip_current(self) -> None:
        self._skip_event.set()

    def cancel(self) -> None:
        self._cancel_event.set()
        self._pause_event.set()
        with self._lock:
            if self.stats.state not in ("done", "done_errors", "cancelled"):
                self.stats.state = "cancelling"

    # ------------------------------------------------------------------
    # Queue manipulation
    # ------------------------------------------------------------------
    def get_items_snapshot(self) -> list[CopyItem]:
        with self._lock:
            return list(self.items)

    def get_errors_snapshot(self) -> list[ErrorLogEntry]:
        with self._lock:
            return list(self.error_log)

    def clear_errors(self) -> None:
        with self._lock:
            self.error_log.clear()

    def add_paths(self, paths: list[Path], dest_dir: Path | None = None) -> int:
        target_dest = dest_dir or self.dest_dir
        new_items = self._scan_sources(paths, target_dest)
        with self._lock:
            self.items.extend(new_items)
            self._recalculate_totals_locked()
        return len(new_items)

    def remove_indices(self, indices: list[int]) -> None:
        with self._lock:
            idx_set = set(indices)
            kept: list[CopyItem] = []
            for i, item in enumerate(self.items):
                if i in idx_set and item.status == "pending":
                    continue
                kept.append(item)
            self.items = kept
            self._recalculate_totals_locked()

    def clear_pending(self) -> None:
        with self._lock:
            self.items = [item for item in self.items if item.status != "pending"]
            self._recalculate_totals_locked()

    def move_indices(self, indices: list[int], direction: Literal["top", "up", "down", "bottom"]) -> None:
        with self._lock:
            # Only reorder pending items after any non-pending prefix
            first_pending = 0
            while first_pending < len(self.items) and self.items[first_pending].status != "pending":
                first_pending += 1
            prefix = self.items[:first_pending]
            tail = self.items[first_pending:]
            sel = sorted(i - first_pending for i in indices if i >= first_pending)
            if not sel or not tail:
                return
            sel_set = set(sel)
            selected_items = [tail[i] for i in sel]
            other_items = [item for i, item in enumerate(tail) if i not in sel_set]

            if direction == "top":
                new_tail = selected_items + other_items
            elif direction == "bottom":
                new_tail = other_items + selected_items
            elif direction == "up":
                new_tail = list(tail)
                for i in sel:
                    if i > 0 and (i - 1) not in sel_set:
                        new_tail[i - 1], new_tail[i] = new_tail[i], new_tail[i - 1]
                        sel_set.remove(i)
                        sel_set.add(i - 1)
            else:  # down
                new_tail = list(tail)
                for i in reversed(sel):
                    if i < len(new_tail) - 1 and (i + 1) not in sel_set:
                        new_tail[i + 1], new_tail[i] = new_tail[i], new_tail[i + 1]
                        sel_set.remove(i)
                        sel_set.add(i + 1)
            self.items = prefix + new_tail

    def sort_pending(self, key: Literal["src_path", "src_name", "dest_path", "size", "ext"], reverse: bool = False) -> None:
        with self._lock:
            first_pending = 0
            while first_pending < len(self.items) and self.items[first_pending].status != "pending":
                first_pending += 1
            prefix = self.items[:first_pending]
            tail = self.items[first_pending:]
            key_fn = {
                "src_path": lambda x: str(x.source).lower(),
                "src_name": lambda x: x.source.name.lower(),
                "dest_path": lambda x: str(x.dest).lower(),
                "size": lambda x: x.size,
                "ext": lambda x: x.source.suffix.lower(),
            }[key]
            tail.sort(key=key_fn, reverse=reverse)
            self.items = prefix + tail

    def save_scl(self, path: Path) -> None:
        with self._lock:
            payload = {
                "format": "SuperWagMak-SCL-1.3",
                "mode": self.mode,
                "dest_dir": str(self.dest_dir),
                "items": [
                    {
                        "source": str(it.source),
                        "dest": str(it.dest),
                        "size": it.size,
                        "is_dir": it.is_dir,
                        "status": it.status,
                    }
                    for it in self.items
                ],
            }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)

    def load_scl(self, path: Path) -> int:
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)
        loaded: list[CopyItem] = []
        for raw in payload.get("items", []):
            src = Path(raw["source"])
            dst = Path(raw["dest"])
            size = int(raw.get("size", 0))
            is_dir = bool(raw.get("is_dir", False))
            status = raw.get("status", "pending")
            if status in ("copying",):
                status = "pending"
            loaded.append(CopyItem(source=src, dest=dst, size=size, is_dir=is_dir, status=status))
        with self._lock:
            self.items.extend(loaded)
            self._recalculate_totals_locked()
        return len(loaded)

    def _recalculate_totals_locked(self) -> None:
        file_items = [it for it in self.items if not it.is_dir]
        self.stats.total_files = len(file_items)
        self.stats.total_bytes = sum(it.size for it in file_items)

    # ------------------------------------------------------------------
    # Scanning & Disk Space
    # ------------------------------------------------------------------
    def _scan_sources(self, sources: list[Path], dest_dir: Path) -> list[CopyItem]:
        result: list[CopyItem] = []
        for src in sources:
            if self._cancel_event.is_set():
                break
            if not src.exists():
                self._log_error("Listing", str(src), "Source path does not exist")
                continue
            if src.is_file():
                try:
                    sz = src.stat().st_size
                except OSError as exc:
                    self._log_error("Listing", str(src), str(exc))
                    sz = 0
                result.append(CopyItem(source=src, dest=dest_dir / src.name, size=sz, is_dir=False))
            elif src.is_dir():
                base_dest = dest_dir / src.name
                try:
                    src_res = src.resolve()
                    dst_res = base_dest.resolve()
                    same_dir = dst_res == src_res
                    is_sub = (not same_dir) and dst_res.is_relative_to(src_res)
                except OSError:
                    same_dir = str(base_dest).lower() == str(src).lower()
                    src_low = str(src).lower().rstrip("\\/") + "\\"
                    is_sub = (not same_dir) and str(base_dest).lower().startswith(src_low)
                if is_sub:
                    self._log_error(
                        self.mode.capitalize(),
                        str(src),
                        f"Cannot {self.mode} a folder into its own subfolder ({base_dest})",
                    )
                    continue
                if same_dir:
                    if self.mode == "move":
                        continue
                    cand = dest_dir / f"{src.name} - Copy"
                    n = 2
                    while cand.exists():
                        cand = dest_dir / f"{src.name} - Copy ({n})"
                        n += 1
                    base_dest = cand
                else:
                    self._source_dirs_to_cleanup.append(src)
                for root, dirs, files in os.walk(
                    src,
                    onerror=lambda e: self._log_error("Listing", getattr(e, "filename", None) or str(src), str(e)),
                ):
                    if self._cancel_event.is_set():
                        break
                    root_p = Path(root)
                    with self._lock:
                        self.stats.listing_folder = str(root_p)
                    rel = root_p.relative_to(src)
                    target_root = base_dest / rel if str(rel) != "." else base_dest
                    if not files and not dirs:
                        result.append(CopyItem(source=root_p, dest=target_root, size=0, is_dir=True))
                    for fname in files:
                        fpath = root_p / fname
                        try:
                            sz = fpath.stat().st_size
                        except OSError as exc:
                            self._log_error("Listing", str(fpath), str(exc))
                            sz = 0
                        result.append(CopyItem(source=fpath, dest=target_root / fname, size=sz, is_dir=False))
        return result

    def check_disk_space(self) -> list[DiskSpaceIssue]:
        required_by_vol: dict[str, int] = {}
        sample_path_by_vol: dict[str, Path] = {}
        with self._lock:
            for item in self.items:
                if item.is_dir or item.status != "pending":
                    continue
                # If moving on same drive, no extra space needed
                if self.mode == "move" and item.source.drive.lower() == item.dest.drive.lower() and item.dest.drive:
                    continue
                vol = item.dest.drive or str(item.dest.anchor) or "/"
                required_by_vol[vol] = required_by_vol.get(vol, 0) + item.size
                sample_path_by_vol.setdefault(vol, item.dest.parent)

        issues: list[DiskSpaceIssue] = []
        for vol, req in required_by_vol.items():
            try:
                free = _get_volume_free_space(sample_path_by_vol[vol])
                if req > free:
                    issues.append(DiskSpaceIssue(volume=vol, required=req, free=free, missing=req - free))
            except Exception:
                pass
        return issues

    def _log_error(self, action: str, target: str, error_text: str) -> None:
        entry = ErrorLogEntry(
            timestamp=datetime.now().strftime("%H:%M:%S"),
            action=action,
            target=target,
            error_text=error_text,
        )
        with self._lock:
            self.error_log.append(entry)

    # ------------------------------------------------------------------
    # Worker execution
    # ------------------------------------------------------------------
    def _run(self) -> None:
        with self._lock:
            self.stats.state = "listing"
        scanned = self._scan_sources(self.initial_sources, self.dest_dir)
        with self._lock:
            self.items.extend(scanned)
            self._recalculate_totals_locked()

        if self._cancel_event.is_set():
            with self._lock:
                self.stats.state = "cancelled"
            return

        if self.config.fast_free_space_check:
            issues = self.check_disk_space()
            if issues and self.on_disk_space is not None:
                proceed = self.on_disk_space(issues)
                if not proceed:
                    self._cancel_event.set()
                    with self._lock:
                        self.stats.state = "cancelled"
                    return

        with self._lock:
            self.stats.state = "paused" if self.is_paused else "running"

        while True:
            self._pause_event.wait()
            if self._cancel_event.is_set():
                break

            with self._lock:
                # Always pick the topmost pending item in the list
                item: CopyItem | None = None
                for cand in self.items:
                    if cand.status == "pending":
                        item = cand
                        break
                if item is None:
                    break
                item.status = "copying"
                self._skip_event.clear()
                self.stats.current_source = str(item.source)
                self.stats.current_dest = str(item.dest)
                self.stats.current_file_bytes = 0
                self.stats.current_file_total = item.size
                if not item.is_dir:
                    self.stats.current_index += 1

            if item.is_dir:
                try:
                    item.dest.mkdir(parents=True, exist_ok=True)
                    item.status = "done"
                except OSError as exc:
                    self._log_error("CreateDir", str(item.dest), str(exc))
                    item.status = "error"
                continue

            outcome = self._process_file_item(item)
            if outcome == "end_of_list":
                with self._lock:
                    item.status = "pending"
                    if item in self.items:
                        self.items.remove(item)
                        self.items.append(item)
                    self.stats.current_index = max(0, self.stats.current_index - 1)
                continue

        # Cleanup empty source dirs on move
        if self.mode == "move" and not self._cancel_event.is_set():
            for sdir in reversed(self._source_dirs_to_cleanup):
                for root, dirs, files in os.walk(sdir, topdown=False):
                    try:
                        if not os.listdir(root):
                            os.rmdir(root)
                    except OSError:
                        pass

        with self._lock:
            if self._cancel_event.is_set():
                self.stats.state = "cancelled"
            elif self.error_log:
                self.stats.state = "done_errors"
            else:
                self.stats.state = "done"
            self.stats.speed_bps = 0.0
            self.stats.eta_seconds = 0.0 if self.stats.state in ("done", "done_errors") else None

        if self.config.error_log_auto_save and self.error_log:
            self._auto_save_error_log()

    def write_transfer_log(self, path: Path | None = None) -> Path:
        """Write a complete transfer & error log (used by Shutdown-with-log and manual export)."""
        ts_stamp = time.strftime("%Y%m%d_%H%M%S")
        if path is None:
            base = self.dest_dir if self.dest_dir.exists() else Path.home()
            out = base / f"FlashCopier_log_{ts_stamp}.txt"
        else:
            out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            st = self.stats
            items = list(self.items)
            errs = list(self.error_log)
        lines = [
            f"FlashCopier Transfer Log — {time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"Mode: {self.mode.upper()} | Destination: {self.dest_dir}",
            f"State: {st.state} | Files: {st.current_index}/{st.total_files} | Bytes: {st.total_bytes_copied}/{st.total_bytes}",
            "-" * 72,
            "ITEMS:",
        ]
        for it in items:
            lines.append(f"  [{it.status.upper():7s}] {it.source} -> {it.dest} ({it.size} B)")
        if errs:
            lines.append("-" * 72)
            lines.append(f"ERRORS ({len(errs)}):")
            for e in errs:
                lines.append(f"  [{e.timestamp}] {e.action} | {e.target} | {e.error_text}")
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return out

    def _auto_save_error_log(self) -> None:
        try:
            mode = self.config.error_log_auto_save_mode
            if mode == "dest":
                base = self.dest_dir
            elif mode == "source" and self.initial_sources:
                base = self.initial_sources[0].parent
            else:
                base = Path(self.config.error_log_file_name).parent
            base.mkdir(parents=True, exist_ok=True)
            out = base / Path(self.config.error_log_file_name).name
            with open(out, "w", encoding="utf-8") as f:
                for e in self.error_log:
                    f.write(f"[{e.timestamp}] {e.action} | {e.target} | {e.error_text}\n")
        except Exception:
            pass

    def _process_file_item(self, item: CopyItem) -> str:
        retry_attempts = 0
        while True:
            self._pause_event.wait()
            if self._cancel_event.is_set():
                item.status = "skipped"
                return "cancelled"
            if self._skip_event.is_set():
                item.status = "skipped"
                return "skipped"

            # Fast same-volume move optimization when destination doesn't exist
            try:
                dst_parent = item.dest.parent
                if dst_parent not in self._created_dirs:
                    dst_parent.mkdir(parents=True, exist_ok=True)
                    self._created_dirs.add(dst_parent)
                resume_offset = 0

                # Prevent self-overwrite/truncation when copying or moving into the exact same folder
                if str(item.source).lower() == str(item.dest).lower():
                    same_path = True
                elif item.source.parent == item.dest.parent and item.source.name.lower() == item.dest.name.lower():
                    same_path = True
                else:
                    same_path = False
                if same_path:
                    if self.mode == "move":
                        item.status = "done"
                        with self._lock:
                            self.stats.current_file_bytes = item.size
                            self.stats.total_bytes_copied += item.size
                        return "done"
                    item.dest = resolve_unique_rename(
                        item.dest.parent, item.dest.name, self.config.rename_new_pattern
                    )

                dest_existed = item.dest.exists()
                if dest_existed:
                    action, custom_dest, custom_old = self._resolve_collision(item)
                    if action == "cancel":
                        self.cancel()
                        item.status = "skipped"
                        return "cancelled"
                    if action == "skip":
                        item.status = "skipped"
                        with self._lock:
                            self.stats.total_bytes_copied += item.size
                        return "skipped"
                    if action == "rename_new":
                        item.dest = resolve_unique_rename(
                            item.dest.parent, item.dest.name, self.config.rename_new_pattern
                        )
                        dest_existed = False
                    elif action == "rename_old":
                        old_target = resolve_unique_rename(
                            item.dest.parent, item.dest.name, self.config.rename_old_pattern
                        )
                        item.dest.rename(old_target)
                        dest_existed = False
                    elif action == "custom_rename" and custom_dest is not None:
                        if custom_old:
                            item.dest.rename(custom_dest)
                            dest_existed = False
                        else:
                            item.dest = custom_dest
                            dest_existed = item.dest.exists()
                    elif action == "resume":
                        dest_stat = item.dest.stat()
                        src_stat = item.source.stat()
                        if dest_stat.st_size < src_stat.st_size:
                            # Partial destination (e.g. after crash/kill): always resume from dest_stat.st_size
                            resume_offset = dest_stat.st_size
                        else:
                            same_age = (
                                self.config.resume_no_age_verification
                                or abs(src_stat.st_mtime - dest_stat.st_mtime) < 2.0
                            )
                            if same_age:
                                item.status = "done"
                                with self._lock:
                                    self.stats.total_bytes_copied += item.size
                                return "done"

                # Same-drive atomic rename for move if no resume needed (skip when Bad Disk Recovery is ON)
                if (
                    self.mode == "move"
                    and not self.bad_disk_recovery
                    and resume_offset == 0
                    and not dest_existed
                    and item.source.drive
                    and item.source.drive.lower() == item.dest.drive.lower()
                ):
                    os.replace(item.source, item.dest)
                    with self._lock:
                        self.stats.current_file_bytes = item.size
                        self.stats.total_bytes_copied += item.size
                    item.status = "done"
                    return "done"

                status = self._copy_file_chunked(item, resume_offset, dest_existed=dest_existed)
                if status == "done":
                    self._apply_metadata(item)
                    if self.mode == "move":
                        if item.bad_bytes > 0:
                            self._log_error(
                                "Move",
                                str(item.source),
                                f"Source kept untouched: {item.bad_bytes} unreadable bytes were zero-filled during recovery",
                            )
                        else:
                            _win_clear_attributes(item.source)
                            os.unlink(item.source)
                    item.status = "done"
                    return "done"
                if status == "skipped":
                    item.status = "skipped"
                return status

            except OSError as exc:
                self._log_error(self.mode.capitalize(), str(item.source), str(exc))
                decision = self._resolve_error(item, self.mode.capitalize(), str(exc))
                if decision == "retry":
                    max_r = max(1, min(10, int(self.config.max_error_retries)))
                    if self.error_policy == "retry":
                        retry_attempts += 1
                        if retry_attempts > max_r:
                            self._log_error(
                                self.mode.capitalize(),
                                str(item.source),
                                f"Stopped after {max_r} retry attempts",
                            )
                            item.status = "error"
                            return "error"
                        if self.config.copy_error_retry_interval_ms > 0:
                            time.sleep(self.config.copy_error_retry_interval_ms / 1000.0)
                    continue
                if decision == "end_of_list":
                    return "end_of_list"
                if decision == "cancel":
                    self.cancel()
                    item.status = "error"
                    return "cancelled"
                item.status = "error"
                return "error"

    @staticmethod
    def _write_all(f_dst, view: memoryview) -> None:
        total = len(view)
        written = 0
        while written < total:
            w = f_dst.write(view[written:])
            if w is None or w <= 0:
                raise OSError("Short write returned 0 bytes")
            written += w

    def _copy_file_chunked(self, item: CopyItem, resume_offset: int, dest_existed: bool = True) -> str:
        buf_size = max(65536, int(self.config.copy_buffer_size))
        copied_for_file = resume_offset
        if resume_offset > 0:
            with self._lock:
                self.stats.current_file_bytes = resume_offset
                self.stats.total_bytes_copied += resume_offset

        open_mode = "r+b" if resume_offset > 0 else "wb"
        bytes_since_throttle = 0
        throttle_window_start = time.monotonic()

        unfinished = False
        try:
            if dest_existed:
                _win_clear_attributes(item.dest)
            with open(item.source, "rb", buffering=0) as f_src, open(item.dest, open_mode, buffering=0) as f_dst:
                if resume_offset > 0:
                    f_src.seek(resume_offset)
                    f_dst.seek(resume_offset)

                if self.bad_disk_recovery:
                    return self._copy_file_bad_disk(item, f_src, f_dst, resume_offset)

                use_pipeline = (not self.speed_limit_enabled) and (item.size - resume_offset) >= 4 * 1024 * 1024
                if use_pipeline:
                    pipe_chunk = max(buf_size, 8 * 1024 * 1024)
                    pool_depth = 3
                    free_q: queue.Queue[bytearray] = queue.Queue()
                    data_q: queue.Queue[tuple[bytearray, int] | None] = queue.Queue(maxsize=pool_depth)
                    for _ in range(pool_depth):
                        free_q.put(bytearray(pipe_chunk))
                    stop_reader = threading.Event()
                    reader_err: list[BaseException] = []

                    def _reader_worker() -> None:
                        try:
                            while not stop_reader.is_set() and not self._cancel_event.is_set() and not self._skip_event.is_set():
                                self._pause_event.wait()
                                if stop_reader.is_set() or self._cancel_event.is_set() or self._skip_event.is_set():
                                    break
                                buf = free_q.get()
                                mv = memoryview(buf)
                                filled = 0
                                while filled < pipe_chunk:
                                    r = f_src.readinto(mv[filled:])
                                    if not r:
                                        break
                                    filled += r
                                if filled == 0:
                                    free_q.put(buf)
                                    break
                                data_q.put((buf, filled))
                        except BaseException as exc:
                            reader_err.append(exc)
                        finally:
                            data_q.put(None)

                    rt = threading.Thread(target=_reader_worker, daemon=True, name="FlashCopierReader")
                    rt.start()
                    try:
                        while True:
                            self._pause_event.wait()
                            if self._cancel_event.is_set():
                                unfinished = True
                                stop_reader.set()
                                return "cancelled"
                            if self._skip_event.is_set():
                                unfinished = True
                                stop_reader.set()
                                return "skipped"
                            try:
                                pkt = data_q.get(timeout=0.1)
                            except queue.Empty:
                                continue
                            if pkt is None:
                                if reader_err:
                                    raise reader_err[0]
                                break
                            buf, n = pkt
                            self._write_all(f_dst, memoryview(buf)[:n])
                            free_q.put(buf)
                            copied_for_file += n
                            now = time.monotonic()
                            with self._lock:
                                self.stats.current_file_bytes = copied_for_file
                                self.stats.total_bytes_copied += n
                                self._update_speed_locked(now, n)
                    finally:
                        stop_reader.set()
                        self._pause_event.set()
                        while not data_q.empty():
                            try:
                                data_q.get_nowait()
                            except queue.Empty:
                                break
                        rt.join(timeout=2.0)
                    return "done"

                # Single-threaded zero-copy path with ONE reusable buffer (eliminates per-file malloc churn!)
                if self._reusable_buf is None or len(self._reusable_buf) < buf_size:
                    self._reusable_buf = bytearray(buf_size)
                mv = memoryview(self._reusable_buf)[:buf_size]
                while True:
                    self._pause_event.wait()
                    if self._cancel_event.is_set():
                        unfinished = True
                        return "cancelled"
                    if self._skip_event.is_set():
                        unfinished = True
                        return "skipped"

                    n = f_src.readinto(mv)
                    if not n:
                        break
                    self._write_all(f_dst, mv[:n])
                    copied_for_file += n
                    bytes_since_throttle += n

                    now = time.monotonic()
                    with self._lock:
                        self.stats.current_file_bytes = copied_for_file
                        self.stats.total_bytes_copied += n
                        self._update_speed_locked(now, n)

                    if self.speed_limit_enabled and self.speed_limit_kbps > 0:
                        limit_bps = self.speed_limit_kbps * 1024.0
                        expected_elapsed = bytes_since_throttle / limit_bps
                        actual_elapsed = time.monotonic() - throttle_window_start
                        if expected_elapsed > actual_elapsed:
                            time.sleep(min(0.25, expected_elapsed - actual_elapsed))
                        if time.monotonic() - throttle_window_start >= self.config.throttle_interval_ms / 1000.0:
                            bytes_since_throttle = 0
                            throttle_window_start = time.monotonic()
            return "done"
        except Exception:
            unfinished = True
            raise
        finally:
            if unfinished and self.config.delete_unfinished_copies:
                is_error = not self._cancel_event.is_set() and not self._skip_event.is_set()
                if not (is_error and self.config.dont_delete_on_copy_error):
                    try:
                        if item.dest.exists():
                            item.dest.unlink()
                    except OSError:
                        pass

    def _copy_file_bad_disk(self, item: CopyItem, f_src, f_dst, resume_offset: int) -> str:
        """Sector-level recovery mode (64 KB fast reads, falling back to 4 KB sector retries & zero-fill)."""
        total_size = max(item.size, 0)
        pos = resume_offset
        item.bad_bytes = 0
        block_size = 65536
        sector_size = 4096
        sec_retries = max(1, min(10, int(self.config.bad_disk_retries)))
        block_buf = bytearray(block_size)
        block_mv = memoryview(block_buf)
        sec_buf = bytearray(sector_size)
        sec_mv = memoryview(sec_buf)
        zero_sec = bytes(sector_size)

        while pos < total_size or total_size == 0:
            self._pause_event.wait()
            if self._cancel_event.is_set():
                return "cancelled"
            if self._skip_event.is_set():
                return "skipped"

            want = min(block_size, total_size - pos) if total_size > 0 else block_size
            read_ok = False
            n = 0
            try:
                f_src.seek(pos)
                n = f_src.readinto(block_mv[:want])
                read_ok = True
            except OSError:
                read_ok = False

            if read_ok:
                if not n:
                    break
                f_dst.seek(pos)
                self._write_all(f_dst, block_mv[:n])
                pos += n
                now = time.monotonic()
                with self._lock:
                    self.stats.current_file_bytes = pos
                    self.stats.total_bytes_copied += n
                    self._update_speed_locked(now, n)
            else:
                # Drop to 4 KB sector-aligned salvage over this damaged source block
                end_pos = min(pos + want, total_size) if total_size > 0 else pos + want
                while pos < end_pos:
                    self._pause_event.wait()
                    if self._cancel_event.is_set():
                        return "cancelled"
                    if self._skip_event.is_set():
                        return "skipped"
                    sec_want = min(sector_size, end_pos - pos)
                    sec_read = 0
                    last_exc: OSError | None = None
                    for _ in range(sec_retries):
                        try:
                            f_src.seek(pos)
                            r = f_src.readinto(sec_mv[:sec_want])
                            if r and r > 0:
                                sec_read = r
                                last_exc = None
                                break
                        except OSError as e:
                            last_exc = e
                    f_dst.seek(pos)
                    if sec_read > 0:
                        self._write_all(f_dst, sec_mv[:sec_read])
                        step = sec_read
                    else:
                        if self.config.bad_disk_action == "skip":
                            raise last_exc or OSError(f"Unreadable sector at offset {pos}")
                        self._write_all(f_dst, memoryview(zero_sec)[:sec_want])
                        item.bad_bytes += sec_want
                        step = sec_want
                    pos += step
                    now = time.monotonic()
                    with self._lock:
                        self.stats.current_file_bytes = pos
                        self.stats.total_bytes_copied += step
                        self._update_speed_locked(now, step)
                if total_size == 0:
                    break

        if item.bad_bytes > 0:
            self._log_error(
                "Recovery",
                str(item.source),
                f"Recovered with {format_bytes(item.bad_bytes)} unreadable (zero-filled)",
            )
        return "done"

    def _update_speed_locked(self, now: float, n_bytes: int) -> None:
        window_s = self.config.speed_averaging_interval_ms / 1000.0
        self._speed_samples.append((now, n_bytes))
        self._speed_window_bytes += n_bytes
        cutoff = now - window_s
        while self._speed_samples and self._speed_samples[0][0] < cutoff:
            _, dropped = self._speed_samples.popleft()
            self._speed_window_bytes -= dropped
        if self._speed_window_bytes < 0:
            self._speed_window_bytes = 0
        span = max(0.05, now - self._speed_samples[0][0]) if len(self._speed_samples) > 1 else window_s
        self.stats.speed_bps = self._speed_window_bytes / span
        remaining = max(0, self.stats.total_bytes - self.stats.total_bytes_copied)
        self.stats.eta_seconds = (remaining / self.stats.speed_bps) if self.stats.speed_bps > 1 else None

    def _apply_metadata(self, item: CopyItem) -> None:
        try:
            if self.config.preserve_timestamps:
                st = item.source.stat()
                os.utime(item.dest, (st.st_atime, st.st_mtime))
            if (self.mode == "copy" and self.config.preserve_attributes_on_copy) or (
                self.mode == "move" and self.config.preserve_attributes_on_move
            ):
                _win_copy_attributes(item.source, item.dest)
        except OSError:
            pass

    def _is_same_file_for_overwrite(self, src_path: Path, dst_path: Path) -> bool:
        s_st = src_path.stat()
        d_st = dst_path.stat()
        if s_st.st_size != d_st.st_size:
            return False
        diff = abs(s_st.st_mtime - d_st.st_mtime)
        if diff <= 2.01:
            return True
        if self.config.ignore_fat_dst_shift and abs(diff - 3600.0) <= 2.01:
            return True
        return False

    def _resolve_collision(self, item: CopyItem) -> tuple[str, Path | None, bool]:
        pol = self.collision_policy
        if pol == "overwrite_if_different":
            if self._is_same_file_for_overwrite(item.source, item.dest):
                return ("skip", None, False)
            return ("overwrite", None, False)
        if pol != "ask":
            return (pol, None, False)
        if self.on_collision is None:
            return ("overwrite", None, False)

        dec = self.on_collision(item, item.dest)
        if dec.always:
            mapping: dict[str, CollisionPolicy] = {
                "skip": "skip",
                "resume": "resume",
                "overwrite": "overwrite",
                "overwrite_if_different": "overwrite_if_different",
                "rename_new": "rename_new",
                "rename_old": "rename_old",
            }
            if dec.action in mapping:
                self.collision_policy = mapping[dec.action]
        if dec.action == "overwrite_if_different":
            if self._is_same_file_for_overwrite(item.source, item.dest):
                return ("skip", None, False)
            return ("overwrite", None, False)
        return (dec.action, dec.custom_dest, dec.custom_rename_old)

    def _resolve_error(self, item: CopyItem, action_name: str, error_text: str) -> str:
        pol = self.error_policy
        if pol != "ask":
            return pol
        if self.on_error is None:
            return "skip"
        dec = self.on_error(item, action_name, error_text)
        if dec.always:
            self.error_policy = dec.action  # type: ignore[assignment]
        return dec.action
