"""Configuration management and rename-pattern utilities for FlashCopier 1.1."""

from __future__ import annotations

import configparser
import ctypes
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

APP_NAME = "FlashCopier"
APP_VERSION = "1.2"
APP_PUBLISHER = "WagMak"
APP_REPO_URL = "https://github.com/wagdimaktri/FlashCopier"
APP_RELEASES_URL = "https://github.com/wagdimaktri/FlashCopier/releases"
APP_ISSUES_URL = "https://github.com/wagdimaktri/FlashCopier/issues"

CollisionPolicy = Literal[
    "ask",
    "cancel",
    "skip",
    "resume",
    "overwrite",
    "overwrite_if_different",
    "rename_new",
    "rename_old",
]

ErrorPolicy = Literal[
    "ask",
    "cancel",
    "skip",
    "retry",
    "end_of_list",
]

CopyEndAction = Literal[
    "close",
    "keep_open",
    "keep_open_on_error",
    "start_paused",
    "close_app",
    "sleep",
    "shutdown_log",
    "run_cmd",
    "run_app",
]

ThemeStyle = Literal["system_win", "win_copy", "win11", "macos26", "classic"]
ThemeMode = Literal["light", "dark", "system"]
MoveConfirmMode = Literal["never", "cross_drive", "always"]
BadDiskAction = Literal["zero_fill", "skip"]

SizeUnitMode = Literal["auto", "bytes", "kb", "mb", "gb"]

CLHandlingMode = Literal[
    "never",
    "always",
    "same_src",
    "same_dest",
    "same_both",
    "same_either",
]

PriorityMode = Literal["idle", "normal", "high"]


def get_resource_path(rel_path: str) -> Path:
    import sys

    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / rel_path


def is_compiled_app() -> bool:
    import sys

    return bool(
        getattr(sys, "frozen", False)
        or "__compiled__" in globals()
        or not Path(sys.executable).stem.lower().startswith("python")
    )


def get_default_config_path() -> Path:
    import sys

    if is_compiled_app():
        exe_ini = Path(sys.executable).resolve().parent / "flashcopier.ini"
        if exe_ini.exists():
            return exe_ini
    local_ini = Path(__file__).resolve().parent / "flashcopier.ini"
    if local_ini.exists():
        return local_ini
    appdata = os.environ.get("APPDATA")
    if appdata:
        cfg_dir = Path(appdata) / "FlashCopier"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        return cfg_dir / "flashcopier.ini"
    return local_ini


SPEED_LIMIT_STEPS: list[int] = [
    8, 16, 24, 32, 48, 64, 96, 128, 160, 192,
    256, 320, 384, 512, 640, 768, 1024, 1280, 1536, 2048,
    2560, 3072, 4096, 5120, 6144, 8192, 10240, 12288, 15360, 16384,
    20480, 24576, 30720, 32768, 40960, 49152, 51200, 61440, 65536, 76800,
    81920, 92160, 102400, 122880, 153600, 204800, 262144, 327680, 409600, 524288,
    786432, 1048576, 2097152,
]


def speed_step_to_kbps(step: int) -> int:
    idx = max(0, min(len(SPEED_LIMIT_STEPS) - 1, int(step)))
    return SPEED_LIMIT_STEPS[idx]


def kbps_to_speed_step(kbps: int) -> int:
    best_i = 0
    best_diff = abs(SPEED_LIMIT_STEPS[0] - kbps)
    for i, val in enumerate(SPEED_LIMIT_STEPS):
        d = abs(val - kbps)
        if d < best_diff:
            best_diff = d
            best_i = i
    return best_i


def apply_process_priority(priority: PriorityMode) -> None:
    if os.name != "nt":
        return
    classes = {
        "idle": 0x00000040,
        "normal": 0x00000020,
        "high": 0x00000080,
    }
    cls_val = classes.get(priority, 0x00000020)
    try:
        handle = ctypes.windll.kernel32.GetCurrentProcess()
        ctypes.windll.kernel32.SetPriorityClass(handle, cls_val)
    except Exception:
        pass


