"""Unduhan video/audio lewat yt-dlp, dibungkus agar tampak sama seperti
`Download` biasa di mata manager dan GUI.

Stream (HLS/DASH) tidak bisa dipotong dengan HTTP Range seperti berkas biasa,
jadi yt-dlp yang menangani pengambilan dan penggabungan fragmen. Percepatan
tetap didapat lewat `concurrent_fragment_downloads` (banyak fragmen sekaligus).
"""

from __future__ import annotations

import os
import shutil
import threading
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .downloader import Progress, Status, TERMINAL
from .utils import human_bytes, sanitize_filename

_URL_HINTS = (
    "youtube.com", "youtu.be", "vimeo.com", "dailymotion.com", "twitch.tv",
    "tiktok.com", "instagram.com", "facebook.com", "fb.watch", "twitter.com",
    "x.com", "soundcloud.com", "bilibili.com", "streamable.com", "reddit.com",
)


def looks_like_media(url: str) -> bool:
    """Tebakan cepat apakah URL adalah halaman video/stream, bukan berkas."""
    low = url.lower()
    if any(host in low for host in _URL_HINTS):
        return True
    # Playlist HLS/DASH langsung.
    return low.split("?")[0].endswith((".m3u8", ".mpd"))


def has_playlist_hint(url: str) -> bool:
    """Apakah URL mengandung parameter/path playlist (mis. YouTube `list=` atau `/playlist`)."""
    try:
        parts = urllib.parse.urlsplit((url or "").strip())
    except ValueError:
        return False
    path_low = parts.path.lower()
    if "/playlist" in path_low or "/sets/" in path_low:
        return True
    qs = urllib.parse.parse_qs(parts.query)
    return bool(qs.get("list"))


def is_pure_playlist_url(url: str) -> bool:
    """Apakah URL adalah halaman daftar playlist murni (bukan 1 video `watch?v=...`)."""
    try:
        parts = urllib.parse.urlsplit((url or "").strip())
    except ValueError:
        return False
    path_low = parts.path.lower().rstrip("/")
    if path_low.endswith("/playlist") or "/sets/" in path_low:
        return True
    qs = urllib.parse.parse_qs(parts.query)
    return bool(qs.get("list")) and not bool(qs.get("v"))


_CACHED_FFMPEG: str | None = None


def ffmpeg_path() -> str | None:
    """Cari lokasi binary ffmpeg: PATH sistem, folder bin/ lokal, atau paket imageio-ffmpeg."""
    global _CACHED_FFMPEG
    if _CACHED_FFMPEG and Path(_CACHED_FFMPEG).exists():
        return _CACHED_FFMPEG

    sys_ff = shutil.which("ffmpeg")
    if sys_ff:
        _CACHED_FFMPEG = sys_ff
        return sys_ff

    local_bin = (
        Path(__file__).resolve().parents[2]
        / "bin"
        / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    )
    if local_bin.exists():
        _CACHED_FFMPEG = str(local_bin)
        return _CACHED_FFMPEG

    try:
        import imageio_ffmpeg  # type: ignore[import-not-found]

        bundled = imageio_ffmpeg.get_ffmpeg_exe()
        if bundled and Path(bundled).exists():
            _CACHED_FFMPEG = str(bundled)
            return _CACHED_FFMPEG
    except Exception:  # noqa: BLE001
        pass

    return None


def has_ffmpeg() -> bool:
    """Apakah ffmpeg tersedia (baik di PATH maupun bawaan imageio-ffmpeg)."""
    return ffmpeg_path() is not None


def detect_js_runtimes() -> dict[str, dict]:
    """Deteksi runtime JS terpasang (deno/node/bun) agar yt-dlp 2026+ bisa
    memecahkan tantangan JS YouTube secara otomatis."""
    runtimes: dict[str, dict] = {}
    for name in ("deno", "node", "bun"):
        found = shutil.which(name)
        if found:
            runtimes[name] = {"path": found}
    return runtimes


