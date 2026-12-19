"""PySide6 Tabbed Multi-Copy Window & CopyTaskPane (Localized EN/AR, Waiting Mode & Tab Detach) for FlashCopier 1.1."""

from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QDragEnterEvent, QDragMoveEvent, QDropEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from config import (
    APP_NAME,
    APP_VERSION,
    AppConfig,
    CollisionPolicy,
    CopyEndAction,
    ErrorPolicy,
    kbps_to_speed_step,
    speed_step_to_kbps,
)
from engine import (
    CollisionDecision,
    CopyEngine,
    CopyItem,
    DiskSpaceIssue,
    ErrorDecision,
    TaskMode,
    format_bytes,
    format_duration,
    format_speed,
    is_network_path,
)
from i18n import tr
from ipc_client import RemoteCopyAdapter, ServiceClient
from qt_dialogs import (
    CollisionDialog,
    CopyErrorDialog,
    DiskSpaceDialog,
    FinishToast,
    MoveConfirmDialog,
    show_themed_message,
)
from qt_theme import FramelessWindow
from qt_widgets import QtProgressBar, WinCopySpeedGraphWidget, get_status_badge_qicon, load_qt_icon


class _UiInvoker(QObject):
    run_req = Signal(object, object, object)

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.run_req.connect(self._exec, Qt.ConnectionType.QueuedConnection)

    def _exec(self, fn: Callable[[], object], box: list[object], ev: threading.Event) -> None:
        try:
            box.append(fn())
        finally:
            ev.set()


