"""Fully Localized PySide6 Dialogs, Shared 4-Tab ConfigPanel, MoveConfirm, FinishToast & About for FlashCopier 1.1."""

from __future__ import annotations

import os
import tempfile
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Callable, Literal

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from config import (
    APP_NAME,
    APP_REPO_URL,
    APP_RELEASES_URL,
    APP_VERSION,
    AppConfig,
    BadDiskAction,
    CLHandlingMode,
    MoveConfirmMode,
    PriorityMode,
    SizeUnitMode,
    ThemeMode,
    ThemeStyle,
    accent_fg_for_hex,
    get_resource_path,
    get_theme_palette,
    normalize_hex_color,
    resolve_theme_mode,
    set_start_with_windows,
    shade_hex_color,
)
from engine import CollisionDecision, CopyItem, DiskSpaceIssue, ErrorDecision, format_bytes
from file_unlock import find_locking_processes, is_file_in_use_error, terminate_user_processes
from i18n import TRANSLATIONS, tr
from qt_theme import FramelessDialog
from qt_widgets import HoverMenuButton, QtProgressBar, load_capture_status_icon, load_qt_icon, load_qt_pixmap
from updater import UpdateInfo, check_for_updates, download_installer, launch_installer


def open_help_page() -> None:
    """Open the bundled offline Help & Privacy HTML page in the default browser."""
    for name in ("help.html", "README.md"):
        p = get_resource_path(name)
        if not p.exists():
            p = Path(__file__).resolve().parent / name
        if p.exists():
            if os.name == "nt":
                os.startfile(str(p))  # type: ignore[attr-defined]
            return


def show_themed_message(
    parent: QWidget | None,
    title: str,
    body: str,
    config: AppConfig,
    confirm: bool = False,
) -> bool:
    """Themed replacement for QMessageBox so dark/light text is ALWAYS readable."""
    dlg = FramelessDialog(parent)
    lay, _, _ = dlg._init_frameless_shell(title, config, resizable=False, show_min_max=False)
    dlg.resize(450, 195)
    card = QFrame(dlg)
    card.setProperty("card", True)
    clay = QVBoxLayout(card)
    clay.setContentsMargins(14, 12, 14, 12)
    lbl = QLabel(body, card)
    lbl.setWordWrap(True)
    clay.addWidget(lbl)
    lay.addWidget(card)

    lang = config.language
    btns = QHBoxLayout()
    btns.addStretch(1)
    if confirm:
        b_no = QPushButton(tr(lang, "btn_cancel"), dlg)
        b_no.clicked.connect(dlg.reject)
        b_yes = QPushButton(tr(lang, "ok"), dlg)
        b_yes.setProperty("role", "primary")
        b_yes.clicked.connect(dlg.accept)
        btns.addWidget(b_no)
        btns.addWidget(b_yes)
    else:
        b_ok = QPushButton(tr(lang, "ok"), dlg)
        b_ok.setProperty("role", "primary")
        b_ok.clicked.connect(dlg.accept)
        btns.addWidget(b_ok)
    lay.addLayout(btns)
    dlg.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    return dlg.exec() == int(dlg.DialogCode.Accepted)


class CustomRenameDialog(FramelessDialog):
    def __init__(
        self,
        parent: QWidget | None,
        original_name: str,
        lang: str = "English",
        config: AppConfig | None = None,
    ) -> None:
        super().__init__(parent)
        cfg = config or AppConfig()
        lay, _, _ = self._init_frameless_shell(tr(lang, "custom_rename"), cfg, resizable=False, show_min_max=False)
        self.result_data: tuple[str, bool] | None = None
        self.resize(420, 185)

        card = QFrame(self)
        card.setProperty("card", True)
        clay = QVBoxLayout(card)
        clay.setContentsMargins(12, 10, 12, 10)
        clay.setSpacing(8)
        clay.addWidget(QLabel(f"{tr(lang, 'rename_from')}  {original_name}"))
        self.edit = QLineEdit(original_name, card)
        clay.addWidget(self.edit)
        self.old_chk = QCheckBox(tr(lang, "rename_old_once"), card)
        clay.addWidget(self.old_chk)
        lay.addWidget(card)

        btns = QHBoxLayout()
        btns.addStretch(1)
        ok_b = QPushButton(tr(lang, "ok"), self)
        ok_b.setProperty("role", "primary")
        ok_b.clicked.connect(self._ok)
        cls_b = QPushButton(tr(lang, "btn_cancel"), self)
        cls_b.clicked.connect(self.reject)
        btns.addWidget(ok_b)
        btns.addWidget(cls_b)
        lay.addLayout(btns)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

    def _ok(self) -> None:
        name = self.edit.text().strip()
        if name:
            self.result_data = (name, self.old_chk.isChecked())
            self.accept()


