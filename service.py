"""Native Win32 Windows Service + IPC Server for FlashCopier 1.1."""

from __future__ import annotations

import ctypes
import json
import os
import secrets
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

from config import AppConfig
from win_ipc import NamedPipeServer
from engine import (
    CollisionDecision,
    CopyEngine,
    CopyItem,
    DiskSpaceIssue,
    ErrorDecision,
    TaskMode,
)

SERVICE_NAME = "FlashCopierService"
SERVICE_DISPLAY_NAME = "FlashCopier File Copy Service"
SERVICE_DESCRIPTION = "High-speed queueable file copy and move service for FlashCopier."
IPC_PIPE_NAME = r"\\.\pipe\FlashCopierService_IPC"


def get_ipc_token_path() -> Path:
    prog_data = os.environ.get("ProgramData") or os.environ.get("APPDATA") or str(Path.home())
    d = Path(prog_data) / "FlashCopier"
    d.mkdir(parents=True, exist_ok=True)
    return d / "service.token"


def get_or_create_ipc_token() -> str:
    p = get_ipc_token_path()
    if p.exists():
        tok = p.read_text(encoding="utf-8").strip()
        if tok:
            return tok
    tok = secrets.token_hex(24)
    p.write_text(tok, encoding="utf-8")
    return tok


def query_service_status(name: str = SERVICE_NAME) -> str:
    if os.name != "nt":
        return "UNSUPPORTED"
    try:
        res = subprocess.run(
            ["sc.exe", "query", name],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=0x08000000,
        )
        out = res.stdout + res.stderr
        if res.returncode != 0 or "1060" in out:
            return "NOT_INSTALLED"
        for line in out.splitlines():
            if "STATE" in line:
                parts = line.split()
                if parts:
                    return parts[-1].strip()
        return "UNKNOWN"
    except Exception:
        return "UNKNOWN"


def install_service(exe_path: Path, start_type: str = "auto") -> tuple[bool, str]:
    if os.name != "nt":
        return (False, "Windows Service is only supported on Windows.")
    bin_path = f'"{exe_path}" --service' if exe_path.suffix.lower() == ".exe" else f'"{sys.executable}" "{exe_path}" --service'
    res = subprocess.run(
        [
            "sc.exe",
            "create",
            SERVICE_NAME,
            f"binPath= {bin_path}",
            f"DisplayName= {SERVICE_DISPLAY_NAME}",
            f"start= {start_type}",
        ],
        capture_output=True,
        text=True,
        timeout=8,
        creationflags=0x08000000,
    )
    if res.returncode != 0 and "1073" not in (res.stdout + res.stderr):
        return (False, (res.stdout + res.stderr).strip())
    if "1073" in (res.stdout + res.stderr):
        subprocess.run(
            ["sc.exe", "config", SERVICE_NAME, f"binPath= {bin_path}", f"start= {start_type}"],
            capture_output=True,
            text=True,
            timeout=8,
            creationflags=0x08000000,
        )
    subprocess.run(
        ["sc.exe", "description", SERVICE_NAME, SERVICE_DESCRIPTION],
        capture_output=True,
        text=True,
        timeout=8,
        creationflags=0x08000000,
    )
    return (True, "Service registered successfully.")


def start_service(name: str = SERVICE_NAME) -> tuple[bool, str]:
    try:
        res = subprocess.run(
            ["sc.exe", "start", name],
            capture_output=True,
            text=True,
            timeout=8,
            creationflags=0x08000000,
        )
        out = (res.stdout + res.stderr).strip()
        return (res.returncode == 0 or "1056" in out, out)
    except subprocess.TimeoutExpired:
        return (False, "Service start timed out.")


def stop_service(name: str = SERVICE_NAME) -> tuple[bool, str]:
    try:
        res = subprocess.run(
            ["sc.exe", "stop", name],
            capture_output=True,
            text=True,
            timeout=8,
            creationflags=0x08000000,
        )
        out = (res.stdout + res.stderr).strip()
        return (res.returncode == 0 or "1062" in out or "1060" in out, out)
    except subprocess.TimeoutExpired:
        return (False, "Service stop timed out.")