def set_start_with_windows(enabled: bool) -> None:
    if os.name != "nt":
        return
    try:
        import sys
        import winreg

        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                if is_compiled_app():
                    cmd = f'"{sys.executable}" --tray'
                else:
                    cmd = f'"{sys.executable}" "{Path(__file__).resolve().parent / "main.py"}" --tray'
                winreg.SetValueEx(key, "FlashCopier", 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, "FlashCopier")
                except FileNotFoundError:
                    pass
    except Exception:
        pass


@dataclass
class AppConfig:
    """Persistent SuperCopier2-compatible application and copy settings."""

    language: str = "English"

    start_with_windows: bool = True
    activate_on_start: bool = True
    auto_check_updates: bool = True
    last_update_check_ts: float = 0.0

    show_tray_icon: bool = True
    minimize_to_tray: bool = True
    minimized_event_handling: int = 2
    start_minimized: bool = False
    save_position: bool = True
    window_left: int = -1
    window_top: int = -1
    save_size: bool = True
    window_width: int = 408
    window_height: int = 435
    size_unit: SizeUnitMode = "auto"
    theme_style: ThemeStyle = "system_win"
    theme_mode: ThemeMode = "system"
    visual_verification_badges: bool = True
    always_on_top: bool = False
    play_finish_sound: bool = False
    start_compact: bool = True
    show_finish_toast: bool = True
    tabbed_multi_copy: bool = True

    progress_border_color: str = "#000000"
    progress_fg_color1: str = "#FF0000"
    progress_fg_color2: str = "#0000FF"
    progress_bg_color1: str = "#808080"
    progress_bg_color2: str = "#FFFFFF"
    progress_text_color: str = "#FFFFFF"
    progress_outline_color: str = "#000000"
    custom_accent_color: str = ""

    default_copy_end: CopyEndAction = "keep_open_on_error"
    finish_command: str = ""
    finish_app_path: str = ""
    speed_limit_enabled: bool = False
    speed_limit_kbps: int = 5120
    default_collision_policy: CollisionPolicy = "ask"
    default_error_policy: ErrorPolicy = "ask"
    copy_error_retry_interval_ms: int = 2000
    max_error_retries: int = 2

    cl_handling_mode: CLHandlingMode = "never"
    cl_handling_confirm: bool = False
    move_confirm_mode: MoveConfirmMode = "cross_drive"
    bad_disk_recovery: bool = False
    bad_disk_retries: int = 2
    bad_disk_action: BadDiskAction = "zero_fill"
    ignore_fat_dst_shift: bool = True
    preserve_attributes_on_copy: bool = True
    preserve_attributes_on_move: bool = True
    preserve_security_on_copy: bool = False
    preserve_security_on_move: bool = False
    preserve_timestamps: bool = True
    delete_unfinished_copies: bool = True
    dont_delete_on_copy_error: bool = True
    rename_old_pattern: str = "<name>_old_<#>.<ext>"
    rename_new_pattern: str = "<name> (<#>).<ext>"

    error_log_auto_save: bool = False
    error_log_auto_save_mode: str = "dest"
    error_log_file_name: str = "errorlog.txt"

    handled_processes: list[str] = field(default_factory=lambda: ["explorer.exe"])

    process_priority: PriorityMode = "normal"
    config_location: str = "ini"
    copy_buffer_size: int = 4194304
    ui_update_interval_ms: int = 100
    speed_averaging_interval_ms: int = 1500
    throttle_interval_ms: int = 50
    fast_free_space_check: bool = True
    failsafe_copier: bool = False
    resume_no_age_verification: bool = False

    def save(self, path: Path | None = None) -> Path:
        target = path or get_default_config_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        cp = configparser.ConfigParser()
        cp["Language"] = {"language": self.language}
        cp["Startup"] = {
            "start_with_windows": str(self.start_with_windows),
            "activate_on_start": str(self.activate_on_start),
        }
        cp["Updates"] = {
            "auto_check_updates": str(self.auto_check_updates),
            "last_update_check_ts": str(self.last_update_check_ts),
        }
        cp["UI"] = {
            "show_tray_icon": str(self.show_tray_icon),
            "minimize_to_tray": str(self.minimize_to_tray),
            "minimized_event_handling": str(self.minimized_event_handling),
            "start_minimized": str(self.start_minimized),
            "save_position": str(self.save_position),
            "window_left": str(self.window_left),
            "window_top": str(self.window_top),
            "save_size": str(self.save_size),
            "window_width": str(self.window_width),
            "window_height": str(self.window_height),
            "size_unit": self.size_unit,
            "theme_style": self.theme_style,
            "theme_mode": self.theme_mode,
            "visual_verification_badges": str(self.visual_verification_badges),
            "always_on_top": str(self.always_on_top),
            "play_finish_sound": str(self.play_finish_sound),
            "start_compact": str(self.start_compact),
            "show_finish_toast": str(self.show_finish_toast),
            "tabbed_multi_copy": str(self.tabbed_multi_copy),
            "progress_border_color": self.progress_border_color,
            "progress_fg_color1": self.progress_fg_color1,
            "progress_fg_color2": self.progress_fg_color2,
            "progress_bg_color1": self.progress_bg_color1,
            "progress_bg_color2": self.progress_bg_color2,
            "progress_text_color": self.progress_text_color,
            "progress_outline_color": self.progress_outline_color,
            "custom_accent_color": self.custom_accent_color,
        }
        cp["DefaultCopyOptions"] = {
            "default_copy_end": self.default_copy_end,
            "finish_command": self.finish_command,
            "finish_app_path": self.finish_app_path,
            "speed_limit_enabled": str(self.speed_limit_enabled),
            "speed_limit_kbps": str(self.speed_limit_kbps),
            "default_collision_policy": self.default_collision_policy,
            "default_error_policy": self.default_error_policy,
            "copy_error_retry_interval_ms": str(self.copy_error_retry_interval_ms),
            "max_error_retries": str(self.max_error_retries),
        }
        cp["CopyBehavior"] = {
            "cl_handling_mode": self.cl_handling_mode,
            "cl_handling_confirm": str(self.cl_handling_confirm),
            "move_confirm_mode": self.move_confirm_mode,
            "bad_disk_recovery": str(self.bad_disk_recovery),
            "bad_disk_retries": str(self.bad_disk_retries),
            "bad_disk_action": self.bad_disk_action,
            "ignore_fat_dst_shift": str(self.ignore_fat_dst_shift),
            "preserve_attributes_on_copy": str(self.preserve_attributes_on_copy),
            "preserve_attributes_on_move": str(self.preserve_attributes_on_move),
            "preserve_security_on_copy": str(self.preserve_security_on_copy),
            "preserve_security_on_move": str(self.preserve_security_on_move),
            "preserve_timestamps": str(self.preserve_timestamps),
            "delete_unfinished_copies": str(self.delete_unfinished_copies),
            "dont_delete_on_copy_error": str(self.dont_delete_on_copy_error),
            "rename_old_pattern": self.rename_old_pattern,
            "rename_new_pattern": self.rename_new_pattern,
        }
        cp["ErrorLog"] = {
            "error_log_auto_save": str(self.error_log_auto_save),
            "error_log_auto_save_mode": self.error_log_auto_save_mode,
            "error_log_file_name": self.error_log_file_name,
        }
        cp["HandledProcesses"] = {"processes": "|".join(self.handled_processes)}
        cp["Advanced"] = {
            "process_priority": self.process_priority,
            "config_location": self.config_location,
            "copy_buffer_size": str(self.copy_buffer_size),
            "ui_update_interval_ms": str(self.ui_update_interval_ms),
            "speed_averaging_interval_ms": str(self.speed_averaging_interval_ms),
            "throttle_interval_ms": str(self.throttle_interval_ms),
            "fast_free_space_check": str(self.fast_free_space_check),
            "failsafe_copier": str(self.failsafe_copier),
            "resume_no_age_verification": str(self.resume_no_age_verification),
        }
        with open(target, "w", encoding="utf-8") as f:
            cp.write(f)
        return target

    @classmethod
    def load(cls, path: Path | None = None) -> "AppConfig":
        target = path or get_default_config_path()
        cfg = cls()
        if not target.exists():
            return cfg
        cp = configparser.ConfigParser()
        cp.read(target, encoding="utf-8")

        if cp.has_section("Language"):
            cfg.language = cp["Language"].get("language", cfg.language)
        if cp.has_section("Startup"):
            s = cp["Startup"]
            cfg.start_with_windows = s.getboolean("start_with_windows", cfg.start_with_windows)
            cfg.activate_on_start = s.getboolean("activate_on_start", cfg.activate_on_start)
        if cp.has_section("Updates"):
            upd = cp["Updates"]
            cfg.auto_check_updates = upd.getboolean("auto_check_updates", cfg.auto_check_updates)
            try:
                cfg.last_update_check_ts = float(upd.get("last_update_check_ts", str(cfg.last_update_check_ts)))
            except ValueError:
                pass
        if cp.has_section("UI"):
            u = cp["UI"]
            cfg.show_tray_icon = u.getboolean("show_tray_icon", cfg.show_tray_icon)
            cfg.minimize_to_tray = u.getboolean("minimize_to_tray", cfg.minimize_to_tray)
            cfg.minimized_event_handling = u.getint("minimized_event_handling", cfg.minimized_event_handling)
            cfg.start_minimized = u.getboolean("start_minimized", cfg.start_minimized)
            cfg.save_position = u.getboolean("save_position", cfg.save_position)
            cfg.window_left = u.getint("window_left", cfg.window_left)
            cfg.window_top = u.getint("window_top", cfg.window_top)
            cfg.save_size = u.getboolean("save_size", cfg.save_size)
            cfg.window_width = max(408, u.getint("window_width", cfg.window_width))
            cfg.window_height = max(169, u.getint("window_height", cfg.window_height))
            cfg.size_unit = u.get("size_unit", cfg.size_unit)  # type: ignore[assignment]
            ts = u.get("theme_style", cfg.theme_style)
            if ts in ("system_win", "win_copy", "classic", "win11", "macos26"):
                cfg.theme_style = ts  # type: ignore[assignment]
            tm = u.get("theme_mode", cfg.theme_mode)
            if tm in ("light", "dark", "system"):
                cfg.theme_mode = tm  # type: ignore[assignment]
            cfg.visual_verification_badges = u.getboolean("visual_verification_badges", cfg.visual_verification_badges)
            cfg.always_on_top = u.getboolean("always_on_top", cfg.always_on_top)
            cfg.play_finish_sound = u.getboolean("play_finish_sound", cfg.play_finish_sound)
            cfg.start_compact = u.getboolean("start_compact", cfg.start_compact)
            cfg.show_finish_toast = u.getboolean("show_finish_toast", cfg.show_finish_toast)
            cfg.tabbed_multi_copy = u.getboolean("tabbed_multi_copy", cfg.tabbed_multi_copy)
            cfg.progress_border_color = u.get("progress_border_color", cfg.progress_border_color)
            cfg.progress_fg_color1 = u.get("progress_fg_color1", cfg.progress_fg_color1)
            cfg.progress_fg_color2 = u.get("progress_fg_color2", cfg.progress_fg_color2)
            cfg.progress_bg_color1 = u.get("progress_bg_color1", cfg.progress_bg_color1)
            cfg.progress_bg_color2 = u.get("progress_bg_color2", cfg.progress_bg_color2)
            cfg.progress_text_color = u.get("progress_text_color", cfg.progress_text_color)
            cfg.progress_outline_color = u.get("progress_outline_color", cfg.progress_outline_color)
            cfg.custom_accent_color = normalize_hex_color(u.get("custom_accent_color", cfg.custom_accent_color))
        if cp.has_section("DefaultCopyOptions"):
            d = cp["DefaultCopyOptions"]
            cfg.default_copy_end = d.get("default_copy_end", cfg.default_copy_end)  # type: ignore[assignment]
            cfg.finish_command = d.get("finish_command", cfg.finish_command)
            cfg.finish_app_path = d.get("finish_app_path", cfg.finish_app_path)
            cfg.speed_limit_enabled = d.getboolean("speed_limit_enabled", cfg.speed_limit_enabled)
            cfg.speed_limit_kbps = max(1, d.getint("speed_limit_kbps", cfg.speed_limit_kbps))
            cfg.default_collision_policy = d.get("default_collision_policy", cfg.default_collision_policy)  # type: ignore[assignment]
            cfg.default_error_policy = d.get("default_error_policy", cfg.default_error_policy)  # type: ignore[assignment]
            cfg.copy_error_retry_interval_ms = max(0, d.getint("copy_error_retry_interval_ms", cfg.copy_error_retry_interval_ms))
            cfg.max_error_retries = max(1, min(10, d.getint("max_error_retries", cfg.max_error_retries)))
        if cp.has_section("CopyBehavior"):
            b = cp["CopyBehavior"]
            cfg.cl_handling_mode = b.get("cl_handling_mode", cfg.cl_handling_mode)  # type: ignore[assignment]
            cfg.cl_handling_confirm = b.getboolean("cl_handling_confirm", cfg.cl_handling_confirm)
            mc = b.get("move_confirm_mode", cfg.move_confirm_mode)
            if mc in ("never", "cross_drive", "always"):
                cfg.move_confirm_mode = mc  # type: ignore[assignment]
            cfg.bad_disk_recovery = b.getboolean("bad_disk_recovery", cfg.bad_disk_recovery)
            cfg.bad_disk_retries = max(1, min(10, b.getint("bad_disk_retries", cfg.bad_disk_retries)))
            bda = b.get("bad_disk_action", cfg.bad_disk_action)
            if bda in ("zero_fill", "skip"):
                cfg.bad_disk_action = bda  # type: ignore[assignment]
            cfg.ignore_fat_dst_shift = b.getboolean("ignore_fat_dst_shift", cfg.ignore_fat_dst_shift)
            cfg.preserve_attributes_on_copy = b.getboolean("preserve_attributes_on_copy", cfg.preserve_attributes_on_copy)
            cfg.preserve_attributes_on_move = b.getboolean("preserve_attributes_on_move", cfg.preserve_attributes_on_move)
            cfg.preserve_security_on_copy = b.getboolean("preserve_security_on_copy", cfg.preserve_security_on_copy)
            cfg.preserve_security_on_move = b.getboolean("preserve_security_on_move", cfg.preserve_security_on_move)
            cfg.preserve_timestamps = b.getboolean("preserve_timestamps", cfg.preserve_timestamps)
            cfg.delete_unfinished_copies = b.getboolean("delete_unfinished_copies", cfg.delete_unfinished_copies)
            cfg.dont_delete_on_copy_error = b.getboolean("dont_delete_on_copy_error", cfg.dont_delete_on_copy_error)
            cfg.rename_old_pattern = b.get("rename_old_pattern", cfg.rename_old_pattern)
            cfg.rename_new_pattern = b.get("rename_new_pattern", cfg.rename_new_pattern)
        if cp.has_section("ErrorLog"):
            e = cp["ErrorLog"]
            cfg.error_log_auto_save = e.getboolean("error_log_auto_save", cfg.error_log_auto_save)
            cfg.error_log_auto_save_mode = e.get("error_log_auto_save_mode", cfg.error_log_auto_save_mode)
            cfg.error_log_file_name = e.get("error_log_file_name", cfg.error_log_file_name)
        if cp.has_section("HandledProcesses"):
            raw = cp["HandledProcesses"].get("processes", "explorer.exe")
            cfg.handled_processes = [p for p in raw.split("|") if p.strip()]
        if cp.has_section("Advanced"):
            a = cp["Advanced"]
            cfg.process_priority = a.get("process_priority", cfg.process_priority)  # type: ignore[assignment]
            cfg.config_location = a.get("config_location", cfg.config_location)
            cfg.copy_buffer_size = max(4096, a.getint("copy_buffer_size", cfg.copy_buffer_size))
            cfg.ui_update_interval_ms = max(25, a.getint("ui_update_interval_ms", cfg.ui_update_interval_ms))
            cfg.speed_averaging_interval_ms = max(200, a.getint("speed_averaging_interval_ms", cfg.speed_averaging_interval_ms))
            cfg.throttle_interval_ms = max(10, a.getint("throttle_interval_ms", cfg.throttle_interval_ms))
            cfg.fast_free_space_check = a.getboolean("fast_free_space_check", cfg.fast_free_space_check)
            cfg.failsafe_copier = a.getboolean("failsafe_copier", cfg.failsafe_copier)
            cfg.resume_no_age_verification = a.getboolean("resume_no_age_verification", cfg.resume_no_age_verification)
        return cfg


