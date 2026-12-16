"""Tes otomatis untuk 5 fitur paket lengkap PDM Pro:
1. System Tray / Close-to-Tray & --tray CLI
2. Perbarui Alamat URL (Refresh Expired Link lintas mirror CDN tanpa kehilangan .part)
3. Sidebar Filter Kategori & Pencarian Cepat
4. Aksi Otomatis Setelah Selesai (pending_count & PowerCountdownDialog)
5. Generator ikon resmi multi-ukuran (.ico) & utilitas shortcut Windows
"""

from __future__ import annotations

import hashlib
import http.server
import os
import re
import socketserver
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from turbodl.core import ipc, store
from turbodl.core.downloader import Status
from turbodl.core.manager import DownloadManager, ManagerConfig
from turbodl.gui.app import _parse_args
from turbodl.integrations.windows import build_ico_bytes, ensure_app_ico


class _MirrorRangeServer:
    """Server Range tiruan (bisa disetel menolak 403 seolah link kadaluarsa)."""

    def __init__(self, payload: bytes, *, expired: bool = False) -> None:
        self.expired = expired
        self.range_requests: list[tuple[int, int]] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def do_GET(self) -> None:
                if outer.expired:
                    self.send_response(403)
                    self.end_headers()
                    return
                rng = self.headers.get("Range", "")
                m = re.match(r"bytes=(\d+)-(\d+)", rng)
                if not m:
                    self.send_response(200)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                start = int(m.group(1))
                end = min(int(m.group(2)), len(payload) - 1)
                if not (start == 0 and end == 0):
                    outer.range_requests.append((start, end))
                body = payload[start : end + 1]
                self.send_response(206)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> "_MirrorRangeServer":
        self._old_no_proxy = os.environ.get("NO_PROXY")
        os.environ["NO_PROXY"] = "127.0.0.1,localhost"
        self._thread.start()
        return self

    def __exit__(self, *_) -> None:
        if self._old_no_proxy is None:
            os.environ.pop("NO_PROXY", None)
        else:
            os.environ["NO_PROXY"] = self._old_no_proxy
        self._httpd.shutdown()
        self._httpd.server_close()


