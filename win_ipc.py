"""Pure-ctypes Windows Named Pipes IPC server and client for FlashCopier 1.1."""

from __future__ import annotations

import ctypes
import json
import os
import threading
import time
from ctypes import wintypes
from typing import Any, Callable

if os.name == "nt":
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

    PIPE_ACCESS_DUPLEX = 0x00000003
    PIPE_TYPE_BYTE = 0x00000000
    PIPE_READMODE_BYTE = 0x00000000
    PIPE_WAIT = 0x00000000
    PIPE_UNLIMITED_INSTANCES = 255

    GENERIC_READ = 0x80000000
    GENERIC_WRITE = 0x40000000
    OPEN_EXISTING = 3
    FILE_ATTRIBUTE_NORMAL = 0x00000080

    ERROR_FILE_NOT_FOUND = 2
    ERROR_BROKEN_PIPE = 109
    ERROR_PIPE_BUSY = 231
    ERROR_NO_DATA = 232
    ERROR_PIPE_CONNECTED = 535

    SDDL_REVISION_1 = 1
    SERVICE_PIPE_SDDL = "D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;GRGW;;;AU)"

    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", wintypes.LPVOID),
            ("bInheritHandle", wintypes.BOOL),
        ]

    _k32.CreateNamedPipeW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
    ]
    _k32.CreateNamedPipeW.restype = wintypes.HANDLE

    _k32.ConnectNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
    _k32.ConnectNamedPipe.restype = wintypes.BOOL

    _k32.DisconnectNamedPipe.argtypes = [wintypes.HANDLE]
    _k32.DisconnectNamedPipe.restype = wintypes.BOOL

    _k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _k32.CreateFileW.restype = wintypes.HANDLE

    _k32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    _k32.WaitNamedPipeW.restype = wintypes.BOOL

    _k32.ReadFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    _k32.ReadFile.restype = wintypes.BOOL

    _k32.WriteFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPCVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    _k32.WriteFile.restype = wintypes.BOOL

    _k32.FlushFileBuffers.argtypes = [wintypes.HANDLE]
    _k32.FlushFileBuffers.restype = wintypes.BOOL

    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL

    _k32.LocalFree.argtypes = [wintypes.HLOCAL]
    _k32.LocalFree.restype = wintypes.HLOCAL

    _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.ULONG),
    ]
    _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL


def _build_security_attributes(sddl: str) -> tuple[SECURITY_ATTRIBUTES, wintypes.LPVOID]:
    """Create SECURITY_ATTRIBUTES from an SDDL string; caller must free pSD with LocalFree."""
    p_sd = wintypes.LPVOID()
    ok = _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        sddl,
        SDDL_REVISION_1,
        ctypes.byref(p_sd),
        None,
    )
    if not ok or not p_sd.value:
        err = ctypes.get_last_error()
        raise OSError(err, f"Failed to convert SDDL security descriptor: {err}")
    sa = SECURITY_ATTRIBUTES()
    sa.nLength = ctypes.sizeof(SECURITY_ATTRIBUTES)
    sa.lpSecurityDescriptor = p_sd.value
    sa.bInheritHandle = False
    return sa, p_sd


def _read_json_line(handle: int) -> bytes | None:
    """Read a newline-delimited JSON line from a Win32 pipe handle."""
    chunks: list[bytes] = []
    buf = ctypes.create_string_buffer(4096)
    read_n = wintypes.DWORD(0)
    while True:
        ok = _k32.ReadFile(handle, buf, len(buf), ctypes.byref(read_n), None)
        n = int(read_n.value)
        if n > 0:
            data = buf.raw[:n]
            nl = data.find(b"\n")
            if nl >= 0:
                chunks.append(data[:nl])
                return b"".join(chunks)
            chunks.append(data)
        if not ok:
            err = ctypes.get_last_error()
            if err in (ERROR_BROKEN_PIPE, ERROR_NO_DATA):
                break
            raise OSError(err, f"Named pipe ReadFile failed: {err}")
        if n == 0:
            break
    joined = b"".join(chunks)
    return joined if joined else None


def _write_all(handle: int, data: bytes) -> None:
    """Write all bytes to a Win32 pipe handle."""
    view = memoryview(data)
    written = wintypes.DWORD(0)
    offset = 0
    total = len(data)
    while offset < total:
        chunk = bytes(view[offset:])
        ok = _k32.WriteFile(handle, chunk, len(chunk), ctypes.byref(written), None)
        if not ok:
            err = ctypes.get_last_error()
            raise OSError(err, f"Named pipe WriteFile failed: {err}")
        offset += int(written.value)