def format_rename_pattern(pattern: str, original_filename: str, index: int) -> str:
    p = Path(original_filename)
    stem = p.stem
    ext = p.suffix.lstrip(".")
    result = pattern.replace("<full>", original_filename)
    result = result.replace("<name>", stem)
    result = result.replace("<ext>", ext)

    def _replace_hash(match: re.Match[str]) -> str:
        width = len(match.group(1))
        return str(index).zfill(width)

    result = re.sub(r"<(#+)>", _replace_hash, result)
    if not ext and result.endswith("."):
        result = result[:-1]
    return result


def resolve_unique_rename(dest_dir: Path, original_filename: str, pattern: str) -> Path:
    idx = 1
    while True:
        candidate_name = format_rename_pattern(pattern, original_filename, idx)
        candidate = dest_dir / candidate_name
        if not candidate.exists():
            return candidate
        idx += 1
        if idx > 10000:
            raise RuntimeError(f"Could not find unique filename for {original_filename}")


def resolve_theme_mode(mode: ThemeMode) -> Literal["light", "dark"]:
    """Resolve 'system' theme mode from Windows AppsUseLightTheme, else return 'light'/'dark'."""
    if mode in ("light", "dark"):
        return mode
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            ) as k:
                val, _ = winreg.QueryValueEx(k, "AppsUseLightTheme")
                return "light" if int(val) != 0 else "dark"
        except OSError:
            pass
    return "light"