def uninstall_service(name: str = SERVICE_NAME) -> tuple[bool, str]:
    stop_service(name)
    time.sleep(0.3)
    try:
        res = subprocess.run(
            ["sc.exe", "delete", name],
            capture_output=True,
            text=True,
            timeout=8,
            creationflags=0x08000000,
        )
        out = (res.stdout + res.stderr).strip()
        return (res.returncode == 0 or "1060" in out, out)
    except subprocess.TimeoutExpired:
        return (False, "Service delete timed out.")


class _ManagedTask:
    def __init__(self, task_id: str, engine: CopyEngine) -> None:
        self.task_id = task_id
        self.engine = engine
        self._prompt_lock = threading.Lock()
        self._pending_prompts: dict[str, tuple[threading.Event, dict[str, Any]]] = {}
        self.prompt_queue: list[dict[str, Any]] = []
        self.finished_ts: float | None = None

    def ask_prompt(self, payload: dict[str, Any], timeout: float = 3600.0) -> dict[str, Any] | None:
        pid = secrets.token_hex(8)
        ev = threading.Event()
        entry: dict[str, Any] = {"prompt_id": pid, **payload}
        with self._prompt_lock:
            self._pending_prompts[pid] = (ev, {})
            self.prompt_queue.append(entry)
        if not ev.wait(timeout=timeout):
            with self._prompt_lock:
                self._pending_prompts.pop(pid, None)
            return None
        with self._prompt_lock:
            _e, resp = self._pending_prompts.pop(pid, (ev, {}))
            return resp

    def resolve_prompt(self, prompt_id: str, response: dict[str, Any]) -> bool:
        with self._prompt_lock:
            item = self._pending_prompts.get(prompt_id)
            if not item:
                return False
            ev, box = item
            box.update(response)
            self.prompt_queue = [p for p in self.prompt_queue if p.get("prompt_id") != prompt_id]
            ev.set()
            return True