class CollisionDialog(FramelessDialog):
    """File collision dialog with Windows Copy Option C layout (when win_copy active) or fast hover menus."""

    def __init__(
        self,
        parent: QWidget | None,
        item: CopyItem,
        dest: Path,
        lang: str = "English",
        unit_mode: str = "auto",
        config: AppConfig | None = None,
    ) -> None:
        super().__init__(parent)
        cfg = config or AppConfig()
        self._cfg = cfg
        self.lang = lang
        self.item = item
        self.dest = dest
        self.decision = CollisionDecision(action="cancel", always=False)

        try:
            src_st = item.source.stat()
            src_size = src_st.st_size
            src_mtime = src_st.st_mtime
            src_mt = datetime.fromtimestamp(src_mtime).strftime("%Y-%m-%d %H:%M:%S")
        except OSError:
            src_size = item.size
            src_mtime = 0.0
            src_mt = "—"

        try:
            dst_st = dest.stat()
            dst_size = dst_st.st_size
            dst_mtime = dst_st.st_mtime
            dst_mt = datetime.fromtimestamp(dst_mtime).strftime("%Y-%m-%d %H:%M:%S")
        except OSError:
            dst_size = 0
            dst_mtime = 0.0
            dst_mt = "—"

        if cfg.theme_style == "win_copy":
            self._build_win_copy_ui(lang, unit_mode, cfg, src_size, src_mtime, src_mt, dst_size, dst_mtime, dst_mt)
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            return

        lay, _, _ = self._init_frameless_shell(
            f"{APP_NAME}{tr(lang, 'collision_title')}", cfg, resizable=False, show_min_max=False
        )
        self.resize(540, 240)

        card = QFrame(self)
        card.setProperty("card", True)
        clay = QVBoxLayout(card)
        clay.setContentsMargins(12, 10, 12, 10)
        clay.setSpacing(6)

        clay.addWidget(QLabel(tr(lang, "collision_msg")))
        name_lbl = QLabel(dest.name)
        name_lbl.setStyleSheet("font-weight: 700; font-size: 14px;")
        clay.addWidget(name_lbl)

        mod = tr(lang, "modified_lbl")
        lbl_from = QLabel(f"{tr(lang, 'from_label')} {format_bytes(src_size, unit_mode)}, {mod} {src_mt}")
        lbl_from.setProperty("muted", True)
        lbl_dest = QLabel(f"{tr(lang, 'dest_label')} {format_bytes(dst_size, unit_mode)}, {mod} {dst_mt}")
        lbl_dest.setProperty("muted", True)
        clay.addWidget(lbl_from)
        clay.addWidget(lbl_dest)
        clay.addWidget(QLabel(tr(lang, "collision_prompt")))
        lay.addWidget(card)

        ow_items = [
            (tr(lang, "overwrite_once"), lambda: self._choose("overwrite", False)),
            (tr(lang, "overwrite_if_diff"), self._overwrite_if_diff),
            (tr(lang, "always_overwrite"), lambda: self._choose("overwrite", True)),
            (tr(lang, "always_overwrite_diff"), lambda: self._choose("overwrite_if_different", True)),
        ]
        res_items = [
            (tr(lang, "resume_once"), lambda: self._choose("resume", False)),
            (tr(lang, "always_resume"), lambda: self._choose("resume", True)),
        ]
        ren_items = [
            (tr(lang, "rename_new_once"), lambda: self._choose("rename_new", False)),
            (tr(lang, "rename_old_once"), lambda: self._choose("rename_old", False)),
            (tr(lang, "custom_rename"), self._custom_rename),
            (tr(lang, "always_rename_new"), lambda: self._choose("rename_new", True)),
            (tr(lang, "always_rename_old"), lambda: self._choose("rename_old", True)),
        ]
        skp_items = [
            (tr(lang, "skip_once"), lambda: self._choose("skip", False)),
            (tr(lang, "always_skip"), lambda: self._choose("skip", True)),
        ]

        brow = QHBoxLayout()
        brow.setSpacing(6)
        b_ow = HoverMenuButton(f"{tr(lang, 'overwrite_once')} ▾", 22, ow_items, cfg, self)
        b_ow.setProperty("role", "primary")
        b_ow.clicked.connect(lambda: self._choose("overwrite", False))
        b_res = HoverMenuButton(f"{tr(lang, 'resume_once')} ▾", 21, res_items, cfg, self)
        b_res.clicked.connect(lambda: self._choose("resume", False))
        b_ren = HoverMenuButton(f"{tr(lang, 'rename_new_once')} ▾", 20, ren_items, cfg, self)
        b_ren.clicked.connect(lambda: self._choose("rename_new", False))
        b_skp = HoverMenuButton(f"{tr(lang, 'skip_once')} ▾", 19, skp_items, cfg, self)
        b_skp.clicked.connect(lambda: self._choose("skip", False))
        b_can = HoverMenuButton(tr(lang, "btn_cancel"), 6, None, cfg, self)
        b_can.setProperty("role", "danger")
        b_can.clicked.connect(lambda: self._choose("cancel", False))

        for b in (b_ow, b_res, b_ren, b_skp, b_can):
            brow.addWidget(b)
        lay.addLayout(brow)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

    def _build_win_copy_ui(
        self,
        lang: str,
        unit_mode: str,
        cfg: AppConfig,
        src_size: int,
        src_mtime: float,
        src_mt: str,
        dst_size: int,
        dst_mtime: float,
        dst_mt: str,
    ) -> None:
        rmode = resolve_theme_mode(cfg.theme_mode)
        lay, _, _ = self._init_frameless_shell(
            tr(lang, "wc_col_title"), cfg, resizable=False, show_min_max=False
        )
        self.resize(520, 410)

        head_col = "#0067B8" if rmode == "light" else "#4CC2FF"
        headline = QLabel(tr(lang, "wc_col_headline", name=self.dest.name), self)
        headline.setWordWrap(True)
        headline.setStyleSheet(f"font-size: 15px; font-weight: 600; color: {head_col};")
        lay.addWidget(headline)

        # Compact Source vs Destination comparison strip
        cmp_card = QFrame(self)
        cmp_card.setProperty("card", True)
        cgl = QGridLayout(cmp_card)
        cgl.setContentsMargins(10, 8, 10, 8)
        cgl.setHorizontalSpacing(16)
        cgl.setVerticalSpacing(2)

        src_newer = src_mtime > 0 and dst_mtime > 0 and (src_mtime - dst_mtime) > 2.0
        src_head_txt = tr(lang, "from_label").rstrip(":")
        if src_newer:
            src_head_txt += f"  ({tr(lang, 'wc_col_newer')})"
        s_h = QLabel(src_head_txt, cmp_card)
        s_h.setStyleSheet("font-weight: 700; font-size: 12px;")
        d_h = QLabel(tr(lang, "dest_label").rstrip(":"), cmp_card)
        d_h.setStyleSheet("font-weight: 700; font-size: 12px;")
        s_m = QLabel(f"{format_bytes(src_size, unit_mode)} · {src_mt}", cmp_card)
        s_m.setProperty("muted", True)
        d_m = QLabel(f"{format_bytes(dst_size, unit_mode)} · {dst_mt}", cmp_card)
        d_m.setProperty("muted", True)

        cgl.addWidget(s_h, 0, 0)
        cgl.addWidget(d_h, 0, 1)
        cgl.addWidget(s_m, 1, 0)
        cgl.addWidget(d_m, 1, 1)
        lay.addWidget(cmp_card)

        self._wc_all_chk = QCheckBox(tr(lang, "wc_col_do_all"), self)

        hov_bg = "#EDF5FC" if rmode == "light" else "#2C3540"
        hov_bdr = "#99C5EA" if rmode == "light" else "#4CC2FF"
        fg_col = "#1A1A1A" if rmode == "light" else "#F3F3F3"
        mut_col = "#5F5F5F" if rmode == "light" else "#B0B0B0"
        tile_css = (
            f"QPushButton {{ text-align: left; padding: 8px 12px; border: 1px solid transparent; "
            f"border-radius: 4px; background: transparent; color: {fg_col}; }}"
            f"QPushButton:hover {{ background: {hov_bg}; border-color: {hov_bdr}; }}"
        )

        def _make_tile(icon_idx: int, title_txt: str, sub_txt: str, on_click) -> QPushButton:
            btn = QPushButton(f"{title_txt}\n{sub_txt}", self)
            btn.setIcon(load_qt_icon(icon_idx))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setMinimumHeight(46)
            btn.setStyleSheet(tile_css)
            btn.clicked.connect(on_click)
            _ = mut_col
            return btn

        def _on_diff() -> None:
            if self._wc_all_chk.isChecked():
                self._choose("overwrite_if_different", True)
            else:
                self._overwrite_if_diff()

        lay.addWidget(
            _make_tile(
                27,
                tr(lang, "wc_col_rep"),
                tr(lang, "wc_col_rep_sub"),
                lambda: self._choose("overwrite", self._wc_all_chk.isChecked()),
            )
        )
        lay.addWidget(_make_tile(27, tr(lang, "wc_col_diff"), tr(lang, "wc_col_diff_sub"), _on_diff))
        lay.addWidget(
            _make_tile(
                20,
                tr(lang, "wc_col_ren"),
                tr(lang, "wc_col_ren_sub"),
                lambda: self._choose("rename_new", self._wc_all_chk.isChecked()),
            )
        )
        lay.addWidget(
            _make_tile(
                19,
                tr(lang, "wc_col_skip"),
                tr(lang, "wc_col_skip_sub"),
                lambda: self._choose("skip", self._wc_all_chk.isChecked()),
            )
        )

        lay.addStretch(1)

        foot = QHBoxLayout()
        foot.setSpacing(6)
        foot.addWidget(self._wc_all_chk, 1)

        b_res = QPushButton(tr(lang, "resume_once"), self)
        b_res.clicked.connect(lambda: self._choose("resume", self._wc_all_chk.isChecked()))
        b_cust = QPushButton(tr(lang, "wc_col_custom"), self)
        b_cust.clicked.connect(self._custom_rename)
        b_can = QPushButton(tr(lang, "btn_cancel"), self)
        b_can.clicked.connect(lambda: self._choose("cancel", False))

        foot.addWidget(b_res)
        foot.addWidget(b_cust)
        foot.addWidget(b_can)
        lay.addLayout(foot)

    def _choose(self, action: str, always: bool) -> None:
        self.decision = CollisionDecision(action=action, always=always)  # type: ignore[arg-type]
        self.accept()

    def _overwrite_if_diff(self) -> None:
        try:
            s_st = self.item.source.stat()
            d_st = self.dest.stat()
            same_sz = s_st.st_size == d_st.st_size
            dt = abs(s_st.st_mtime - d_st.st_mtime)
            same_mt = dt <= 2.01 or (self._cfg.ignore_fat_dst_shift and abs(dt - 3600.0) <= 2.01)
            if same_sz and same_mt:
                self._choose("skip", False)
                return
        except OSError:
            pass
        self._choose("overwrite", False)

    def _custom_rename(self) -> None:
        dlg = CustomRenameDialog(self, self.dest.name, self.lang, config=self._cfg)
        if dlg.exec() and dlg.result_data:
            new_name, rename_old = dlg.result_data
            self.decision = CollisionDecision(
                action="custom_rename",
                always=False,
                custom_dest=self.dest.parent / new_name,
                custom_rename_old=rename_old,
            )
            self.accept()


class CopyErrorDialog(FramelessDialog):
    """Copy error dialog with Force Unlock & Retry for file-in-use errors."""

    def __init__(
        self,
        parent: QWidget | None,
        item: CopyItem,
        action_name: str,
        error_text: str,
        lang: str = "English",
        config: AppConfig | None = None,
    ) -> None:
        super().__init__(parent)
        cfg = config or AppConfig()
        self._cfg = cfg
        self.lang = lang
        self.item = item
        self.decision = ErrorDecision(action="cancel", always=False)
        in_use = is_file_in_use_error(error_text)

        lay, _, _ = self._init_frameless_shell(
            f"{APP_NAME}{tr(lang, 'error_title')}", cfg, resizable=False, show_min_max=False
        )
        self.resize(540, 265 if in_use else 230)

        card = QFrame(self)
        card.setProperty("card", True)
        clay = QVBoxLayout(card)
        clay.setContentsMargins(12, 10, 12, 10)
        clay.setSpacing(6)
        clay.addWidget(QLabel(tr(lang, "error_copy_of")))
        src_lbl = QLabel(str(item.source))
        src_lbl.setWordWrap(True)
        src_lbl.setStyleSheet("font-weight: 700;")
        clay.addWidget(src_lbl)
        clay.addWidget(QLabel(tr(lang, "error_msg")))
        err_lbl = QLabel(error_text)
        err_lbl.setWordWrap(True)
        err_lbl.setProperty("muted", True)
        clay.addWidget(err_lbl)
        lay.addWidget(card)

        if in_use:
            unlock_btn = QPushButton(tr(lang, "unlock_btn"), self)
            unlock_btn.setProperty("role", "warn")
            unlock_btn.clicked.connect(self._force_unlock)
            lay.addWidget(unlock_btn)

        r_items = [
            (tr(lang, "retry_once"), lambda: self._choose("retry", False)),
            (tr(lang, "always_retry"), lambda: self._choose("retry", True)),
        ]
        e_items = [
            (tr(lang, "end_list_once"), lambda: self._choose("end_of_list", False)),
            (tr(lang, "always_end_list"), lambda: self._choose("end_of_list", True)),
        ]
        s_items = [
            (tr(lang, "skip_once"), lambda: self._choose("skip", False)),
            (tr(lang, "always_skip"), lambda: self._choose("skip", True)),
        ]
        brow = QHBoxLayout()
        b_ret = HoverMenuButton(f"{tr(lang, 'retry_once')} ▾", 10, r_items, cfg, self)
        b_ret.setProperty("role", "primary")
        b_ret.clicked.connect(lambda: self._choose("retry", False))
        b_eol = HoverMenuButton(f"{tr(lang, 'end_list_once')} ▾", 13, e_items, cfg, self)
        b_eol.clicked.connect(lambda: self._choose("end_of_list", False))
        b_skp = HoverMenuButton(f"{tr(lang, 'skip_once')} ▾", 19, s_items, cfg, self)
        b_skp.clicked.connect(lambda: self._choose("skip", False))
        b_can = HoverMenuButton(tr(lang, "btn_cancel"), 6, None, cfg, self)
        b_can.setProperty("role", "danger")
        b_can.clicked.connect(lambda: self._choose("cancel", False))
        for b in (b_ret, b_eol, b_skp, b_can):
            brow.addWidget(b)
        lay.addLayout(brow)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

    def _choose(self, action: str, always: bool) -> None:
        self.decision = ErrorDecision(action=action, always=always)  # type: ignore[arg-type]
        self.accept()

    def _force_unlock(self) -> None:
        procs = find_locking_processes(self.item.dest) or find_locking_processes(self.item.source)
        if not procs:
            show_themed_message(self, tr(self.lang, "unlock_title"), tr(self.lang, "unlock_none"), self._cfg)
            return
        user_procs = [p for p in procs if not p[2]]
        prot_procs = [p for p in procs if p[2]]
        lines = [f"• {name} (PID {pid})" for pid, name, _ in user_procs]
        if not user_procs:
            p_lines = "\n".join(f"• {name} (PID {pid})" for pid, name, _ in prot_procs)
            show_themed_message(
                self, tr(self.lang, "unlock_prot_title"), tr(self.lang, "unlock_prot_body", list=p_lines), self._cfg
            )
            return
        ok = show_themed_message(
            self,
            tr(self.lang, "unlock_warn_title"),
            tr(self.lang, "unlock_warn_body", list="\n".join(lines)),
            self._cfg,
            confirm=True,
        )
        if not ok:
            return
        killed, _notes = terminate_user_processes(user_procs)
        if killed > 0:
            self._choose("retry", False)


