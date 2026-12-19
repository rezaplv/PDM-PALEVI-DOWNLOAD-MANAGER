"""Titik masuk aplikasi GUI PDM.

Mode:
    python -m turbodl                      -> buka GUI (atau fokuskan instance yang jalan)
    python -m turbodl --add URL            -> kirim URL ke GUI yang berjalan,
                                              atau buka GUI baru lalu tambahkan
    python -m turbodl --add URL --media [--audio] [--referer R] [--filename F]
    python -m turbodl --from-file PATH     -> baca URL dari berkas .url atau .txt
    python -m turbodl --from-clipboard     -> ambil URL dari clipboard Windows
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from ..core import ipc

_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)


def extract_urls_from_text(text: str) -> list[str]:
    """Ambil daftar URL http(s) unik dari teks bebas atau berkas .url/.txt."""
    seen: set[str] = set()
    urls: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith(";"):
            continue
        # Format berkas .url (Windows InternetShortcut): URL=https://...
        if stripped.lower().startswith("url="):
            stripped = stripped[4:].strip()
        for match in _URL_RE.findall(stripped):
            url = match.rstrip(").,;")
            if url not in seen:
                seen.add(url)
                urls.append(url)
    return urls


def extract_urls_from_file(path: Path) -> list[str]:
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return extract_urls_from_text(content)


def _read_clipboard_win32() -> str:
    """Baca teks Unicode dari clipboard Windows tanpa memuat Qt."""
    if not sys.platform.startswith("win"):
        return ""
    import ctypes

    CF_UNICODETEXT = 13
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.GetClipboardData.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]

    if not user32.OpenClipboard(None):
        return ""
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ""
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="turbodl", add_help=True)
    parser.add_argument("--add", metavar="URL", default="", help="URL untuk ditambahkan")
    parser.add_argument("--filename", default="", help="nama berkas opsional")
    parser.add_argument("--referer", default="", help="header Referer opsional")
    parser.add_argument("--media", action="store_true", help="paksa pakai yt-dlp")
    parser.add_argument("--audio", action="store_true", help="ambil audio saja (yt-dlp)")
    parser.add_argument(
        "--from-file",
        metavar="PATH",
        default="",
        help="baca satu atau banyak URL dari berkas .url/.txt",
    )
    parser.add_argument(
        "--from-clipboard",
        action="store_true",
        help="ambil URL dari clipboard dan tambahkan ke unduhan",
    )
    parser.add_argument(
        "--tray",
        action="store_true",
        help="jalankan PDM tersembunyi di System Tray (mode latar belakang)",
    )
    parser.add_argument(
        "--pending-payload",
        metavar="PATH",
        default="",
        help=argparse.SUPPRESS,
    )
    return parser.parse_args(argv)


def _load_pending_payload(raw_path: str) -> dict | None:
    if not raw_path:
        return None
    p = Path(raw_path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    finally:
        try:
            p.unlink()
        except OSError:
            pass
    if isinstance(data, dict) and str(data.get("url", "")).lower().startswith(
        ("http://", "https://")
    ):
        return data
    return None


def _build_messages(args: argparse.Namespace) -> list[dict]:
    messages: list[dict] = []
    seen: set[str] = set()

    pending = _load_pending_payload(args.pending_payload)
    if pending is not None:
        u = str(pending["url"]).strip()
        seen.add(u)
        messages.append(
            {
                "action": "add",
                "url": u,
                "filename": str(pending.get("filename", "")),
                "referer": str(pending.get("referer", "")),
                "media": bool(pending.get("media", False)),
                "audio": bool(pending.get("audio", False)),
                "headers": pending.get("headers")
                if isinstance(pending.get("headers"), dict)
                else {},
            }
        )

    urls: list[str] = []
    if args.add:
        urls.append(args.add.strip())
    if args.from_file:
        urls.extend(extract_urls_from_file(Path(args.from_file)))
    if args.from_clipboard:
        urls.extend(extract_urls_from_text(_read_clipboard_win32()))

    for url in urls:
        if not url.lower().startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        messages.append(
            {
                "action": "add",
                "url": url,
                "filename": args.filename if len(urls) == 1 else "",
                "referer": args.referer,
                "media": bool(args.media),
                "audio": bool(args.audio),
                "headers": {},
            }
        )
    return messages


def _forward_messages(messages: list[dict]) -> bool:
    """Coba titipkan pesan ke instance yang berjalan. True bila berhasil."""
    if not messages:
        reply = ipc.send({"action": "focus"})
        return bool(reply and reply.get("ok"))

    sent_any = False
    for msg in messages:
        reply = ipc.send(msg)
        if not (reply and reply.get("ok")):
            return False
        sent_any = True
    return sent_any


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    messages = _build_messages(args)

    # Jika sudah ada instance berjalan, titipkan URL (atau fokuskan jendela
    # bila bukan peluncuran --tray) lalu keluar tanpa membuka jendela kedua.
    if args.tray and not messages and ipc.is_running():
        return 0
    if _forward_messages(messages):
        return 0

    # Pastikan hanya 1 proses PDM yang boleh membuka jendela utama (cegah race
    # condition saat beberapa klik/unduhan masuk bersamaan ketika PDM baru boot).
    lock = ipc.InstanceLock()
    if not lock.acquire():
        if ipc.wait_for_ipc(timeout=10.0):
            if not (args.tray and not messages):
                _forward_messages(messages)
        return 0

    from PySide6.QtWidgets import QApplication, QSystemTrayIcon
    from .main_window import MainWindow
    from .theme import apply_app_theme

    try:
        app = QApplication(sys.argv)
        app.setApplicationName("Palevi Download Manager")
        app.setOrganizationName("Palevi")
        apply_app_theme(app)

        tray_ok = QSystemTrayIcon.isSystemTrayAvailable()
        if tray_ok:
            app.setQuitOnLastWindowClosed(False)

        window = MainWindow(enable_tray=tray_ok)
        if args.tray and tray_ok:
            window.hide()
        elif messages:
            # Saat diluncurkan otomatis dari browser/klik-kanan, simpan jendela utama
            # di taskbar agar hanya popup bergaya IDM yang muncul bersih di tengah browser.
            window.showMinimized()
        else:
            window.show()

        for msg in messages:
            window._handle_ipc(msg)

        return app.exec()
    finally:
        lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