class ServiceCore:
    """Runs Windows Named Pipe IPC server and manages CopyEngine instances inside FlashCopierService."""

    def __init__(self, pipe_name: str = IPC_PIPE_NAME) -> None:
        self.pipe_name = pipe_name
        self.token = get_or_create_ipc_token()
        self._stop_event = threading.Event()
        self._pipe_server: NamedPipeServer | None = None
        self._tasks: dict[str, _ManagedTask] = {}
        self._lock = threading.RLock()
        self._task_seq = 0

    def start(self) -> None:
        self._stop_event.clear()
        self._pipe_server = NamedPipeServer(
            self.pipe_name,
            self._dispatch,
            allow_authenticated_users=True,
            thread_name="FCServicePipeAccept",
        )
        self._pipe_server.start()

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            for t in self._tasks.values():
                t.engine.cancel()
        if self._pipe_server is not None:
            self._pipe_server.stop()
            self._pipe_server = None

    def serve_forever(self) -> None:
        self.start()
        while not self._stop_event.is_set():
            self._stop_event.wait(0.5)

    def _prune_finished_tasks(self, max_age_sec: float = 600.0) -> None:
        now = time.monotonic()
        with self._lock:
            to_drop: list[str] = []
            for tid, mt in self._tasks.items():
                if mt.engine.is_finished:
                    if mt.finished_ts is None:
                        mt.finished_ts = now
                    elif (now - mt.finished_ts) >= max_age_sec:
                        to_drop.append(tid)
            for tid in to_drop:
                self._tasks.pop(tid, None)

    def _dispatch(self, req: dict[str, Any]) -> dict[str, Any]:
        if req.get("token") != self.token:
            return {"ok": False, "error": "unauthorized"}

        cmd = req.get("cmd")
        if cmd == "ping":
            return {"ok": True, "service": SERVICE_NAME, "version": "1.1"}

        if cmd == "list_tasks":
            self._prune_finished_tasks()
            with self._lock:
                out = []
                for tid, mt in self._tasks.items():
                    with mt.engine._lock:
                        st = mt.engine.stats
                        out.append(
                            {
                                "task_id": tid,
                                "mode": mt.engine.mode,
                                "dest_dir": str(mt.engine.dest_dir),
                                "state": st.state,
                                "total_bytes": st.total_bytes,
                                "total_bytes_copied": st.total_bytes_copied,
                            }
                        )
                return {"ok": True, "tasks": out}

        if cmd == "start_task":
            self._prune_finished_tasks()
            mode: TaskMode = req["mode"]
            sources = [Path(p) for p in req["sources"]]
            dest_dir = Path(req["dest_dir"])
            cfg = AppConfig.load()
            opts = req.get("options") or {}
            if isinstance(opts, dict):
                for key in (
                    "default_collision_policy",
                    "default_error_policy",
                    "default_copy_end",
                    "speed_limit_enabled",
                    "speed_limit_kbps",
                    "copy_error_retry_interval_ms",
                    "max_error_retries",
                    "bad_disk_recovery",
                    "bad_disk_retries",
                    "bad_disk_action",
                    "ignore_fat_dst_shift",
                    "preserve_attributes_on_copy",
                    "preserve_attributes_on_move",
                    "preserve_timestamps",
                    "delete_unfinished_copies",
                    "dont_delete_on_copy_error",
                    "rename_old_pattern",
                    "rename_new_pattern",
                    "resume_no_age_verification",
                    "fast_free_space_check",
                    "copy_buffer_size",
                    "speed_averaging_interval_ms",
                    "throttle_interval_ms",
                    "error_log_auto_save",
                    "error_log_auto_save_mode",
                    "error_log_file_name",
                ):
                    if key in opts:
                        setattr(cfg, key, opts[key])
            with self._lock:
                self._task_seq += 1
                tid = f"task_{self._task_seq}"
                mt_holder: list[_ManagedTask] = []

                def on_col(item: CopyItem, dst: Path) -> CollisionDecision:
                    resp = mt_holder[0].ask_prompt(
                        {"type": "collision", "source": str(item.source), "dest": str(dst), "size": item.size}
                    )
                    if not resp:
                        return CollisionDecision(action="cancel")
                    cd = Path(resp["custom_dest"]) if resp.get("custom_dest") else None
                    return CollisionDecision(
                        action=resp.get("action", "cancel"),
                        always=bool(resp.get("always", False)),
                        custom_dest=cd,
                        custom_rename_old=bool(resp.get("custom_rename_old", False)),
                    )

                def on_err(item: CopyItem, action_name: str, err_txt: str) -> ErrorDecision:
                    resp = mt_holder[0].ask_prompt(
                        {"type": "error", "source": str(item.source), "action": action_name, "error": err_txt}
                    )
                    if not resp:
                        return ErrorDecision(action="cancel")
                    return ErrorDecision(
                        action=resp.get("action", "cancel"),
                        always=bool(resp.get("always", False)),
                    )

                def on_disk(issues: list[DiskSpaceIssue]) -> bool:
                    resp = mt_holder[0].ask_prompt(
                        {
                            "type": "disk_space",
                            "issues": [
                                {"volume": i.volume, "required": i.required, "free": i.free, "missing": i.missing}
                                for i in issues
                            ],
                        }
                    )
                    return bool(resp and resp.get("proceed", False))

                eng = CopyEngine(
                    mode=mode,
                    sources=sources,
                    dest_dir=dest_dir,
                    config=cfg,
                    on_collision=on_col,
                    on_error=on_err,
                    on_disk_space=on_disk,
                )
                mt = _ManagedTask(tid, eng)
                mt_holder.append(mt)
                self._tasks[tid] = mt
                if opts.get("start_paused"):
                    eng.pause()
                eng.start()
            return {"ok": True, "task_id": tid}

        tid = req.get("task_id", "")
        with self._lock:
            mt = self._tasks.get(tid)
        if mt is None:
            return {"ok": False, "error": f"unknown task: {tid}"}

        eng = mt.engine
        if cmd == "get_status":
            with eng._lock:
                st = eng.stats
                stats_dict = {
                    "state": st.state,
                    "current_index": st.current_index,
                    "total_files": st.total_files,
                    "current_file_bytes": st.current_file_bytes,
                    "current_file_total": st.current_file_total,
                    "total_bytes_copied": st.total_bytes_copied,
                    "total_bytes": st.total_bytes,
                    "speed_bps": st.speed_bps,
                    "eta_seconds": st.eta_seconds,
                    "current_source": st.current_source,
                    "current_dest": st.current_dest,
                    "listing_folder": st.listing_folder,
                }
                items_count = len(eng.items)
                done_count = sum(1 for i in eng.items if i.status != "pending")
                errors = [
                    {"timestamp": e.timestamp, "action": e.action, "target": e.target, "error_text": e.error_text}
                    for e in eng.error_log
                ]
            with mt._prompt_lock:
                prompts = list(mt.prompt_queue)
            return {
                "ok": True,
                "stats": stats_dict,
                "items_count": items_count,
                "done_count": done_count,
                "errors": errors,
                "prompts": prompts,
            }

        if cmd == "get_items":
            items = eng.get_items_snapshot()
            return {
                "ok": True,
                "items": [
                    {
                        "source": str(i.source),
                        "dest": str(i.dest),
                        "size": i.size,
                        "is_dir": i.is_dir,
                        "status": i.status,
                        "bad_bytes": i.bad_bytes,
                    }
                    for i in items
                ],
            }

        if cmd == "pause":
            eng.pause()
            return {"ok": True}
        if cmd == "resume":
            eng.resume()
            return {"ok": True}
        if cmd == "skip":
            eng.skip_current()
            return {"ok": True}
        if cmd == "cancel":
            eng.cancel()
            return {"ok": True}
        if cmd == "move_items":
            eng.move_indices(req["indices"], req["direction"])
            return {"ok": True}
        if cmd == "remove_items":
            eng.remove_indices(req["indices"])
            return {"ok": True}
        if cmd == "clear_pending":
            eng.clear_pending()
            return {"ok": True}
        if cmd == "sort_items":
            eng.sort_pending(req["key"], reverse=bool(req.get("reverse", False)))
            return {"ok": True}
        if cmd == "add_paths":
            dst = Path(req["dest_dir"]) if req.get("dest_dir") else None
            added = eng.add_paths([Path(p) for p in req["paths"]], dest_dir=dst)
            return {"ok": True, "added": added}
        if cmd == "set_options":
            if "speed_limit_enabled" in req:
                eng.speed_limit_enabled = bool(req["speed_limit_enabled"])
            if "speed_limit_kbps" in req:
                eng.speed_limit_kbps = max(1, int(req["speed_limit_kbps"]))
            if "collision_policy" in req:
                eng.collision_policy = req["collision_policy"]
            if "error_policy" in req:
                eng.error_policy = req["error_policy"]
            if "copy_end_action" in req:
                eng.copy_end_action = req["copy_end_action"]
            if "bad_disk_recovery" in req:
                eng.bad_disk_recovery = bool(req["bad_disk_recovery"])
            return {"ok": True}
        if cmd == "resolve_prompt":
            ok = mt.resolve_prompt(req["prompt_id"], req["response"])
            return {"ok": ok}

        return {"ok": False, "error": f"unknown cmd: {cmd}"}