class CopyTaskPane(QWidget):
    """Single transfer view hosted inside CopyWindow's multi-copy tab bar (supports Waiting mode)."""

    def __init__(
        self,
        host: "CopyWindow",
        mode: TaskMode,
        sources: list[Path],
        dest_dir: Path | None,
        config: AppConfig,
        start_paused: bool = False,
        custom_engine: Any = None,
        custom_title: str = "",
        custom_short_label: str = "",
    ) -> None:
        super().__init__(host)
        self.host = host
        self.config_obj = config
        self.lang = config.language
        self.mode = mode
        self._last_items_sig: object = None
        self._last_log_sig: object = None
        self._cleared_log_keys: set[tuple[str, str]] = set()
        self._finished_handled = False
        self._sort_col: int | None = None
        self._sort_asc = True
        self._verify_filter = "all"
        self._row_to_engine_idx: list[int] = []
        self._invoker = _UiInvoker(self)

        self._waiting_mode = (custom_engine is None) and ((not sources) or (dest_dir is None))
        self._staged_sources: list[Path] = list(sources)
        self._staged_dest: Path | None = dest_dir

        if custom_engine is not None:
            self.short_label = custom_short_label or "FTP Transfer"
            self.full_title = custom_title or f"{APP_NAME} {APP_VERSION} — {self.short_label}"
            self.engine: Any = custom_engine
            if hasattr(self.engine, "on_collision") and self.engine.on_collision is None:
                self.engine.on_collision = self._on_collision_bg
            if hasattr(self.engine, "on_error") and self.engine.on_error is None:
                self.engine.on_error = self._on_error_bg
        elif self._waiting_mode:
            self.short_label = f"{'Copy' if mode == 'copy' else 'Move'} ({tr(self.lang, 'st_waiting')})"
            self.full_title = f"{APP_NAME} {APP_VERSION} — {tr(self.lang, 'new_copy' if mode == 'copy' else 'new_move')}"
            self.engine = CopyEngine(
                mode=mode,
                sources=[],
                dest_dir=dest_dir or Path.home(),
                config=config,
                on_collision=self._on_collision_bg,
                on_error=self._on_error_bg,
                on_disk_space=self._on_disk_space_bg,
            )
        else:
            assert dest_dir is not None
            src_label = sources[0].name if len(sources) == 1 else f"{len(sources)} items"
            self.short_label = f"{'Copy' if mode == 'copy' else 'Move'} {src_label}"
            title_key = "copy_of_to" if mode == "copy" else "move_of_to"
            self.full_title = f"{APP_NAME} {APP_VERSION} — {tr(self.lang, title_key, src=src_label, dest=str(dest_dir))}"
            self.engine = self._create_engine(mode, sources, dest_dir, config)

        self._build_end_map()
        self._build_ui()

        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._poll_stats)

        if self._waiting_mode:
            self.speed_lbl.setText(tr(self.lang, "waiting_status"))
            self.skip_btn.setEnabled(False)
            self._sync_waiting_start_btn()
            self._refresh_waiting_table()
        else:
            if start_paused:
                self.engine.pause()
                self.pause_btn.setText(tr(self.lang, "btn_resume"))
                self.pause_btn.setIcon(load_qt_icon(26))
            self._poll_timer.start(max(25, config.ui_update_interval_ms))
            self._start_engine_with_fallback(mode, sources, dest_dir, config, start_paused)

    def _start_engine_with_fallback(
        self,
        mode: TaskMode,
        sources: list[Path],
        dest_dir: Path | None,
        config: AppConfig,
        start_paused: bool = False,
    ) -> None:
        try:
            self.engine.start()
        except Exception:
            if isinstance(self.engine, RemoteCopyAdapter) and dest_dir is not None:
                # Service IPC failed mid-start: seamlessly fall back to local in-process CopyEngine
                local_eng = CopyEngine(
                    mode=mode,
                    sources=sources,
                    dest_dir=dest_dir,
                    config=config,
                    on_collision=self._on_collision_bg,
                    on_error=self._on_error_bg,
                    on_disk_space=self._on_disk_space_bg,
                )
                if start_paused:
                    local_eng.pause()
                self.engine = local_eng
                self.engine.start()
            else:
                raise

    def _build_end_map(self) -> None:
        L = self.lang
        self._end_map: list[tuple[CopyEndAction, str]] = [
            ("close", tr(L, "end_close")),
            ("keep_open", tr(L, "end_keep_open")),
            ("keep_open_on_error", tr(L, "end_keep_on_error")),
            ("start_paused", tr(L, "end_start_paused")),
            ("close_app", tr(L, "end_close_app")),
            ("sleep", tr(L, "end_sleep")),
            ("shutdown_log", tr(L, "end_shutdown_log")),
            ("run_cmd", tr(L, "end_run_cmd")),
            ("run_app", tr(L, "end_run_app")),
        ]

    def _create_engine(
        self, mode: TaskMode, sources: list[Path], dest_dir: Path, config: AppConfig
    ) -> CopyEngine | RemoteCopyAdapter:
        has_network = is_network_path(dest_dir) or any(is_network_path(s) for s in sources)
        client = ServiceClient()
        if not has_network and client.is_available():
            return RemoteCopyAdapter(
                client=client,
                mode=mode,
                sources=sources,
                dest_dir=dest_dir,
                config=config,
                on_collision=self._on_collision_bg,
                on_error=self._on_error_bg,
                on_disk_space=self._on_disk_space_bg,
            )
        return CopyEngine(
            mode=mode,
            sources=sources,
            dest_dir=dest_dir,
            config=config,
            on_collision=self._on_collision_bg,
            on_error=self._on_error_bg,
            on_disk_space=self._on_disk_space_bg,
        )

    def _build_ui(self) -> None:
        L = self.lang
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        # 1. Unified Copy Progress Card
        self.prog_card = QFrame(self)
        self.prog_card.setProperty("card", True)
        self.prog_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        pl = QVBoxLayout(self.prog_card)
        pl.setContentsMargins(12, 10, 12, 10)
        pl.setSpacing(6)

        self.from_lbl = QLabel(f"{tr(L, 'from_label')} ", self.prog_card)
        self.from_lbl.setProperty("muted", True)
        self.to_lbl = QLabel(f"{tr(L, 'to_label')} {self._staged_dest or ''}", self.prog_card)
        self.to_lbl.setProperty("muted", True)
        self.all_lbl = QLabel("", self.prog_card)
        self.gg_all = QtProgressBar(self.config_obj, self.prog_card)
        self.file_lbl = QLabel("", self.prog_card)
        self.gg_file = QtProgressBar(self.config_obj, self.prog_card)

        pl.addWidget(self.from_lbl)
        pl.addWidget(self.to_lbl)
        pl.addWidget(self.all_lbl)
        pl.addWidget(self.gg_all)
        pl.addWidget(self.file_lbl)
        pl.addWidget(self.gg_file)

        act_row = QHBoxLayout()
        self.speed_lbl = QLabel("0 KB/Sec", self.prog_card)
        self.speed_lbl.setStyleSheet("font-weight: 700; font-size: 13px;")
        act_row.addWidget(self.speed_lbl)
        act_row.addStretch(1)

        self.fold_btn = QPushButton(tr(L, "btn_fold"), self.prog_card)
        self.fold_btn.setIcon(load_qt_icon(23))
        self.fold_btn.clicked.connect(self.host.toggle_fold)
        self.pause_btn = QPushButton(tr(L, "btn_pause"), self.prog_card)
        self.pause_btn.setIcon(load_qt_icon(25))
        self.pause_btn.clicked.connect(self._toggle_pause)
        self.skip_btn = QPushButton(tr(L, "btn_skip"), self.prog_card)
        self.skip_btn.setIcon(load_qt_icon(19))
        self.skip_btn.clicked.connect(lambda: self.engine.skip_current())
        self.cancel_btn = QPushButton(tr(L, "btn_cancel"), self.prog_card)
        self.cancel_btn.setIcon(load_qt_icon(6))
        self.cancel_btn.setProperty("role", "danger")
        self.cancel_btn.clicked.connect(self._on_cancel_clicked)

        for b in (self.fold_btn, self.pause_btn, self.skip_btn, self.cancel_btn):
            act_row.addWidget(b)
        pl.addLayout(act_row)

        divider = QFrame(self.prog_card)
        divider.setFixedHeight(1)
        divider.setStyleSheet("background-color: rgba(128, 128, 128, 0.22); border: none;")
        pl.addWidget(divider)

        f_top = QHBoxLayout()
        f_top.setSpacing(12)
        self.topmost_chk = QCheckBox(tr(L, "always_on_top"), self.prog_card)
        self.topmost_chk.setChecked(self.config_obj.always_on_top)
        self.topmost_chk.toggled.connect(self.host.set_always_on_top)
        f_top.addWidget(self.topmost_chk)

        self.sound_chk = QCheckBox(tr(L, "finish_sound"), self.prog_card)
        self.sound_chk.setChecked(self.config_obj.play_finish_sound)
        self.sound_chk.setToolTip(tr(L, "finish_sound_hover"))
        self.sound_chk.toggled.connect(self._on_sound_toggled)
        f_top.addWidget(self.sound_chk)

        self.bad_disk_chk = QCheckBox(tr(L, "bad_disk_recovery"), self.prog_card)
        self.bad_disk_chk.setChecked(self.engine.bad_disk_recovery)
        self.bad_disk_chk.setToolTip(tr(L, "bad_disk_hover"))
        self.bad_disk_chk.toggled.connect(self._on_bad_disk_toggled)
        f_top.addWidget(self.bad_disk_chk)
        f_top.addStretch(1)
        pl.addLayout(f_top)
        lay.addWidget(self.prog_card)

        # 1b. Windows Copy Mimic Panel (shown ONLY when theme_style == "win_copy")
        self.win_copy_panel = QFrame(self)
        self.win_copy_panel.setObjectName("WinCopyPanel")
        self.win_copy_panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        wcl = QVBoxLayout(self.win_copy_panel)
        wcl.setContentsMargins(10, 8, 10, 8)
        wcl.setSpacing(6)

        self.wc_headline_lbl = QLabel(self.short_label, self.win_copy_panel)
        self.wc_headline_lbl.setStyleSheet("font-size: 13px;")
        self.wc_pct_lbl = QLabel(tr(L, "wc_complete", pct=0), self.win_copy_panel)
        self.wc_pct_lbl.setStyleSheet("font-size: 19px; font-weight: 400;")
        wcl.addWidget(self.wc_headline_lbl)
        wcl.addWidget(self.wc_pct_lbl)

        wc_bar_row = QHBoxLayout()
        wc_bar_row.setSpacing(6)
        self.wc_bar = QtProgressBar(self.config_obj, self.win_copy_panel)
        self.wc_bar.setMinimumHeight(16)
        self.wc_bar.setMaximumHeight(16)
        wc_bar_row.addWidget(self.wc_bar, 1)

        self.wc_pause_btn = QPushButton("", self.win_copy_panel)
        self.wc_pause_btn.setFixedSize(28, 24)
        self.wc_pause_btn.setIcon(load_qt_icon(25))
        self.wc_pause_btn.setStyleSheet("padding: 0px;")
        self.wc_pause_btn.setToolTip(tr(L, "btn_pause"))
        self.wc_pause_btn.clicked.connect(self._toggle_pause)
        wc_bar_row.addWidget(self.wc_pause_btn)

        self.wc_cancel_btn = QPushButton("", self.win_copy_panel)
        self.wc_cancel_btn.setFixedSize(28, 24)
        self.wc_cancel_btn.setIcon(load_qt_icon(6))
        self.wc_cancel_btn.setStyleSheet("padding: 0px;")
        self.wc_cancel_btn.setToolTip(tr(L, "btn_cancel"))
        self.wc_cancel_btn.clicked.connect(self._on_cancel_clicked)
        wc_bar_row.addWidget(self.wc_cancel_btn)
        wcl.addLayout(wc_bar_row)

        # Stage 1 (Default Windows Copy view — Native live green speed graph + Name / Time / Items)
        self.wc_stage1 = QWidget(self.win_copy_panel)
        self.wc_stage1.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        s1l = QVBoxLayout(self.wc_stage1)
        s1l.setContentsMargins(0, 6, 0, 6)
        s1l.setSpacing(10)
        self.wc_graph = WinCopySpeedGraphWidget(self.config_obj, self.wc_stage1)
        self.wc_graph.setFixedHeight(92)
        self.wc_graph.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        s1l.addWidget(self.wc_graph)

        meta_g = QGridLayout()
        meta_g.setContentsMargins(0, 0, 0, 0)
        meta_g.setHorizontalSpacing(12)
        meta_g.setVerticalSpacing(4)
        self.wc_name_k = QLabel(tr(L, "wc_name"), self.wc_stage1)
        self.wc_name_k.setProperty("muted", True)
        self.wc_name_v = QLabel("", self.wc_stage1)
        self.wc_time_k = QLabel(tr(L, "wc_time_rem"), self.wc_stage1)
        self.wc_time_k.setProperty("muted", True)
        self.wc_time_v = QLabel("--:--:--", self.wc_stage1)
        self.wc_items_k = QLabel(tr(L, "wc_items_rem"), self.wc_stage1)
        self.wc_items_k.setProperty("muted", True)
        self.wc_items_v = QLabel("", self.wc_stage1)
        meta_g.addWidget(self.wc_name_k, 0, 0)
        meta_g.addWidget(self.wc_name_v, 0, 1)
        meta_g.addWidget(self.wc_time_k, 1, 0)
        meta_g.addWidget(self.wc_time_v, 1, 1)
        meta_g.addWidget(self.wc_items_k, 2, 0)
        meta_g.addWidget(self.wc_items_v, 2, 1)
        meta_g.setColumnStretch(1, 1)
        s1l.addLayout(meta_g)
        wcl.addWidget(self.wc_stage1)

        # Stage 2 (More details — FlashCopier Skip + 3 quick toggles bar)
        self.wc_stage2 = QFrame(self.win_copy_panel)
        self.wc_stage2.setProperty("card", True)
        s2l = QHBoxLayout(self.wc_stage2)
        s2l.setContentsMargins(8, 5, 8, 5)
        s2l.setSpacing(10)
        self.wc_skip_btn = QPushButton(tr(L, "btn_skip"), self.wc_stage2)
        self.wc_skip_btn.setIcon(load_qt_icon(19))
        self.wc_skip_btn.clicked.connect(lambda: self.engine.skip_current())
        s2l.addWidget(self.wc_skip_btn)

        self.wc_topmost_chk = QCheckBox(tr(L, "always_on_top"), self.wc_stage2)
        self.wc_topmost_chk.setChecked(self.config_obj.always_on_top)
        self.wc_topmost_chk.toggled.connect(self.host.set_always_on_top)
        s2l.addWidget(self.wc_topmost_chk)

        self.wc_sound_chk = QCheckBox(tr(L, "finish_sound"), self.wc_stage2)
        self.wc_sound_chk.setChecked(self.config_obj.play_finish_sound)
        self.wc_sound_chk.setToolTip(tr(L, "finish_sound_hover"))
        self.wc_sound_chk.toggled.connect(self._on_sound_toggled)
        s2l.addWidget(self.wc_sound_chk)

        self.wc_bad_disk_chk = QCheckBox(tr(L, "bad_disk_recovery"), self.wc_stage2)
        self.wc_bad_disk_chk.setChecked(self.engine.bad_disk_recovery)
        self.wc_bad_disk_chk.setToolTip(tr(L, "bad_disk_hover"))
        self.wc_bad_disk_chk.toggled.connect(self._on_bad_disk_toggled)
        s2l.addWidget(self.wc_bad_disk_chk)
        s2l.addStretch(1)
        wcl.addWidget(self.wc_stage2)

        wc_foot = QHBoxLayout()
        wc_foot.setContentsMargins(0, 4, 0, 0)
        self.wc_ext_btn = QPushButton(f"{tr(L, 'wc_ext_options')} ▾", self.win_copy_panel)
        self.wc_ext_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.wc_ext_btn.clicked.connect(self.host.toggle_wc_extended)
        wc_foot.addWidget(self.wc_ext_btn)
        wc_foot.addStretch(1)
        wcl.addLayout(wc_foot)

        lay.addWidget(self.win_copy_panel)

        # 2. Inner Tabs: Copy list | Files log | Options
        self.tabs = QTabWidget(self)
        self.tabs.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.tabs.setMinimumHeight(160)
        self._build_copylist_tab()
        self._build_errors_tab()
        self._build_options_tab()
        self.tabs.currentChanged.connect(self._on_inner_tab_changed)
        lay.addWidget(self.tabs, 1)

        self._sync_extra_row()
        self._sync_theme_layout()

    @staticmethod
    def _is_cross_drive(sources: list[Path], dest_dir: Path) -> bool:
        if is_network_path(dest_dir) or any(is_network_path(s) for s in sources):
            return True
        dst_drive = dest_dir.resolve().drive.lower()
        for s in sources:
            if s.resolve().drive.lower() != dst_drive:
                return True
        return False

    def _sync_waiting_start_btn(self) -> None:
        if not self._waiting_mode:
            return
        has_files = bool(self._staged_sources)
        self.pause_btn.setEnabled(has_files)
        self.pause_btn.setText(tr(self.lang, "start_btn" if has_files else "btn_pause"))
        self.pause_btn.setIcon(load_qt_icon(26 if has_files else 25))
        self.pause_btn.setProperty("role", "primary" if has_files else "")
        self.pause_btn.style().unpolish(self.pause_btn)
        self.pause_btn.style().polish(self.pause_btn)

    def _prompt_dest_and_start(self) -> None:
        if not self._waiting_mode or not self._staged_sources:
            return
        d = QFileDialog.getExistingDirectory(self.host, tr(self.lang, "to_label"))
        if not d:
            self._sync_waiting_start_btn()
            return
        dest_dir = Path(d)
        if self.mode == "move":
            mv_cfg = self.config_obj.move_confirm_mode
            cross = self._is_cross_drive(self._staged_sources, dest_dir)
            if mv_cfg == "always" or (mv_cfg == "cross_drive" and cross):
                dlg = MoveConfirmDialog(self.host, self._staged_sources, dest_dir, cross, self.config_obj)
                dlg.exec()
                if dlg.choice == "cancel":
                    self._sync_waiting_start_btn()
                    return
                if dlg.choice == "copy":
                    self.mode = "copy"
                if dlg.apply_as_default and dlg.choice == "move":
                    self.config_obj.move_confirm_mode = "never"
                    self.config_obj.save()
        self._start_from_waiting(dest_dir)

    def _start_from_waiting(self, dest_dir: Path) -> None:
        if not self._staged_sources:
            return
        self._staged_dest = dest_dir
        self._waiting_mode = False
        self.to_lbl.setText(f"{tr(self.lang, 'to_label')} {dest_dir}")

        src_label = self._staged_sources[0].name if len(self._staged_sources) == 1 else f"{len(self._staged_sources)} items"
        self.short_label = f"{'Copy' if self.mode == 'copy' else 'Move'} {src_label}"
        title_key = "copy_of_to" if self.mode == "copy" else "move_of_to"
        self.full_title = f"{APP_NAME} {APP_VERSION} — {tr(self.lang, title_key, src=src_label, dest=str(dest_dir))}"

        self.engine = self._create_engine(self.mode, self._staged_sources, dest_dir, self.config_obj)
        self._apply_speed()
        self._on_policy_changed()
        self._on_top_end_changed()
        self.engine.bad_disk_recovery = self.bad_disk_chk.isChecked()

        self.pause_btn.setProperty("role", "")
        self.pause_btn.setText(tr(self.lang, "btn_pause"))
        self.pause_btn.setIcon(load_qt_icon(25))
        self.pause_btn.setEnabled(True)
        self.pause_btn.style().unpolish(self.pause_btn)
        self.pause_btn.style().polish(self.pause_btn)
        self.skip_btn.setEnabled(True)
        self.host.update_pane_tab_title(self, self.short_label)
        self.host._sync_window_title()

        self._poll_timer.start(max(25, self.config_obj.ui_update_interval_ms))
        self.engine.start()

    def add_waiting_paths(self, paths: list[Path]) -> None:
        if self._waiting_mode:
            self._staged_sources.extend(paths)
            self._refresh_waiting_table()
            self._sync_waiting_start_btn()
            QTimer.singleShot(0, self._prompt_dest_and_start)
        else:
            self.engine.add_paths(paths)
            self._refresh_list_table(force=True)

    def _refresh_waiting_table(self) -> None:
        unit = self.config_obj.size_unit
        dst_str = str(self._staged_dest) if self._staged_dest else tr(self.lang, "waiting_dest_hint")
        self.list_tbl.setRowCount(len(self._staged_sources))
        self._row_to_engine_idx = list(range(len(self._staged_sources)))
        for row, p in enumerate(self._staged_sources):
            try:
                sz = p.stat().st_size if p.is_file() else 0
            except OSError:
                sz = 0
            st_item = QTableWidgetItem(tr(self.lang, "st_waiting"))
            src_item = QTableWidgetItem(str(p))
            src_item.setToolTip(str(p))
            sz_item = QTableWidgetItem(format_bytes(sz, unit) if p.is_file() else "<Folder>")
            sz_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            dst_item = QTableWidgetItem(dst_str)
            dst_item.setToolTip(dst_str)
            self.list_tbl.setItem(row, 0, st_item)
            self.list_tbl.setItem(row, 1, src_item)
            self.list_tbl.setItem(row, 2, sz_item)
            self.list_tbl.setItem(row, 3, dst_item)

    def _build_copylist_tab(self) -> None:
        L = self.lang
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(6)

        bar = QVBoxLayout()
        bar.setSpacing(3)
        for idx, tip, fn in (
            (12, tr(L, "btn_top"), lambda: self._move_sel("top")),
            (10, tr(L, "btn_up"), lambda: self._move_sel("up")),
            (11, tr(L, "btn_down"), lambda: self._move_sel("down")),
            (13, tr(L, "btn_bottom"), lambda: self._move_sel("bottom")),
        ):
            b = QPushButton("", w)
            b.setProperty("toolbtn", True)
            b.setIcon(load_qt_icon(idx))
            b.setToolTip(tip)
            b.setFixedSize(28, 28)
            b.clicked.connect(fn)
            bar.addWidget(b)

        add_menu = QMenu(w)
        add_menu.addAction(tr(L, "btn_add_files"), self._add_files)
        add_menu.addAction(tr(L, "btn_add_folder"), self._add_folder)
        b_add = QPushButton("", w)
        b_add.setProperty("toolbtn", True)
        b_add.setIcon(load_qt_icon(14))
        b_add.setFixedSize(28, 28)
        b_add.setMenu(add_menu)
        bar.addWidget(b_add)

        for idx, tip, fn in (
            (15, tr(L, "btn_remove"), self._remove_sel),
            (18, tr(L, "btn_remove_all"), self._remove_all),
            (16, tr(L, "btn_save_list"), self._save_scl),
            (17, tr(L, "btn_load_list"), self._load_scl),
        ):
            b = QPushButton("", w)
            b.setProperty("toolbtn", True)
            b.setIcon(load_qt_icon(idx))
            b.setToolTip(tip)
            b.setFixedSize(28, 28)
            b.clicked.connect(fn)
            bar.addWidget(b)
        bar.addStretch(1)
        lay.addLayout(bar)

        self.list_tbl = QTableWidget(0, 4, w)
        self._col_labels = [tr(L, "col_status"), tr(L, "col_source"), tr(L, "col_size"), tr(L, "col_dest")]
        self.list_tbl.setHorizontalHeaderLabels(self._col_labels)
        self.list_tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.list_tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.list_tbl.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list_tbl.setWordWrap(False)
        self.list_tbl.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.list_tbl.verticalHeader().setVisible(False)
        hdr = self.list_tbl.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hdr.setStretchLastSection(True)
        self.list_tbl.setColumnWidth(0, 110)
        self.list_tbl.setColumnWidth(1, 250)
        self.list_tbl.setColumnWidth(2, 78)
        hdr.sectionClicked.connect(self._on_header_clicked)
        del_sc = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.list_tbl)
        del_sc.setContext(Qt.ShortcutContext.WidgetShortcut)
        del_sc.activated.connect(self._remove_sel)
        lay.addWidget(self.list_tbl, 1)

        self.tabs.addTab(w, load_qt_icon(8), tr(L, "tab_copylist"))

    def _build_errors_tab(self) -> None:
        L = self.lang
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(6)
        bar = QVBoxLayout()
        bar.setSpacing(3)
        for idx, tip, fn in (
            (18, tr(L, "btn_clear_log"), self._clear_errors),
            (16, tr(L, "btn_save_log"), self._save_errors),
        ):
            b = QPushButton("", w)
            b.setProperty("toolbtn", True)
            b.setIcon(load_qt_icon(idx))
            b.setToolTip(tip)
            b.setFixedSize(28, 28)
            b.clicked.connect(fn)
            bar.addWidget(b)
        bar.addStretch(1)
        lay.addLayout(bar)

        right = QVBoxLayout()
        vbar = QHBoxLayout()
        self.verify_summary_lbl = QLabel("", w)
        self.verify_summary_lbl.setProperty("muted", True)
        vbar.addWidget(self.verify_summary_lbl)
        vbar.addStretch(1)

        self._filter_btns: dict[str, QPushButton] = {}
        for k, tkey in (("all", "flt_all"), ("done", "flt_done"), ("stopped", "flt_stopped"), ("skipped", "flt_skipped")):
            fb = QPushButton(tr(L, tkey), w)
            fb.setCheckable(True)
            fb.setChecked(k == "all")
            fb.setStyleSheet("padding: 3px 9px; font-size: 12px;")
            fb.clicked.connect(lambda _=False, key=k: self._set_filter(key))
            vbar.addWidget(fb)
            self._filter_btns[k] = fb
        right.addLayout(vbar)

        self.err_tbl = QTableWidget(0, 5, w)
        self.err_tbl.setHorizontalHeaderLabels(
            [tr(L, "col_status"), tr(L, "col_source"), tr(L, "col_size"), tr(L, "col_dest"), tr(L, "col_details")]
        )
        self.err_tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.err_tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.err_tbl.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.err_tbl.setWordWrap(False)
        self.err_tbl.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.err_tbl.verticalHeader().setVisible(False)
        ehdr = self.err_tbl.horizontalHeader()
        ehdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        ehdr.setStretchLastSection(True)
        self.err_tbl.setColumnWidth(0, 100)
        self.err_tbl.setColumnWidth(1, 220)
        self.err_tbl.setColumnWidth(2, 74)
        self.err_tbl.setColumnWidth(3, 220)
        right.addWidget(self.err_tbl, 1)
        lay.addLayout(right, 1)
        self.tabs.addTab(w, load_qt_icon(9), tr(L, "tab_fileslog"))

    def _build_options_tab(self) -> None:
        L = self.lang
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setAutoFillBackground(False)
        scroll.viewport().setAutoFillBackground(False)
        scroll.viewport().setStyleSheet("background: transparent;")
        w = QWidget()
        w.setAutoFillBackground(False)
        w.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(w)

        self._col_map: list[tuple[CollisionPolicy, str]] = [
            ("ask", tr(L, "policy_ask")),
            ("cancel", tr(L, "policy_cancel")),
            ("skip", tr(L, "policy_skip")),
            ("resume", tr(L, "policy_resume")),
            ("overwrite", tr(L, "policy_overwrite")),
            ("overwrite_if_different", tr(L, "policy_overwrite_diff")),
            ("rename_new", tr(L, "policy_rename_new")),
            ("rename_old", tr(L, "policy_rename_old")),
        ]
        self._err_map: list[tuple[ErrorPolicy, str]] = [
            ("ask", tr(L, "err_ask")),
            ("cancel", tr(L, "err_cancel")),
            ("skip", tr(L, "err_skip")),
            ("retry", tr(L, "err_retry")),
            ("end_of_list", tr(L, "err_end_of_list")),
        ]

        gb_spd = QGroupBox(tr(L, "gb_speed_limit"), w)
        sl = QHBoxLayout(gb_spd)
        self.spd_chk = QCheckBox(tr(L, "enable_speed_limit"), gb_spd)
        self.spd_chk.setChecked(self.engine.speed_limit_enabled)
        self.spd_chk.toggled.connect(self._apply_speed)
        self.spd_slider = QSlider(Qt.Orientation.Horizontal, gb_spd)
        self.spd_slider.setRange(0, 52)
        self.spd_slider.setValue(kbps_to_speed_step(self.engine.speed_limit_kbps))
        self.spd_spin = QSpinBox(gb_spd)
        self.spd_spin.setRange(1, 2097152)
        self.spd_spin.setValue(self.engine.speed_limit_kbps)
        self.spd_slider.valueChanged.connect(lambda v: self.spd_spin.setValue(speed_step_to_kbps(v)))
        self.spd_spin.valueChanged.connect(lambda _v: self._apply_speed())
        sl.addWidget(self.spd_chk)
        sl.addWidget(self.spd_slider, 1)
        sl.addWidget(self.spd_spin)
        sl.addWidget(QLabel(tr(L, "kbps"), gb_spd))
        lay.addWidget(gb_spd)

        gb_pol = QGroupBox(tr(L, "gb_policies"), w)
        pl = QVBoxLayout(gb_pol)
        r1 = QHBoxLayout()
        r1.addWidget(QLabel(tr(L, "lbl_collisions")))
        self.col_cb = QComboBox(gb_pol)
        self.col_cb.addItems([x[1] for x in self._col_map])
        self.col_cb.setCurrentText(dict(self._col_map).get(self.engine.collision_policy, tr(L, "policy_ask")))
        self.col_cb.currentIndexChanged.connect(self._on_policy_changed)
        r1.addWidget(self.col_cb, 1)
        pl.addLayout(r1)

        r2 = QHBoxLayout()
        r2.addWidget(QLabel(tr(L, "lbl_errors")))
        self.err_cb = QComboBox(gb_pol)
        self.err_cb.addItems([x[1] for x in self._err_map])
        self.err_cb.setCurrentText(dict(self._err_map).get(self.engine.error_policy, tr(L, "err_ask")))
        self.err_cb.currentIndexChanged.connect(self._on_policy_changed)
        r2.addWidget(self.err_cb, 1)
        pl.addLayout(r2)
        lay.addWidget(gb_pol)

        gb_end = QGroupBox(tr(L, "when_finished"), w)
        el = QVBoxLayout(gb_end)
        self.end_cb_top = QComboBox(gb_end)
        self.end_cb_top.addItems([x[1] for x in self._end_map])
        self.end_cb_top.setCurrentText(dict(self._end_map).get(self.engine.copy_end_action, tr(L, "end_keep_on_error")))
        self.end_cb_top.currentIndexChanged.connect(self._on_top_end_changed)
        el.addWidget(self.end_cb_top)

        self.extra_row = QWidget(gb_end)
        exl = QHBoxLayout(self.extra_row)
        exl.setContentsMargins(0, 0, 0, 0)
        self.extra_lbl = QLabel("", self.extra_row)
        self.extra_edit = QLineEdit(self.config_obj.finish_command, self.extra_row)
        self.extra_edit.editingFinished.connect(self._save_extra_inputs)
        self.extra_browse = QPushButton("...", self.extra_row)
        self.extra_browse.clicked.connect(self._browse_app)
        exl.addWidget(self.extra_lbl)
        exl.addWidget(self.extra_edit, 1)
        exl.addWidget(self.extra_browse)
        el.addWidget(self.extra_row)
        lay.addWidget(gb_end)

        save_btn = QPushButton(tr(L, "btn_save_defaults"), w)
        save_btn.clicked.connect(self._save_defaults)
        lay.addWidget(save_btn, alignment=Qt.AlignmentFlag.AlignRight)
        lay.addStretch(1)
        scroll.setWidget(w)
        self.tabs.addTab(scroll, load_qt_icon(4), tr(L, "tab_options"))

    def _on_inner_tab_changed(self, idx: int) -> None:
        self._sync_remote_list_flag()
        if not self._waiting_mode and self.host.is_unfolded:
            if idx == 0:
                self._refresh_list_table(force=True)
            elif idx == 1:
                self._refresh_error_table(force=True)

    def _sync_remote_list_flag(self) -> None:
        if isinstance(self.engine, RemoteCopyAdapter):
            self.engine.sync_items_enabled = self.host.is_unfolded and (self.tabs.currentIndex() in (0, 1))

    def _sync_theme_layout(self) -> None:
        is_wc = self.config_obj.theme_style == "win_copy"
        self.prog_card.setVisible(not is_wc)
        self.win_copy_panel.setVisible(is_wc)
        if is_wc:
            ext = self.host.is_wc_extended or self._waiting_mode
            self.wc_stage1.setVisible(True)
            self.wc_stage2.setVisible(ext)
            self.tabs.setVisible(ext)
            self.wc_ext_btn.setVisible(not self._waiting_mode)
            self.wc_ext_btn.setText(
                f"{tr(self.lang, 'wc_hide_options')} ▴" if ext else f"{tr(self.lang, 'wc_ext_options')} ▾"
            )
            self.win_copy_panel.adjustSize()
            self.win_copy_panel.updateGeometry()
        else:
            self.tabs.setVisible(self.host.is_unfolded)

    def set_folded(self, folded: bool) -> None:
        if folded:
            self.tabs.hide()
            self.fold_btn.setText(tr(self.lang, "btn_unfold"))
            self.fold_btn.setIcon(load_qt_icon(24))
        else:
            self.fold_btn.setText(tr(self.lang, "btn_fold"))
            self.fold_btn.setIcon(load_qt_icon(23))
            if not self._waiting_mode and (self.config_obj.theme_style != "win_copy" or self.host.is_wc_extended):
                self._refresh_list_table(force=True)
                self._refresh_error_table(force=True)
        self._sync_theme_layout()
        self._sync_remote_list_flag()

    def refresh_theme(self) -> None:
        lang_changed = self.config_obj.language != self.lang
        self.lang = self.config_obj.language
        self.gg_all.apply_config(self.config_obj)
        self.gg_file.apply_config(self.config_obj)
        self.wc_bar.apply_config(self.config_obj)
        self.wc_graph.apply_config(self.config_obj)
        for chk in (self.topmost_chk, self.wc_topmost_chk):
            chk.blockSignals(True)
            chk.setChecked(self.config_obj.always_on_top)
            chk.blockSignals(False)
        for chk in (self.sound_chk, self.wc_sound_chk):
            chk.blockSignals(True)
            chk.setChecked(self.config_obj.play_finish_sound)
            chk.blockSignals(False)
        self._sync_theme_layout()
        if self._poll_timer.isActive():
            self._poll_timer.setInterval(max(25, self.config_obj.ui_update_interval_ms))
        if lang_changed:
            self._apply_language_live()
        elif not self._waiting_mode:
            self._refresh_list_table(force=True)
            self._refresh_error_table(force=True)

    def _apply_language_live(self) -> None:
        L = self.lang
        self.fold_btn.setText(tr(L, "btn_fold" if self.host.is_unfolded else "btn_unfold"))
        if self._waiting_mode:
            self._sync_waiting_start_btn()
        else:
            self.pause_btn.setText(tr(L, "btn_resume" if self.engine.is_paused else "btn_pause"))
        self.skip_btn.setText(tr(L, "btn_skip"))
        self.wc_skip_btn.setText(tr(L, "btn_skip"))
        self.cancel_btn.setText(tr(L, "btn_cancel"))
        self.topmost_chk.setText(tr(L, "always_on_top"))
        self.wc_topmost_chk.setText(tr(L, "always_on_top"))
        self.sound_chk.setText(tr(L, "finish_sound"))
        self.sound_chk.setToolTip(tr(L, "finish_sound_hover"))
        self.wc_sound_chk.setText(tr(L, "finish_sound"))
        self.wc_sound_chk.setToolTip(tr(L, "finish_sound_hover"))
        self.bad_disk_chk.setText(tr(L, "bad_disk_recovery"))
        self.bad_disk_chk.setToolTip(tr(L, "bad_disk_hover"))
        self.wc_bad_disk_chk.setText(tr(L, "bad_disk_recovery"))
        self.wc_bad_disk_chk.setToolTip(tr(L, "bad_disk_hover"))
        self.wc_name_k.setText(tr(L, "wc_name"))
        self.wc_time_k.setText(tr(L, "wc_time_rem"))
        self.wc_items_k.setText(tr(L, "wc_items_rem"))
        self._sync_theme_layout()
        self.tabs.setTabText(0, tr(L, "tab_copylist"))
        self.tabs.setTabText(1, tr(L, "tab_fileslog"))
        self.tabs.setTabText(2, tr(L, "tab_options"))
        self._col_labels = [tr(L, "col_status"), tr(L, "col_source"), tr(L, "col_size"), tr(L, "col_dest")]
        self.list_tbl.setHorizontalHeaderLabels(self._col_labels)
        self.err_tbl.setHorizontalHeaderLabels(
            [tr(L, "col_status"), tr(L, "col_source"), tr(L, "col_size"), tr(L, "col_dest"), tr(L, "col_details")]
        )
        for k, tkey in (("all", "flt_all"), ("done", "flt_done"), ("stopped", "flt_stopped"), ("skipped", "flt_skipped")):
            self._filter_btns[k].setText(tr(L, tkey))
        if self._waiting_mode:
            self.speed_lbl.setText(tr(L, "waiting_status"))
            self._refresh_waiting_table()
        else:
            self._refresh_list_table(force=True)
            self._refresh_error_table(force=True)

    def _on_sound_toggled(self, checked: bool) -> None:
        self.config_obj.play_finish_sound = checked
        self.config_obj.save()
        for chk in (self.sound_chk, self.wc_sound_chk):
            chk.blockSignals(True)
            chk.setChecked(checked)
            chk.blockSignals(False)

    def _on_bad_disk_toggled(self, checked: bool) -> None:
        self.engine.bad_disk_recovery = checked
        for chk in (self.bad_disk_chk, self.wc_bad_disk_chk):
            chk.blockSignals(True)
            chk.setChecked(checked)
            chk.blockSignals(False)

    def _on_cancel_clicked(self) -> None:
        if not self._waiting_mode and not self.engine.is_finished:
            self.engine.cancel()
        self.host.close_pane(self)

    def _on_top_end_changed(self) -> None:
        rev = {v: k for k, v in self._end_map}
        self.engine.copy_end_action = rev.get(self.end_cb_top.currentText(), "keep_open_on_error")
        self._sync_extra_row()

    def _sync_extra_row(self) -> None:
        act = self.engine.copy_end_action
        if act == "run_cmd":
            self.extra_lbl.setText(tr(self.lang, "finish_cmd_label"))
            self.extra_edit.setText(self.config_obj.finish_command)
            self.extra_browse.hide()
            self.extra_row.show()
        elif act == "run_app":
            self.extra_lbl.setText(tr(self.lang, "finish_app_label"))
            self.extra_edit.setText(self.config_obj.finish_app_path)
            self.extra_browse.show()
            self.extra_row.show()
        else:
            self.extra_row.hide()

    def _save_extra_inputs(self) -> None:
        if self.engine.copy_end_action == "run_cmd":
            self.config_obj.finish_command = self.extra_edit.text().strip()
        elif self.engine.copy_end_action == "run_app":
            self.config_obj.finish_app_path = self.extra_edit.text().strip()

    def _browse_app(self) -> None:
        p, _ = QFileDialog.getOpenFileName(self, tr(self.lang, "end_run_app"), "", "Applications (*.exe *.bat *.cmd);;All (*.*)")
        if p:
            self.extra_edit.setText(p)
            self.config_obj.finish_app_path = p

    def _toggle_pause(self) -> None:
        if self._waiting_mode:
            if self._staged_sources:
                self._prompt_dest_and_start()
            return
        paused = self.engine.toggle_pause()
        self.pause_btn.setText(tr(self.lang, "btn_resume" if paused else "btn_pause"))
        self.pause_btn.setIcon(load_qt_icon(26 if paused else 25))
        self.wc_pause_btn.setIcon(load_qt_icon(26 if paused else 25))
        self.wc_pause_btn.setToolTip(tr(self.lang, "btn_resume" if paused else "btn_pause"))
        self.wc_bar.set_paused(paused)

    def _apply_speed(self) -> None:
        self.engine.speed_limit_enabled = self.spd_chk.isChecked()
        self.engine.speed_limit_kbps = self.spd_spin.value()

    def _on_policy_changed(self) -> None:
        self.engine.collision_policy = {v: k for k, v in self._col_map}.get(self.col_cb.currentText(), "ask")  # type: ignore[assignment]
        self.engine.error_policy = {v: k for k, v in self._err_map}.get(self.err_cb.currentText(), "ask")  # type: ignore[assignment]

    def _save_defaults(self) -> None:
        self._apply_speed()
        self._on_policy_changed()
        self._save_extra_inputs()
        c = self.config_obj
        c.speed_limit_enabled = self.engine.speed_limit_enabled
        c.speed_limit_kbps = self.engine.speed_limit_kbps
        c.default_collision_policy = self.engine.collision_policy
        c.default_error_policy = self.engine.error_policy
        c.default_copy_end = self.engine.copy_end_action
        c.save()
        show_themed_message(self.host, APP_NAME, tr(self.lang, "save_defaults_msg"), self.config_obj)

    def _set_filter(self, key: str) -> None:
        self._verify_filter = key
        for k, btn in self._filter_btns.items():
            btn.setChecked(k == key)
        self._refresh_error_table(force=True)

    def _on_header_clicked(self, col: int) -> None:
        if self._waiting_mode:
            return
        if self._sort_col == col:
            self._sort_asc = not self._sort_asc
        else:
            self._sort_col = col
            self._sort_asc = True
        for i, base in enumerate(self._col_labels):
            txt = f"{base} {'▲' if self._sort_asc else '▼'}" if i == self._sort_col else base
            self.list_tbl.horizontalHeaderItem(i).setText(txt)
        if col in (1, 2, 3) and hasattr(self.engine, "sort_pending"):
            self.engine.sort_pending(
                {1: "src_name", 2: "size", 3: "dest_path"}[col],  # type: ignore[arg-type]
                reverse=not self._sort_asc,
            )
        self._refresh_list_table(force=True)

    def _selected_engine_indices(self) -> list[int]:
        rows = sorted({idx.row() for idx in self.list_tbl.selectedIndexes()})
        return [self._row_to_engine_idx[r] for r in rows if 0 <= r < len(self._row_to_engine_idx)]

    def _move_sel(self, direction: str) -> None:
        if self._waiting_mode:
            return
        idxs = self._selected_engine_indices()
        if idxs:
            if self._sort_col is not None:
                self._sort_col = None
                for i, base in enumerate(self._col_labels):
                    self.list_tbl.horizontalHeaderItem(i).setText(base)
            self.engine.move_indices(idxs, direction)  # type: ignore[arg-type]
            self._refresh_list_table(force=True)

    def _remove_sel(self) -> None:
        sel_rows = {idx.row() for idx in self.list_tbl.selectedIndexes()}
        if not sel_rows:
            return
        if self._waiting_mode:
            if len(sel_rows) >= self.list_tbl.rowCount():
                self._staged_sources.clear()
            else:
                idxs = self._selected_engine_indices()
                drop_set = set(idxs)
                self._staged_sources = [p for i, p in enumerate(self._staged_sources) if i not in drop_set]
            self._refresh_waiting_table()
            self._sync_waiting_start_btn()
        else:
            if len(sel_rows) >= self.list_tbl.rowCount() > 0:
                self.engine.clear_pending()
            else:
                idxs = self._selected_engine_indices()
                if idxs:
                    self.engine.remove_indices(idxs)
            self._refresh_list_table(force=True)

    def _remove_all(self) -> None:
        if self._waiting_mode:
            self._staged_sources.clear()
            self._refresh_waiting_table()
            self._sync_waiting_start_btn()
        else:
            self.engine.clear_pending()
            self._refresh_list_table(force=True)

    def _add_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, tr(self.lang, "btn_add_files"))
        if paths:
            self.add_waiting_paths([Path(p) for p in paths])

    def _add_folder(self) -> None:
        d = QFileDialog.getExistingDirectory(self, tr(self.lang, "btn_add_folder"))
        if d:
            self.add_waiting_paths([Path(d)])

    def _save_scl(self) -> None:
        out, _ = QFileDialog.getSaveFileName(self, tr(self.lang, "btn_save_list"), "", "Copy List (*.scl)")
        if out:
            self.engine.save_scl(Path(out))

    def _load_scl(self) -> None:
        inp, _ = QFileDialog.getOpenFileName(self, tr(self.lang, "btn_load_list"), "", "Copy List (*.scl)")
        if inp:
            self.engine.load_scl(Path(inp))
            self._refresh_list_table(force=True)

    def _clear_errors(self) -> None:
        for it in self.engine.get_items_snapshot():
            if it.status in ("done", "error", "cancelled", "skipped"):
                self._cleared_log_keys.add((str(it.source), it.status))
        self.engine.clear_errors()
        self._refresh_error_table(force=True)

    def _save_errors(self) -> None:
        out, _ = QFileDialog.getSaveFileName(self, tr(self.lang, "btn_save_log"), "fileslog.txt", "Text files (*.txt)")
        if out:
            errs = self.engine.get_errors_snapshot()
            err_by_target = {e.target: f"[{e.timestamp}] {e.action}: {e.error_text}" for e in errs}
            with open(out, "w", encoding="utf-8") as f:
                for it in self.engine.get_items_snapshot():
                    if it.status in ("done", "error", "cancelled", "skipped"):
                        detail = err_by_target.get(str(it.source), "") or err_by_target.get(str(it.dest), "")
                        f.write(f"[{it.status}] {it.source} -> {it.dest}" + (f" | {detail}" if detail else "") + "\n")

    def _status_display(self, status: str) -> tuple[str, str]:
        L = self.lang
        if status == "done":
            return (tr(L, "st_done"), "done")
        if status in ("error", "cancelled"):
            return (tr(L, "st_stopped"), "stopped")
        if status == "skipped":
            return (tr(L, "st_skipped"), "skipped")
        if status == "copying":
            return (tr(L, "st_copying"), "active")
        return (tr(L, "st_pending"), "pending")

    def _refresh_list_table(self, force: bool = False) -> None:
        if self._waiting_mode:
            return
        if not force and (not self.host.is_unfolded or self.tabs.currentIndex() != 0):
            return
        items = self.engine.get_items_snapshot()
        # Keep ONLY pending (waiting) items in Copy list — active copying file is shown in the top Progress card
        pending_items = [(i, it) for i, it in enumerate(items) if it.status == "pending"]
        sig = (
            len(pending_items),
            tuple(str(it.source) for _, it in pending_items[:40]),
            self._sort_col,
            self._sort_asc,
            (self.config_obj.theme_style, self.config_obj.theme_mode, self.config_obj.custom_accent_color),
            self.lang,
        )
        if not force and sig == self._last_items_sig:
            return
        self._last_items_sig = sig

        # Preserve selected source paths across live table refreshes
        selected_sources: set[str] = set()
        for idx in self.list_tbl.selectedIndexes():
            if idx.column() == 1:
                it_cell = self.list_tbl.item(idx.row(), 1)
                if it_cell is not None:
                    selected_sources.add(it_cell.text())

        indexed = pending_items
        if self._sort_col is not None:
            col = self._sort_col
            if col == 0:
                indexed.sort(key=lambda p: self._status_display(p[1].status)[0], reverse=not self._sort_asc)
            elif col == 1:
                indexed.sort(key=lambda p: p[1].source.name.lower(), reverse=not self._sort_asc)
            elif col == 2:
                indexed.sort(key=lambda p: p[1].size, reverse=not self._sort_asc)
            elif col == 3:
                indexed.sort(key=lambda p: str(p[1].dest).lower(), reverse=not self._sort_asc)

        c = self.config_obj
        unit = c.size_unit
        visible_rows = indexed[:250]
        self.list_tbl.setUpdatesEnabled(False)
        try:
            self.list_tbl.setRowCount(len(visible_rows))
            self._row_to_engine_idx = []
            for row, (eng_idx, it) in enumerate(visible_rows):
                self._row_to_engine_idx.append(eng_idx)
                badge_lbl, _bkt = self._status_display(it.status)
                st_item = QTableWidgetItem(badge_lbl)
                st_item.setIcon(get_status_badge_qicon(it.status, c.theme_style, c.theme_mode, c.custom_accent_color))
                src_s = str(it.source)
                dst_s = str(it.dest)
                src_item = QTableWidgetItem(src_s)
                src_item.setToolTip(src_s)
                dst_item = QTableWidgetItem(dst_s)
                dst_item.setToolTip(dst_s)
                sz_item = QTableWidgetItem(format_bytes(it.size, unit))
                sz_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.list_tbl.setItem(row, 0, st_item)
                self.list_tbl.setItem(row, 1, src_item)
                self.list_tbl.setItem(row, 2, sz_item)
                self.list_tbl.setItem(row, 3, dst_item)
                if src_s in selected_sources:
                    self.list_tbl.selectRow(row)
        finally:
            self.list_tbl.setUpdatesEnabled(True)

    def _refresh_error_table(self, force: bool = False) -> None:
        if self._waiting_mode:
            return
        if not force and (not self.host.is_unfolded or self.tabs.currentIndex() != 1):
            return
        items = self.engine.get_items_snapshot()
        errs = self.engine.get_errors_snapshot()
        processed = [
            it
            for it in items
            if it.status in ("done", "error", "cancelled", "skipped")
            and (not it.is_dir or it.status != "done")
            and (str(it.source), it.status) not in self._cleared_log_keys
        ]
        sig = (
            len(processed),
            len(errs),
            str(processed[-1].source) if processed else "",
            self._verify_filter,
            self.config_obj.theme_style,
            self.config_obj.theme_mode,
            self.config_obj.custom_accent_color,
            self.lang,
        )
        if not force and sig == self._last_log_sig:
            return
        self._last_log_sig = sig

        done_cnt = sum(1 for it in processed if it.status == "done")
        stop_cnt = sum(1 for it in processed if it.status in ("error", "cancelled"))
        skip_cnt = sum(1 for it in processed if it.status == "skipped")
        self.verify_summary_lbl.setText(f"✓ {done_cnt}   ✕ {stop_cnt}   ⊘ {skip_cnt}")

        err_by_target: dict[str, str] = {}
        for e in errs:
            err_by_target[e.target] = f"[{e.timestamp}] {e.action}: {e.error_text}"

        if self._verify_filter != "all":
            filtered = [it for it in processed if self._status_display(it.status)[1] == self._verify_filter]
        else:
            filtered = processed

        c = self.config_obj
        unit = c.size_unit
        visible_rows = filtered[-250:] if len(filtered) > 250 else filtered
        self.err_tbl.setUpdatesEnabled(False)
        try:
            self.err_tbl.setRowCount(len(visible_rows))
            for r, it in enumerate(visible_rows):
                badge_lbl, _bkt = self._status_display(it.status)
                st_item = QTableWidgetItem(badge_lbl)
                st_item.setIcon(get_status_badge_qicon(it.status, c.theme_style, c.theme_mode, c.custom_accent_color))
                sz_item = QTableWidgetItem(format_bytes(it.size, unit))
                sz_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                detail = err_by_target.get(str(it.source), "") or err_by_target.get(str(it.dest), "")
                if it.bad_bytes > 0:
                    salv = f"Salvaged ({format_bytes(it.bad_bytes, unit)} zero-filled)"
                    detail = f"{salv} | {detail}" if detail else salv
                elif not detail and it.status == "done":
                    detail = tr(self.lang, "flt_done")
                elif not detail and it.status == "skipped":
                    detail = tr(self.lang, "flt_skipped")
                src_s = str(it.source)
                dst_s = str(it.dest)
                src_item = QTableWidgetItem(src_s)
                src_item.setToolTip(src_s)
                dst_item = QTableWidgetItem(dst_s)
                dst_item.setToolTip(dst_s)
                det_item = QTableWidgetItem(detail)
                det_item.setToolTip(detail)
                self.err_tbl.setItem(r, 0, st_item)
                self.err_tbl.setItem(r, 1, src_item)
                self.err_tbl.setItem(r, 2, sz_item)
                self.err_tbl.setItem(r, 3, dst_item)
                self.err_tbl.setItem(r, 4, det_item)
        finally:
            self.err_tbl.setUpdatesEnabled(True)

    def _poll_stats(self) -> None:
        if self._waiting_mode:
            return
        with self.engine._lock:
            st = self.engine.stats
            state = st.state
            cur_idx = st.current_index
            tot_files = st.total_files
            f_bytes = st.current_file_bytes
            f_total = st.current_file_total
            t_bytes = st.total_bytes_copied
            t_total = st.total_bytes
            spd = st.speed_bps
            eta = st.eta_seconds
            c_src = st.current_source
            c_dst = st.current_dest
            l_fld = st.listing_folder

        unit = self.config_obj.size_unit
        if state == "listing":
            self.from_lbl.setText(f"{tr(self.lang, 'from_label')} {tr(self.lang, 'state_listing')} {l_fld}")
        else:
            self.from_lbl.setText(f"{tr(self.lang, 'from_label')} {c_src}")
            self.to_lbl.setText(f"{tr(self.lang, 'to_label')} {c_dst}")

        self.all_lbl.setText(tr(self.lang, "file_progress", idx=cur_idx, total=tot_files, size=format_bytes(t_total, unit)))
        cur_name = Path(c_src).name if c_src else ""
        self.file_lbl.setText(f"{cur_name} ({format_bytes(f_total, unit)})" if cur_name else "")

        eta_str = tr(self.lang, "remaining", eta=format_duration(eta))
        self.gg_all.set_progress(t_bytes if t_total > 0 else (100 if state == "done" else 0), max(1, t_total) if t_total > 0 else 100, eta_str)
        self.gg_file.set_progress(f_bytes if f_total > 0 else (100 if state == "done" else 0), max(1, f_total) if f_total > 0 else 100)
        self.speed_lbl.setText(format_speed(spd))

        pct = int(round((t_bytes / t_total) * 100)) if t_total > 0 else (100 if state == "done" else 0)
        self.host.update_pane_tab_title(self, f"{self.short_label} ({pct}%)")

        # Update Windows Copy Mimic widgets
        is_paused = self.engine.is_paused
        spd_txt = format_speed(0.0 if is_paused else spd)
        self.wc_bar.set_paused(is_paused)
        self.wc_bar.set_progress(t_bytes if t_total > 0 else (100 if state == "done" else 0), max(1, t_total) if t_total > 0 else 100, "")
        if is_paused:
            self.wc_pct_lbl.setText(tr(self.lang, "wc_paused_pct", pct=pct))
        elif spd > 0:
            self.wc_pct_lbl.setText(tr(self.lang, "wc_complete_speed", pct=pct, speed=spd_txt))
        else:
            self.wc_pct_lbl.setText(tr(self.lang, "wc_complete", pct=pct))
        rem_items = max(0, tot_files - cur_idx)
        rem_bytes = max(0, t_total - t_bytes)
        dest_short = Path(c_dst).parent.name if c_dst else (Path(self.engine.dest_dir).name or str(self.engine.dest_dir))
        verb = "Moving" if self.mode == "move" else "Copying"
        self.wc_headline_lbl.setText(f"{verb} {tot_files} items → {dest_short}" if tot_files else self.short_label)
        self.wc_name_v.setText(cur_name or l_fld)
        self.wc_time_v.setText(format_duration(eta))
        self.wc_items_v.setText(f"{rem_items} ({format_bytes(rem_bytes, unit)})")
        self.wc_graph.push_sample(spd, tr(self.lang, "wc_speed", speed=spd_txt), paused=is_paused)

        self._sync_remote_list_flag()
        self._refresh_list_table()
        self._refresh_error_table()

        if self.engine.is_finished and not self._finished_handled:
            self._finished_handled = True
            self._poll_timer.stop()
            self._refresh_list_table(force=True)
            self._refresh_error_table(force=True)
            self.pause_btn.setEnabled(False)
            self.skip_btn.setEnabled(False)
            self.wc_pause_btn.setEnabled(False)
            self.wc_skip_btn.setEnabled(False)

            end_act = self.engine.copy_end_action
            self._save_extra_inputs()
            cmd = self.config_obj.finish_command.strip()
            app_path = self.config_obj.finish_app_path.strip()

            if state == "cancelled":
                self.host.close_pane(self)
                return

            err_count = len(self.engine.get_errors_snapshot())
            has_errors = state == "done_errors" or err_count > 0

            if self.config_obj.play_finish_sound and os.name == "nt":
                def _beep(err: bool = has_errors) -> None:
                    try:
                        import winsound

                        winsound.MessageBeep(winsound.MB_ICONEXCLAMATION if err else winsound.MB_OK)
                    except Exception:
                        pass

                threading.Thread(target=_beep, daemon=True).start()

            if self.config_obj.show_finish_toast:
                toast_title = (
                    tr(self.lang, "toast_finished_err", n=err_count)
                    if has_errors
                    else tr(self.lang, "toast_finished")
                )
                toast = FinishToast(toast_title, f"{self.short_label} → {self.engine.dest_dir}", has_errors, self.config_obj, duration_ms=3000)
                toast.show()

            if self.host.on_finish_action:
                self.host.on_finish_action(self, end_act, cmd, app_path)
            else:
                if end_act == "run_cmd" and cmd:
                    try:
                        subprocess.Popen(cmd, shell=True)
                    except OSError:
                        pass
                elif end_act == "run_app" and app_path:
                    try:
                        subprocess.Popen([app_path])
                    except OSError:
                        pass

            if end_act in ("close_app", "close") or (end_act in ("keep_open_on_error", "start_paused") and not has_errors):
                self.host.close_pane(self)
                return

            if has_errors:
                self.host.update_pane_tab_title(self, f"⚠ {self.short_label}")
                self.tabs.setCurrentIndex(1)
                if not self.host.is_unfolded:
                    self.host.toggle_fold()
                if self.config_obj.theme_style == "win_copy" and not self.host.is_wc_extended:
                    self.host.toggle_wc_extended()

    def _ask_on_ui(self, fn: Callable[[], object]) -> object:
        ev = threading.Event()
        box: list[object] = []
        self._invoker.run_req.emit(fn, box, ev)
        ev.wait()
        return box[0]

    def _on_collision_bg(self, item: CopyItem, dest: Path) -> CollisionDecision:
        def _show() -> CollisionDecision:
            dlg = CollisionDialog(self.host, item, dest, self.lang, self.config_obj.size_unit, config=self.config_obj)
            dlg.exec()
            dec = dlg.decision
            if dec.always:
                lbl = dict(self._col_map).get(dec.action)  # type: ignore[arg-type]
                if lbl:
                    self.col_cb.setCurrentText(lbl)
            return dec

        return self._ask_on_ui(_show)  # type: ignore[return-value]

    def _on_error_bg(self, item: CopyItem, action_name: str, error_text: str) -> ErrorDecision:
        def _show() -> ErrorDecision:
            dlg = CopyErrorDialog(self.host, item, action_name, error_text, self.lang, config=self.config_obj)
            dlg.exec()
            dec = dlg.decision
            if dec.always:
                lbl = dict(self._err_map).get(dec.action)  # type: ignore[arg-type]
                if lbl:
                    self.err_cb.setCurrentText(lbl)
            return dec

        return self._ask_on_ui(_show)  # type: ignore[return-value]

    def _on_disk_space_bg(self, issues: list[DiskSpaceIssue]) -> bool:
        def _show() -> bool:
            dlg = DiskSpaceDialog(self.host, issues, self.lang, self.config_obj.size_unit, config=self.config_obj)
            dlg.exec()
            return dlg.proceed

        return bool(self._ask_on_ui(_show))

    def shutdown(self) -> None:
        self._poll_timer.stop()
        if not self._waiting_mode and not self.engine.is_finished:
            self.engine.cancel()


