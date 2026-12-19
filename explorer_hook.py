"""Windows Explorer Copy/Cut + Paste (Ctrl+V) interceptor for FlashCopier 1.1."""

from __future__ import annotations

import ctypes
import os
import struct
import threading
import time
import urllib.parse
from ctypes import wintypes
from pathlib import Path
from typing import Callable

from engine import TaskMode

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LWIN = 0x5B
VK_RWIN = 0x5C
CF_HDROP = 15
DROPEFFECT_MOVE = 2


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


def _hook_log(msg: str) -> None:
    """No-op in production: never log user paths or clipboard file names to disk."""
    _ = msg


def get_process_name_by_hwnd(hwnd: int) -> str:
    """Resolve executable basename (e.g. 'explorer.exe') using QueryFullProcessImageNameW."""
    if os.name != "nt" or not hwnd:
        return ""
    try:
        import win32process

        _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
        if not pid or pid < 0:
            return ""
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        hproc = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not hproc:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(512)
            sz = wintypes.DWORD(512)
            if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(sz)):
                return Path(buf.value).name.lower()
        finally:
            kernel32.CloseHandle(hproc)
    except Exception:
        pass
    return ""


WM_POWERBROADCAST = 0x0218
PBT_APMRESUMEAUTOMATIC = 0x0012
WM_USER_REHOOK = 0x0400 + 77


def _url_to_path(url: str, check_exists: bool = True) -> Path | None:
    if not url:
        return None
    if url.lower().startswith("file:///"):
        raw = urllib.parse.unquote(url[8:]).replace("/", "\\")
        p = Path(raw)
        return p if (not check_exists or p.is_dir()) else None
    if url.lower().startswith("file://"):
        raw = "\\\\" + urllib.parse.unquote(url[7:]).replace("/", "\\")
        p = Path(raw)
        return p if (not check_exists or p.is_dir()) else None
    return None


def _is_focus_text_edit(hwnd: int) -> bool:
    try:
        import win32gui
        import win32process

        tid, _pid = win32process.GetWindowThreadProcessId(hwnd)
        info = win32gui.GetGUIThreadInfo(tid)
        focus_hwnd = info[2]  # hwndFocus
        if focus_hwnd:
            cls = win32gui.GetClassName(focus_hwnd).lower()
            if any(k in cls for k in ("edit", "richedit", "textbox")):
                return True
    except Exception:
        pass
    return False


def read_clipboard_drop(clear_if_move: bool = True) -> tuple[TaskMode, list[Path]] | None:
    """Read CF_HDROP paths and Preferred DropEffect (copy vs move) from Windows clipboard."""
    if os.name != "nt":
        return None
    import win32clipboard
    import win32con

    for attempt in range(20):
        try:
            win32clipboard.OpenClipboard()
            break
        except Exception:
            time.sleep(0.015 if attempt < 8 else 0.035)
    else:
        return None

    try:
        if not win32clipboard.IsClipboardFormatAvailable(win32con.CF_HDROP):
            return None
        raw_files = win32clipboard.GetClipboardData(win32con.CF_HDROP)
        files = [Path(p) for p in raw_files if p]
        if not files:
            return None

        mode: TaskMode = "copy"
        fmt_eff = win32clipboard.RegisterClipboardFormat("Preferred DropEffect")
        if win32clipboard.IsClipboardFormatAvailable(fmt_eff):
            eff_bytes = win32clipboard.GetClipboardData(fmt_eff)
            if isinstance(eff_bytes, (bytes, bytearray)) and len(eff_bytes) >= 4:
                eff = struct.unpack_from("<I", eff_bytes, 0)[0]
                if eff & DROPEFFECT_MOVE:
                    mode = "move"

        if mode == "move" and clear_if_move:
            win32clipboard.EmptyClipboard()
        return (mode, files)
    except Exception:
        return None
    finally:
        try:
            win32clipboard.CloseClipboard()
        except Exception:
            pass


