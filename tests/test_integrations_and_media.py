"""Pengujian otomatis untuk IPC lokal, media (yt-dlp), Native Messaging, dan Windows shell."""

from __future__ import annotations

import io
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from turbodl.core import ipc
from turbodl.core.downloader import Status
from turbodl.core.manager import DownloadManager, ManagerConfig
from turbodl.core.media import (
    MediaConfig,
    MediaDownload,
    has_ffmpeg,
    looks_like_media,
    parse_media_info,
)
from turbodl.gui.app import extract_urls_from_file, extract_urls_from_text
from turbodl.gui.dialogs import _format_speed_limit
from turbodl.gui.settings import Settings
from turbodl.integrations import native_host
from turbodl.integrations.windows import extension_dir, normalize_extension_ids


class IpcTests(unittest.TestCase):
    def test_roundtrip_and_auth(self) -> None:
        received: list[dict] = []

        def handler(msg: dict) -> dict:
            received.append(msg)
            return {"ok": True, "echo": msg.get("action")}

        with tempfile.TemporaryDirectory() as tmp:
            fake_info = Path(tmp) / "ipc.json"
            with mock.patch.object(ipc, "info_path", return_value=fake_info):
                server = ipc.IpcServer(handler)
                server.start()
                try:
                    self.assertTrue(ipc.is_running())
                    reply = ipc.send({"action": "add", "url": "https://example.com/file.zip"})
                    self.assertEqual(reply, {"ok": True, "echo": "add"})
                    self.assertEqual(received[-1]["url"], "https://example.com/file.zip")

                    # Token salah harus ditolak
                    import socket

                    with socket.create_connection((ipc.HOST, server.port), timeout=2.0) as s:
                        s.sendall(b'{"action":"ping","token":"wrong"}\n')
                        raw = s.recv(4096)
                    err = json.loads(raw.decode("utf-8"))
                    self.assertFalse(err["ok"])
                finally:
                    server.stop()

                self.assertFalse(ipc.is_running())


