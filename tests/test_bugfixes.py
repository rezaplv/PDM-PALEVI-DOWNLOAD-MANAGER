"""Tes regresi untuk 7 bug inti PDM."""

from __future__ import annotations

import http.server
import os
import socketserver
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from turbodl.core import store
from turbodl.core.downloader import CHUNK, Download, DownloadConfig, Status
from turbodl.core.manager import DownloadManager, ManagerConfig
from turbodl.core.throttle import RateLimiter
from turbodl.core.utils import categorize, sanitize_filename
from turbodl.gui import state as gui_state


class _TestHttpServer:
    """Server HTTP lokal untuk menguji perilaku probe, Range, error, dan Content-Disposition."""

    def __init__(self, handler_cls) -> None:
        self._httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler_cls)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> "_TestHttpServer":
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


class BugFixRegressionTests(unittest.TestCase):
    # ---- Bug 1: Worker error harus berakhir di Status.ERROR, bukan PAUSED ----
    def test_bug1_worker_failure_sets_error_not_paused(self) -> None:
        class FailingSegmentHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def do_GET(self) -> None:
                rng = self.headers.get("Range", "")
                if rng == "bytes=0-0":
                    # Probe sukses dan mengiklankan dukungan Range
                    self.send_response(206)
                    self.send_header("Content-Range", "bytes 0-0/4096")
                    self.send_header("Content-Length", "1")
                    self.end_headers()
                    self.wfile.write(b"X")
                    return
                # Permintaan worker berikutnya ditolak HTTP 500
                self.send_response(500)
                self.end_headers()

        with _TestHttpServer(FailingSegmentHandler) as srv, tempfile.TemporaryDirectory() as tmp:
            cfg = DownloadConfig(
                url=f"http://127.0.0.1:{srv.port}/broken.bin",
                dest_dir=Path(tmp),
                connections=2,
                max_retries=0,
                timeout=3.0,
            )
            dl = Download(cfg)
            dl.start()
            dl.wait(timeout=10.0)
            self.assertEqual(dl.status, Status.ERROR)
            self.assertIn("500", dl.error)

    # ---- Bug 2: RateLimiter tidak boleh deadlock saat limit < 128 KB/s ----
    def test_bug2_rate_limiter_no_deadlock_below_chunk_capacity(self) -> None:
        # 100 KB/s -> burst_seconds=0.5 menghasilkan kapasitas dasar 50 KB < CHUNK (64 KB)
        limiter = RateLimiter(limit_bps=256 * 1024, burst_seconds=0.1)  # kapasitas dasar 25.6 KB < 64 KB
        t0 = time.monotonic()
        done = threading.Event()

        def worker() -> None:
            limiter.acquire(CHUNK)
            done.set()

        th = threading.Thread(target=worker, daemon=True)
        th.start()
        self.assertTrue(done.wait(timeout=2.0), "RateLimiter mengalami deadlock!")
        self.assertLess(time.monotonic() - t0, 2.0)

    # ---- Bug 3: Pause & Cancel bekerja pada status QUEUED dan PAUSED ----
    def test_bug3_pause_and_cancel_from_queued_and_paused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = DownloadManager(ManagerConfig(dest_dir=Path(tmp)))
            try:
                dl = mgr.add("https://example.com/test.zip", start=False)
                self.assertEqual(dl.status, Status.PAUSED)

                # Buat berkas .part dan .tdl tiruan, lalu pastikan cancel saat PAUSED menghapusnya
                part = Path(tmp) / "Arsip" / "test.zip.part"
                part.parent.mkdir(parents=True, exist_ok=True)
                part.write_bytes(b"12345")
                store.save(
                    part,
                    store.ResumeData(
                        url="https://example.com/test.zip",
                        size=100,
                        validator="v1",
                        segments=[{"index": 0, "start": 0, "end": 99, "pos": 5}],
                    ),
                )
                dl._part = part

                mgr.cancel(dl.id)
                self.assertEqual(dl.status, Status.CANCELED)
                self.assertFalse(part.exists())
                self.assertFalse(store.meta_path(part).exists())

                # Uji pause langsung saat masih QUEUED (belum mulai)
                dl2 = Download(DownloadConfig(url="https://example.com/a.zip", dest_dir=Path(tmp)))
                self.assertEqual(dl2.status, Status.QUEUED)
                dl2.pause()
                self.assertEqual(dl2.status, Status.PAUSED)

                dl3 = Download(DownloadConfig(url="https://example.com/b.zip", dest_dir=Path(tmp)))
                self.assertEqual(dl3.status, Status.QUEUED)
                dl3.cancel()
                self.assertEqual(dl3.status, Status.CANCELED)
            finally:
                mgr.shutdown(wait=False)

    # ---- Bug 4: Kategori ditentukan ulang setelah probe & mengabaikan query URL ----
    def test_bug4_category_handles_query_and_post_probe_disposition(self) -> None:
        self.assertEqual(categorize("https://cdn.example.com/archive.zip?token=abc#1"), "Arsip")
        self.assertEqual(categorize("ILM 26 v3.3.1 (TU#1.6.6).rar"), "Arsip")

        payload = b"MZ-installer-payload" * 50

        class DispositionHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header(
                    "Content-Disposition", 'attachment; filename="setup_app.exe"'
                )
                self.end_headers()
                self.wfile.write(payload)

        with _TestHttpServer(DispositionHandler) as srv, tempfile.TemporaryDirectory() as tmp:
            mgr = DownloadManager(
                ManagerConfig(dest_dir=Path(tmp), organize_by_category=True)
            )
            try:
                # URL tidak punya ekstensi .exe sama sekali
                dl = mgr.add(f"http://127.0.0.1:{srv.port}/download?id=999")
                dl.wait(timeout=10.0)
                for _ in range(30):
                    if dl.status == Status.COMPLETED:
                        break
                    time.sleep(0.1)
                self.assertEqual(dl.status, Status.COMPLETED)
                self.assertIsNotNone(dl.dest_path)
                self.assertEqual(dl.dest_path.parent.name, "Program")
                self.assertEqual(dl.dest_path.name, "setup_app.exe")
            finally:
                mgr.shutdown(wait=False)

    # ---- Bug 5: Persistensi antrean & riwayat GUI antar sesi ----
    def test_bug5_persistent_queue_save_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            qfile = Path(tmp) / "queue.json"
            dest_root = Path(tmp) / "downloads"
            completed_file = dest_root / "Arsip" / "done.zip"
            completed_file.parent.mkdir(parents=True, exist_ok=True)
            completed_file.write_bytes(b"ABCD")

            paused_dest = dest_root / "Arsip" / "big.iso"
            paused_part = paused_dest.with_name("big.iso.part")
            paused_part.write_bytes(b"\x00" * 1000)
            store.save(
                paused_part,
                store.ResumeData(
                    url="https://example.com/big.iso",
                    size=1000,
                    validator='"etag-1"',
                    segments=[{"index": 0, "start": 0, "end": 999, "pos": 450}],
                ),
            )

            with mock.patch.object(gui_state, "queue_path", return_value=qfile):
                mgr1 = DownloadManager(ManagerConfig(dest_dir=dest_root))
                try:
                    d1 = mgr1.restore_http(
                        url="https://example.com/done.zip",
                        status=Status.COMPLETED,
                        dest_dir=completed_file.parent,
                        dest_path=completed_file,
                        size=4,
                        downloaded=4,
                    )
                    d2 = mgr1.restore_http(
                        url="https://example.com/big.iso",
                        status=Status.PAUSED,
                        dest_dir=paused_dest.parent,
                        dest_path=paused_dest,
                    )
                    d3 = mgr1.add_media(
                        "https://youtu.be/xyz",
                        audio_only=False,
                        format_spec="136+140/bv*[height<=720]+ba/b[height<=720]",
                        start=False,
                    )
                    self.assertEqual(d1.status, Status.COMPLETED)
                    self.assertEqual(d2.downloaded(), 450)
                    self.assertEqual(d3.status, Status.PAUSED)
                    gui_state.save_queue(mgr1)
                finally:
                    mgr1.shutdown(wait=False)

                mgr2 = DownloadManager(ManagerConfig(dest_dir=dest_root))
                try:
                    count = gui_state.load_queue(mgr2)
                    self.assertEqual(count, 3)
                    restored = mgr2.all()
                    self.assertEqual(restored[0].status, Status.COMPLETED)
                    self.assertEqual(restored[0].filename, "done.zip")
                    self.assertEqual(restored[1].status, Status.PAUSED)
                    self.assertEqual(restored[1].downloaded(), 450)
                    self.assertEqual(restored[1].size, 1000)
                    self.assertEqual(restored[2].status, Status.PAUSED)
                    self.assertEqual(
                        restored[2].config.format,
                        "136+140/bv*[height<=720]+ba/b[height<=720]",
                    )
                finally:
                    mgr2.shutdown(wait=False)

    # ---- Bug 6: Path lengkap dari browser diambil basename-nya saja ----
    def test_bug6_sanitize_filename_strips_full_paths(self) -> None:
        self.assertEqual(
            sanitize_filename(r"C:\Users\lenovo\Downloads\installer.msi"),
            "installer.msi",
        )
        self.assertEqual(
            sanitize_filename("/home/user/Downloads/report.pdf"),
            "report.pdf",
        )
        # Nama berkas biasa dengan karakter terlarang tetap disanitasi tanpa membuang bagian depan
        self.assertEqual(sanitize_filename("AC/DC: Live.mp3"), "AC_DC_ Live.mp3")

    # ---- Bug 7: ResumeData memeriksa identitas URL & tidak menimpa .part URL lain ----
    def test_bug7_resume_matches_url_and_avoids_part_collision(self) -> None:
        rd = store.ResumeData(
            url="https://server-a.example/download.bin?token=old",
            size=1024,
            validator="",
            segments=[{"index": 0, "start": 0, "end": 1023, "pos": 512}],
        )
        # Token query baru pada host+path yang sama tetap boleh resume
        self.assertTrue(
            rd.matches("https://server-a.example/download.bin?token=new", 1024, "")
        )
        # URL berbeda dengan ukuran sama tanpa validator HARUS ditolak
        self.assertFalse(
            rd.matches("https://server-b.example/download.bin", 1024, "")
        )

        # Pastikan berkas .part milik URL A tidak ditimpa saat mengunduh URL B bernama sama
        body_b = b"B" * 128

        class ServerBHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Length", str(len(body_b)))
                self.end_headers()
                self.wfile.write(body_b)

        with _TestHttpServer(ServerBHandler) as srv, tempfile.TemporaryDirectory() as tmp:
            existing_part = Path(tmp) / "data.bin.part"
            existing_part.write_bytes(b"A" * 128)
            store.save(
                existing_part,
                store.ResumeData(
                    url="https://other-host.example/data.bin",
                    size=128,
                    validator="",
                    segments=[{"index": 0, "start": 0, "end": 127, "pos": 64}],
                ),
            )

            dl = Download(
                DownloadConfig(
                    url=f"http://127.0.0.1:{srv.port}/data.bin",
                    dest_dir=Path(tmp),
                    connections=1,
                )
            )
            dl.start()
            dl.wait(timeout=10.0)
            self.assertEqual(dl.status, Status.COMPLETED)
            # Berkas .part lama milik URL A tetap utuh dan hasil URL B memakai nama unik
            self.assertEqual(existing_part.read_bytes(), b"A" * 128)
            self.assertEqual(dl.dest_path.name, "data (1).bin")
            self.assertEqual(dl.dest_path.read_bytes(), body_b)


if __name__ == "__main__":
    unittest.main()