class ExplorerPasteInterceptor:
    """
    Captures Ctrl+V in Windows Explorer (or Desktop) when files are on the clipboard
    and WagMakCopier 22 is Active, routing Copy/Move directly to WagMakCopier 22.
    """

    def __init__(
        self,
        is_active_fn: Callable[[], bool],
        get_handled_processes_fn: Callable[[], list[str]],
        on_paste_intercept: Callable[[TaskMode, list[Path], Path], None],
    ) -> None:
        self.is_active_fn = is_active_fn
        self.get_handled_processes_fn = get_handled_processes_fn
        self.on_paste_intercept = on_paste_intercept

        self._running = False
        # Atomic lock-free snapshot read by WH_KEYBOARD_LL callback: (hwnd, dest_path, is_editing)
        self._cache_snap: tuple[int, Path | None, bool] = (0, None, False)
        self._hook_tid: int = 0
        self._hook_handle: int = 0
        self._hook_proc_ref = None
        self._power_hwnd: int = 0

    def start(self) -> None:
        if os.name != "nt" or self._running:
            return
        self._running = True
        threading.Thread(target=self._watcher_loop, daemon=True, name="FCExplorerWatcher").start()
        threading.Thread(target=self._hook_loop, daemon=True, name="FCKeyboardHook").start()

    def reinstall_hook(self) -> None:
        """Ask the keyboard hook thread to cleanly unhook and reinstall WH_KEYBOARD_LL."""
        if os.name == "nt" and self._running and self._hook_tid:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._hook_tid, WM_USER_REHOOK, 0, 0)
            except Exception:
                pass

    def stop(self) -> None:
        self._running = False
        if os.name == "nt" and self._hook_tid:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._hook_tid, 0x0012, 0, 0)
            except Exception:
                pass

    def _watcher_loop(self) -> None:
        try:
            import pythoncom
            import win32com.client
            import win32gui

            pythoncom.CoInitialize()
        except Exception as exc:
            _hook_log(f"Watcher init failed: {exc}")
            return

        shell = None
        desktop_dir = Path(os.path.expanduser("~")) / "Desktop"
        try:
            shell = win32com.client.Dispatch("Shell.Application")
            _hook_log("Explorer watcher started.")
        except Exception as exc:
            _hook_log(f"Shell.Application dispatch failed: {exc}")

        last_fg_sig: tuple[int, str] = (0, "")
        last_resolved_dest: Path | None = None
        last_com_ts = 0.0

        while self._running:
            try:
                fg = win32gui.GetForegroundWindow()
                dest: Path | None = None
                editing = False
                if fg and self.is_active_fn():
                    proc = get_process_name_by_hwnd(fg)
                    handled = {p.lower() for p in self.get_handled_processes_fn()}
                    if proc in handled:
                        editing = _is_focus_text_edit(fg)
                        cls = win32gui.GetClassName(fg)
                        if cls in ("Progman", "WorkerW"):
                            dest = desktop_dir
                        elif cls in ("CabinetWClass", "ExploreWClass"):
                            fg_title = win32gui.GetWindowText(fg)
                            sig = (int(fg), fg_title)
                            now = time.monotonic()
                            if sig == last_fg_sig and last_resolved_dest is not None and (now - last_com_ts) < 1.0:
                                dest = last_resolved_dest
                            else:
                                if shell is None:
                                    try:
                                        shell = win32com.client.Dispatch("Shell.Application")
                                    except Exception:
                                        shell = None
                                if shell is not None:
                                    candidates: list[tuple[str, Path]] = []
                                    try:
                                        for w in shell.Windows():
                                            try:
                                                if int(w.HWND) == int(fg):
                                                    p_obj: Path | None = None
                                                    try:
                                                        raw_p = str(w.Document.Folder.Self.Path)
                                                        if raw_p and not raw_p.startswith("::{"):
                                                            p_obj = Path(raw_p)
                                                    except Exception:
                                                        pass
                                                    if p_obj is None:
                                                        p_obj = _url_to_path(
                                                            str(getattr(w, "LocationURL", "")),
                                                            check_exists=False,
                                                        )
                                                    if p_obj is not None:
                                                        candidates.append((str(w.LocationName), p_obj))
                                            except Exception:
                                                pass
                                    except Exception:
                                        # COM disconnected (Explorer restart / sleep-wake): force reconnect on next tick
                                        shell = None
                                        last_fg_sig = (0, "")
                                        last_resolved_dest = None
                                    if len(candidates) == 1:
                                        dest = candidates[0][1]
                                    elif len(candidates) > 1:
                                        matched = None
                                        for loc_name, p_obj in candidates:
                                            if loc_name and fg_title.startswith(loc_name):
                                                matched = p_obj
                                                break
                                        dest = matched or candidates[0][1]
                                    last_fg_sig = sig
                                    last_resolved_dest = dest
                                    last_com_ts = now

                # Atomic reference swap — safe for lock-free read inside ll_proc
                self._cache_snap = (int(fg) if fg else 0, dest, editing)
            except Exception as exc:
                shell = None
                _hook_log(f"Watcher error: {exc}")
            time.sleep(0.10)

    def _dispatch_paste(self, dest_dir: Path) -> None:
        try:
            if not dest_dir.is_dir():
                return
        except OSError:
            return
        drop = read_clipboard_drop(clear_if_move=True)
        if not drop:
            _hook_log("Dispatch paste aborted: clipboard had no CF_HDROP")
            return
        mode, files = drop
        _hook_log(f"Intercepted Ctrl+V: mode={mode}, files={len(files)}, dest={dest_dir}")
        self.on_paste_intercept(mode, files, dest_dir)

    def _hook_loop(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        LRESULT = ctypes.c_ssize_t

        HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = LRESULT
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
        user32.UnhookWindowsHookEx.restype = wintypes.BOOL
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = ctypes.c_short
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        user32.IsClipboardFormatAvailable.restype = wintypes.BOOL

        self._hook_tid = kernel32.GetCurrentThreadId()

        def ll_proc(n_code: int, w_param: int, l_param: int) -> int:
            try:
                if n_code >= 0 and w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
                    kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    if kb.vkCode == ord("V") and self.is_active_fn():
                        ctrl_down = bool(user32.GetAsyncKeyState(VK_CONTROL) & 0x8000)
                        alt_down = bool(user32.GetAsyncKeyState(VK_MENU) & 0x8000)
                        win_down = bool(
                            (user32.GetAsyncKeyState(VK_LWIN) & 0x8000)
                            or (user32.GetAsyncKeyState(VK_RWIN) & 0x8000)
                        )
                        if ctrl_down and not alt_down and not win_down:
                            fg = int(user32.GetForegroundWindow() or 0)
                            cached_hwnd, dest, editing = self._cache_snap
                            if fg and fg == cached_hwnd and dest is not None and not editing:
                                if bool(user32.IsClipboardFormatAvailable(CF_HDROP)):
                                    threading.Thread(
                                        target=self._dispatch_paste,
                                        args=(dest,),
                                        daemon=True,
                                    ).start()
                                    return 1
            except Exception as exc:
                _hook_log(f"Hook proc error: {exc}")
            return int(user32.CallNextHookEx(self._hook_handle, n_code, w_param, l_param))

        self._hook_proc_ref = HOOKPROC(ll_proc)
        hmod = kernel32.GetModuleHandleW(None)

        def _install_ll() -> None:
            if self._hook_handle:
                try:
                    user32.UnhookWindowsHookEx(self._hook_handle)
                except Exception:
                    pass
                self._hook_handle = 0
            self._hook_handle = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._hook_proc_ref, hmod, 0)

        _install_ll()
        if not self._hook_handle:
            _hook_log(f"SetWindowsHookExW failed: err={ctypes.GetLastError()}")
            return
        _hook_log("WH_KEYBOARD_LL hook installed.")

        # Hidden window on this message-pump thread to catch WM_POWERBROADCAST (sleep/wake)
        power_hwnd = 0
        try:
            import win32gui

            def _pwr_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
                if msg == WM_POWERBROADCAST and wparam == PBT_APMRESUMEAUTOMATIC:
                    _install_ll()
                    return 1
                return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

            wc = win32gui.WNDCLASS()
            wc.hInstance = hmod
            wc.lpszClassName = f"FlashCopierPower_{self._hook_tid}"
            wc.lpfnWndProc = _pwr_proc
            try:
                atom = win32gui.RegisterClass(wc)
            except Exception:
                atom = wc.lpszClassName
            power_hwnd = win32gui.CreateWindow(atom, "", 0, 0, 0, 0, 0, 0, 0, hmod, None)
            self._power_hwnd = power_hwnd
        except Exception:
            power_hwnd = 0

        msg = wintypes.MSG()
        while self._running and user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
            if msg.message == WM_USER_REHOOK:
                _install_ll()
                continue
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        if power_hwnd:
            try:
                import win32gui

                win32gui.DestroyWindow(power_hwnd)
            except Exception:
                pass
            self._power_hwnd = 0

        if self._hook_handle:
            user32.UnhookWindowsHookEx(self._hook_handle)
            self._hook_handle = 0
