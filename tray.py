"""Win32 system tray icon and clean 6-item popup menu for FlashCopier 1.1."""

from __future__ import annotations

import os
import threading
from typing import Callable

from config import APP_NAME, get_resource_path
from i18n import tr

ID_TOGGLE_ACTIVATE = 1001
ID_NEW_COPY = 1002
ID_NEW_MOVE = 1003
ID_PAUSE_RESUME_ALL = 1004
ID_CONFIG = 1005
ID_ABOUT = 1006
ID_SHOW_HOST = 1007
ID_EXIT = 1008
ID_HELP = 1009
ID_CANCEL_ALL = 1010
ID_TASK_BASE = 2000

WM_TRAYICON = 0x0400 + 20


class Win32TrayIcon:
    """64-bit safe Win32 Shell_NotifyIcon tray controller with Active Transfers sub-menu."""

    def __init__(
        self,
        tooltip: str,
        on_command: Callable[[int], None],
        is_active_fn: Callable[[], bool],
        get_task_count_fn: Callable[[], int] | None = None,
        get_lang_fn: Callable[[], str] | None = None,
        get_tasks_snapshot_fn: Callable[[], list[str]] | None = None,
        on_explorer_restarted: Callable[[], None] | None = None,
    ) -> None:
        self.tooltip = tooltip
        self.on_command = on_command
        self.is_active_fn = is_active_fn
        self.get_task_count_fn = get_task_count_fn or (lambda: 0)
        self.get_lang_fn = get_lang_fn or (lambda: "English")
        self.get_tasks_snapshot_fn = get_tasks_snapshot_fn or (lambda: [])
        self.on_explorer_restarted = on_explorer_restarted
        self._hwnd: int = 0
        self._hicon_active: int = 0
        self._hicon_inactive: int = 0
        self._thread: threading.Thread | None = None
        self._running = False

    def start(self) -> None:
        if os.name != "nt" or self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="FlashCopierTray")
        self._thread.start()

    def stop(self) -> None:
        if os.name != "nt" or not self._running:
            return
        self._running = False
        if self._hwnd:
            try:
                import win32con
                import win32gui

                win32gui.PostMessage(self._hwnd, win32con.WM_CLOSE, 0, 0)
            except Exception:
                pass

    def refresh_icon(self) -> None:
        if os.name != "nt" or not self._hwnd:
            return
        try:
            import win32gui

            active = self.is_active_fn()
            lang = self.get_lang_fn()
            hicon = self._hicon_active if active else (self._hicon_inactive or self._hicon_active)
            state_lbl = tr(lang, "capture_active" if active else "capture_paused")
            tip = f"{self.tooltip} ({state_lbl})"[:127]
            nid = (
                self._hwnd,
                1,
                win32gui.NIF_ICON | win32gui.NIF_TIP,
                WM_TRAYICON,
                hicon,
                tip,
            )
            win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, nid)
        except Exception:
            pass

    def _load_icon(self, rel_path: str, fallback: int) -> int:
        import win32con
        import win32gui

        p = get_resource_path(rel_path)
        if p.exists():
            try:
                return win32gui.LoadImage(
                    0,
                    str(p),
                    win32con.IMAGE_ICON,
                    16,
                    16,
                    win32con.LR_LOADFROMFILE,
                )
            except Exception:
                pass
        return fallback

    def _run_loop(self) -> None:
        import win32api
        import win32con
        import win32gui

        def _show_menu(hwnd: int) -> None:
            hmenu = win32gui.CreatePopupMenu()
            active = self.is_active_fn()
            L = self.get_lang_fn()
            tasks_snap = self.get_tasks_snapshot_fn()

            act_flags = win32con.MF_STRING | (win32con.MF_CHECKED if active else win32con.MF_UNCHECKED)
            win32gui.AppendMenu(hmenu, act_flags, ID_TOGGLE_ACTIVATE, tr(L, "capture_active"))
            win32gui.AppendMenu(hmenu, win32con.MF_SEPARATOR, 0, "")

            if tasks_snap:
                hsub = win32gui.CreatePopupMenu()
                for idx, label in enumerate(tasks_snap[:80]):
                    win32gui.AppendMenu(hsub, win32con.MF_STRING, ID_TASK_BASE + idx, label)
                win32gui.AppendMenu(hsub, win32con.MF_SEPARATOR, 0, "")
                win32gui.AppendMenu(hsub, win32con.MF_STRING, ID_PAUSE_RESUME_ALL, tr(L, "tray_pause_all"))
                win32gui.AppendMenu(hsub, win32con.MF_STRING, ID_CANCEL_ALL, tr(L, "cancel_all"))
                win32gui.AppendMenu(
                    hmenu,
                    win32con.MF_POPUP | win32con.MF_STRING,
                    hsub,
                    tr(L, "tray_active_transfers", n=len(tasks_snap)),
                )
            else:
                win32gui.AppendMenu(
                    hmenu,
                    win32con.MF_STRING | win32con.MF_GRAYED,
                    0,
                    tr(L, "tray_no_transfers"),
                )

            win32gui.AppendMenu(hmenu, win32con.MF_STRING, ID_NEW_COPY, tr(L, "new_copy"))
            win32gui.AppendMenu(hmenu, win32con.MF_STRING, ID_NEW_MOVE, tr(L, "new_move"))
            win32gui.AppendMenu(hmenu, win32con.MF_SEPARATOR, 0, "")
            win32gui.AppendMenu(hmenu, win32con.MF_STRING, ID_CONFIG, f"{tr(L, 'config')}...")
            win32gui.AppendMenu(hmenu, win32con.MF_STRING, ID_HELP, tr(L, "help_privacy"))
            win32gui.AppendMenu(hmenu, win32con.MF_STRING, ID_ABOUT, tr(L, "about"))
            win32gui.AppendMenu(hmenu, win32con.MF_SEPARATOR, 0, "")
            win32gui.AppendMenu(hmenu, win32con.MF_STRING, ID_EXIT, tr(L, "exit"))

            try:
                win32gui.SetMenuDefaultItem(hmenu, ID_CONFIG, False)
            except Exception:
                pass

            pos = win32gui.GetCursorPos()
            try:
                win32gui.SetForegroundWindow(hwnd)
            except Exception:
                pass
            cmd = win32gui.TrackPopupMenu(
                hmenu,
                win32con.TPM_LEFTALIGN | win32con.TPM_RETURNCMD | win32con.TPM_RIGHTBUTTON,
                pos[0],
                pos[1],
                0,
                hwnd,
                None,
            )
            win32gui.PostMessage(hwnd, win32con.WM_NULL, 0, 0)
            win32gui.DestroyMenu(hmenu)
            if cmd:
                self.on_command(int(cmd))

        wm_taskbar_created = win32gui.RegisterWindowMessage("TaskbarCreated")

        def _add_tray_icon(hwnd: int) -> bool:
            active = self.is_active_fn()
            lang = self.get_lang_fn()
            hicon = self._hicon_active if active else (self._hicon_inactive or self._hicon_active)
            state_lbl = tr(lang, "capture_active" if active else "capture_paused")
            tip = f"{self.tooltip} ({state_lbl})"[:127]
            nid = (
                hwnd,
                1,
                win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP,
                WM_TRAYICON,
                hicon,
                tip,
            )
            try:
                win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, nid)
                return True
            except Exception:
                return False

        def wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == wm_taskbar_created and wm_taskbar_created:
                _add_tray_icon(hwnd)
                if self.on_explorer_restarted is not None:
                    try:
                        self.on_explorer_restarted()
                    except Exception:
                        pass
                return 0
            if msg == WM_TRAYICON:
                if lparam in (win32con.WM_RBUTTONUP, win32con.WM_CONTEXTMENU):
                    _show_menu(hwnd)
                    return 0
                if lparam == win32con.WM_LBUTTONDBLCLK:
                    # Double-click toggles Active (colored) <-> Disabled (gray)
                    self.on_command(ID_TOGGLE_ACTIVATE)
                    return 0
            elif msg == win32con.WM_CLOSE:
                win32gui.DestroyWindow(hwnd)
                return 0
            elif msg == win32con.WM_DESTROY:
                win32gui.PostQuitMessage(0)
                return 0
            return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

        hinst = win32api.GetModuleHandle(None)
        wc = win32gui.WNDCLASS()
        wc.hInstance = hinst
        wc.lpszClassName = "FlashCopierTrayClass"
        wc.lpfnWndProc = wndproc
        try:
            class_atom = win32gui.RegisterClass(wc)
        except win32gui.error:
            class_atom = wc.lpszClassName

        self._hwnd = win32gui.CreateWindow(
            class_atom,
            f"{APP_NAME}Tray",
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            hinst,
            None,
        )

        default_icon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
        self._hicon_active = self._load_icon("assets/tray_active.ico", default_icon)
        if self._hicon_active == default_icon:
            self._hicon_active = self._load_icon("assets/flashcopier.ico", default_icon)
        self._hicon_inactive = self._load_icon("assets/tray_inactive.ico", self._hicon_active)

        added = False
        for _attempt in range(10):
            if not self._running:
                break
            if _add_tray_icon(self._hwnd):
                added = True
                break
            import time

            time.sleep(0.5)

        if not added:
            return

        while self._running:
            win32gui.PumpWaitingMessages()
            try:
                import win32event

                win32event.MsgWaitForMultipleObjects([], False, 100, win32event.QS_ALLINPUT)
            except Exception:
                import time

                time.sleep(0.05)

        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (self._hwnd, 1))
        except Exception:
            pass
        for ico in (self._hicon_active, self._hicon_inactive):
            if ico and ico != default_icon:
                try:
                    win32gui.DestroyIcon(ico)
                except Exception:
                    pass