def _is_youtube(url: str) -> bool:
    low = (url or "").lower()
    return "youtube.com" in low or "youtu.be" in low


def default_media_options(*, audio_only: bool = False) -> list[MediaFormatOption]:
    """Pilihan preset kualitas cadangan bila ekstraksi daftar format server gagal/timeout."""
    ff = has_ffmpeg()
    if audio_only:
        if ff:
            return [
                MediaFormatOption("Audio Terbaik — MP3 192 kbps", "ba/b", audio_only=True, ext="mp3"),
                MediaFormatOption("Audio M4A Asli", "ba[ext=m4a]/ba/b", audio_only=True, ext="m4a"),
                MediaFormatOption("Audio WEBM / OPUS", "ba[ext=webm]/ba/b", audio_only=True, ext="webm"),
            ]
        return [
            MediaFormatOption("Audio Terbaik (M4A)", "ba[ext=m4a]/ba/b", audio_only=True, ext="m4a"),
            MediaFormatOption("Audio WEBM / OPUS", "ba[ext=webm]/ba/b", audio_only=True, ext="webm"),
            MediaFormatOption("Audio Terbaik Lainnya", "ba/b", audio_only=True, ext="m4a"),
        ]
    if ff:
        return [
            MediaFormatOption("Video Terbaik Otomatis (MP4)", "bv*+ba/b", ext="mp4"),
            MediaFormatOption("Video Maks 1080p MP4", "bv*[height<=1080]+ba/b[height<=1080]/b", height=1080, ext="mp4"),
            MediaFormatOption("Video Maks 720p MP4", "bv*[height<=720]+ba/b[height<=720]/b", height=720, ext="mp4"),
            MediaFormatOption("Video Maks 480p MP4", "bv*[height<=480]+ba/b[height<=480]/b", height=480, ext="mp4"),
            MediaFormatOption("Video Maks 360p MP4", "bv*[height<=360]+ba/b[height<=360]/b", height=360, ext="mp4"),
        ]
    return [
        MediaFormatOption("Video Terbaik Otomatis (MP4)", "b[ext=mp4]/b", ext="mp4"),
        MediaFormatOption("Video Maks 720p MP4", "b[height<=720][ext=mp4]/b[height<=720]/b", height=720, ext="mp4"),
        MediaFormatOption("Video Maks 480p MP4", "b[height<=480][ext=mp4]/b[height<=480]/b", height=480, ext="mp4"),
        MediaFormatOption("Video Maks 360p MP4", "b[height<=360][ext=mp4]/b[height<=360]/b", height=360, ext="mp4"),
    ]


@dataclass(slots=True)
class MediaFormatOption:
    label: str
    format_spec: str
    audio_only: bool = False
    size: int | None = None
    height: int = 0
    ext: str = ""


@dataclass(slots=True)
class MediaInfo:
    title: str
    duration: float | None = None
    video_options: list[MediaFormatOption] = field(default_factory=list)
    audio_options: list[MediaFormatOption] = field(default_factory=list)
    needs_ffmpeg_for_hd: bool = False


def _estimate_fmt_size(fmt: dict, duration: float | None) -> int | None:
    for key in ("filesize", "filesize_approx"):
        val = fmt.get(key)
        if isinstance(val, (int, float)) and val > 0:
            return int(val)
    tbr = fmt.get("tbr") or fmt.get("abr") or fmt.get("vbr")
    if isinstance(tbr, (int, float)) and tbr > 0 and duration and duration > 0:
        return int(tbr * 1000.0 / 8.0 * duration)
    return None


def _size_suffix(size: int | None, exact: bool = False) -> str:
    if not size or size <= 0:
        return ""
    prefix = "" if exact else "~"
    return f" ({prefix}{human_bytes(size)})"