def get_windows_accent_hex(default: str = "#0067B8") -> str:
    """Read current Windows DWM AccentColor (ABGR DWORD) as #RRGGBB."""
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\DWM") as k:
                val, _ = winreg.QueryValueEx(k, "AccentColor")
                v = int(val) & 0xFFFFFFFF
                r = v & 0xFF
                g = (v >> 8) & 0xFF
                b = (v >> 16) & 0xFF
                return f"#{r:02X}{g:02X}{b:02X}"
        except OSError:
            pass
    return default


def normalize_hex_color(val: str) -> str:
    s = (val or "").strip()
    if len(s) == 7 and s.startswith("#"):
        try:
            int(s[1:], 16)
            return s.upper()
        except ValueError:
            pass
    return ""


def accent_fg_for_hex(hex_col: str) -> str:
    c = normalize_hex_color(hex_col) or "#0067B8"
    ar, ag, ab = int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)
    lum = 0.299 * ar + 0.587 * ag + 0.114 * ab
    return "#0B1219" if lum > 155 else "#FFFFFF"


def shade_hex_color(hex_col: str, factor: float) -> str:
    """Factor < 1.0 darkens toward black; factor > 1.0 tints toward white ( factor=1.15 -> 15% lighter )."""
    c = normalize_hex_color(hex_col) or "#0067B8"
    r, g, b = int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)
    if factor < 1.0:
        r = max(0, min(255, int(round(r * factor))))
        g = max(0, min(255, int(round(g * factor))))
        b = max(0, min(255, int(round(b * factor))))
    else:
        t = min(1.0, factor - 1.0)
        r = max(0, min(255, int(round(r + (255 - r) * t))))
        g = max(0, min(255, int(round(g + (255 - g) * t))))
        b = max(0, min(255, int(round(b + (255 - b) * t))))
    return f"#{r:02X}{g:02X}{b:02X}"


