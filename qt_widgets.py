"""Custom PySide6 widgets (rounded progress bar, non-locking hover menu button, icon loaders)."""

from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout, QWidget

from config import AppConfig, ThemeMode, ThemeStyle, get_resource_path, get_theme_palette, resolve_theme_mode

_QICON_CACHE: dict[object, QIcon] = {}
_ACTIVE_FLOAT_MENU: "FloatingHoverMenu | None" = None


def load_capture_status_icon(active: bool, style: ThemeStyle, mode: ThemeMode) -> QIcon:
    """Return theme-accurate Active/Paused status indicator icon (preserving Modern rounded as-is)."""
    if style == "win11":
        return load_qt_icon(0 if active else 1)
    rmode = resolve_theme_mode(mode)
    pal = get_theme_palette(style, rmode)
    col = pal["green"] if active else pal["warn"]
    square = style == "classic"
    key = ("cap_dot", style, rmode, active, col, square)
    if key in _QICON_CACHE:
        return _QICON_CACHE[key]
    pm = QPixmap(28, 28)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, not square)
    p.setBrush(QColor(col))
    p.setPen(Qt.PenStyle.NoPen)
    if square:
        p.drawRect(7, 7, 14, 14)
    else:
        p.drawEllipse(7, 7, 14, 14)
    p.end()
    pm.setDevicePixelRatio(2.0)
    ico = QIcon(pm)
    _QICON_CACHE[key] = ico
    return ico