def parse_media_info(
    info: dict, *, ffmpeg_available: bool | None = None
) -> MediaInfo:
    """Ubah metadata mentah yt-dlp menjadi daftar pilihan kualitas Video & Audio yang rapi."""
    ff = has_ffmpeg() if ffmpeg_available is None else ffmpeg_available
    title = str(info.get("title") or "").strip() or "Video"
    raw_dur = info.get("duration")
    duration = float(raw_dur) if isinstance(raw_dur, (int, float)) and raw_dur > 0 else None
    formats = info.get("formats") or []

    # ---- 1. Kumpulkan kandidat audio ----
    audio_fmts: list[tuple[float, dict, int | None]] = []
    for f in formats:
        if not isinstance(f, dict) or not f.get("format_id"):
            continue
        vcodec = str(f.get("vcodec") or "none").lower()
        acodec = str(f.get("acodec") or "none").lower()
        if vcodec == "none" and acodec != "none":
            abr = float(f.get("abr") or f.get("tbr") or 0.0)
            sz = _estimate_fmt_size(f, duration)
            audio_fmts.append((abr, f, sz))
    audio_fmts.sort(key=lambda item: (item[0], item[2] or 0), reverse=True)

    best_audio_fmt = audio_fmts[0][1] if audio_fmts else None
    best_audio_size = audio_fmts[0][2] if audio_fmts else None
    m4a_pair = next(
        (item for item in audio_fmts if str(item[1].get("ext", "")).lower() == "m4a"),
        audio_fmts[0] if audio_fmts else None,
    )
    mp4_audio_fmt = m4a_pair[1] if m4a_pair else best_audio_fmt
    mp4_audio_size = m4a_pair[2] if m4a_pair else best_audio_size

    audio_options: list[MediaFormatOption] = []
    if ff:
        mp3_est = int(192 * 1000 / 8 * duration) if duration else best_audio_size
        audio_options.append(
            MediaFormatOption(
                label=f"Audio Terbaik — MP3 192 kbps{_size_suffix(mp3_est)}",
                format_spec="ba/b",
                audio_only=True,
                size=mp3_est,
                ext="mp3",
            )
        )
    else:
        # Utamakan M4A bila tersedia agar langsung bisa diputar di Windows
        m4a_match = next(
            (item for item in audio_fmts if str(item[1].get("ext", "")).lower() == "m4a"),
            audio_fmts[0] if audio_fmts else None,
        )
        m4a_sz = m4a_match[2] if m4a_match else None
        m4a_ext = str(m4a_match[1].get("ext", "m4a")).lower() if m4a_match else "m4a"
        audio_options.append(
            MediaFormatOption(
                label=f"Audio Terbaik ({m4a_ext.upper()}){_size_suffix(m4a_sz)}",
                format_spec="ba[ext=m4a]/ba/b",
                audio_only=True,
                size=m4a_sz,
                ext=m4a_ext,
            )
        )

    seen_audio_keys: set[tuple[str, int]] = set()
    for abr, f, sz in audio_fmts:
        ext = str(f.get("ext") or "audio").lower()
        rounded_abr = int(round(abr / 16.0) * 16) if abr > 0 else 0
        key = (ext, rounded_abr)
        if key in seen_audio_keys:
            continue
        seen_audio_keys.add(key)
        bitrate_txt = f" {int(round(abr))} kbps" if abr > 0 else ""
        exact = bool(f.get("filesize"))
        audio_options.append(
            MediaFormatOption(
                label=f"Audio {ext.upper()}{bitrate_txt}{_size_suffix(sz, exact=exact)}",
                format_spec=str(f["format_id"]),
                audio_only=True,
                size=sz,
                ext=ext,
            )
        )
        if len(audio_options) >= 6:
            break

    # ---- 2. Kumpulkan kandidat video per resolusi (height) ----
    combined_by_h: dict[int, tuple[int, float, dict, int | None]] = {}
    vonly_by_h: dict[int, tuple[int, float, dict, int | None]] = {}

    for f in formats:
        if not isinstance(f, dict) or not f.get("format_id"):
            continue
        vcodec = str(f.get("vcodec") or "none").lower()
        acodec = str(f.get("acodec") or "none").lower()
        if vcodec == "none":
            continue
        height = int(f.get("height") or 0)
        if height <= 0:
            continue
        ext = str(f.get("ext") or "mp4").lower()
        prefer_mp4 = 1 if ext == "mp4" else 0
        tbr = float(f.get("tbr") or f.get("vbr") or 0.0)
        sz = _estimate_fmt_size(f, duration)
        cand = (prefer_mp4, tbr, f, sz)
        if acodec != "none":
            prev = combined_by_h.get(height)
            if prev is None or (cand[0], cand[1]) > (prev[0], prev[1]):
                combined_by_h[height] = cand
        else:
            prev = vonly_by_h.get(height)
            if prev is None or (cand[0], cand[1]) > (prev[0], prev[1]):
                vonly_by_h[height] = cand

    needs_ffmpeg_for_hd = (not ff) and any(
        h >= 720 and h not in combined_by_h for h in vonly_by_h
    )

    video_options: list[MediaFormatOption] = []
    if ff:
        all_heights = sorted(set(combined_by_h) | set(vonly_by_h), reverse=True)
        for h in all_heights:
            if h in vonly_by_h and mp4_audio_fmt is not None:
                _, _, vf, vsz = vonly_by_h[h]
                fid = (
                    f"{vf['format_id']}+{mp4_audio_fmt['format_id']}/"
                    f"bv*[height<={h}]+ba[ext=m4a]/bv*[height<={h}]+ba/b[height<={h}]"
                )
                total_sz = (vsz + (mp4_audio_size or 0)) if vsz else None
                exact = bool(vf.get("filesize") and mp4_audio_fmt.get("filesize"))
                ext = "mp4"
                fps = int(vf.get("fps") or 0)
            elif h in combined_by_h:
                _, _, cf, csz = combined_by_h[h]
                fid = str(cf["format_id"])
                total_sz = csz
                exact = bool(cf.get("filesize"))
                ext = str(cf.get("ext") or "mp4").lower()
                fps = int(cf.get("fps") or 0)
            else:
                continue
            fps_txt = f" {fps}fps" if fps >= 50 else ""
            video_options.append(
                MediaFormatOption(
                    label=f"Video {h}p{fps_txt} {ext.upper()}{_size_suffix(total_sz, exact=exact)}",
                    format_spec=fid,
                    audio_only=False,
                    size=total_sz,
                    height=h,
                    ext=ext,
                )
            )
    else:
        for h in sorted(combined_by_h, reverse=True):
            _, _, cf, csz = combined_by_h[h]
            ext = str(cf.get("ext") or "mp4").lower()
            exact = bool(cf.get("filesize"))
            fps = int(cf.get("fps") or 0)
            fps_txt = f" {fps}fps" if fps >= 50 else ""
            video_options.append(
                MediaFormatOption(
                    label=f"Video {h}p{fps_txt} {ext.upper()}{_size_suffix(csz, exact=exact)}",
                    format_spec=str(cf["format_id"]),
                    audio_only=False,
                    size=csz,
                    height=h,
                    ext=ext,
                )
            )

    if not video_options:
        best_sz = _estimate_fmt_size(info, duration)
        ext = str(info.get("ext") or "mp4").lower()
        video_options.append(
            MediaFormatOption(
                label=f"Video Terbaik Otomatis ({ext.upper()}){_size_suffix(best_sz)}",
                format_spec="bv*+ba/b" if ff else "b[ext=mp4]/b",
                audio_only=False,
                size=best_sz,
                ext=ext,
            )
        )

    return MediaInfo(
        title=title,
        duration=duration,
        video_options=video_options,
        audio_options=audio_options,
        needs_ffmpeg_for_hd=needs_ffmpeg_for_hd,
    )


