"""Antarmuka baris perintah PDM untuk menguji mesin unduh.

Contoh:
    python -m turbodl.cli https://example.com/file.zip -n 8
    python -m turbodl.cli URL -o D:/Unduhan --limit 2MB
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from .core.downloader import Download, Status
from .core.manager import DownloadManager, ManagerConfig
from .core.media import looks_like_media
from .core.utils import human_bytes, human_duration, human_speed, parse_size


def _bar(percent: float | None, width: int = 28) -> str:
    if percent is None:
        return "[" + "?" * width + "]"
    filled = int(width * percent / 100)
    return "[" + "#" * filled + "-" * (width - filled) + "]"


def _render(dl: Download) -> str:
    p = dl.progress()
    pct = dl.percent()
    pct_txt = f"{pct:5.1f}%" if pct is not None else "  ?  "
    size_txt = human_bytes(p.total) if p.total else "?"
    line = (
        f"\r{_bar(pct)} {pct_txt} "
        f"{human_bytes(p.downloaded)}/{size_txt} "
        f"{human_speed(p.speed):>11} "
        f"{p.connections}c "
        f"ETA {human_duration(p.eta):>7}"
    )
    return line.ljust(96)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="turbodl", description="Pengunduh tersegmentasi mirip IDM."
    )
    parser.add_argument("url", help="URL berkas yang akan diunduh")
    parser.add_argument("-o", "--output", default=".", help="folder tujuan")
    parser.add_argument("-f", "--filename", default="", help="nama berkas")
    parser.add_argument("-n", "--connections", type=int, default=8,
                        help="jumlah koneksi paralel (default 8)")
    parser.add_argument("--limit", default="0",
                        help="batas kecepatan, mis. 2MB, 500k (0 = bebas)")
    parser.add_argument("--no-category", action="store_true",
                        help="jangan pisahkan ke folder kategori")
    parser.add_argument("--referer", default="", help="header Referer opsional")
    parser.add_argument("--media", action="store_true",
                        help="paksa pakai yt-dlp untuk video/stream")
    parser.add_argument("--audio", action="store_true",
                        help="unduh audio saja via yt-dlp")
    parser.add_argument("--no-media", action="store_true",
                        help="paksa unduh langsung (jangan pakai yt-dlp)")
    parser.add_argument("--insecure", action="store_true",
                        help="abaikan verifikasi sertifikat TLS")
    args = parser.parse_args(argv)

    try:
        limit = parse_size(args.limit) if args.limit not in ("0", "", None) else 0
    except ValueError as exc:
        parser.error(str(exc))

    manager = DownloadManager(
        ManagerConfig(
            dest_dir=Path(args.output).expanduser().resolve(),
            max_concurrent=1,
            connections_per_download=max(1, args.connections),
            max_speed_bps=limit,
            organize_by_category=not args.no_category,
            verify_tls=not args.insecure,
        )
    )
    use_media = (args.media or args.audio or looks_like_media(args.url)) and not args.no_media
    if use_media:
        dl = manager.add_media(
            args.url,
            audio_only=args.audio,
            referer=args.referer,
        )
    else:
        dl = manager.add(
            args.url,
            filename=args.filename,
            referer=args.referer,
        )

    print(f"URL   : {args.url}")
    print(f"Tujuan: {manager.config.dest_dir}")
    if limit:
        print(f"Limit : {human_bytes(limit)}/s")
    print()

    start = time.monotonic()
    try:
        while dl.status not in (Status.COMPLETED, Status.ERROR, Status.CANCELED):
            sys.stdout.write(_render(dl))
            sys.stdout.flush()
            time.sleep(0.2)
    except KeyboardInterrupt:
        print("\nDijeda. Menyimpan kemajuan...")
        dl.pause()
        dl.wait(15)
        manager.shutdown(wait=False)
        return 130

    sys.stdout.write(_render(dl) + "\n")
    elapsed = time.monotonic() - start

    if dl.status == Status.COMPLETED:
        avg = (dl.downloaded() / elapsed) if elapsed > 0 else 0
        print(f"\nSelesai: {dl.dest_path}")
        print(f"Waktu  : {human_duration(elapsed)}  (rata-rata {human_speed(avg)})")
        rc = 0
    else:
        print(f"\n{dl.status.value.upper()}: {dl.error or '-'}")
        rc = 1

    manager.shutdown(wait=False)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