class MediaTests(unittest.TestCase):
    def test_looks_like_media(self) -> None:
        self.assertTrue(looks_like_media("https://www.youtube.com/watch?v=dQw4w9WgXcQ"))
        self.assertTrue(looks_like_media("https://youtu.be/dQw4w9WgXcQ"))
        self.assertTrue(looks_like_media("https://cdn.example.com/live/master.m3u8?token=1"))
        self.assertTrue(looks_like_media("https://cdn.example.com/stream.mpd"))
        self.assertFalse(looks_like_media("https://example.com/archive.zip"))
        self.assertIsInstance(has_ffmpeg(), bool)

    def test_manager_add_media_categories(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = DownloadManager(ManagerConfig(dest_dir=Path(tmp), organize_by_category=True))
            try:
                vid = mgr.add_media("https://youtu.be/abc", start=False)
                aud = mgr.add_media("https://youtu.be/abc", audio_only=True, start=False)
                self.assertIsInstance(vid, MediaDownload)
                self.assertEqual(vid.config.dest_dir.name, "Video")
                self.assertEqual(aud.config.dest_dir.name, "Musik")

                custom = Path(tmp) / "FolderKhusus"
                custom_dl = mgr.add("https://example.com/a.zip", dest_dir=custom, start=False)
                self.assertEqual(custom_dl.config.dest_dir, custom)
                self.assertIsNone(custom_dl.config.dir_resolver)
            finally:
                mgr.shutdown(wait=False)

    def test_audio_mp3_postprocessor_and_fallback(self) -> None:
        import types

        captured_opts: list[dict] = []

        class FakeYDL:
            def __init__(self, opts: dict) -> None:
                captured_opts.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def download(self, _urls: list[str]) -> None:
                pass

        fake_mod = types.SimpleNamespace(YoutubeDL=FakeYDL)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            sys.modules, {"yt_dlp": fake_mod}
        ):
            # 1. Bila ffmpeg tersedia -> konversi otomatis ke MP3
            with mock.patch("turbodl.core.media.ffmpeg_path", return_value="C:/fake/ffmpeg.exe"):
                dl_mp3 = MediaDownload(
                    MediaConfig(url="https://youtu.be/abc", dest_dir=Path(tmp), audio_only=True)
                )
                dl_mp3.start()
                dl_mp3.wait(5.0)
                self.assertEqual(dl_mp3.status, Status.COMPLETED)
                opts_mp3 = captured_opts[-1]
                self.assertEqual(opts_mp3["format"], "ba/b")
                self.assertEqual(opts_mp3["ffmpeg_location"], "C:/fake/ffmpeg.exe")
                self.assertEqual(
                    opts_mp3["postprocessors"][0]["preferredcodec"], "mp3"
                )

            # 2. Bila ffmpeg tidak ada -> fallback ke m4a/audio asli tanpa postprocessor
            with mock.patch("turbodl.core.media.ffmpeg_path", return_value=None):
                dl_m4a = MediaDownload(
                    MediaConfig(url="https://youtu.be/abc", dest_dir=Path(tmp), audio_only=True)
                )
                dl_m4a.start()
                dl_m4a.wait(5.0)
                self.assertEqual(dl_m4a.status, Status.COMPLETED)
                opts_m4a = captured_opts[-1]
                self.assertEqual(opts_m4a["format"], "ba[ext=m4a]/ba/b")
                self.assertNotIn("postprocessors", opts_m4a)

    def test_settings_confirm_external_and_speed_format(self) -> None:
        self.assertEqual(_format_speed_limit(0), "0")
        self.assertEqual(_format_speed_limit(2 * 1024 * 1024), "2MB")
        self.assertEqual(_format_speed_limit(500 * 1024), "500k")

        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "settings.json"
            with mock.patch("turbodl.gui.settings.config_path", return_value=cfg_file):
                s = Settings(confirm_external_downloads=True, max_speed_bps=2 * 1024 * 1024)
                s.save()
                loaded = Settings.load()
                self.assertTrue(loaded.confirm_external_downloads)
                self.assertEqual(loaded.max_speed_bps, 2 * 1024 * 1024)

    def test_parse_media_info_video_and_audio_formats(self) -> None:
        raw = {
            "title": "Contoh Video Keren",
            "duration": 200,
            "formats": [
                # Video-only 1080p (butuh ffmpeg untuk gabung audio)
                {
                    "format_id": "137",
                    "ext": "mp4",
                    "height": 1080,
                    "fps": 60,
                    "vcodec": "avc1",
                    "acodec": "none",
                    "filesize": 80 * 1024 * 1024,
                },
                # Gabungan 720p (bisa langsung tanpa ffmpeg)
                {
                    "format_id": "22",
                    "ext": "mp4",
                    "height": 720,
                    "fps": 30,
                    "vcodec": "avc1",
                    "acodec": "mp4a",
                    "filesize": 40 * 1024 * 1024,
                },
                # Gabungan 360p (estimasi lewat tbr)
                {
                    "format_id": "18",
                    "ext": "mp4",
                    "height": 360,
                    "vcodec": "avc1",
                    "acodec": "mp4a",
                    "tbr": 500,
                },
                # Audio-only M4A & WEBM
                {
                    "format_id": "140",
                    "ext": "m4a",
                    "vcodec": "none",
                    "acodec": "mp4a",
                    "abr": 128,
                    "filesize": 4 * 1024 * 1024,
                },
                {
                    "format_id": "251",
                    "ext": "webm",
                    "vcodec": "none",
                    "acodec": "opus",
                    "abr": 160,
                    "filesize": 5 * 1024 * 1024,
                },
            ],
        }

        # Dengan ffmpeg: 1080p (80 MB video MP4 + 4 MB audio M4A = 84 MB), 720p, 360p + MP3 192 kbps
        info_ff = parse_media_info(raw, ffmpeg_available=True)
        self.assertFalse(info_ff.needs_ffmpeg_for_hd)
        self.assertEqual([o.height for o in info_ff.video_options], [1080, 720, 360])
        self.assertEqual(info_ff.video_options[0].size, 84 * 1024 * 1024)
        self.assertIn("60fps", info_ff.video_options[0].label)
        self.assertEqual(info_ff.audio_options[0].ext, "mp3")
        self.assertIn("MP3", info_ff.audio_options[0].label)

        # Tanpa ffmpeg: hanya 720p & 360p gabungan yang pasti bersuara, + catatan HD
        info_no_ff = parse_media_info(raw, ffmpeg_available=False)
        self.assertTrue(info_no_ff.needs_ffmpeg_for_hd)
        self.assertEqual([o.height for o in info_no_ff.video_options], [720, 360])
        self.assertEqual(info_no_ff.video_options[0].format_spec, "22")
        self.assertEqual(info_no_ff.audio_options[0].ext, "m4a")

        # Uji integrasi langsung pada DownloadInfoPopup (offscreen Qt)
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from turbodl.gui.popups import DownloadInfoPopup

        app = QApplication.instance() or QApplication([])
        with mock.patch("turbodl.gui.popups.probe_media", return_value=info_no_ff):
            pop = DownloadInfoPopup(
                url="https://youtu.be/dQw4w9WgXcQ",
                default_base_dir="D:/Downloads/PDM",
                force_media=True,
            )
            pop._on_media_probe_done(info_no_ff, "")
            self.assertEqual(pop.format_combo.count(), 2)
            self.assertEqual(pop.result_format_spec(), "22")
            pop.format_combo.setCurrentIndex(1)
            self.assertEqual(pop.result_format_spec(), "18")

            # Beralih ke Audio saja -> dropdown langsung berubah ke daftar Audio
            pop.audio_chk.setChecked(True)
            self.assertGreaterEqual(pop.format_combo.count(), 2)
            self.assertEqual(pop.result_format_spec(), "ba[ext=m4a]/ba/b")
            pop.close()
            app.processEvents()


