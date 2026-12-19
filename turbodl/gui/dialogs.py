"""Dialog tambah-URL dan pengaturan."""

from __future__ import annotations

import os
import subprocess
import sys
import threading

from PySide6.QtCore import QObject, QTime, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTimeEdit,
    QVBoxLayout,
)

from pathlib import Path

from ..core.media import (
    PlaylistEntry,
    PlaylistInfo,
    default_media_options,
    has_ffmpeg,
    looks_like_media,
    probe_playlist,
)
from ..core.utils import (
    compute_file_hashes,
    expand_batch_url,
    human_bytes,
    human_duration,
    parse_size,
)
from ..integrations import (
    context_menu_status,
    ensure_installed_extension_dir,
    extension_dir,
    install_context_menu,
    install_native_host,
    install_shortcuts,
    is_autostart_enabled,
    native_host_status,
    set_autostart,
    shortcuts_status,
    uninstall_context_menu,
    uninstall_native_host,
    uninstall_shortcuts,
)
from .settings import Settings
from .theme import enable_dark_titlebar


def _format_speed_limit(bps: int) -> str:
    if bps <= 0:
        return "0"
    if bps % (1024 * 1024) == 0:
        return f"{bps // (1024 * 1024)}MB"
    if bps % 1024 == 0:
        return f"{bps // 1024}k"
    return str(bps)


