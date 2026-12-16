"""Skrip pembangun aplikasi `.EXE` mandiri untuk Palevi Download Manager (PDM).

Mengemas Python, PySide6, yt-dlp, ffmpeg bawaan (imageio-ffmpeg), ikon resmi
`assets/pdm.ico`, serta folder `browser-extension/` menjadi satu folder distribusi
siap pakai di `dist/PaleviDownloadManager/` (tanpa perlu Python di PC tujuan).

Pemakaian:
    python build_exe.py                       # bangun dist/PaleviDownloadManager/
    python build_exe.py --install-pyinstaller # pasang PyInstaller dulu bila belum ada
    python build_exe.py --dry-run             # cetak perintah PyInstaller tanpa eksekusi
"""

from __future__ import annotations

import argparse
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

from turbodl.integrations.windows import ensure_app_ico, extension_dir, project_root


def build_pyinstaller_commands(root: Path) -> tuple[list[str], list[str]]:
    """Kembalikan `(gui_cmd, native_host_cmd)` untuk PyInstaller."""
    ico = ensure_app_ico()
    entry_gui = root / "turbodl" / "integrations" / "launch.py"
    entry_nh = root / "turbodl" / "integrations" / "native_host.py"
    sep = ";" if sys.platform.startswith("win") else ":"

    gui_cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name",
        "PaleviDownloadManager",
        "--icon",
        str(ico),
        "--add-data",
        f"{ico}{sep}assets",
        "--collect-binaries",
        "imageio_ffmpeg",
        "--hidden-import",
        "yt_dlp",
        str(entry_gui),
    ]

    # Binary pendamping kecil berbasis console khusus untuk pipa stdio Native Messaging Chrome/Edge
    nh_cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--onedir",
        "--console",
        "--name",
        "pdm-native-host",
        "--icon",
        str(ico),
        str(entry_nh),
    ]
    return gui_cmd, nh_cmd


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Bangun paket .EXE mandiri Palevi Download Manager."
    )
    parser.add_argument(
        "--install-pyinstaller",
        action="store_true",
        help="pasang paket pyinstaller otomatis bila belum terpasang",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="tampilkan perintah PyInstaller tanpa menjalankan kompilasi",
    )
    args = parser.parse_args(argv)

    root = project_root()
    gui_cmd, nh_cmd = build_pyinstaller_commands(root)

    if args.dry_run:
        print("GUI build command:\n ", " ".join(f'"{c}"' if " " in c else c for c in gui_cmd))
        print("Native Host command:\n ", " ".join(f'"{c}"' if " " in c else c for c in nh_cmd))
        return 0

    if importlib.util.find_spec("PyInstaller") is None:
        if args.install_pyinstaller:
            print("Memasang PyInstaller...")
            rc = subprocess.call([sys.executable, "-m", "pip", "install", "pyinstaller"])
            if rc != 0:
                return rc
        else:
            print(
                "PyInstaller belum terpasang.\n"
                "Jalankan: python build_exe.py --install-pyinstaller",
                file=sys.stderr,
            )
            return 1

    print("[1/3] Membangun PaleviDownloadManager.exe (GUI)...")
    rc = subprocess.call(gui_cmd, cwd=str(root))
    if rc != 0:
        return rc

    print("[2/3] Membangun pdm-native-host.exe (stdio jembatan browser)...")
    rc = subprocess.call(nh_cmd, cwd=str(root))
    if rc != 0:
        return rc

    dist_gui = root / "dist" / "PaleviDownloadManager"
    dist_nh_exe = root / "dist" / "pdm-native-host" / (
        "pdm-native-host.exe" if sys.platform.startswith("win") else "pdm-native-host"
    )
    if dist_nh_exe.exists():
        shutil.copy2(dist_nh_exe, dist_gui / dist_nh_exe.name)

    print("[3/3] Menyalin folder browser-extension & ikon resmi ke paket distribusi...")
    ext_src = extension_dir()
    ext_dst = dist_gui / "browser-extension"
    if ext_dst.exists():
        shutil.rmtree(ext_dst)
    shutil.copytree(ext_src, ext_dst)

    assets_dst = dist_gui / "assets"
    assets_dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ensure_app_ico(), assets_dst / "pdm.ico")

    print(f"\nSelesai! Paket mandiri siap di:\n  {dist_gui / 'PaleviDownloadManager.exe'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