class _SilentLogger:
    def debug(self, _msg: str) -> None:
        pass

    def warning(self, _msg: str) -> None:
        pass

    def error(self, _msg: str) -> None:
        pass


def probe_media(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    referer: str = "",
    verify_tls: bool = True,
) -> MediaInfo:
    """Ambil judul, durasi, dan daftar pilihan kualitas/ukuran video & audio via yt-dlp."""
    import yt_dlp

    base_opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "socket_timeout": 15,
        "nocheckcertificate": not verify_tls,
        "logger": _SilentLogger(),
    }
    js_rt = detect_js_runtimes()
    if js_rt:
        base_opts["js_runtimes"] = js_rt
    ff_loc = ffmpeg_path()
    if ff_loc:
        base_opts["ffmpeg_location"] = ff_loc

    # Di YouTube, menyuntikkan Cookie/User-Agent browser mentah ke http_headers
    # justru dapat merusak klien InnerTube yt-dlp; gunakan hanya untuk situs non-YouTube.
    attempts: list[dict] = []
    if (referer or headers) and not _is_youtube(url):
        with_hdr = dict(base_opts)
        http_headers = dict(headers or {})
        if referer:
            http_headers["Referer"] = referer
        with_hdr["http_headers"] = http_headers
        attempts.append(with_hdr)
    attempts.append(base_opts)

    last_exc: Exception | None = None
    for opts in attempts:
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
            if isinstance(info, dict):
                return parse_media_info(info)
        except Exception as exc:  # noqa: BLE001
            last_exc = exc

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("Metadata media tidak ditemukan.")


