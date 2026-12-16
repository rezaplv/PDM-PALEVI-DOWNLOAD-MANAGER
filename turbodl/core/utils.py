"""Helper murni tanpa dependensi internal."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import threading
import unicodedata
import urllib.parse
from pathlib import Path
from typing import Callable

_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_WIN = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

CATEGORIES: dict[str, tuple[str, ...]] = {
    "Video": (
        ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v",
        ".mpg", ".mpeg", ".ts", ".m2ts", ".3gp", ".ogv",
    ),
    "Musik": (
        ".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a", ".wma", ".opus",
        ".aiff", ".mid",
    ),
    "Dokumen": (
        ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt",
        ".rtf", ".odt", ".ods", ".epub", ".mobi", ".csv",
    ),
    "Arsip": (
        ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso", ".tgz",
        ".cab", ".zst",
    ),
    "Program": (".exe", ".msi", ".apk", ".dmg", ".deb", ".rpm", ".appx", ".bat"),
    "Gambar": (
        ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svg", ".ico",
        ".tiff", ".psd", ".heic", ".raw",
    ),
}

_EXT_TO_CATEGORY = {
    ext: name for name, exts in CATEGORIES.items() for ext in exts
}

#: Ekstensi berkas unduhan langsung yang layak ditangkap pemantau clipboard.
_CLIPBOARD_EXTS = (
    set(CATEGORIES["Video"])
    | set(CATEGORIES["Musik"])
    | set(CATEGORIES["Arsip"])
    | (set(CATEGORIES["Program"]) - {".bat"})
    | (set(CATEGORIES["Dokumen"]) - {".txt", ".csv"})
    | {".m3u8", ".mpd"}
)


def is_direct_download_url(text: str) -> bool:
    """Apakah teks clipboard berupa satu URL unduhan berkas langsung."""
    candidate = (text or "").strip()
    if not candidate or any(ch.isspace() for ch in candidate):
        return False
    try:
        parts = urllib.parse.urlsplit(candidate)
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return False
    ext = Path(parts.path).suffix.lower()
    return ext in _CLIPBOARD_EXTS


def categorize(filename: str) -> str:
    """Kategori folder berdasarkan ekstensi berkas (aman untuk URL maupun nama berkas berkarakter '#')."""
    raw = (filename or "").strip()
    if raw.lower().startswith(("http://", "https://")):
        raw = urllib.parse.urlsplit(raw).path
    ext = Path(raw).suffix.lower()
    return _EXT_TO_CATEGORY.get(ext, "Lainnya")


def sanitize_filename(name: str, fallback: str = "unduhan") -> str:
    """Bersihkan nama berkas agar aman dipakai di Windows maupun POSIX."""
    name = unicodedata.normalize("NFC", name or "").strip()
    # Bila pemanggil mengirim path lengkap (mis. C:\Users\...\file.zip atau /tmp/file.zip),
    # ambil nama berkasnya saja agar tidak berubah menjadi C__Users_..._file.zip.
    if re.match(r"^(?:[a-zA-Z]:[\\/]|[\\/])", name):
        name = re.split(r"[\\/]+", name.rstrip("\\/"))[-1]
    name = name.replace("\u202e", "")  # cegah spoofing lewat RTL override
    name = _INVALID_CHARS.sub("_", name)
    name = name.strip(" .")
    if not name:
        return fallback

    stem, dot, ext = name.partition(".")
    if stem.upper() in _RESERVED_WIN:
        name = f"_{stem}{dot}{ext}"

    # Sisakan ruang untuk sufiks " (12)" saat menghindari tabrakan nama.
    if len(name) > 180:
        base, suffix = os.path.splitext(name)
        name = base[: 180 - len(suffix)] + suffix
    return name


def unique_path(path: Path, *, avoid_part: bool = False) -> Path:
    """Kembalikan jalur yang belum dipakai, menambah ' (n)' bila perlu."""
    def _taken(p: Path) -> bool:
        if p.exists():
            return True
        if avoid_part and p.with_name(p.name + ".part").exists():
            return True
        return False

    if not _taken(path):
        return path
    base, ext = os.path.splitext(path.name)
    for i in range(1, 10000):
        candidate = path.with_name(f"{base} ({i}){ext}")
        if not _taken(candidate):
            return candidate
    raise FileExistsError(f"Tidak menemukan nama bebas untuk {path}")


def human_bytes(num: float | None, precision: int = 1) -> str:
    if num is None:
        return "-"
    num = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(num) < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{num:.0f} B"
            return f"{num:.{precision}f} {unit}"
        num /= 1024.0
    return f"{num:.{precision}f} TB"


def human_speed(bps: float | None) -> str:
    if not bps:
        return "-"
    return f"{human_bytes(bps)}/s"


def human_duration(seconds: float | None) -> str:
    if seconds is None or seconds < 0 or seconds == float("inf"):
        return "-"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}d"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60}d"
    if seconds < 86400:
        return f"{seconds // 3600}j {(seconds % 3600) // 60}m"
    return f"{seconds // 86400}h {(seconds % 86400) // 3600}j"


def parse_size(text: str) -> int:
    """Ubah '10MB', '512k', '1.5 GiB' menjadi jumlah byte."""
    match = re.fullmatch(
        r"\s*([\d.]+)\s*([kmgt]?)(i?b?)\s*", text or "", re.IGNORECASE
    )
    if not match:
        raise ValueError(f"Ukuran tidak dikenal: {text!r}")
    value = float(match.group(1))
    factor = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3, "t": 1024**4}[
        match.group(2).lower()
    ]
    return int(value * factor)


# ---- Cek Ruang Disk, Pola Batch URL, Checksum, & Penjadwal ---------------

_DISK_SAFETY_MARGIN = 32 * 1024 * 1024  # sisakan minimal 32 MB ruang napas OS
_BATCH_NUM_RE = re.compile(r"\[(\d{1,6})-(\d{1,6})\]")
_BATCH_ALPHA_RE = re.compile(r"\[([a-zA-Z])-([a-zA-Z])\]")


def free_disk_bytes(target_path: Path | str) -> int | None:
    """Kembalikan sisa ruang bebas (byte) pada drive tempat `target_path` berada."""
    try:
        cur = Path(target_path).expanduser()
        if not cur.is_absolute():
            cur = cur.resolve()
        while not cur.exists():
            parent = cur.parent
            if parent == cur:
                break
            cur = parent
        return int(shutil.disk_usage(cur).free)
    except (OSError, ValueError):
        return None


def check_disk_space(
    target_path: Path | str, required_bytes: int | None
) -> tuple[bool, int | None]:
    """Periksa apakah ruang disk cukup untuk `required_bytes` (+32 MB margin).

    Mengembalikan `(cukup, free_bytes)`. Bila `free_bytes` tak dapat dibaca atau
    `required_bytes` tidak diketahui, dianggap `True` agar tidak memblokir.
    """
    free = free_disk_bytes(target_path)
    if free is None or not required_bytes or required_bytes <= 0:
        return True, free
    return free >= (required_bytes + _DISK_SAFETY_MARGIN), free


def expand_batch_url(url_or_pattern: str, max_items: int = 500) -> list[str]:
    """Ekspansi pola batch ala IDM:
    - `https://contoh.com/part[01-05].rar` -> `part01.rar` .. `part05.rar`
    - `https://contoh.com/vol[a-d].zip`    -> `vola.zip` .. `vold.zip`
    """
    text = (url_or_pattern or "").strip()
    if not text:
        return []

    m_num = _BATCH_NUM_RE.search(text)
    if m_num:
        raw_a, raw_b = m_num.group(1), m_num.group(2)
        start, end = int(raw_a), int(raw_b)
        step = 1 if end >= start else -1
        count = abs(end - start) + 1
        if count > max_items:
            raise ValueError(
                f"Pola batch menghasilkan {count} URL (maksimal {max_items} sekaligus)."
            )
        width = len(raw_a) if (len(raw_a) > 1 and raw_a.startswith("0")) else 0
        prefix, suffix = text[: m_num.start()], text[m_num.end() :]
        return [
            f"{prefix}{str(i).zfill(width) if width else i}{suffix}"
            for i in range(start, end + step, step)
        ]

    m_alpha = _BATCH_ALPHA_RE.search(text)
    if m_alpha:
        ca, cb = m_alpha.group(1), m_alpha.group(2)
        if (ca.islower() and cb.islower()) or (ca.isupper() and cb.isupper()):
            oa, ob = ord(ca), ord(cb)
            step = 1 if ob >= oa else -1
            count = abs(ob - oa) + 1
            if count <= max_items:
                prefix, suffix = text[: m_alpha.start()], text[m_alpha.end() :]
                return [
                    f"{prefix}{chr(c)}{suffix}" for c in range(oa, ob + step, step)
                ]

    return [text]


def compute_file_hashes(
    path: Path,
    *,
    chunk_size: int = 1024 * 1024,
    on_progress: Callable[[int, int], None] | None = None,
    stop_event: threading.Event | None = None,
) -> tuple[str, str] | None:
    """Hitung `(md5_hex, sha256_hex)` sekaligus dalam 1 kali baca streaming.
    Mengembalikan `None` bila dibatalkan lewat `stop_event`."""
    total = path.stat().st_size
    md5 = hashlib.md5()
    sha256 = hashlib.sha256()
    processed = 0
    with open(path, "rb") as fh:
        while True:
            if stop_event is not None and stop_event.is_set():
                return None
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            md5.update(chunk)
            sha256.update(chunk)
            processed += len(chunk)
            if on_progress is not None:
                on_progress(processed, total)
    return md5.hexdigest(), sha256.hexdigest()


def check_schedule_transition(
    prev_hm: str,
    now_hm: str,
    *,
    start_enabled: bool,
    start_hm: str,
    stop_enabled: bool,
    stop_hm: str,
) -> str | None:
    """Deteksi pergantian menit `HH:MM` untuk memicu 'start' atau 'stop' antrean."""
    if not prev_hm or prev_hm == now_hm:
        return None
    if start_enabled and now_hm == start_hm:
        return "start"
    if stop_enabled and now_hm == stop_hm:
        return "stop"
    return None