class AddUrlDialog(QDialog):
    """Minta satu atau beberapa URL sekaligus, plus nama/folder/opsi media."""

    def __init__(
        self,
        parent=None,
        clipboard_text: str = "",
        *,
        initial_urls: list[str] | None = None,
        filename: str = "",
        referer: str = "",
        default_dest_dir: str = "",
        force_media: bool = False,
        audio_only: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Tambah Unduhan")
        self.setMinimumWidth(540)
        self._default_dest = default_dest_dir.strip()

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.urls = QPlainTextEdit()
        self.urls.setPlaceholderText(
            "Tempel satu URL per baris, atau pola batch mis. https://contoh.com/part[01-10].rar"
        )
        self.urls.setMinimumHeight(100)
        if initial_urls:
            seed = "\n".join(u.strip() for u in initial_urls if u.strip())
            self.urls.setPlainText(seed)
        else:
            guess = clipboard_text.strip()
            if guess.lower().startswith(("http://", "https://")):
                self.urls.setPlainText(guess)
        form.addRow("URL:", self.urls)

        self.filename_edit = QLineEdit(filename)
        self.filename_edit.setPlaceholderText("opsional (otomatis dari server bila dikosongkan)")
        form.addRow("Nama berkas:", self.filename_edit)

        self.dest_edit = QLineEdit(self._default_dest)
        self.dest_edit.setPlaceholderText("folder tujuan default")
        dest_btn = QPushButton("Pilih...")
        dest_btn.clicked.connect(self._pick_dest)
        dest_row = QHBoxLayout()
        dest_row.addWidget(self.dest_edit)
        dest_row.addWidget(dest_btn)
        form.addRow("Simpan ke:", dest_row)

        self.referer = QLineEdit(referer)
        self.referer.setPlaceholderText("opsional, mis. halaman asal unduhan")
        form.addRow("Referer:", self.referer)

        current_text = self.urls.toPlainText().strip()
        auto_media = any(
            looks_like_media(ln.strip())
            for ln in current_text.splitlines()
            if ln.strip()
        )
        self.media = QCheckBox("Gunakan yt-dlp untuk video/stream")
        self.media.setToolTip(
            "Aktif otomatis untuk YouTube, Vimeo, TikTok, HLS/DASH, dan situs video lain."
        )
        self.media.setChecked(bool(force_media or audio_only or auto_media))
        form.addRow("", self.media)

        audio_label = (
            "Audio saja (konversi otomatis ke .mp3)"
            if has_ffmpeg()
            else "Audio saja (.m4a/.webm — pasang ffmpeg di PATH untuk .mp3)"
        )
        self.audio_only = QCheckBox(audio_label)
        self.audio_only.setChecked(bool(audio_only))
        self.audio_only.setEnabled(self.media.isChecked())
        self.media.toggled.connect(self.audio_only.setEnabled)
        form.addRow("", self.audio_only)

        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setText("Tambah Unduhan")
            ok_btn.setObjectName("btnPrimary")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        enable_dark_titlebar(self)

    def _pick_dest(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, "Pilih folder simpan", self.dest_edit.text() or self._default_dest
        )
        if chosen:
            self.dest_edit.setText(chosen)

    def result_urls(self) -> list[str]:
        lines = [ln.strip() for ln in self.urls.toPlainText().splitlines()]
        expanded: list[str] = []
        seen: set[str] = set()
        for ln in lines:
            if not ln or not ln.lower().startswith(("http://", "https://")):
                continue
            for item in expand_batch_url(ln):
                if item not in seen:
                    seen.add(item)
                    expanded.append(item)
        return expanded

    def result_filename(self) -> str:
        return self.filename_edit.text().strip()

    def result_custom_dest_dir(self) -> Path | None:
        """Kembalikan folder khusus hanya bila pengguna mengubah folder default."""
        chosen = self.dest_edit.text().strip()
        if not chosen:
            return None
        if self._default_dest and Path(chosen) == Path(self._default_dest):
            return None
        return Path(chosen)

    def result_referer(self) -> str:
        return self.referer.text().strip()

    def use_media(self) -> bool:
        return self.media.isChecked()

    def audio_only_selected(self) -> bool:
        return self.media.isChecked() and self.audio_only.isChecked()


class SettingsDialog(QDialog):
    """Ubah folder tujuan, jumlah koneksi, batas laju, dll."""

    def __init__(self, settings: Settings, parent=None) -> None:
        super().__init__(parent)
        self._settings = settings
        self.setWindowTitle("Pengaturan")
        self.setMinimumWidth(480)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.dest = QLineEdit(settings.dest_dir)
        browse = QPushButton("Pilih...")
        browse.clicked.connect(self._pick_dir)
        row = QHBoxLayout()
        row.addWidget(self.dest)
        row.addWidget(browse)
        form.addRow("Folder tujuan:", row)

        self.concurrent = QSpinBox()
        self.concurrent.setRange(1, 20)
        self.concurrent.setValue(settings.max_concurrent)
        form.addRow("Unduhan serentak:", self.concurrent)

        self.conns = QSpinBox()
        self.conns.setRange(1, 32)
        self.conns.setValue(settings.connections_per_download)
        form.addRow("Koneksi per unduhan:", self.conns)

        self.limit = QComboBox()
        self.limit.setEditable(True)
        self.limit.addItems(["0", "500k", "1MB", "2MB", "5MB", "10MB"])
        self.limit.setCurrentText(_format_speed_limit(settings.max_speed_bps))
        form.addRow("Batas kecepatan (0=bebas):", self.limit)

        self.category = QCheckBox("Pisahkan berkas ke folder kategori")
        self.category.setChecked(settings.organize_by_category)
        form.addRow("", self.category)

        self.confirm_ext = QCheckBox(
            "Tampilkan popup Informasi Unduhan di tengah layar saat menangkap link (ala IDM)"
        )
        self.confirm_ext.setChecked(settings.show_download_info_popup)
        form.addRow("", self.confirm_ext)

        self.progress_popup_chk = QCheckBox(
            "Tampilkan jendela Progres Unduhan mengambang (dengan pita koneksi)"
        )
        self.progress_popup_chk.setChecked(settings.show_progress_popup)
        form.addRow("", self.progress_popup_chk)

        self.clipboard_chk = QCheckBox(
            "Pantau clipboard otomatis saat menyalin link berkas (.zip, .rar, .exe, .mp4, dll.)"
        )
        self.clipboard_chk.setChecked(settings.monitor_clipboard)
        form.addRow("", self.clipboard_chk)

        self.tray_chk = QCheckBox(
            "Sembunyikan ke System Tray saat tombol tutup [X] diklik (tetap jalan di latar)"
        )
        self.tray_chk.setChecked(settings.minimize_to_tray)
        form.addRow("", self.tray_chk)

        self.notify_chk = QCheckBox(
            "Tampilkan notifikasi Windows saat unduhan selesai"
        )
        self.notify_chk.setChecked(settings.notify_on_complete)
        form.addRow("", self.notify_chk)

        self.autostart_chk = QCheckBox(
            "Jalankan PDM otomatis di System Tray saat Windows menyala"
        )
        self.autostart_chk.setChecked(
            is_autostart_enabled() or settings.start_with_windows
        )
        form.addRow("", self.autostart_chk)

        self.verify = QCheckBox("Verifikasi sertifikat TLS")
        self.verify.setChecked(settings.verify_tls)
        form.addRow("", self.verify)

        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        save_btn = buttons.button(QDialogButtonBox.StandardButton.Save)
        if save_btn is not None:
            save_btn.setText("Simpan")
            save_btn.setObjectName("btnPrimary")
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        enable_dark_titlebar(self)

    def _pick_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, "Pilih folder tujuan", self.dest.text()
        )
        if chosen:
            self.dest.setText(chosen)

    def _parse_limit(self) -> int:
        text = self.limit.currentText().strip()
        if text in ("", "0"):
            return 0
        try:
            return parse_size(text)
        except ValueError:
            return 0

    def _on_accept(self) -> None:
        self._settings.dest_dir = self.dest.text().strip() or self._settings.dest_dir
        self._settings.max_concurrent = self.concurrent.value()
        self._settings.connections_per_download = self.conns.value()
        self._settings.max_speed_bps = self._parse_limit()
        self._settings.organize_by_category = self.category.isChecked()
        self._settings.show_download_info_popup = self.confirm_ext.isChecked()
        self._settings.confirm_external_downloads = self.confirm_ext.isChecked()
        self._settings.show_progress_popup = self.progress_popup_chk.isChecked()
        self._settings.monitor_clipboard = self.clipboard_chk.isChecked()
        self._settings.minimize_to_tray = self.tray_chk.isChecked()
        self._settings.notify_on_complete = self.notify_chk.isChecked()
        self._settings.start_with_windows = self.autostart_chk.isChecked()
        self._settings.verify_tls = self.verify.isChecked()
        if sys.platform.startswith("win"):
            try:
                set_autostart(self._settings.start_with_windows)
            except Exception:  # noqa: BLE001
                pass
        self.accept()

    def updated_settings(self) -> Settings:
        return self._settings


