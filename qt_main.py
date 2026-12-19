"""PySide6 Background Tray & Transfer Controller for FlashCopier 1.1."""

from __future__ import annotations

import ctypes
import os
import secrets
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QFileDialog, QWidget

from config import (
    APP_NAME,
    APP_VERSION,
    AppConfig,
    CopyEndAction,
    apply_process_priority,
    is_compiled_app,
    set_start_with_windows,
)
from engine import TaskMode, format_speed, is_network_path
from explorer_hook import ExplorerPasteInterceptor, read_clipboard_drop
from i18n import tr
from ipc_client import RemoteCopyAdapter
from qt_copy import CopyTaskPane, CopyWindow
from qt_dialogs import (
    AboutDialog,
    ConfigDialog,
    MoveConfirmDialog,
    ShutdownCountdownDialog,
    UpdateCheckDialog,
    open_help_page,
    show_themed_message,
)
from sc2_api_server import SC2ApiServer, get_win_username
from updater import UpdateInfo, check_for_updates
from win_ipc import NamedPipeServer, named_pipe_request
from tray import (
    ID_ABOUT,
    ID_CANCEL_ALL,
    ID_CONFIG,
    ID_EXIT,
    ID_FTP_COPY,
    ID_HELP,
    ID_NEW_COPY,
    ID_NEW_MOVE,
    ID_PAUSE_RESUME_ALL,
    ID_SHOW_HOST,
    ID_TASK_BASE,
    ID_TOGGLE_ACTIVATE,
    Win32TrayIcon,
)
from ftp_dialogs import FtpTransferWizardDialog

def get_ui_pipe_name() -> str:
    raw = get_win_username() if os.name == "nt" else os.environ.get("USER", "user")
    safe = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in raw) or "user"
    return rf"\\.\pipe\FlashCopierUI_IPC_{safe}"


def _get_ui_token_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
    d = Path(base) / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d / "ui.token"


def get_or_create_ui_token() -> str:
    p = _get_ui_token_path()
    if p.exists():
        tok = p.read_text(encoding="utf-8").strip()
        if tok:
            return tok
    tok = secrets.token_hex(16)
    p.write_text(tok, encoding="utf-8")
    return tok


def send_to_existing_instance(payload: dict[str, Any]) -> bool:
    try:
        tok = get_or_create_ui_token()
        resp = named_pipe_request(get_ui_pipe_name(), {"token": tok, **payload}, timeout=1.0)
        return bool(resp.get("ok"))
    except Exception:
        return False


class _MainBridge(QObject):
    tray_cmd = Signal(int)
    ipc_cmd = Signal(object)
    task_req = Signal(str, object, object)
    update_found = Signal(object)


