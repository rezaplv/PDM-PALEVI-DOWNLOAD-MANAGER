"""Jendela utama PDM: toolbar, tabel unduhan, dan status bar."""

from __future__ import annotations

from datetime import datetime
import os
import queue
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QGuiApplication, QIcon, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QStyle,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from ..core import ipc
from ..core.downloader import Download, Status
from ..core.manager import DownloadManager, ManagerConfig
from ..core.media import is_pure_playlist_url, looks_like_media
from ..core.utils import (
    CATEGORIES,
    categorize,
    check_schedule_transition,
    human_bytes,
    human_duration,
    human_speed,
    is_direct_download_url,
)
from ..integrations import (
    ensure_app_ico,
    ensure_native_host_installed,
    trigger_system_power_action,
)
from .app import extract_urls_from_file, extract_urls_from_text
from .dialogs import (
    AddUrlDialog,
    ChecksumDialog,
    IntegrationsDialog,
    PlaylistDialog,
    PowerCountdownDialog,
    RefreshUrlDialog,
    SchedulerDialog,
    SettingsDialog,
)
from .popups import (
    DownloadInfoPopup,
    DownloadProgressPopup,
    force_foreground_window,
)
from .settings import Settings
from .state import load_queue, save_queue
from .theme import (
    app_icon,
    draw_canvas_watermark,
    enable_dark_titlebar,
    file_badge_pixmap,
    toolbar_icon,
)

COL_NAME, COL_SIZE, COL_PROGRESS, COL_SPEED, COL_STATUS, COL_ETA = range(6)
HEADERS = ["Nama berkas", "Ukuran", "Kemajuan", "Kecepatan", "Status", "Sisa waktu"]

_STATUS_LABEL = {
    Status.QUEUED: "Antre",
    Status.PROBING: "Memeriksa",
    Status.DOWNLOADING: "Mengunduh",
    Status.PAUSED: "Dijeda",
    Status.COMPLETED: "Selesai",
    Status.ERROR: "Gagal",
    Status.CANCELED: "Dibatalkan",
}

_STATUS_COLOR = {
    Status.QUEUED: "#94A3B8",
    Status.PROBING: "#93C5FD",
    Status.DOWNLOADING: "#38BDF8",
    Status.PAUSED: "#FBBF24",
    Status.COMPLETED: "#34D399",
    Status.ERROR: "#F87171",
    Status.CANCELED: "#64748B",
}


class WatermarkTableWidget(QTableWidget):
    """Tabel unduhan dengan watermark emblem PDM dinamis di area kanvas."""

    def _occupied_rows_bottom(self) -> int:
        count = self.rowCount()
        for row in range(count - 1, -1, -1):
            if self.isRowHidden(row):
                continue
            idx = self.model().index(row, 0)
            rect = self.visualRect(idx)
            if rect.isValid():
                return max(0, min(self.viewport().height(), rect.bottom() + 1))
        return 0

    def paintEvent(self, event) -> None:
        vp = self.viewport()
        vp_w = float(vp.width())
        vp_h = float(vp.height())
        if vp_w < 160 or vp_h < 120:
            super().paintEvent(event)
            return

        occupied = float(self._occupied_rows_bottom())
        free_h = max(0.0, vp_h - occupied)

        if free_h >= 175.0:
            # Masih ada ruang kosong luas di bawah baris: gambar tabel dulu,
            # lalu tampilkan watermark elegan tepat di tengah area kosong.
            super().paintEvent(event)
            painter = QPainter(vp)
            painter.setClipRect(QRectF(0.0, occupied + 2.0, vp_w, free_h - 2.0))
            alpha_scale = min(1.0, 0.35 + (free_h - 175.0) / 150.0)
            zoom = min(1.0, max(0.76, free_h / 245.0))
            draw_canvas_watermark(
                painter,
                vp_w * 0.5,
                occupied + free_h * 0.50,
                alpha_scale=alpha_scale,
                zoom=zoom,
            )
            painter.end()
        else:
            # Tabel mulai penuh: gambar watermark sangat samar di latar belakang
            # sebelum baris-baris tabel digambar agar teks tetap 100% tajam.
            ambient_alpha = 0.16 + 0.16 * (free_h / 175.0)
            bg_painter = QPainter(vp)
            draw_canvas_watermark(
                bg_painter,
                vp_w * 0.5,
                vp_h * 0.50,
                alpha_scale=ambient_alpha,
                zoom=0.95,
            )
            bg_painter.end()
            super().paintEvent(event)


_SIDEBAR_FILTERS: list[tuple[str, str]] = [
    ("all", "Semua Unduhan"),
    ("active", "Sedang Diunduh"),
    ("unfinished", "Belum Selesai"),
    ("completed", "Selesai"),
    *(("cat:" + cat, cat) for cat in (*CATEGORIES.keys(), "Lainnya")),
]

_POST_ACTIONS: list[tuple[str, str]] = [
    ("none", "Setelah selesai: Tetap Nyala"),
    ("sleep", "Setelah selesai: Sleep PC"),
    ("shutdown", "Setelah selesai: Shutdown PC"),
    ("exit", "Setelah selesai: Keluar PDM"),
]