class ProSuiteTests(unittest.TestCase):
    def test_1_refresh_expired_url_preserves_partial_bytes_across_mirrors(self) -> None:
        payload = os.urandom(512 * 1024)  # 512 KB
        half = len(payload) // 2

        with (
            _MirrorRangeServer(payload, expired=True) as old_mirror,
            _MirrorRangeServer(payload, expired=False) as new_mirror,
            tempfile.TemporaryDirectory() as tmp,
        ):
            dest_dir = Path(tmp) / "Arsip"
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest_path = dest_dir / "paket_besar.rar"
            part_path = dest_dir / "paket_besar.rar.part"

            # Simulasikan 50% pertama sudah terunduh sebelum token link lama kadaluarsa
            buf = bytearray(len(payload))
            buf[:half] = payload[:half]
            part_path.write_bytes(bytes(buf))
            old_url = f"http://127.0.0.1:{old_mirror.port}/expired_token/paket_besar.rar"
            store.save(
                part_path,
                store.ResumeData(
                    url=old_url,
                    size=len(payload),
                    validator="",
                    segments=[
                        {"index": 0, "start": 0, "end": len(payload) - 1, "pos": half}
                    ],
                ),
            )

            mgr = DownloadManager(
                ManagerConfig(
                    dest_dir=Path(tmp),
                    connections_per_download=1,
                    organize_by_category=True,
                )
            )
            try:
                dl = mgr.restore_http(
                    url=old_url,
                    status=Status.PAUSED,
                    filename="paket_besar.rar",
                    dest_dir=dest_dir,
                    dest_path=dest_path,
                    size=len(payload),
                    downloaded=half,
                )
                # Ganti ke URL baru di mirror/port berbeda dan lanjutkan
                fresh_url = f"http://127.0.0.1:{new_mirror.port}/new_token_999/paket_besar.rar"
                mgr.update_url(dl.id, fresh_url, auto_resume=True)

                for _ in range(80):
                    if dl.status in (Status.COMPLETED, Status.ERROR):
                        break
                    threading.Event().wait(0.05)

                self.assertEqual(dl.status, Status.COMPLETED, dl.error)
                self.assertEqual(
                    hashlib.sha256(dest_path.read_bytes()).hexdigest(),
                    hashlib.sha256(payload).hexdigest(),
                )
                # Pastikan server mirror baru HANYA dimintai paruh kedua (mulai dari `half`)!
                self.assertTrue(new_mirror.range_requests)
                self.assertEqual(new_mirror.range_requests[0][0], half)
            finally:
                mgr.shutdown(wait=False)

    def test_2_ico_builder_produces_valid_multiresolution_ico(self) -> None:
        ico_data = build_ico_bytes((16, 32, 48, 256))
        reserved, ico_type, count = struct.unpack("<HHH", ico_data[:6])
        self.assertEqual((reserved, ico_type, count), (0, 1, 4))
        # Pastikan setiap entri menunjuk ke frame PNG yang sah
        for i in range(count):
            entry = ico_data[6 + i * 16 : 6 + (i + 1) * 16]
            w, h, _, _, _, bpp, size, offset = struct.unpack("<BBBBHHII", entry)
            self.assertEqual(bpp, 32)
            self.assertTrue(
                ico_data[offset : offset + 8] == b"\x89PNG\r\n\x1a\n",
                f"Frame {i} ({w}x{h}) bukan PNG valid",
            )
            self.assertEqual(len(ico_data[offset : offset + size]), size)

        ico_file = ensure_app_ico()
        self.assertTrue(ico_file.exists())
        self.assertGreater(ico_file.stat().st_size, 1024)

    def test_3_cli_tray_flag_and_sidebar_search_countdown_ui(self) -> None:
        args = _parse_args(["--tray"])
        self.assertTrue(args.tray)

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from turbodl.gui.dialogs import PowerCountdownDialog
        from turbodl.gui.main_window import MainWindow
        from turbodl.gui.theme import apply_app_theme

        app = QApplication.instance() or QApplication([])
        apply_app_theme(app)

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            with (
                mock.patch.object(ipc, "info_path", return_value=p / "ipc.json"),
                mock.patch("turbodl.gui.settings.config_path", return_value=p / "settings.json"),
                mock.patch("turbodl.gui.state.queue_path", return_value=p / "queue.json"),
                mock.patch("turbodl.gui.main_window.ensure_native_host_installed", return_value=True),
            ):
                win = MainWindow(enable_tray=False)
                try:
                    win.manager.restore_http(
                        url="https://example.com/ILM_26.rar",
                        status=Status.PAUSED,
                        filename="ILM_26.rar",
                        dest_path=p / "ILM_26.rar",
                        size=1000,
                        downloaded=300,
                    )
                    win.manager.restore_http(
                        url="https://example.com/clip.mp4",
                        status=Status.COMPLETED,
                        filename="clip.mp4",
                        dest_path=p / "clip.mp4",
                        size=2000,
                        downloaded=2000,
                    )
                    win._rebuild_table()
                    win._refresh()

                    # Filter: Selesai -> hanya clip.mp4 yang tampil
                    win._sidebar_items["completed"].setSelected(True)
                    win.sidebar.setCurrentItem(win._sidebar_items["completed"])
                    self.assertTrue(win.table.isRowHidden(0))
                    self.assertFalse(win.table.isRowHidden(1))

                    # Filter: Kategori Arsip -> hanya ILM_26.rar yang tampil
                    win.sidebar.setCurrentItem(win._sidebar_items["cat:Arsip"])
                    self.assertFalse(win.table.isRowHidden(0))
                    self.assertTrue(win.table.isRowHidden(1))

                    # Kembali ke Semua + Pencarian teks "clip"
                    win.sidebar.setCurrentItem(win._sidebar_items["all"])
                    win.search_edit.setText("clip")
                    self.assertTrue(win.table.isRowHidden(0))
                    self.assertFalse(win.table.isRowHidden(1))

                    # Uji PowerCountdownDialog auto-accept saat detik habis
                    cd = PowerCountdownDialog("Sleep PC", seconds=5)
                    for _ in range(5):
                        cd._tick()
                    self.assertEqual(cd.result(), cd.DialogCode.Accepted)
                finally:
                    win.quit_application()


if __name__ == "__main__":
    unittest.main()
