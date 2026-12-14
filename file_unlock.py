"""Safe Windows Restart Manager (rstrtmgr.dll) helper to inspect and optionally unlock in-use files."""

from __future__ import annotations

import ctypes
import os
import subprocess
from ctypes import wintypes
from pathlib import Path

ERROR_MORE_DATA = 234
CCH_RM_MAX_APP_NAME = 255
CCH_RM_MAX_SVC_NAME = 63

# Critical Windows processes that must NEVER be terminated by Force Unlock
PROTECTED_PROCESSES = frozenset(
    {
        "system",
        "registry",
        "smss.exe",
        "csrss.exe",
        "wininit.exe",
        "services.exe",
        "lsass.exe",
        "winlogon.exe",
        "dwm.exe",
        "svchost.exe",
        "explorer.exe",
        "taskmgr.exe",
        "flashcopier.exe",
        "flashcopierservice.exe",
    }
)


class _RM_UNIQUE_PROCESS(ctypes.Structure):
    _fields_ = [
        ("dwProcessId", wintypes.DWORD),
        ("ProcessStartTime", wintypes.FILETIME),
    ]


class _RM_PROCESS_INFO(ctypes.Structure):
    _fields_ = [
        ("Process", _RM_UNIQUE_PROCESS),
        ("strAppName", wintypes.WCHAR * (CCH_RM_MAX_APP_NAME + 1)),
        ("strServiceShortName", wintypes.WCHAR * (CCH_RM_MAX_SVC_NAME + 1)),
        ("ApplicationType", wintypes.DWORD),
        ("AppStatus", wintypes.ULONG),
        ("TSSessionId", wintypes.DWORD),
        ("bRestartable", wintypes.BOOL),
    ]


def is_file_in_use_error(error_text: str) -> bool:
    low = error_text.lower()
    return any(
        k in low
        for k in (
            "winerror 32",
            "winerror 33",
            "being used by another process",
            "sharing violation",
            "lock violation",
            "access is denied",
            "winerror 5",
        )
    )


def find_locking_processes(file_path: Path) -> list[tuple[int, str, bool]]:
    """
    Return list of (pid, app_name, is_protected) holding a lock on file_path
    using the official Windows Restart Manager API (rstrtmgr.dll).
    """
    if os.name != "nt":
        return []
    try:
        rstrtmgr = ctypes.windll.rstrtmgr
        session = wintypes.DWORD(0)
        key = ctypes.create_unicode_buffer(64)
        if rstrtmgr.RmStartSession(ctypes.byref(session), 0, key) != 0:
            return []
        try:
            path_arr = (wintypes.LPCWSTR * 1)(str(file_path))
            if rstrtmgr.RmRegisterResources(session, 1, path_arr, 0, None, 0, None) != 0:
                return []
            needed = wintypes.UINT(0)
            count = wintypes.UINT(0)
            reasons = wintypes.DWORD(0)
            res = rstrtmgr.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), None, ctypes.byref(reasons))
            if res != ERROR_MORE_DATA or needed.value == 0:
                return []
            buf = (_RM_PROCESS_INFO * needed.value)()
            count.value = needed.value
            res = rstrtmgr.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), buf, ctypes.byref(reasons))
            if res != 0:
                return []
            out: list[tuple[int, str, bool]] = []
            seen: set[int] = set()
            for i in range(count.value):
                pid = int(buf[i].Process.dwProcessId)
                if pid in seen or pid <= 4:
                    continue
                seen.add(pid)
                name = str(buf[i].strAppName or buf[i].strServiceShortName or f"PID {pid}").strip()
                low = name.lower()
                protected = low in PROTECTED_PROCESSES or (low + ".exe") in PROTECTED_PROCESSES or pid == os.getpid()
                out.append((pid, name, protected))
            return out
        finally:
            rstrtmgr.RmEndSession(session)
    except Exception:
        return []


def terminate_user_processes(procs: list[tuple[int, str, bool]]) -> tuple[int, list[str]]:
    """Terminate only non-protected user processes from find_locking_processes(). Returns (killed_count, skipped_names)."""
    killed = 0
    skipped: list[str] = []
    if os.name != "nt":
        return (0, [])
    for pid, name, protected in procs:
        if protected:
            skipped.append(f"{name} (PID {pid} — protected system process)")
            continue
        try:
            res = subprocess.run(
                ["taskkill", "/F", "/PID", str(pid)],
                capture_output=True,
                timeout=5,
                creationflags=0x08000000,
            )
            if res.returncode == 0:
                killed += 1
            else:
                skipped.append(f"{name} (PID {pid} — permission denied)")
        except Exception:
            skipped.append(f"{name} (PID {pid})")
    return (killed, skipped)