class MoveConfirmDialog(FramelessDialog):
    """Clear Move safety confirmation dialog."""

    def __init__(
        self,
        parent: QWidget | None,
        sources: list[Path],
        dest_dir: Path,
        cross_drive: bool,
        config: AppConfig,
    ) -> None:
        super().__init__(parent)
        lang = config.language
        self.choice: Literal["cancel", "copy", "move"] = "cancel"
        self.apply_as_default = False

        lay, _, _ = self._init_frameless_shell(tr(lang, "mv_title"), config, resizable=False, show_min_max=False)
        self.resize(480, 235)

        card = QFrame(self)
        card.setProperty("card", True)
        clay = QVBoxLayout(card)
        clay.setContentsMargins(14, 12, 14, 12)
        clay.setSpacing(6)

        src_lbl = sources[0].name if len(sources) == 1 else f"{len(sources)} items"
        hdr = QLabel(tr(lang, "mv_header", src=src_lbl), card)
        hdr.setStyleSheet("font-weight: 700; font-size: 14px;")
        dst_lbl = QLabel(str(dest_dir), card)
        dst_lbl.setWordWrap(True)
        dst_lbl.setProperty("accent", True)
        note = QLabel(tr(lang, "mv_body"), card)
        note.setWordWrap(True)

        self.default_chk = QCheckBox(tr(lang, "mv_default_chk"), card)
        clay.addWidget(hdr)
        clay.addWidget(dst_lbl)
        clay.addWidget(note)
        clay.addWidget(self.default_chk)
        lay.addWidget(card)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        b_can = QPushButton(tr(lang, "btn_cancel"), self)
        b_can.clicked.connect(lambda: self._pick("cancel"))
        b_cpy = QPushButton(tr(lang, "mv_to_copy"), self)
        b_cpy.clicked.connect(lambda: self._pick("copy"))
        b_mov = QPushButton(tr(lang, "mv_confirm"), self)
        b_mov.setProperty("role", "primary")
        b_mov.clicked.connect(lambda: self._pick("move"))
        btns.addStretch(1)
        btns.addWidget(b_can)
        btns.addWidget(b_cpy)
        btns.addWidget(b_mov)
        lay.addLayout(btns)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

    def _pick(self, ch: Literal["cancel", "copy", "move"]) -> None:
        self.choice = ch
        self.apply_as_default = self.default_chk.isChecked()
        self.accept()


class FinishToast(QWidget):
    """Non-blocking 3-second bottom-right notification popup when a transfer finishes."""

    _active_toasts: list["FinishToast"] = []

    def __init__(self, title: str, detail: str, has_errors: bool, config: AppConfig, duration_ms: int = 3000) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)

        pal = get_theme_palette(config.theme_style, config.theme_mode, config.custom_accent_color)
        stripe = pal["danger"] if has_errors else pal["accent"]
        rad = 0 if config.theme_style == "classic" else (16 if config.theme_style == "macos26" else 10)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        card = QFrame(self)
        card.setStyleSheet(
            f"QFrame {{ background-color: {pal['card']}; color: {pal['fg']}; "
            f"border: 1px solid {pal['border']}; border-left: 5px solid {stripe}; border-radius: {rad}px; }}"
        )
        row = QHBoxLayout(card)
        row.setContentsMargins(12, 10, 14, 10)
        row.setSpacing(10)

        pm = load_qt_pixmap("assets/flashcopier_emblem.png", 28)
        if not pm.isNull():
            ic = QLabel(card)
            ic.setPixmap(pm)
            ic.setStyleSheet("border: none; background: transparent;")
            row.addWidget(ic)

        col = QVBoxLayout()
        col.setSpacing(2)
        t_lbl = QLabel(title, card)
        t_lbl.setStyleSheet(f"border: none; background: transparent; font-weight: 700; font-size: 13px; color: {pal['fg']};")
        d_lbl = QLabel(detail, card)
        d_lbl.setStyleSheet(f"border: none; background: transparent; font-size: 12px; color: {pal['fg_muted']};")
        d_lbl.setWordWrap(True)
        col.addWidget(t_lbl)
        col.addWidget(d_lbl)
        row.addLayout(col, 1)
        outer.addWidget(card)

        self.setFixedWidth(340)
        self.adjustSize()
        self._position_bottom_right()
        FinishToast._active_toasts.append(self)

        self._tmr = QTimer(self)
        self._tmr.setSingleShot(True)
        self._tmr.timeout.connect(self.close)
        self._tmr.start(max(600, duration_ms))

    def _position_bottom_right(self) -> None:
        scr = QApplication.primaryScreen()
        if scr is None:
            return
        geo = scr.availableGeometry()
        idx = len(FinishToast._active_toasts)
        x = geo.right() - self.width() - 14
        y = geo.bottom() - self.height() - 14 - (idx * (self.height() + 8))
        self.move(max(geo.left() + 8, x), max(geo.top() + 8, y))

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        self.close()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self in FinishToast._active_toasts:
            FinishToast._active_toasts.remove(self)
        super().closeEvent(event)


class ShutdownCountdownDialog(FramelessDialog):
    def __init__(
        self,
        parent: QWidget | None,
        log_path: Path,
        seconds: int = 15,
        config: AppConfig | None = None,
    ) -> None:
        super().__init__(parent)
        cfg = config or AppConfig()
        self.lang = cfg.language
        self.confirmed = False
        self._rem = max(1, seconds)
        lay, _, _ = self._init_frameless_shell(tr(self.lang, "shutdown_title"), cfg, resizable=False, show_min_max=False)
        self.resize(450, 195)

        card = QFrame(self)
        card.setProperty("card", True)
        clay = QVBoxLayout(card)
        clay.setContentsMargins(12, 10, 12, 10)
        clay.setSpacing(6)
        self.lbl = QLabel(tr(self.lang, "shutdown_msg", n=self._rem))
        self.lbl.setStyleSheet("font-weight: 700; font-size: 14px;")
        clay.addWidget(self.lbl)
        lp = QLabel(tr(self.lang, "shutdown_log_saved", path=str(log_path)))
        lp.setProperty("muted", True)
        lp.setWordWrap(True)
        clay.addWidget(lp)
        lay.addWidget(card)

        btns = QHBoxLayout()
        btns.addStretch(1)
        now_b = QPushButton(tr(self.lang, "shutdown_now"), self)
        now_b.setProperty("role", "danger")
        now_b.clicked.connect(self._go)
        can_b = QPushButton(tr(self.lang, "shutdown_cancel"), self)
        can_b.setProperty("role", "primary")
        can_b.clicked.connect(self.reject)
        btns.addWidget(now_b)
        btns.addWidget(can_b)
        lay.addLayout(btns)

        self._tmr = QTimer(self)
        self._tmr.timeout.connect(self._tick)
        self._tmr.start(1000)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

    def _tick(self) -> None:
        self._rem -= 1
        if self._rem <= 0:
            self._go()
            return
        self.lbl.setText(tr(self.lang, "shutdown_msg", n=self._rem))

    def _go(self) -> None:
        self._tmr.stop()
        self.confirmed = True
        self.accept()


class DiskSpaceDialog(FramelessDialog):
    def __init__(
        self,
        parent: QWidget | None,
        issues: list[DiskSpaceIssue],
        lang: str = "English",
        unit_mode: str = "auto",
        config: AppConfig | None = None,
    ) -> None:
        super().__init__(parent)
        cfg = config or AppConfig()
        self.proceed = False
        lay, _, _ = self._init_frameless_shell(tr(lang, "disk_space_title"), cfg, resizable=False, show_min_max=False)
        self.resize(510, 260)

        lay.addWidget(QLabel(tr(lang, "disk_space_msg")))
        tbl = QTableWidget(len(issues), 4, self)
        tbl.setHorizontalHeaderLabels(
            [tr(lang, "vol_col"), tr(lang, "req_col"), tr(lang, "free_col"), tr(lang, "missing_col")]
        )
        tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for r, iss in enumerate(issues):
            for c, txt in enumerate(
                (
                    iss.volume,
                    format_bytes(iss.required, unit_mode),
                    format_bytes(iss.free, unit_mode),
                    format_bytes(iss.missing, unit_mode),
                )
            ):
                tbl.setItem(r, c, QTableWidgetItem(txt))
        lay.addWidget(tbl)
        lay.addWidget(QLabel(tr(lang, "disk_space_q")))

        btns = QHBoxLayout()
        btns.addStretch(1)
        f_btn = QPushButton(tr(lang, "force_copy"), self)
        f_btn.setProperty("role", "warn")
        f_btn.clicked.connect(self._force)
        c_btn = QPushButton(tr(lang, "btn_cancel"), self)
        c_btn.clicked.connect(self.reject)
        btns.addWidget(f_btn)
        btns.addWidget(c_btn)
        lay.addLayout(btns)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

    def _force(self) -> None:
        self.proceed = True
        self.accept()


