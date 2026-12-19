"""3-Step FTP / FTPS Transfer Wizard Dialog for FlashCopier 1.2."""

from __future__ import annotations

import ftplib
import posixpath
import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Qt, Signal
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
    QListWidget,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from config import APP_NAME, APP_VERSION, AppConfig
from engine import format_bytes
from ftp_engine import (
    FtpCopyEngine,
    FtpDirection,
    FtpProfile,
    RemoteEntry,
    connect_ftp,
    delete_ftp_profile,
    list_remote_dir,
    load_ftp_profiles,
    save_ftp_profile,
)
from i18n import tr
from qt_dialogs import show_themed_message
from qt_theme import FramelessDialog


class _FtpUiSignals(QObject):
    connect_done = Signal(object, str, object, str)  # (ftp_obj, path, entries, err)
    list_done = Signal(str, object, str)  # (path, entries, err)
    dst_connect_done = Signal(object, str, object, str)


class FtpTransferWizardDialog(FramelessDialog):
    """Tray-launched 3-step FTP / FTPS Copy Wizard (FTP->Local, Local->FTP, FTP->FTP)."""

    def __init__(self, parent: QWidget | None, config: AppConfig) -> None:
        super().__init__(parent)
        self.config_obj = config
        self.lang = config.language
        self._profiles: list[FtpProfile] = load_ftp_profiles()
        self._direction: FtpDirection = "ftp_to_local"

        self._src_ftp: ftplib.FTP | None = None
        self._src_profile: FtpProfile | None = None
        self._src_cur_path: str = "/"
        self._src_entries: list[RemoteEntry] = []
        self._local_sources: list[Path] = []

        self._dst_ftp: ftplib.FTP | None = None
        self._dst_profile: FtpProfile | None = None
        self._dst_cur_path: str = "/"

        self.result_engine: FtpCopyEngine | None = None
        self.result_title: str = ""
        self.result_short_label: str = ""

        self._sig = _FtpUiSignals(self)
        self._sig.connect_done.connect(self._on_src_connect_done, Qt.ConnectionType.QueuedConnection)
        self._sig.list_done.connect(self._on_src_list_done, Qt.ConnectionType.QueuedConnection)
        self._sig.dst_connect_done.connect(self._on_dst_connect_done, Qt.ConnectionType.QueuedConnection)

        L = self.lang
        lay, _, _ = self._init_frameless_shell(
            f"{APP_NAME} {APP_VERSION} — {tr(L, 'ftp_wizard_title')}", config, resizable=True
        )
        self.resize(680, 520)

        # Direction selector row
        dir_row = QHBoxLayout()
        dir_row.setSpacing(6)
        self._dir_btns: dict[FtpDirection, QPushButton] = {}
        for dkey, tkey in (
            ("ftp_to_local", "ftp_dir_dl"),
            ("local_to_ftp", "ftp_dir_ul"),
            ("ftp_to_ftp", "ftp_dir_s2s"),
        ):
            b = QPushButton(tr(L, tkey), self)
            b.setCheckable(True)
            b.setChecked(dkey == "ftp_to_local")
            if dkey == "ftp_to_local":
                b.setProperty("role", "primary")
            b.clicked.connect(lambda _c=False, k=dkey: self._set_direction(k))  # type: ignore[arg-type]
            self._dir_btns[dkey] = b  # type: ignore[index]
            dir_row.addWidget(b, 1)
        lay.addLayout(dir_row)

        self.stack = QStackedWidget(self)
        lay.addWidget(self.stack, 1)

        self._build_step1_connect()
        self._build_step2_source()
        self._build_step3_dest()

        # Footer navigation
        foot = QHBoxLayout()
        self.status_lbl = QLabel("", self)
        self.status_lbl.setProperty("muted", True)
        foot.addWidget(self.status_lbl, 1)

        self.btn_back = QPushButton(tr(L, "ftp_back"), self)
        self.btn_back.clicked.connect(self._go_back)
        self.btn_back.hide()
        foot.addWidget(self.btn_back)

        self.btn_next = QPushButton(tr(L, "ftp_connect"), self)
        self.btn_next.setProperty("role", "primary")
        self.btn_next.clicked.connect(self._go_next)
        foot.addWidget(self.btn_next)

        b_cancel = QPushButton(tr(L, "btn_cancel"), self)
        b_cancel.clicked.connect(self.reject)
        foot.addWidget(b_cancel)
        lay.addLayout(foot)

        self._refresh_preset_combos()
        self._sync_step_ui()

    # ------------------------------------------------------------------ Steps UI
    def _build_step1_connect(self) -> None:
        L = self.lang
        w = QWidget(self)
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 6, 0, 0)

        gb = QGroupBox(tr(L, "ftp_wizard_title"), w)
        gl = QGridLayout(gb)
        gl.setHorizontalSpacing(10)
        gl.setVerticalSpacing(8)

        self.src_preset_cb = QComboBox(gb)
        self.src_preset_cb.currentIndexChanged.connect(self._on_src_preset_changed)
        self.src_del_preset_btn = QPushButton(tr(L, "ftp_delete_preset"), gb)
        self.src_del_preset_btn.clicked.connect(self._delete_src_preset)
        prow = QHBoxLayout()
        prow.addWidget(self.src_preset_cb, 1)
        prow.addWidget(self.src_del_preset_btn)

        self.src_host = QLineEdit(gb)
        self.src_host.setPlaceholderText("ftp.example.com")
        self.src_port = QSpinBox(gb)
        self.src_port.setRange(1, 65535)
        self.src_port.setValue(21)
        self.src_proto = QComboBox(gb)
        self.src_proto.addItems([tr(L, "ftp_ftps"), tr(L, "ftp_ftp_plain")])
        self.src_user = QLineEdit(gb)
        self.src_pass = QLineEdit(gb)
        self.src_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.src_save_chk = QCheckBox(tr(L, "ftp_save_preset"), gb)
        self.src_save_chk.setChecked(True)

        gl.addWidget(QLabel(tr(L, "ftp_preset"), gb), 0, 0)
        gl.addLayout(prow, 0, 1, 1, 3)
        gl.addWidget(QLabel(tr(L, "ftp_host"), gb), 1, 0)
        gl.addWidget(self.src_host, 1, 1, 1, 3)
        gl.addWidget(QLabel(tr(L, "ftp_port"), gb), 2, 0)
        gl.addWidget(self.src_port, 2, 1)
        gl.addWidget(QLabel(tr(L, "ftp_protocol"), gb), 2, 2)
        gl.addWidget(self.src_proto, 2, 3)
        gl.addWidget(QLabel(tr(L, "ftp_user"), gb), 3, 0)
        gl.addWidget(self.src_user, 3, 1, 1, 3)
        gl.addWidget(QLabel(tr(L, "ftp_pass"), gb), 4, 0)
        gl.addWidget(self.src_pass, 4, 1, 1, 3)
        gl.addWidget(self.src_save_chk, 5, 0, 1, 4)

        lay.addWidget(gb)
        lay.addStretch(1)
        self.stack.addWidget(w)

    def _build_step2_source(self) -> None:
        L = self.lang
        w = QWidget(self)
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 6, 0, 0)
        lay.setSpacing(8)

        # Remote browser container (used for ftp_to_local & ftp_to_ftp)
        self.remote_src_box = QWidget(w)
        rl = QVBoxLayout(self.remote_src_box)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(6)

        bar = QHBoxLayout()
        self.btn_up = QPushButton(f"↑ {tr(L, 'ftp_up')}", self.remote_src_box)
        self.btn_up.clicked.connect(self._go_remote_up)
        self.remote_path_edit = QLineEdit("/", self.remote_src_box)
        self.remote_path_edit.returnPressed.connect(lambda: self._load_remote_dir(self.remote_path_edit.text().strip() or "/"))
        bar.addWidget(self.btn_up)
        bar.addWidget(self.remote_path_edit, 1)
        rl.addLayout(bar)

        self.remote_tbl = QTableWidget(0, 4, self.remote_src_box)
        self.remote_tbl.setHorizontalHeaderLabels(["", tr(L, "wc_name").rstrip(":"), tr(L, "col_size"), "Modified"])
        self.remote_tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.remote_tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.remote_tbl.verticalHeader().setVisible(False)
        hdr = self.remote_tbl.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.remote_tbl.setColumnWidth(0, 32)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.remote_tbl.cellDoubleClicked.connect(self._on_remote_double_clicked)
        rl.addWidget(self.remote_tbl, 1)
        lay.addWidget(self.remote_src_box, 1)

        # Local source picker container (used for local_to_ftp)
        self.local_src_box = QWidget(w)
        ll = QVBoxLayout(self.local_src_box)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(6)
        lbar = QHBoxLayout()
        b_af = QPushButton(tr(L, "ftp_add_files"), self.local_src_box)
        b_af.clicked.connect(self._add_local_files)
        b_ad = QPushButton(tr(L, "ftp_add_folder"), self.local_src_box)
        b_ad.clicked.connect(self._add_local_folder)
        b_rm = QPushButton(tr(L, "cfg_remove"), self.local_src_box)
        b_rm.clicked.connect(self._remove_local_sel)
        lbar.addWidget(b_af)
        lbar.addWidget(b_ad)
        lbar.addWidget(b_rm)
        lbar.addStretch(1)
        ll.addLayout(lbar)

        self.local_list = QListWidget(self.local_src_box)
        self.local_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        ll.addWidget(self.local_list, 1)
        lay.addWidget(self.local_src_box, 1)
        self.local_src_box.hide()

        self.stack.addWidget(w)

    def _build_step3_dest(self) -> None:
        L = self.lang
        w = QWidget(self)
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 6, 0, 0)
        lay.setSpacing(10)

        # Local destination group (for ftp_to_local)
        self.dst_local_gb = QGroupBox(tr(L, "ftp_dest_local"), w)
        dl = QHBoxLayout(self.dst_local_gb)
        self.dst_local_edit = QLineEdit(str(Path.home() / "Downloads"), self.dst_local_gb)
        b_br = QPushButton(tr(L, "ftp_browse"), self.dst_local_gb)
        b_br.clicked.connect(self._browse_local_dest)
        dl.addWidget(self.dst_local_edit, 1)
        dl.addWidget(b_br)
        lay.addWidget(self.dst_local_gb)

        # Target FTP/FTPS server group (for local_to_ftp & ftp_to_ftp)
        self.dst_ftp_gb = QGroupBox(tr(L, "ftp_dest_ftp"), w)
        fl = QGridLayout(self.dst_ftp_gb)
        fl.setHorizontalSpacing(10)
        fl.setVerticalSpacing(8)
        self.dst_preset_cb = QComboBox(self.dst_ftp_gb)
        self.dst_preset_cb.currentIndexChanged.connect(self._on_dst_preset_changed)
        self.dst_host = QLineEdit(self.dst_ftp_gb)
        self.dst_host.setPlaceholderText("target.example.com")
        self.dst_port = QSpinBox(self.dst_ftp_gb)
        self.dst_port.setRange(1, 65535)
        self.dst_port.setValue(21)
        self.dst_proto = QComboBox(self.dst_ftp_gb)
        self.dst_proto.addItems([tr(L, "ftp_ftps"), tr(L, "ftp_ftp_plain")])
        self.dst_user = QLineEdit(self.dst_ftp_gb)
        self.dst_pass = QLineEdit(self.dst_ftp_gb)
        self.dst_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.dst_remote_path = QLineEdit("/", self.dst_ftp_gb)
        self.dst_save_chk = QCheckBox(tr(L, "ftp_save_preset"), self.dst_ftp_gb)
        self.dst_save_chk.setChecked(True)

        fl.addWidget(QLabel(tr(L, "ftp_preset"), self.dst_ftp_gb), 0, 0)
        fl.addWidget(self.dst_preset_cb, 0, 1, 1, 3)
        fl.addWidget(QLabel(tr(L, "ftp_host"), self.dst_ftp_gb), 1, 0)
        fl.addWidget(self.dst_host, 1, 1, 1, 3)
        fl.addWidget(QLabel(tr(L, "ftp_port"), self.dst_ftp_gb), 2, 0)
        fl.addWidget(self.dst_port, 2, 1)
        fl.addWidget(QLabel(tr(L, "ftp_protocol"), self.dst_ftp_gb), 2, 2)
        fl.addWidget(self.dst_proto, 2, 3)
        fl.addWidget(QLabel(tr(L, "ftp_user"), self.dst_ftp_gb), 3, 0)
        fl.addWidget(self.dst_user, 3, 1, 1, 3)
        fl.addWidget(QLabel(tr(L, "ftp_pass"), self.dst_ftp_gb), 4, 0)
        fl.addWidget(self.dst_pass, 4, 1, 1, 3)
        fl.addWidget(QLabel(tr(L, "ftp_remote_path"), self.dst_ftp_gb), 5, 0)
        fl.addWidget(self.dst_remote_path, 5, 1, 1, 3)
        fl.addWidget(self.dst_save_chk, 6, 0, 1, 4)

        lay.addWidget(self.dst_ftp_gb)
        lay.addStretch(1)
        self.stack.addWidget(w)

    # ------------------------------------------------------------------ Direction & Presets
    def _set_direction(self, d: FtpDirection) -> None:
        self._direction = d
        for k, btn in self._dir_btns.items():
            is_sel = k == d
            btn.setChecked(is_sel)
            btn.setProperty("role", "primary" if is_sel else "")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        if d == "local_to_ftp":
            self.stack.setCurrentIndex(1)
        else:
            self.stack.setCurrentIndex(0)
        self._sync_step_ui()

    def _refresh_preset_combos(self) -> None:
        self._profiles = load_ftp_profiles()
        L = self.lang
        for cb in (self.src_preset_cb, self.dst_preset_cb):
            cb.blockSignals(True)
            cb.clear()
            cb.addItem(tr(L, "ftp_new_conn"))
            for p in self._profiles:
                scheme = "FTPS" if p.use_tls else "FTP"
                cb.addItem(f"{p.name} ({scheme}://{p.host}:{p.port})")
            cb.blockSignals(False)

    def _fill_fields_from_profile(self, p: FtpProfile, is_dest: bool) -> None:
        if not is_dest:
            self.src_host.setText(p.host)
            self.src_port.setValue(p.port)
            self.src_proto.setCurrentIndex(0 if p.use_tls else 1)
            self.src_user.setText(p.username)
            self.src_pass.setText(p.resolved_password())
        else:
            self.dst_host.setText(p.host)
            self.dst_port.setValue(p.port)
            self.dst_proto.setCurrentIndex(0 if p.use_tls else 1)
            self.dst_user.setText(p.username)
            self.dst_pass.setText(p.resolved_password())
            self.dst_remote_path.setText(p.default_path or "/")

    def _on_src_preset_changed(self, idx: int) -> None:
        if 1 <= idx <= len(self._profiles):
            self._fill_fields_from_profile(self._profiles[idx - 1], is_dest=False)

    def _on_dst_preset_changed(self, idx: int) -> None:
        if 1 <= idx <= len(self._profiles):
            self._fill_fields_from_profile(self._profiles[idx - 1], is_dest=True)

    def _delete_src_preset(self) -> None:
        idx = self.src_preset_cb.currentIndex()
        if 1 <= idx <= len(self._profiles):
            delete_ftp_profile(self._profiles[idx - 1].name)
            self._refresh_preset_combos()

    def _read_profile_from_ui(self, is_dest: bool) -> FtpProfile:
        if not is_dest:
            host = self.src_host.text().strip()
            return FtpProfile(
                name=host,
                host=host,
                port=self.src_port.value(),
                use_tls=(self.src_proto.currentIndex() == 0),
                username=self.src_user.text().strip(),
                password=self.src_pass.text(),
            )
        host = self.dst_host.text().strip()
        return FtpProfile(
            name=host,
            host=host,
            port=self.dst_port.value(),
            use_tls=(self.dst_proto.currentIndex() == 0),
            username=self.dst_user.text().strip(),
            password=self.dst_pass.text(),
            default_path=self.dst_remote_path.text().strip() or "/",
        )

    # ------------------------------------------------------------------ Step Transitions
    def _sync_step_ui(self) -> None:
        L = self.lang
        idx = self.stack.currentIndex()
        self.remote_src_box.setVisible(self._direction != "local_to_ftp")
        self.local_src_box.setVisible(self._direction == "local_to_ftp")
        self.dst_local_gb.setVisible(self._direction == "ftp_to_local")
        self.dst_ftp_gb.setVisible(self._direction in ("local_to_ftp", "ftp_to_ftp"))

        if idx == 0:
            self.btn_back.hide()
            self.btn_next.setText(tr(L, "ftp_connect"))
        elif idx == 1:
            self.btn_back.setVisible(self._direction != "local_to_ftp")
            self.btn_next.setText(tr(L, "ftp_next"))
        else:
            self.btn_back.show()
            self.btn_next.setText(tr(L, "ftp_start_transfer"))

    def _go_back(self) -> None:
        idx = self.stack.currentIndex()
        if idx > 0:
            self.stack.setCurrentIndex(idx - 1)
            self._sync_step_ui()

    def _go_next(self) -> None:
        idx = self.stack.currentIndex()
        if idx == 0:
            self._connect_source_ftp()
        elif idx == 1:
            if self._direction == "local_to_ftp":
                if not self._local_sources:
                    show_themed_message(self, APP_NAME, tr(self.lang, "ftp_select_source_err"), self.config_obj)
                    return
            else:
                if not self._selected_remote_entries():
                    show_themed_message(self, APP_NAME, tr(self.lang, "ftp_select_source_err"), self.config_obj)
                    return
            self.stack.setCurrentIndex(2)
            self._sync_step_ui()
        else:
            self._finish_and_launch()

    # ------------------------------------------------------------------ Async FTP Operations
    def _connect_source_ftp(self) -> None:
        prof = self._read_profile_from_ui(is_dest=False)
        if not prof.host:
            show_themed_message(self, APP_NAME, "Please enter an FTP host.", self.config_obj)
            return
        self._src_profile = prof
        if self.src_save_chk.isChecked():
            save_ftp_profile(prof, save_password=True)
            self._refresh_preset_combos()

        self.btn_next.setEnabled(False)
        self.status_lbl.setText(tr(self.lang, "ftp_connecting"))

        def _worker() -> None:
            try:
                ftp = connect_ftp(prof)
                pwd = ftp.pwd() or "/"
                entries = list_remote_dir(ftp, pwd)
                self._sig.connect_done.emit(ftp, pwd, entries, "")
            except Exception as exc:
                self._sig.connect_done.emit(None, "/", [], str(exc))

        threading.Thread(target=_worker, daemon=True, name="FtpConnectSrc").start()

    def _on_src_connect_done(self, ftp_obj: Any, path: str, entries: list[RemoteEntry], err: str) -> None:
        self.btn_next.setEnabled(True)
        if err or ftp_obj is None:
            self.status_lbl.setText("")
            show_themed_message(self, APP_NAME, f"FTP connection failed:\n{err}", self.config_obj)
            return
        self._close_ftp(self._src_ftp)
        self._src_ftp = ftp_obj
        self._src_cur_path = path
        self.status_lbl.setText(tr(self.lang, "ftp_connected", host=self._src_profile.host if self._src_profile else ""))
        self._populate_remote_table(path, entries)
        self.stack.setCurrentIndex(1)
        self._sync_step_ui()

    def _load_remote_dir(self, path: str) -> None:
        if self._src_ftp is None:
            return
        self.remote_tbl.setEnabled(False)
        ftp = self._src_ftp

        def _worker() -> None:
            try:
                entries = list_remote_dir(ftp, path)
                self._sig.list_done.emit(path, entries, "")
            except Exception as exc:
                self._sig.list_done.emit(path, [], str(exc))

        threading.Thread(target=_worker, daemon=True, name="FtpListDir").start()

    def _on_src_list_done(self, path: str, entries: list[RemoteEntry], err: str) -> None:
        self.remote_tbl.setEnabled(True)
        if err:
            show_themed_message(self, APP_NAME, f"Failed to list {path}:\n{err}", self.config_obj)
            return
        self._populate_remote_table(path, entries)

    def _populate_remote_table(self, path: str, entries: list[RemoteEntry]) -> None:
        self._src_cur_path = path
        self._src_entries = list(entries)
        self.remote_path_edit.setText(path)
        self.remote_tbl.setRowCount(len(entries))
        for r, ent in enumerate(entries):
            chk_item = QTableWidgetItem("")
            chk_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
            chk_item.setCheckState(Qt.CheckState.Unchecked)
            name_lbl = f"📁 {ent.name}" if ent.is_dir else f"📄 {ent.name}"
            sz_lbl = "<DIR>" if ent.is_dir else format_bytes(ent.size, self.config_obj.size_unit)
            self.remote_tbl.setItem(r, 0, chk_item)
            self.remote_tbl.setItem(r, 1, QTableWidgetItem(name_lbl))
            self.remote_tbl.setItem(r, 2, QTableWidgetItem(sz_lbl))
            self.remote_tbl.setItem(r, 3, QTableWidgetItem(ent.modified))

    def _go_remote_up(self) -> None:
        parent = posixpath.dirname(self._src_cur_path.rstrip("/")) or "/"
        self._load_remote_dir(parent)

    def _on_remote_double_clicked(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._src_entries) and self._src_entries[row].is_dir:
            self._load_remote_dir(self._src_entries[row].path)

    def _selected_remote_entries(self) -> list[RemoteEntry]:
        chosen: list[RemoteEntry] = []
        for r in range(self.remote_tbl.rowCount()):
            it = self.remote_tbl.item(r, 0)
            if it is not None and it.checkState() == Qt.CheckState.Checked:
                chosen.append(self._src_entries[r])
        if not chosen:
            for idx in self.remote_tbl.selectionModel().selectedRows():
                if 0 <= idx.row() < len(self._src_entries):
                    chosen.append(self._src_entries[idx.row()])
        return chosen

    # ------------------------------------------------------------------ Local Pickers
    def _add_local_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, tr(self.lang, "ftp_add_files"))
        for f in files:
            p = Path(f)
            if p not in self._local_sources:
                self._local_sources.append(p)
                self.local_list.addItem(str(p))

    def _add_local_folder(self) -> None:
        d = QFileDialog.getExistingDirectory(self, tr(self.lang, "ftp_add_folder"))
        if d:
            p = Path(d)
            if p not in self._local_sources:
                self._local_sources.append(p)
                self.local_list.addItem(str(p))

    def _remove_local_sel(self) -> None:
        for it in self.local_list.selectedItems():
            row = self.local_list.row(it)
            self.local_list.takeItem(row)
            if 0 <= row < len(self._local_sources):
                self._local_sources.pop(row)

    def _browse_local_dest(self) -> None:
        d = QFileDialog.getExistingDirectory(self, tr(self.lang, "ftp_dest_local"), self.dst_local_edit.text().strip())
        if d:
            self.dst_local_edit.setText(d)

    # ------------------------------------------------------------------ Finish & Build Engine
    def _finish_and_launch(self) -> None:
        if self._direction == "ftp_to_local":
            dst_str = self.dst_local_edit.text().strip()
            if not dst_str:
                show_themed_message(self, APP_NAME, tr(self.lang, "ftp_select_dest_err"), self.config_obj)
                return
            sel = self._selected_remote_entries()
            assert self._src_profile is not None
            self.result_engine = FtpCopyEngine(
                direction="ftp_to_local",
                config=self.config_obj,
                source_profile=self._src_profile,
                source_remote_entries=sel,
                dest_local_dir=Path(dst_str),
            )
            lbl = sel[0].name if len(sel) == 1 else f"{len(sel)} items"
            self.result_short_label = f"FTP ↓ {lbl}"
            self.result_title = f"{APP_NAME} {APP_VERSION} — FTP Download: {lbl} → {dst_str}"
            self._close_ftp(self._src_ftp)
            self._src_ftp = None
            self.accept()
            return

        # Destination is FTP/FTPS (local_to_ftp or ftp_to_ftp)
        dst_prof = self._read_profile_from_ui(is_dest=True)
        if not dst_prof.host:
            show_themed_message(self, APP_NAME, tr(self.lang, "ftp_select_dest_err"), self.config_obj)
            return
        self._dst_profile = dst_prof
        if self.dst_save_chk.isChecked():
            save_ftp_profile(dst_prof, save_password=True)
            self._refresh_preset_combos()

        self.btn_next.setEnabled(False)
        self.status_lbl.setText(tr(self.lang, "ftp_connecting"))

        def _verify_dst() -> None:
            try:
                ftp = connect_ftp(dst_prof)
                pwd = dst_prof.default_path or ftp.pwd() or "/"
                ftp.quit()
                self._sig.dst_connect_done.emit(True, pwd, [], "")
            except Exception as exc:
                self._sig.dst_connect_done.emit(False, "/", [], str(exc))

        threading.Thread(target=_verify_dst, daemon=True, name="FtpVerifyDst").start()

    def _on_dst_connect_done(self, ok: Any, remote_dir: str, _unused: object, err: str) -> None:
        self.btn_next.setEnabled(True)
        if not ok or err:
            self.status_lbl.setText("")
            show_themed_message(self, APP_NAME, f"Target FTP connection failed:\n{err}", self.config_obj)
            return
        assert self._dst_profile is not None
        if self._direction == "local_to_ftp":
            self.result_engine = FtpCopyEngine(
                direction="local_to_ftp",
                config=self.config_obj,
                dest_profile=self._dst_profile,
                source_local_paths=list(self._local_sources),
                dest_remote_dir=remote_dir,
            )
            lbl = self._local_sources[0].name if len(self._local_sources) == 1 else f"{len(self._local_sources)} items"
            self.result_short_label = f"FTP ↑ {lbl}"
            self.result_title = f"{APP_NAME} {APP_VERSION} — FTP Upload: {lbl} → {self._dst_profile.display_url(remote_dir)}"
        else:
            sel = self._selected_remote_entries()
            assert self._src_profile is not None
            self.result_engine = FtpCopyEngine(
                direction="ftp_to_ftp",
                config=self.config_obj,
                source_profile=self._src_profile,
                dest_profile=self._dst_profile,
                source_remote_entries=sel,
                dest_remote_dir=remote_dir,
            )
            lbl = sel[0].name if len(sel) == 1 else f"{len(sel)} items"
            self.result_short_label = f"FTP ⇄ {lbl}"
            self.result_title = f"{APP_NAME} {APP_VERSION} — FTP Transfer: {lbl} → {self._dst_profile.display_url(remote_dir)}"

        self._close_ftp(self._src_ftp)
        self._src_ftp = None
        self.accept()

    @staticmethod
    def _close_ftp(conn: ftplib.FTP | None) -> None:
        if conn is not None:
            try:
                conn.quit()
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass

    def reject(self) -> None:  # type: ignore[override]
        self._close_ftp(self._src_ftp)
        self._src_ftp = None
        super().reject()