class NativeHostTests(unittest.TestCase):
    def test_framing_roundtrip(self) -> None:
        buf = io.BytesIO()
        payload = {"action": "add", "url": "https://example.com/vidéo.mp4", "media": True}
        native_host.write_message(buf, payload)
        buf.seek(0)
        decoded = native_host.read_message(buf)
        self.assertEqual(decoded, payload)

    def test_handle_message_with_running_ipc(self) -> None:
        inbox: list[dict] = []

        def handler(msg: dict) -> dict:
            if msg.get("action") == "ping":
                return {"ok": True}
            inbox.append(msg)
            return {"ok": True}

        with tempfile.TemporaryDirectory() as tmp:
            fake_info = Path(tmp) / "ipc.json"
            with mock.patch.object(ipc, "info_path", return_value=fake_info):
                server = ipc.IpcServer(handler)
                server.start()
                try:
                    ping = native_host.handle_message({"action": "ping"})
                    self.assertTrue(ping["ok"])
                    self.assertTrue(ping["running"])

                    res = native_host.handle_message(
                        {
                            "action": "add",
                            "url": "https://example.com/test.iso",
                            "referer": "https://example.com/",
                            "filename": "test.iso",
                        }
                    )
                    self.assertTrue(res["ok"])
                    self.assertFalse(res["launched"])
                    self.assertEqual(len(inbox), 1)
                    self.assertEqual(inbox[0]["filename"], "test.iso")

                    bad = native_host.handle_message({"action": "add", "url": "ftp://nope"})
                    self.assertFalse(bad["ok"])
                finally:
                    server.stop()

    def test_subprocess_stdio_protocol(self) -> None:
        raw = json.dumps({"action": "ping"}).encode("utf-8")
        framed = struct.pack("<I", len(raw)) + raw
        proc = subprocess.run(
            [sys.executable, "-u", "-m", "turbodl.integrations.native_host"],
            input=framed,
            capture_output=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
        self.assertGreaterEqual(len(proc.stdout), 4)
        (resp_len,) = struct.unpack("<I", proc.stdout[:4])
        resp = json.loads(proc.stdout[4 : 4 + resp_len].decode("utf-8"))
        self.assertTrue(resp["ok"])
        self.assertEqual(resp["app"], "PDM")


class IntegrationHelpersTests(unittest.TestCase):
    def test_normalize_extension_ids(self) -> None:
        valid_id = "a" * 32
        other_id = "p" * 32
        ids = normalize_extension_ids(
            f"chrome-extension://{valid_id}/, {other_id} {valid_id}"
        )
        self.assertEqual(ids, [valid_id, other_id])
        with self.assertRaises(ValueError):
            normalize_extension_ids("not-a-valid-id")

    def test_extract_urls_from_shortcut_and_list(self) -> None:
        shortcut = "[InternetShortcut]\nURL=https://example.com/file.zip\n"
        self.assertEqual(extract_urls_from_text(shortcut), ["https://example.com/file.zip"])

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "urls.txt"
            p.write_text(
                "# komentar\nhttps://a.test/1.zip\nhttps://b.test/2.mp4\nhttps://a.test/1.zip\n",
                encoding="utf-8",
            )
            self.assertEqual(
                extract_urls_from_file(p),
                ["https://a.test/1.zip", "https://b.test/2.mp4"],
            )

    def test_browser_extension_manifest_and_icons(self) -> None:
        ext = extension_dir()
        manifest = json.loads((ext / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["manifest_version"], 3)
        for icon_rel in manifest["icons"].values():
            icon_path = ext / icon_rel
            self.assertTrue(icon_path.exists(), f"Missing icon: {icon_path}")
            self.assertTrue(icon_path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))


if __name__ == "__main__":
    unittest.main()