class _ThemePreviewCard(QFrame):
    """Clickable mini visual swatch card showing each theme's real architectural soul."""

    def __init__(
        self,
        style_key: ThemeStyle,
        title: str,
        subtitle: str,
        mode: ThemeMode,
        on_select: Callable[[ThemeStyle], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.style_key = style_key
        self._on_select = on_select
        self._selected = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"{title}\n{subtitle}")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(7, 7, 7, 7)
        lay.setSpacing(5)

        self._mini = QFrame(self)
        self._mini.setFixedHeight(48)
        mlay = QVBoxLayout(self._mini)
        mlay.setContentsMargins(0, 0, 0, 0)
        mlay.setSpacing(0)

        self._bar = QFrame(self._mini)
        self._bar.setFixedHeight(14)
        self._body = QFrame(self._mini)
        bl = QVBoxLayout(self._body)
        bl.setContentsMargins(6, 6, 6, 6)
        bl.setSpacing(4)
        self._prog = QFrame(self._body)
        self._prog.setFixedHeight(8)
        bl.addWidget(self._prog)
        bl.addStretch(1)

        mlay.addWidget(self._bar)
        mlay.addWidget(self._body, 1)
        lay.addWidget(self._mini)

        self._lbl = QLabel(title, self)
        self._lbl.setStyleSheet("font-weight: 700; font-size: 11px; background: transparent; border: none;")
        self._lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._lbl)

        self.refresh_swatch(mode)

    def refresh_swatch(self, mode: ThemeMode, custom_accent: str = "") -> None:
        pal = get_theme_palette(self.style_key, mode, custom_accent)
        rmode = resolve_theme_mode(mode)
        norm_acc = normalize_hex_color(custom_accent)
        if self.style_key == "classic":
            if norm_acc:
                c1 = shade_hex_color(norm_acc, 0.72 if rmode == "dark" else 0.85)
                c2 = shade_hex_color(norm_acc, 1.15 if rmode == "dark" else 1.45)
                bar_bg = f"qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 {c1},stop:1 {c2})"
            else:
                bar_bg = (
                    "qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #0A246A,stop:1 #A6CAF0)"
                    if rmode == "light"
                    else "qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #162B4D,stop:1 #3A5F96)"
                )
            prog_bg = pal["accent"]
            rad = 0
            prog_rad = 0
        elif self.style_key == "macos26":
            bar_bg = "#EBECEF" if rmode == "light" else "#282A2E"
            prog_bg = pal["accent"]
            rad = 8
            prog_rad = 4
        elif self.style_key == "win_copy":
            bar_bg = "#FFFFFF" if rmode == "light" else "#191919"
            prog_bg = pal["accent"]
            rad = 3
            prog_rad = 0
        elif self.style_key == "system_win":
            bar_bg = pal["accent"] if rmode == "light" else (shade_hex_color(norm_acc, 0.82) if norm_acc else "#005A9E")
            prog_bg = pal["accent"]
            rad = 4
            prog_rad = 2
        else:
            bar_bg = (
                (norm_acc if rmode == "light" else shade_hex_color(norm_acc, 0.85))
                if norm_acc
                else ("#0067B8" if rmode == "light" else "#0B6CB0")
            )
            prog_bg = f"qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 {pal['green']},stop:1 {pal['accent']})"
            rad = 5
            prog_rad = 4
        self._mini.setStyleSheet(
            f"QFrame {{ background: {pal['bg']}; border: 1px solid {pal['border']}; border-radius: {rad}px; }}"
        )
        self._bar.setStyleSheet(
            f"QFrame {{ background: {bar_bg}; border: none; border-top-left-radius: {rad}px; border-top-right-radius: {rad}px; }}"
        )
        self._body.setStyleSheet("QFrame { background: transparent; border: none; }")
        self._prog.setStyleSheet(
            f"QFrame {{ background: {prog_bg}; border: none; border-radius: {prog_rad}px; }}"
        )
        self._apply_border(pal["accent"], pal["border"], pal["card"])

    def set_selected(self, sel: bool, mode: ThemeMode, custom_accent: str = "") -> None:
        self._selected = sel
        pal = get_theme_palette(self.style_key, mode, custom_accent)
        self._apply_border(pal["accent"], pal["border"], pal["card"])

    def _apply_border(self, accent: str, border: str, card: str) -> None:
        if self._selected:
            self.setStyleSheet(f"_ThemePreviewCard {{ background: {card}; border: 2px solid {accent}; border-radius: 8px; }}")
        else:
            self.setStyleSheet(
                f"_ThemePreviewCard {{ background: {card}; border: 1px solid {border}; border-radius: 8px; }}"
                f"_ThemePreviewCard:hover {{ border: 2px solid {accent}; }}"
            )

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self._on_select(self.style_key)


ACCENT_PRESETS: list[tuple[str, str]] = [
    ("#0067B8", "Ocean Blue"),
    ("#4F46E5", "Indigo"),
    ("#0D9488", "Teal"),
    ("#16A34A", "Emerald"),
    ("#D97706", "Amber"),
    ("#7C3AED", "Purple"),
    ("#E11D48", "Crimson"),
]


