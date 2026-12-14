"""SuperCopier2 API shared-memory IPC server for SC2ShellExt64.dll Drag & Drop integration."""

from __future__ import annotations

import ctypes
import os
import struct
import threading
from ctypes import wintypes
from pathlib import Path
from typing import Callable

from engine import TaskMode

FILE_MAP_ALL_ACCESS = 0x000F001F
INFINITE = 0xFFFFFFFF
WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
SHMEM_SIZE = 0x20000  # 128 KiB


def get_win_username() -> str:
    if os.name != "nt":
        return os.environ.get("USER", "user")
    advapi32 = ctypes.windll.advapi32
    sz = wintypes.DWORD(256)
    buf = ctypes.create_unicode_buffer(256)
    if advapi32.GetUserNameW(buf, ctypes.byref(sz)):
        return buf.value
    return os.environ.get("USERNAME", "user")


class SC2ApiServer:
    """
    Implements the SuperCopier2 shared-memory IPC server so SC2ShellExt64.dll
    (Explorer DragDropHandlers) triggers WagMakCopier 22 Copy/Move directly.
    """

    def __init__(
        self,
        is_active_fn: Callable[[], bool],
        on_execute_list: Callable[[TaskMode, list[Path], Path], None],
        get_string_fn: Callable[[int], str] | None = None,
        prefix: str = "SuperCopier2 API",
    ) -> None:
        self.is_active_fn = is_active_fn
        self.on_execute_list = on_execute_list
        self.get_string_fn = get_string_fn or self._default_get_string
        self.prefix = prefix

        self._running = False
        self._thread: threading.Thread | None = None
        self._lists: dict[int, list[Path]] = {}
        self._next_list_id = 1

        self._mutex: int = 0
        self._mapping: int = 0
        self._view: int = 0
        self._client_event: int = 0
        self._api_event: int = 0

    @staticmethod
    def _default_get_string(str_id: int) -> str:
        if str_id == 51:
            return "Copy here with FlashCopier"
        if str_id == 52:
            return "Move here with FlashCopier"
        return ""

    def start(self) -> bool:
        if os.name != "nt" or self._running:
            return False

        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.CreateFileMappingW.argtypes = [
            wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR
        ]
        kernel32.CreateFileMappingW.restype = wintypes.HANDLE
        kernel32.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
        kernel32.MapViewOfFile.restype = ctypes.c_void_p
        kernel32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateEventW.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.SetEvent.argtypes = [wintypes.HANDLE]
        kernel32.SetEvent.restype = wintypes.BOOL
        kernel32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        user = get_win_username()
        prefix = self.prefix

        self._mutex = kernel32.CreateMutexW(None, False, f"{prefix} Mutex {user}")
        self._mapping = kernel32.CreateFileMappingW(
            wintypes.HANDLE(-1), None, 0x04, 0, SHMEM_SIZE, f"{prefix} FileMapping {user}"
        )
        self._client_event = kernel32.CreateEventW(None, False, False, f"{prefix} ClientEvent {user}")
        self._api_event = kernel32.CreateEventW(None, False, False, f"{prefix} APIEvent {user}")

        if not (self._mutex and self._mapping and self._client_event and self._api_event):
            self.stop()
            return False

        self._view = kernel32.MapViewOfFile(self._mapping, FILE_MAP_ALL_ACCESS, 0, 0, SHMEM_SIZE)
        if not self._view:
            self.stop()
            return False

        self._running = True
        self._thread = threading.Thread(target=self._serve_loop, daemon=True, name="WMC_SC2APIServer")
        self._thread.start()
        return True

    def stop(self) -> None:
        self._running = False
        if os.name != "nt":
            return
        kernel32 = ctypes.windll.kernel32
        if self._client_event:
            try:
                kernel32.SetEvent(self._client_event)
            except Exception:
                pass
        if self._view:
            try:
                kernel32.UnmapViewOfFile(self._view)
            except Exception:
                pass
            self._view = 0
        for attr in ("_client_event", "_api_event", "_mapping", "_mutex"):
            h = getattr(self, attr, 0)
            if h:
                try:
                    kernel32.CloseHandle(h)
                except Exception:
                    pass
                setattr(self, attr, 0)

    def _read_u32(self, off: int) -> tuple[int, int]:
        val = ctypes.c_uint32.from_address(self._view + off).value
        return val, off + 4

    def _read_wstr(self, off: int) -> tuple[str, int]:
        char_len, off = self._read_u32(off)
        byte_len = min(char_len * 2, SHMEM_SIZE - off)
        raw = (ctypes.c_char * byte_len).from_address(self._view + off).raw
        return raw.decode("utf-16-le", errors="replace"), off + byte_len

    def _write_bytes(self, data: bytes) -> None:
        n = min(len(data), SHMEM_SIZE)
        ctypes.memmove(self._view, data, n)

    def _serve_loop(self) -> None:
        kernel32 = ctypes.windll.kernel32
        while self._running:
            res = kernel32.WaitForSingleObject(self._client_event, 250)
            if not self._running:
                break
            if res != WAIT_OBJECT_0:
                continue

            try:
                cmd, off = self._read_u32(0)
                if cmd == 2:
                    # End of API transaction
                    self._write_bytes(struct.pack("<I", 1))
                elif cmd == 5:
                    # GetString(str_id) -> len(u32) + utf16le
                    str_id, _ = self._read_u32(off)
                    text = self.get_string_fn(str_id)
                    encoded = text.encode("utf-16-le")
                    self._write_bytes(struct.pack("<I", len(text)) + encoded)
                elif cmd == 10:
                    # CreateCopyList() -> list_id(u32)
                    lid = self._next_list_id
                    self._next_list_id += 1
                    self._lists[lid] = []
                    # Cap stored lists to avoid unbounded growth if shell cancels
                    if len(self._lists) > 64:
                        oldest = min(self._lists.keys())
                        if oldest != lid:
                            self._lists.pop(oldest, None)
                    self._write_bytes(struct.pack("<I", lid))
                elif cmd == 11:
                    # AddFileToList(list_id, source_path) -> ok(u32)
                    lid, off = self._read_u32(off)
                    src_path, off = self._read_wstr(off)
                    if lid in self._lists and src_path:
                        self._lists[lid].append(Path(src_path))
                    self._write_bytes(struct.pack("<I", 1))
                elif cmd == 20:
                    # IsActivated() -> bool(u32)
                    self._write_bytes(struct.pack("<I", 1 if self.is_active_fn() else 0))
                elif cmd == 22:
                    # QueryContextMenu default check when Explorer wants Move (edi==2):
                    # returning 0 lets SC2ShellExt64.dll bold "Move here" on same-volume drag
                    lid, off = self._read_u32(off)
                    _dest_dir, off = self._read_wstr(off)
                    self._write_bytes(struct.pack("<I", 0))
                elif cmd == 21:
                    # ExecuteCopyList(list_id, op_mode, dest_dir) -> ok(u32)
                    # Verified in SC2ShellExt64.dll 0x1800013ee:
                    #   idCmd 0 ("Copy here") -> edx = 2
                    #   idCmd 1 ("Move here") -> edx = 1
                    lid, off = self._read_u32(off)
                    op_mode, off = self._read_u32(off)
                    dest_dir, off = self._read_wstr(off)
                    srcs = self._lists.pop(lid, [])
                    if srcs and dest_dir:
                        mode: TaskMode = "move" if op_mode == 1 else "copy"
                        self.on_execute_list(mode, srcs, Path(dest_dir))
                    self._write_bytes(struct.pack("<I", 1))
                else:
                    self._write_bytes(struct.pack("<I", 0))
            except Exception:
                try:
                    self._write_bytes(struct.pack("<I", 0))
                except Exception:
                    pass
            kernel32.SetEvent(self._api_event)
