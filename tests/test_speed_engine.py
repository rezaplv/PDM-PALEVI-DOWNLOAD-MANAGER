"""Tes mesin kecepatan: penulisan paralel multi-handle, dynamic stealing, NTFS sparse, dan yt-dlp chunking."""

from __future__ import annotations

import hashlib
import http.server
import os
import re
import socketserver
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from turbodl.core.downloader import Download, DownloadConfig, Status, _mark_sparse_file
from turbodl.core.media import MediaConfig, MediaDownload
from turbodl.core.segments import Segment, SegmentTable


class _RangeServer:
    def __init__(self, payload: bytes) -> None:
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def do_GET(self) -> None:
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
                body = payload[start : end + 1]
                self.send_response(206)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header(
                    "Content-Range", f"bytes {start}-{end}/{len(payload)}"
                )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()

                # Sengaja perlambat segmen besar pertama di awal agar worker lain
                # selesai lebih dulu dan memicu dynamic segment stealing saat tulis paralel!
                slow = start == 0 and len(body) > 512 * 1024
                step = 64 * 1024
                for idx in range(0, len(body), step):
                    try:
                        self.wfile.write(body[idx : idx + step])
                        self.wfile.flush()
                    except OSError:
                        return
                    if slow:
                        time.sleep(0.015)

        self._httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> "_RangeServer":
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


class SpeedEngineTests(unittest.TestCase):
    def test_parallel_handles_and_dynamic_stealing_byte_exact(self) -> None:
        # 6 MiB data pseudo-acak tak berpola agar salah offset 1 byte langsung terdeteksi SHA-256
        payload = os.urandom(6 * 1024 * 1024)
        expected_hash = hashlib.sha256(payload).hexdigest()

        with _RangeServer(payload) as srv, tempfile.TemporaryDirectory() as tmp:
            dl = Download(
                DownloadConfig(
                    url=f"http://127.0.0.1:{srv.port}/bigfile.bin",
                    dest_dir=Path(tmp),
                    connections=8,
                    min_split=256 * 1024,  # paksa banyak dynamic split antar 8 worker
                )
            )
            dl.start()
            dl.wait(20.0)
            self.assertEqual(dl.status, Status.COMPLETED, dl.error)
            self.assertIsNotNone(dl.dest_path)
            actual = dl.dest_path.read_bytes()
            self.assertEqual(len(actual), len(payload))
            self.assertEqual(hashlib.sha256(actual).hexdigest(), expected_hash)

    def test_in_flight_range_never_overlapped_by_split(self) -> None:
        seg = Segment(index=0, start=0, end=1024 * 1024 - 1, pos=0, active=True)
        table = SegmentTable([seg], min_split=128 * 1024)
        # Donor sedang menulis 512 KB pertama ke disk
        offset, allowed = table.begin_write(seg, 512 * 1024)
        self.assertEqual((offset, allowed), (0, 512 * 1024))

        # Worker lain meminta pekerjaan -> split hanya boleh mengambil di >= 512 KB
        stolen = table.acquire()
        self.assertIsNotNone(stolen)
        self.assertGreaterEqual(stolen.start, 512 * 1024)
        self.assertEqual(seg.end, stolen.start - 1)

        rem = table.end_write(seg, allowed)
        self.assertEqual(seg.pos, 512 * 1024)
        self.assertEqual(rem, seg.end - seg.pos + 1)

    @unittest.skipUnless(sys.platform.startswith("win"), "Khusus Windows NTFS")
    def test_windows_ntfs_sparse_file_instant_allocation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sparse_test.part"
            t0 = time.monotonic()
            with open(p, "w+b", buffering=0) as fh:
                ok = _mark_sparse_file(fh)
                # Pre-alokasi 256 MB secara logis
                fh.truncate(256 * 1024 * 1024)
            elapsed = time.monotonic() - t0
            self.assertEqual(p.stat().st_size, 256 * 1024 * 1024)
            if ok:
                FILE_ATTRIBUTE_SPARSE_FILE = 0x200
                self.assertTrue(p.stat().st_file_attributes & FILE_ATTRIBUTE_SPARSE_FILE)
                self.assertLess(elapsed, 0.5)

    def test_ytdlp_anti_throttling_chunk_options(self) -> None:
        captured: list[dict] = []

        class FakeYDL:
            def __init__(self, opts: dict) -> None:
                captured.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def download(self, _urls: list[str]) -> None:
                pass

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            sys.modules, {"yt_dlp": types.SimpleNamespace(YoutubeDL=FakeYDL)}
        ):
            dl = MediaDownload(
                MediaConfig(url="https://youtu.be/test", dest_dir=Path(tmp))
            )
            dl.start()
            dl.wait(5.0)
            self.assertEqual(dl.status, Status.COMPLETED)
            self.assertEqual(captured[-1]["buffersize"], 256 * 1024)
            self.assertEqual(captured[-1]["http_chunk_size"], 10 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
