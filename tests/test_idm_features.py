"""Tes otomatis untuk 5 peningkatan bergaya IDM (Zero-Config, Cookie, HTML Guard, Clipboard, Extension)."""

from __future__ import annotations

import http.server
import json
import os
import socketserver
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from turbodl.core import ipc
from turbodl.core.downloader import Download, DownloadConfig, Status
from turbodl.core.utils import is_direct_download_url
from turbodl.gui.app import _build_messages, _parse_args
from turbodl.integrations import native_host
from turbodl.integrations.windows import default_extension_ids, extension_dir


class _LoopbackServer:
    def __init__(self, handler_cls) -> None:
        self._httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler_cls)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> "_LoopbackServer":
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


class IdmFeaturesTests(unittest.TestCase):
    def test_1_zero_config_extension_ids(self) -> None:
        ids = default_extension_ids()
        # Harus mencakup ID dari `key` tetap di manifest.json DAN ID berbasis path folder
        self.assertGreaterEqual(len(ids), 2)
        self.assertIn("elphfkdknanfhpnhnmecahmkpgbhiohg", ids)
        for eid in ids:
            self.assertEqual(len(eid), 32)
            self.assertTrue(all("a" <= ch <= "p" for ch in eid))

        from turbodl.integrations.windows import ensure_installed_extension_dir

        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "browser-extension"
            with mock.patch(
                "turbodl.integrations.windows.installed_extension_dir",
                return_value=dst,
            ):
                out = ensure_installed_extension_dir()
                self.assertEqual(out, dst)
                self.assertTrue((dst / "manifest.json").exists())
                self.assertTrue((dst / "background.js").exists())

    def test_2_cookie_and_headers_forwarded_end_to_end(self) -> None:
        # 2a. Native Host -> IPC meneruskan Cookie & menyaring header berbahaya
        captured_ipc: list[dict] = []

        def ipc_handler(msg: dict) -> dict:
            if msg.get("action") != "ping":
                captured_ipc.append(msg)
            return {"ok": True}

        with tempfile.TemporaryDirectory() as tmp:
            fake_info = Path(tmp) / "ipc.json"
            with mock.patch.object(ipc, "info_path", return_value=fake_info):
                srv = ipc.IpcServer(ipc_handler)
                srv.start()
                try:
                    res = native_host.handle_message(
                        {
                            "action": "add",
                            "url": "https://download.example.com/file.rar",
                            "referer": "https://www.example.com/file",
                            "headers": {
                                "Cookie": "sid=abc123; cf_clearance=xyz",
                                "User-Agent": "TestBrowser/1.0",
                                "Bad": "line1\r\nInjected: oops",
                            },
                        }
                    )
                    self.assertTrue(res["ok"])
                    self.assertEqual(
                        captured_ipc[0]["headers"]["Cookie"],
                        "sid=abc123; cf_clearance=xyz",
                    )
                    self.assertNotIn("Bad", captured_ipc[0]["headers"])
                finally:
                    srv.stop()

            # 2b. --pending-payload memuat Cookie saat auto-start dan langsung menghapus berkas sementara
            pending_file = Path(tmp) / "pending.json"
            pending_file.write_text(
                json.dumps(
                    {
                        "url": "https://download.example.com/archive.rar",
                        "headers": {"Cookie": "auth=secret"},
                    }
                ),
                encoding="utf-8",
            )
            args = _parse_args(["--pending-payload", str(pending_file)])
            msgs = _build_messages(args)
            self.assertFalse(pending_file.exists())
            self.assertEqual(msgs[0]["headers"]["Cookie"], "auth=secret")

        # 2c. Download benar-benar mengirim Cookie ke server HTTP
        seen_cookies: list[str] = []

        class CookieCheckHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def do_GET(self) -> None:
                cookie = self.headers.get("Cookie", "")
                seen_cookies.append(cookie)
                if "session=ok" not in cookie:
                    self.send_response(403)
                    self.end_headers()
                    return
                data = b"RAR-BINARY-CONTENT" * 10
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.rar")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        with _LoopbackServer(CookieCheckHandler) as http_srv, tempfile.TemporaryDirectory() as tmp:
            dl = Download(
                DownloadConfig(
                    url=f"http://127.0.0.1:{http_srv.port}/protected.rar",
                    dest_dir=Path(tmp),
                    headers={"Cookie": "session=ok"},
                    connections=1,
                )
            )
            dl.start()
            dl.wait(10.0)
            self.assertEqual(dl.status, Status.COMPLETED)
            self.assertTrue(any("session=ok" in c for c in seen_cookies))

    def test_3_html_landing_page_rejected_unless_explicit(self) -> None:
        html_body = b"<html><body>Click Download Button</body></html>"

        class HtmlTrapHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html_body)))
                if "attachment=1" in self.path:
                    self.send_header(
                        "Content-Disposition", 'attachment; filename="report.html"'
                    )
                self.end_headers()
                self.wfile.write(html_body)

        with _LoopbackServer(HtmlTrapHandler) as srv, tempfile.TemporaryDirectory() as tmp:
            # 1. Halaman landing seperti mediafire.com/file/xyz?action=check -> DITOLAK
            bad_dl = Download(
                DownloadConfig(
                    url=f"http://127.0.0.1:{srv.port}/file/25ideas4kakr2ch?action=check",
                    dest_dir=Path(tmp),
                )
            )
            bad_dl.start()
            bad_dl.wait(10.0)
            self.assertEqual(bad_dl.status, Status.ERROR)
            self.assertIn("HTML", bad_dl.error)

            # 2. URL yang memang eksplisit .html -> DIIZINKAN
            ok_html = Download(
                DownloadConfig(
                    url=f"http://127.0.0.1:{srv.port}/docs/manual.html",
                    dest_dir=Path(tmp),
                )
            )
            ok_html.start()
            ok_html.wait(10.0)
            self.assertEqual(ok_html.status, Status.COMPLETED)

            # 3. Server mengirim Content-Disposition: attachment -> DIIZINKAN
            ok_att = Download(
                DownloadConfig(
                    url=f"http://127.0.0.1:{srv.port}/export?attachment=1",
                    dest_dir=Path(tmp),
                )
            )
            ok_att.start()
            ok_att.wait(10.0)
            self.assertEqual(ok_att.status, Status.COMPLETED)

    def test_4_smart_clipboard_url_detector(self) -> None:
        self.assertTrue(is_direct_download_url("https://cdn.example.com/ILM_26.rar?token=123"))
        self.assertTrue(is_direct_download_url("https://example.com/setup.exe"))
        self.assertTrue(is_direct_download_url("https://example.com/video.mp4"))
        self.assertTrue(is_direct_download_url("https://live.example.com/master.m3u8"))
        # Halaman web biasa, gambar kecil, atau teks banyak kata harus diabaikan
        self.assertFalse(
            is_direct_download_url("https://www.mediafire.com/file/25ideas4kakr2ch?action=check")
        )
        self.assertFalse(is_direct_download_url("https://www.google.com/search?q=rar"))
        self.assertFalse(is_direct_download_url("https://example.com/logo.png"))
        self.assertFalse(is_direct_download_url("lihat https://example.com/a.zip ini"))

    def test_5_extension_manifest_v3_structure(self) -> None:
        ext = extension_dir()
        manifest = json.loads((ext / "manifest.json").read_text(encoding="utf-8"))
        self.assertIn("key", manifest)
        self.assertIn("cookies", manifest["permissions"])
        self.assertIn("webRequest", manifest["permissions"])
        cs = manifest["content_scripts"][0]
        for js_rel in cs["js"]:
            self.assertTrue((ext / js_rel).exists(), f"Missing content script: {js_rel}")

    def test_6_idm_centered_popups_and_segment_bar_offscreen(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from turbodl.core.segments import Segment
        from turbodl.gui.popups import (
            DownloadInfoPopup,
            DownloadProgressPopup,
            SegmentedBarWidget,
        )
        from turbodl.gui.settings import Settings

        # Pastikan migrasi settings.json lama mengaktifkan popup IDM secara default
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "settings.json"
            cfg_file.write_text(
                json.dumps({"confirm_external_downloads": False}), encoding="utf-8"
            )
            with mock.patch("turbodl.gui.settings.config_path", return_value=cfg_file):
                loaded = Settings.load()
                self.assertTrue(loaded.show_download_info_popup)
                self.assertTrue(loaded.show_progress_popup)

        app = QApplication.instance() or QApplication([])

        # Uji DownloadInfoPopup (tanpa koneksi jaringan, mode media)
        info_pop = DownloadInfoPopup(
            url="https://youtu.be/dQw4w9WgXcQ",
            default_base_dir="D:/Downloads/PDM",
            force_media=True,
        )
        self.assertTrue(info_pop.use_media())
        info_pop._accept_later()
        self.assertEqual(info_pop.choice, DownloadInfoPopup.ACTION_LATER)
        info_pop.close()

        # Uji DownloadProgressPopup + SegmentedBarWidget rendering
        dl = Download(
            DownloadConfig(
                url="https://example.com/archive.rar",
                dest_dir=Path(tempfile.gettempdir()),
                filename="archive.rar",
            )
        )
        prog_pop = DownloadProgressPopup(
            dl,
            on_pause=lambda _id: None,
            on_resume=lambda _id: None,
            on_cancel=lambda _id: None,
        )
        bar = SegmentedBarWidget()
        bar.resize(400, 22)
        bar.set_data(
            [
                Segment(0, 0, 499, 250, active=True),
                Segment(1, 500, 999, 800, active=True),
            ],
            1000,
        )
        bar.grab()  # picu paintEvent penuh
        prog_pop.close()
        app.processEvents()

    def test_7_single_instance_mutex_blocks_second_process(self) -> None:
        import secrets
        import sys

        if not sys.platform.startswith("win"):
            return
        name = f"Local\\PDMTestMutex_{secrets.token_hex(6)}"
        lock1 = ipc.InstanceLock(name)
        lock2 = ipc.InstanceLock(name)
        self.assertTrue(lock1.acquire())
        try:
            self.assertFalse(lock2.acquire())
        finally:
            lock1.release()
        # Setelah dilepas, proses lain boleh mengambil lock
        self.assertTrue(lock2.acquire())
        lock2.release()


if __name__ == "__main__":
    unittest.main()
