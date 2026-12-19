"""FTP / FTPS Transfer Engine & Windows DPAPI Credential Presets for FlashCopier 1.2."""

from __future__ import annotations

import base64
import ctypes
import ftplib
import io
import json
import os
import posixpath
import queue
import re
import ssl
import threading
import time
from collections import deque
from ctypes import wintypes
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Literal

from config import (
    APP_NAME,
    AppConfig,
    CollisionPolicy,
    CopyEndAction,
    ErrorPolicy,
    resolve_unique_rename,
)
from engine import (
    CollisionDecision,
    CopyItem,
    CopyStats,
    ErrorDecision,
    ErrorLogEntry,
    TaskMode,
)

FtpDirection = Literal["ftp_to_local", "local_to_ftp", "ftp_to_ftp"]


# ---------------------------------------------------------------------------
# Windows DPAPI Credential Encryption (never stores plaintext passwords)
# ---------------------------------------------------------------------------

if os.name == "nt":
    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptProtectData.restype = wintypes.BOOL

    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL

    _kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    _kernel32.LocalFree.restype = wintypes.HLOCAL


def dpapi_encrypt(plaintext: str) -> str:
    """Encrypt string with current-user Windows DPAPI and return base64 text."""
    if not plaintext:
        return ""
    if os.name != "nt":
        return ""
    raw = plaintext.encode("utf-8")
    buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()
    # CRYPTPROTECT_UI_FORBIDDEN = 0x1
    ok = _crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "FlashCopierFTP",
        None,
        None,
        None,
        0x1,
        ctypes.byref(out_blob),
    )
    if not ok:
        return ""
    try:
        enc = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        return base64.b64encode(enc).decode("ascii")
    finally:
        _kernel32.LocalFree(out_blob.pbData)


def dpapi_decrypt(encoded_b64: str) -> str:
    """Decrypt base64 Windows DPAPI blob back to plaintext string."""
    if not encoded_b64 or os.name != "nt":
        return ""
    try:
        raw = base64.b64decode(encoded_b64.encode("ascii"))
    except Exception:
        return ""
    buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()
    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        0x1,
        ctypes.byref(out_blob),
    )
    if not ok:
        return ""
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData).decode("utf-8", errors="replace")
    finally:
        _kernel32.LocalFree(out_blob.pbData)


# ---------------------------------------------------------------------------
# FTP Profile & Preset Store
# ---------------------------------------------------------------------------

@dataclass
class FtpProfile:
    name: str
    host: str
    port: int = 21
    use_tls: bool = True
    username: str = ""
    password: str = ""
    encrypted_password: str = ""
    default_path: str = "/"

    def resolved_password(self) -> str:
        if self.password:
            return self.password
        if self.encrypted_password:
            return dpapi_decrypt(self.encrypted_password)
        return ""

    def display_url(self, remote_path: str = "") -> str:
        scheme = "ftps" if self.use_tls else "ftp"
        p = remote_path or self.default_path or "/"
        if not p.startswith("/"):
            p = "/" + p
        port_part = f":{self.port}" if self.port != 21 else ""
        return f"{scheme}://{self.host}{port_part}{p}"


def get_ftp_profiles_path() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home())
    d = Path(appdata) / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d / "ftp_profiles.json"


def load_ftp_profiles(path: Path | None = None) -> list[FtpProfile]:
    target = path or get_ftp_profiles_path()
    if not target.exists():
        return []
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        out: list[FtpProfile] = []
        for entry in raw:
            if not isinstance(entry, dict) or not entry.get("host"):
                continue
            out.append(
                FtpProfile(
                    name=str(entry.get("name") or entry["host"]),
                    host=str(entry["host"]),
                    port=int(entry.get("port", 21)),
                    use_tls=bool(entry.get("use_tls", True)),
                    username=str(entry.get("username", "")),
                    password="",
                    encrypted_password=str(entry.get("encrypted_password", "")),
                    default_path=str(entry.get("default_path", "/")),
                )
            )
        return out
    except Exception:
        return []


