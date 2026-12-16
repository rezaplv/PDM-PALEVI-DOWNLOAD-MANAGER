"""Popup bergaya Dark Luxury Modern yang muncul tepat di tengah layar (di atas browser):
1. `DownloadInfoPopup`: kartu hero berkas (ikon ekstensi berwarna + pill kategori,
   ukuran, multi-koneksi) dan tombol Mulai Unduh / Unduh Nanti / Batal.
2. `DownloadProgressPopup`: dashboard telemetri real-time (3 kartu metrik besar:
   Kecepatan, Terunduh, Estimasi Sisa) + progress bar gradien + peta pita koneksi paralel.
"""

from __future__ import annotations

from collections import deque
import os
import subprocess
import sys
import threading
import urllib.parse
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFontMetrics,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..core.downloader import Status
from ..core.media import (
    MediaFormatOption,
    MediaInfo,
    default_media_options,
    has_ffmpeg,
    has_playlist_hint,
    looks_like_media,
    probe_media,
)
from ..core.probe import build_headers, filename_from_url, probe as probe_url
from ..core.segments import Segment
from ..core.utils import (
    categorize,
    check_disk_space,
    human_bytes,
    human_duration,
    human_speed,
    sanitize_filename,
)
from .theme import app_icon, enable_dark_titlebar, file_badge_pixmap


def center_on_active_screen(widget: QWidget) -> None:
    """Posisikan jendela tepat di tengah layar tempat kursor/browser berada."""
    screen = QGuiApplication.screenAt(QCursor.pos())
    if screen is None:
        screen = QGuiApplication.primaryScreen()
    if screen is None:
        return
    avail = screen.availableGeometry()
    geo = widget.frameGeometry()
    geo.moveCenter(avail.center())
    widget.move(geo.topLeft())


def force_foreground_window(widget: QWidget, *, keep_on_top: bool = False) -> None:
    """Tembus pembatasan Foreground Lock Windows 10/11 agar popup muncul
    tepat di atas browser yang sedang aktif."""
    enable_dark_titlebar(widget)
    widget.show()
    center_on_active_screen(widget)
    widget.raise_()
    widget.activateWindow()

    if not sys.platform.startswith("win"):
        return

    try:
        import ctypes

        hwnd = int(widget.winId())
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        HWND_TOPMOST = -1
        HWND_NOTOPMOST = -2
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_SHOWWINDOW = 0x0040
        SW_RESTORE = 9

        if widget.isMinimized():
            user32.ShowWindow(hwnd, SW_RESTORE)

        user32.SetWindowPos(
            ctypes.c_void_p(hwnd),
            ctypes.c_void_p(HWND_TOPMOST),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW,
        )

        fg_hwnd = user32.GetForegroundWindow()
        fg_tid = user32.GetWindowThreadProcessId(ctypes.c_void_p(fg_hwnd), None)
        cur_tid = kernel32.GetCurrentThreadId()
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(fg_tid, cur_tid, True))
        try:
            user32.BringWindowToTop(ctypes.c_void_p(hwnd))
            user32.SetForegroundWindow(ctypes.c_void_p(hwnd))
        finally:
            if attached:
                user32.AttachThreadInput(fg_tid, cur_tid, False)

        if not keep_on_top:
            def _drop_topmost() -> None:
                if not widget.isVisible():
                    return
                try:
                    user32.SetWindowPos(
                        ctypes.c_void_p(int(widget.winId())),
                        ctypes.c_void_p(HWND_NOTOPMOST),
                        0,
                        0,
                        0,
                        0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW,
                    )
                except Exception:  # noqa: BLE001
                    pass

            QTimer.singleShot(400, _drop_topmost)
    except Exception:  # noqa: BLE001
        pass


def _reveal_path(parent: QWidget, path: Path) -> None:
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.run(["open", str(path)], check=False)
        else:
            subprocess.run(["xdg-open", str(path)], check=False)
    except OSError as exc:
        QMessageBox.warning(parent, "PDM", f"Tidak bisa membuka: {exc}")


def _pill_style(bg: str, fg: str, border: str) -> str:
    return (
        f"QLabel {{ background-color: {bg}; color: {fg}; border: 1px solid {border}; "
        "border-radius: 10px; padding: 3px 10px; font-size: 11.5px; font-weight: 700; }"
    )


def _elide_middle(label: QLabel, text: str, max_px: int = 410) -> None:
    fm = QFontMetrics(label.font())
    label.setText(fm.elidedText(text, Qt.TextElideMode.ElideMiddle, max_px))
    label.setToolTip(text)


# ---- 1. Popup Konfirmasi "Informasi Berkas Unduhan" -----------------------


class _ProbeBridge(QObject):
    finished = Signal(str, object, bool, str)  # (filename, size, resumable, error)
    media_finished = Signal(object, str)       # (MediaInfo | None, error)