class NamedPipeServer:
    """Multi-threaded Win32 Named Pipe JSON-line RPC server."""

    def __init__(
        self,
        pipe_name: str,
        handler_fn: Callable[[dict[str, Any]], dict[str, Any]],
        allow_authenticated_users: bool = False,
        thread_name: str = "FC_PipeAccept",
    ) -> None:
        self.pipe_name = pipe_name
        self.handler_fn = handler_fn
        self.allow_authenticated_users = allow_authenticated_users
        self.thread_name = thread_name
        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if os.name != "nt":
            return
        self._stop_event.clear()
        self._ready_event.clear()
        self._thread = threading.Thread(target=self._accept_loop, daemon=True, name=self.thread_name)
        self._thread.start()
        self._ready_event.wait(timeout=2.0)

    def stop(self) -> None:
        self._stop_event.set()
        if os.name != "nt":
            return
        # Wake blocking ConnectNamedPipe by briefly connecting a dummy client.
        try:
            h = _k32.CreateFileW(
                self.pipe_name,
                GENERIC_READ | GENERIC_WRITE,
                0,
                None,
                OPEN_EXISTING,
                FILE_ATTRIBUTE_NORMAL,
                None,
            )
            if h != INVALID_HANDLE_VALUE:
                _k32.CloseHandle(h)
        except Exception:
            pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def _create_instance(self) -> int:
        sa_ptr: wintypes.LPVOID | None = None
        p_sd: wintypes.LPVOID | None = None
        sa_obj: SECURITY_ATTRIBUTES | None = None
        if self.allow_authenticated_users:
            sa_obj, p_sd = _build_security_attributes(SERVICE_PIPE_SDDL)
            sa_ptr = ctypes.byref(sa_obj)
        try:
            handle = _k32.CreateNamedPipeW(
                self.pipe_name,
                PIPE_ACCESS_DUPLEX,
                PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT,
                PIPE_UNLIMITED_INSTANCES,
                65536,
                65536,
                0,
                sa_ptr,
            )
            if handle == INVALID_HANDLE_VALUE:
                err = ctypes.get_last_error()
                raise OSError(err, f"CreateNamedPipeW failed for {self.pipe_name}: {err}")
            return int(handle)
        finally:
            if p_sd is not None and p_sd.value:
                _k32.LocalFree(p_sd)

    def _accept_loop(self) -> None:
        next_handle: int | None = None
        while not self._stop_event.is_set():
            try:
                handle = next_handle if next_handle is not None else self._create_instance()
                next_handle = None
                if not self._ready_event.is_set():
                    self._ready_event.set()
            except OSError:
                time.sleep(0.05)
                continue

            connected = _k32.ConnectNamedPipe(handle, None)
            if not connected:
                err = ctypes.get_last_error()
                if err != ERROR_PIPE_CONNECTED:
                    _k32.CloseHandle(handle)
                    if self._stop_event.is_set():
                        break
                    continue

            if self._stop_event.is_set():
                _k32.DisconnectNamedPipe(handle)
                _k32.CloseHandle(handle)
                break

            # Pre-create the next listening instance before handling/closing the current one
            # so the pipe name never disappears from the Windows kernel namespace.
            try:
                next_handle = self._create_instance()
            except OSError:
                next_handle = None

            threading.Thread(target=self._handle_client, args=(handle,), daemon=True).start()

        if next_handle is not None:
            _k32.CloseHandle(next_handle)

    def _handle_client(self, handle: int) -> None:
        try:
            raw = _read_json_line(handle)
            if not raw:
                return
            try:
                req = json.loads(raw.decode("utf-8", errors="replace"))
                resp = self.handler_fn(req)
            except Exception as exc:
                resp = {"ok": False, "error": str(exc)}
            payload = (json.dumps(resp) + "\n").encode("utf-8")
            _write_all(handle, payload)
            _k32.FlushFileBuffers(handle)
        except OSError:
            pass
        finally:
            _k32.DisconnectNamedPipe(handle)
            _k32.CloseHandle(handle)


def named_pipe_request(pipe_name: str, payload: dict[str, Any], timeout: float = 3.0) -> dict[str, Any]:
    """Send one JSON-line request over a Win32 Named Pipe and return the parsed JSON response."""
    if os.name != "nt":
        raise ConnectionError("Windows Named Pipes are only supported on Windows.")

    deadline = time.monotonic() + max(0.1, float(timeout))
    handle = INVALID_HANDLE_VALUE
    while True:
        handle = _k32.CreateFileW(
            pipe_name,
            GENERIC_READ | GENERIC_WRITE,
            0,
            None,
            OPEN_EXISTING,
            FILE_ATTRIBUTE_NORMAL,
            None,
        )
        if handle != INVALID_HANDLE_VALUE:
            break
        err = ctypes.get_last_error()
        remaining_ms = int((deadline - time.monotonic()) * 1000)
        if err == ERROR_PIPE_BUSY and remaining_ms > 0:
            _k32.WaitNamedPipeW(pipe_name, min(remaining_ms, 500))
            continue
        if err == ERROR_FILE_NOT_FOUND:
            raise ConnectionError(f"Named pipe not found: {pipe_name}")
        raise ConnectionError(f"Unable to connect to named pipe {pipe_name} (winerr={err})")

    try:
        raw_req = (json.dumps(payload) + "\n").encode("utf-8")
        _write_all(handle, raw_req)
        _k32.FlushFileBuffers(handle)
        raw_resp = _read_json_line(handle)
        if not raw_resp:
            raise ConnectionError(f"Empty response from named pipe: {pipe_name}")
        return json.loads(raw_resp.decode("utf-8", errors="replace"))
    finally:
        _k32.CloseHandle(handle)