def save_ftp_profile(profile: FtpProfile, save_password: bool = True, path: Path | None = None) -> None:
    target = path or get_ftp_profiles_path()
    existing = load_ftp_profiles(target)
    enc = dpapi_encrypt(profile.resolved_password()) if (save_password and profile.resolved_password()) else ""
    record = {
        "name": profile.name or profile.host,
        "host": profile.host,
        "port": int(profile.port),
        "use_tls": bool(profile.use_tls),
        "username": profile.username,
        "encrypted_password": enc,
        "default_path": profile.default_path or "/",
    }
    updated = [
        {
            "name": p.name,
            "host": p.host,
            "port": p.port,
            "use_tls": p.use_tls,
            "username": p.username,
            "encrypted_password": p.encrypted_password,
            "default_path": p.default_path,
        }
        for p in existing
        if p.name != record["name"]
    ]
    updated.insert(0, record)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(updated, indent=2, ensure_ascii=False), encoding="utf-8")


def delete_ftp_profile(name: str, path: Path | None = None) -> None:
    target = path or get_ftp_profiles_path()
    existing = load_ftp_profiles(target)
    kept = [
        {
            "name": p.name,
            "host": p.host,
            "port": p.port,
            "use_tls": p.use_tls,
            "username": p.username,
            "encrypted_password": p.encrypted_password,
            "default_path": p.default_path,
        }
        for p in existing
        if p.name != name
    ]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(kept, indent=2, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------------------
# FTP Connection & Directory Listing
# ---------------------------------------------------------------------------

@dataclass
class RemoteEntry:
    name: str
    path: str
    is_dir: bool
    size: int = 0
    modified: str = ""


def connect_ftp(profile: FtpProfile, timeout: float = 15.0) -> ftplib.FTP:
    """Connect and authenticate to an FTP or Explicit FTPS (TLS) server."""
    if profile.use_tls:
        ctx = ssl.create_default_context()
        ftp: ftplib.FTP = ftplib.FTP_TLS(context=ctx)
    else:
        ftp = ftplib.FTP()
    ftp.encoding = "utf-8"
    ftp.connect(profile.host.strip(), int(profile.port), timeout=timeout)
    if profile.use_tls and isinstance(ftp, ftplib.FTP_TLS):
        ftp.auth()
    user = profile.username.strip() or "anonymous"
    pwd = profile.resolved_password() if profile.username.strip() else "anonymous@"
    ftp.login(user=user, passwd=pwd)
    if profile.use_tls and isinstance(ftp, ftplib.FTP_TLS):
        ftp.prot_p()
    ftp.set_pasv(True)
    return ftp


_UNIX_LIST_RE = re.compile(
    r"^([d\-lcbps])[\w\-]{9}\s+\d+\s+\S+\s+\S+\s+(\d+)\s+(\w+\s+\d+\s+[\d:]+)\s+(.+)$"
)
_DOS_LIST_RE = re.compile(
    r"^(\d{2}-\d{2}-\d{2,4}\s+\d{2}:\d{2}[AP]M)\s+(<DIR>|\d+)\s+(.+)$",
    re.IGNORECASE,
)


def parse_ftp_list_line(line: str, parent_path: str) -> RemoteEntry | None:
    """Parse one Unix or Windows/IIS FTP LIST line into a RemoteEntry."""
    s = line.strip()
    if not s:
        return None
    m = _UNIX_LIST_RE.match(s)
    if m:
        kind, sz_s, mod, name = m.groups()
        name = name.split(" -> ")[0].strip()
        if name in (".", ".."):
            return None
        full = posixpath.join(parent_path or "/", name)
        return RemoteEntry(name=name, path=full, is_dir=(kind == "d"), size=int(sz_s), modified=mod)
    m2 = _DOS_LIST_RE.match(s)
    if m2:
        mod, sz_or_dir, name = m2.groups()
        name = name.strip()
        if name in (".", ".."):
            return None
        is_dir = sz_or_dir.upper() == "<DIR>"
        full = posixpath.join(parent_path or "/", name)
        return RemoteEntry(name=name, path=full, is_dir=is_dir, size=0 if is_dir else int(sz_or_dir), modified=mod)
    return None


def list_remote_dir(ftp: ftplib.FTP, remote_path: str = "/") -> list[RemoteEntry]:
    """List files & directories in remote_path using MLSD with automatic LIST fallback."""
    norm = remote_path or "/"
    if not norm.startswith("/"):
        norm = "/" + norm
    entries: list[RemoteEntry] = []
    try:
        for name, facts in ftp.mlsd(norm):
            if name in (".", ".."):
                continue
            ftype = str(facts.get("type", "")).lower()
            if ftype in ("cdir", "pdir"):
                continue
            is_dir = ftype == "dir"
            try:
                sz = int(facts.get("size", 0)) if not is_dir else 0
            except ValueError:
                sz = 0
            mod = str(facts.get("modify", ""))
            if len(mod) >= 8 and mod[:8].isdigit():
                mod = f"{mod[:4]}-{mod[4:6]}-{mod[6:8]}"
            entries.append(RemoteEntry(name=name, path=posixpath.join(norm, name), is_dir=is_dir, size=sz, modified=mod))
        entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
        return entries
    except Exception:
        pass

    lines: list[str] = []
    ftp.cwd(norm)
    ftp.retrlines("LIST", lines.append)
    for ln in lines:
        ent = parse_ftp_list_line(ln, norm)
        if ent is not None:
            entries.append(ent)
    entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
    return entries


def _ensure_remote_dir(ftp: ftplib.FTP, remote_dir: str) -> None:
    parts = [p for p in remote_dir.split("/") if p]
    cur = ""
    for part in parts:
        cur = f"{cur}/{part}"
        try:
            ftp.mkd(cur)
        except ftplib.error_perm:
            pass


# ---------------------------------------------------------------------------
# Drop-in FtpCopyEngine (Compatible with CopyWindow / CopyTaskPane)
# ---------------------------------------------------------------------------

class _QueueReader:
    """File-like reader fed by a bounded queue for streamed FTP -> FTP transfers."""

    def __init__(self, q: queue.Queue[bytes | None]) -> None:
        self._q = q
        self._buf = bytearray()
        self._eof = False

    def read(self, size: int = 65536) -> bytes:
        while not self._buf and not self._eof:
            item = self._q.get()
            if item is None:
                self._eof = True
                break
            self._buf.extend(item)
        if not self._buf:
            return b""
        n = min(size, len(self._buf))
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out


class FtpCopyEngine:
    """Queueable FTP/FTPS transfer engine matching CopyEngine's UI contract."""

    def __init__(
        self,
        direction: FtpDirection,
        config: AppConfig,
        source_profile: FtpProfile | None = None,
        dest_profile: FtpProfile | None = None,
        source_remote_entries: list[RemoteEntry] | None = None,
        source_local_paths: list[Path] | None = None,
        dest_local_dir: Path | None = None,
        dest_remote_dir: str = "/",
        on_collision: Callable[[CopyItem, Path], CollisionDecision] | None = None,
        on_error: Callable[[CopyItem, str, str], ErrorDecision] | None = None,
        connect_fn: Callable[[FtpProfile], ftplib.FTP] = connect_ftp,
    ) -> None:
        self.mode: TaskMode = "copy"
        self.direction = direction
        self.config = config
        self.source_profile = source_profile
        self.dest_profile = dest_profile
        self.source_remote_entries = list(source_remote_entries or [])
        self.source_local_paths = [Path(p) for p in (source_local_paths or [])]
        self.dest_dir: Path = Path(dest_local_dir) if dest_local_dir is not None else Path(dest_remote_dir or "/")
        self.dest_remote_dir = dest_remote_dir or "/"
        self.initial_sources: list[Path] = list(self.source_local_paths)
        self.on_collision = on_collision
        self.on_error = on_error
        self._connect_fn = connect_fn

        self.collision_policy: CollisionPolicy = config.default_collision_policy
        self.error_policy: ErrorPolicy = config.default_error_policy
        self.copy_end_action: CopyEndAction = config.default_copy_end
        self.speed_limit_enabled: bool = config.speed_limit_enabled
        self.speed_limit_kbps: int = config.speed_limit_kbps
        self.bad_disk_recovery: bool = False

        self._lock = threading.RLock()
        self.stats = CopyStats(state="idle")
        self.items: list[CopyItem] = []
        self._item_meta: list[tuple[str, str, int]] = []  # (src_str, dst_str, size)
        self.error_log: list[ErrorLogEntry] = []

        self._pause_event = threading.Event()
        self._pause_event.set()
        self._cancel_event = threading.Event()
        self._skip_event = threading.Event()
        self._worker: threading.Thread | None = None
        self._speed_samples: deque[tuple[float, int]] = deque()

    @property
    def is_paused(self) -> bool:
        return not self._pause_event.is_set()

    @property
    def is_finished(self) -> bool:
        return self.stats.state in ("done", "done_errors", "cancelled")

    def start(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._worker = threading.Thread(target=self._run, daemon=True, name="FlashCopierFtpWorker")
        self._worker.start()

    def wait(self, timeout: float | None = None) -> None:
        if self._worker is not None:
            self._worker.join(timeout=timeout)

    def pause(self) -> None:
        self._pause_event.clear()
        with self._lock:
            if self.stats.state == "running":
                self.stats.state = "paused"

    def resume(self) -> None:
        self._pause_event.set()
        with self._lock:
            if self.stats.state == "paused":
                self.stats.state = "running"

    def toggle_pause(self) -> bool:
        if self.is_paused:
            self.resume()
        else:
            self.pause()
        return self.is_paused

    def skip_current(self) -> None:
        self._skip_event.set()
        self._pause_event.set()

    def cancel(self) -> None:
        self._cancel_event.set()
        self._pause_event.set()
        with self._lock:
            if not self.is_finished:
                self.stats.state = "cancelling"

    def get_items_snapshot(self) -> list[CopyItem]:
        with self._lock:
            return list(self.items)

    def get_errors_snapshot(self) -> list[ErrorLogEntry]:
        with self._lock:
            return list(self.error_log)

    def clear_errors(self) -> None:
        with self._lock:
            self.error_log.clear()

    def move_indices(self, indices: list[int], direction: Literal["top", "up", "down", "bottom"]) -> None:
        _ = (indices, direction)

    def remove_indices(self, indices: list[int]) -> None:
        with self._lock:
            for idx in sorted(set(indices), reverse=True):
                if 0 <= idx < len(self.items) and self.items[idx].status == "pending":
                    self.items.pop(idx)
                    self._item_meta.pop(idx)
            self.stats.total_files = len(self.items)
            self.stats.total_bytes = sum(i.size for i in self.items)

    def clear_pending(self) -> None:
        with self._lock:
            kept_items: list[CopyItem] = []
            kept_meta: list[tuple[str, str, int]] = []
            for it, mt in zip(self.items, self._item_meta):
                if it.status != "pending":
                    kept_items.append(it)
                    kept_meta.append(mt)
            self.items = kept_items
            self._item_meta = kept_meta
            self.stats.total_files = len(self.items)
            self.stats.total_bytes = sum(i.size for i in self.items)

    def sort_pending(self, key: str, reverse: bool = False) -> None:
        _ = (key, reverse)

    def add_paths(self, paths: list[Path], dest_dir: Path | None = None) -> int:
        _ = (paths, dest_dir)
        return 0

    def save_scl(self, path: Path) -> None:
        with self._lock:
            payload = {
                "format": "FlashCopier-FTP-SCL-1.2",
                "direction": self.direction,
                "items": [{"source": str(it.source), "dest": str(it.dest), "size": it.size, "status": it.status} for it in self.items],
            }
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    def load_scl(self, path: Path) -> int:
        _ = path
        return 0

    def write_transfer_log(self, path: Path | None = None) -> Path:
        ts = time.strftime("%Y%m%d_%H%M%S")
        out = Path(path) if path is not None else Path.home() / f"FlashCopier_ftp_log_{ts}.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            st = self.stats
            items = list(self.items)
            errs = list(self.error_log)
        lines = [
            f"FlashCopier FTP Transfer Log — {time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"Direction: {self.direction} | State: {st.state} | Files: {st.current_index}/{st.total_files}",
            "-" * 72,
        ]
        for it in items:
            lines.append(f"  [{it.status.upper():7s}] {it.source} -> {it.dest} ({it.size} B)")
        if errs:
            lines.append("-" * 72)
            for e in errs:
                lines.append(f"  [{e.timestamp}] {e.action} | {e.target} | {e.error_text}")
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return out

    def _log_error(self, action: str, target: str, text: str) -> None:
        with self._lock:
            self.error_log.append(
                ErrorLogEntry(
                    timestamp=datetime.now().strftime("%H:%M:%S"),
                    action=action,
                    target=target,
                    error_text=text,
                )
            )

    def _record_bytes(self, n: int) -> None:
        now = time.monotonic()
        with self._lock:
            self.stats.current_file_bytes += n
            self.stats.total_bytes_copied += n
            self._speed_samples.append((now, n))
            win = max(0.3, self.config.speed_averaging_interval_ms / 1000.0)
            while self._speed_samples and (now - self._speed_samples[0][0]) > win:
                self._speed_samples.popleft()
            tot_w = sum(b for _, b in self._speed_samples)
            span = max(0.15, now - self._speed_samples[0][0]) if self._speed_samples else 1.0
            spd = tot_w / span
            self.stats.speed_bps = spd
            rem = max(0, self.stats.total_bytes - self.stats.total_bytes_copied)
            self.stats.eta_seconds = (rem / spd) if spd > 1.0 else None

        if self.speed_limit_enabled and self.speed_limit_kbps > 0:
            target_bps = self.speed_limit_kbps * 1024.0
            sleep_s = n / max(1024.0, target_bps)
            if sleep_s > 0.001:
                time.sleep(min(sleep_s, 0.25))

    def _wait_if_paused(self) -> None:
        while not self._pause_event.is_set() and not self._cancel_event.is_set():
            time.sleep(0.05)

    def _walk_remote(self, ftp: ftplib.FTP, entry: RemoteEntry, rel_prefix: str) -> list[tuple[str, str, int]]:
        if self._cancel_event.is_set():
            return []
        if not entry.is_dir:
            return [(entry.path, posixpath.join(rel_prefix, entry.name) if rel_prefix else entry.name, entry.size)]
        with self._lock:
            self.stats.listing_folder = entry.path
        out: list[tuple[str, str, int]] = []
        sub_prefix = posixpath.join(rel_prefix, entry.name) if rel_prefix else entry.name
        for child in list_remote_dir(ftp, entry.path):
            if self._cancel_event.is_set():
                break
            out.extend(self._walk_remote(ftp, child, sub_prefix))
        return out

    def _build_queue(self, src_ftp: ftplib.FTP | None) -> None:
        with self._lock:
            self.stats.state = "listing"

        pairs: list[tuple[str, str, int]] = []
        if self.direction == "ftp_to_local":
            assert src_ftp is not None
            for ent in self.source_remote_entries:
                for r_src, rel_dst, sz in self._walk_remote(src_ftp, ent, ""):
                    local_dst = str(self.dest_dir / Path(*rel_dst.split("/")))
                    pairs.append((r_src, local_dst, sz))
        elif self.direction == "local_to_ftp":
            for src in self.source_local_paths:
                if self._cancel_event.is_set():
                    break
                if src.is_dir():
                    base = src.name
                    for root, _dirs, files in os.walk(src):
                        if self._cancel_event.is_set():
                            break
                        rel_root = Path(root).relative_to(src)
                        for fn in files:
                            fp = Path(root) / fn
                            rel_posix = "/".join([base, *(rel_root.parts if str(rel_root) != "." else ()), fn])
                            r_dst = posixpath.join(self.dest_remote_dir, rel_posix)
                            try:
                                sz = fp.stat().st_size
                            except OSError:
                                sz = 0
                            pairs.append((str(fp), r_dst, sz))
                elif src.exists():
                    try:
                        sz = src.stat().st_size
                    except OSError:
                        sz = 0
                    pairs.append((str(src), posixpath.join(self.dest_remote_dir, src.name), sz))
        else:  # ftp_to_ftp
            assert src_ftp is not None
            for ent in self.source_remote_entries:
                for r_src, rel_dst, sz in self._walk_remote(src_ftp, ent, ""):
                    r_dst = posixpath.join(self.dest_remote_dir, rel_dst)
                    pairs.append((r_src, r_dst, sz))

        with self._lock:
            self._item_meta = pairs
            self.items = [CopyItem(source=Path(s), dest=Path(d), size=sz, status="pending") for s, d, sz in pairs]
            self.stats.total_files = len(self.items)
            self.stats.total_bytes = sum(sz for _, _, sz in pairs)
            self.stats.state = "paused" if self.is_paused else "running"

    def _run(self) -> None:
        src_ftp: ftplib.FTP | None = None
        dst_ftp: ftplib.FTP | None = None
        try:
            if self.direction in ("ftp_to_local", "ftp_to_ftp"):
                assert self.source_profile is not None
                src_ftp = self._connect_fn(self.source_profile)
            if self.direction in ("local_to_ftp", "ftp_to_ftp"):
                assert self.dest_profile is not None
                dst_ftp = self._connect_fn(self.dest_profile)

            self._build_queue(src_ftp)

            idx = 0
            while idx < len(self.items):
                if self._cancel_event.is_set():
                    break
                self._wait_if_paused()
                if self._cancel_event.is_set():
                    break

                with self._lock:
                    if idx >= len(self.items):
                        break
                    item = self.items[idx]
                    src_s, dst_s, sz = self._item_meta[idx]
                    if item.status != "pending":
                        idx += 1
                        continue
                    item.status = "copying"
                    self.stats.current_index = idx + 1
                    self.stats.current_source = src_s
                    self.stats.current_dest = dst_s
                    self.stats.current_file_bytes = 0
                    self.stats.current_file_total = sz
                self._skip_event.clear()

                try:
                    if self.direction == "ftp_to_local":
                        assert src_ftp is not None
                        self._download_one(src_ftp, src_s, Path(dst_s), item)
                    elif self.direction == "local_to_ftp":
                        assert dst_ftp is not None
                        self._upload_one(dst_ftp, Path(src_s), dst_s, item)
                    else:
                        assert src_ftp is not None and dst_ftp is not None
                        self._transfer_s2s_one(src_ftp, dst_ftp, src_s, dst_s, item)

                    with self._lock:
                        if self._cancel_event.is_set():
                            item.status = "error"
                        elif self._skip_event.is_set():
                            item.status = "skipped"
                        elif item.status == "copying":
                            item.status = "done"
                except Exception as exc:
                    if self._cancel_event.is_set():
                        break
                    self._log_error(f"FTP {self.direction}", src_s, str(exc))
                    with self._lock:
                        item.status = "error"
                idx += 1
        except Exception as exc:
            self._log_error(f"FTP connect ({self.direction})", str(self.dest_dir), str(exc))
        finally:
            for conn in (src_ftp, dst_ftp):
                if conn is not None:
                    try:
                        conn.quit()
                    except Exception:
                        try:
                            conn.close()
                        except Exception:
                            pass
            with self._lock:
                if self._cancel_event.is_set():
                    self.stats.state = "cancelled"
                elif self.error_log:
                    self.stats.state = "done_errors"
                else:
                    self.stats.state = "done"
                self.stats.speed_bps = 0.0
                self.stats.eta_seconds = 0.0

    def _download_one(self, ftp: ftplib.FTP, remote_src: str, local_dst: Path, item: CopyItem) -> None:
        local_dst.parent.mkdir(parents=True, exist_ok=True)
        target = local_dst
        if target.exists():
            pol = self.collision_policy
            if pol == "ask" and self.on_collision is not None:
                dec = self.on_collision(item, target)
                if dec.always and dec.action in ("skip", "overwrite", "rename_new", "rename_old", "cancel"):
                    self.collision_policy = dec.action  # type: ignore[assignment]
                pol = dec.action  # type: ignore[assignment]
            if pol == "cancel":
                self.cancel()
                return
            if pol == "skip":
                with self._lock:
                    item.status = "skipped"
                return
            if pol == "rename_new":
                target = resolve_unique_rename(target.parent, target.name, self.config.rename_new_pattern)
            elif pol == "rename_old":
                old_renamed = resolve_unique_rename(target.parent, target.name, self.config.rename_old_pattern)
                target.rename(old_renamed)

        aborted = False
        with open(target, "wb") as f:
            def _cb(chunk: bytes) -> None:
                nonlocal aborted
                self._wait_if_paused()
                if self._cancel_event.is_set() or self._skip_event.is_set():
                    aborted = True
                    raise InterruptedError("Transfer interrupted")
                f.write(chunk)
                self._record_bytes(len(chunk))

            try:
                ftp.retrbinary(f"RETR {remote_src}", _cb, blocksize=65536)
            except InterruptedError:
                pass
        if aborted and self.config.delete_unfinished_copies:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass

    def _upload_one(self, ftp: ftplib.FTP, local_src: Path, remote_dst: str, item: CopyItem) -> None:
        _ensure_remote_dir(ftp, posixpath.dirname(remote_dst))
        engine = self

        class _ProgressFile:
            def __init__(self, fp: io.BufferedReader) -> None:
                self._fp = fp

            def read(self, size: int = 65536) -> bytes:
                engine._wait_if_paused()
                if engine._cancel_event.is_set() or engine._skip_event.is_set():
                    raise InterruptedError("Transfer interrupted")
                chunk = self._fp.read(size)
                if chunk:
                    engine._record_bytes(len(chunk))
                return chunk

        with open(local_src, "rb") as raw_f:
            try:
                ftp.storbinary(f"STOR {remote_dst}", _ProgressFile(raw_f), blocksize=65536)
            except InterruptedError:
                pass

    def _transfer_s2s_one(
        self, src_ftp: ftplib.FTP, dst_ftp: ftplib.FTP, remote_src: str, remote_dst: str, item: CopyItem
    ) -> None:
        _ensure_remote_dir(dst_ftp, posixpath.dirname(remote_dst))
        buf_q: queue.Queue[bytes | None] = queue.Queue(maxsize=16)
        reader_err: list[Exception] = []

        def _reader() -> None:
            try:
                def _cb(chunk: bytes) -> None:
                    self._wait_if_paused()
                    if self._cancel_event.is_set() or self._skip_event.is_set():
                        raise InterruptedError("Transfer interrupted")
                    buf_q.put(chunk)
                    self._record_bytes(len(chunk))

                src_ftp.retrbinary(f"RETR {remote_src}", _cb, blocksize=65536)
            except InterruptedError:
                pass
            except Exception as exc:
                reader_err.append(exc)
            finally:
                buf_q.put(None)

        t = threading.Thread(target=_reader, daemon=True)
        t.start()
        try:
            dst_ftp.storbinary(f"STOR {remote_dst}", _QueueReader(buf_q), blocksize=65536)
        finally:
            t.join(timeout=5.0)
        if reader_err:
            raise reader_err[0]