class ConfigPanel(QWidget):
    """Fully localized 4-tab Configuration panel with live theme, accent & language switching."""

    def __init__(
        self,
        config: AppConfig,
        on_apply: Callable[[], None] | None = None,
        show_apply_button: bool = False,
        parent: QWidget | None = None,
        corner_widget_factory: Callable[[], QWidget] | None = None,
        on_live_preview: Callable[[], None] | None = None,
        has_active_transfers_fn: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(parent)
        self.config_obj = config
        self.on_apply = on_apply
        self._show_apply_button = show_apply_button
        self._corner_widget_factory = corner_widget_factory
        self._on_live_preview = on_live_preview
        self._has_active_transfers_fn = has_active_transfers_fn
        self._selected_style: ThemeStyle = config.theme_style
        self._custom_accent: str = normalize_hex_color(config.custom_accent_color)

        self._outer_lay = QVBoxLayout(self)
        self._outer_lay.setContentsMargins(0, 0, 0, 0)
        self._outer_lay.setSpacing(8)
        self.rebuild_ui()

    def rebuild_ui(self) -> None:
        cur_tab = self.tabs.currentIndex() if hasattr(self, "tabs") and self.tabs is not None else 0
        while self._outer_lay.count():
            item = self._outer_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                sub = item.layout()
                while sub.count():
                    si = sub.takeAt(0)
                    if si.widget():
                        si.widget().deleteLater()

        self.lang = self.config_obj.language
        self._selected_style = self.config_obj.theme_style
        self._custom_accent = normalize_hex_color(self.config_obj.custom_accent_color)
        self.tabs = QTabWidget(self)
        if self._corner_widget_factory is not None:
            self.tabs.setCornerWidget(self._corner_widget_factory(), Qt.Corner.TopRightCorner)
        self._outer_lay.addWidget(self.tabs, 1)

        self._build_general_tab()
        self._build_appearance_tab()
        self._build_behavior_tab()
        self._build_advanced_tab()
        if 0 <= cur_tab < self.tabs.count():
            self.tabs.setCurrentIndex(cur_tab)

        if self._show_apply_button:
            row = QHBoxLayout()
            row.addStretch(1)
            b_app = QPushButton(tr(self.lang, "save_settings"), self)
            b_app.setProperty("role", "primary")
            b_app.clicked.connect(self.apply_settings)
            row.addWidget(b_app)
            self._outer_lay.addLayout(row)

    @staticmethod
    def _wrap_scroll(inner: QWidget) -> QScrollArea:
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.Shape.NoFrame)
        sc.setAutoFillBackground(False)
        sc.viewport().setAutoFillBackground(False)
        sc.viewport().setStyleSheet("background: transparent;")
        inner.setAutoFillBackground(False)
        inner.setStyleSheet("background: transparent;")
        sc.setWidget(inner)
        return sc

    def _build_general_tab(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        c = self.config_obj
        L = self.lang

        gb_lang = QGroupBox(tr(L, "cfg_lang"), w)
        ll = QVBoxLayout(gb_lang)
        self.lang_cb = QComboBox(gb_lang)
        self.lang_cb.addItems(list(TRANSLATIONS.keys()))
        self.lang_cb.setCurrentText(c.language)
        ll.addWidget(self.lang_cb)
        lay.addWidget(gb_lang)

        gb_start = QGroupBox(tr(L, "cfg_startup"), w)
        sl = QVBoxLayout(gb_start)
        self.start_win_chk = QCheckBox(tr(L, "cfg_start_win"), gb_start)
        self.start_win_chk.setChecked(c.start_with_windows)
        self.act_start_chk = QCheckBox(tr(L, "cfg_act_start"), gb_start)
        self.act_start_chk.setChecked(c.activate_on_start)
        tray_note = QLabel(tr(L, "cfg_tray_tip"), gb_start)
        tray_note.setProperty("muted", True)
        tray_note.setWordWrap(True)
        sl.addWidget(self.start_win_chk)
        sl.addWidget(self.act_start_chk)
        sl.addWidget(tray_note)
        lay.addWidget(gb_start)

        gb_help = QGroupBox(tr(L, "cfg_doc_privacy"), w)
        hl = QHBoxLayout(gb_help)
        h_lbl = QLabel(tr(L, "cfg_privacy_note"), gb_help)
        h_lbl.setProperty("muted", True)
        h_lbl.setWordWrap(True)
        b_help = QPushButton(tr(L, "cfg_open_help"), gb_help)
        b_help.clicked.connect(open_help_page)
        hl.addWidget(h_lbl, 1)
        hl.addWidget(b_help)
        lay.addWidget(gb_help)

        gb_upd = QGroupBox(tr(L, "cfg_updates_gb"), w)
        ul = QHBoxLayout(gb_upd)
        self.auto_update_chk = QCheckBox(tr(L, "cfg_auto_update"), gb_upd)
        self.auto_update_chk.setChecked(c.auto_check_updates)
        b_upd = QPushButton(tr(L, "cfg_check_updates"), gb_upd)
        b_upd.clicked.connect(self._on_check_updates_clicked)
        ul.addWidget(self.auto_update_chk, 1)
        ul.addWidget(b_upd)
        lay.addWidget(gb_upd)

        lay.addStretch(1)
        self.tabs.addTab(self._wrap_scroll(w), tr(L, "cfg_tab_general"))

    def _on_check_updates_clicked(self) -> None:
        dlg = UpdateCheckDialog(
            self,
            self.config_obj,
            has_active_transfers_fn=self._has_active_transfers_fn,
        )
        dlg.exec()

    def _build_appearance_tab(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        c = self.config_obj
        L = self.lang

        gb_theme = QGroupBox(tr(L, "cfg_theme_gb"), w)
        tl = QVBoxLayout(gb_theme)

        cards_row = QHBoxLayout()
        cards_row.setSpacing(6)
        self._theme_cards: dict[ThemeStyle, _ThemePreviewCard] = {}
        theme_defs: list[tuple[ThemeStyle, str, str]] = [
            ("system_win", tr(L, "theme_sys"), "Native Windows titlebar & accent"),
            ("win_copy", tr(L, "theme_win_copy"), "Windows Explorer Copy mimic + live speed graph"),
            ("classic", tr(L, "theme_classic"), "0px square corners & 3D bevels"),
            ("win11", tr(L, "theme_win11"), "Deep blue active topbar & underline tabs"),
            ("macos26", tr(L, "theme_mac"), "Frosted glass, traffic-light dots & pills"),
        ]
        for key, title, sub in theme_defs:
            card = _ThemePreviewCard(key, title, sub, c.theme_mode, self._on_theme_card_clicked, gb_theme)
            card.refresh_swatch(c.theme_mode, self._custom_accent)
            card.set_selected(key == c.theme_style, c.theme_mode, self._custom_accent)
            self._theme_cards[key] = card
            cards_row.addWidget(card, 1)
        tl.addLayout(cards_row)

        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel(tr(L, "cfg_color_mode"), gb_theme))
        self._mode_map: list[tuple[ThemeMode, str]] = [
            ("system", tr(L, "mode_sys")),
            ("light", tr(L, "mode_light")),
            ("dark", tr(L, "mode_dark")),
        ]
        self.mode_cb = QComboBox(gb_theme)
        self.mode_cb.addItems([x[1] for x in self._mode_map])
        self.mode_cb.setCurrentText(dict(self._mode_map).get(c.theme_mode, self._mode_map[0][1]))
        self.mode_cb.currentIndexChanged.connect(self._on_mode_changed)
        mode_row.addWidget(self.mode_cb, 1)
        tl.addLayout(mode_row)
        lay.addWidget(gb_theme)

        gb_win = QGroupBox(tr(L, "cfg_win_notif"), w)
        gl = QGridLayout(gb_win)
        self.compact_chk = QCheckBox(tr(L, "cfg_start_compact"), gb_win)
        self.compact_chk.setChecked(c.start_compact)
        self.toast_chk = QCheckBox(tr(L, "cfg_show_toast"), gb_win)
        self.toast_chk.setChecked(c.show_finish_toast)
        self.topmost_def_chk = QCheckBox(tr(L, "cfg_topmost_def"), gb_win)
        self.topmost_def_chk.setChecked(c.always_on_top)
        self.start_min_chk = QCheckBox(tr(L, "cfg_start_min"), gb_win)
        self.start_min_chk.setChecked(c.start_minimized)
        self.save_pos_chk = QCheckBox(tr(L, "cfg_save_pos"), gb_win)
        self.save_pos_chk.setChecked(c.save_position)
        self.save_sz_chk = QCheckBox(tr(L, "cfg_save_sz"), gb_win)
        self.save_sz_chk.setChecked(c.save_size)

        gl.addWidget(self.compact_chk, 0, 0)
        gl.addWidget(self.toast_chk, 0, 1)
        gl.addWidget(self.topmost_def_chk, 1, 0)
        gl.addWidget(self.start_min_chk, 1, 1)
        gl.addWidget(self.save_pos_chk, 2, 0)
        gl.addWidget(self.save_sz_chk, 2, 1)

        self._unit_map: list[tuple[SizeUnitMode, str]] = [
            ("auto", "Auto"),
            ("bytes", "Bytes"),
            ("kb", "KB"),
            ("mb", "MB"),
            ("gb", "GB"),
        ]
        self.unit_cb = QComboBox(gb_win)
        self.unit_cb.addItems([x[1] for x in self._unit_map])
        self.unit_cb.setCurrentText(dict(self._unit_map).get(c.size_unit, "Auto"))
        u_row = QHBoxLayout()
        u_row.addWidget(QLabel(tr(L, "cfg_size_unit"), gb_win))
        u_row.addWidget(self.unit_cb, 1)
        gl.addLayout(u_row, 3, 0, 1, 2)
        lay.addWidget(gb_win)

        gb_pb = QGroupBox(tr(L, "cfg_pb_colors"), w)
        pl = QVBoxLayout(gb_pb)
        self._p_fg1, self._p_fg2 = c.progress_fg_color1, c.progress_fg_color2
        self.preview_pb = QtProgressBar(c, gb_pb)
        self.preview_pb.set_progress(64, 100, tr(L, "remaining", eta="00:00:12"))
        pl.addWidget(self.preview_pb)
        c_row = QHBoxLayout()
        b_c1 = QPushButton(tr(L, "cfg_grad_start"), gb_pb)
        b_c1.clicked.connect(lambda: self._pick_col(1))
        b_c2 = QPushButton(tr(L, "cfg_grad_end"), gb_pb)
        b_c2.clicked.connect(lambda: self._pick_col(2))
        b_rst = QPushButton(tr(L, "cfg_reset_def"), gb_pb)
        b_rst.clicked.connect(self._reset_pb_cols)
        c_row.addWidget(b_c1)
        c_row.addWidget(b_c2)
        c_row.addWidget(b_rst)
        pl.addLayout(c_row)
        lay.addWidget(gb_pb)

        gb_acc = QGroupBox(tr(L, "cfg_accent_gb"), w)
        al = QHBoxLayout(gb_acc)
        al.setSpacing(7)
        self._acc_auto_btn = QPushButton(tr(L, "cfg_accent_auto"), gb_acc)
        self._acc_auto_btn.clicked.connect(lambda: self._set_custom_accent(""))
        al.addWidget(self._acc_auto_btn)

        self._acc_swatch_btns: dict[str, QPushButton] = {}
        for hex_col, tip_name in ACCENT_PRESETS:
            sb = QPushButton("", gb_acc)
            sb.setFixedSize(28, 28)
            sb.setCursor(Qt.CursorShape.PointingHandCursor)
            sb.setToolTip(f"{tip_name} ({hex_col})")
            sb.clicked.connect(lambda _chk=False, hc=hex_col: self._set_custom_accent(hc))
            self._acc_swatch_btns[hex_col] = sb
            al.addWidget(sb)

        self._acc_custom_btn = QPushButton(tr(L, "cfg_accent_custom"), gb_acc)
        self._acc_custom_btn.clicked.connect(self._pick_custom_accent)
        al.addWidget(self._acc_custom_btn)
        al.addStretch(1)
        self._refresh_accent_buttons()
        lay.addWidget(gb_acc)

        lay.addStretch(1)
        self.tabs.addTab(self._wrap_scroll(w), tr(L, "cfg_tab_appearance"))

    def _current_mode(self) -> ThemeMode:
        return {v: k for k, v in self._mode_map}.get(self.mode_cb.currentText(), "system")  # type: ignore[return-value]

    def _refresh_accent_buttons(self) -> None:
        cur = self._custom_accent.upper()
        self._acc_auto_btn.setProperty("role", "primary" if not cur else "")
        self._acc_auto_btn.style().unpolish(self._acc_auto_btn)
        self._acc_auto_btn.style().polish(self._acc_auto_btn)

        preset_keys = {k.upper() for k in self._acc_swatch_btns}
        for hex_col, btn in self._acc_swatch_btns.items():
            sel = cur == hex_col.upper()
            fg = accent_fg_for_hex(hex_col)
            ring = "#FFFFFF" if fg == "#FFFFFF" else "#0B1219"
            bdr = f"2px solid {ring}" if sel else "1px solid rgba(128,128,128,0.45)"
            btn.setText("✓" if sel else "")
            btn.setStyleSheet(
                f"QPushButton {{ background-color: {hex_col}; color: {fg}; border: {bdr}; "
                f"border-radius: 14px; padding: 0px; min-height: 26px; max-height: 28px; font-weight: 800; font-size: 13px; }}"
                f"QPushButton:hover {{ border: 2px solid {fg}; }}"
            )

        is_free_custom = bool(cur) and cur not in preset_keys
        if is_free_custom:
            fg = accent_fg_for_hex(cur)
            self._acc_custom_btn.setText(f"✓ {cur}")
            self._acc_custom_btn.setStyleSheet(
                f"QPushButton {{ background-color: {cur}; color: {fg}; border: 1px solid {shade_hex_color(cur, 0.85)}; font-weight: 700; }}"
            )
        else:
            self._acc_custom_btn.setText(tr(self.lang, "cfg_accent_custom"))
            self._acc_custom_btn.setStyleSheet("")

    def _emit_live_preview(self) -> None:
        c = self.config_obj
        c.theme_style = self._selected_style
        c.theme_mode = self._current_mode()
        c.custom_accent_color = self._custom_accent
        c.progress_fg_color1 = self._p_fg1
        c.progress_fg_color2 = self._p_fg2
        self.preview_pb.apply_config(c)
        if self._on_live_preview is not None:
            self._on_live_preview()

    def _set_custom_accent(self, hex_col: str) -> None:
        self._custom_accent = normalize_hex_color(hex_col)
        mode = self._current_mode()
        for k, card in self._theme_cards.items():
            card.refresh_swatch(mode, self._custom_accent)
            card.set_selected(k == self._selected_style, mode, self._custom_accent)
        self._refresh_accent_buttons()
        self._emit_live_preview()

    def _pick_custom_accent(self) -> None:
        seed = self._custom_accent or get_theme_palette(self._selected_style, self._current_mode())["accent"]
        col = QColorDialog.getColor(QColor(seed), self, tr(self.lang, "cfg_accent_gb"))
        if col.isValid():
            self._set_custom_accent(col.name())

    def _on_theme_card_clicked(self, key: ThemeStyle) -> None:
        self._selected_style = key
        mode = self._current_mode()
        for k, card in self._theme_cards.items():
            card.set_selected(k == key, mode, self._custom_accent)
        self._emit_live_preview()

    def _on_mode_changed(self) -> None:
        mode = self._current_mode()
        for k, card in self._theme_cards.items():
            card.refresh_swatch(mode, self._custom_accent)
            card.set_selected(k == self._selected_style, mode, self._custom_accent)
        self._emit_live_preview()

    def _pick_col(self, slot: int) -> None:
        cur = QColor(self._p_fg1 if slot == 1 else self._p_fg2)
        col = QColorDialog.getColor(cur, self, tr(self.lang, "cfg_pb_colors"))
        if col.isValid():
            if slot == 1:
                self._p_fg1 = col.name()
                self.config_obj.progress_fg_color1 = self._p_fg1
            else:
                self._p_fg2 = col.name()
                self.config_obj.progress_fg_color2 = self._p_fg2
            self.preview_pb.apply_config(self.config_obj)

    def _reset_pb_cols(self) -> None:
        self._p_fg1, self._p_fg2 = "#FF0000", "#0000FF"
        self.config_obj.progress_fg_color1 = self._p_fg1
        self.config_obj.progress_fg_color2 = self._p_fg2
        self.preview_pb.apply_config(self.config_obj)

    def _build_behavior_tab(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        c = self.config_obj
        L = self.lang

        gb_q = QGroupBox(tr(L, "cfg_multi_gb"), w)
        ql = QVBoxLayout(gb_q)
        self.tabbed_chk = QCheckBox(tr(L, "cfg_tabbed_chk"), gb_q)
        self.tabbed_chk.setChecked(c.tabbed_multi_copy)
        ql.addWidget(self.tabbed_chk)

        self._cl_map: list[tuple[CLHandlingMode, str]] = [
            ("never", tr(L, "cl_never")),
            ("always", tr(L, "cl_always")),
            ("same_src", tr(L, "cl_same_src")),
            ("same_dest", tr(L, "cl_same_dest")),
            ("same_both", tr(L, "cl_same_both")),
            ("same_either", tr(L, "cl_same_either")),
        ]
        self.cl_cb = QComboBox(gb_q)
        self.cl_cb.addItems([x[1] for x in self._cl_map])
        self.cl_cb.setCurrentText(dict(self._cl_map).get(c.cl_handling_mode, self._cl_map[0][1]))
        self.cl_conf = QCheckBox(tr(L, "cfg_cl_conf"), gb_q)
        self.cl_conf.setChecked(c.cl_handling_confirm)
        ql.addWidget(self.cl_cb)
        ql.addWidget(self.cl_conf)
        lay.addWidget(gb_q)

        gb_mv = QGroupBox(tr(L, "cfg_mv_gb"), w)
        ml = QVBoxLayout(gb_mv)
        self._mv_map: list[tuple[MoveConfirmMode, str]] = [
            ("cross_drive", tr(L, "mv_opt_cross")),
            ("always", tr(L, "mv_opt_always")),
            ("never", tr(L, "mv_opt_never")),
        ]
        self.mv_cb = QComboBox(gb_mv)
        self.mv_cb.addItems([x[1] for x in self._mv_map])
        self.mv_cb.setCurrentText(dict(self._mv_map).get(c.move_confirm_mode, self._mv_map[0][1]))
        ml.addWidget(self.mv_cb)
        lay.addWidget(gb_mv)

        gb_bad = QGroupBox(tr(L, "cfg_bad_gb"), w)
        bl = QGridLayout(gb_bad)
        self.bad_retries_spin = QSpinBox(gb_bad)
        self.bad_retries_spin.setRange(1, 10)
        self.bad_retries_spin.setValue(max(1, min(10, c.bad_disk_retries)))
        self._bad_act_map: list[tuple[BadDiskAction, str]] = [
            ("zero_fill", tr(L, "bad_opt_zero")),
            ("skip", tr(L, "bad_opt_skip")),
        ]
        self.bad_act_cb = QComboBox(gb_bad)
        self.bad_act_cb.addItems([x[1] for x in self._bad_act_map])
        self.bad_act_cb.setCurrentText(dict(self._bad_act_map).get(c.bad_disk_action, self._bad_act_map[0][1]))
        bad_note = QLabel(tr(L, "cfg_bad_note"), gb_bad)
        bad_note.setProperty("muted", True)
        bad_note.setWordWrap(True)
        bl.addWidget(QLabel(tr(L, "cfg_bad_retries"), gb_bad), 0, 0)
        bl.addWidget(self.bad_retries_spin, 0, 1)
        bl.addWidget(QLabel(tr(L, "cfg_bad_action"), gb_bad), 1, 0)
        bl.addWidget(self.bad_act_cb, 1, 1)
        bl.addWidget(bad_note, 2, 0, 1, 2)
        lay.addWidget(gb_bad)

        gb_file = QGroupBox(tr(L, "cfg_file_gb"), w)
        fl = QGridLayout(gb_file)
        self.fat_chk = QCheckBox(tr(L, "cfg_fat_chk"), gb_file)
        self.fat_chk.setChecked(c.ignore_fat_dst_shift)
        self.attr_chk = QCheckBox(tr(L, "cfg_attr_chk"), gb_file)
        self.attr_chk.setChecked(c.preserve_attributes_on_copy or c.preserve_attributes_on_move)
        self.ts_chk = QCheckBox(tr(L, "cfg_ts_chk"), gb_file)
        self.ts_chk.setChecked(c.preserve_timestamps)
        self.del_unfin = QCheckBox(tr(L, "cfg_del_unfin"), gb_file)
        self.del_unfin.setChecked(c.delete_unfinished_copies)
        self.ren_old = QLineEdit(c.rename_old_pattern, gb_file)
        self.ren_new = QLineEdit(c.rename_new_pattern, gb_file)
        self.auto_log_chk = QCheckBox(tr(L, "cfg_auto_log"), gb_file)
        self.auto_log_chk.setChecked(c.error_log_auto_save)
        self.log_name_edit = QLineEdit(c.error_log_file_name, gb_file)

        fl.addWidget(self.fat_chk, 0, 0, 1, 2)
        fl.addWidget(self.attr_chk, 1, 0)
        fl.addWidget(self.ts_chk, 1, 1)
        fl.addWidget(self.del_unfin, 2, 0, 1, 2)
        fl.addWidget(QLabel(tr(L, "cfg_ren_old"), gb_file), 3, 0)
        fl.addWidget(self.ren_old, 3, 1)
        fl.addWidget(QLabel(tr(L, "cfg_ren_new"), gb_file), 4, 0)
        fl.addWidget(self.ren_new, 4, 1)
        fl.addWidget(self.auto_log_chk, 5, 0)
        fl.addWidget(self.log_name_edit, 5, 1)
        lay.addWidget(gb_file)

        lay.addStretch(1)
        self.tabs.addTab(self._wrap_scroll(w), tr(L, "cfg_tab_behavior"))

    def _build_advanced_tab(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        c = self.config_obj
        L = self.lang

        gb_perf = QGroupBox(tr(L, "cfg_perf_gb"), w)
        gl = QGridLayout(gb_perf)

        self._prio_map: list[tuple[PriorityMode, str]] = [
            ("idle", tr(L, "prio_idle")),
            ("normal", tr(L, "prio_normal")),
            ("high", tr(L, "prio_high")),
        ]
        self.prio_cb = QComboBox(gb_perf)
        self.prio_cb.addItems([x[1] for x in self._prio_map])
        self.prio_cb.setCurrentText(dict(self._prio_map).get(c.process_priority, tr(L, "prio_normal")))

        self._buf_presets: list[tuple[int, str]] = [
            (4 * 1024 * 1024, tr(L, "buf_auto")),
            (256 * 1024, tr(L, "buf_256k")),
            (1024 * 1024, tr(L, "buf_1m")),
            (8 * 1024 * 1024, tr(L, "buf_8m")),
            (16 * 1024 * 1024, tr(L, "buf_16m")),
        ]
        self.buf_cb = QComboBox(gb_perf)
        self.buf_cb.addItems([x[1] for x in self._buf_presets])
        cur_buf_idx = 0
        for i, (sz, _lbl) in enumerate(self._buf_presets):
            if sz == c.copy_buffer_size:
                cur_buf_idx = i
                break
        self.buf_cb.setCurrentIndex(cur_buf_idx)

        self.max_ret_spin = QSpinBox(gb_perf)
        self.max_ret_spin.setRange(1, 10)
        self.max_ret_spin.setValue(max(1, min(10, c.max_error_retries)))
        self.max_ret_warn = QLabel(tr(L, "cfg_max_ret_warn"), gb_perf)
        self.max_ret_warn.setStyleSheet("color: #D97706; font-size: 11px;")
        self.max_ret_warn.setVisible(self.max_ret_spin.value() > 5)
        self.max_ret_spin.valueChanged.connect(lambda v: self.max_ret_warn.setVisible(v > 5))

        self.retry_spin = QSpinBox(gb_perf)
        self.retry_spin.setRange(0, 60000)
        self.retry_spin.setValue(c.copy_error_retry_interval_ms)

        self.ui_spin = QSpinBox(gb_perf)
        self.ui_spin.setRange(10, 2000)
        self.ui_spin.setValue(max(10, min(2000, c.ui_update_interval_ms)))
        ui_hint = QLabel(tr(L, "cfg_ui_hint"), gb_perf)
        ui_hint.setProperty("muted", True)

        self.free_chk = QCheckBox(tr(L, "cfg_free_chk"), gb_perf)
        self.free_chk.setChecked(c.fast_free_space_check)
        self.no_age_chk = QCheckBox(tr(L, "cfg_no_age"), gb_perf)
        self.no_age_chk.setChecked(c.resume_no_age_verification)

        gl.addWidget(QLabel(tr(L, "cfg_prio"), gb_perf), 0, 0)
        gl.addWidget(self.prio_cb, 0, 1)
        gl.addWidget(QLabel(tr(L, "cfg_buf"), gb_perf), 1, 0)
        gl.addWidget(self.buf_cb, 1, 1)
        gl.addWidget(QLabel(tr(L, "cfg_max_ret"), gb_perf), 2, 0)
        gl.addWidget(self.max_ret_spin, 2, 1)
        gl.addWidget(self.max_ret_warn, 3, 0, 1, 2)
        gl.addWidget(QLabel(tr(L, "cfg_ret_delay"), gb_perf), 4, 0)
        gl.addWidget(self.retry_spin, 4, 1)
        gl.addWidget(QLabel(tr(L, "cfg_ui_ms"), gb_perf), 5, 0)
        gl.addWidget(self.ui_spin, 5, 1)
        gl.addWidget(ui_hint, 6, 0, 1, 2)
        gl.addWidget(self.free_chk, 7, 0)
        gl.addWidget(self.no_age_chk, 7, 1)
        lay.addWidget(gb_perf)

        gb_proc = QGroupBox(tr(L, "cfg_proc_gb"), w)
        pl = QVBoxLayout(gb_proc)
        self.proc_list = QListWidget(gb_proc)
        self.proc_list.setMaximumHeight(90)
        for p in c.handled_processes:
            self.proc_list.addItem(p)
        pl.addWidget(self.proc_list)
        prow = QHBoxLayout()
        self.proc_in = QLineEdit(gb_proc)
        self.proc_in.setPlaceholderText("explorer.exe")
        b_add = QPushButton(tr(L, "cfg_add"), gb_proc)
        b_add.clicked.connect(self._add_proc)
        b_del = QPushButton(tr(L, "cfg_remove"), gb_proc)
        b_del.clicked.connect(self._del_proc)
        prow.addWidget(self.proc_in, 1)
        prow.addWidget(b_add)
        prow.addWidget(b_del)
        pl.addLayout(prow)
        lay.addWidget(gb_proc)

        lay.addStretch(1)
        self.tabs.addTab(self._wrap_scroll(w), tr(L, "cfg_tab_advanced"))

    def _add_proc(self) -> None:
        txt = self.proc_in.text().strip()
        if txt:
            self.proc_list.addItem(txt)
            self.proc_in.clear()

    def _del_proc(self) -> None:
        for it in self.proc_list.selectedItems():
            self.proc_list.takeItem(self.proc_list.row(it))

    def apply_settings(self) -> bool:
        """Persist settings and apply theme & language LIVE without restart."""
        c = self.config_obj
        old_lang = c.language
        c.language = self.lang_cb.currentText()
        c.start_with_windows = self.start_win_chk.isChecked()
        c.activate_on_start = self.act_start_chk.isChecked()
        c.auto_check_updates = self.auto_update_chk.isChecked()
        set_start_with_windows(c.start_with_windows)

        c.theme_style = self._selected_style
        c.theme_mode = {v: k for k, v in self._mode_map}.get(self.mode_cb.currentText(), "system")  # type: ignore[assignment]
        c.show_tray_icon = True
        c.minimize_to_tray = True
        c.start_compact = self.compact_chk.isChecked()
        c.show_finish_toast = self.toast_chk.isChecked()
        c.always_on_top = self.topmost_def_chk.isChecked()
        c.visual_verification_badges = True
        c.start_minimized = self.start_min_chk.isChecked()
        c.save_position = self.save_pos_chk.isChecked()
        c.save_size = self.save_sz_chk.isChecked()
        c.size_unit = {v: k for k, v in self._unit_map}.get(self.unit_cb.currentText(), "auto")  # type: ignore[assignment]
        c.progress_fg_color1 = self._p_fg1
        c.progress_fg_color2 = self._p_fg2
        c.custom_accent_color = self._custom_accent

        c.tabbed_multi_copy = self.tabbed_chk.isChecked()
        c.cl_handling_mode = {v: k for k, v in self._cl_map}.get(self.cl_cb.currentText(), "never")  # type: ignore[assignment]
        c.cl_handling_confirm = self.cl_conf.isChecked()
        c.move_confirm_mode = {v: k for k, v in self._mv_map}.get(self.mv_cb.currentText(), "cross_drive")  # type: ignore[assignment]
        c.bad_disk_retries = self.bad_retries_spin.value()
        c.bad_disk_action = {v: k for k, v in self._bad_act_map}.get(self.bad_act_cb.currentText(), "zero_fill")  # type: ignore[assignment]
        c.ignore_fat_dst_shift = self.fat_chk.isChecked()
        c.preserve_attributes_on_copy = self.attr_chk.isChecked()
        c.preserve_attributes_on_move = self.attr_chk.isChecked()
        c.preserve_timestamps = self.ts_chk.isChecked()
        c.delete_unfinished_copies = self.del_unfin.isChecked()
        c.rename_old_pattern = self.ren_old.text().strip() or "<name>_old_<#>.<ext>"
        c.rename_new_pattern = self.ren_new.text().strip() or "<name> (<#>).<ext>"
        c.error_log_auto_save = self.auto_log_chk.isChecked()
        c.error_log_file_name = self.log_name_edit.text().strip() or "errorlog.txt"

        c.process_priority = {v: k for k, v in self._prio_map}.get(self.prio_cb.currentText(), "normal")  # type: ignore[assignment]
        buf_idx = max(0, min(len(self._buf_presets) - 1, self.buf_cb.currentIndex()))
        c.copy_buffer_size = self._buf_presets[buf_idx][0]
        c.max_error_retries = self.max_ret_spin.value()
        c.copy_error_retry_interval_ms = self.retry_spin.value()
        c.ui_update_interval_ms = self.ui_spin.value()
        c.fast_free_space_check = self.free_chk.isChecked()
        c.resume_no_age_verification = self.no_age_chk.isChecked()
        c.handled_processes = [self.proc_list.item(i).text() for i in range(self.proc_list.count())]

        c.save()
        if c.language != old_lang:
            app = QApplication.instance()
            if isinstance(app, QApplication):
                app.setLayoutDirection(
                    Qt.LayoutDirection.RightToLeft if c.language == "العربية" else Qt.LayoutDirection.LeftToRight
                )
            self.rebuild_ui()
        if self.on_apply:
            self.on_apply()
        return True


class ConfigDialog(FramelessDialog):
    """Standalone Configuration & App Control window (FlashCopier_config) with tab-row Active/Exit controls."""

    def __init__(
        self,
        parent: QWidget | None,
        config: AppConfig,
        on_apply: Callable[[], None] | None = None,
        is_active_fn: Callable[[], bool] | None = None,
        on_toggle_active: Callable[[], bool] | None = None,
        on_exit_app: Callable[[], None] | None = None,
        has_active_transfers_fn: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(parent)
        self.config_obj = config
        self.saved = False
        self._ext_on_apply = on_apply
        self._is_active_fn = is_active_fn
        self._on_toggle_active = on_toggle_active
        self._on_exit_app = on_exit_app
        self._act_btn: QPushButton | None = None
        self._exit_btn: QPushButton | None = None
        self._snapshot_visuals()

        lay, _, self._title_ref = self._init_frameless_shell(
            f"{APP_NAME} {APP_VERSION} — {tr(config.language, 'config')}", config, resizable=True
        )
        self.resize(750, 610)

        self.panel = ConfigPanel(
            config=config,
            on_apply=self._after_panel_apply,
            show_apply_button=False,
            parent=self,
            corner_widget_factory=self._build_tab_corner_controls,
            on_live_preview=self._on_panel_live_preview,
            has_active_transfers_fn=has_active_transfers_fn,
        )
        lay.addWidget(self.panel, 1)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addStretch(1)
        self._b_ok = QPushButton(tr(config.language, "ok"), self)
        self._b_ok.setProperty("role", "primary")
        self._b_ok.clicked.connect(self._on_ok)
        self._b_app = QPushButton(tr(config.language, "apply"), self)
        self._b_app.clicked.connect(self._on_apply)
        self._b_hide = QPushButton(tr(config.language, "hide_to_tray"), self)
        self._b_hide.setIcon(load_qt_icon(7))
        self._b_hide.clicked.connect(self._on_hide_to_tray)
        foot.addWidget(self._b_ok)
        foot.addWidget(self._b_app)
        foot.addWidget(self._b_hide)
        lay.addLayout(foot)
        self.apply_qt_theme(config)

    def _snapshot_visuals(self) -> None:
        c = self.config_obj
        self._vis_snap = (
            c.theme_style,
            c.theme_mode,
            c.custom_accent_color,
            c.progress_fg_color1,
            c.progress_fg_color2,
        )

    def _restore_unsaved_visuals(self) -> None:
        c = self.config_obj
        (
            c.theme_style,
            c.theme_mode,
            c.custom_accent_color,
            c.progress_fg_color1,
            c.progress_fg_color2,
        ) = self._vis_snap
        self.apply_qt_theme(c)
        self.panel._refresh_accent_buttons()

    def _build_tab_corner_controls(self) -> QWidget:
        L = self.config_obj.language
        wrap = QWidget(self)
        row = QHBoxLayout(wrap)
        row.setContentsMargins(6, 0, 2, 3)
        row.setSpacing(6)

        active = self._is_active_fn() if self._is_active_fn is not None else self.config_obj.activate_on_start
        self._act_btn = QPushButton(tr(L, "capture_active" if active else "capture_paused"), wrap)
        self._act_btn.setIcon(
            load_capture_status_icon(active, self.config_obj.theme_style, self.config_obj.theme_mode)
        )
        self._act_btn.setProperty("role", "capture_active" if active else "capture_paused")
        self._act_btn.clicked.connect(self._handle_toggle_active)
        row.addWidget(self._act_btn)

        self._exit_btn = QPushButton(tr(L, "exit_app"), wrap)
        self._exit_btn.setProperty("role", "danger")
        self._exit_btn.setToolTip(tr(L, "exit_hover"))
        self._exit_btn.clicked.connect(self._handle_exit_app)
        row.addWidget(self._exit_btn)
        return wrap

    def sync_active_state(self, active: bool) -> None:
        if self._act_btn is None:
            return
        L = self.config_obj.language
        self._act_btn.setText(tr(L, "capture_active" if active else "capture_paused"))
        self._act_btn.setIcon(
            load_capture_status_icon(active, self.config_obj.theme_style, self.config_obj.theme_mode)
        )
        self._act_btn.setProperty("role", "capture_active" if active else "capture_paused")
        self._act_btn.style().unpolish(self._act_btn)
        self._act_btn.style().polish(self._act_btn)

    def _handle_toggle_active(self) -> None:
        if self._on_toggle_active is not None:
            new_state = self._on_toggle_active()
            self.sync_active_state(new_state)

    def _handle_exit_app(self) -> None:
        if self._on_exit_app is not None:
            self._on_exit_app()
        else:
            self.close()

    def _on_panel_live_preview(self) -> None:
        self.apply_qt_theme(self.config_obj)
        self.panel._refresh_accent_buttons()
        if self._act_btn is not None:
            active = self._is_active_fn() if self._is_active_fn is not None else self.config_obj.activate_on_start
            self.sync_active_state(active)

    def _after_panel_apply(self) -> None:
        self._snapshot_visuals()
        L = self.config_obj.language
        title = f"{APP_NAME} {APP_VERSION} — {tr(L, 'config')}"
        self.setWindowTitle(title)
        self._title_ref.setText(title)
        self._b_ok.setText(tr(L, "ok"))
        self._b_app.setText(tr(L, "apply"))
        self._b_hide.setText(tr(L, "hide_to_tray"))
        self.apply_qt_theme(self.config_obj)
        self.panel._refresh_accent_buttons()
        if self._act_btn is not None:
            active = self._is_active_fn() if self._is_active_fn is not None else self.config_obj.activate_on_start
            self.sync_active_state(active)
        if self._ext_on_apply:
            self._ext_on_apply()

    def _on_apply(self) -> None:
        self.saved = self.panel.apply_settings()

    def _on_ok(self) -> None:
        self.saved = self.panel.apply_settings()
        self.accept()

    def _on_hide_to_tray(self) -> None:
        self._restore_unsaved_visuals()
        self.reject()

    def reject(self) -> None:  # type: ignore[override]
        self._restore_unsaved_visuals()
        super().reject()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._restore_unsaved_visuals()
        super().closeEvent(event)

    def showEvent(self, event) -> None:  # type: ignore[override]
        self._snapshot_visuals()
        if self._act_btn is not None and self._is_active_fn is not None:
            self.sync_active_state(self._is_active_fn())
        super().showEvent(event)


class AboutDialog(FramelessDialog):
    def __init__(
        self,
        parent: QWidget | None,
        lang: str = "English",
        config: AppConfig | None = None,
        has_active_transfers_fn: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(parent)
        cfg = config or AppConfig()
        self._cfg = cfg
        self._has_active_transfers_fn = has_active_transfers_fn
        lay, _, _ = self._init_frameless_shell(tr(lang, "about_title"), cfg, resizable=False, show_min_max=False)
        self.resize(540, 445)

        pm = load_qt_pixmap("assets/flashcopier_emblem.png", 68)
        if not pm.isNull():
            img_lbl = QLabel(self)
            img_lbl.setPixmap(pm)
            img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lay.addWidget(img_lbl)

        t_lbl = QLabel(f"{APP_NAME} {APP_VERSION}", self)
        t_lbl.setProperty("title", True)
        t_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(t_lbl)

        sub = QLabel(tr(lang, "about_subtitle"), self)
        sub.setProperty("accent", True)
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(sub)

        card = QFrame(self)
        card.setProperty("card", True)
        clay = QVBoxLayout(card)
        clay.setContentsMargins(14, 12, 14, 12)
        clay.setSpacing(8)
        b1 = QLabel(tr(lang, "about_body"), card)
        b1.setWordWrap(True)
        clay.addWidget(b1)
        lay.addWidget(card)

        foot = QHBoxLayout()
        hp = QPushButton(tr(lang, "help_privacy").replace("&", "&&"), self)
        hp.clicked.connect(open_help_page)
        gh = QPushButton(tr(lang, "about_github"), self)
        gh.clicked.connect(lambda: webbrowser.open(APP_REPO_URL))
        upd = QPushButton(tr(lang, "cfg_check_updates"), self)
        upd.clicked.connect(self._on_check_updates)
        ok = QPushButton(tr(lang, "ok"), self)
        ok.setProperty("role", "primary")
        ok.clicked.connect(self.accept)
        foot.addWidget(hp)
        foot.addWidget(gh)
        foot.addWidget(upd)
        foot.addStretch(1)
        foot.addWidget(ok)
        lay.addLayout(foot)

    def _on_check_updates(self) -> None:
        dlg = UpdateCheckDialog(
            self,
            self._cfg,
            has_active_transfers_fn=self._has_active_transfers_fn,
        )
        dlg.exec()


class _UpdaterSignals(QObject):
    check_done = Signal(object, str)
    dl_progress = Signal(int, int)
    dl_done = Signal(str, str)


class UpdateCheckDialog(FramelessDialog):
    """Checks GitHub Releases for updates, downloads the Windows x64 installer, and launches it."""

    def __init__(
        self,
        parent: QWidget | None,
        config: AppConfig,
        prefetched_info: UpdateInfo | None = None,
        has_active_transfers_fn: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(parent)
        self.config_obj = config
        self._has_active_transfers_fn = has_active_transfers_fn
        self._info: UpdateInfo | None = prefetched_info
        self._cancel_ev = threading.Event()
        self._sig = _UpdaterSignals(self)
        self._sig.check_done.connect(self._on_check_done, Qt.ConnectionType.QueuedConnection)
        self._sig.dl_progress.connect(self._on_dl_progress, Qt.ConnectionType.QueuedConnection)
        self._sig.dl_done.connect(self._on_dl_done, Qt.ConnectionType.QueuedConnection)

        L = config.language
        lay, _, _ = self._init_frameless_shell(tr(L, "upd_title"), config, resizable=False, show_min_max=False)
        self.resize(480, 230)

        self._status_lbl = QLabel(tr(L, "upd_checking"), self)
        self._status_lbl.setWordWrap(True)
        lay.addWidget(self._status_lbl)

        self._notes_lbl = QLabel("", self)
        self._notes_lbl.setProperty("muted", True)
        self._notes_lbl.setWordWrap(True)
        self._notes_lbl.hide()
        lay.addWidget(self._notes_lbl)

        self._pbar = QtProgressBar(config, self)
        self._pbar.set_colors(config)
        self._pbar.set_percent(0.0)
        self._pbar.hide()
        lay.addWidget(self._pbar)

        lay.addStretch(1)

        foot = QHBoxLayout()
        self._b_rel = QPushButton(tr(L, "upd_open_releases"), self)
        self._b_rel.clicked.connect(self._open_releases)
        foot.addWidget(self._b_rel)
        foot.addStretch(1)

        self._b_dl = QPushButton(tr(L, "upd_download_install"), self)
        self._b_dl.setProperty("role", "primary")
        self._b_dl.clicked.connect(self._start_download)
        self._b_dl.hide()
        foot.addWidget(self._b_dl)

        self._b_close = QPushButton(tr(L, "ok"), self)
        self._b_close.clicked.connect(self._on_close_clicked)
        foot.addWidget(self._b_close)
        lay.addLayout(foot)

        if prefetched_info is not None:
            self._apply_info(prefetched_info)
        else:
            threading.Thread(target=self._run_check, daemon=True, name="FCUpdateCheck").start()

    def _open_releases(self) -> None:
        url = self._info.release_url if (self._info and self._info.release_url) else APP_RELEASES_URL
        webbrowser.open(url)

    def _run_check(self) -> None:
        try:
            info = check_for_updates(APP_VERSION)
            self.config_obj.last_update_check_ts = time.time()
            self.config_obj.save()
            self._sig.check_done.emit(info, "")
        except Exception as exc:
            self._sig.check_done.emit(None, str(exc))

    def _on_check_done(self, info: UpdateInfo | None, err: str) -> None:
        L = self.config_obj.language
        if err or info is None:
            self._status_lbl.setText(tr(L, "upd_failed", error=err or "Network error"))
            return
        self._apply_info(info)

    def _apply_info(self, info: UpdateInfo) -> None:
        self._info = info
        L = self.config_obj.language
        if not info.is_update_available:
            self._status_lbl.setText(tr(L, "upd_up_to_date", version=info.current_version))
            return
        self._status_lbl.setText(tr(L, "upd_available", latest=info.latest_version, current=info.current_version))
        if info.release_notes:
            preview = info.release_notes[:260] + ("..." if len(info.release_notes) > 260 else "")
            self._notes_lbl.setText(preview)
            self._notes_lbl.show()
        if info.asset_url:
            self._b_dl.show()

    def _start_download(self) -> None:
        if self._info is None or not self._info.asset_url:
            self._open_releases()
            return
        L = self.config_obj.language
        if self._has_active_transfers_fn is not None and self._has_active_transfers_fn():
            show_themed_message(self, tr(L, "upd_title"), tr(L, "upd_active_transfer_warn"), self.config_obj)
            return

        self._b_dl.setEnabled(False)
        self._status_lbl.setText(tr(L, "upd_downloading", name=self._info.asset_name or "installer.exe"))
        self._pbar.set_percent(0.0)
        self._pbar.show()

        url = self._info.asset_url
        fname = self._info.asset_name or f"FlashCopier_{self._info.latest_version}_Setup.exe"
        dest = Path(tempfile.gettempdir()) / "FlashCopierUpdates" / fname

        def _worker() -> None:
            try:
                out = download_installer(
                    url,
                    dest,
                    progress_cb=lambda d, t: self._sig.dl_progress.emit(d, t),
                    cancel_event=self._cancel_ev,
                )
                self._sig.dl_done.emit(str(out), "")
            except Exception as exc:
                self._sig.dl_done.emit("", str(exc))

        threading.Thread(target=_worker, daemon=True, name="FCUpdateDownload").start()

    def _on_dl_progress(self, done: int, total: int) -> None:
        if total > 0:
            self._pbar.set_percent(min(100.0, (done / total) * 100.0))

    def _on_dl_done(self, path_str: str, err: str) -> None:
        L = self.config_obj.language
        if err or not path_str:
            self._b_dl.setEnabled(True)
            self._status_lbl.setText(tr(L, "upd_failed", error=err or "Download failed"))
            return
        self._pbar.set_percent(100.0)
        if self._has_active_transfers_fn is not None and self._has_active_transfers_fn():
            self._b_dl.setEnabled(True)
            show_themed_message(self, tr(L, "upd_title"), tr(L, "upd_active_transfer_warn"), self.config_obj)
            return
        launch_installer(Path(path_str))
        self.accept()

    def _on_close_clicked(self) -> None:
        self._cancel_ev.set()
        self.reject()