@dataclass(slots=True)
class PlaylistEntry:
    index: int
    title: str
    url: str
    duration: float | None = None


@dataclass(slots=True)
class PlaylistInfo:
    title: str
    entries: list[PlaylistEntry] = field(default_factory=list)


def parse_playlist_info(info: dict, *, source_url: str = "") -> PlaylistInfo:
    """Ubah hasil `extract_flat` yt-dlp menjadi daftar item playlist yang bersih."""
    title = str(info.get("title") or "Playlist").strip() or "Playlist"
    raw_entries = info.get("entries") or []
    is_yt = _is_youtube(source_url or str(info.get("webpage_url") or ""))
    entries: list[PlaylistEntry] = []
    idx = 1
    for item in raw_entries:
        if not isinstance(item, dict):
            continue
        item_title = str(item.get("title") or "").strip()
        if item_title in ("[Deleted video]", "[Private video]"):
            continue
        url = str(item.get("url") or item.get("webpage_url") or "").strip()
        vid_id = str(item.get("id") or "").strip()
        if url and not url.lower().startswith(("http://", "https://")):
            if is_yt and vid_id:
                url = f"https://www.youtube.com/watch?v={vid_id}"
            else:
                url = ""
        if not url and is_yt and vid_id:
            url = f"https://www.youtube.com/watch?v={vid_id}"
        if not url.lower().startswith(("http://", "https://")):
            continue
        raw_dur = item.get("duration")
        dur = float(raw_dur) if isinstance(raw_dur, (int, float)) and raw_dur > 0 else None
        entries.append(
            PlaylistEntry(
                index=idx,
                title=item_title or f"Item #{idx}",
                url=url,
                duration=dur,
            )
        )
        idx += 1
    return PlaylistInfo(title=title, entries=entries)