class DownloadInfoPopup(QDialog):
    """Popup konfirmasi modern di tengah browser saat unduhan baru ditangkap."""

    ACTION_CANCEL = 0
    ACTION_START = 1
    ACTION_LATER = 2
    ACTION_PLAYLIST = 3

    def __init__(
        self,
        *,
        url: str,
        default_base_dir: str,
        organize_by_category: bool = True,
        initial_filename: str = "",
        referer: str = "",
        headers: dict[str, str] | None = None,
        force_media: bool = False,
        audio_only: bool = False,
        verify_tls: bool = True,
    ) -> None:
        super().__init__(
            None,
            Qt.WindowType.Window
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowCloseButtonHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setWindowTitle("Unduhan Baru — PDM")
        self.setWindowIcon(app_icon())
        self.setMinimumWidth(620)

        self._url = url.strip()
        self._base_dir = Path(default_base_dir)
        self._organize = organize_by_category
        self._referer = referer
        self._headers = dict(headers or {})
        self._verify_tls = verify_tls
        self._choice = self.ACTION_CANCEL
        self._user_edited_name = False
        self._user_edited_dir = False
        self._media_info: MediaInfo | None = None
        self._media_probe_started = False
        self._current_options: list[MediaFormatOption] = []
        self._known_required_bytes: int | None = None
        self._disk_enough = True

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(14)

        is_media = bool(force_media or audio_only or looks_like_media(self._url))
        guessed_name = sanitize_filename(
            initial_filename or filename_from_url(self._url), fallback=""
        )
        display_title = guessed_name or ("Video / Audio Stream" if is_media else "Memeriksa berkas...")
        init_cat = ("Musik" if audio_only else "Video") if is_media else categorize(guessed_name or self._url)

        # ---- Kartu Hero Berkas ----
        hero = QFrame()
        hero.setObjectName("heroCard")
        hero_lay = QHBoxLayout(hero)
        hero_lay.setContentsMargins(16, 14, 16, 14)
        hero_lay.setSpacing(14)

        self._badge_lbl = QLabel()
        self._badge_lbl.setFixedSize(52, 52)
        self._badge_lbl.setPixmap(file_badge_pixmap(guessed_name, init_cat, 52))
        hero_lay.addWidget(self._badge_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        hero_info = QVBoxLayout()
        hero_info.setSpacing(7)

        self._hero_title = QLabel()
        self._hero_title.setStyleSheet(
            "font-size: 15px; font-weight: 700; color: #F8FAFC;"
        )
        _elide_middle(self._hero_title, display_title, 440)
        hero_info.addWidget(self._hero_title)

        pills_row = QHBoxLayout()
        pills_row.setSpacing(7)

        self._pill_cat = QLabel(init_cat)
        self._pill_cat.setStyleSheet(_pill_style("#172554", "#93C5FD", "#1E40AF"))

        self._pill_size = QLabel("Ukuran: Memeriksa...")
        self._pill_size.setStyleSheet(_pill_style("#1E293B", "#E2E8F0", "#334155"))

        self._pill_cap = QLabel("Menghubungi server...")
        self._pill_cap.setStyleSheet(_pill_style("#1E293B", "#94A3B8", "#334155"))

        pills_row.addWidget(self._pill_cat)
        pills_row.addWidget(self._pill_size)
        pills_row.addWidget(self._pill_cap)
        pills_row.addStretch(1)
        hero_info.addLayout(pills_row)

        hero_lay.addLayout(hero_info, 1)
        root.addWidget(hero)

        # ---- Kartu Formulir Pengaturan Berkas ----
        card = QFrame()
        card.setObjectName("sectionCard")
        grid = QGridLayout(card)
        grid.setContentsMargins(16, 14, 16, 14)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 0)

        lbl_style = "color: #94A3B8; font-weight: 600; font-size: 12.5px;"

        lbl_name = QLabel("Nama berkas")
        lbl_name.setStyleSheet(lbl_style)
        self.name_edit = QLineEdit(guessed_name)
        self.name_edit.setPlaceholderText("Otomatis terisi dari server...")
        self.name_edit.textEdited.connect(self._on_name_edited)
        grid.addWidget(lbl_name, 0, 0)
        grid.addWidget(self.name_edit, 0, 1, 1, 2)

        lbl_dir = QLabel("Simpan ke")
        lbl_dir.setStyleSheet(lbl_style)
        init_dir = self._compute_auto_dir(guessed_name or self._url, is_media, audio_only)
        self.dir_edit = QLineEdit(str(init_dir))
        self.dir_edit.textEdited.connect(self._on_dir_edited)
        browse_btn = QPushButton("Pilih...")
        browse_btn.clicked.connect(self._pick_dir)
        grid.addWidget(lbl_dir, 1, 0)
        grid.addWidget(self.dir_edit, 1, 1)
        grid.addWidget(browse_btn, 1, 2)

        self._lbl_disk = QLabel("")
        self._lbl_disk.setWordWrap(True)
        self._lbl_disk.setStyleSheet("font-size: 11px; color: #94A3B8;")
        grid.addWidget(self._lbl_disk, 2, 1, 1, 2)

        lbl_url = QLabel("Sumber URL")
        lbl_url.setStyleSheet(lbl_style)
        self.url_edit = QLineEdit(self._url)
        self.url_edit.setReadOnly(True)
        self.url_edit.setCursorPosition(0)
        self.url_edit.setToolTip(self._url)
        grid.addWidget(lbl_url, 3, 0)
        grid.addWidget(self.url_edit, 3, 1, 1, 2)

        media_row = QHBoxLayout()
        media_row.setSpacing(14)
        self.media_chk = QCheckBox("Mode Video / Stream (yt-dlp)")
        self.media_chk.setChecked(is_media)
        self.media_chk.toggled.connect(self._on_media_toggled)

        audio_txt = (
            "Audio saja (.mp3 otomatis)"
            if has_ffmpeg()
            else "Audio saja (.m4a/.webm)"
        )
        self.audio_chk = QCheckBox(audio_txt)
        self.audio_chk.setChecked(bool(audio_only))
        self.audio_chk.setEnabled(self.media_chk.isChecked())
        self.media_chk.toggled.connect(self.audio_chk.setEnabled)
        self.audio_chk.toggled.connect(self._on_media_toggled)

        media_row.addWidget(self.media_chk)
        media_row.addWidget(self.audio_chk)
        media_row.addStretch(1)

        if has_playlist_hint(self._url):
            self.btn_playlist = QPushButton("Pilih dari Playlist...")
            self.btn_playlist.setToolTip("Buka daftar seluruh video/lagu di playlist ini")
            self.btn_playlist.clicked.connect(self._accept_playlist)
            media_row.addWidget(self.btn_playlist)

        grid.addLayout(media_row, 4, 1, 1, 2)

        # Pemilih kualitas/format & ukuran (muncul saat mode Video/Audio aktif)
        self._lbl_format = QLabel("Kualitas / Format")
        self._lbl_format.setStyleSheet(lbl_style)
        self.format_combo = QComboBox()
        self.format_combo.addItem("Memeriksa daftar kualitas & ukuran...")
        self.format_combo.currentIndexChanged.connect(self._on_format_selected)
        grid.addWidget(self._lbl_format, 5, 0)
        grid.addWidget(self.format_combo, 5, 1, 1, 2)

        self._lbl_format_hint = QLabel("")
        self._lbl_format_hint.setStyleSheet(
            "font-size: 11px; color: #94A3B8; padding-top: 1px;"
        )
        self._lbl_format_hint.setWordWrap(True)
        self._lbl_format_hint.hide()
        grid.addWidget(self._lbl_format_hint, 6, 1, 1, 2)

        self._lbl_format.setVisible(is_media)
        self.format_combo.setVisible(is_media)
        self._refresh_disk_status()

        root.addWidget(card)

        # ---- Baris Tombol Aksi ----
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.btn_cancel = QPushButton("Batal")
        self.btn_cancel.setObjectName("btnGhost")
        self.btn_cancel.clicked.connect(self.reject)

        self.btn_later = QPushButton("Unduh Nanti")
        self.btn_later.clicked.connect(self._accept_later)

        self.btn_start = QPushButton("⬇   Mulai Unduh")
        self.btn_start.setObjectName("btnPrimary")
        self.btn_start.setDefault(True)
        self.btn_start.setMinimumWidth(165)
        self.btn_start.clicked.connect(self._accept_start)

        btn_row.addWidget(self.btn_cancel)
        btn_row.addStretch(1)
        btn_row.addWidget(self.btn_later)
        btn_row.addWidget(self.btn_start)
        root.addLayout(btn_row)

        self._bridge = _ProbeBridge(self)
        self._bridge.finished.connect(self._on_probe_done)
        self._bridge.media_finished.connect(self._on_media_probe_done)

        if is_media:
            self._apply_media_pills()
            self._start_media_probe()
        else:
            self._start_background_probe()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        enable_dark_titlebar(self)
        QTimer.singleShot(0, lambda: force_foreground_window(self, keep_on_top=True))
        self.btn_start.setFocus()

    def _compute_auto_dir(self, name_hint: str, is_media: bool, is_audio: bool) -> Path:
        if not self._organize:
            return self._base_dir
        if is_media:
            return self._base_dir / ("Musik" if is_audio else "Video")
        return self._base_dir / categorize(name_hint)

    def _refresh_visual_identity(self, name: str) -> None:
        is_media = self.media_chk.isChecked()
        is_audio = is_media and self.audio_chk.isChecked()
        cat = ("Musik" if is_audio else "Video") if is_media else categorize(name or self._url)
        self._pill_cat.setText(cat)
        self._badge_lbl.setPixmap(file_badge_pixmap(name, cat, 52))
        if name:
            _elide_middle(self._hero_title, name, 440)

    def _apply_media_pills(self) -> None:
        is_audio = self.audio_chk.isChecked()
        cat = "Musik" if is_audio else "Video"
        self._pill_cat.setText(cat)
        self._badge_lbl.setPixmap(file_badge_pixmap("", cat, 52))
        if self._media_info is None:
            self._pill_size.setText("Memeriksa format...")
            self._pill_size.setStyleSheet(_pill_style("#1E293B", "#E2E8F0", "#334155"))
            self._pill_cap.setText("⏳ Mengambil daftar kualitas...")
            self._pill_cap.setStyleSheet(_pill_style("#172554", "#93C5FD", "#1E40AF"))
        else:
            dur = (
                f" · {human_duration(self._media_info.duration)}"
                if self._media_info.duration
                else ""
            )
            self._pill_cap.setText(f"⚡ yt-dlp Siap{dur}")
            self._pill_cap.setStyleSheet(_pill_style("#064E3B", "#6EE7B7", "#059669"))

    def _on_name_edited(self, text: str) -> None:
        self._user_edited_name = True
        clean = text.strip()
        self._refresh_visual_identity(clean)
        if not self._user_edited_dir and not self.media_chk.isChecked():
            self.dir_edit.setText(
                str(self._compute_auto_dir(clean, False, False))
            )

    def _on_dir_edited(self, _text: str) -> None:
        self._user_edited_dir = True
        self._refresh_disk_status()

    def _refresh_disk_status(self) -> None:
        target = self.dir_edit.text().strip() or str(self._base_dir)
        enough, free_b = check_disk_space(target, self._known_required_bytes)
        self._disk_enough = enough
        if free_b is None:
            self._lbl_disk.hide()
            return
        self._lbl_disk.show()
        if not enough and self._known_required_bytes:
            self._lbl_disk.setStyleSheet(
                "background-color: #450A0A; color: #FCA5A5; border: 1px solid #DC2626; "
                "border-radius: 6px; padding: 5px 8px; font-size: 11.5px; font-weight: 700;"
            )
            self._lbl_disk.setText(
                f"⚠ Ruang drive tidak cukup! Sisa {human_bytes(free_b)}, "
                f"dibutuhkan {human_bytes(self._known_required_bytes)} — pilih drive/folder lain."
            )
        else:
            self._lbl_disk.setStyleSheet("font-size: 11px; color: #64748B;")
            self._lbl_disk.setText(f"Sisa ruang bebas di drive: {human_bytes(free_b)}")

    def _on_media_toggled(self) -> None:
        is_media = self.media_chk.isChecked()
        is_audio = self.audio_chk.isChecked() and is_media
        name = self.name_edit.text().strip()
        self._lbl_format.setVisible(is_media)
        self.format_combo.setVisible(is_media)
        if not is_media:
            self._lbl_format_hint.hide()
        if is_media:
            self._apply_media_pills()
            if self._media_info is not None:
                self._populate_format_combo()
            elif self._media_probe_started and self._current_options:
                # Sudah selesai probe tapi gagal -> tetap tukar preset Video/Audio
                self._apply_fallback_format_presets()
            else:
                self._start_media_probe()
        else:
            self._refresh_visual_identity(name)
        if not self._user_edited_dir:
            self.dir_edit.setText(
                str(self._compute_auto_dir(name or self._url, is_media, is_audio))
            )

    def _start_media_probe(self) -> None:
        if self._media_probe_started:
            return
        self._media_probe_started = True
        url = self._url
        hdrs = dict(self._headers)
        referer = self._referer
        verify = self._verify_tls

        def _worker() -> None:
            try:
                info = probe_media(
                    url, headers=hdrs, referer=referer, verify_tls=verify
                )
                self._bridge.media_finished.emit(info, "")
            except Exception as exc:  # noqa: BLE001
                msg = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
                self._bridge.media_finished.emit(None, msg)

        threading.Thread(target=_worker, name="tdl-media-probe", daemon=True).start()

    def _apply_fallback_format_presets(self) -> None:
        is_audio = self.audio_chk.isChecked()
        self._current_options = default_media_options(audio_only=is_audio)
        self.format_combo.blockSignals(True)
        self.format_combo.clear()
        for opt in self._current_options:
            self.format_combo.addItem(opt.label)
        self.format_combo.setCurrentIndex(0)
        self.format_combo.blockSignals(False)
        self._on_format_selected(0)

    def _on_media_probe_done(self, info: object, error: str) -> None:
        if error or not isinstance(info, MediaInfo):
            if self.media_chk.isChecked():
                self._apply_fallback_format_presets()
                self._pill_size.setText("Preset Kualitas")
                self._pill_cap.setText("⚡ yt-dlp Siap")
                self._pill_cap.setStyleSheet(_pill_style("#064E3B", "#6EE7B7", "#059669"))
                if error:
                    self._lbl_format_hint.setText(
                        f"Info ukuran otomatis belum tersedia ({error[:90]}). Pilih preset kualitas di atas."
                    )
                    self._lbl_format_hint.show()
            return

        self._media_info = info
        if not self.media_chk.isChecked():
            return

        title = sanitize_filename(info.title, fallback="Video")
        _elide_middle(self._hero_title, info.title, 440)
        if not self._user_edited_name:
            self.name_edit.setText(title)
        self._apply_media_pills()
        self._populate_format_combo()

    def _populate_format_combo(self) -> None:
        if self._media_info is None:
            return
        is_audio = self.audio_chk.isChecked()
        options = (
            self._media_info.audio_options
            if is_audio
            else self._media_info.video_options
        )
        self._current_options = list(options)
        self.format_combo.blockSignals(True)
        self.format_combo.clear()
        for opt in self._current_options:
            self.format_combo.addItem(opt.label)
        self.format_combo.setCurrentIndex(0)
        self.format_combo.blockSignals(False)

        if (not is_audio) and self._media_info.needs_ffmpeg_for_hd:
            self._lbl_format_hint.setText(
                "Catatan: Pasang ffmpeg di PATH untuk membuka resolusi 1080p/4K & konversi otomatis .MP3."
            )
            self._lbl_format_hint.show()
        else:
            self._lbl_format_hint.hide()

        self._on_format_selected(0)

    def _on_format_selected(self, idx: int) -> None:
        if not self.media_chk.isChecked():
            return
        if 0 <= idx < len(self._current_options):
            opt = self._current_options[idx]
            cat = "Musik" if opt.audio_only else "Video"
            self._pill_cat.setText(cat)
            ext_hint = f"file.{opt.ext}" if opt.ext else ""
            self._badge_lbl.setPixmap(file_badge_pixmap(ext_hint, cat, 52))
            if opt.size:
                self._known_required_bytes = opt.size
                self._pill_size.setText(f"~{human_bytes(opt.size)}")
                self._pill_size.setStyleSheet(_pill_style("#0F2942", "#7DD3FC", "#0284C7"))
            else:
                self._known_required_bytes = None
                self._pill_size.setText("Ukuran dinamis")
                self._pill_size.setStyleSheet(_pill_style("#1E293B", "#E2E8F0", "#334155"))
            self._refresh_disk_status()

    def _pick_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, "Pilih folder tujuan", self.dir_edit.text() or str(self._base_dir)
        )
        if chosen:
            self._user_edited_dir = True
            self.dir_edit.setText(chosen)
            self._refresh_disk_status()

    def _start_background_probe(self) -> None:
        url = self._url
        hdrs = build_headers(self._headers, self._referer)
        verify = self._verify_tls

        def _worker() -> None:
            try:
                info = probe_url(
                    url, headers=hdrs, timeout=12.0, verify_tls=verify
                )
                self._bridge.finished.emit(
                    sanitize_filename(info.filename),
                    info.size,
                    info.resumable,
                    "",
                )
            except Exception as exc:  # noqa: BLE001
                self._bridge.finished.emit("", None, False, str(exc))

        threading.Thread(target=_worker, name="tdl-popup-probe", daemon=True).start()

    def _on_probe_done(
        self, filename: str, size: object, resumable: bool, error: str
    ) -> None:
        if self.media_chk.isChecked():
            return
        if error:
            self._pill_size.setText("Gagal memeriksa")
            self._pill_cap.setText("Periksa tautan")
            self._pill_cap.setStyleSheet(_pill_style("#450A0A", "#FCA5A5", "#DC2626"))
            self._hero_title.setToolTip(error)
            return

        if filename and not self._user_edited_name:
            self.name_edit.setText(filename)
        effective_name = self.name_edit.text().strip() or filename
        self._refresh_visual_identity(effective_name)

        if not self._user_edited_dir:
            self.dir_edit.setText(
                str(self._compute_auto_dir(effective_name, False, False))
            )

        size_int = int(size) if isinstance(size, int) and size > 0 else None
        self._known_required_bytes = size_int
        self._refresh_disk_status()
        self._pill_size.setText(
            human_bytes(size_int) if size_int else "Ukuran dinamis"
        )
        self._pill_size.setStyleSheet(_pill_style("#0F2942", "#7DD3FC", "#0284C7"))

        if resumable:
            self._pill_cap.setText("⚡ Multi-Koneksi · Resume Aktif")
            self._pill_cap.setStyleSheet(_pill_style("#064E3B", "#6EE7B7", "#059669"))
        else:
            self._pill_cap.setText("1 Koneksi Standar")
            self._pill_cap.setStyleSheet(_pill_style("#3B2A0F", "#FCD34D", "#D97706"))

    def _accept_start(self) -> None:
        if not self._disk_enough:
            ans = QMessageBox.warning(
                self,
                "Ruang Disk Tidak Cukup — PDM",
                "Sisa ruang drive tujuan lebih kecil daripada ukuran berkas.\n"
                "Tetap paksa mulai mengunduh?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        self._choice = self.ACTION_START
        self.accept()

    def _accept_later(self) -> None:
        self._choice = self.ACTION_LATER
        self.accept()

    def _accept_playlist(self) -> None:
        self._choice = self.ACTION_PLAYLIST
        self.accept()

    @property
    def choice(self) -> int:
        return self._choice

    def result_filename(self) -> str:
        return self.name_edit.text().strip()

    def result_dest_dir(self) -> Path | None:
        if not self._user_edited_dir:
            return None
        raw = self.dir_edit.text().strip()
        return Path(raw) if raw else None

    def use_media(self) -> bool:
        return self.media_chk.isChecked()

    def audio_only_selected(self) -> bool:
        return self.media_chk.isChecked() and self.audio_chk.isChecked()

    def result_format_spec(self) -> str:
        idx = self.format_combo.currentIndex()
        if self.media_chk.isChecked() and 0 <= idx < len(self._current_options):
            return self._current_options[idx].format_spec
        return ""


# ---- 2. Dashboard Progres Unduhan + Peta Pita Multi-Koneksi ---------------


class SpeedGraphWidget(QWidget):
    """Grafik garis kecepatan real-time (sparkline area gradien sapphire-cyan)."""

    def __init__(self, max_points: int = 90, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(48)
        self._samples: deque[float] = deque(maxlen=max(10, int(max_points)))
        self.peak_bps: float = 0.0

    def push_speed(self, bps: float) -> None:
        val = max(0.0, float(bps))
        self._samples.append(val)
        if val > self.peak_bps:
            self.peak_bps = val
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)

        clip = QPainterPath()
        clip.addRoundedRect(rect, 6.0, 6.0)
        painter.save()
        painter.setClipPath(clip)
        painter.fillRect(rect, QColor("#0B101D"))

        # Garis kisi tengah tipis
        mid_y = rect.top() + rect.height() * 0.5
        painter.setPen(QPen(QColor("#17223B"), 1.0, Qt.PenStyle.DashLine))
        painter.drawLine(int(rect.left() + 4), int(mid_y), int(rect.right() - 4), int(mid_y))

        if len(self._samples) >= 2:
            top_val = max(max(self._samples), 64 * 1024.0) * 1.12
            w = rect.width()
            h = rect.height()
            pad_top = 5.0
            usable_h = max(8.0, h - pad_top - 2.0)
            step_x = w / (self._samples.maxlen - 1)
            start_slot = self._samples.maxlen - len(self._samples)

            pts: list[QPointF] = []
            for i, s in enumerate(self._samples):
                x = rect.left() + (start_slot + i) * step_x
                y = rect.bottom() - 1.0 - (min(s, top_val) / top_val) * usable_h
                pts.append(QPointF(x, y))

            area = QPainterPath()
            area.moveTo(pts[0].x(), rect.bottom())
            for pt in pts:
                area.lineTo(pt)
            area.lineTo(pts[-1].x(), rect.bottom())
            area.closeSubpath()

            fill = QLinearGradient(0.0, rect.top(), 0.0, rect.bottom())
            fill.setColorAt(0.0, QColor(56, 189, 248, 92))
            fill.setColorAt(1.0, QColor(37, 99, 235, 8))
            painter.fillPath(area, fill)

            line_path = QPainterPath()
            line_path.moveTo(pts[0])
            for pt in pts[1:]:
                line_path.lineTo(pt)
            painter.setPen(QPen(QColor("#38BDF8"), 1.7))
            painter.drawPath(line_path)

        painter.restore()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#223252"), 1.0))
        painter.drawRoundedRect(rect, 6.0, 6.0)
        painter.end()


class SegmentedBarWidget(QWidget):
    """Peta visual potongan paralel bergaya Dark Luxury (gradien sapphire-cyan)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(26)
        self.setMaximumHeight(28)
        self._segments: list[Segment] = []
        self._total: int = 0

    def set_data(self, segments: list[Segment], total: int | None) -> None:
        self._segments = segments
        self._total = int(total or 0)
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)

        clip = QPainterPath()
        clip.addRoundedRect(rect, 6.0, 6.0)
        painter.save()
        painter.setClipPath(clip)

        # Track gelap obsidian
        painter.fillRect(rect, QColor("#0B101D"))

        if self._total > 0 and self._segments:
            w = rect.width()
            h = rect.height()
            grad = QLinearGradient(0.0, rect.top(), 0.0, rect.bottom())
            grad.setColorAt(0.0, QColor("#38BDF8"))
            grad.setColorAt(0.45, QColor("#3B82F6"))
            grad.setColorAt(1.0, QColor("#1D4ED8"))

            glow_head = QColor("#BAE6FD")
            div_pen = QPen(QColor("#1E293B"), 1.0)

            for seg in self._segments:
                done = seg.downloaded
                if done > 0:
                    x0 = rect.left() + (seg.start / self._total) * w
                    fw = max(2.0, (done / self._total) * w)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(grad)
                    painter.drawRect(
                        QRectF(x0, rect.top(), min(fw, rect.right() - x0), h)
                    )
                    if seg.active and not seg.done:
                        hx = min(rect.right() - 2.5, x0 + fw - 2.5)
                        painter.setBrush(glow_head)
                        painter.drawRect(QRectF(hx, rect.top(), 2.5, h))

                if seg.start > 0:
                    sx = rect.left() + (seg.start / self._total) * w
                    painter.setPen(div_pen)
                    painter.drawLine(
                        int(sx), int(rect.top()), int(sx), int(rect.bottom())
                    )

        painter.restore()

        # Bingkai halus
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#263656"), 1.0))
        painter.drawRoundedRect(rect, 6.0, 6.0)
        painter.end()


def _build_metric_card(title: str) -> tuple[QFrame, QLabel, QLabel]:
    card = QFrame()
    card.setObjectName("metricCard")
    card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    lay = QVBoxLayout(card)
    lay.setContentsMargins(13, 10, 13, 10)
    lay.setSpacing(3)

    lbl_title = QLabel(title.upper())
    lbl_title.setStyleSheet(
        "font-size: 10.5px; font-weight: 700; color: #64748B; letter-spacing: 0.6px;"
    )

    lbl_value = QLabel("—")
    lbl_value.setStyleSheet(
        "font-size: 17px; font-weight: 800; color: #F8FAFC;"
    )

    lbl_sub = QLabel("")
    lbl_sub.setStyleSheet("font-size: 11px; color: #94A3B8;")

    lay.addWidget(lbl_title)
    lay.addWidget(lbl_value)
    lay.addWidget(lbl_sub)
    return card, lbl_value, lbl_sub


_STATUS_PILL: dict[Status, tuple[str, str, str, str]] = {
    Status.QUEUED: ("●  Menunggu Antrean", "#1E293B", "#CBD5E1", "#334155"),
    Status.PROBING: ("●  Menghubungi Server", "#172554", "#93C5FD", "#1D4ED8"),
    Status.DOWNLOADING: ("●  Mengunduh", "#0F2942", "#38BDF8", "#0284C7"),
    Status.PAUSED: ("●  Dijeda", "#3B260B", "#FCD34D", "#D97706"),
    Status.COMPLETED: ("✓  Selesai", "#064E3B", "#6EE7B7", "#059669"),
    Status.ERROR: ("✕  Gagal", "#450A0A", "#FCA5A5", "#DC2626"),
    Status.CANCELED: ("✕  Dibatalkan", "#1F2430", "#94A3B8", "#334155"),
}


class DownloadProgressPopup(QDialog):
    """Dashboard progres per-unduhan bergaya Dark Luxury di tengah layar."""

    def __init__(
        self,
        download,
        *,
        on_pause: Callable[[str], None],
        on_resume: Callable[[str], None],
        on_cancel: Callable[[str], None],
        on_show_main: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(
            None,
            Qt.WindowType.Window
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint,
        )
        self._dl = download
        self._on_pause = on_pause
        self._on_resume = on_resume
        self._on_cancel = on_cancel
        self._on_show_main = on_show_main
        self._announced_done = False

        self.setWindowTitle("PDM — Progres Unduhan")
        self.setWindowIcon(app_icon())
        self.setMinimumWidth(625)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(13)

        # ---- 1. Header Kartu Berkas + Status Pill ----
        hero = QFrame()
        hero.setObjectName("heroCard")
        hero_lay = QHBoxLayout(hero)
        hero_lay.setContentsMargins(15, 13, 15, 13)
        hero_lay.setSpacing(13)

        self._badge = QLabel()
        self._badge.setFixedSize(48, 48)
        hero_lay.addWidget(self._badge, 0, Qt.AlignmentFlag.AlignVCenter)

        title_col = QVBoxLayout()
        title_col.setSpacing(4)

        self._lbl_file = QLabel()
        self._lbl_file.setStyleSheet(
            "font-size: 15px; font-weight: 700; color: #F8FAFC;"
        )

        host = urllib.parse.urlsplit(download.config.url).netloc or download.config.url
        self._lbl_host = QLabel(f"Sumber: {host}")
        self._lbl_host.setStyleSheet("font-size: 11.5px; color: #94A3B8;")

        title_col.addWidget(self._lbl_file)
        title_col.addWidget(self._lbl_host)
        hero_lay.addLayout(title_col, 1)

        self._status_pill = QLabel("●  Memulai")
        hero_lay.addWidget(self._status_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(hero)

        # ---- 2. Tiga Kartu Telemetri Utama ----
        metrics_row = QHBoxLayout()
        metrics_row.setSpacing(10)

        c_speed, self._val_speed, self._sub_speed = _build_metric_card("Kecepatan")
        self._val_speed.setStyleSheet(
            "font-size: 17px; font-weight: 800; color: #38BDF8;"
        )
        c_size, self._val_size, self._sub_size = _build_metric_card("Terunduh")
        c_eta, self._val_eta, self._sub_eta = _build_metric_card("Estimasi Sisa")

        metrics_row.addWidget(c_speed)
        metrics_row.addWidget(c_size)
        metrics_row.addWidget(c_eta)
        root.addLayout(metrics_row)

        # ---- 3. Kartu Progress Bar & Peta Koneksi Paralel ----
        prog_card = QFrame()
        prog_card.setObjectName("sectionCard")
        prog_lay = QVBoxLayout(prog_card)
        prog_lay.setContentsMargins(15, 13, 15, 14)
        prog_lay.setSpacing(9)

        pct_header = QHBoxLayout()
        lbl_prog_caption = QLabel("Kemajuan Unduhan")
        lbl_prog_caption.setStyleSheet(
            "font-size: 12px; font-weight: 600; color: #CBD5E1;"
        )
        self._lbl_pct = QLabel("0.0%")
        self._lbl_pct.setStyleSheet(
            "font-size: 14px; font-weight: 800; color: #38BDF8;"
        )
        pct_header.addWidget(lbl_prog_caption)
        pct_header.addStretch(1)
        pct_header.addWidget(self._lbl_pct)
        prog_lay.addLayout(pct_header)

        self._bar = QProgressBar()
        self._bar.setRange(0, 1000)
        self._bar.setValue(0)
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(14)
        prog_lay.addWidget(self._bar)

        # Grafik kecepatan real-time (sparkline)
        graph_hdr = QHBoxLayout()
        graph_title = QLabel("Grafik Kecepatan Real-Time")
        graph_title.setStyleSheet("font-size: 11.5px; font-weight: 600; color: #94A3B8;")
        self._lbl_peak = QLabel("")
        self._lbl_peak.setStyleSheet("font-size: 11px; color: #64748B;")
        graph_hdr.addWidget(graph_title)
        graph_hdr.addStretch(1)
        graph_hdr.addWidget(self._lbl_peak)
        prog_lay.addLayout(graph_hdr)

        self._speed_graph = SpeedGraphWidget()
        prog_lay.addWidget(self._speed_graph)

        # Bagian peta koneksi paralel
        self._seg_wrap = QWidget()
        seg_lay = QVBoxLayout(self._seg_wrap)
        seg_lay.setContentsMargins(0, 4, 0, 0)
        seg_lay.setSpacing(6)

        seg_hdr = QHBoxLayout()
        seg_title = QLabel("Peta Koneksi Paralel Real-Time")
        seg_title.setStyleSheet("font-size: 11.5px; font-weight: 600; color: #94A3B8;")
        self._lbl_seg_count = QLabel("")
        self._lbl_seg_count.setStyleSheet("font-size: 11px; color: #64748B;")
        seg_hdr.addWidget(seg_title)
        seg_hdr.addStretch(1)
        seg_hdr.addWidget(self._lbl_seg_count)
        seg_lay.addLayout(seg_hdr)

        self._seg_bar = SegmentedBarWidget()
        seg_lay.addWidget(self._seg_bar)
        prog_lay.addWidget(self._seg_wrap)

        self._lbl_error = QLabel("")
        self._lbl_error.setWordWrap(True)
        self._lbl_error.setStyleSheet(
            "background-color: #2D0A10; color: #FCA5A5; border: 1px solid #7F1D1D; "
            "border-radius: 7px; padding: 7px 10px; font-size: 11.5px;"
        )
        self._lbl_error.hide()
        prog_lay.addWidget(self._lbl_error)

        root.addWidget(prog_card)

        # ---- 4. Opsi & Baris Tombol Bawah ----
        self._chk_autoclose = QCheckBox("Tutup jendela progres otomatis saat selesai")
        root.addWidget(self._chk_autoclose)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(9)

        if self._on_show_main is not None:
            self._btn_main = QPushButton("Daftar Unduhan")
            self._btn_main.setObjectName("btnGhost")
            self._btn_main.clicked.connect(self._on_show_main)
            btn_row.addWidget(self._btn_main)

        btn_row.addStretch(1)

        self._btn_open_file = QPushButton("Buka Berkas")
        self._btn_open_file.setObjectName("btnSuccess")
        self._btn_open_file.clicked.connect(self._open_file)
        self._btn_open_file.hide()

        self._btn_open_dir = QPushButton("Buka Folder")
        self._btn_open_dir.clicked.connect(self._open_folder)
        self._btn_open_dir.hide()

        self._btn_toggle = QPushButton("Jeda")
        self._btn_toggle.setMinimumWidth(98)
        self._btn_toggle.clicked.connect(self._toggle_pause_resume)

        self._btn_hide = QPushButton("Sembunyikan")
        self._btn_hide.clicked.connect(self.close)

        self._btn_cancel = QPushButton("Batal")
        self._btn_cancel.setObjectName("btnDanger")
        self._btn_cancel.clicked.connect(self._cancel_download)

        btn_row.addWidget(self._btn_open_file)
        btn_row.addWidget(self._btn_open_dir)
        btn_row.addWidget(self._btn_toggle)
        btn_row.addWidget(self._btn_hide)
        btn_row.addWidget(self._btn_cancel)
        root.addLayout(btn_row)

        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._refresh)
        self._timer.start()
        self._refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        enable_dark_titlebar(self)
        QTimer.singleShot(0, lambda: force_foreground_window(self, keep_on_top=False))

    def closeEvent(self, event) -> None:
        self._timer.stop()
        super().closeEvent(event)

    def _toggle_pause_resume(self) -> None:
        st = self._dl.status
        if st in (Status.DOWNLOADING, Status.PROBING, Status.QUEUED):
            self._on_pause(self._dl.id)
        elif st in (Status.PAUSED, Status.ERROR, Status.CANCELED):
            self._on_resume(self._dl.id)
        self._refresh()

    def _cancel_download(self) -> None:
        if self._dl.status == Status.COMPLETED:
            self.close()
            return
        self._on_cancel(self._dl.id)
        self.close()

    def _open_file(self) -> None:
        if self._dl.dest_path:
            _reveal_path(self, self._dl.dest_path)
            self.close()

    def _open_folder(self) -> None:
        if self._dl.dest_path:
            _reveal_path(self, self._dl.dest_path.parent)

    def _refresh(self) -> None:
        dl = self._dl
        p = dl.progress()
        pct = dl.percent()

        fname = dl.filename
        cat = categorize(fname)
        self._badge.setPixmap(file_badge_pixmap(fname, cat, 48))
        _elide_middle(self._lbl_file, fname, 350)

        pill_txt, bg, fg, border = _STATUS_PILL.get(
            dl.status, (dl.status.value, "#1E293B", "#E2E8F0", "#334155")
        )
        self._status_pill.setText(pill_txt)
        self._status_pill.setStyleSheet(_pill_style(bg, fg, border))

        if dl.status == Status.ERROR and dl.error:
            self._lbl_error.setText(f"Detail gagal: {dl.error}")
            self._lbl_error.show()
        else:
            self._lbl_error.hide()

        # Kartu 1: Kecepatan + update sparkline
        if dl.status == Status.DOWNLOADING:
            self._speed_graph.push_speed(p.speed)
            if self._speed_graph.peak_bps > 0:
                self._lbl_peak.setText(
                    f"Puncak: {human_speed(self._speed_graph.peak_bps)}"
                )
            self._val_speed.setText(human_speed(p.speed))
            self._sub_speed.setText(
                f"{p.connections} koneksi paralel aktif"
                if p.connections
                else "Menerima aliran data"
            )
        elif dl.status == Status.COMPLETED:
            self._val_speed.setText("Selesai")
            self._sub_speed.setText("100% terverifikasi")
        else:
            self._val_speed.setText("—")
            self._sub_speed.setText(
                "Menunggu koneksi" if dl.status == Status.PROBING else "Tidak aktif"
            )

        # Kartu 2: Terunduh / Total
        self._val_size.setText(human_bytes(p.downloaded))
        self._sub_size.setText(
            f"dari {human_bytes(p.total)}" if p.total else "Ukuran dinamis"
        )

        # Kartu 3: Estimasi Sisa & Resume
        if dl.status == Status.DOWNLOADING and p.eta:
            self._val_eta.setText(human_duration(p.eta))
        elif dl.status == Status.COMPLETED:
            self._val_eta.setText("0d")
        else:
            self._val_eta.setText("—")
        self._sub_eta.setText(
            "Resume: Multi-Koneksi" if dl.resumable else "Resume: Standar"
        )

        # Progress bar
        if pct is None:
            self._bar.setRange(0, 0)
            self._lbl_pct.setText(human_bytes(p.downloaded))
            self.setWindowTitle(f"{fname} — PDM")
        else:
            self._bar.setRange(0, 1000)
            self._bar.setValue(int(pct * 10))
            self._lbl_pct.setText(f"{pct:.1f}%")
            self.setWindowTitle(f"{pct:.1f}% — {fname} (PDM)")

        segs = dl.segments_snapshot()
        if segs and p.total:
            self._seg_wrap.show()
            active_segs = sum(1 for s in segs if s.active and not s.done)
            self._lbl_seg_count.setText(
                f"{active_segs} aktif · {len(segs)} total segmen"
            )
            self._seg_bar.set_data(segs, p.total)
        else:
            self._seg_wrap.hide()

        # Tombol aksi dinamis
        if dl.status in (Status.DOWNLOADING, Status.PROBING, Status.QUEUED):
            self._btn_toggle.setText("Jeda")
            self._btn_toggle.setObjectName("")
            self._btn_toggle.style().unpolish(self._btn_toggle)
            self._btn_toggle.style().polish(self._btn_toggle)
            self._btn_toggle.show()
        elif dl.status in (Status.PAUSED, Status.ERROR):
            self._btn_toggle.setText("Lanjut")
            self._btn_toggle.setObjectName("btnPrimary")
            self._btn_toggle.style().unpolish(self._btn_toggle)
            self._btn_toggle.style().polish(self._btn_toggle)
            self._btn_toggle.show()
        elif dl.status == Status.CANCELED:
            self._btn_toggle.hide()
        elif dl.status == Status.COMPLETED:
            self._timer.stop()
            if self._chk_autoclose.isChecked():
                self.close()
                return
            self.setWindowTitle(f"Selesai — {fname} (PDM)")
            self._btn_toggle.hide()
            self._btn_cancel.hide()
            self._btn_hide.setText("Tutup")
            self._btn_open_file.show()
            self._btn_open_dir.show()
            if not self._announced_done:
                self._announced_done = True
                force_foreground_window(self, keep_on_top=False)