class MainWindow(QWidget):
    """Headless background controller hosting Tray, Explorer Hooks, Singleton ConfigDialog, and CopyWindows."""

    def __init__(self, config: AppConfig, start_in_tray: bool = True) -> None:
        super().__init__(None)
        self.config_obj = config
        self.active = config.activate_on_start
        self.tasks: list[CopyWindow] = []
        self._tray_task_refs: list[tuple[CopyWindow, CopyTaskPane]] = []
        self._tray_lock = threading.Lock()
        self._config_dlg: ConfigDialog | None = None
        self.tray: Win32TrayIcon | None = None
        self.paste_hook: ExplorerPasteInterceptor | None = None
        self.sc2_api: SC2ApiServer | None = None
        self._ui_pipe: NamedPipeServer | None = None
        self._ui_token = get_or_create_ui_token()
        self._pending_cli_batches: dict[tuple[str, str], tuple[list[Path], QTimer]] = {}
        self._exiting = False

        self._bridge = _MainBridge(self)
        self._bridge.tray_cmd.connect(self._on_tray_command, Qt.ConnectionType.QueuedConnection)
        self._bridge.ipc_cmd.connect(self._handle_remote_ui_cmd, Qt.ConnectionType.QueuedConnection)
        self._bridge.task_req.connect(
            lambda m, s, d: self.launch_task(m, s, d),  # type: ignore[arg-type]
            Qt.ConnectionType.QueuedConnection,
        )
        self._bridge.update_found.connect(self._on_auto_update_found, Qt.ConnectionType.QueuedConnection)

        apply_process_priority(config.process_priority)
        config.show_tray_icon = True
        config.minimize_to_tray = True
        if is_compiled_app():
            set_start_with_windows(bool(config.start_with_windows))

        self._setup_tray()
        self._setup_paste_hook()
        self._setup_sc2_api()
        self._start_ui_ipc_server()

        if not start_in_tray:
            QTimer.singleShot(80, self._open_config)
        QTimer.singleShot(15000, self._maybe_auto_check_updates)

    def _toggle_active(self) -> bool:
        self.active = not self.active
        if self.tray is not None:
            self.tray.refresh_icon()
        if self._config_dlg is not None:
            self._config_dlg.sync_active_state(self.active)
        return self.active

    def _get_tray_tasks_snapshot(self) -> list[str]:
        L = self.config_obj.language
        refs: list[tuple[CopyWindow, CopyTaskPane]] = []
        labels: list[str] = []
        for w in list(self.tasks):
            for pane in list(w.all_panes()):
                refs.append((w, pane))
                if pane._waiting_mode:
                    labels.append(f"○ {pane.short_label}")
                    continue
                with pane.engine._lock:
                    st = pane.engine.stats
                    pct = int(100 * st.total_bytes_copied / st.total_bytes) if st.total_bytes > 0 else 0
                    spd = st.speed_bps
                    paused = pane.engine.is_paused
                    state = st.state
                dst_name = Path(pane.engine.dest_dir).name or str(pane.engine.dest_dir)
                if paused:
                    status_part = f"{pct}% · {tr(L, 'btn_pause')}"
                    prefix = "⏸"
                elif state in ("done", "done_errors"):
                    status_part = "100%"
                    prefix = "✓" if state == "done" else "⚠"
                else:
                    status_part = f"{pct}% · {format_speed(spd)}"
                    prefix = "↻"
                row_lbl = f"{prefix} {pane.short_label} → {dst_name}  ({status_part})"
                labels.append(row_lbl[:110])
        with self._tray_lock:
            self._tray_task_refs = refs
        return labels

    def _setup_tray(self) -> None:
        if os.name != "nt":
            return
        self.config_obj.show_tray_icon = True
        self.config_obj.minimize_to_tray = True
        if self.tray is None:
            self.tray = Win32TrayIcon(
                tooltip=f"{APP_NAME} {APP_VERSION}",
                on_command=lambda cmd: self._bridge.tray_cmd.emit(cmd),
                is_active_fn=lambda: self.active,
                get_task_count_fn=lambda: sum(len(w.all_panes()) for w in self.tasks),
                get_lang_fn=lambda: self.config_obj.language,
                get_tasks_snapshot_fn=self._get_tray_tasks_snapshot,
                on_explorer_restarted=self._on_explorer_restarted,
            )
            self.tray.start()

    def _on_explorer_restarted(self) -> None:
        if self.paste_hook is not None:
            self.paste_hook.reinstall_hook()

    def _setup_paste_hook(self) -> None:
        if os.name != "nt":
            return
        self.paste_hook = ExplorerPasteInterceptor(
            is_active_fn=lambda: self.active,
            get_handled_processes_fn=lambda: self.config_obj.handled_processes,
            on_paste_intercept=lambda mode, srcs, dst: self._bridge.task_req.emit(mode, srcs, dst),
        )
        self.paste_hook.start()

    def _setup_sc2_api(self) -> None:
        if os.name != "nt":
            return

        def _get_str(sid: int) -> str:
            if sid == 51:
                return f"Copy here with {APP_NAME}"
            if sid == 52:
                return f"Move here with {APP_NAME}"
            return ""

        self.sc2_api = SC2ApiServer(
            is_active_fn=lambda: self.active,
            on_execute_list=lambda mode, srcs, dst: self._bridge.task_req.emit(mode, srcs, dst),
            get_string_fn=_get_str,
        )
        self.sc2_api.start()

    def _start_ui_ipc_server(self) -> None:
        def _handle_ui_req(req: dict[str, Any]) -> dict[str, Any]:
            if req.get("token") != self._ui_token:
                return {"ok": False}
            self._bridge.ipc_cmd.emit(req)
            return {"ok": True}

        self._ui_pipe = NamedPipeServer(
            get_ui_pipe_name(),
            _handle_ui_req,
            allow_authenticated_users=False,
            thread_name="FC_UI_Pipe",
        )
        self._ui_pipe.start()

    def _handle_remote_ui_cmd(self, req: dict[str, Any]) -> None:
        cmd = req.get("cmd")
        if cmd == "ping":
            return
        if cmd in ("show", "config"):
            self._open_config()
        elif cmd == "task":
            mode: TaskMode = req["mode"]
            sources = [Path(p) for p in req["sources"]]
            dest = Path(req["dest"]) if req.get("dest") else None
            self._enqueue_cli_task(mode, sources, dest)
        elif cmd == "paste":
            self.paste_from_clipboard(Path(req["dest"]))

    def _enqueue_cli_task(self, mode: TaskMode, sources: list[Path], dest: Path | None) -> None:
        key = (mode, str(dest) if dest is not None else "")
        if key in self._pending_cli_batches:
            existing, tmr = self._pending_cli_batches[key]
            tmr.stop()
            existing.extend(sources)
        else:
            existing = list(sources)
            tmr = QTimer(self)
            tmr.setSingleShot(True)

        def _flush(k: tuple[str, str] = key, m: TaskMode = mode, d: Path | None = dest) -> None:
            entry = self._pending_cli_batches.pop(k, None)
            if entry:
                self.launch_cli_task(m, entry[0], d)

        try:
            tmr.timeout.disconnect()
        except Exception:
            pass
        tmr.timeout.connect(_flush)
        tmr.start(250)
        self._pending_cli_batches[key] = (existing, tmr)

    def _focus_tray_task(self, ref_idx: int) -> None:
        with self._tray_lock:
            if not (0 <= ref_idx < len(self._tray_task_refs)):
                return
            win, pane = self._tray_task_refs[ref_idx]
        if win not in self.tasks:
            return
        idx = win.transfer_tabs.indexOf(pane)
        if idx >= 0:
            win.transfer_tabs.setCurrentIndex(idx)
        win.showNormal()
        win.raise_()
        win.activateWindow()

    def _pause_or_resume_all(self) -> None:
        running_panes = [
            p
            for w in list(self.tasks)
            for p in w.all_panes()
            if not p._waiting_mode and not p.engine.is_finished
        ]
        if not running_panes:
            return
        any_unpaused = any(not p.engine.is_paused for p in running_panes)
        for p in running_panes:
            if any_unpaused and not p.engine.is_paused:
                p._toggle_pause()
            elif not any_unpaused and p.engine.is_paused:
                p._toggle_pause()

    def _on_tray_command(self, cmd: int) -> None:
        if cmd == ID_TOGGLE_ACTIVATE:
            self._toggle_active()
        elif cmd == ID_NEW_COPY:
            self._new_waiting_task("copy")
        elif cmd == ID_NEW_MOVE:
            self._new_waiting_task("move")
        elif cmd == ID_FTP_COPY:
            self._open_ftp_wizard()
        elif cmd == ID_PAUSE_RESUME_ALL:
            self._pause_or_resume_all()
        elif cmd == ID_CANCEL_ALL:
            self._cancel_all(close_windows=True)
        elif ID_TASK_BASE <= cmd < ID_TASK_BASE + 100:
            self._focus_tray_task(cmd - ID_TASK_BASE)
        elif cmd in (ID_CONFIG, ID_SHOW_HOST):
            self._open_config()
        elif cmd == ID_HELP:
            open_help_page()
        elif cmd == ID_ABOUT:
            parent = self._config_dlg if (self._config_dlg is not None and self._config_dlg.isVisible()) else None
            AboutDialog(
                parent,
                self.config_obj.language,
                config=self.config_obj,
                has_active_transfers_fn=self._has_running_transfers,
            ).exec()
        elif cmd == ID_EXIT:
            self._request_exit_app()

    @staticmethod
    def _is_cross_drive(sources: list[Path], dest_dir: Path) -> bool:
        if is_network_path(dest_dir) or any(is_network_path(s) for s in sources):
            return True
        dst_drive = dest_dir.resolve().drive.lower()
        for s in sources:
            if s.resolve().drive.lower() != dst_drive:
                return True
        return False

    def _find_merge_target(self, mode: TaskMode, sources: list[Path], dest_dir: Path) -> CopyTaskPane | None:
        cl_mode = self.config_obj.cl_handling_mode
        if cl_mode == "never":
            return None
        src_drives = {s.resolve().drive.lower() for s in sources if s.drive}
        dst_drive = dest_dir.resolve().drive.lower()
        has_net = is_network_path(dest_dir) or any(is_network_path(s) for s in sources)
        for win in self.tasks:
            for pane in win.all_panes():
                if pane._waiting_mode or pane.engine.is_finished or pane.mode != mode:
                    continue
                if has_net and isinstance(pane.engine, RemoteCopyAdapter):
                    continue
                w_src_drives = {s.resolve().drive.lower() for s in pane.engine.initial_sources if s.drive}
                w_dst_drive = pane.engine.dest_dir.resolve().drive.lower()
                same_src = bool(src_drives and w_src_drives and (src_drives & w_src_drives))
                same_dst = bool(dst_drive and dst_drive == w_dst_drive)
                if (
                    cl_mode == "always"
                    or (cl_mode == "same_src" and same_src)
                    or (cl_mode == "same_dest" and same_dst)
                    or (cl_mode == "same_both" and same_src and same_dst)
                    or (cl_mode == "same_either" and (same_src or same_dst))
                ):
                    return pane
        return None

    def launch_task(self, mode: TaskMode, sources: list[Path], dest_dir: Path) -> CopyWindow | None:
        try:
            return self._launch_task_inner(mode, sources, dest_dir)
        except Exception as exc:
            show_themed_message(
                None,
                APP_NAME,
                f"Failed to start transfer: {exc}",
                self.config_obj,
            )
            return None

    def _launch_task_inner(self, mode: TaskMode, sources: list[Path], dest_dir: Path) -> CopyWindow | None:
        # 1. Move Safety Confirmation
        if mode == "move":
            mv_cfg = self.config_obj.move_confirm_mode
            cross = self._is_cross_drive(sources, dest_dir)
            if mv_cfg == "always" or (mv_cfg == "cross_drive" and cross):
                dlg = MoveConfirmDialog(None, sources, dest_dir, cross, self.config_obj)
                dlg.exec()
                if dlg.choice == "cancel":
                    return None
                if dlg.choice == "copy":
                    mode = "copy"
                if dlg.apply_as_default and dlg.choice == "move":
                    self.config_obj.move_confirm_mode = "never"
                    self.config_obj.save()

        # 2. Queue Merging (if enabled in Behavior)
        target_pane = self._find_merge_target(mode, sources, dest_dir)
        if target_pane is not None:
            ok = True
            if self.config_obj.cl_handling_confirm:
                ok = show_themed_message(
                    target_pane.host, APP_NAME, tr(self.config_obj.language, "queue_merge_ask"), self.config_obj, confirm=True
                )
            if ok:
                target_pane.engine.add_paths(sources, dest_dir)
                return target_pane.host

        # 3. Tabbed Multi-Copy: open as a new tab inside existing open CopyWindow
        if self.config_obj.tabbed_multi_copy and self.tasks:
            host = self.tasks[0]
            host.add_transfer(mode, sources, dest_dir)
            if not self.config_obj.start_minimized:
                host.showNormal()
                host.activateWindow()
            return host

        # 4. New CopyWindow
        win = CopyWindow(
            mode=mode,
            sources=sources,
            dest_dir=dest_dir,
            config=self.config_obj,
            on_close_callback=self._on_task_closed,
            on_finish_action=self._handle_finish_action,
            on_config_applied=self._on_settings_applied,
            on_window_spawned=self._on_window_spawned,
        )
        self.tasks.append(win)
        if not self.config_obj.start_minimized:
            win.show()
        return win

    def _on_window_spawned(self, win: CopyWindow) -> None:
        if win not in self.tasks:
            self.tasks.append(win)

    def _open_ftp_wizard(self) -> None:
        parent = self._config_dlg if (self._config_dlg is not None and self._config_dlg.isVisible()) else None
        dlg = FtpTransferWizardDialog(parent, self.config_obj)
        if dlg.exec() and dlg.result_engine is not None:
            self.launch_custom_engine(dlg.result_engine, dlg.result_title, dlg.result_short_label)

    def launch_custom_engine(self, custom_engine: Any, title: str, short_label: str) -> CopyWindow:
        if self.config_obj.tabbed_multi_copy and self.tasks:
            host = self.tasks[0]
            host.add_transfer(
                "copy",
                [],
                None,
                custom_engine=custom_engine,
                custom_title=title,
                custom_short_label=short_label,
            )
            if not self.config_obj.start_minimized:
                host.showNormal()
                host.activateWindow()
            return host

        win = CopyWindow(
            mode="copy",
            sources=[],
            dest_dir=None,
            config=self.config_obj,
            on_close_callback=self._on_task_closed,
            on_finish_action=self._handle_finish_action,
            on_config_applied=self._on_settings_applied,
            on_window_spawned=self._on_window_spawned,
            custom_engine=custom_engine,
            custom_title=title,
            custom_short_label=short_label,
        )
        self.tasks.append(win)
        if not self.config_obj.start_minimized:
            win.show()
        return win

    def _new_waiting_task(self, mode: TaskMode) -> CopyWindow:
        if self.config_obj.tabbed_multi_copy and self.tasks:
            host = self.tasks[0]
            host.add_transfer(mode, [], None)
            host.showNormal()
            host.raise_()
            host.activateWindow()
            return host
        win = CopyWindow(
            mode=mode,
            sources=[],
            dest_dir=None,
            config=self.config_obj,
            on_close_callback=self._on_task_closed,
            on_finish_action=self._handle_finish_action,
            on_config_applied=self._on_settings_applied,
            on_window_spawned=self._on_window_spawned,
        )
        self.tasks.append(win)
        win.show()
        win.raise_()
        win.activateWindow()
        return win

    def launch_cli_task(self, mode: TaskMode, sources: list[Path], dest: Path | None) -> None:
        if dest is None:
            chosen = QFileDialog.getExistingDirectory(None, tr(self.config_obj.language, "to_label"))
            if not chosen:
                return
            dest = Path(chosen)
        self.launch_task(mode, sources, dest)

    def paste_from_clipboard(self, dest_dir: Path) -> None:
        drop = read_clipboard_drop(clear_if_move=True)
        if not drop:
            show_themed_message(None, APP_NAME, tr(self.config_obj.language, "clipboard_empty"), self.config_obj)
            return
        mode, files = drop
        self.launch_task(mode, files, dest_dir)

    def _on_task_closed(self, win: CopyWindow) -> None:
        if win in self.tasks:
            self.tasks.remove(win)

    def _on_settings_applied(self) -> None:
        self._setup_tray()
        apply_process_priority(self.config_obj.process_priority)
        if self.tray is not None:
            self.tray.refresh_icon()
        if self._config_dlg is not None:
            self._config_dlg.sync_active_state(self.active)
        for t in self.tasks:
            t.refresh_theme()

    def _open_config(self) -> None:
        if self._config_dlg is None:
            self._config_dlg = ConfigDialog(
                None,
                self.config_obj,
                on_apply=self._on_settings_applied,
                is_active_fn=lambda: self.active,
                on_toggle_active=self._toggle_active,
                on_exit_app=self._request_exit_app,
                has_active_transfers_fn=self._has_running_transfers,
            )
        self._config_dlg.sync_active_state(self.active)
        self._config_dlg.showNormal()
        self._config_dlg.raise_()
        self._config_dlg.activateWindow()

    def _cancel_all(self, close_windows: bool = False) -> None:
        for w in list(self.tasks):
            for pane in list(w.all_panes()):
                if not pane._waiting_mode and not pane.engine.is_finished:
                    pane.engine.cancel()
            if close_windows:
                w.close()

    def _has_running_transfers(self) -> bool:
        return any(
            not p._waiting_mode and not p.engine.is_finished
            for w in self.tasks
            for p in w.all_panes()
        )

    def _maybe_auto_check_updates(self) -> None:
        if self._exiting or not self.config_obj.auto_check_updates:
            return
        if (time.time() - float(self.config_obj.last_update_check_ts or 0.0)) < 86400.0:
            return

        def _worker() -> None:
            try:
                info = check_for_updates(APP_VERSION)
                self.config_obj.last_update_check_ts = time.time()
                self.config_obj.save()
                if info.is_update_available:
                    self._bridge.update_found.emit(info)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True, name="FCAutoUpdateCheck").start()

    def _on_auto_update_found(self, info: UpdateInfo) -> None:
        if self._exiting or self._has_running_transfers():
            return
        parent = self._config_dlg if (self._config_dlg is not None and self._config_dlg.isVisible()) else None
        UpdateCheckDialog(
            parent,
            self.config_obj,
            prefetched_info=info,
            has_active_transfers_fn=self._has_running_transfers,
        ).exec()

    def _request_exit_app(self) -> None:
        if self._has_running_transfers():
            parent = self._config_dlg if (self._config_dlg is not None and self._config_dlg.isVisible()) else None
            ok = show_themed_message(
                parent,
                APP_NAME,
                tr(self.config_obj.language, "exit_confirm_active"),
                self.config_obj,
                confirm=True,
            )
            if not ok:
                return
        self._on_exit()

    def _handle_finish_action(self, pane: CopyTaskPane, action: CopyEndAction, cmd: str, app_path: str) -> None:
        if action == "start_paused":
            for w in list(self.tasks):
                for p in w.all_panes():
                    if not p._waiting_mode and not p.engine.is_finished and p.engine.is_paused:
                        p.engine.copy_end_action = "start_paused"
                        lbl = dict(p._end_map).get("start_paused")
                        if lbl:
                            p.end_cb_top.blockSignals(True)
                            p.end_cb_top.setCurrentText(lbl)
                            p.end_cb_top.blockSignals(False)
                        p._toggle_pause()
                        return
            return

        if action in ("close_app", "sleep", "shutdown_log"):
            other_running = [
                p
                for w in list(self.tasks)
                for p in w.all_panes()
                if p is not pane and not p._waiting_mode and not p.engine.is_finished
            ]
            if other_running:
                # Defer system/app shutdown until the remaining active tab(s) finish
                nxt = other_running[-1]
                if nxt.engine.copy_end_action in ("close", "keep_open", "keep_open_on_error"):
                    nxt.engine.copy_end_action = action
                    lbl = dict(nxt._end_map).get(action)
                    if lbl:
                        nxt.end_cb_top.blockSignals(True)
                        nxt.end_cb_top.setCurrentText(lbl)
                        nxt.end_cb_top.blockSignals(False)
                return

        if action == "close_app":
            QTimer.singleShot(500, self._on_exit)
        elif action == "sleep":
            if os.name == "nt":
                try:
                    ctypes.windll.powrprof.SetSuspendState(0, 1, 0)
                except Exception:
                    pass
        elif action == "shutdown_log":
            base = os.environ.get("APPDATA") or str(Path.home())
            log_dir = Path(base) / APP_NAME / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_path = log_dir / f"transfer_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
            pane.engine.write_transfer_log(log_path)
            dlg = ShutdownCountdownDialog(None, log_path, seconds=15, config=self.config_obj)
            if dlg.exec() and dlg.confirmed and os.name == "nt":
                try:
                    subprocess.Popen(["shutdown", "/s", "/t", "0"])
                except OSError:
                    pass
        elif action == "run_cmd" and cmd:
            try:
                subprocess.Popen(cmd, shell=True)
            except OSError:
                pass
        elif action == "run_app" and app_path:
            try:
                subprocess.Popen([app_path])
            except OSError:
                pass

    def _on_exit(self) -> None:
        if self._exiting:
            return
        self._exiting = True
        self._cancel_all(close_windows=True)
        if self._config_dlg is not None:
            self._config_dlg.close()
            self._config_dlg = None
        if self._ui_pipe is not None:
            self._ui_pipe.stop()
            self._ui_pipe = None
        if self.paste_hook is not None:
            self.paste_hook.stop()
            self.paste_hook = None
        if self.sc2_api is not None:
            self.sc2_api.stop()
            self.sc2_api = None
        if self.tray is not None:
            self.tray.stop()
            self.tray = None
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()