def probe_playlist(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    referer: str = "",
    verify_tls: bool = True,
    max_items: int = 200,
) -> PlaylistInfo:
    """Ambil daftar video/lagu dari URL playlist secara cepat (`extract_flat`)."""
    import yt_dlp

    # Bila URL berupa `watch?v=X&list=PL...` di YouTube, arahkan ke `/playlist?list=PL...`
    # agar yt-dlp mengambil seluruh isi playlist, bukan hanya 1 video.
    target_url = url.strip()
    if _is_youtube(target_url):
        parts = urllib.parse.urlsplit(target_url)
        qs = urllib.parse.parse_qs(parts.query)
        if qs.get("list") and "/playlist" not in parts.path.lower():
            list_id = qs["list"][0]
            target_url = f"https://www.youtube.com/playlist?list={list_id}"

    opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "noplaylist": False,
        "playlistend": max(1, int(max_items)),
        "skip_download": True,
        "socket_timeout": 15,
        "nocheckcertificate": not verify_tls,
        "logger": _SilentLogger(),
    }
    js_rt = detect_js_runtimes()
    if js_rt:
        opts["js_runtimes"] = js_rt
    if (referer or headers) and not _is_youtube(target_url):
        http_headers = dict(headers or {})
        if referer:
            http_headers["Referer"] = referer
        opts["http_headers"] = http_headers

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(target_url, download=False)
    if not isinstance(info, dict):
        raise RuntimeError("Playlist tidak ditemukan.")
    parsed = parse_playlist_info(info, source_url=target_url)
    if not parsed.entries:
        raise RuntimeError("Tidak ada item video/audio publik di playlist ini.")
    return parsed


@dataclass(slots=True)
class MediaConfig:
    url: str
    dest_dir: Path
    connections: int = 8
    format: str = "bv*+ba/b"          # video+audio terbaik, atau gabungan
    audio_only: bool = False
    headers: dict[str, str] = field(default_factory=dict)
    referer: str = ""
    max_speed_bps: int = 0
    verify_tls: bool = True


class _Abort(Exception):
    """Dilempar dari progress hook untuk menghentikan yt-dlp."""