def load_qt_icon(index: int | None) -> QIcon:
    """Render crisp 2x HiDPI vector icons (32x32 @ dpr=2.0) for all FlashCopier buttons & tabs."""
    if index is None:
        return QIcon()
    key = ("vec_idx", index)
    if key in _QICON_CACHE:
        return _QICON_CACHE[key]

    pm = QPixmap(32, 32)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    def _pen(col: str, w: float = 2.6) -> QPen:
        return QPen(QColor(col), w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)

    if index == 0:  # Capture Active (white check circle)
        p.setBrush(QColor("#FFFFFF"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(4, 4, 24, 24)
        p.setPen(_pen("#227939", 3.0))
        p.drawPolyline([QPoint(10, 16), QPoint(14, 21), QPoint(22, 11)])
    elif index == 1:  # Capture Paused (pause circle)
        p.setBrush(QColor("#111111"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(4, 4, 24, 24)
        p.setPen(_pen("#E5A032", 3.0))
        p.drawLine(13, 11, 13, 21)
        p.drawLine(19, 11, 19, 21)
    elif index == 2:  # New Copy / Move
        p.setPen(_pen("#0D94D2", 2.4))
        p.drawRoundedRect(6, 8, 14, 16, 3, 3)
        p.drawRoundedRect(12, 5, 14, 16, 3, 3)
    elif index == 4:  # Configuration / Gear
        p.setPen(_pen("#4B5E72", 2.6))
        p.drawEllipse(9, 9, 14, 14)
        for dx, dy in ((0, -10), (0, 10), (-10, 0), (10, 0), (-7, -7), (7, -7), (-7, 7), (7, 7)):
            p.drawLine(16 + int(dx * 0.7), 16 + int(dy * 0.7), 16 + dx, 16 + dy)
    elif index == 5:  # About (info circle)
        p.setBrush(QColor("#0D94D2"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(4, 4, 24, 24)
        p.setPen(QColor("#FFFFFF"))
        p.setFont(QFont("Segoe UI", 15, QFont.Weight.Bold))
        p.drawText(QRectF(4, 3, 24, 25), Qt.AlignmentFlag.AlignCenter, "i")
    elif index == 6:  # Cancel (red/white X)
        p.setPen(_pen("#E05555", 3.0))
        p.drawLine(9, 9, 23, 23)
        p.drawLine(23, 9, 9, 23)
    elif index == 7:  # Hide to Tray
        p.setPen(_pen("#4B5E72", 2.6))
        p.drawRoundedRect(6, 17, 20, 9, 3, 3)
        p.drawLine(16, 5, 16, 15)
        p.drawPolyline([QPoint(11, 11), QPoint(16, 16), QPoint(21, 11)])
    elif index == 8:  # Copy list / Open
        p.setPen(_pen("#0D94D2", 2.6))
        for yy in (9, 16, 23):
            p.drawLine(7, yy, 25, yy)
    elif index == 9:  # Error log (amber warning)
        p.setBrush(QColor("#E5A032"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon([QPoint(16, 5), QPoint(28, 26), QPoint(4, 26)])
        p.setPen(QColor("#111111"))
        p.setFont(QFont("Segoe UI", 13, QFont.Weight.Bold))
        p.drawText(QRectF(4, 10, 24, 18), Qt.AlignmentFlag.AlignCenter, "!")
    elif index == 10:  # Up
        p.setPen(_pen("#0D94D2", 2.8))
        p.drawLine(16, 24, 16, 8)
        p.drawPolyline([QPoint(10, 14), QPoint(16, 8), QPoint(22, 14)])
    elif index == 11:  # Down
        p.setPen(_pen("#0D94D2", 2.8))
        p.drawLine(16, 8, 16, 24)
        p.drawPolyline([QPoint(10, 18), QPoint(16, 24), QPoint(22, 18)])
    elif index == 12:  # Top
        p.setPen(_pen("#0D94D2", 2.8))
        p.drawLine(9, 7, 23, 7)
        p.drawLine(16, 25, 16, 11)
        p.drawPolyline([QPoint(10, 16), QPoint(16, 11), QPoint(22, 16)])
    elif index == 13:  # Bottom
        p.setPen(_pen("#0D94D2", 2.8))
        p.drawLine(9, 25, 23, 25)
        p.drawLine(16, 7, 16, 21)
        p.drawPolyline([QPoint(10, 16), QPoint(16, 21), QPoint(22, 16)])
    elif index == 14:  # Add (+)
        p.setPen(_pen("#227939", 3.0))
        p.drawLine(16, 7, 16, 25)
        p.drawLine(7, 16, 25, 16)
    elif index == 15:  # Remove (-)
        p.setPen(_pen("#C83737", 3.0))
        p.drawLine(7, 16, 25, 16)
    elif index in (16, 17):  # Save / Load
        p.setPen(_pen("#0D94D2", 2.4))
        p.drawRoundedRect(6, 7, 20, 18, 3, 3)
        p.drawLine(11, 13, 21, 13)
        p.drawLine(11, 19, 21, 19)
    elif index == 18:  # Clear log
        p.setPen(_pen("#C83737", 2.6))
        p.drawRoundedRect(8, 9, 16, 17, 3, 3)
        p.drawLine(6, 9, 26, 9)
    elif index == 19:  # Skip (>>)
        p.setPen(_pen("#D9911A", 2.8))
        p.drawPolyline([QPoint(7, 9), QPoint(15, 16), QPoint(7, 23)])
        p.drawLine(22, 9, 22, 23)
    elif index == 20:  # Rename
        p.setPen(_pen("#0D94D2", 2.4))
        p.drawLine(7, 23, 25, 23)
        p.drawLine(10, 18, 22, 7)
    elif index in (21, 26):  # Resume / Play
        p.setBrush(QColor("#227939"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon([QPoint(9, 7), QPoint(25, 16), QPoint(9, 25)])
    elif index == 22:  # Overwrite
        p.setPen(_pen("#FFFFFF", 2.6))
        p.drawArc(6, 6, 20, 20, 30 * 16, 270 * 16)
        p.drawPolyline([QPoint(21, 7), QPoint(26, 12), QPoint(20, 14)])
    elif index == 23:  # Fold up chevron
        p.setPen(_pen("#4B5E72", 2.8))
        p.drawPolyline([QPoint(8, 20), QPoint(16, 11), QPoint(24, 20)])
    elif index == 24:  # Unfold down chevron
        p.setPen(_pen("#4B5E72", 2.8))
        p.drawPolyline([QPoint(8, 11), QPoint(16, 20), QPoint(24, 11)])
    elif index == 25:  # Pause
        p.setPen(_pen("#D9911A", 3.4))
        p.drawLine(11, 8, 11, 24)
        p.drawLine(21, 8, 21, 24)
    elif index == 27:  # Replace (Windows blue circular arrow)
        p.setPen(_pen("#0067B8", 2.6))
        p.drawArc(6, 6, 20, 20, 30 * 16, 270 * 16)
        p.drawPolyline([QPoint(21, 7), QPoint(26, 12), QPoint(20, 14)])

    p.end()
    pm.setDevicePixelRatio(2.0)
    ico = QIcon(pm)
    _QICON_CACHE[key] = ico
    return ico


def load_qt_pixmap(rel_path: str, size: int | None = None) -> QPixmap:
    p = get_resource_path(rel_path)
    if not p.exists():
        p = Path(__file__).resolve().parent / rel_path
    if not p.exists():
        return QPixmap()
    pm = QPixmap(str(p))
    if size is not None and not pm.isNull():
        pm = pm.scaled(size * 2, size * 2, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        pm.setDevicePixelRatio(2.0)
    return pm


def get_status_badge_qicon(
    status: str,
    style: ThemeStyle = "system_win",
    mode: ThemeMode = "light",
    custom_accent: str = "",
) -> QIcon:
    """Lightweight theme-matched colored status dot (green/red/orange/accent circle, square in Classic 3D)."""
    st = status.lower()
    rmode = resolve_theme_mode(mode)
    key = ("badge_dot", st, style, rmode, custom_accent)
    if key in _QICON_CACHE:
        return _QICON_CACHE[key]
    pal = get_theme_palette(style, rmode, custom_accent)
    if st == "done":
        col = pal["green"]
    elif st in ("error", "cancelled", "stopped"):
        col = pal["danger"]
    elif st == "skipped":
        col = pal["warn"]
    elif st == "copying":
        col = pal["accent"]
    else:
        col = pal["fg_muted"]

    square = style == "classic"
    pm = QPixmap(28, 28)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, not square)
    c = QColor(col)
    if st == "pending":
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(c, 2.4))
        if square:
            p.drawRect(8, 8, 12, 12)
        else:
            p.drawEllipse(8, 8, 12, 12)
    else:
        # Subtle halo ring + crisp solid dot
        halo = QColor(c)
        halo.setAlpha(55)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        if square:
            p.drawRect(5, 5, 18, 18)
        else:
            p.drawEllipse(5, 5, 18, 18)
        p.setBrush(c)
        if square:
            p.drawRect(8, 8, 12, 12)
        else:
            p.drawEllipse(8, 8, 12, 12)
    p.end()
    pm.setDevicePixelRatio(2.0)
    ico = QIcon(pm)
    _QICON_CACHE[key] = ico
    return ico


class QtProgressBar(QWidget):
    """Smooth rounded pill progress bar with gradient fill and high-contrast percentage/ETA label."""

    def __init__(self, config: AppConfig | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config_obj = config
        self._value = 0.0
        self._max = 100.0
        self._extra_text = ""
        self._paused = False
        self.setMinimumHeight(22)
        self.setMaximumHeight(24)

    def apply_config(self, config: AppConfig) -> None:
        self.config_obj = config
        self.update()

    def set_paused(self, paused: bool) -> None:
        if self._paused != bool(paused):
            self._paused = bool(paused)
            self.update()

    def set_percent(self, pct: float) -> None:
        self.set_progress(pct, 100.0, "")

    def set_colors(self, config: AppConfig) -> None:
        self.apply_config(config)

    def set_progress(self, value: float, maximum: float = 100.0, extra_text: str = "") -> None:
        self._max = max(1e-9, float(maximum))
        self._value = max(0.0, min(self._max, float(value)))
        self._extra_text = extra_text
        self.update()

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        if w < 8 or h < 8:
            p.end()
            return

        cfg = self.config_obj
        style = cfg.theme_style if cfg else "win11"
        mode = cfg.theme_mode if cfg else "light"
        custom_acc = cfg.custom_accent_color if cfg else ""
        rmode = resolve_theme_mode(mode)
        pal = get_theme_palette(style, rmode, custom_acc)
        ratio = max(0.0, min(1.0, self._value / self._max))
        custom_cols = cfg is not None and (
            cfg.progress_fg_color1.upper() != "#FF0000" or cfg.progress_fg_color2.upper() != "#0000FF"
        )

        if style == "classic":
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            p.fillRect(0, 0, w, h, QColor(pal["inset"]))
            fill_w = int(round((w - 4) * ratio))
            if fill_w >= 2:
                if custom_cols and cfg is not None:
                    grad = QLinearGradient(2, 0, 2 + fill_w, 0)
                    grad.setColorAt(0.0, QColor(cfg.progress_fg_color1))
                    grad.setColorAt(1.0, QColor(cfg.progress_fg_color2))
                    p.fillRect(2, 2, fill_w, h - 4, grad)
                else:
                    p.fillRect(2, 2, fill_w, h - 4, QColor(pal["accent"]))
            in_lo = QColor("#808080" if rmode == "light" else "#121418")
            in_hi = QColor("#FFFFFF" if rmode == "light" else "#494F5C")
            p.fillRect(0, 0, w, 2, in_lo)
            p.fillRect(0, 0, 2, h, in_lo)
            p.fillRect(0, h - 2, w, 2, in_hi)
            p.fillRect(w - 2, 0, 2, h, in_hi)
        elif style == "win_copy":
            # Authentic flat Windows Explorer Copy progress bar (#06B025 green, amber when paused)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            trk_col = QColor("#E6E6E6" if rmode == "light" else "#353535")
            bdr_col = QColor("#BCBCBC" if rmode == "light" else "#484848")
            p.fillRect(0, 0, w, h, trk_col)
            fill_w = int(round((w - 2) * ratio))
            if fill_w >= 1:
                if self._paused:
                    p.fillRect(1, 1, fill_w, h - 2, QColor("#D99B00" if rmode == "light" else "#E0A82E"))
                elif custom_cols and cfg is not None:
                    grad = QLinearGradient(1, 0, 1 + fill_w, 0)
                    grad.setColorAt(0.0, QColor(cfg.progress_fg_color1))
                    grad.setColorAt(1.0, QColor(cfg.progress_fg_color2))
                    p.fillRect(1, 1, fill_w, h - 2, grad)
                else:
                    p.fillRect(1, 1, fill_w, h - 2, QColor(pal["accent"]))
            p.setPen(QPen(bdr_col, 1))
            p.drawRect(0, 0, w - 1, h - 1)
        else:
            radius = 4.0 if style == "system_win" else (h - 2) / 2.0
            rect = QRectF(1, 1, w - 2, h - 2)
            track_path = QPainterPath()
            track_path.addRoundedRect(rect, radius, radius)
            if style == "system_win":
                trk_col = QColor("#E6E6E6" if rmode == "light" else "#181818")
                bdr_col = QColor("#D5D5D5" if rmode == "light" else "#383838")
            elif style == "macos26":
                trk_col = QColor(0, 0, 0, 22) if rmode == "light" else QColor(255, 255, 255, 26)
                bdr_col = QColor(0, 0, 0, 18) if rmode == "light" else QColor(255, 255, 255, 22)
            else:
                # win11 / Modern rounded — kept 100% as-is
                trk_col = QColor(pal["inset"])
                bdr_col = QColor(pal["border"])
            p.fillPath(track_path, trk_col)

            fill_w_f = (w - 4) * ratio
            if fill_w_f >= 4:
                if custom_cols and cfg is not None:
                    c1, c2 = QColor(cfg.progress_fg_color1), QColor(cfg.progress_fg_color2)
                elif style == "win11":
                    c1, c2 = QColor(pal["green"]), QColor(pal["accent"])
                else:
                    c1 = c2 = QColor(pal["accent"])

                grad = QLinearGradient(2, 0, 2 + fill_w_f, 0)
                grad.setColorAt(0.0, c1)
                grad.setColorAt(1.0, c2)
                p.save()
                p.setClipPath(track_path)
                fill_path = QPainterPath()
                fill_path.addRoundedRect(QRectF(2, 2, fill_w_f, h - 4), max(2.0, radius - 1), max(2.0, radius - 1))
                p.fillPath(fill_path, grad)
                p.restore()

            p.setPen(QPen(bdr_col, 1.0))
            p.drawPath(track_path)

        if style == "win_copy" and not self._extra_text:
            p.end()
            return

        pct = int(round(ratio * 100))
        label = f"{pct}%" if not self._extra_text else f"{pct}% - {self._extra_text}"
        font_name = "Tahoma" if style == "classic" else "Segoe UI"
        p.setFont(QFont(font_name, 9, QFont.Weight.Bold))
        dark_on_fill = (
            style != "win11"
            and not custom_cols
            and pal["accent_fg"] != "#FFFFFF"
        )
        if ratio < 0.45:
            p.setPen(QColor(pal["fg"]))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, label)
        elif dark_on_fill:
            p.setPen(QColor(pal["accent_fg"]))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, label)
        else:
            p.setPen(QColor(0, 0, 0, 175))
            p.drawText(QRectF(1, 1, w, h), Qt.AlignmentFlag.AlignCenter, label)
            p.setPen(QColor("#FFFFFF"))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, label)
        p.end()


class FloatingHoverMenu(QFrame):
    """Non-modal floating sub-option menu that never locks mouse movement across buttons."""

    def __init__(
        self,
        owner: "HoverMenuButton",
        items: list[tuple[str, Callable[[], None]] | None],
        config: AppConfig | None,
    ) -> None:
        super().__init__(owner.window(), Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint)
        self.owner = owner
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        style = config.theme_style if config else "win11"
        mode = config.theme_mode if config else "light"
        pal = get_theme_palette(style, mode)
        self.setStyleSheet(
            f"""
            FloatingHoverMenu {{
                background-color: {pal['card']};
                border: 1px solid {pal['border']};
                border-radius: 10px;
            }}
            QPushButton {{
                background-color: transparent;
                color: {pal['fg']};
                border: none;
                border-radius: 6px;
                text-align: left;
                padding: 6px 12px;
                font-size: 12px;
                font-weight: 500;
            }}
            QPushButton:hover {{
                background-color: {pal['select_bg']};
                color: {pal['select_fg']};
            }}
            """
        )

        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(2)

        for entry in items:
            if entry is None:
                sep = QFrame(self)
                sep.setFixedHeight(1)
                sep.setStyleSheet(f"background-color: {pal['border']};")
                lay.addWidget(sep)
                continue
            label, cb = entry
            btn = QPushButton(label, self)
            btn.clicked.connect(lambda _=False, f=cb: self._trigger(f))
            lay.addWidget(btn)

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._check_hide)

        self.adjustSize()
        pos = owner.mapToGlobal(QPoint(0, owner.height() + 2))
        self.move(pos)

    def _trigger(self, cb: Callable[[], None]) -> None:
        self.close_now()
        cb()

    def enterEvent(self, event: QEvent) -> None:  # type: ignore[override]
        self._hide_timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # type: ignore[override]
        self.schedule_hide(120)
        super().leaveEvent(event)

    def schedule_hide(self, ms: int = 140) -> None:
        self._hide_timer.start(ms)

    def cancel_hide(self) -> None:
        self._hide_timer.stop()

    def _check_hide(self) -> None:
        gpos = QCursor.pos()
        in_self = self.isVisible() and self.geometry().contains(gpos)
        in_owner = False
        if self.owner.isVisible():
            op = self.owner.mapToGlobal(QPoint(0, 0))
            in_owner = self.owner.rect().translated(op).contains(gpos)
        if not in_self and not in_owner:
            self.close_now()

    def close_now(self) -> None:
        global _ACTIVE_FLOAT_MENU
        self._hide_timer.stop()
        if _ACTIVE_FLOAT_MENU is self:
            _ACTIVE_FLOAT_MENU = None
        if self.isVisible():
            self.close()
        self.deleteLater()


class HoverMenuButton(QPushButton):
    """QPushButton with icon + fast non-locking hover submenu."""

    def __init__(
        self,
        text: str,
        icon_index: int | None = None,
        hover_items: list[tuple[str, Callable[[], None]] | None] | None = None,
        config: AppConfig | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(text, parent)
        if icon_index is not None:
            ico = load_qt_icon(icon_index)
            if not ico.isNull():
                self.setIcon(ico)
                self.setIconSize(QSize(16, 16))
        self._hover_items = hover_items
        self._config_ref = config
        self._open_timer = QTimer(self)
        self._open_timer.setSingleShot(True)
        self._open_timer.timeout.connect(self._show_menu)

    def set_icon_index(self, icon_index: int | None) -> None:
        ico = load_qt_icon(icon_index)
        self.setIcon(ico)

    def enterEvent(self, event: QEvent) -> None:  # type: ignore[override]
        if self._hover_items and self.isEnabled():
            self._open_timer.start(80)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # type: ignore[override]
        self._open_timer.stop()
        if _ACTIVE_FLOAT_MENU is not None and _ACTIVE_FLOAT_MENU.owner is self:
            _ACTIVE_FLOAT_MENU.schedule_hide(140)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        self._open_timer.stop()
        if _ACTIVE_FLOAT_MENU is not None:
            _ACTIVE_FLOAT_MENU.close_now()
        super().mousePressEvent(event)

    def _show_menu(self) -> None:
        global _ACTIVE_FLOAT_MENU
        if not self._hover_items or not self.isEnabled():
            return
        if _ACTIVE_FLOAT_MENU is not None:
            if _ACTIVE_FLOAT_MENU.owner is self and _ACTIVE_FLOAT_MENU.isVisible():
                _ACTIVE_FLOAT_MENU.cancel_hide()
                return
            _ACTIVE_FLOAT_MENU.close_now()
        _ACTIVE_FLOAT_MENU = FloatingHoverMenu(self, self._hover_items, self._config_ref)
        _ACTIVE_FLOAT_MENU.show()


class WinCopySpeedGraphWidget(QWidget):
    """Authentic Windows Explorer Copy live throughput area chart (green default, amber on pause)."""

    def __init__(self, config: AppConfig | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config_obj = config
        self._samples: deque[float] = deque([0.0] * 40, maxlen=40)
        self._paused = False
        self._speed_text = "0 KB/Sec"
        self.setMinimumHeight(86)
        self.setMaximumHeight(96)

    def apply_config(self, config: AppConfig) -> None:
        self.config_obj = config
        self.update()

    def push_sample(self, speed_bps: float, speed_text: str, paused: bool = False) -> None:
        self._paused = bool(paused)
        self._speed_text = speed_text
        if not self._paused:
            self._samples.append(max(0.0, float(speed_bps)))
        self.update()

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        if w < 20 or h < 20:
            p.end()
            return

        cfg = self.config_obj
        mode = cfg.theme_mode if cfg else "light"
        custom_acc = cfg.custom_accent_color if cfg else ""
        rmode = resolve_theme_mode(mode)
        pal = get_theme_palette("win_copy", rmode, custom_acc)

        bg_col = QColor("#FFFFFF" if rmode == "light" else "#181818")
        bdr_col = QColor("#D0D0D0" if rmode == "light" else "#3C3C3C")
        grid_col = QColor("#E5F3E8" if rmode == "light" else "#233627")
        fg_col = QColor(pal["fg"])
        muted_col = QColor(pal["fg_muted"])

        custom_cols = cfg is not None and (
            cfg.progress_fg_color1.upper() != "#FF0000" or cfg.progress_fg_color2.upper() != "#0000FF"
        )
        if self._paused:
            line_col = QColor("#D99B00" if rmode == "light" else "#E0A82E")
        elif custom_cols and cfg is not None:
            line_col = QColor(cfg.progress_fg_color1)
        else:
            line_col = QColor(pal["accent"])

        fill_col = QColor(line_col)
        fill_col.setAlpha(48 if rmode == "light" else 64)

        p.fillRect(0, 0, w, h, bg_col)

        # Gridlines
        p.setPen(QPen(grid_col, 1))
        top_pad = 22
        bot_pad = 6
        chart_h = max(12, h - top_pad - bot_pad)
        for i in range(1, 4):
            gy = int(top_pad + chart_h * (i / 4.0))
            p.drawLine(1, gy, w - 2, gy)
        step_x = max(36, w // 10)
        for gx in range(step_x, w - 2, step_x):
            p.drawLine(gx, top_pad, gx, h - 2)

        # Speed waveform
        pts = list(self._samples)
        peak = max(max(pts), 1024.0 * 1024.0) * 1.15
        n = len(pts)
        if n >= 2:
            poly_pts: list[QPointF] = []
            for idx, val in enumerate(pts):
                px = 1.0 + (idx / (n - 1)) * (w - 2.0)
                ratio = min(1.0, max(0.0, val / peak))
                py = (h - bot_pad) - ratio * (chart_h - 4.0)
                poly_pts.append(QPointF(px, py))

            area_path = QPainterPath()
            area_path.moveTo(poly_pts[0].x(), float(h - bot_pad))
            for pt in poly_pts:
                area_path.lineTo(pt)
            area_path.lineTo(poly_pts[-1].x(), float(h - bot_pad))
            area_path.closeSubpath()
            p.fillPath(area_path, fill_col)

            line_path = QPainterPath()
            line_path.moveTo(poly_pts[0])
            for pt in poly_pts[1:]:
                line_path.lineTo(pt)
            p.setPen(QPen(line_col, 1.8))
            p.drawPath(line_path)

        # Header speed label inside chart top-left
        p.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
        p.setPen(fg_col)
        p.drawText(QRectF(8, 3, w - 16, 18), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._speed_text)

        # Crisp 1px border
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.setPen(QPen(bdr_col, 1))
        p.drawRect(0, 0, w - 1, h - 1)
        p.end()
