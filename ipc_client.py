"""IPC client and RemoteCopyAdapter bridging Desktop CopyWindow to FlashCopierService."""

from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path
from typing import Any, Callable, Literal

from config import AppConfig, CollisionPolicy, CopyEndAction, ErrorPolicy
from engine import (
    CollisionDecision,
    CopyItem,
    CopyStats,
    DiskSpaceIssue,
    ErrorDecision,
    ErrorLogEntry,
    TaskMode,
)
from service import IPC_HOST, IPC_PORT, get_or_create_ipc_token


class ServiceClient:
    """Thread-safe RPC client for SuperWagMakService."""

    def __init__(self, host: str = IPC_HOST, port: int = IPC_PORT, timeout: float = 3.0) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.token = get_or_create_ipc_token()

    def call(self, cmd: str, **params: Any) -> dict[str, Any]:
        payload = {"cmd": cmd, "token": self.token, **params}
        with socket.create_connection((self.host, self.port), timeout=self.timeout) as sock:
            sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
            f = sock.makefile("r", encoding="utf-8", errors="replace")
            line = f.readline()
            if not line:
                raise ConnectionError("Empty response from SuperWagMakService")
            resp = json.loads(line)
            if not resp.get("ok", False):
                raise RuntimeError(resp.get("error", "Service command failed"))
            return resp

    def is_available(self) -> bool:
        try:
            resp = self.call("ping")
            return bool(resp.get("ok"))
        except Exception:
            return False

    def start_task(
        self,
        mode: str,
        sources: list[Path],
        dest_dir: Path,
        options: dict[str, Any] | None = None,
    ) -> str:
        params: dict[str, Any] = {"mode": mode, "sources": [str(s) for s in sources], "dest_dir": str(dest_dir)}
        if options:
            params["options"] = options
        resp = self.call("start_task", **params)
        return str(resp["task_id"])

    def get_status(self, task_id: str) -> dict[str, Any]:
        return self.call("get_status", task_id=task_id)

    def get_items(self, task_id: str) -> list[dict[str, Any]]:
        return list(self.call("get_items", task_id=task_id).get("items", []))

    def list_tasks(self) -> list[dict[str, Any]]:
        return list(self.call("list_tasks").get("tasks", []))

    def resolve_prompt(self, task_id: str, prompt_id: str, response: dict[str, Any]) -> None:
        self.call("resolve_prompt", task_id=task_id, prompt_id=prompt_id, response=response)