class MediaDownload:
    """Antarmuka sama seperti core.Download, tapi mesinnya yt-dlp."""

    def __init__(
        self,
        config: MediaConfig,
        on_change: Callable[["MediaDownload"], None] | None = None,
        did: str = "",
    ) -> None:
        self.id = did or f"media-{id(self):x}"
        self.config = config
        self._on_change = on_change

        self._status = Status.QUEUED
        self._error = ""
        self._filename = "(video)"
        self._dest: Path | None = None
        self._size: int | None = None
        self._downloaded = 0
        self._speed = 0.0
        self._eta: float | None = None
        self._fragments = 0

        self._stop = threading.Event()
        self._pause_requested = False
        self._cancel_requested = False
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()

    # ---- properti baca ---------------------------------------------------

    @property
    def status(self) -> Status:
        return self._status

    @property
    def filename(self) -> str:
        return self._filename

    @property
    def dest_path(self) -> Path | None:
        return self._dest

    @property
    def size(self) -> int | None:
        return self._size

    @property
    def error(self) -> str:
        return self._error

    @property
    def resumable(self) -> bool:
        return True

    def segments_snapshot(self) -> list:
        return []

    def downloaded(self) -> int:
        return self._downloaded

    def percent(self) -> float | None:
        if not self._size:
            return None
        return min(100.0, self._downloaded * 100.0 / self._size)

    def progress(self) -> Progress:
        return Progress(
            status=self._status,
            downloaded=self._downloaded,
            total=self._size,
            speed=self._speed if self._status == Status.DOWNLOADING else 0.0,
            connections=self._fragments if self._status == Status.DOWNLOADING else 0,
            eta=self._eta if self._status == Status.DOWNLOADING else None,
            error=self._error,
        )

    # ---- kontrol ---------------------------------------------------------

    def enqueue(self) -> None:
        with self._lock:
            if self._status in (Status.DOWNLOADING, Status.PROBING, Status.COMPLETED):
                return
            self._error = ""
            self._set_status(Status.QUEUED)

    def start(self, *, only_if_queued: bool = False) -> None:
        with self._lock:
            if only_if_queued and self._status != Status.QUEUED:
                return
            if self._status in (Status.DOWNLOADING, Status.PROBING, Status.COMPLETED):
                return
            self._stop.clear()
            self._pause_requested = False
            self._cancel_requested = False
            self._error = ""
            self._set_status(Status.PROBING)
            self._thread = threading.Thread(
                target=self._run, name=f"{self.id}-yt", daemon=True
            )
            self._thread.start()

    def pause(self) -> None:
        with self._lock:
            if self._status == Status.QUEUED:
                self._set_status(Status.PAUSED)
                return
            if self._status in (Status.DOWNLOADING, Status.PROBING):
                self._pause_requested = True
                self._stop.set()

    def update_url(
        self,
        new_url: str,
        *,
        referer: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        clean = new_url.strip()
        if not clean.lower().startswith(("http://", "https://")):
            raise ValueError("URL baru harus diawali http:// atau https://")
        with self._lock:
            if self._status in (Status.DOWNLOADING, Status.PROBING):
                raise RuntimeError("Jeda unduhan terlebih dahulu sebelum mengganti URL.")
            if self._status == Status.COMPLETED:
                raise RuntimeError("Unduhan sudah selesai.")
            self.config.url = clean
            if referer is not None and referer.strip():
                self.config.referer = referer.strip()
            if headers:
                self.config.headers.update(headers)
            self._error = ""

    def cancel(self) -> None:
        with self._lock:
            if self._status == Status.COMPLETED:
                return
            if self._status in (
                Status.QUEUED,
                Status.PAUSED,
                Status.ERROR,
                Status.CANCELED,
            ):
                self._cleanup_partial()
                self._set_status(Status.CANCELED)
                return
            self._cancel_requested = True
            self._stop.set()

    def restore_state(
        self,
        *,
        status: Status,
        filename: str = "",
        dest_path: Path | None = None,
        size: int | None = None,
        downloaded: int = 0,
        error: str = "",
    ) -> None:
        with self._lock:
            if filename:
                self._filename = filename
            self._dest = dest_path
            if dest_path is not None and not filename:
                self._filename = dest_path.name
            self._size = size
            self._downloaded = max(0, int(downloaded))
            self._error = error
            self._status = status

    def wait(self, timeout: float | None = None) -> None:
        t = self._thread
        if t is not None:
            t.join(timeout)

    # ---- inti ------------------------------------------------------------

    def _run(self) -> None:
        try:
            import yt_dlp
        except ImportError:
            self._fail("yt-dlp belum terpasang (pip install yt-dlp)")
            return

        cfg = self.config
        cfg.dest_dir.mkdir(parents=True, exist_ok=True)

        opts: dict = {
            "outtmpl": str(cfg.dest_dir / "%(title)s.%(ext)s"),
            "continuedl": True,                 # lanjutkan fragmen yang ada
            "concurrent_fragment_downloads": max(1, cfg.connections),
            "buffersize": 256 * 1024,           # buffer baca socket 256 KB
            "http_chunk_size": 10 * 1024 * 1024,  # 10 MB Range chunk (anti-throttling YouTube)
            "noprogress": True,
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "retries": 10,
            "fragment_retries": 10,
            "progress_hooks": [self._hook],
            "postprocessor_hooks": [self._postprocessor_hook],
            "restrictfilenames": False,
            "windowsfilenames": True,
            "overwrites": False,
            "nocheckcertificate": not cfg.verify_tls,
        }
        js_rt = detect_js_runtimes()
        if js_rt:
            opts["js_runtimes"] = js_rt
        ff_loc = ffmpeg_path()
        if ff_loc:
            opts["ffmpeg_location"] = ff_loc
        has_ff = ff_loc is not None
        if cfg.max_speed_bps > 0:
            opts["ratelimit"] = cfg.max_speed_bps
        if cfg.audio_only:
            custom_audio_fmt = cfg.format and cfg.format != "bv*+ba/b"
            if has_ff and (not custom_audio_fmt or cfg.format == "ba/b"):
                opts["format"] = "ba/b"
                opts["postprocessors"] = [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": "192",
                    }
                ]
            elif custom_audio_fmt:
                opts["format"] = cfg.format
            else:
                # Tanpa ffmpeg, utamakan .m4a agar mudah diputar di Windows,
                # lalu fallback ke stream audio terbaik lainnya (.webm/.opus).
                opts["format"] = "ba[ext=m4a]/ba/b"
        elif cfg.format == "bv*+ba/b" and not has_ff:
            # Tanpa ffmpeg, yt-dlp tidak bisa menggabung video+audio terpisah;
            # pilih stream tunggal terbaik agar unduhan tetap berhasil.
            opts["format"] = "b[ext=mp4]/b"
        else:
            opts["format"] = cfg.format
            if has_ff:
                opts["merge_output_format"] = "mp4"
        if (cfg.referer or cfg.headers) and not _is_youtube(cfg.url):
            http_headers = dict(cfg.headers)
            if cfg.referer:
                http_headers["Referer"] = cfg.referer
            opts["http_headers"] = http_headers

        self._set_status(Status.DOWNLOADING)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([cfg.url])
        except _Abort:
            self._finish_stop()
            return
        except Exception as exc:  # noqa: BLE001 - laporkan ke pengguna
            msg = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
            if self._stop.is_set():
                self._finish_stop()
            else:
                self._fail(msg)
            return

        if self._stop.is_set():
            self._finish_stop()
        else:
            self._set_status(Status.COMPLETED)
            self._emit()

    def _hook(self, data: dict) -> None:
        if self._stop.is_set():
            raise _Abort()
        status = data.get("status")
        if status == "downloading":
            self._downloaded = int(
                data.get("downloaded_bytes") or self._downloaded
            )
            total = data.get("total_bytes") or data.get("total_bytes_estimate")
            if total:
                self._size = int(total)
            self._speed = float(data.get("speed") or 0.0)
            eta = data.get("eta")
            self._eta = float(eta) if eta is not None else None
            frags = data.get("fragment_count")
            if frags:
                self._fragments = min(self.config.connections, int(frags))
            else:
                self._fragments = self.config.connections
            name = data.get("filename") or data.get("info_dict", {}).get("filename")
            if name:
                self._filename = Path(name).name
                self._dest = Path(name)
            self._emit()
        elif status == "finished":
            name = data.get("filename")
            if name:
                self._filename = Path(name).name
                self._dest = Path(name)
            self._emit()

    def _postprocessor_hook(self, data: dict) -> None:
        if data.get("status") == "finished":
            info = data.get("info_dict") or {}
            filepath = info.get("filepath") or info.get("_filename")
            if filepath:
                self._dest = Path(filepath)
                self._filename = self._dest.name
                self._emit()

    # ---- status ----------------------------------------------------------

    def _finish_stop(self) -> None:
        self._speed = 0.0
        if self._cancel_requested:
            self._cleanup_partial()
            self._set_status(Status.CANCELED)
        else:
            self._set_status(Status.PAUSED)

    def _cleanup_partial(self) -> None:
        if self._dest is None:
            return
        for suffix in (".part", ".ytdl"):
            candidate = self._dest.with_name(self._dest.name + suffix)
            try:
                candidate.unlink()
            except OSError:
                pass

    def _fail(self, message: str) -> None:
        with self._lock:
            self._error = message
        self._speed = 0.0
        self._set_status(Status.ERROR)

    def _set_status(self, status: Status) -> None:
        with self._lock:
            if self._status == status:
                return
            self._status = status
        self._emit()

    def _emit(self) -> None:
        if self._on_change is not None:
            try:
                self._on_change(self)
            except Exception:  # noqa: BLE001
                pass