class MainWindow(QMainWindow):
    def __init__(self, *, enable_tray: bool = True) -> None:
        super().__init__()
        self.setWindowTitle("Palevi Download Manager (PDM)")
        self.setWindowIcon(app_icon())
        self.resize(1100, 580)
        self.setAcceptDrops(True)

        self.settings = Settings.load()
        self.manager = DownloadManager(self._manager_config())
        load_queue(self.manager)
        ensure_native_host_installed()
        try:
            ensure_app_ico()
        except OSError:
            pass

        self._row_by_id: dict[str, int] = {}
        self._progress_bars: dict[str, QProgressBar] = {}
        self._progress_popups: dict[str, DownloadProgressPopup] = {}
        self._known_statuses: dict[str, Status] = {
            d.id: d.status for d in self.manager.all()
        }
        self._last_notified_dest: Path | None = None
        self._active_filter = "all"
        self._search_query = ""
        self._force_quit = False
        self._tray_hint_shown = False
        self._post_action_armed = False
        self._running_power_dialog = False
        self._last_schedule_hm = datetime.now().strftime("%H:%M")
        self._last_saved_sig: tuple | None = None
        self._draining_external = False
        self._external_messages: queue.Queue[dict] = queue.Queue()
        self._ipc_server = ipc.IpcServer(self._handle_ipc)
        self._ipc_server.start()

        clip = QGuiApplication.clipboard()
        self._last_clipboard_text = clip.text().strip() if clip else ""
        if clip is not None:
            clip.dataChanged.connect(self._on_clipboard_changed)

        self._tray: QSystemTrayIcon | None = None
        if enable_tray and QSystemTrayIcon.isSystemTrayAvailable():
            self._build_tray()

        self._build_toolbar()
        self._build_central_area()
        self._build_statusbar()
        self._rebuild_table()

        # Worker thread memanggil callback manager; menyentuh widget Qt dari
        # sana tidak aman. Jadi UI cukup memindai kondisi secara berkala.
        self._timer = QTimer(self)
        self._timer.setInterval(400)
        self._timer.timeout.connect(self._refresh)
        self._timer.start()

    # ---- penyusunan UI ---------------------------------------------------

    def _icon(self, standard: QStyle.StandardPixmap):
        return self.style().standardIcon(standard)

    def _build_toolbar(self) -> None:
        bar = QToolBar("Utama")
        bar.setMovable(False)
        bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.addToolBar(bar)

        self.act_add = QAction(toolbar_icon("add"), "Tambah URL", self)
        self.act_add.triggered.connect(self.add_download)
        bar.addAction(self.act_add)

        bar.addSeparator()

        self.act_resume = QAction(toolbar_icon("play"), "Lanjut", self)
        self.act_resume.triggered.connect(self._resume_selected)
        bar.addAction(self.act_resume)

        self.act_pause = QAction(toolbar_icon("pause"), "Jeda", self)
        self.act_pause.triggered.connect(self._pause_selected)
        bar.addAction(self.act_pause)

        self.act_cancel = QAction(toolbar_icon("stop"), "Batal", self)
        self.act_cancel.triggered.connect(self._cancel_selected)
        bar.addAction(self.act_cancel)

        self.act_remove = QAction(self._icon(QStyle.StandardPixmap.SP_TrashIcon), "Hapus", self)
        self.act_remove.triggered.connect(self._remove_selected)
        bar.addAction(self.act_remove)

        bar.addSeparator()

        self.act_pause_all = QAction("Jeda Semua", self)
        self.act_pause_all.triggered.connect(self.manager.pause_all)
        bar.addAction(self.act_pause_all)

        self.act_resume_all = QAction("Lanjut Semua", self)
        self.act_resume_all.triggered.connect(self.manager.resume_all)
        bar.addAction(self.act_resume_all)

        bar.addSeparator()

        self.act_scheduler = QAction(toolbar_icon("clock"), "Jadwal", self)
        self.act_scheduler.triggered.connect(self.open_scheduler)
        bar.addAction(self.act_scheduler)

        self.act_settings = QAction(self._icon(QStyle.StandardPixmap.SP_FileDialogDetailedView), "Pengaturan", self)
        self.act_settings.triggered.connect(self.open_settings)
        bar.addAction(self.act_settings)

        self.act_integrations = QAction(self._icon(QStyle.StandardPixmap.SP_DriveNetIcon), "Integrasi", self)
        self.act_integrations.triggered.connect(self.open_integrations)
        bar.addAction(self.act_integrations)

    def _build_tray(self) -> None:
        tray = QSystemTrayIcon(app_icon(), self)
        tray.setToolTip("Palevi Download Manager (PDM)")
        menu = QMenu()
        act_open = menu.addAction("Buka Palevi Download Manager")
        act_open.triggered.connect(self._bring_to_front)
        act_new = menu.addAction("Tambah URL...")
        act_new.triggered.connect(self._tray_add_url)
        menu.addSeparator()
        menu.addAction("Lanjut Semua", self.manager.resume_all)
        menu.addAction("Jeda Semua", self.manager.pause_all)
        menu.addSeparator()
        menu.addAction("Keluar Sepenuhnya", self.quit_application)
        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.messageClicked.connect(self._on_tray_message_clicked)
        tray.show()
        self._tray = tray

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._bring_to_front()

    def _tray_add_url(self) -> None:
        self._bring_to_front()
        self.add_download()

    def _on_tray_message_clicked(self) -> None:
        if self._last_notified_dest and self._last_notified_dest.exists():
            self._reveal(self._last_notified_dest.parent)
        else:
            self._bring_to_front()

    def _build_central_area(self) -> None:
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.sidebar = QListWidget()
        self.sidebar.setObjectName("categorySidebar")
        self.sidebar.setFixedWidth(182)
        self._sidebar_items: dict[str, QListWidgetItem] = {}
        for key, label in _SIDEBAR_FILTERS:
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.sidebar.addItem(item)
            self._sidebar_items[key] = item
        self.sidebar.setCurrentRow(0)
        self.sidebar.currentItemChanged.connect(self._on_sidebar_changed)
        layout.addWidget(self.sidebar)

        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        # Bilah filter cepat & aksi otomatis setelah selesai (selalu terlihat penuh)
        sub_bar = QFrame()
        sub_bar.setStyleSheet(
            "QFrame { background-color: #0D1322; border-bottom: 1px solid #1E293B; }"
        )
        sub_lay = QHBoxLayout(sub_bar)
        sub_lay.setContentsMargins(10, 6, 10, 6)
        sub_lay.setSpacing(10)

        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("searchBox")
        self.search_edit.setPlaceholderText("Cari nama berkas atau sumber URL...")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._on_search_changed)
        sub_lay.addWidget(self.search_edit, 1)

        self.post_action_combo = QComboBox()
        self.post_action_combo.setMinimumWidth(235)
        self.post_action_combo.setToolTip(
            "Jalankan otomatis setelah seluruh unduhan aktif & antrean selesai"
        )
        for key, label in _POST_ACTIONS:
            self.post_action_combo.addItem(label, key)
        self.post_action_combo.currentIndexChanged.connect(self._on_post_action_changed)
        sub_lay.addWidget(self.post_action_combo)

        right_layout.addWidget(sub_bar)

        self.table = WatermarkTableWidget(0, len(HEADERS))
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setIconSize(QSize(26, 26))
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.doubleClicked.connect(lambda *_: self._on_row_double_clicked())

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(COL_NAME, QHeaderView.ResizeMode.Stretch)
        for col in (COL_SIZE, COL_SPEED, COL_STATUS, COL_ETA):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(COL_PROGRESS, 200)

        right_layout.addWidget(self.table, 1)
        layout.addWidget(right_panel, 1)
        self.setCentralWidget(container)

    def _build_statusbar(self) -> None:
        self._status_label = QLabel("Siap")
        self.statusBar().addWidget(self._status_label)
        self._speed_label = QLabel("")
        self.statusBar().addPermanentWidget(self._speed_label)

    # ---- aksi ------------------------------------------------------------

    def add_download(self) -> None:
        clip = QGuiApplication.clipboard().text() if QGuiApplication.clipboard() else ""
        dialog = AddUrlDialog(
            self,
            clipboard_text=clip,
            default_dest_dir=self.settings.dest_dir,
        )
        self._accept_dialog_downloads(dialog)

    def _accept_dialog_downloads(
        self,
        dialog: AddUrlDialog,
        *,
        warn_empty: bool = True,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        if dialog.exec() != dialog.DialogCode.Accepted:
            return
        urls = dialog.result_urls()
        if not urls:
            if warn_empty:
                QMessageBox.warning(self, "PDM", "Tidak ada URL http(s) yang valid.")
            return
        filename = dialog.result_filename() if len(urls) == 1 else ""
        custom_dest = dialog.result_custom_dest_dir()
        referer = dialog.result_referer()
        force_media = dialog.use_media()
        audio_only = dialog.audio_only_selected()

        if len(urls) == 1 and is_pure_playlist_url(urls[0]):
            self._open_playlist_dialog(
                url=urls[0],
                referer=referer,
                headers=extra_headers,
                audio_only=audio_only,
            )
            return

        for url in urls:
            dl = self._enqueue_download(
                url,
                filename=filename,
                dest_dir=custom_dest,
                headers=extra_headers,
                referer=referer,
                media=force_media,
                audio_only=audio_only,
            )
            if self.settings.show_progress_popup and len(urls) == 1:
                self._show_progress_popup(dl)

    def _enqueue_download(
        self,
        url: str,
        *,
        filename: str = "",
        dest_dir: Path | None = None,
        headers: dict[str, str] | None = None,
        referer: str = "",
        media: bool = False,
        audio_only: bool = False,
        format_spec: str = "",
        start: bool = True,
    ):
        """Rute ke mesin yang tepat: yt-dlp untuk video/stream, selain itu
        pengunduh tersegmentasi biasa."""
        if media or audio_only or looks_like_media(url):
            return self.manager.add_media(
                url,
                dest_dir=dest_dir,
                headers=headers,
                audio_only=audio_only,
                format_spec=format_spec,
                referer=referer,
                start=start,
            )
        return self.manager.add(
            url,
            filename=filename,
            dest_dir=dest_dir,
            headers=headers,
            referer=referer,
            start=start,
        )

    def _show_progress_popup(self, dl) -> None:
        existing = self._progress_popups.get(dl.id)
        if existing is not None and existing.isVisible():
            force_foreground_window(existing, keep_on_top=False)
            return
        popup = DownloadProgressPopup(
            dl,
            on_pause=self.manager.pause,
            on_resume=self.manager.resume,
            on_cancel=self.manager.cancel,
            on_show_main=self._bring_to_front,
        )
        self._progress_popups[dl.id] = popup
        popup.finished.connect(lambda *_: self._progress_popups.pop(dl.id, None))
        popup.show()

    def _open_playlist_dialog(
        self,
        *,
        url: str,
        referer: str = "",
        headers: dict[str, str] | None = None,
        audio_only: bool = False,
    ) -> None:
        dlg = PlaylistDialog(
            url=url,
            default_base_dir=self.settings.dest_dir,
            organize_by_category=self.settings.organize_by_category,
            referer=referer,
            headers=headers,
            audio_only=audio_only,
            verify_tls=self.settings.verify_tls,
            parent=None,
        )
        dlg.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        QTimer.singleShot(0, lambda: force_foreground_window(dlg, keep_on_top=True))
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        selected = dlg.selected_urls()
        if not selected:
            return
        is_aud = dlg.audio_only_selected()
        fmt = dlg.result_format_spec()
        dest = dlg.result_dest_dir()
        for item_url in selected:
            self._enqueue_download(
                item_url,
                dest_dir=dest,
                headers=headers,
                referer=referer,
                media=True,
                audio_only=is_aud,
                format_spec=fmt,
            )
        self._bring_to_front()

    def _prompt_and_enqueue_single(
        self,
        *,
        url: str,
        filename: str = "",
        referer: str = "",
        headers: dict[str, str] | None = None,
        media: bool = False,
        audio_only: bool = False,
    ) -> None:
        """Tampilkan popup Informasi Berkas Unduhan tepat di tengah layar (di atas browser)."""
        if is_pure_playlist_url(url):
            self._open_playlist_dialog(
                url=url,
                referer=referer,
                headers=headers,
                audio_only=audio_only,
            )
            return

        popup = DownloadInfoPopup(
            url=url,
            default_base_dir=self.settings.dest_dir,
            organize_by_category=self.settings.organize_by_category,
            initial_filename=filename,
            referer=referer,
            headers=headers,
            force_media=media,
            audio_only=audio_only,
            verify_tls=self.settings.verify_tls,
        )
        if popup.exec() != popup.DialogCode.Accepted:
            return
        if popup.choice == DownloadInfoPopup.ACTION_PLAYLIST:
            self._open_playlist_dialog(
                url=url,
                referer=referer,
                headers=headers,
                audio_only=popup.audio_only_selected(),
            )
            return
        start_now = popup.choice == DownloadInfoPopup.ACTION_START
        dl = self._enqueue_download(
            url,
            filename=popup.result_filename(),
            dest_dir=popup.result_dest_dir(),
            headers=headers,
            referer=referer,
            media=popup.use_media(),
            audio_only=popup.audio_only_selected(),
            format_spec=popup.result_format_spec(),
            start=start_now,
        )
        if start_now and self.settings.show_progress_popup:
            self._show_progress_popup(dl)

    def _on_clipboard_changed(self) -> None:
        clip = QGuiApplication.clipboard()
        if clip is None:
            return
        text = clip.text().strip()
        if not text or text == self._last_clipboard_text:
            return
        self._last_clipboard_text = text
        if not self.settings.monitor_clipboard or self._draining_external:
            return
        if not is_direct_download_url(text):
            return
        # Abaikan bila URL sudah ada di daftar unduhan aktif/selesai.
        if any(d.config.url == text for d in self.manager.all()):
            return

        self._draining_external = True
        try:
            self._prompt_and_enqueue_single(url=text)
        finally:
            self._draining_external = False

    # ---- jembatan IPC (dari ekstensi browser / menu klik-kanan) ----------

    def _handle_ipc(self, message: dict) -> dict:
        """Dipanggil dari thread server IPC. Jangan sentuh widget Qt di sini;
        cukup titipkan pesan ke antrean untuk diproses thread GUI."""
        action = message.get("action")
        if action == "ping":
            return {"ok": True, "app": "PDM"}
        if action == "focus":
            self._external_messages.put({"action": "focus"})
            return {"ok": True}
        if action == "add":
            url = str(message.get("url", "")).strip()
            if not url.lower().startswith(("http://", "https://")):
                return {"ok": False, "error": "URL tidak valid"}
            self._external_messages.put(message)
            return {"ok": True}
        return {"ok": False, "error": "aksi tidak dikenal"}

    def _bring_to_front(self) -> None:
        force_foreground_window(self, keep_on_top=False)

    def _drain_external(self) -> None:
        if self._draining_external:
            return
        pending_adds: list[dict] = []
        need_main_focus = False
        while True:
            try:
                msg = self._external_messages.get_nowait()
            except queue.Empty:
                break
            if msg.get("action") == "focus":
                need_main_focus = True
                continue
            url = str(msg.get("url", "")).strip()
            if url:
                pending_adds.append(msg)

        if need_main_focus:
            self._bring_to_front()
        if not pending_adds:
            return

        # Mode tanpa popup konfirmasi: langsung mulai + buka popup progres di tengah layar
        if not self.settings.show_download_info_popup:
            last_dl = None
            for msg in pending_adds:
                raw_hdr = msg.get("headers")
                hdr = raw_hdr if isinstance(raw_hdr, dict) else None
                last_dl = self._enqueue_download(
                    str(msg.get("url", "")).strip(),
                    filename=str(msg.get("filename", "")),
                    headers=hdr,
                    referer=str(msg.get("referer", "")),
                    media=bool(msg.get("media", False)),
                    audio_only=bool(msg.get("audio", False)),
                )
            if last_dl is not None and self.settings.show_progress_popup and len(pending_adds) == 1:
                self._show_progress_popup(last_dl)
            return

        # Mode default ala IDM: munculkan popup kompak tepat di tengah browser
        # (tanpa menyeret jendela utama besar menutupi browser).
        self._draining_external = True
        try:
            if len(pending_adds) == 1:
                m = pending_adds[0]
                raw_hdr = m.get("headers")
                self._prompt_and_enqueue_single(
                    url=str(m.get("url", "")).strip(),
                    filename=str(m.get("filename", "")),
                    referer=str(m.get("referer", "")),
                    headers=raw_hdr if isinstance(raw_hdr, dict) else None,
                    media=bool(m.get("media", False)),
                    audio_only=bool(m.get("audio", False)),
                )
            else:
                # Banyak URL sekaligus (mis. klik-kanan berkas .txt)
                first = pending_adds[0]
                raw_hdr = first.get("headers")
                hdr = raw_hdr if isinstance(raw_hdr, dict) else None
                urls = [str(m.get("url", "")).strip() for m in pending_adds]
                dialog = AddUrlDialog(
                    None,
                    initial_urls=urls,
                    referer=str(first.get("referer", "")),
                    default_dest_dir=self.settings.dest_dir,
                    force_media=any(bool(m.get("media", False)) for m in pending_adds),
                    audio_only=any(bool(m.get("audio", False)) for m in pending_adds),
                )
                dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
                QTimer.singleShot(0, lambda: force_foreground_window(dialog, keep_on_top=True))
                self._accept_dialog_downloads(
                    dialog, warn_empty=False, extra_headers=hdr
                )
        finally:
            self._draining_external = False

    def open_scheduler(self) -> None:
        dialog = SchedulerDialog(Settings.load(), self)
        if dialog.exec() != dialog.DialogCode.Accepted:
            return
        updated = dialog.updated_settings()
        self.settings.schedule_start_enabled = updated.schedule_start_enabled
        self.settings.schedule_start_time = updated.schedule_start_time
        self.settings.schedule_stop_enabled = updated.schedule_stop_enabled
        self.settings.schedule_stop_time = updated.schedule_stop_time
        self.settings.save()

    def open_integrations(self) -> None:
        dialog = IntegrationsDialog(self)
        dialog.exec()

    def open_settings(self) -> None:
        dialog = SettingsDialog(Settings.load(), self)
        if dialog.exec() != dialog.DialogCode.Accepted:
            return
        self.settings = dialog.updated_settings()
        self.settings.save()
        # Terapkan yang bisa diubah saat berjalan; sisanya berlaku untuk
        # unduhan baru.
        self.manager.config.dest_dir = Path(self.settings.dest_dir)
        self.manager.config.organize_by_category = self.settings.organize_by_category
        self.manager.config.connections_per_download = self.settings.connections_per_download
        self.manager.config.verify_tls = self.settings.verify_tls
        self.manager.set_max_concurrent(self.settings.max_concurrent)
        self.manager.set_max_speed(self.settings.max_speed_bps)

    def _selected_ids(self) -> list[str]:
        rows = {idx.row() for idx in self.table.selectionModel().selectedRows()}
        result = []
        for did, row in self._row_by_id.items():
            if row in rows:
                result.append(did)
        return result

    def _pause_selected(self) -> None:
        for did in self._selected_ids():
            self.manager.pause(did)

    def _resume_selected(self) -> None:
        for did in self._selected_ids():
            self.manager.resume(did)

    def _cancel_selected(self) -> None:
        for did in self._selected_ids():
            self.manager.cancel(did)

    def _remove_selected(self) -> None:
        ids = self._selected_ids()
        if not ids:
            return
        confirm = QMessageBox.question(
            self, "Hapus", f"Hapus {len(ids)} unduhan dari daftar?"
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        for did in ids:
            self.manager.cancel(did, remove=True)
        self._rebuild_table()

    def _on_row_double_clicked(self) -> None:
        for did in self._selected_ids():
            dl = self.manager.get(did)
            if dl is None:
                return
            if dl.status == Status.COMPLETED and dl.dest_path:
                self._reveal(dl.dest_path)
            else:
                self._show_progress_popup(dl)
            return

    def _open_selected_progress(self) -> None:
        for did in self._selected_ids():
            dl = self.manager.get(did)
            if dl is not None:
                self._show_progress_popup(dl)
            return

    def _verify_selected_checksum(self) -> None:
        for did in self._selected_ids():
            dl = self.manager.get(did)
            if dl is None:
                return
            if dl.status != Status.COMPLETED or not dl.dest_path or not dl.dest_path.exists():
                QMessageBox.information(
                    self,
                    "PDM",
                    "Pilih unduhan yang sudah selesai dan berkasnya masih ada di disk.",
                )
                return
            dlg = ChecksumDialog(dl.dest_path, self)
            dlg.exec()
            return

    def _open_selected_file(self) -> None:
        for did in self._selected_ids():
            dl = self.manager.get(did)
            if dl and dl.status == Status.COMPLETED and dl.dest_path:
                self._reveal(dl.dest_path)
            return

    def _open_containing_folder(self) -> None:
        for did in self._selected_ids():
            dl = self.manager.get(did)
            if dl and dl.dest_path:
                self._reveal(dl.dest_path.parent)
            return

    def _copy_selected_url(self) -> None:
        for did in self._selected_ids():
            dl = self.manager.get(did)
            if dl and QGuiApplication.clipboard():
                self._last_clipboard_text = dl.config.url
                QGuiApplication.clipboard().setText(dl.config.url)
            return

    def _refresh_selected_url(self) -> None:
        for did in self._selected_ids():
            dl = self.manager.get(did)
            if dl is None:
                return
            if dl.status == Status.COMPLETED:
                QMessageBox.information(self, "PDM", "Unduhan ini sudah selesai.")
                return
            dialog = RefreshUrlDialog(
                filename=dl.filename,
                old_url=dl.config.url,
                downloaded=dl.downloaded(),
                total=dl.size,
                referer=dl.config.referer,
                parent=self,
            )
            if dialog.exec() != dialog.DialogCode.Accepted:
                return
            new_url = dialog.result_url()
            if not new_url.lower().startswith(("http://", "https://")):
                QMessageBox.warning(self, "PDM", "URL baru harus diawali http:// atau https://")
                return
            try:
                self.manager.update_url(
                    did,
                    new_url,
                    referer=dialog.result_referer() or None,
                    auto_resume=True,
                )
                save_queue(self.manager)
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "PDM", f"Gagal memperbarui URL: {exc}")
            return

    def _reveal(self, path: Path) -> None:
        try:
            if sys.platform.startswith("win"):
                os.startfile(str(path))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.run(["open", str(path)], check=False)
            else:
                subprocess.run(["xdg-open", str(path)], check=False)
        except OSError as exc:
            QMessageBox.warning(self, "PDM", f"Tidak bisa membuka: {exc}")

    def _show_context_menu(self, pos) -> None:
        menu = QMenu(self)
        menu.addAction("Jendela progres", self._open_selected_progress)
        menu.addSeparator()
        menu.addAction("Lanjut", self._resume_selected)
        menu.addAction("Jeda", self._pause_selected)
        menu.addAction("Batal", self._cancel_selected)
        menu.addSeparator()
        menu.addAction("Perbarui Alamat URL...", self._refresh_selected_url)
        menu.addAction("Salin Alamat URL", self._copy_selected_url)
        menu.addSeparator()
        menu.addAction("Buka berkas", self._open_selected_file)
        menu.addAction("Buka folder", self._open_containing_folder)
        menu.addAction("Verifikasi Checksum (MD5 / SHA-256)...", self._verify_selected_checksum)
        menu.addSeparator()
        menu.addAction("Hapus dari daftar", self._remove_selected)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    # ---- Filter Kategori, Pencarian, & Drag-Drop -------------------------

    def _on_sidebar_changed(self, current: QListWidgetItem | None, _prev) -> None:
        if current is None:
            return
        self._active_filter = str(current.data(Qt.ItemDataRole.UserRole) or "all")
        self._apply_table_filter()

    def _on_search_changed(self, text: str) -> None:
        self._search_query = text.strip().lower()
        self._apply_table_filter()

    def _matches_filter(self, dl: Download) -> bool:
        flt = self._active_filter
        if flt == "active":
            if dl.status not in (Status.DOWNLOADING, Status.PROBING, Status.QUEUED):
                return False
        elif flt == "unfinished":
            if dl.status == Status.COMPLETED:
                return False
        elif flt == "completed":
            if dl.status != Status.COMPLETED:
                return False
        elif flt.startswith("cat:"):
            want_cat = flt[4:]
            if categorize(dl.filename) != want_cat:
                return False

        if self._search_query:
            hay = f"{dl.filename} {dl.config.url}".lower()
            if self._search_query not in hay:
                return False
        return True

    def _apply_table_filter(self) -> None:
        for dl in self.manager.all():
            row = self._row_by_id.get(dl.id)
            if row is not None:
                self.table.setRowHidden(row, not self._matches_filter(dl))
        self.table.viewport().update()

    def _update_sidebar_counts(self, downloads: list[Download]) -> None:
        total = len(downloads)
        active = sum(
            1 for d in downloads if d.status in (Status.DOWNLOADING, Status.PROBING, Status.QUEUED)
        )
        completed = sum(1 for d in downloads if d.status == Status.COMPLETED)
        unfinished = total - completed
        cat_counts: dict[str, int] = {}
        for d in downloads:
            c = categorize(d.filename)
            cat_counts[c] = cat_counts.get(c, 0) + 1

        counts_map = {
            "all": total,
            "active": active,
            "unfinished": unfinished,
            "completed": completed,
        }
        for key, base_label in _SIDEBAR_FILTERS:
            item = self._sidebar_items.get(key)
            if item is None:
                continue
            if key in counts_map:
                n = counts_map[key]
            else:
                n = cat_counts.get(key[4:], 0)
            txt = f"{base_label}  ({n})" if n > 0 or key == "all" else base_label
            if item.text() != txt:
                item.setText(txt)

    def dragEnterEvent(self, event) -> None:
        md = event.mimeData()
        if md and (md.hasUrls() or md.hasText()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:
        md = event.mimeData()
        if md is None:
            return
        urls: list[str] = []
        if md.hasUrls():
            for qurl in md.urls():
                if qurl.isLocalFile():
                    p = Path(qurl.toLocalFile())
                    if p.suffix.lower() in (".txt", ".url"):
                        urls.extend(extract_urls_from_file(p))
                else:
                    s = qurl.toString().strip()
                    if s.lower().startswith(("http://", "https://")):
                        urls.append(s)
        if not urls and md.hasText():
            urls.extend(extract_urls_from_text(md.text()))

        # Deduplikasi
        unique: list[str] = []
        for u in urls:
            if u not in unique:
                unique.append(u)
        if not unique:
            return
        event.acceptProposedAction()
        if len(unique) == 1:
            self._prompt_and_enqueue_single(url=unique[0])
        else:
            dialog = AddUrlDialog(
                self,
                initial_urls=unique,
                default_dest_dir=self.settings.dest_dir,
            )
            self._accept_dialog_downloads(dialog, warn_empty=False)

    # ---- Aksi Otomatis Setelah Semua Selesai -----------------------------

    def _on_post_action_changed(self, _idx: int) -> None:
        mode = str(self.post_action_combo.currentData() or "none")
        self._post_action_armed = mode != "none" and self.manager.pending_count() > 0

    def _check_post_download_action(self) -> None:
        mode = str(self.post_action_combo.currentData() or "none")
        if mode == "none" or self._running_power_dialog:
            return
        pending = self.manager.pending_count()
        if pending > 0:
            self._post_action_armed = True
            return
        if not self._post_action_armed:
            return

        # Semua unduhan aktif & antrean baru saja selesai!
        self._post_action_armed = False
        self.post_action_combo.setCurrentIndex(0)  # reset ke Tetap Nyala
        action_labels = {
            "sleep": "Sleep PC",
            "shutdown": "Shutdown PC",
            "exit": "Keluar dari PDM",
        }
        label = action_labels.get(mode, mode)
        self._running_power_dialog = True
        try:
            save_queue(self.manager)
            dlg = PowerCountdownDialog(label, seconds=60, parent=None)
            force_foreground_window(dlg, keep_on_top=True)
            if dlg.exec() != dlg.DialogCode.Accepted:
                return
            if mode == "exit":
                self.quit_application()
            else:
                trigger_system_power_action(mode)
        finally:
            self._running_power_dialog = False

    # ---- penyegaran tampilan --------------------------------------------

    def _manager_config(self) -> ManagerConfig:
        return ManagerConfig(
            dest_dir=Path(self.settings.dest_dir),
            max_concurrent=self.settings.max_concurrent,
            connections_per_download=self.settings.connections_per_download,
            max_speed_bps=self.settings.max_speed_bps,
            organize_by_category=self.settings.organize_by_category,
            verify_tls=self.settings.verify_tls,
        )

    def _ensure_row(self, dl: Download) -> int:
        if dl.id in self._row_by_id:
            return self._row_by_id[dl.id]
        row = self.table.rowCount()
        self.table.insertRow(row)
        self._row_by_id[dl.id] = row

        for col in (COL_NAME, COL_SIZE, COL_SPEED, COL_STATUS, COL_ETA):
            self.table.setItem(row, col, QTableWidgetItem(""))

        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(0)
        bar.setTextVisible(True)
        bar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bar.setFixedHeight(20)
        from PySide6.QtWidgets import QHBoxLayout, QWidget

        cell = QWidget()
        cell_lay = QHBoxLayout(cell)
        cell_lay.setContentsMargins(8, 0, 8, 0)
        cell_lay.addWidget(bar)
        self.table.setCellWidget(row, COL_PROGRESS, cell)
        self._progress_bars[dl.id] = bar
        return row

    def _rebuild_table(self) -> None:
        self.table.setRowCount(0)
        self._row_by_id.clear()
        self._progress_bars.clear()
        for dl in self.manager.all():
            self._update_row(dl)

    def _update_row(self, dl: Download) -> None:
        row = self._ensure_row(dl)
        p = dl.progress()

        name_item = self.table.item(row, COL_NAME)
        if name_item.text() != dl.filename:
            name_item.setText(dl.filename)
            cat = categorize(dl.filename)
            name_item.setIcon(QIcon(file_badge_pixmap(dl.filename, cat, 26)))

        self.table.item(row, COL_SIZE).setText(human_bytes(p.total) if p.total else "?")

        bar = self._progress_bars[dl.id]
        pct = dl.percent()
        if pct is None:
            bar.setRange(0, 0)  # mode tak tentu bila ukuran tak diketahui
            bar.setFormat(human_bytes(p.downloaded))
        else:
            bar.setRange(0, 100)
            bar.setValue(int(pct))
            bar.setFormat(f"{pct:.1f}%")

        speed = human_speed(p.speed) if p.status == Status.DOWNLOADING else "—"
        self.table.item(row, COL_SPEED).setText(speed)

        status_item = self.table.item(row, COL_STATUS)
        status_txt = _STATUS_LABEL.get(dl.status, dl.status.value)
        if dl.status == Status.ERROR and dl.error:
            status_txt = "Gagal"
            status_item.setToolTip(dl.error)
        status_item.setText(status_txt)
        status_item.setForeground(QColor(_STATUS_COLOR.get(dl.status, "#E2E8F0")))

        eta = human_duration(p.eta) if (p.eta and dl.status == Status.DOWNLOADING) else "—"
        self.table.item(row, COL_ETA).setText(eta)

    def _refresh(self) -> None:
        self._drain_external()
        downloads = self.manager.all()
        if len(downloads) != len(self._row_by_id):
            # Ada yang ditambahkan dari dialog; pastikan semua punya baris.
            for dl in downloads:
                self._ensure_row(dl)
        for dl in downloads:
            self._update_row(dl)
            prev_st = self._known_statuses.get(dl.id)
            if prev_st is not None and prev_st != Status.COMPLETED and dl.status == Status.COMPLETED:
                self._notify_download_completed(dl)
            self._known_statuses[dl.id] = dl.status

        self._update_sidebar_counts(downloads)
        self._apply_table_filter()

        sig = tuple((d.id, d.status, d.dest_path, d.config.url) for d in downloads)
        if sig != self._last_saved_sig:
            self._last_saved_sig = sig
            save_queue(self.manager)

        active = self.manager.active_count()
        total_speed = sum(
            d.progress().speed for d in downloads if d.status == Status.DOWNLOADING
        )
        sched_parts: list[str] = []
        if self.settings.schedule_start_enabled:
            sched_parts.append(f"Mulai {self.settings.schedule_start_time}")
        if self.settings.schedule_stop_enabled:
            sched_parts.append(f"Jeda {self.settings.schedule_stop_time}")
        sched_txt = f"  ·  ⏰ Jadwal: {' / '.join(sched_parts)}" if sched_parts else ""
        self._status_label.setText(
            f"{len(downloads)} unduhan · {active} aktif{sched_txt}"
        )
        speed_txt = f"Total: {human_speed(total_speed)}" if total_speed else ""
        self._speed_label.setText(speed_txt)
        if self._tray is not None:
            tip = f"Palevi Download Manager — {active} aktif"
            if total_speed:
                tip += f" · {human_speed(total_speed)}"
            self._tray.setToolTip(tip)

        self._check_schedule_tick()
        self._check_post_download_action()

    def _check_schedule_tick(self) -> None:
        now_hm = datetime.now().strftime("%H:%M")
        trig = check_schedule_transition(
            self._last_schedule_hm,
            now_hm,
            start_enabled=self.settings.schedule_start_enabled,
            start_hm=self.settings.schedule_start_time,
            stop_enabled=self.settings.schedule_stop_enabled,
            stop_hm=self.settings.schedule_stop_time,
        )
        self._last_schedule_hm = now_hm
        if trig == "start":
            self.manager.resume_all()
        elif trig == "stop":
            self.manager.pause_all()

    def _notify_download_completed(self, dl: Download) -> None:
        if not self.settings.notify_on_complete or self._tray is None:
            return
        self._last_notified_dest = dl.dest_path
        size_txt = f" ({human_bytes(dl.size)})" if dl.size else ""
        self._tray.showMessage(
            "Unduhan Selesai — PDM",
            f"{dl.filename}{size_txt}",
            app_icon(),
            5000,
        )

    # ---- siklus hidup ----------------------------------------------------

    def showEvent(self, event) -> None:
        super().showEvent(event)
        enable_dark_titlebar(self)

    def quit_application(self) -> None:
        """Keluar penuh dari aplikasi (menutup tray, menghentikan server IPC & unduhan)."""
        self._force_quit = True
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def closeEvent(self, event) -> None:
        if (
            not self._force_quit
            and self._tray is not None
            and self.settings.minimize_to_tray
        ):
            event.ignore()
            self.hide()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self._tray.showMessage(
                    "Palevi Download Manager",
                    "PDM tetap berjalan di System Tray agar unduhan & auto-capture browser tetap aktif.",
                    app_icon(),
                    3500,
                )
            return

        self._timer.stop()
        if self._tray is not None:
            self._tray.hide()
        for pop in list(self._progress_popups.values()):
            try:
                pop.close()
            except Exception:  # noqa: BLE001
                pass
        self._progress_popups.clear()
        try:
            self._ipc_server.stop()
        except Exception:  # noqa: BLE001
            pass
        self.settings.save()
        self.manager.shutdown(wait=True, timeout=8.0)
        save_queue(self.manager)
        super().closeEvent(event)
        app = QApplication.instance()
        if app is not None:
            app.quit()