class IntegrationsDialog(QDialog):
    """Kelola menu klik-kanan Windows dan Native Messaging Host browser."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Integrasi Browser & Windows")
        self.setMinimumWidth(540)

        layout = QVBoxLayout(self)

        # ---- Shortcut Desktop & Start Menu Berikon Resmi ----
        sc_group = QGroupBox("Shortcut Aplikasi Resmi (Desktop & Start Menu — Berikon PDM)")
        sc_layout = QVBoxLayout(sc_group)
        sc_desc = QLabel(
            "Membuat ikon peluncur resmi 'Palevi Download Manager' di Desktop dan Start Menu "
            "Windows (membuka langsung tanpa jendela terminal hitam)."
        )
        sc_desc.setWordWrap(True)
        sc_layout.addWidget(sc_desc)

        self._sc_status = QLabel("")
        sc_layout.addWidget(self._sc_status)

        sc_btns = QHBoxLayout()
        btn_sc_install = QPushButton("Buat Shortcut Desktop & Start Menu")
        btn_sc_install.setObjectName("btnPrimary")
        btn_sc_install.clicked.connect(self._install_sc)
        btn_sc_remove = QPushButton("Hapus Shortcut")
        btn_sc_remove.clicked.connect(self._uninstall_sc)
        sc_btns.addWidget(btn_sc_install)
        sc_btns.addWidget(btn_sc_remove)
        sc_layout.addLayout(sc_btns)
        layout.addWidget(sc_group)

        # ---- Menu Klik-Kanan Windows ----
        ctx_group = QGroupBox("Menu Klik-Kanan Windows (HKCU — tanpa Admin)")
        ctx_layout = QVBoxLayout(ctx_group)
        ctx_desc = QLabel(
            "Menambahkan menu klik-kanan di Explorer/Desktop (Unduh URL dari Clipboard) "
            "serta pada berkas .url dan .txt."
        )
        ctx_desc.setWordWrap(True)
        ctx_layout.addWidget(ctx_desc)

        self._ctx_status = QLabel("")
        ctx_layout.addWidget(self._ctx_status)

        ctx_btns = QHBoxLayout()
        self._btn_ctx_install = QPushButton("Pasang Menu Klik-Kanan")
        self._btn_ctx_install.clicked.connect(self._install_ctx)
        self._btn_ctx_remove = QPushButton("Hapus Menu Klik-Kanan")
        self._btn_ctx_remove.clicked.connect(self._uninstall_ctx)
        ctx_btns.addWidget(self._btn_ctx_install)
        ctx_btns.addWidget(self._btn_ctx_remove)
        ctx_layout.addLayout(ctx_btns)
        layout.addWidget(ctx_group)

        # ---- Ekstensi Browser & Native Messaging ----
        br_group = QGroupBox("Integrasi Browser Otomatis (Chrome / Edge / Brave / Firefox)")
        br_layout = QVBoxLayout(br_group)
        br_desc = QLabel(
            "Native Host otomatis didaftarkan oleh PDM (tanpa salin ID manual).\n"
            "1. Klik 'Buka Folder Ekstensi' (otomatis disimpan di drive sistem C:), "
            "lalu muat (Load unpacked) di chrome://extensions atau edge://extensions.\n"
            "2. Klik ikon Puzzle (🧩) -> Pin (📌) agar ikon PDM selalu tampil di toolbar.\n"
            "3. Jika muncul peringatan 'Disable developer mode extensions' saat restart, "
            "klik Batal / X (jangan klik Disable)."
        )
        br_desc.setWordWrap(True)
        br_layout.addWidget(br_desc)

        self._ext_id = QLineEdit()
        self._ext_id.setPlaceholderText("Opsional: ID ekstensi tambahan (kosongkan untuk deteksi otomatis)")
        br_layout.addWidget(self._ext_id)

        self._nh_status = QLabel("")
        self._nh_status.setWordWrap(True)
        br_layout.addWidget(self._nh_status)

        br_btns = QHBoxLayout()
        btn_open_ext = QPushButton("Buka Folder Ekstensi")
        btn_open_ext.clicked.connect(self._open_extension_dir)
        btn_nh_install = QPushButton("Pasang Native Host")
        btn_nh_install.clicked.connect(self._install_nh)
        btn_nh_remove = QPushButton("Hapus Native Host")
        btn_nh_remove.clicked.connect(self._uninstall_nh)
        br_btns.addWidget(btn_open_ext)
        br_btns.addWidget(btn_nh_install)
        br_btns.addWidget(btn_nh_remove)
        br_layout.addLayout(br_btns)
        layout.addWidget(br_group)

        close_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_box.rejected.connect(self.reject)
        layout.addWidget(close_box)

        self._refresh_status()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        enable_dark_titlebar(self)

    def _refresh_status(self) -> None:
        sc = shortcuts_status()
        parts: list[str] = []
        if sc.get("desktop"):
            parts.append("Desktop")
        if sc.get("start_menu"):
            parts.append("Start Menu")
        if parts:
            self._sc_status.setText(f"Status: Terpasang ({' & '.join(parts)})")
        else:
            self._sc_status.setText("Status: Belum dibuat")

        ctx = context_menu_status()
        if ctx.get("installed"):
            self._ctx_status.setText("Status: Terpasang")
        elif ctx.get("partial"):
            self._ctx_status.setText("Status: Terpasang sebagian")
        else:
            self._ctx_status.setText("Status: Belum terpasang")

        nh = native_host_status()
        if nh.get("installed"):
            browsers = ", ".join(nh.get("browsers", []))
            self._nh_status.setText(f"Status: Aktif & Terpasang ({browsers})")
        else:
            self._nh_status.setText("Status: Belum terpasang (klik 'Pasang Native Host')")

    def _install_ctx(self) -> None:
        try:
            install_context_menu()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "PDM", f"Gagal memasang menu: {exc}")
            return
        self._refresh_status()
        QMessageBox.information(self, "PDM", "Menu klik-kanan Windows berhasil dipasang.")

    def _uninstall_ctx(self) -> None:
        try:
            uninstall_context_menu()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "PDM", f"Gagal menghapus menu: {exc}")
            return
        self._refresh_status()
        QMessageBox.information(self, "PDM", "Menu klik-kanan Windows dihapus.")

    def _open_extension_dir(self) -> None:
        try:
            path = ensure_installed_extension_dir()
        except OSError:
            path = extension_dir()
        try:
            if sys.platform.startswith("win"):
                os.startfile(str(path))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.run(["open", str(path)], check=False)
            else:
                subprocess.run(["xdg-open", str(path)], check=False)
        except OSError as exc:
            QMessageBox.warning(self, "PDM", f"Tidak bisa membuka folder: {exc}")

    def _install_nh(self) -> None:
        raw_id = self._ext_id.text().strip() or None
        try:
            res = install_native_host(raw_id)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "PDM", f"Gagal memasang Native Host: {exc}")
            return
        self._refresh_status()
        browsers = ", ".join(res["browsers"])
        QMessageBox.information(
            self,
            "PDM",
            f"Native Messaging Host terpasang untuk: {browsers}.",
        )

    def _uninstall_nh(self) -> None:
        try:
            uninstall_native_host()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "PDM", f"Gagal menghapus Native Host: {exc}")
            return
        self._refresh_status()
        QMessageBox.information(self, "PDM", "Native Messaging Host dihapus.")

    def _install_sc(self) -> None:
        try:
            created = install_shortcuts()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "PDM", f"Gagal membuat shortcut: {exc}")
            return
        self._refresh_status()
        QMessageBox.information(
            self,
            "PDM",
            f"Shortcut resmi PDM berhasil dibuat ({len(created)} lokasi).",
        )

    def _uninstall_sc(self) -> None:
        try:
            uninstall_shortcuts()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "PDM", f"Gagal menghapus shortcut: {exc}")
            return
        self._refresh_status()
        QMessageBox.information(self, "PDM", "Shortcut Desktop & Start Menu dihapus.")


class RefreshUrlDialog(QDialog):
    """Dialog untuk memperbarui link unduhan yang kadaluarsa tanpa menghapus progres .part."""

    def __init__(
        self,
        *,
        filename: str,
        old_url: str,
        downloaded: int,
        total: int | None,
        referer: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Perbarui Alamat URL — PDM")
        self.setMinimumWidth(540)

        layout = QVBoxLayout(self)

        pct_txt = f" ({downloaded * 100.0 / total:.1f}%)" if total else ""
        info = QLabel(
            f"<b>{filename}</b><br>"
            f"Progres tersimpan: <b>{human_bytes(downloaded)}</b>"
            + (f" dari {human_bytes(total)}{pct_txt}" if total else "")
            + "<br><span style='color:#94A3B8;'>Tempelkan link unduhan baru untuk berkas yang sama "
            "agar PDM melanjutkan dari posisi terakhir.</span>"
        )
        info.setWordWrap(True)
        layout.addWidget(info)

        form = QFormLayout()
        self.old_edit = QLineEdit(old_url)
        self.old_edit.setReadOnly(True)
        self.old_edit.setCursorPosition(0)
        form.addRow("URL lama:", self.old_edit)

        self.new_edit = QLineEdit()
        self.new_edit.setPlaceholderText("Tempel URL unduhan baru (https://...)")
        clip = QGuiApplication.clipboard().text().strip() if QGuiApplication.clipboard() else ""
        if clip.lower().startswith(("http://", "https://")) and clip != old_url:
            self.new_edit.setText(clip)
        form.addRow("URL baru:", self.new_edit)

        self.referer_edit = QLineEdit(referer)
        self.referer_edit.setPlaceholderText("opsional (halaman asal)")
        form.addRow("Referer:", self.referer_edit)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        ok_btn = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setText("Simpan & Lanjutkan")
            ok_btn.setObjectName("btnPrimary")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        enable_dark_titlebar(self)
        self.new_edit.setFocus()

    def result_url(self) -> str:
        return self.new_edit.text().strip()

    def result_referer(self) -> str:
        return self.referer_edit.text().strip()


class PowerCountdownDialog(QDialog):
    """Hitung mundur 60 detik sebelum Sleep / Shutdown / Keluar otomatis."""

    def __init__(self, action_label: str, seconds: int = 60, parent=None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Window
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setWindowTitle("Aksi Otomatis Setelah Selesai — PDM")
        self.setMinimumWidth(460)
        self._action_label = action_label
        self._remaining = max(5, int(seconds))

        layout = QVBoxLayout(self)
        self._label = QLabel("")
        self._label.setWordWrap(True)
        self._label.setStyleSheet("font-size: 13.5px; padding: 6px 2px;")
        layout.addWidget(self._label)

        row = QHBoxLayout()
        row.addStretch(1)
        btn_cancel = QPushButton("Batalkan")
        btn_cancel.clicked.connect(self.reject)
        btn_now = QPushButton(f"{action_label} Sekarang")
        btn_now.setObjectName("btnPrimary")
        btn_now.clicked.connect(self.accept)
        row.addWidget(btn_cancel)
        row.addWidget(btn_now)
        layout.addLayout(row)

        self._update_text()
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        enable_dark_titlebar(self)

    def closeEvent(self, event) -> None:
        self._timer.stop()
        super().closeEvent(event)

    def _update_text(self) -> None:
        self._label.setText(
            f"<b>Semua unduhan aktif telah selesai!</b><br><br>"
            f"PDM akan menjalankan <b>{self._action_label}</b> secara otomatis "
            f"dalam <b>{self._remaining} detik</b>."
        )

    def _tick(self) -> None:
        self._remaining -= 1
        if self._remaining <= 0:
            self._timer.stop()
            self.accept()
            return
        self._update_text()


# ---- 1. Dialog Pemilih Playlist YouTube / Media ---------------------------


class _PlaylistBridge(QObject):
    finished = Signal(object, str)  # (PlaylistInfo | None, error)


class PlaylistDialog(QDialog):
    """Tampilkan seluruh isi playlist video/musik agar bisa dipilih sekaligus."""

    def __init__(
        self,
        *,
        url: str,
        default_base_dir: str,
        organize_by_category: bool = True,
        referer: str = "",
        headers: dict[str, str] | None = None,
        audio_only: bool = False,
        verify_tls: bool = True,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Unduh Playlist — PDM")
        self.setMinimumSize(650, 520)

        self._url = url.strip()
        self._base_dir = Path(default_base_dir)
        self._organize = organize_by_category
        self._referer = referer
        self._headers = dict(headers or {})
        self._verify_tls = verify_tls
        self._user_edited_dir = False
        self._entries: list[PlaylistEntry] = []
        self._options = default_media_options(audio_only=audio_only)

        layout = QVBoxLayout(self)

        self._lbl_header = QLabel("Memuat daftar video/lagu dari playlist...")
        self._lbl_header.setWordWrap(True)
        self._lbl_header.setStyleSheet("font-size: 14px; font-weight: 700; color: #F8FAFC;")
        layout.addWidget(self._lbl_header)

        # Baris kontrol cari & pilih cepat
        top_row = QHBoxLayout()
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter judul di playlist ini...")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._apply_filter)
        btn_all = QPushButton("Pilih Semua")
        btn_all.clicked.connect(lambda: self._set_all_checked(True))
        btn_none = QPushButton("Kosongkan")
        btn_none.clicked.connect(lambda: self._set_all_checked(False))
        top_row.addWidget(self.filter_edit, 1)
        top_row.addWidget(btn_all)
        top_row.addWidget(btn_none)
        layout.addLayout(top_row)

        self.list_widget = QListWidget()
        self.list_widget.itemChanged.connect(lambda *_: self._update_count_button())
        layout.addWidget(self.list_widget, 1)

        # Opsi format & folder tujuan
        form = QFormLayout()
        mode_row = QHBoxLayout()
        self.audio_chk = QCheckBox(
            "Unduh semua sebagai Audio (.mp3 otomatis)"
            if has_ffmpeg()
            else "Unduh semua sebagai Audio (.m4a/.webm)"
        )
        self.audio_chk.setChecked(bool(audio_only))
        self.audio_chk.toggled.connect(self._on_mode_toggled)
        self.format_combo = QComboBox()
        mode_row.addWidget(self.audio_chk)
        mode_row.addWidget(self.format_combo, 1)
        form.addRow("Format:", mode_row)

        self.dir_edit = QLineEdit(str(self._auto_dir()))
        self.dir_edit.textEdited.connect(self._mark_dir_edited)
        btn_dir = QPushButton("Pilih...")
        btn_dir.clicked.connect(self._pick_dir)
        dir_row = QHBoxLayout()
        dir_row.addWidget(self.dir_edit, 1)
        dir_row.addWidget(btn_dir)
        form.addRow("Simpan ke:", dir_row)
        layout.addLayout(form)

        # Tombol aksi bawah
        btn_row = QHBoxLayout()
        btn_cancel = QPushButton("Batal")
        btn_cancel.clicked.connect(self.reject)
        self.btn_download = QPushButton("⬇  Unduh Terpilih (0)")
        self.btn_download.setObjectName("btnPrimary")
        self.btn_download.setEnabled(False)
        self.btn_download.clicked.connect(self.accept)
        btn_row.addStretch(1)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(self.btn_download)
        layout.addLayout(btn_row)

        self._populate_formats()
        self._bridge = _PlaylistBridge(self)
        self._bridge.finished.connect(self._on_loaded)
        self._start_probe()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        enable_dark_titlebar(self)

    def _auto_dir(self) -> Path:
        if not self._organize:
            return self._base_dir
        return self._base_dir / ("Musik" if self.audio_chk.isChecked() else "Video")

    def _mark_dir_edited(self, _txt: str) -> None:
        self._user_edited_dir = True

    def _pick_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, "Pilih folder simpan playlist", self.dir_edit.text()
        )
        if chosen:
            self._user_edited_dir = True
            self.dir_edit.setText(chosen)

    def _populate_formats(self) -> None:
        self._options = default_media_options(audio_only=self.audio_chk.isChecked())
        self.format_combo.clear()
        for opt in self._options:
            self.format_combo.addItem(opt.label)

    def _on_mode_toggled(self) -> None:
        self._populate_formats()
        if not self._user_edited_dir:
            self.dir_edit.setText(str(self._auto_dir()))

    def _start_probe(self) -> None:
        url = self._url
        hdrs = dict(self._headers)
        ref = self._referer
        verify = self._verify_tls

        def _worker() -> None:
            try:
                info = probe_playlist(
                    url, headers=hdrs, referer=ref, verify_tls=verify
                )
                self._bridge.finished.emit(info, "")
            except Exception as exc:  # noqa: BLE001
                msg = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
                self._bridge.finished.emit(None, msg)

        threading.Thread(target=_worker, name="tdl-playlist-probe", daemon=True).start()

    def _on_loaded(self, info: object, error: str) -> None:
        if error or not isinstance(info, PlaylistInfo):
            self._lbl_header.setStyleSheet("color: #FCA5A5; font-weight: 700;")
            self._lbl_header.setText(f"Gagal memuat playlist: {error or 'Tidak ditemukan'}")
            return

        self._entries = info.entries
        self._lbl_header.setText(
            f"{info.title}  ·  {len(self._entries)} item ditemukan"
        )
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        for entry in self._entries:
            dur_txt = f"  [{human_duration(entry.duration)}]" if entry.duration else ""
            item = QListWidgetItem(f"{entry.index:02d}.  {entry.title}{dur_txt}")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            item.setData(Qt.ItemDataRole.UserRole, entry.url)
            self.list_widget.addItem(item)
        self.list_widget.blockSignals(False)
        self._update_count_button()

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.list_widget.blockSignals(True)
        for i in range(self.list_widget.count()):
            it = self.list_widget.item(i)
            if not it.isHidden():
                it.setCheckState(state)
        self.list_widget.blockSignals(False)
        self._update_count_button()

    def _apply_filter(self, query: str) -> None:
        q = query.strip().lower()
        for i in range(self.list_widget.count()):
            it = self.list_widget.item(i)
            it.setHidden(bool(q and q not in it.text().lower()))

    def _update_count_button(self) -> None:
        n = len(self.selected_urls())
        self.btn_download.setText(f"⬇  Unduh Terpilih ({n})")
        self.btn_download.setEnabled(n > 0)

    def selected_urls(self) -> list[str]:
        urls: list[str] = []
        for i in range(self.list_widget.count()):
            it = self.list_widget.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                u = str(it.data(Qt.ItemDataRole.UserRole) or "").strip()
                if u:
                    urls.append(u)
        return urls

    def audio_only_selected(self) -> bool:
        return self.audio_chk.isChecked()

    def result_format_spec(self) -> str:
        idx = self.format_combo.currentIndex()
        if 0 <= idx < len(self._options):
            return self._options[idx].format_spec
        return ""

    def result_dest_dir(self) -> Path | None:
        if not self._user_edited_dir:
            return None
        raw = self.dir_edit.text().strip()
        return Path(raw) if raw else None


# ---- 2. Dialog Verifikasi Checksum MD5 / SHA-256 --------------------------


class _HashBridge(QObject):
    progress = Signal(int)         # 0..1000
    finished = Signal(str, str, str)  # (md5, sha256, error)


class ChecksumDialog(QDialog):
    """Hitung & verifikasi keutuhan berkas (MD5 dan SHA-256) di latar belakang."""

    def __init__(self, file_path: Path, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Verifikasi Checksum — {file_path.name}")
        self.setMinimumWidth(560)
        self._path = file_path
        self._stop = threading.Event()
        self._md5 = ""
        self._sha256 = ""

        layout = QVBoxLayout(self)

        try:
            sz = human_bytes(file_path.stat().st_size)
        except OSError:
            sz = "?"
        hdr = QLabel(f"<b>{file_path.name}</b>  <span style='color:#94A3B8;'>({sz})</span>")
        hdr.setWordWrap(True)
        layout.addWidget(hdr)

        self._bar = QProgressBar()
        self._bar.setRange(0, 1000)
        self._bar.setValue(0)
        self._bar.setFormat("Menghitung hash MD5 & SHA-256...")
        layout.addWidget(self._bar)

        form = QFormLayout()

        self.md5_edit = QLineEdit("Menghitung...")
        self.md5_edit.setReadOnly(True)
        btn_cp_md5 = QPushButton("Salin")
        btn_cp_md5.clicked.connect(lambda: self._copy(self._md5))
        r_md5 = QHBoxLayout()
        r_md5.addWidget(self.md5_edit, 1)
        r_md5.addWidget(btn_cp_md5)
        form.addRow("MD5:", r_md5)

        self.sha_edit = QLineEdit("Menghitung...")
        self.sha_edit.setReadOnly(True)
        btn_cp_sha = QPushButton("Salin")
        btn_cp_sha.clicked.connect(lambda: self._copy(self._sha256))
        r_sha = QHBoxLayout()
        r_sha.addWidget(self.sha_edit, 1)
        r_sha.addWidget(btn_cp_sha)
        form.addRow("SHA-256:", r_sha)

        self.expected_edit = QLineEdit()
        self.expected_edit.setPlaceholderText("Tempel hash resmi dari web untuk dibandingkan otomatis...")
        self.expected_edit.textChanged.connect(self._compare)
        form.addRow("Bandingkan:", self.expected_edit)
        layout.addLayout(form)

        self._verdict = QLabel("")
        self._verdict.setWordWrap(True)
        self._verdict.hide()
        layout.addWidget(self._verdict)

        close_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_box.rejected.connect(self.reject)
        layout.addWidget(close_box)

        self._bridge = _HashBridge(self)
        self._bridge.progress.connect(self._on_progress)
        self._bridge.finished.connect(self._on_finished)
        self._start_worker()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        enable_dark_titlebar(self)

    def closeEvent(self, event) -> None:
        self._stop.set()
        super().closeEvent(event)

    def _copy(self, text: str) -> None:
        if text and QGuiApplication.clipboard():
            QGuiApplication.clipboard().setText(text)

    def _start_worker(self) -> None:
        path = self._path
        stop = self._stop

        def _prog(done: int, total: int) -> None:
            pct = int(done * 1000 / total) if total > 0 else 1000
            self._bridge.progress.emit(pct)

        def _run() -> None:
            try:
                res = compute_file_hashes(path, on_progress=_prog, stop_event=stop)
                if res is None:
                    return
                self._bridge.finished.emit(res[0], res[1], "")
            except Exception as exc:  # noqa: BLE001
                self._bridge.finished.emit("", "", str(exc))

        threading.Thread(target=_run, name="tdl-checksum", daemon=True).start()

    def _on_progress(self, val: int) -> None:
        self._bar.setValue(val)
        self._bar.setFormat(f"Memeriksa berkas... {val / 10:.1f}%")

    def _on_finished(self, md5: str, sha256: str, error: str) -> None:
        if error:
            self._bar.setFormat("Gagal membaca berkas")
            self.md5_edit.setText(error)
            self.sha_edit.setText(error)
            return
        self._md5 = md5
        self._sha256 = sha256
        self._bar.setValue(1000)
        self._bar.setFormat("Selesai (100%)")
        self.md5_edit.setText(md5)
        self.sha_edit.setText(sha256)
        self._compare()

    def _compare(self) -> None:
        raw = self.expected_edit.text().strip().lower()
        if not raw or not self._sha256:
            self._verdict.hide()
            return
        self._verdict.show()
        if raw == self._sha256.lower():
            self._verdict.setStyleSheet(
                "background:#064E3B; color:#6EE7B7; border:1px solid #059669; "
                "border-radius:7px; padding:8px 10px; font-weight:700;"
            )
            self._verdict.setText("✓ COCOK 100% — Hash SHA-256 identik (berkas utuh & asli).")
        elif raw == self._md5.lower():
            self._verdict.setStyleSheet(
                "background:#064E3B; color:#6EE7B7; border:1px solid #059669; "
                "border-radius:7px; padding:8px 10px; font-weight:700;"
            )
            self._verdict.setText("✓ COCOK 100% — Hash MD5 identik (berkas utuh & asli).")
        else:
            self._verdict.setStyleSheet(
                "background:#450A0A; color:#FCA5A5; border:1px solid #DC2626; "
                "border-radius:7px; padding:8px 10px; font-weight:700;"
            )
            self._verdict.setText("✕ TIDAK COCOK — Hash berbeda! Berkas kemungkinan rusak atau belum sesuai.")


# ---- 3. Dialog Penjadwal Unduhan Otomatis (Scheduler) ---------------------


def _parse_qtime(hm: str, fallback_h: int = 0) -> QTime:
    parts = (hm or "").split(":")
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        t = QTime(int(parts[0]), int(parts[1]))
        if t.isValid():
            return t
    return QTime(fallback_h, 0)


class SchedulerDialog(QDialog):
    """Atur jam mulai otomatis (resume antrean) dan jam berhenti otomatis (jeda semua)."""

    def __init__(self, settings: Settings, parent=None) -> None:
        super().__init__(parent)
        self._settings = settings
        self.setWindowTitle("Penjadwal Unduhan Otomatis — PDM")
        self.setMinimumWidth(460)

        layout = QVBoxLayout(self)
        desc = QLabel(
            "Jadwalkan kapan PDM harus memulai semua antrean unduhan secara otomatis "
            "(misalnya saat jam internet malam) dan kapan harus menjedanya kembali."
        )
        desc.setWordWrap(True)
        desc.setStyleSheet("color: #94A3B8;")
        layout.addWidget(desc)

        grp = QGroupBox("Pengaturan Waktu Harian")
        form = QFormLayout(grp)

        self.chk_start = QCheckBox("Mulai semua antrean otomatis pada jam:")
        self.chk_start.setChecked(settings.schedule_start_enabled)
        self.time_start = QTimeEdit(_parse_qtime(settings.schedule_start_time, 0))
        self.time_start.setDisplayFormat("HH:mm")
        self.time_start.setEnabled(self.chk_start.isChecked())
        self.chk_start.toggled.connect(self.time_start.setEnabled)
        form.addRow(self.chk_start, self.time_start)

        self.chk_stop = QCheckBox("Jeda semua unduhan otomatis pada jam:")
        self.chk_stop.setChecked(settings.schedule_stop_enabled)
        self.time_stop = QTimeEdit(_parse_qtime(settings.schedule_stop_time, 6))
        self.time_stop.setDisplayFormat("HH:mm")
        self.time_stop.setEnabled(self.chk_stop.isChecked())
        self.chk_stop.toggled.connect(self.time_stop.setEnabled)
        form.addRow(self.chk_stop, self.time_stop)

        layout.addWidget(grp)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        save_btn = buttons.button(QDialogButtonBox.StandardButton.Save)
        if save_btn is not None:
            save_btn.setText("Simpan Jadwal")
            save_btn.setObjectName("btnPrimary")
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        enable_dark_titlebar(self)

    def _on_save(self) -> None:
        self._settings.schedule_start_enabled = self.chk_start.isChecked()
        self._settings.schedule_start_time = self.time_start.time().toString("HH:mm")
        self._settings.schedule_stop_enabled = self.chk_stop.isChecked()
        self._settings.schedule_stop_time = self.time_stop.time().toString("HH:mm")
        self.accept()

    def updated_settings(self) -> Settings:
        return self._settings