class CopyWindow(FramelessWindow):
    """Tabbed Multi-Copy Window hosting one or more CopyTaskPanes (with right-click tab detach)."""

    def __init__(
        self,
        mode: TaskMode,
        sources: list[Path],
        dest_dir: Path | None,
        config: AppConfig,
        on_close_callback: Callable[["CopyWindow"], None] | None = None,
        on_finish_action: Callable[["CopyTaskPane", CopyEndAction, str, str], None] | None = None,
        on_config_applied: Callable[[], None] | None = None,
        on_window_spawned: Callable[["CopyWindow"], None] | None = None,
        start_paused: bool = False,
        existing_pane: CopyTaskPane | None = None,
        custom_engine: Any = None,
        custom_title: str = "",
        custom_short_label: str = "",
    ) -> None:
        super().__init__(None)
        self.config_obj = config
        self.lang = config.language
        self.mode = mode
        self.on_close_callback = on_close_callback
        self.on_finish_action = on_finish_action
        self._on_config_applied = on_config_applied
        self._on_window_spawned = on_window_spawned
        self._panes: list[CopyTaskPane] = []
        self._unfolded = True
        self._wc_extended = False
        self._unfolded_height = max(560, config.window_height)

        self._root_lay, _, self._title_lbl_ref = self._init_frameless_shell(
            f"{APP_NAME} {APP_VERSION}", config, resizable=True, always_on_top=bool(config.always_on_top)
        )
        self.setMinimumSize(600, 240)
        w = max(640, config.window_width)
        h = max(520, config.window_height)
        self._unfolded_height = h
        self.resize(w, h)
        if config.save_position and config.window_left >= 0 and config.window_top >= 0:
            self.move(config.window_left, config.window_top)

        self.transfer_tabs = QTabWidget(self)
        self.transfer_tabs.setTabsClosable(True)
        self.transfer_tabs.setDocumentMode(True)
        self.transfer_tabs.tabCloseRequested.connect(self._on_tab_close_requested)
        self.transfer_tabs.currentChanged.connect(self._on_active_tab_changed)
        tbar = self.transfer_tabs.tabBar()
        tbar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        tbar.customContextMenuRequested.connect(self._on_tab_context_menu)
        self._root_lay.addWidget(self.transfer_tabs, 1)

        if existing_pane is not None:
            self.attach_pane(existing_pane)
        else:
            self.add_transfer(
                mode,
                sources,
                dest_dir,
                start_paused=start_paused,
                custom_engine=custom_engine,
                custom_title=custom_title,
                custom_short_label=custom_short_label,
            )

        is_waiting = bool(self._panes and self._panes[0]._waiting_mode)
        if config.theme_style == "win_copy" and not is_waiting:
            self._unfolded = True
            self._wc_extended = False
            for p in self._panes:
                p.set_folded(False)
            self._apply_wc_stage1_height()
        elif config.start_compact and not is_waiting:
            self._unfolded = True
            self.toggle_fold()
        else:
            self.setMinimumHeight(500)

        if config.start_minimized and not is_waiting:
            self.showMinimized()

        self.setAcceptDrops(True)
        self.apply_qt_theme(self.config_obj)

    @property
    def is_unfolded(self) -> bool:
        return self._unfolded

    @property
    def is_wc_extended(self) -> bool:
        return self._wc_extended

    @property
    def engine(self) -> CopyEngine | RemoteCopyAdapter:
        p = self.active_pane()
        if p is not None:
            return p.engine
        return self._panes[0].engine

    def all_panes(self) -> list[CopyTaskPane]:
        return list(self._panes)

    def has_active_transfers(self) -> bool:
        return any((not p._waiting_mode) and (not p.engine.is_finished) for p in self._panes)

    def active_pane(self) -> CopyTaskPane | None:
        w = self.transfer_tabs.currentWidget()
        return w if isinstance(w, CopyTaskPane) else (self._panes[0] if self._panes else None)

    def attach_pane(self, pane: CopyTaskPane) -> None:
        pane.host = self
        pane.setParent(self.transfer_tabs)
        pane.set_folded(not self._unfolded)
        self._panes.append(pane)
        idx = self.transfer_tabs.addTab(pane, pane.short_label)
        self.transfer_tabs.setCurrentIndex(idx)
        self._sync_tab_bar_visibility()
        self._sync_window_title()
        self.apply_qt_theme(self.config_obj)

    def add_transfer(
        self,
        mode: TaskMode,
        sources: list[Path],
        dest_dir: Path | None,
        start_paused: bool = False,
        custom_engine: Any = None,
        custom_title: str = "",
        custom_short_label: str = "",
    ) -> CopyTaskPane:
        pane = CopyTaskPane(
            self,
            mode,
            sources,
            dest_dir,
            self.config_obj,
            start_paused=start_paused,
            custom_engine=custom_engine,
            custom_title=custom_title,
            custom_short_label=custom_short_label,
        )
        if pane._waiting_mode and not self._unfolded:
            self.toggle_fold()
        pane.set_folded(not self._unfolded)
        self._panes.append(pane)
        idx = self.transfer_tabs.addTab(pane, pane.short_label)
        self.transfer_tabs.setCurrentIndex(idx)
        self._sync_tab_bar_visibility()
        self._sync_window_title()
        self.apply_qt_theme(self.config_obj)
        if not self._unfolded:
            self._apply_folded_height()
        return pane

    def _on_tab_context_menu(self, pos: QPoint) -> None:
        idx = self.transfer_tabs.tabBar().tabAt(pos)
        if idx < 0 or len(self._panes) <= 1:
            return
        w = self.transfer_tabs.widget(idx)
        if not isinstance(w, CopyTaskPane):
            return
        menu = QMenu(self)
        act_sep = menu.addAction(tr(self.config_obj.language, "detach_tab"))
        chosen = menu.exec(self.transfer_tabs.tabBar().mapToGlobal(pos))
        if chosen is act_sep:
            self._detach_pane(w)

    def _detach_pane(self, pane: CopyTaskPane) -> None:
        if pane not in self._panes or len(self._panes) <= 1:
            return
        idx = self.transfer_tabs.indexOf(pane)
        if idx >= 0:
            self.transfer_tabs.removeTab(idx)
        self._panes.remove(pane)
        self._sync_tab_bar_visibility()
        self._sync_window_title()

        new_win = CopyWindow(
            mode=pane.mode,
            sources=[],
            dest_dir=None,
            config=self.config_obj,
            on_close_callback=self.on_close_callback,
            on_finish_action=self.on_finish_action,
            on_config_applied=self._on_config_applied,
            on_window_spawned=self._on_window_spawned,
            existing_pane=pane,
        )
        new_win.move(self.x() + 30, self.y() + 30)
        new_win.show()
        if self._on_window_spawned:
            self._on_window_spawned(new_win)

    def _sync_tab_bar_visibility(self) -> None:
        self.transfer_tabs.tabBar().setVisible(len(self._panes) > 1)

    def _sync_window_title(self) -> None:
        p = self.active_pane()
        if p is not None:
            title = p.full_title if len(self._panes) == 1 else f"{APP_NAME} {APP_VERSION} — {len(self._panes)} ({p.short_label})"
            self.setWindowTitle(title)
            self._title_lbl_ref.setText(title)

    def update_pane_tab_title(self, pane: CopyTaskPane, text: str) -> None:
        idx = self.transfer_tabs.indexOf(pane)
        if idx >= 0:
            self.transfer_tabs.setTabText(idx, text)

    def _on_active_tab_changed(self, _idx: int) -> None:
        self._sync_window_title()

    def _on_tab_close_requested(self, idx: int) -> None:
        w = self.transfer_tabs.widget(idx)
        if isinstance(w, CopyTaskPane):
            self.close_pane(w)

    def close_pane(self, pane: CopyTaskPane) -> None:
        if pane not in self._panes:
            return
        pane.shutdown()
        idx = self.transfer_tabs.indexOf(pane)
        if idx >= 0:
            self.transfer_tabs.removeTab(idx)
        self._panes.remove(pane)
        pane.deleteLater()
        if not self._panes:
            self.close()
        else:
            self._sync_tab_bar_visibility()
            self._sync_window_title()

    def set_always_on_top(self, checked: bool) -> None:
        self.config_obj.always_on_top = checked
        self.config_obj.save()
        self.apply_always_on_top(checked)
        for p in self._panes:
            for chk in (p.topmost_chk, p.wc_topmost_chk):
                chk.blockSignals(True)
                chk.setChecked(checked)
                chk.blockSignals(False)

    def on_embedded_config_applied(self) -> None:
        self.refresh_theme()
        if self._on_config_applied:
            self._on_config_applied()

    def refresh_theme(self) -> None:
        self.lang = self.config_obj.language
        self.setLayoutDirection(
            Qt.LayoutDirection.RightToLeft if self.lang == "العربية" else Qt.LayoutDirection.LeftToRight
        )
        self.apply_qt_theme(self.config_obj)
        self.apply_always_on_top(bool(self.config_obj.always_on_top))
        for p in self._panes:
            p.refresh_theme()
        if not self._unfolded:
            self._apply_folded_height()
        elif self.config_obj.theme_style == "win_copy" and not self._wc_extended:
            self._apply_wc_stage1_height()

    def _apply_folded_height(self) -> None:
        p = self.active_pane()
        if self.config_obj.theme_style == "win_copy":
            self._apply_wc_stage1_height()
            return
        card_h = max(210, p.prog_card.sizeHint().height()) if p is not None else 220
        tb_h = 0 if self._is_native_chrome else self._title_bar.height()
        tab_h = self.transfer_tabs.tabBar().sizeHint().height() + 8 if len(self._panes) > 1 else 0
        compact_h = tb_h + card_h + tab_h + (28 if self._is_native_chrome else 44)
        self.setMaximumHeight(16777215)
        self.setMinimumHeight(compact_h)
        self.resize(max(620, self.width()), compact_h)

    def _apply_wc_stage1_height(self) -> None:
        p = self.active_pane()
        if p is not None and p.layout() is not None:
            p.layout().activate()
        card_h = max(315, p.win_copy_panel.sizeHint().height()) if p is not None else 325
        tb_h = 0 if self._is_native_chrome else self._title_bar.height()
        tab_h = self.transfer_tabs.tabBar().sizeHint().height() + 8 if len(self._panes) > 1 else 0
        st1_h = tb_h + card_h + tab_h + 26
        self.setMaximumHeight(16777215)
        self.setMinimumHeight(st1_h)
        self.resize(max(600, self.width()), st1_h)

    def toggle_fold(self) -> None:
        if self.config_obj.theme_style == "win_copy":
            self.toggle_wc_extended()
            return
        if self._unfolded:
            self._unfolded_height = max(520, self.height())
            self._unfolded = False
            for p in self._panes:
                p.set_folded(True)
            self._apply_folded_height()
        else:
            self._unfolded = True
            self.setMaximumHeight(16777215)
            for p in self._panes:
                p.set_folded(False)
            self.setMinimumHeight(500)
            self.resize(max(640, self.width()), max(520, self._unfolded_height))

    def toggle_wc_extended(self) -> None:
        self._unfolded = True
        self._wc_extended = not self._wc_extended
        for p in self._panes:
            p.set_folded(False)
        self.setMaximumHeight(16777215)
        if self._wc_extended:
            self.setMinimumHeight(620)
            self.resize(max(650, self.width()), max(680, self._unfolded_height))
        else:
            self._unfolded_height = max(680, self.height())
            self._apply_wc_stage1_height()

    # ------------------------------------------------------------------ drag & drop
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # type: ignore[override]
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self._show_drop_overlay()
        else:
            event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:  # type: ignore[override]
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:  # type: ignore[override]
        self._hide_drop_overlay()

    def dropEvent(self, event: QDropEvent) -> None:  # type: ignore[override]
        self._hide_drop_overlay()
        paths = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
        if not paths:
            event.ignore()
            return
        event.acceptProposedAction()
        pane = self.active_pane()
        if pane is not None and pane._waiting_mode:
            pane.add_waiting_paths(paths)
            return
        self._show_drop_menu(paths, event.position().toPoint())

    def _overlay_rect(self):
        shell = getattr(self, "_shell", None)
        if shell is not None and shell.width() > 0 and shell.height() > 0:
            return shell.geometry()
        return self.rect()

    def _show_drop_overlay(self) -> None:
        if not hasattr(self, "_drop_overlay"):
            ov = QFrame(self)
            ov.setObjectName("dropOverlay")
            ov.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            ov.setStyleSheet(
                "QFrame#dropOverlay {"
                "  background: rgba(0, 120, 212, 0.14);"
                "  border: 2px dashed rgba(0, 120, 212, 0.75);"
                "  border-radius: 14px;"
                "}"
            )
            lbl = QLabel(tr(self.lang, "drop_overlay"), ov)
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet("color: rgba(0,120,212,0.9); font-size: 15px; font-weight: 700; background: transparent; border: none;")
            inner = QVBoxLayout(ov)
            inner.addStretch(1)
            inner.addWidget(lbl)
            inner.addStretch(1)
            self._drop_overlay: QFrame = ov
            self._drop_lbl: QLabel = lbl
        self._drop_lbl.setText(tr(self.lang, "drop_overlay"))
        self._drop_overlay.setGeometry(self._overlay_rect())
        self._drop_overlay.raise_()
        self._drop_overlay.show()

    def _hide_drop_overlay(self) -> None:
        if hasattr(self, "_drop_overlay"):
            self._drop_overlay.hide()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        if hasattr(self, "_drop_overlay") and self._drop_overlay.isVisible():
            self._drop_overlay.setGeometry(self._overlay_rect())

    def _show_drop_menu(self, paths: list[Path], pos: QPoint) -> None:
        pane = self.active_pane()
        if pane is None:
            return
        n = len(paths)
        label = paths[0].name if n == 1 else f"{n} items"

        menu = QMenu(self)
        hdr = QAction(label, menu)
        hdr.setEnabled(False)
        menu.addAction(hdr)
        menu.addSeparator()

        has_net_drop = any(is_network_path(p) for p in paths)
        can_add_same = not (has_net_drop and isinstance(pane.engine, RemoteCopyAdapter))
        act_same = QAction(load_qt_icon(1), tr(self.lang, "drop_add_same", folder=Path(pane.engine.dest_dir).name), menu)
        act_same.setEnabled(can_add_same)
        act_tab = QAction(load_qt_icon(26), tr(self.lang, "drop_new_tab"), menu)

        menu.addAction(act_same)
        menu.addAction(act_tab)

        chosen = menu.exec(self.mapToGlobal(pos))
        if chosen is act_same:
            pane.engine.add_paths(paths)
            pane._refresh_list_table(force=True)
        elif chosen is act_tab:
            self.add_transfer(pane.mode, paths, Path(pane.engine.dest_dir), start_paused=True)

    # ------------------------------------------------------------------ close
    def closeEvent(self, event) -> None:  # type: ignore[override]
        for p in list(self._panes):
            p.shutdown()
        if self.config_obj.save_position:
            self.config_obj.window_left = self.x()
            self.config_obj.window_top = self.y()
        if self.config_obj.save_size and self._unfolded:
            self.config_obj.window_width = self.width()
            self.config_obj.window_height = self.height()
        self.config_obj.save()
        if self.on_close_callback:
            self.on_close_callback(self)
        super().closeEvent(event)
