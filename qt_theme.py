"""PySide6 Multi-Soul Theme Engine & Adaptive Native/Frameless Shell for FlashCopier 1.1."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QCursor, QIcon, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QProxyStyle,
    QPushButton,
    QSizeGrip,
    QStyle,
    QStyleOption,
    QVBoxLayout,
    QWidget,
)

from config import (
    AppConfig,
    ThemeMode,
    ThemeStyle,
    accent_fg_for_hex,
    get_resource_path,
    get_theme_palette,
    normalize_hex_color,
    resolve_theme_mode,
    shade_hex_color,
)

WM_NCHITTEST = 0x0084
HTCLIENT = 1
HTCAPTION = 2
HTLEFT = 10
HTRIGHT = 11
HTTOP = 12
HTTOPLEFT = 13
HTTOPRIGHT = 14
HTBOTTOM = 15
HTBOTTOMLEFT = 16
HTBOTTOMRIGHT = 17


def get_app_icon() -> QIcon:
    for rel in ("assets/flashcopier.ico", "assets/flashcopier_emblem.png"):
        p = get_resource_path(rel)
        if not p.exists():
            p = Path(__file__).resolve().parent / rel
        if p.exists():
            return QIcon(str(p))
    return QIcon()


def _is_win_titlebar_accent_enabled() -> bool:
    """Return True if Windows 'Show accent color on title bars and window borders' is ON."""
    if os.name != "nt":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\DWM") as key:
            val, _ = winreg.QueryValueEx(key, "ColorPrevalence")
            return bool(int(val))
    except Exception:
        return False


def apply_win32_dwm_dark_mode(hwnd: int, dark: bool) -> None:
    """Apply native Windows 10/11 dark titlebar via DwmSetWindowAttribute (preserving ColorPrevalence accent)."""
    if os.name != "nt" or not hwnd:
        return
    try:
        dwmapi = ctypes.windll.dwmapi
        val = ctypes.c_int(1 if dark else 0)
        res = dwmapi.DwmSetWindowAttribute(wt.HWND(hwnd), ctypes.c_uint(20), ctypes.byref(val), ctypes.sizeof(val))
        if res != 0:
            dwmapi.DwmSetWindowAttribute(wt.HWND(hwnd), ctypes.c_uint(19), ctypes.byref(val), ctypes.sizeof(val))
    except Exception:
        pass


class FlashCopierProxyStyle(QProxyStyle):
    """Paints theme-accurate QCheckBox indicators across every window & dialog:
    - macos26: Apple iOS/macOS green/gray capsule toggle with large crisp white thumb
    - system_win / win_copy / win11: Windows 11 Fluent capsule toggle (hollow outlined OFF, solid accent ON)
    - classic: Classic 3D sunken square box with crisp checkmark
    """

    def __init__(self, base_style: QStyle | None = None) -> None:
        super().__init__(base_style)
        self._theme_style: ThemeStyle = "win11"
        self._theme_mode: ThemeMode = "system"
        self._custom_accent: str = ""

    def set_theme(self, style: ThemeStyle, mode: ThemeMode, custom_accent: str = "") -> None:
        self._theme_style = style
        self._theme_mode = mode
        self._custom_accent = normalize_hex_color(custom_accent)

    def pixelMetric(self, metric: QStyle.PixelMetric, option=None, widget=None) -> int:  # type: ignore[override]
        if metric == QStyle.PixelMetric.PM_IndicatorWidth:
            if self._theme_style == "classic":
                return 16
            if self._theme_style == "macos26":
                return 34
            return 36
        if metric == QStyle.PixelMetric.PM_IndicatorHeight:
            if self._theme_style == "classic":
                return 16
            if self._theme_style == "macos26":
                return 20
            return 18
        return super().pixelMetric(metric, option, widget)

    def drawPrimitive(  # type: ignore[override]
        self,
        element: QStyle.PrimitiveElement,
        option: QStyleOption,
        painter: QPainter,
        widget: QWidget | None = None,
    ) -> None:
        if element != QStyle.PrimitiveElement.PE_IndicatorCheckBox:
            super().drawPrimitive(element, option, painter, widget)
            return

        painter.save()
        rect = QRectF(option.rect)
        state = option.state
        checked = bool(state & QStyle.StateFlag.State_On)
        hovered = bool(state & QStyle.StateFlag.State_MouseOver)
        enabled = bool(state & QStyle.StateFlag.State_Enabled)
        rtl = option.direction == Qt.LayoutDirection.RightToLeft

        rmode = resolve_theme_mode(self._theme_mode)
        pal = get_theme_palette(self._theme_style, rmode, self._custom_accent)
        if not enabled:
            painter.setOpacity(0.45)

        if self._theme_style == "classic":
            # Authentic Win2000 sunken 3D square checkbox with crisp checkmark
            side = min(rect.width(), rect.height(), 16.0)
            bx = int(round(rect.center().x() - side / 2.0))
            by = int(round(rect.center().y() - side / 2.0))
            s = int(round(side))
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            bg_col = QColor(pal["inset"] if enabled else pal["panel"])
            painter.fillRect(bx, by, s, s, bg_col)
            # Outer bevel (top/left dark, bottom/right bright)
            c_out_lo = QColor("#808080" if rmode == "light" else "#121418")
            c_out_hi = QColor("#FFFFFF" if rmode == "light" else "#494F5C")
            c_in_lo = QColor("#404040" if rmode == "light" else "#0A0B0E")
            c_in_hi = QColor("#D4D0C8" if rmode == "light" else "#353A45")
            painter.fillRect(bx, by, s, 1, c_out_lo)
            painter.fillRect(bx, by, 1, s, c_out_lo)
            painter.fillRect(bx, by + s - 1, s, 1, c_out_hi)
            painter.fillRect(bx + s - 1, by, 1, s, c_out_hi)
            painter.fillRect(bx + 1, by + 1, s - 2, 1, c_in_lo)
            painter.fillRect(bx + 1, by + 1, 1, s - 2, c_in_lo)
            painter.fillRect(bx + 1, by + s - 2, s - 2, 1, c_in_hi)
            painter.fillRect(bx + s - 2, by + 1, 1, s - 2, c_in_hi)
            if checked:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                chk_col = QColor("#000000" if rmode == "light" else "#F2F5FA")
                pen = QPen(chk_col, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                path = QPainterPath()
                path.moveTo(bx + s * 0.24, by + s * 0.52)
                path.lineTo(bx + s * 0.43, by + s * 0.72)
                path.lineTo(bx + s * 0.78, by + s * 0.30)
                painter.drawPath(path)

        elif self._theme_style == "macos26":
            # Authentic Apple iOS / macOS capsule toggle
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            tw, th = min(rect.width(), 34.0), min(rect.height(), 20.0)
            tx = rect.center().x() - tw / 2.0
            ty = rect.center().y() - th / 2.0
            track = QRectF(tx, ty, tw, th)
            rad = th / 2.0

            if checked:
                on_hex = self._custom_accent if self._custom_accent else ("#34C759" if rmode == "light" else "#30D158")
                trk_col = QColor(shade_hex_color(on_hex, 0.94) if hovered else on_hex)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(trk_col))
                painter.drawRoundedRect(track, rad, rad)
            else:
                off_col = QColor("#DCDCE2" if (rmode == "light" and hovered) else ("#E5E5EA" if rmode == "light" else ("#58585B" if hovered else "#48484A")))
                bdr_col = QColor(0, 0, 0, 20) if rmode == "light" else QColor(255, 255, 255, 24)
                painter.setPen(QPen(bdr_col, 1.0))
                painter.setBrush(QBrush(off_col))
                painter.drawRoundedRect(track.adjusted(0.5, 0.5, -0.5, -0.5), rad, rad)

            pad = 2.0
            knob_d = th - pad * 2.0
            knob_on_left = rtl if checked else (not rtl)
            kx = (tx + pad) if knob_on_left else (tx + tw - pad - knob_d)
            ky = ty + pad
            # Subtle Apple thumb shadow
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(QColor(0, 0, 0, 38 if rmode == "light" else 70)))
            painter.drawEllipse(QRectF(kx, ky + 0.8, knob_d, knob_d))
            # Crisp white thumb
            painter.setBrush(QBrush(QColor("#FFFFFF")))
            painter.drawEllipse(QRectF(kx, ky, knob_d, knob_d))

        else:
            # Windows 11 Fluent toggle (system_win, win_copy, win11)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            tw, th = min(rect.width(), 36.0), min(rect.height(), 18.0)
            tx = rect.center().x() - tw / 2.0
            ty = rect.center().y() - th / 2.0
            track = QRectF(tx, ty, tw, th)
            rad = th / 2.0
            pad = 4.0
            knob_d = th - pad * 2.0  # 10px thumb inside 18px capsule
            knob_on_left = rtl if checked else (not rtl)
            kx = (tx + pad) if knob_on_left else (tx + tw - pad - knob_d)
            ky = ty + pad

            if checked:
                acc_hex = pal["accent"]
                fill_hex = shade_hex_color(acc_hex, 0.90 if rmode == "light" else 1.10) if hovered else acc_hex
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(QColor(fill_hex)))
                painter.drawRoundedRect(track, rad, rad)
                painter.setBrush(QBrush(QColor(pal["accent_fg"])))
                painter.drawEllipse(QRectF(kx, ky, knob_d, knob_d))
            else:
                stroke_col = QColor("#1F1F1F" if (rmode == "light" and hovered) else ("#5F5F5F" if rmode == "light" else ("#E0E0E0" if hovered else "#A8A8A8")))
                fill_col = QColor(0, 0, 0, 12) if (rmode == "light" and hovered) else (QColor(255, 255, 255, 16) if (rmode == "dark" and hovered) else QColor(0, 0, 0, 0))
                painter.setPen(QPen(stroke_col, 1.5))
                painter.setBrush(QBrush(fill_col))
                painter.drawRoundedRect(track.adjusted(0.75, 0.75, -0.75, -0.75), rad - 0.75, rad - 0.75)
                dot_col = QColor("#1F1F1F" if (rmode == "light" and hovered) else ("#5F5F5F" if rmode == "light" else ("#FFFFFF" if hovered else "#C6C6C6")))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(dot_col))
                painter.drawEllipse(QRectF(kx, ky, knob_d, knob_d))

        painter.restore()


_APP_PROXY_STYLE: FlashCopierProxyStyle | None = None


def sync_app_proxy_style(config: AppConfig) -> None:
    """Install/update the singleton FlashCopierProxyStyle on the QApplication."""
    global _APP_PROXY_STYLE
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        return
    if _APP_PROXY_STYLE is None:
        _APP_PROXY_STYLE = FlashCopierProxyStyle(app.style())
        app.setStyle(_APP_PROXY_STYLE)
    _APP_PROXY_STYLE.set_theme(config.theme_style, config.theme_mode, config.custom_accent_color)


def build_qss(style: ThemeStyle, mode: ThemeMode, custom_accent: str = "") -> str:
    pal = get_theme_palette(style, mode, custom_accent)
    norm_custom = normalize_hex_color(custom_accent)
    bg = pal["bg"]
    panel = pal["panel"]
    card = pal["card"]
    inset = pal["inset"]
    fg = pal["fg"]
    fg_muted = pal["fg_muted"]
    btn_bg = pal["btn_bg"]
    btn_fg = pal["btn_fg"]
    btn_active = pal["btn_active"]
    border = pal["border"]
    accent = pal["accent"]
    accent_fg = pal["accent_fg"]
    green = pal["green"]
    green_fg = pal["green_fg"]
    warn = pal["warn"]
    warn_fg = pal["warn_fg"]
    danger = pal["danger"]
    danger_fg = pal["danger_fg"]
    sel_bg = pal["select_bg"]
    sel_fg = pal["select_fg"]
    resolved_mode = resolve_theme_mode(mode)

    # ---- Theme-specific architectural tokens ----
    if style == "classic":
        # Classic 3D (Authentic Win2000 Pro — Industrial Silver/Slate 2px Bevels)
        win_rad = 0
        card_rad = 0
        ctrl_rad = 0
        font_family = '"Tahoma", "Segoe UI", sans-serif'
        font_size = 12
        hi = "#FFFFFF" if resolved_mode == "light" else "#585F6E"
        lo = "#404040" if resolved_mode == "light" else "#14161B"
        win_hi = "#FFFFFF" if resolved_mode == "light" else "#525866"
        win_lo = "#404040" if resolved_mode == "light" else "#101216"
        card_lo = "#808080" if resolved_mode == "light" else "#17191E"
        card_hi = "#FFFFFF" if resolved_mode == "light" else "#494F5C"
        in_lo = "#808080" if resolved_mode == "light" else "#121418"
        in_hi = "#FFFFFF" if resolved_mode == "light" else "#494F5C"
        pri_hi = "#FFFFFF" if resolved_mode == "light" else "#8BAAD8"
        pri_lo = "#000000" if resolved_mode == "light" else "#0C0E12"
        tab_sel_fg = (
            (shade_hex_color(norm_custom, 1.35) if resolved_mode == "dark" else shade_hex_color(norm_custom, 0.85))
            if norm_custom
            else ("#0A246A" if resolved_mode == "light" else "#9CC0F0")
        )
        if norm_custom:
            tb_c1 = shade_hex_color(norm_custom, 0.72) if resolved_mode == "dark" else shade_hex_color(norm_custom, 0.85)
            tb_c2 = shade_hex_color(norm_custom, 1.15) if resolved_mode == "dark" else shade_hex_color(norm_custom, 1.45)
            tb_active = f"qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {tb_c1}, stop:1 {tb_c2})"
        else:
            tb_active = (
                "qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0A246A, stop:1 #A6CAF0)"
                if resolved_mode == "light"
                else "qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #162B4D, stop:1 #3A5F96)"
            )
        tb_inactive = (
            "qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #808080, stop:1 #B5B5B5)"
            if resolved_mode == "light"
            else "qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #2B3038, stop:1 #414854)"
        )
        tb_active_fg = "#FFFFFF"
        tb_inactive_fg = "#E6E6E6" if resolved_mode == "light" else "#A9B0BE"
        frame_css = f"""
        QFrame#WindowFrame {{
            background-color: {bg};
            border-top: 2px solid {win_hi};
            border-left: 2px solid {win_hi};
            border-right: 2px solid {win_lo};
            border-bottom: 2px solid {win_lo};
            border-radius: 0px;
        }}
        QFrame#TitleBar {{
            background: {tb_inactive};
            border-bottom: 1px solid {card_lo};
            border-radius: 0px;
        }}
        QFrame#TitleBar[activeWindow="true"] {{
            background: {tb_active};
        }}
        QLabel#TitleText {{
            color: {tb_inactive_fg};
            font-weight: 700;
            font-size: 12px;
        }}
        QLabel#TitleText[activeWindow="true"] {{
            color: {tb_active_fg};
        }}
        QFrame[card="true"], QGroupBox {{
            background-color: {card};
            border-top: 1px solid {card_lo};
            border-left: 1px solid {card_lo};
            border-right: 1px solid {card_hi};
            border-bottom: 1px solid {card_hi};
            border-radius: 0px;
        }}
        QPushButton {{
            background-color: {btn_bg};
            color: {btn_fg};
            border-top: 2px solid {hi};
            border-left: 2px solid {hi};
            border-right: 2px solid {lo};
            border-bottom: 2px solid {lo};
            border-radius: 0px;
            padding: 4px 12px;
            min-height: 18px;
            font-weight: 500;
        }}
        QPushButton:hover {{
            background-color: {btn_active};
        }}
        QPushButton:pressed {{
            border-top: 2px solid {lo};
            border-left: 2px solid {lo};
            border-right: 2px solid {hi};
            border-bottom: 2px solid {hi};
            padding-top: 5px;
            padding-left: 13px;
        }}
        QPushButton[role="primary"] {{
            background-color: {btn_bg};
            color: {btn_fg};
            border-top: 2px solid {pri_hi};
            border-left: 2px solid {pri_hi};
            border-right: 2px solid {pri_lo};
            border-bottom: 2px solid {pri_lo};
            font-weight: 700;
        }}
        QPushButton[role="primary"]:hover {{
            background-color: {btn_active};
        }}
        QPushButton[role="primary"]:pressed {{
            border-top: 2px solid {pri_lo};
            border-left: 2px solid {pri_lo};
            border-right: 2px solid {pri_hi};
            border-bottom: 2px solid {pri_hi};
        }}
        QPushButton[role="danger"] {{
            background-color: {btn_bg};
            color: {danger};
            font-weight: 600;
        }}
        QPushButton[role="danger"]:hover {{
            background-color: {btn_active};
            color: {danger};
        }}
        QPushButton[role="capture_active"] {{
            background-color: {btn_bg};
            color: {btn_fg};
        }}
        QPushButton[role="capture_active"]:hover {{
            background-color: {btn_active};
        }}
        QPushButton[role="capture_paused"], QPushButton[role="warn"] {{
            background-color: {btn_bg};
            color: {warn};
            font-weight: 600;
        }}
        QPushButton[role="capture_paused"]:hover, QPushButton[role="warn"]:hover {{
            background-color: {btn_active};
        }}
        QPushButton[winbtn="true"] {{
            background-color: {btn_bg};
            color: {btn_fg};
            border-top: 2px solid {hi};
            border-left: 2px solid {hi};
            border-right: 2px solid {lo};
            border-bottom: 2px solid {lo};
            border-radius: 0px;
            padding: 0px;
            min-width: 22px;
            max-width: 22px;
            min-height: 20px;
            max-height: 20px;
            font-weight: 700;
            font-size: 11px;
        }}
        QPushButton[winclose="true"]:hover {{
            background-color: #B42318;
            color: #FFFFFF;
        }}
        QTabWidget::pane {{
            background-color: {card};
            border-top: 2px solid {hi};
            border-left: 2px solid {hi};
            border-right: 2px solid {lo};
            border-bottom: 2px solid {lo};
            border-radius: 0px;
            padding: 6px;
        }}
        QTabBar {{
            qproperty-iconSize: 14px 14px;
        }}
        QTabBar::tab {{
            background-color: {panel};
            color: {fg};
            border-top: 2px solid {hi};
            border-left: 2px solid {hi};
            border-right: 2px solid {lo};
            border-bottom: none;
            border-radius: 0px;
            padding: 5px 12px;
            min-height: 22px;
            margin-right: 2px;
            font-weight: 600;
        }}
        QTabBar::tab:selected {{
            background-color: {card};
            color: {tab_sel_fg};
        }}
        QLineEdit, QSpinBox, QComboBox, QTextEdit, QListWidget, QTableWidget, QTableView, QTreeWidget {{
            background-color: {inset};
            color: {fg};
            border-top: 2px solid {in_lo};
            border-left: 2px solid {in_lo};
            border-right: 2px solid {in_hi};
            border-bottom: 2px solid {in_hi};
            border-radius: 0px;
            padding: 4px 7px;
            selection-background-color: {sel_bg};
            selection-color: {sel_fg};
        }}
        """

    elif style == "macos26":
        # MacOS (Authentic Apple Sequoia HIG — Neutral Frosted Surfaces + Restrained Blue + Capsule Pills)
        win_rad = 16
        card_rad = 12
        ctrl_rad = 14
        font_family = '"Segoe UI Variable", "Segoe UI", sans-serif'
        font_size = 13
        if resolved_mode == "light":
            win_bg = "#F4F5F7"
            win_border = "rgba(0, 0, 0, 36)"
            top_spec = "#FFFFFF"
            tb_bg = "#F1F2F4"
            tb_active_bg = "#EBECEF"
            tb_sep = "rgba(0, 0, 0, 20)"
            card_bg = "#FFFFFF"
            card_border = "rgba(0, 0, 0, 22)"
            btn_surface = "#FFFFFF"
            btn_hover = "#F5F5F7"
            btn_press = "#EAECEF"
            btn_bdr = "rgba(0, 0, 0, 33)"
            btn_bdr_top = "rgba(0, 0, 0, 33)"
            btn_bdr_btm = "rgba(0, 0, 0, 46)"
            pri_bg = accent
            pri_bdr = shade_hex_color(accent, 0.88)
            pri_hov = shade_hex_color(accent, 0.88)
            pri_fg = accent_fg
            dan_fg = "#D70015"
            dan_hov_bg = "rgba(255, 59, 48, 26)"
            dan_hov_bdr = "rgba(255, 59, 48, 82)"
            dan_hov_fg = "#B80012"
            warn_hov_bg = "rgba(255, 149, 0, 26)"
            warn_hov_bdr = "rgba(255, 149, 0, 82)"
            seg_bg = "rgba(0, 0, 0, 16)"
            in_bdr = "rgba(0, 0, 0, 36)"
        else:
            win_bg = "#1E1F22"
            win_border = "rgba(255, 255, 255, 36)"
            top_spec = "rgba(255, 255, 255, 56)"
            tb_bg = "#222327"
            tb_active_bg = "#282A2E"
            tb_sep = "rgba(255, 255, 255, 20)"
            card_bg = "#26282C"
            card_border = "rgba(255, 255, 255, 23)"
            btn_surface = "rgba(255, 255, 255, 23)"
            btn_hover = "rgba(255, 255, 255, 38)"
            btn_press = "rgba(255, 255, 255, 50)"
            btn_bdr = "rgba(255, 255, 255, 33)"
            btn_bdr_top = "rgba(255, 255, 255, 48)"
            btn_bdr_btm = "rgba(255, 255, 255, 33)"
            pri_bg = accent
            pri_bdr = shade_hex_color(accent, 1.18)
            pri_hov = shade_hex_color(accent, 1.12)
            pri_fg = accent_fg
            dan_fg = "#FF6961"
            dan_hov_bg = "rgba(255, 69, 58, 46)"
            dan_hov_bdr = "rgba(255, 69, 58, 97)"
            dan_hov_fg = "#FF948E"
            warn_hov_bg = "rgba(255, 159, 10, 42)"
            warn_hov_bdr = "rgba(255, 159, 10, 92)"
            seg_bg = "rgba(255, 255, 255, 20)"
            in_bdr = "rgba(255, 255, 255, 33)"
        frame_css = f"""
        QFrame#WindowFrame {{
            background-color: {win_bg};
            border: 1px solid {win_border};
            border-top: 1px solid {top_spec};
            border-radius: {win_rad}px;
        }}
        QFrame#WindowFrame[activeWindow="true"] {{
            border: 1px solid {win_border};
            border-top: 1px solid {top_spec};
        }}
        QFrame#TitleBar {{
            background-color: {tb_bg};
            border-bottom: 1px solid {tb_sep};
            border-top-left-radius: {win_rad}px;
            border-top-right-radius: {win_rad}px;
        }}
        QFrame#TitleBar[activeWindow="true"] {{
            background-color: {tb_active_bg};
        }}
        QLabel#TitleText {{
            color: {fg_muted};
            font-weight: 600;
            font-size: 12.5px;
        }}
        QLabel#TitleText[activeWindow="true"] {{
            color: {fg};
            font-weight: 600;
        }}
        QFrame[card="true"], QGroupBox {{
            background-color: {card_bg};
            border: 1px solid {card_border};
            border-radius: {card_rad}px;
        }}
        QPushButton {{
            background-color: {btn_surface};
            color: {btn_fg};
            border: 1px solid {btn_bdr};
            border-top-color: {btn_bdr_top};
            border-bottom-color: {btn_bdr_btm};
            border-radius: {ctrl_rad}px;
            padding: 5px 15px;
            min-height: 20px;
            font-weight: 600;
        }}
        QPushButton:hover {{
            background-color: {btn_hover};
        }}
        QPushButton:pressed {{
            background-color: {btn_press};
        }}
        QPushButton[role="primary"] {{
            background-color: {pri_bg};
            color: {pri_fg};
            border: 1px solid {pri_bdr};
        }}
        QPushButton[role="primary"]:hover {{
            background-color: {pri_hov};
            border-color: {pri_hov};
        }}
        QPushButton[role="danger"] {{
            background-color: {btn_surface};
            color: {dan_fg};
            border: 1px solid {btn_bdr};
            border-top-color: {btn_bdr_top};
            border-bottom-color: {btn_bdr_btm};
        }}
        QPushButton[role="danger"]:hover {{
            background-color: {dan_hov_bg};
            border: 1px solid {dan_hov_bdr};
            color: {dan_hov_fg};
        }}
        QPushButton[role="capture_active"] {{
            background-color: {btn_surface};
            color: {btn_fg};
            border: 1px solid {btn_bdr};
            border-top-color: {btn_bdr_top};
            border-bottom-color: {btn_bdr_btm};
        }}
        QPushButton[role="capture_active"]:hover {{
            background-color: {btn_hover};
        }}
        QPushButton[role="capture_paused"], QPushButton[role="warn"] {{
            background-color: {btn_surface};
            color: {warn};
            border: 1px solid {btn_bdr};
            border-top-color: {btn_bdr_top};
            border-bottom-color: {btn_bdr_btm};
        }}
        QPushButton[role="capture_paused"]:hover, QPushButton[role="warn"]:hover {{
            background-color: {warn_hov_bg};
            border: 1px solid {warn_hov_bdr};
        }}
        QPushButton[macdot="close"] {{
            background-color: #FF5F57;
            border: 1px solid #E0443E;
            border-radius: 6px;
            min-width: 13px; max-width: 13px;
            min-height: 13px; max-height: 13px;
            padding: 0px;
            color: transparent;
            font-size: 9px;
            font-weight: 700;
        }}
        QPushButton[macdot="close"]:hover {{
            color: #4D0000;
        }}
        QPushButton[macdot="min"] {{
            background-color: #FEBC2E;
            border: 1px solid #D89E24;
            border-radius: 6px;
            min-width: 13px; max-width: 13px;
            min-height: 13px; max-height: 13px;
            padding: 0px;
            color: transparent;
            font-size: 9px;
            font-weight: 700;
        }}
        QPushButton[macdot="min"]:hover {{
            color: #5C3D00;
        }}
        QPushButton[macdot="max"] {{
            background-color: #28C840;
            border: 1px solid #1AAB29;
            border-radius: 6px;
            min-width: 13px; max-width: 13px;
            min-height: 13px; max-height: 13px;
            padding: 0px;
            color: transparent;
            font-size: 9px;
            font-weight: 700;
        }}
        QPushButton[macdot="max"]:hover {{
            color: #004D00;
        }}
        QTabWidget::pane {{
            background-color: {card_bg};
            border: 1px solid {card_border};
            border-radius: {card_rad}px;
            padding: 6px;
        }}
        QTabBar {{
            background-color: {seg_bg};
            border-radius: 11px;
        }}
        QTabBar::tab {{
            background-color: transparent;
            color: {fg_muted};
            border: none;
            border-radius: 10px;
            padding: 5px 14px;
            margin: 2px;
            font-weight: 600;
        }}
        QTabBar::tab:selected {{
            background-color: {card_bg};
            color: {accent};
            border: 1px solid {card_border};
        }}
        QLineEdit, QSpinBox, QComboBox, QTextEdit, QListWidget, QTableWidget, QTableView, QTreeWidget {{
            background-color: {inset};
            color: {fg};
            border: 1px solid {in_bdr};
            border-radius: 10px;
            padding: 5px 9px;
            selection-background-color: {sel_bg};
            selection-color: {sel_fg};
        }}
        """

    elif style in ("system_win", "win_copy"):
        # System (Win11 Fluent 2) & Windows Copy (Authentic Explorer Copy Mimic) — Native OS Window Chrome
        win_rad = 0
        card_rad = 4 if style == "win_copy" else 7
        ctrl_rad = 3 if style == "win_copy" else 5
        font_family = '"Segoe UI Variable", "Segoe UI", sans-serif'
        font_size = 13
        if resolved_mode == "light":
            card_bdr = "#E5E5E5"
            btn_bdr = "#DFDFDF"
            btn_bdr_top = "#DFDFDF"
            btn_bdr_btm = "#C4C4C4"
            btn_hov_bdr = "#CCCCCC"
            pri_bdr = shade_hex_color(accent, 0.86)
            pri_hov = shade_hex_color(accent, 0.88)
            dan_fg = "#B42318"
            dan_hov_bg = "#FDECEC"
            dan_hov_bdr = "#E4B4B4"
            dan_hov_fg = "#912018"
            warn_hov_bg = "#FFF4E5"
            warn_hov_bdr = "#E6C28B"
            in_bdr = "#D8D8D8"
        else:
            card_bdr = "#3A3A3A"
            btn_bdr = "#434343"
            btn_bdr_top = "#4D4D4D"
            btn_bdr_btm = "#434343"
            btn_hov_bdr = "#505050"
            pri_bdr = shade_hex_color(accent, 1.15)
            pri_hov = shade_hex_color(accent, 1.12)
            dan_fg = "#FF8A8A"
            dan_hov_bg = "#4A2426"
            dan_hov_bdr = "#7A363A"
            dan_hov_fg = "#FFD0D0"
            warn_hov_bg = "#3D311E"
            warn_hov_bdr = "#6E5631"
            in_bdr = "#434343"
        frame_css = f"""
        QFrame#WindowFrame {{
            background-color: {bg};
            border: none;
            border-radius: 0px;
        }}
        QFrame[card="true"], QGroupBox {{
            background-color: {card};
            border: 1px solid {card_bdr};
            border-radius: {card_rad}px;
        }}
        QPushButton {{
            background-color: {btn_bg};
            color: {btn_fg};
            border: 1px solid {btn_bdr};
            border-top-color: {btn_bdr_top};
            border-bottom-color: {btn_bdr_btm};
            border-radius: {ctrl_rad}px;
            padding: 5px 13px;
            min-height: 20px;
            font-weight: 600;
        }}
        QPushButton:hover {{
            background-color: {btn_active};
            border-color: {btn_hov_bdr};
        }}
        QPushButton:pressed {{
            background-color: {panel};
        }}
        QPushButton[role="primary"] {{
            background-color: {accent};
            color: {accent_fg};
            border: 1px solid {pri_bdr};
        }}
        QPushButton[role="primary"]:hover {{
            background-color: {pri_hov};
            border-color: {pri_hov};
        }}
        QPushButton[role="danger"] {{
            background-color: {btn_bg};
            color: {dan_fg};
            border: 1px solid {btn_bdr};
            border-top-color: {btn_bdr_top};
            border-bottom-color: {btn_bdr_btm};
        }}
        QPushButton[role="danger"]:hover {{
            background-color: {dan_hov_bg};
            border: 1px solid {dan_hov_bdr};
            color: {dan_hov_fg};
        }}
        QPushButton[role="capture_active"] {{
            background-color: {btn_bg};
            color: {btn_fg};
            border: 1px solid {btn_bdr};
            border-top-color: {btn_bdr_top};
            border-bottom-color: {btn_bdr_btm};
        }}
        QPushButton[role="capture_active"]:hover {{
            background-color: {btn_active};
            border-color: {btn_hov_bdr};
        }}
        QPushButton[role="capture_paused"], QPushButton[role="warn"] {{
            background-color: {btn_bg};
            color: {warn};
            border: 1px solid {btn_bdr};
            border-top-color: {btn_bdr_top};
            border-bottom-color: {btn_bdr_btm};
        }}
        QPushButton[role="capture_paused"]:hover, QPushButton[role="warn"]:hover {{
            background-color: {warn_hov_bg};
            border: 1px solid {warn_hov_bdr};
        }}
        QTabWidget::pane {{
            background-color: {card};
            border: 1px solid {card_bdr};
            border-radius: {card_rad}px;
            padding: 6px;
        }}
        QTabBar::tab {{
            background-color: transparent;
            color: {fg_muted};
            border: none;
            border-bottom: 2px solid transparent;
            padding: 6px 14px;
            margin-right: 4px;
            font-weight: 600;
        }}
        QTabBar::tab:hover {{
            color: {fg};
            background-color: {panel};
            border-top-left-radius: 5px;
            border-top-right-radius: 5px;
        }}
        QTabBar::tab:selected {{
            color: {accent};
            border-bottom: 2.5px solid {accent};
        }}
        QLineEdit, QSpinBox, QComboBox, QTextEdit, QListWidget, QTableWidget, QTableView, QTreeWidget {{
            background-color: {inset};
            color: {fg};
            border: 1px solid {in_bdr};
            border-radius: {ctrl_rad}px;
            padding: 5px 8px;
            selection-background-color: {sel_bg};
            selection-color: {sel_fg};
        }}
        """

    else:
        # win11 / Modern rounded (Same signature colors, polished concentric geometry, spacing & live hover states)
        win_rad = 12
        card_rad = 9
        ctrl_rad = 7
        font_family = '"Segoe UI Variable", "Segoe UI", sans-serif'
        font_size = 13
        if norm_custom:
            active_bar_bg = norm_custom if resolved_mode == "light" else shade_hex_color(norm_custom, 0.85)
            active_bar_fg = accent_fg_for_hex(active_bar_bg)
        else:
            active_bar_bg = "#0067B8" if resolved_mode == "light" else "#0B6CB0"
            active_bar_fg = "#FFFFFF"
        btn_bdr_top = border if resolved_mode == "light" else "#485468"
        btn_bdr_btm = "#B4C4D4" if resolved_mode == "light" else border
        pri_hov = shade_hex_color(accent, 0.88 if resolved_mode == "light" else 1.12)
        pri_bdr = shade_hex_color(accent, 0.85 if resolved_mode == "light" else 1.15)
        grn_hov = shade_hex_color(green, 0.88 if resolved_mode == "light" else 1.12)
        wrn_hov = shade_hex_color(warn, 0.90 if resolved_mode == "light" else 1.10)
        dan_hov = shade_hex_color(danger, 0.88 if resolved_mode == "light" else 1.12)
        cap_hov = "rgba(255, 255, 255, 42)" if active_bar_fg == "#FFFFFF" else "rgba(0, 0, 0, 26)"
        frame_css = f"""
        QFrame#WindowFrame {{
            background-color: {bg};
            border: 1px solid {border};
            border-radius: {win_rad}px;
        }}
        QFrame#WindowFrame[activeWindow="true"] {{
            border: 1px solid {active_bar_bg};
        }}
        QFrame#TitleBar {{
            background-color: {panel};
            border-bottom: 1px solid {border};
            border-top-left-radius: {win_rad}px;
            border-top-right-radius: {win_rad}px;
        }}
        QFrame#TitleBar[activeWindow="true"] {{
            background-color: {active_bar_bg};
            border-bottom: 1px solid {active_bar_bg};
        }}
        QLabel#TitleText {{
            color: {fg_muted};
            font-weight: 600;
            font-size: 13px;
        }}
        QLabel#TitleText[activeWindow="true"] {{
            color: {active_bar_fg};
            font-weight: 700;
        }}
        QFrame[card="true"], QGroupBox {{
            background-color: {card};
            border: 1px solid {border};
            border-radius: {card_rad}px;
        }}
        QPushButton {{
            background-color: {btn_bg};
            color: {btn_fg};
            border: 1px solid {border};
            border-top-color: {btn_bdr_top};
            border-bottom-color: {btn_bdr_btm};
            border-radius: {ctrl_rad}px;
            padding: 5px 14px;
            min-height: 20px;
            font-weight: 600;
        }}
        QPushButton:hover {{
            background-color: {btn_active};
            border-color: {accent};
        }}
        QPushButton:pressed {{
            background-color: {panel};
        }}
        QPushButton[role="primary"] {{
            background-color: {accent};
            color: {accent_fg};
            border: 1px solid {pri_bdr};
        }}
        QPushButton[role="primary"]:hover {{
            background-color: {pri_hov};
            border-color: {pri_hov};
        }}
        QPushButton[role="capture_active"] {{
            background-color: {green};
            color: {green_fg};
            border: 1px solid {green};
        }}
        QPushButton[role="capture_active"]:hover {{
            background-color: {grn_hov};
            border-color: {grn_hov};
        }}
        QPushButton[role="capture_paused"], QPushButton[role="warn"] {{
            background-color: {warn};
            color: {warn_fg};
            border: 1px solid {warn};
        }}
        QPushButton[role="capture_paused"]:hover, QPushButton[role="warn"]:hover {{
            background-color: {wrn_hov};
            border-color: {wrn_hov};
        }}
        QPushButton[role="danger"] {{
            background-color: {danger};
            color: {danger_fg};
            border: 1px solid {danger};
        }}
        QPushButton[role="danger"]:hover {{
            background-color: {dan_hov};
            border-color: {dan_hov};
        }}
        QPushButton[winbtn="true"] {{
            background-color: transparent;
            color: {fg_muted};
            border: none;
            border-radius: 0px;
            padding: 0px;
            min-width: 44px;
            max-width: 44px;
            min-height: 36px;
            max-height: 36px;
            font-weight: 600;
        }}
        QPushButton[winbtn="true"]:hover {{
            background-color: {btn_active};
        }}
        QFrame#TitleBar[activeWindow="true"] QPushButton[winbtn="true"] {{
            color: {active_bar_fg};
        }}
        QFrame#TitleBar[activeWindow="true"] QPushButton[winbtn="true"]:hover {{
            background-color: {cap_hov};
        }}
        QPushButton[winclose="true"] {{
            border-top-right-radius: {win_rad}px;
        }}
        QPushButton[winclose="true"]:hover,
        QFrame#TitleBar[activeWindow="true"] QPushButton[winclose="true"]:hover {{
            background-color: #C42B1C;
            color: #FFFFFF;
        }}
        QTabWidget::pane {{
            background-color: {card};
            border: 1px solid {border};
            border-radius: {card_rad}px;
            padding: 7px;
        }}
        QTabBar::tab {{
            background-color: transparent;
            color: {fg_muted};
            border: none;
            border-bottom: 2px solid transparent;
            padding: 6px 15px;
            margin-right: 6px;
            font-weight: 600;
        }}
        QTabBar::tab:hover {{
            color: {fg};
            background-color: {panel};
            border-top-left-radius: 6px;
            border-top-right-radius: 6px;
        }}
        QTabBar::tab:selected {{
            color: {accent};
            border-bottom: 2.5px solid {accent};
        }}
        QLineEdit, QSpinBox, QComboBox, QTextEdit, QListWidget, QTableWidget, QTableView, QTreeWidget {{
            background-color: {inset};
            color: {fg};
            border: 1px solid {border};
            border-radius: {ctrl_rad}px;
            padding: 5px 9px;
            selection-background-color: {sel_bg};
            selection-color: {sel_fg};
        }}
        """

    return f"""
    QWidget {{
        font-family: {font_family};
        font-size: {font_size}px;
        color: {fg};
    }}
    {frame_css}
    QGroupBox {{
        margin-top: 12px;
        padding: 12px 10px 10px 10px;
        font-weight: 600;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        subcontrol-position: top left;
        left: 10px;
        padding: 0 6px;
        color: {fg};
        background-color: {bg};
        border-radius: 3px;
    }}
    QLabel {{
        background: transparent;
        color: {fg};
    }}
    QLabel[muted="true"] {{
        color: {fg_muted};
        font-size: 12px;
    }}
    QLabel[accent="true"] {{
        color: {accent};
        font-weight: 600;
    }}
    QLabel[title="true"] {{
        font-size: 17px;
        font-weight: 700;
    }}
    QPushButton:disabled {{
        opacity: 0.45;
    }}
    QPushButton[toolbtn="true"] {{
        padding: 3px;
        min-width: 0px;
        min-height: 0px;
        border-radius: {min(ctrl_rad, 6)}px;
    }}
    QCheckBox {{
        background: transparent;
        color: {fg};
        spacing: 8px;
    }}
    QScrollArea, QScrollArea > QWidget > QWidget, QWidget#qt_scrollarea_viewport {{
        background-color: transparent;
        border: none;
    }}
    QTabWidget QStackedWidget > QWidget {{
        background-color: transparent;
    }}
    QComboBox {{
        padding-right: 26px;
    }}
    QComboBox::drop-down {{
        subcontrol-origin: padding;
        subcontrol-position: top right;
        width: 24px;
        border-left: 1px solid {border};
        border-top-right-radius: {0 if style == "classic" else 6}px;
        border-bottom-right-radius: {0 if style == "classic" else 6}px;
        background-color: {panel};
    }}
    QComboBox::drop-down:hover {{
        background-color: {btn_active};
    }}
    QComboBox::down-arrow {{
        width: 0px;
        height: 0px;
        border-left: 5px solid transparent;
        border-right: 5px solid transparent;
        border-top: 6px solid {fg};
    }}
    QComboBox QAbstractItemView, QComboBox QListView, QComboBoxPrivateContainer {{
        background-color: {card};
        color: {fg};
        border: 1px solid {border};
        outline: 0;
        selection-background-color: {sel_bg};
        selection-color: {sel_fg};
    }}
    QComboBox QAbstractItemView::item {{
        background-color: {card};
        color: {fg};
        padding: 5px 8px;
        min-height: 22px;
    }}
    QComboBox QAbstractItemView::item:selected, QComboBox QAbstractItemView::item:hover {{
        background-color: {sel_bg};
        color: {sel_fg};
    }}
    QTableWidget, QTableView, QTreeWidget {{
        alternate-background-color: {panel};
        gridline-color: {border};
    }}
    QTableWidget::corner, QTableCornerButton::section, QAbstractScrollArea::corner {{
        background-color: {panel};
        border: none;
        border-bottom: 1px solid {border};
    }}
    QHeaderView {{
        background-color: {panel};
    }}
    QHeaderView::section {{
        background-color: {panel};
        color: {fg};
        border: none;
        border-bottom: 1px solid {border};
        border-right: 1px solid {border};
        padding: 5px 8px;
        font-weight: 600;
    }}
    QScrollBar:vertical {{
        background: transparent;
        width: 10px;
        margin: 2px;
    }}
    QScrollBar::handle:vertical {{
        background: {border};
        border-radius: {0 if style == "classic" else 4}px;
        min-height: 24px;
    }}
    QScrollBar:horizontal {{
        background: transparent;
        height: 10px;
        margin: 2px;
    }}
    QScrollBar::handle:horizontal {{
        background: {border};
        border-radius: {0 if style == "classic" else 4}px;
        min-width: 24px;
    }}
    QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
        background: transparent;
        border: none;
    }}
    QMenu {{
        background-color: {card};
        color: {fg};
        border: 1px solid {border};
        border-radius: {0 if style == "classic" else 8}px;
        padding: 4px;
    }}
    QMenu::item {{
        padding: 6px 14px;
        border-radius: {0 if style == "classic" else 5}px;
    }}
    QMenu::item:selected {{
        background-color: {sel_bg};
        color: {sel_fg};
    }}
    QToolTip {{
        background-color: {card};
        color: {fg};
        border: 1px solid {border};
        padding: 5px 8px;
        border-radius: {0 if style == "classic" else 6}px;
    }}
    """


class _FramelessShellMixin:
    """Adaptive window shell: native OS chrome for system_win, custom themed chrome for classic/win11/macos26."""

    def _init_frameless_shell(
        self: QWidget,
        title: str,
        config: AppConfig,
        resizable: bool = True,
        show_min_max: bool = True,
        always_on_top: bool = False,
    ) -> tuple[QVBoxLayout, QFrame, QLabel]:
        self._shell_resizable = resizable
        self._show_min_max = show_min_max
        self._is_native_chrome = config.theme_style in ("system_win", "win_copy")
        self._shadow_margin = 0 if self._is_native_chrome else (4 if config.theme_style == "classic" else 8)
        self._drag_cursor_origin: QPoint | None = None
        self._drag_win_origin: QPoint | None = None
        self._last_theme_mode: ThemeMode = config.theme_mode

        if self._is_native_chrome:
            flags = Qt.WindowType.Dialog if isinstance(self, QDialog) else Qt.WindowType.Window
            if show_min_max:
                flags |= Qt.WindowType.WindowMinimizeButtonHint
                if resizable:
                    flags |= Qt.WindowType.WindowMaximizeButtonHint
            flags |= Qt.WindowType.WindowCloseButtonHint
            if always_on_top:
                flags |= Qt.WindowType.WindowStaysOnTopHint
            self.setWindowFlags(flags)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        else:
            flags = Qt.WindowType.FramelessWindowHint | (
                Qt.WindowType.Dialog if isinstance(self, QDialog) else Qt.WindowType.Window
            )
            if show_min_max:
                flags |= Qt.WindowType.WindowMinMaxButtonsHint
            if always_on_top:
                flags |= Qt.WindowType.WindowStaysOnTopHint
            self.setWindowFlags(flags)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self.setWindowIcon(get_app_icon())
        self.setWindowTitle(title)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(self._shadow_margin, self._shadow_margin, self._shadow_margin, self._shadow_margin)
        outer.setSpacing(0)

        self._shell = QFrame(self)
        self._shell.setObjectName("WindowFrame")
        if not self._is_native_chrome and config.theme_style != "classic":
            shadow = QGraphicsDropShadowEffect(self._shell)
            shadow.setBlurRadius(20 if config.theme_style == "macos26" else 16)
            shadow.setOffset(0, 4)
            shadow.setColor(QColor(0, 0, 0, 80))
            self._shell.setGraphicsEffect(shadow)
        outer.addWidget(self._shell)

        shell_lay = QVBoxLayout(self._shell)
        shell_lay.setContentsMargins(0, 0, 0, 0)
        shell_lay.setSpacing(0)

        # Custom titlebar (hidden in system_win native mode)
        self._title_bar = QFrame(self._shell)
        self._title_bar.setObjectName("TitleBar")
        self._title_bar.setFixedHeight(32 if config.theme_style == "classic" else 36)
        tb_lay = QHBoxLayout(self._title_bar)
        if config.theme_style == "win11":
            tb_lay.setContentsMargins(12, 0, 0, 0)
            tb_lay.setSpacing(0)
        elif config.theme_style == "classic":
            tb_lay.setContentsMargins(8, 0, 6, 0)
            tb_lay.setSpacing(4)
        else:
            tb_lay.setContentsMargins(14, 0, 14, 0)
            tb_lay.setSpacing(8)

        # macOS 26 interactive traffic-light buttons (left-aligned)
        self._mac_dots = QWidget(self._title_bar)
        dots_lay = QHBoxLayout(self._mac_dots)
        dots_lay.setContentsMargins(0, 0, 6, 0)
        dots_lay.setSpacing(7)

        mac_close = QPushButton("×", self._mac_dots)
        mac_close.setProperty("macdot", "close")
        mac_close.clicked.connect(self.close)
        dots_lay.addWidget(mac_close)

        if show_min_max:
            mac_min = QPushButton("−", self._mac_dots)
            mac_min.setProperty("macdot", "min")
            mac_min.clicked.connect(self.showMinimized)
            dots_lay.addWidget(mac_min)

            if resizable:
                mac_max = QPushButton("+", self._mac_dots)
                mac_max.setProperty("macdot", "max")
                mac_max.clicked.connect(lambda: self.showNormal() if self.isMaximized() else self.showMaximized())
                dots_lay.addWidget(mac_max)
        tb_lay.addWidget(self._mac_dots)

        self._title_lbl = QLabel(title, self._title_bar)
        self._title_lbl.setObjectName("TitleText")
        self._title_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        if config.theme_style == "macos26":
            self._title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tb_lay.addWidget(self._title_lbl, 1)

        # Spacer to keep macOS title visually centered
        self._mac_right_spacer = QWidget(self._title_bar)
        self._mac_right_spacer.setFixedWidth(56)
        self._mac_right_spacer.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        tb_lay.addWidget(self._mac_right_spacer)

        # Right-side Windows / Classic caption buttons
        self._win_btns_wrap = QWidget(self._title_bar)
        wb_lay = QHBoxLayout(self._win_btns_wrap)
        wb_lay.setContentsMargins(0, 0, 0, 0)
        wb_lay.setSpacing(2 if config.theme_style == "classic" else 0)
        if show_min_max:
            btn_min = QPushButton("─", self._win_btns_wrap)
            btn_min.setProperty("winbtn", True)
            btn_min.clicked.connect(self.showMinimized)
            wb_lay.addWidget(btn_min)

            if resizable:
                btn_max = QPushButton("□", self._win_btns_wrap)
                btn_max.setProperty("winbtn", True)
                btn_max.clicked.connect(lambda: self.showNormal() if self.isMaximized() else self.showMaximized())
                wb_lay.addWidget(btn_max)

        btn_cls = QPushButton("✕", self._win_btns_wrap)
        btn_cls.setProperty("winbtn", True)
        btn_cls.setProperty("winclose", True)
        btn_cls.clicked.connect(self.close)
        wb_lay.addWidget(btn_cls)
        tb_lay.addWidget(self._win_btns_wrap)

        self._title_bar.setVisible(not self._is_native_chrome)
        shell_lay.addWidget(self._title_bar)

        self._content_host = QWidget(self._shell)
        content_lay = QVBoxLayout(self._content_host)
        content_lay.setContentsMargins(12, 10, 12, 12)
        content_lay.setSpacing(10)
        shell_lay.addWidget(self._content_host, 1)

        self._size_grip: QSizeGrip | None = None
        if resizable and not self._is_native_chrome:
            self._size_grip = QSizeGrip(self._shell)
            self._size_grip.setFixedSize(14, 14)
            self._size_grip.setStyleSheet("background: transparent;")
            self._size_grip.raise_()

        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMouseTracking(True)
        for w in (self, self._shell, self._title_bar, self._content_host):
            w.setMouseTracking(True)
            w.installEventFilter(self)

        self.apply_qt_theme(config)
        return content_lay, self._shell, self._title_lbl

    def _rebuild_window_chrome(self: QWidget, config: AppConfig) -> None:
        """Dynamically switch between native OS chrome (system_win/win_copy) and custom frameless chrome live."""
        want_native = config.theme_style in ("system_win", "win_copy")
        if want_native == self._is_native_chrome:
            return
        was_visible = self.isVisible()
        geo = self.geometry()
        self._is_native_chrome = want_native
        self._shadow_margin = 0 if want_native else (4 if config.theme_style == "classic" else 8)
        if self.layout() is not None:
            self.layout().setContentsMargins(
                self._shadow_margin, self._shadow_margin, self._shadow_margin, self._shadow_margin
            )
        if want_native:
            flags = Qt.WindowType.Dialog if isinstance(self, QDialog) else Qt.WindowType.Window
            if getattr(self, "_show_min_max", True):
                flags |= Qt.WindowType.WindowMinimizeButtonHint
                if self._shell_resizable:
                    flags |= Qt.WindowType.WindowMaximizeButtonHint
            flags |= Qt.WindowType.WindowCloseButtonHint
            self.setWindowFlags(flags)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
            self._shell.setGraphicsEffect(None)
        else:
            flags = Qt.WindowType.FramelessWindowHint | (
                Qt.WindowType.Dialog if isinstance(self, QDialog) else Qt.WindowType.Window
            )
            if getattr(self, "_show_min_max", True):
                flags |= Qt.WindowType.WindowMinMaxButtonsHint
            self.setWindowFlags(flags)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            if config.theme_style != "classic":
                shadow = QGraphicsDropShadowEffect(self._shell)
                shadow.setBlurRadius(20 if config.theme_style == "macos26" else 16)
                shadow.setOffset(0, 4)
                shadow.setColor(QColor(0, 0, 0, 80))
                self._shell.setGraphicsEffect(shadow)
            else:
                self._shell.setGraphicsEffect(None)
        if self._size_grip is not None:
            self._size_grip.setVisible(not want_native)
        if was_visible:
            self.setGeometry(geo)
            self.show()

    def apply_qt_theme(self: QWidget, config: AppConfig) -> None:
        self._last_theme_mode = config.theme_mode
        self._rebuild_window_chrome(config)
        is_mac = config.theme_style == "macos26"
        self._title_bar.setFixedHeight(32 if config.theme_style == "classic" else 36)
        self._title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter if is_mac else (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter))
        self._mac_dots.setVisible(is_mac)
        self._mac_right_spacer.setVisible(is_mac)
        self._win_btns_wrap.setVisible(not is_mac and not self._is_native_chrome)
        self._title_bar.setVisible(not self._is_native_chrome)

        pal_dict = get_theme_palette(config.theme_style, config.theme_mode, config.custom_accent_color)
        qpal = QPalette()
        qpal.setColor(QPalette.ColorRole.Window, QColor(pal_dict["bg"]))
        qpal.setColor(QPalette.ColorRole.WindowText, QColor(pal_dict["fg"]))
        qpal.setColor(QPalette.ColorRole.Base, QColor(pal_dict["inset"]))
        qpal.setColor(QPalette.ColorRole.AlternateBase, QColor(pal_dict["panel"]))
        qpal.setColor(QPalette.ColorRole.ToolTipBase, QColor(pal_dict["card"]))
        qpal.setColor(QPalette.ColorRole.ToolTipText, QColor(pal_dict["fg"]))
        qpal.setColor(QPalette.ColorRole.Text, QColor(pal_dict["fg"]))
        qpal.setColor(QPalette.ColorRole.Button, QColor(pal_dict["btn_bg"]))
        qpal.setColor(QPalette.ColorRole.ButtonText, QColor(pal_dict["btn_fg"]))
        qpal.setColor(QPalette.ColorRole.Highlight, QColor(pal_dict["select_bg"]))
        qpal.setColor(QPalette.ColorRole.HighlightedText, QColor(pal_dict["select_fg"]))
        sync_app_proxy_style(config)
        app = QApplication.instance()
        if isinstance(app, QApplication):
            app.setPalette(qpal)
        self.setPalette(qpal)
        self.setStyleSheet(build_qss(config.theme_style, config.theme_mode, config.custom_accent_color))
        for chk in self.findChildren(QCheckBox):
            chk.updateGeometry()
            chk.update()

        popup_qss = (
            f"QListView, QAbstractItemView {{ background-color: {pal_dict['card']}; color: {pal_dict['fg']}; "
            f"border: 1px solid {pal_dict['border']}; outline: 0; }}"
            f"QAbstractItemView::item {{ background-color: {pal_dict['card']}; color: {pal_dict['fg']}; padding: 5px 8px; }}"
            f"QAbstractItemView::item:selected, QAbstractItemView::item:hover {{ background-color: {pal_dict['select_bg']}; color: {pal_dict['select_fg']}; }}"
        )
        for cb in self.findChildren(QComboBox):
            v = cb.view()
            if v is not None:
                v.setPalette(qpal)
                v.setStyleSheet(popup_qss)
                if v.parentWidget() is not None:
                    v.parentWidget().setPalette(qpal)
                    v.parentWidget().setStyleSheet(f"background-color: {pal_dict['card']}; color: {pal_dict['fg']};")

        if self._is_native_chrome and self.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
            apply_win32_dwm_dark_mode(int(self.winId()), resolve_theme_mode(config.theme_mode) == "dark")

        self._set_active_chrome(self.isActiveWindow())

    def _set_active_chrome(self: QWidget, active: bool) -> None:
        if self._is_native_chrome:
            return
        targets = [getattr(self, "_shell", None), getattr(self, "_title_bar", None), getattr(self, "_title_lbl", None)]
        tb = getattr(self, "_title_bar", None)
        if tb is not None:
            targets.extend(tb.findChildren(QPushButton))
        for w in targets:
            if w is not None:
                w.setProperty("activeWindow", active)
                w.style().unpolish(w)
                w.style().polish(w)
                w.update()

    def _resize_edges_at(self: QWidget, pos: QPoint) -> Qt.Edge:
        if self._is_native_chrome or not self._shell_resizable or self.isMaximized() or not self.isVisible():
            return Qt.Edge(0)
        m = self._shadow_margin
        edge = 6
        r = self.rect().adjusted(m, m, -m, -m)
        x, y = pos.x(), pos.y()
        edges = Qt.Edge(0)
        if r.left() - 5 <= x <= r.left() + edge:
            edges |= Qt.Edge.LeftEdge
        elif r.right() - edge <= x <= r.right() + 5:
            edges |= Qt.Edge.RightEdge
        if r.top() - 5 <= y <= r.top() + 5:
            edges |= Qt.Edge.TopEdge
        elif r.bottom() - edge <= y <= r.bottom() + 5:
            edges |= Qt.Edge.BottomEdge
        return edges

    def _is_on_titlebar_drag_area(self: QWidget, pos: QPoint) -> bool:
        if self._is_native_chrome or not self._title_bar.isVisible():
            return False
        tb_top_left = self._title_bar.mapTo(self, QPoint(0, 0))
        tb_rect = self._title_bar.rect().translated(tb_top_left)
        if not tb_rect.contains(pos):
            return False
        child = self.childAt(pos)
        return not isinstance(child, QPushButton)

    def apply_always_on_top(self: QWidget, on: bool) -> None:
        if os.name == "nt" and self.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
            u32 = ctypes.windll.user32
            u32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
            u32.SetWindowPos.restype = wt.BOOL
            hwnd = int(self.winId())
            insert_after = wt.HWND(-1 if on else -2)  # HWND_TOPMOST / HWND_NOTOPMOST
            u32.SetWindowPos(wt.HWND(hwnd), insert_after, 0, 0, 0, 0, 0x0013)  # SWP_NOSIZE|SWP_NOMOVE|SWP_NOACTIVATE
        else:
            was_vis = self.isVisible()
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, on)
            if was_vis:
                self.show()

    def _update_resize_cursor(self: QWidget, edges: Qt.Edge) -> None:
        if edges in (Qt.Edge.TopEdge | Qt.Edge.LeftEdge, Qt.Edge.BottomEdge | Qt.Edge.RightEdge):
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        elif edges in (Qt.Edge.TopEdge | Qt.Edge.RightEdge, Qt.Edge.BottomEdge | Qt.Edge.LeftEdge):
            self.setCursor(Qt.CursorShape.SizeBDiagCursor)
        elif edges in (Qt.Edge.LeftEdge, Qt.Edge.RightEdge):
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif edges in (Qt.Edge.TopEdge, Qt.Edge.BottomEdge):
            self.setCursor(Qt.CursorShape.SizeVerCursor)
        else:
            self.unsetCursor()

    @staticmethod
    def _event_global_pos(event: QEvent) -> QPoint:
        gp = getattr(event, "globalPosition", None)
        if callable(gp):
            try:
                return gp().toPoint()
            except Exception:
                pass
        return QCursor.pos()

    def _handle_shell_event(self: QWidget, obj: QObject, event: QEvent) -> bool:
        etype = event.type()
        if etype == QEvent.Type.Show and obj is self:
            if self._is_native_chrome:
                apply_win32_dwm_dark_mode(int(self.winId()), resolve_theme_mode(self._last_theme_mode) == "dark")
            else:
                self._set_active_chrome(self.isActiveWindow())
            return False

        if self._is_native_chrome:
            return False

        if etype == QEvent.Type.Resize and self._size_grip is not None and obj is self._shell:
            self._size_grip.move(self._shell.width() - 16, self._shell.height() - 16)
            self._size_grip.raise_()
        elif etype in (QEvent.Type.HoverMove, QEvent.Type.MouseMove):
            if getattr(self, "_drag_cursor_origin", None) is not None and getattr(self, "_drag_win_origin", None) is not None:
                if etype == QEvent.Type.MouseMove and not (getattr(event, "buttons", lambda: Qt.MouseButton.NoButton)() & Qt.MouseButton.LeftButton):
                    self._end_shell_drag()
                    return False
                if self.isMaximized():
                    self.showNormal()
                cur = self._event_global_pos(event)
                self.move(self._drag_win_origin + (cur - self._drag_cursor_origin))
                return True
            pos = self.mapFromGlobal(self._event_global_pos(event))
            self._update_resize_cursor(self._resize_edges_at(pos))
        elif etype == QEvent.Type.MouseButtonRelease:
            if getattr(self, "_drag_cursor_origin", None) is not None:
                self._end_shell_drag()
                return True
        elif etype == QEvent.Type.WindowActivate and obj is self:
            self._set_active_chrome(True)
        elif etype == QEvent.Type.WindowDeactivate:
            self._end_shell_drag()
            if obj is self:
                self._set_active_chrome(False)
        elif etype == QEvent.Type.Leave and obj is self:
            if getattr(self, "_drag_cursor_origin", None) is None:
                self.unsetCursor()
        elif etype == QEvent.Type.MouseButtonDblClick and getattr(event, "button", lambda: None)() == Qt.MouseButton.LeftButton:
            pos = self.mapFromGlobal(self._event_global_pos(event))
            if self._shell_resizable and self._resize_edges_at(pos) == Qt.Edge(0) and self._is_on_titlebar_drag_area(pos):
                if self.isMaximized():
                    self.showNormal()
                else:
                    self.showMaximized()
                return True
        elif etype == QEvent.Type.MouseButtonPress and getattr(event, "button", lambda: None)() == Qt.MouseButton.LeftButton:
            gpos = self._event_global_pos(event)
            pos = self.mapFromGlobal(gpos)
            edges = self._resize_edges_at(pos)
            if edges and self.windowHandle() is not None:
                self.windowHandle().startSystemResize(edges)
                return True
            if self._is_on_titlebar_drag_area(pos):
                self._drag_cursor_origin = gpos
                self._drag_win_origin = self.pos()
                self.grabMouse()
                return True
        return False

    def _end_shell_drag(self: QWidget) -> None:
        if getattr(self, "_drag_cursor_origin", None) is not None:
            self._drag_cursor_origin = None
            self._drag_win_origin = None
            try:
                if QWidget.mouseGrabber() is self:
                    self.releaseMouse()
            except Exception:
                pass

    def _handle_native_event(self: QWidget, eventType: object, message: object) -> tuple[bool, int]:
        return False, 0


class FramelessWindow(_FramelessShellMixin, QWidget):
    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # type: ignore[override]
        if self._handle_shell_event(obj, event):
            return True
        return super().eventFilter(obj, event)

    def nativeEvent(self, eventType, message):  # type: ignore[override]
        handled, res = self._handle_native_event(eventType, message)
        if handled:
            return True, res
        return super().nativeEvent(eventType, message)


class FramelessDialog(_FramelessShellMixin, QDialog):
    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # type: ignore[override]
        if self._handle_shell_event(obj, event):
            return True
        return super().eventFilter(obj, event)

    def nativeEvent(self, eventType, message):  # type: ignore[override]
        handled, res = self._handle_native_event(eventType, message)
        if handled:
            return True, res
        return super().nativeEvent(eventType, message)
