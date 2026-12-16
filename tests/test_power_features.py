"""Tes otomatis untuk 5 fitur Power User PDM:
1. Cek ruang disk otomatis & grafik kecepatan real-time (SpeedGraphWidget)
2. Ekspansi pola Batch URL ([01-05], [a-d]) & Playlist YouTube/Media (PlaylistDialog)
3. Penjadwal unduhan otomatis (check_schedule_transition & SchedulerDialog)
4. Verifikasi keutuhan berkas (compute_file_hashes MD5 + SHA-256 & ChecksumDialog)
5. Skrip pembangun paket .EXE mandiri (build_exe.py --dry-run)
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import build_exe
from turbodl.core.media import (
    has_playlist_hint,
    is_pure_playlist_url,
    parse_playlist_info,
)
from turbodl.core.utils import (
    check_disk_space,
    check_schedule_transition,
    compute_file_hashes,
    expand_batch_url,
)


class PowerFeaturesTests(unittest.TestCase):
    def test_1_disk_space_check_and_speed_sparkline_widget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            enough_small, free_b = check_disk_space(Path(tmp) / "SubBaru", 1024)
            self.assertTrue(enough_small)
            self.assertIsNotNone(free_b)
            # Ukuran mustahil (999 PB) harus terdeteksi tidak cukup
            enough_huge, _ = check_disk_space(Path(tmp), 999 * (1024**5))
            self.assertFalse(enough_huge)

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from turbodl.gui.popups import SpeedGraphWidget

        app = QApplication.instance() or QApplication([])
        graph = SpeedGraphWidget(max_points=30)
        graph.resize(360, 48)
        for mb in (2.5, 8.0, 14.2, 11.0, 19.5):
            graph.push_speed(mb * 1024 * 1024)
        self.assertAlmostEqual(graph.peak_bps, 19.5 * 1024 * 1024)
        graph.grab()  # jalankan paintEvent penuh
        app.processEvents()

    def test_2_batch_url_expander_and_playlist_parser_and_dialog(self) -> None:
        urls = expand_batch_url("https://cdn.example.com/part[01-04].rar")
        self.assertEqual(
            urls,
            [
                "https://cdn.example.com/part01.rar",
                "https://cdn.example.com/part02.rar",
                "https://cdn.example.com/part03.rar",
                "https://cdn.example.com/part04.rar",
            ],
        )
        alpha = expand_batch_url("https://cdn.example.com/vol_[a-c].zip")
        self.assertEqual(
            alpha,
            [
                "https://cdn.example.com/vol_a.zip",
                "https://cdn.example.com/vol_b.zip",
                "https://cdn.example.com/vol_c.zip",
            ],
        )
        with self.assertRaises(ValueError):
            expand_batch_url("https://cdn.example.com/file[1-5000].bin", max_items=100)

        # Deteksi URL playlist
        self.assertTrue(has_playlist_hint("https://www.youtube.com/watch?v=abc&list=PL123"))
        self.assertFalse(is_pure_playlist_url("https://www.youtube.com/watch?v=abc&list=PL123"))
        self.assertTrue(is_pure_playlist_url("https://www.youtube.com/playlist?list=PL123"))

        parsed = parse_playlist_info(
            {
                "title": "Album Pilihan",
                "entries": [
                    {"id": "vid001", "title": "Lagu Pertama", "duration": 215},
                    {"title": "[Private video]", "id": "priv"},
                    {"url": "https://www.youtube.com/watch?v=vid002", "title": "Lagu Kedua", "duration": 180},
                ],
            },
            source_url="https://www.youtube.com/playlist?list=PL123",
        )
        self.assertEqual(parsed.title, "Album Pilihan")
        self.assertEqual(len(parsed.entries), 2)
        self.assertEqual(parsed.entries[0].url, "https://www.youtube.com/watch?v=vid001")

        # Uji PlaylistDialog di offscreen Qt
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from turbodl.gui.dialogs import PlaylistDialog

        app = QApplication.instance() or QApplication([])
        with mock.patch("turbodl.gui.dialogs.probe_playlist", return_value=parsed):
            dlg = PlaylistDialog(
                url="https://www.youtube.com/playlist?list=PL123",
                default_base_dir="D:/Downloads/PDM",
                audio_only=True,
            )
            dlg._on_loaded(parsed, "")
            self.assertEqual(len(dlg.selected_urls()), 2)
            dlg._set_all_checked(False)
            self.assertEqual(len(dlg.selected_urls()), 0)
            dlg._set_all_checked(True)
            self.assertEqual(len(dlg.selected_urls()), 2)
            dlg.close()
            app.processEvents()

    def test_3_scheduler_transition_and_dialog(self) -> None:
        # Tidak memicu bila menit belum berubah
        self.assertIsNone(
            check_schedule_transition(
                "00:00",
                "00:00",
                start_enabled=True,
                start_hm="00:00",
                stop_enabled=True,
                stop_hm="06:00",
            )
        )
        # Tepat berpindah ke 00:00 -> 'start'
        self.assertEqual(
            check_schedule_transition(
                "23:59",
                "00:00",
                start_enabled=True,
                start_hm="00:00",
                stop_enabled=True,
                stop_hm="06:00",
            ),
            "start",
        )
        # Tepat berpindah ke 06:00 -> 'stop'
        self.assertEqual(
            check_schedule_transition(
                "05:59",
                "06:00",
                start_enabled=True,
                start_hm="00:00",
                stop_enabled=True,
                stop_hm="06:00",
            ),
            "stop",
        )

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QTime
        from PySide6.QtWidgets import QApplication
        from turbodl.gui.dialogs import SchedulerDialog
        from turbodl.gui.settings import Settings

        app = QApplication.instance() or QApplication([])
        s = Settings()
        dlg = SchedulerDialog(s)
        dlg.chk_start.setChecked(True)
        dlg.time_start.setTime(QTime(1, 30))
        dlg.chk_stop.setChecked(True)
        dlg.time_stop.setTime(QTime(5, 45))
        dlg._on_save()
        out = dlg.updated_settings()
        self.assertTrue(out.schedule_start_enabled)
        self.assertEqual(out.schedule_start_time, "01:30")
        self.assertTrue(out.schedule_stop_enabled)
        self.assertEqual(out.schedule_stop_time, "05:45")
        dlg.close()
        app.processEvents()

    def test_4_streaming_checksum_md5_sha256_and_dialog(self) -> None:
        data = b"Palevi Download Manager Checksum Verification Payload!" * 200
        exp_md5 = hashlib.md5(data).hexdigest()
        exp_sha256 = hashlib.sha256(data).hexdigest()

        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "sample.bin"
            f.write_bytes(data)
            res = compute_file_hashes(f, chunk_size=1024)
            self.assertEqual(res, (exp_md5, exp_sha256))

            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            from PySide6.QtWidgets import QApplication
            from turbodl.gui.dialogs import ChecksumDialog

            app = QApplication.instance() or QApplication([])
            dlg = ChecksumDialog(f)
            dlg._on_finished(exp_md5, exp_sha256, "")
            dlg.expected_edit.setText(exp_sha256.upper())
            self.assertIn("COCOK 100%", dlg._verdict.text())
            dlg.expected_edit.setText("0000deadbeef")
            self.assertIn("TIDAK COCOK", dlg._verdict.text())
            dlg.close()
            app.processEvents()

    def test_5_standalone_exe_builder_dry_run(self) -> None:
        gui_cmd, nh_cmd = build_exe.build_pyinstaller_commands(
            Path(__file__).resolve().parents[1]
        )
        self.assertIn("PaleviDownloadManager", gui_cmd)
        self.assertIn("--windowed", gui_cmd)
        self.assertIn("imageio_ffmpeg", gui_cmd)
        self.assertIn("pdm-native-host", nh_cmd)
        self.assertEqual(build_exe.main(["--dry-run"]), 0)


if __name__ == "__main__":
    unittest.main()