def run_win32_service() -> int:
    if os.name != "nt":
        return 1

    advapi32 = ctypes.windll.advapi32

    SERVICE_WIN32_OWN_PROCESS = 0x00000010
    SERVICE_START_PENDING = 0x00000002
    SERVICE_RUNNING = 0x00000004
    SERVICE_STOP_PENDING = 0x00000003
    SERVICE_STOPPED = 0x00000001
    SERVICE_ACCEPT_STOP = 0x00000001
    SERVICE_ACCEPT_SHUTDOWN = 0x00000004
    SERVICE_CONTROL_STOP = 0x00000001
    SERVICE_CONTROL_SHUTDOWN = 0x00000005

    class SERVICE_STATUS(ctypes.Structure):
        _fields_ = [
            ("dwServiceType", wintypes.DWORD),
            ("dwCurrentState", wintypes.DWORD),
            ("dwControlsAccepted", wintypes.DWORD),
            ("dwWin32ExitCode", wintypes.DWORD),
            ("dwServiceSpecificExitCode", wintypes.DWORD),
            ("dwCheckPoint", wintypes.DWORD),
            ("dwWaitHint", wintypes.DWORD),
        ]

    SERVICE_MAIN_PROC = ctypes.WINFUNCTYPE(None, wintypes.DWORD, ctypes.POINTER(wintypes.LPWSTR))
    HANDLER_EX_PROC = ctypes.WINFUNCTYPE(
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID
    )

    class SERVICE_TABLE_ENTRYW(ctypes.Structure):
        _fields_ = [
            ("lpServiceName", wintypes.LPWSTR),
            ("lpServiceProc", SERVICE_MAIN_PROC),
        ]

    # Declare 64-bit safe argtypes/restype so SERVICE_STATUS_HANDLE is not truncated on x64
    advapi32.RegisterServiceCtrlHandlerExW.argtypes = [
        wintypes.LPCWSTR,
        HANDLER_EX_PROC,
        wintypes.LPVOID,
    ]
    advapi32.RegisterServiceCtrlHandlerExW.restype = wintypes.HANDLE
    advapi32.SetServiceStatus.argtypes = [wintypes.HANDLE, ctypes.POINTER(SERVICE_STATUS)]
    advapi32.SetServiceStatus.restype = wintypes.BOOL
    advapi32.StartServiceCtrlDispatcherW.argtypes = [ctypes.POINTER(SERVICE_TABLE_ENTRYW)]
    advapi32.StartServiceCtrlDispatcherW.restype = wintypes.BOOL

    core = ServiceCore()
    status_handle = wintypes.HANDLE(0)

    def set_status(state: int, wait_hint: int = 0) -> None:
        st = SERVICE_STATUS()
        st.dwServiceType = SERVICE_WIN32_OWN_PROCESS
        st.dwCurrentState = state
        st.dwControlsAccepted = (SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN) if state == SERVICE_RUNNING else 0
        st.dwWin32ExitCode = 0
        st.dwServiceSpecificExitCode = 0
        st.dwCheckPoint = 0
        st.dwWaitHint = wait_hint
        advapi32.SetServiceStatus(status_handle, ctypes.byref(st))

    def ctrl_handler(control: int, _event_type: int, _event_data: int, _ctx: int) -> int:
        if control in (SERVICE_CONTROL_STOP, SERVICE_CONTROL_SHUTDOWN):
            set_status(SERVICE_STOP_PENDING, 3000)
            core.stop()
            return 0
        return 0

    handler_ref = HANDLER_EX_PROC(ctrl_handler)

    def service_main(_argc: int, _argv: object) -> None:
        nonlocal status_handle
        status_handle = advapi32.RegisterServiceCtrlHandlerExW(SERVICE_NAME, handler_ref, None)
        if not status_handle:
            return
        set_status(SERVICE_START_PENDING, 3000)
        try:
            core.start()
            set_status(SERVICE_RUNNING)
            while not core._stop_event.is_set():
                core._stop_event.wait(0.5)
        finally:
            core.stop()
            set_status(SERVICE_STOPPED)

    main_ref = SERVICE_MAIN_PROC(service_main)
    table = (SERVICE_TABLE_ENTRYW * 2)()
    table[0].lpServiceName = SERVICE_NAME
    table[0].lpServiceProc = main_ref
    table[1].lpServiceName = None
    table[1].lpServiceProc = ctypes.cast(None, SERVICE_MAIN_PROC)

    ok = advapi32.StartServiceCtrlDispatcherW(table)
    if not ok:
        core.serve_forever()
    return 0


if __name__ == "__main__":
    if "--console" in sys.argv:
        ServiceCore().serve_forever()
    else:
        raise SystemExit(run_win32_service())