def _default_theme_palette(style: ThemeStyle, mode: ThemeMode) -> dict[str, str]:
    mode = resolve_theme_mode(mode)
    if style == "win_copy":
        # Windows Explorer Copy Mimic — authentic #06B025 green & clean native surfaces
        if mode == "light":
            return {
                "bg": "#FFFFFF",
                "panel": "#F3F3F3",
                "card": "#F7F7F7",
                "inset": "#FFFFFF",
                "fg": "#1A1A1A",
                "fg_muted": "#5F5F5F",
                "btn_bg": "#FDFDFD",
                "btn_fg": "#1A1A1A",
                "btn_active": "#E5F1FB",
                "border": "#DCDCDC",
                "accent": "#06B025",
                "accent_fg": "#FFFFFF",
                "green": "#06B025",
                "green_fg": "#FFFFFF",
                "warn": "#D99B00",
                "warn_fg": "#111111",
                "danger": "#C42B1C",
                "danger_fg": "#FFFFFF",
                "select_bg": "#0067B8",
                "select_fg": "#FFFFFF",
                "ttk_theme": "clam",
                "font_family": "Segoe UI",
            }
        return {
            "bg": "#202020",
            "panel": "#191919",
            "card": "#272727",
            "inset": "#181818",
            "fg": "#F3F3F3",
            "fg_muted": "#B0B0B0",
            "btn_bg": "#2D2D2D",
            "btn_fg": "#F3F3F3",
            "btn_active": "#3A3A3A",
            "border": "#383838",
            "accent": "#06B025",
            "accent_fg": "#FFFFFF",
            "green": "#06B025",
            "green_fg": "#FFFFFF",
            "warn": "#E0A82E",
            "warn_fg": "#111111",
            "danger": "#F1707A",
            "danger_fg": "#111111",
            "select_bg": "#0067B8",
            "select_fg": "#FFFFFF",
            "ttk_theme": "clam",
            "font_family": "Segoe UI",
        }
    if style == "system_win":
        raw_accent = get_windows_accent_hex("#0067B8")
        if mode == "dark" and raw_accent.upper() in ("#0067B8", "#0078D4", "#0078D7"):
            win_accent = "#4CC2FF"
        else:
            win_accent = raw_accent
        acc_fg = accent_fg_for_hex(win_accent)
        if mode == "light":
            return {
                "bg": "#F3F3F3",
                "panel": "#EAEAEA",
                "card": "#FFFFFF",
                "inset": "#FFFFFF",
                "fg": "#1B1B1B",
                "fg_muted": "#5C5C5C",
                "btn_bg": "#FBFBFB",
                "btn_fg": "#1B1B1B",
                "btn_active": "#F5F5F5",
                "border": "#E5E5E5",
                "accent": win_accent,
                "accent_fg": acc_fg,
                "green": "#107C10",
                "green_fg": "#FFFFFF",
                "warn": "#9A5B00",
                "warn_fg": "#FFFFFF",
                "danger": "#B42318",
                "danger_fg": "#FFFFFF",
                "select_bg": win_accent,
                "select_fg": acc_fg,
                "ttk_theme": "clam",
                "font_family": "Segoe UI",
            }
        return {
            "bg": "#202020",
            "panel": "#191919",
            "card": "#2B2B2B",
            "inset": "#1C1C1C",
            "fg": "#F5F5F5",
            "fg_muted": "#B0B0B0",
            "btn_bg": "#333333",
            "btn_fg": "#F5F5F5",
            "btn_active": "#3C3C3C",
            "border": "#3A3A3A",
            "accent": win_accent,
            "accent_fg": acc_fg,
            "green": "#54D669",
            "green_fg": "#0B1219",
            "warn": "#F2B84B",
            "warn_fg": "#111111",
            "danger": "#FF8A8A",
            "danger_fg": "#FFD0D0",
            "select_bg": win_accent,
            "select_fg": acc_fg,
            "ttk_theme": "clam",
            "font_family": "Segoe UI",
        }
    if style == "classic" and mode == "light":
        return {
            "bg": "#D4D0C8",
            "panel": "#C8C4BC",
            "card": "#D4D0C8",
            "inset": "#FFFFFF",
            "fg": "#000000",
            "fg_muted": "#404040",
            "btn_bg": "#D4D0C8",
            "btn_fg": "#000000",
            "btn_active": "#DDDAD2",
            "border": "#808080",
            "accent": "#0A246A",
            "accent_fg": "#FFFFFF",
            "green": "#147A2E",
            "green_fg": "#FFFFFF",
            "warn": "#7A4B00",
            "warn_fg": "#FFFFFF",
            "danger": "#7A1212",
            "danger_fg": "#FFFFFF",
            "select_bg": "#0A246A",
            "select_fg": "#FFFFFF",
            "ttk_theme": "clam",
            "font_family": "Tahoma",
        }
    if style == "classic" and mode == "dark":
        return {
            "bg": "#2B2E35",
            "panel": "#23262C",
            "card": "#2B2E35",
            "inset": "#1B1D22",
            "fg": "#E8ECF2",
            "fg_muted": "#A9B0BE",
            "btn_bg": "#353942",
            "btn_fg": "#E8ECF2",
            "btn_active": "#3E434E",
            "border": "#494F5C",
            "accent": "#3A5F96",
            "accent_fg": "#FFFFFF",
            "green": "#4CC36B",
            "green_fg": "#0B1219",
            "warn": "#F0B85A",
            "warn_fg": "#111111",
            "danger": "#F09898",
            "danger_fg": "#FFFFFF",
            "select_bg": "#3A5F96",
            "select_fg": "#FFFFFF",
            "ttk_theme": "clam",
            "font_family": "Tahoma",
        }
    if style == "win11" and mode == "light":
        return {
            "bg": "#EFF4FA",
            "panel": "#E6EEF7",
            "card": "#FFFFFF",
            "inset": "#FFFFFF",
            "fg": "#141E28",
            "fg_muted": "#4B5E72",
            "btn_bg": "#FFFFFF",
            "btn_fg": "#141E28",
            "btn_active": "#E4F1FC",
            "border": "#CBD6E2",
            "accent": "#0067B8",
            "accent_fg": "#FFFFFF",
            "green": "#227939",
            "green_fg": "#FFFFFF",
            "warn": "#E09A24",
            "warn_fg": "#111111",
            "danger": "#D34343",
            "danger_fg": "#FFFFFF",
            "select_bg": "#0067B8",
            "select_fg": "#FFFFFF",
            "ttk_theme": "clam",
            "font_family": "Segoe UI",
        }
    if style == "win11" and mode == "dark":
        return {
            "bg": "#1B2028",
            "panel": "#14181E",
            "card": "#242A34",
            "inset": "#13171D",
            "fg": "#F2F6FA",
            "fg_muted": "#A8B6C6",
            "btn_bg": "#2B323E",
            "btn_fg": "#F2F6FA",
            "btn_active": "#363F4E",
            "border": "#3A4454",
            "accent": "#4CC2FF",
            "accent_fg": "#08131E",
            "green": "#227939",
            "green_fg": "#FFFFFF",
            "warn": "#E5A032",
            "warn_fg": "#111111",
            "danger": "#C93B3B",
            "danger_fg": "#FFFFFF",
            "select_bg": "#0B6CB0",
            "select_fg": "#FFFFFF",
            "ttk_theme": "clam",
            "font_family": "Segoe UI",
        }
    if style == "macos26" and mode == "light":
        return {
            "bg": "#F4F5F7",
            "panel": "#EBECEF",
            "card": "#FFFFFF",
            "inset": "#FFFFFF",
            "fg": "#1D1D1F",
            "fg_muted": "#6E6E73",
            "btn_bg": "#FFFFFF",
            "btn_fg": "#1D1D1F",
            "btn_active": "#F5F5F7",
            "border": "#D8DADC",
            "accent": "#007AFF",
            "accent_fg": "#FFFFFF",
            "green": "#28CD41",
            "green_fg": "#FFFFFF",
            "warn": "#B25E00",
            "warn_fg": "#FFFFFF",
            "danger": "#D70015",
            "danger_fg": "#FFFFFF",
            "select_bg": "#007AFF",
            "select_fg": "#FFFFFF",
            "ttk_theme": "clam",
            "font_family": "Segoe UI",
        }
    # macos26 dark
    return {
        "bg": "#1E1F22",
        "panel": "#282A2E",
        "card": "#26282C",
        "inset": "#191A1D",
        "fg": "#F5F5F7",
        "fg_muted": "#98989D",
        "btn_bg": "#32343A",
        "btn_fg": "#F5F5F7",
        "btn_active": "#3D4047",
        "border": "#3C3F46",
        "accent": "#0A84FF",
        "accent_fg": "#FFFFFF",
        "green": "#30D158",
        "green_fg": "#0B1219",
        "warn": "#FFB340",
        "warn_fg": "#111111",
        "danger": "#FF6961",
        "danger_fg": "#FFFFFF",
        "select_bg": "#0A84FF",
        "select_fg": "#FFFFFF",
        "ttk_theme": "clam",
        "font_family": "Segoe UI",
    }


def get_theme_palette(style: ThemeStyle, mode: ThemeMode, custom_accent: str = "") -> dict[str, str]:
    """Contrast-verified foreground/background pairs for all 4 themes x Light/Dark modes (with optional custom accent)."""
    pal = dict(_default_theme_palette(style, mode))
    norm = normalize_hex_color(custom_accent)
    if norm:
        afg = accent_fg_for_hex(norm)
        pal["accent"] = norm
        pal["accent_fg"] = afg
        pal["select_bg"] = norm
        pal["select_fg"] = afg
    return pal