class RemoteCopyAdapter:
    """Drop-in CopyEngine adapter that delegates execution to SuperWagMakService."""

    def __init__(
        self,
        client: ServiceClient,
        mode: TaskMode,
        sources: list[Path],
        dest_dir: Path,
        config: AppConfig,
        on_collision: Callable[[CopyItem, Path], CollisionDecision] | None = None,
        on_error: Callable[[CopyItem, str, str], ErrorDecision] | None = None,
        on_disk_space: Callable[[list[DiskSpaceIssue]], bool] | None = None,
    ) -> None:
        self.client = client
        self.mode: TaskMode = mode
        self.initial_sources = [Path(s) for s in sources]
        self.dest_dir = Path(dest_dir)
        self.config = config
        self.on_collision = on_collision
        self.on_error = on_error
        self.on_disk_space = on_disk_space

        self._collision_policy: CollisionPolicy = config.default_collision_policy
        self._error_policy: ErrorPolicy = config.default_error_policy
        self._copy_end_action: CopyEndAction = config.default_copy_end
        self._speed_limit_enabled: bool = config.speed_limit_enabled
        self._speed_limit_kbps: int = config.speed_limit_kbps
        self._bad_disk_recovery: bool = config.bad_disk_recovery

        self._lock = threading.RLock()
        self.stats = CopyStats(state="listing")
        self.items: list[CopyItem] = []
        self.error_log: list[ErrorLogEntry] = []
        self.task_id: str | None = None
        self._paused = False
        self.sync_items_enabled = False
        self._stop_poll = threading.Event()
        self._handled_prompts: set[str] = set()

    @property
    def is_paused(self) -> bool:
        return self._paused

    @property
    def is_finished(self) -> bool:
        return self.stats.state in ("done", "done_errors", "cancelled")

    @property
    def collision_policy(self) -> CollisionPolicy:
        return self._collision_policy

    @collision_policy.setter
    def collision_policy(self, val: CollisionPolicy) -> None:
        self._collision_policy = val
        if self.task_id:
            try:
                self.client.call("set_options", task_id=self.task_id, collision_policy=val)
            except Exception:
                pass

    @property
    def error_policy(self) -> ErrorPolicy:
        return self._error_policy

    @error_policy.setter
    def error_policy(self, val: ErrorPolicy) -> None:
        self._error_policy = val
        if self.task_id:
            try:
                self.client.call("set_options", task_id=self.task_id, error_policy=val)
            except Exception:
                pass

    @property
    def copy_end_action(self) -> CopyEndAction:
        return self._copy_end_action

    @copy_end_action.setter
    def copy_end_action(self, val: CopyEndAction) -> None:
        self._copy_end_action = val
        if self.task_id:
            try:
                self.client.call("set_options", task_id=self.task_id, copy_end_action=val)
            except Exception:
                pass

    @property
    def speed_limit_enabled(self) -> bool:
        return self._speed_limit_enabled

    @speed_limit_enabled.setter
    def speed_limit_enabled(self, val: bool) -> None:
        self._speed_limit_enabled = val
        if self.task_id:
            try:
                self.client.call("set_options", task_id=self.task_id, speed_limit_enabled=val)
            except Exception:
                pass

    @property
    def speed_limit_kbps(self) -> int:
        return self._speed_limit_kbps

    @speed_limit_kbps.setter
    def speed_limit_kbps(self, val: int) -> None:
        self._speed_limit_kbps = max(1, val)
        if self.task_id:
            try:
                self.client.call("set_options", task_id=self.task_id, speed_limit_kbps=self._speed_limit_kbps)
            except Exception:
                pass

    @property
    def bad_disk_recovery(self) -> bool:
        return self._bad_disk_recovery

    @bad_disk_recovery.setter
    def bad_disk_recovery(self, val: bool) -> None:
        self._bad_disk_recovery = bool(val)
        if self.task_id:
            try:
                self.client.call("set_options", task_id=self.task_id, bad_disk_recovery=self._bad_disk_recovery)
            except Exception:
                pass

    def start(self) -> None:
        c = self.config
        opts: dict[str, Any] = {
            "default_collision_policy": self._collision_policy,
            "default_error_policy": self._error_policy,
            "default_copy_end": self._copy_end_action,
            "speed_limit_enabled": self._speed_limit_enabled,
            "speed_limit_kbps": self._speed_limit_kbps,
            "copy_error_retry_interval_ms": c.copy_error_retry_interval_ms,
            "max_error_retries": c.max_error_retries,
            "bad_disk_recovery": self._bad_disk_recovery,
            "bad_disk_retries": c.bad_disk_retries,
            "bad_disk_action": c.bad_disk_action,
            "ignore_fat_dst_shift": c.ignore_fat_dst_shift,
            "preserve_attributes_on_copy": c.preserve_attributes_on_copy,
            "preserve_attributes_on_move": c.preserve_attributes_on_move,
            "preserve_timestamps": c.preserve_timestamps,
            "delete_unfinished_copies": c.delete_unfinished_copies,
            "dont_delete_on_copy_error": c.dont_delete_on_copy_error,
            "rename_old_pattern": c.rename_old_pattern,
            "rename_new_pattern": c.rename_new_pattern,
            "resume_no_age_verification": c.resume_no_age_verification,
            "fast_free_space_check": c.fast_free_space_check,
            "copy_buffer_size": c.copy_buffer_size,
            "speed_averaging_interval_ms": c.speed_averaging_interval_ms,
            "throttle_interval_ms": c.throttle_interval_ms,
            "error_log_auto_save": c.error_log_auto_save,
            "error_log_auto_save_mode": c.error_log_auto_save_mode,
            "error_log_file_name": c.error_log_file_name,
            "start_paused": self._paused,
        }
        self.task_id = self.client.start_task(self.mode, self.initial_sources, self.dest_dir, options=opts)
        if self._paused and self.task_id:
            try:
                self.client.call("pause", task_id=self.task_id)
            except Exception:
                pass
        threading.Thread(target=self._poll_loop, daemon=True, name="SWMRemotePoll").start()

    def _sync_items_now(self) -> None:
        if not self.task_id:
            return
        raw_items = self.client.get_items(self.task_id)
        with self._lock:
            self.items = [
                CopyItem(
                    source=Path(i["source"]),
                    dest=Path(i["dest"]),
                    size=int(i["size"]),
                    is_dir=bool(i["is_dir"]),
                    status=i["status"],
                    bad_bytes=int(i.get("bad_bytes", 0)),
                )
                for i in raw_items
            ]

    def _poll_loop(self) -> None:
        last_sig: tuple[int, int, str] = (-1, -1, "")
        last_sync_t = 0.0
        while not self._stop_poll.is_set() and self.task_id:
            try:
                res = self.client.get_status(self.task_id)
                st_raw = res["stats"]
                cnt = int(res.get("items_count", 0))
                done_cnt = int(res.get("done_count", st_raw.get("current_index", 0)))
                cur_state = str(st_raw.get("state", ""))
                is_done_state = cur_state in ("done", "done_errors", "cancelled")

                sig = (cnt, done_cnt, cur_state)
                now = time.monotonic()
                if is_done_state or (self.sync_items_enabled and sig != last_sig and (cnt != last_sig[0] or (now - last_sync_t) >= 0.45)):
                    last_sig = sig
                    last_sync_t = now
                    self._sync_items_now()

                with self._lock:
                    self.stats = CopyStats(**st_raw)
                    self.error_log = [ErrorLogEntry(**e) for e in res.get("errors", [])]

                for p in res.get("prompts", []):
                    pid = p["prompt_id"]
                    if pid in self._handled_prompts:
                        continue
                    self._handled_prompts.add(pid)
                    threading.Thread(target=self._handle_prompt, args=(p,), daemon=True).start()

                if self.is_finished:
                    break
            except Exception:
                pass
            time.sleep(max(0.05, self.config.ui_update_interval_ms / 1000.0))

    def _handle_prompt(self, p: dict[str, Any]) -> None:
        assert self.task_id is not None
        pid = p["prompt_id"]
        ptype = p["type"]
        if ptype == "collision" and self.on_collision:
            item = CopyItem(source=Path(p["source"]), dest=Path(p["dest"]), size=int(p.get("size", 0)))
            dec = self.on_collision(item, Path(p["dest"]))
            if dec.always and dec.action in (
                "skip",
                "resume",
                "overwrite",
                "overwrite_if_different",
                "rename_new",
                "rename_old",
            ):
                self._collision_policy = dec.action  # type: ignore[assignment]
            self.client.resolve_prompt(
                self.task_id,
                pid,
                {
                    "action": dec.action,
                    "always": dec.always,
                    "custom_dest": str(dec.custom_dest) if dec.custom_dest else None,
                    "custom_rename_old": dec.custom_rename_old,
                },
            )
        elif ptype == "error" and self.on_error:
            item = CopyItem(source=Path(p["source"]), dest=self.dest_dir)
            dec = self.on_error(item, p["action"], p["error"])
            if dec.always and dec.action in ("cancel", "skip", "retry", "end_of_list"):
                self._error_policy = dec.action  # type: ignore[assignment]
            self.client.resolve_prompt(self.task_id, pid, {"action": dec.action, "always": dec.always})
        elif ptype == "disk_space" and self.on_disk_space:
            issues = [DiskSpaceIssue(**i) for i in p["issues"]]
            proceed = self.on_disk_space(issues)
            self.client.resolve_prompt(self.task_id, pid, {"proceed": proceed})

    def pause(self) -> None:
        self._paused = True
        if self.task_id:
            try:
                self.client.call("pause", task_id=self.task_id)
            except Exception:
                pass

    def resume(self) -> None:
        self._paused = False
        if self.task_id:
            try:
                self.client.call("resume", task_id=self.task_id)
            except Exception:
                pass

    def toggle_pause(self) -> bool:
        if self._paused:
            self.resume()
        else:
            self.pause()
        return self._paused

    def skip_current(self) -> None:
        if self.task_id:
            try:
                self.client.call("skip", task_id=self.task_id)
            except Exception:
                pass

    def cancel(self) -> None:
        self._stop_poll.set()
        with self._lock:
            self.stats.state = "cancelled"
        if self.task_id:
            try:
                self.client.call("cancel", task_id=self.task_id)
            except Exception:
                pass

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
        if self.task_id:
            self.client.call("move_items", task_id=self.task_id, indices=indices, direction=direction)
            self._sync_items_now()

    def remove_indices(self, indices: list[int]) -> None:
        if self.task_id:
            self.client.call("remove_items", task_id=self.task_id, indices=indices)
            self._sync_items_now()

    def clear_pending(self) -> None:
        if self.task_id:
            self.client.call("clear_pending", task_id=self.task_id)
            self._sync_items_now()

    def sort_pending(self, key: Literal["src_path", "src_name", "dest_path", "size", "ext"], reverse: bool = False) -> None:
        if self.task_id:
            self.client.call("sort_items", task_id=self.task_id, key=key, reverse=reverse)
            self._sync_items_now()

    def add_paths(self, paths: list[Path], dest_dir: Path | None = None) -> int:
        if self.task_id:
            kwargs: dict[str, Any] = {"task_id": self.task_id, "paths": [str(p) for p in paths]}
            if dest_dir is not None:
                kwargs["dest_dir"] = str(dest_dir)
            res = self.client.call("add_paths", **kwargs)
            self._sync_items_now()
            return int(res.get("added", 0))
        return 0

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
        srcs = [Path(raw["source"]) for raw in payload.get("items", []) if raw.get("source")]
        return self.add_paths(srcs)

    def write_transfer_log(self, path: Path | None = None) -> Path:
        ts_stamp = time.strftime("%Y%m%d_%H%M%S")
        out = Path(path) if path is not None else (self.dest_dir if self.dest_dir.exists() else Path.home()) / f"FlashCopier_log_{ts_stamp}.txt"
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
