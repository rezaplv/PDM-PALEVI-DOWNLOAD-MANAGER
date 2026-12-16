"""Pengelola antrean: batasi jumlah unduhan serentak dan laju total."""

from __future__ import annotations

import itertools
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .downloader import Download, DownloadConfig, Status, TERMINAL
from .media import MediaConfig, MediaDownload
from .probe import DEFAULT_USER_AGENT
from .throttle import RateLimiter
from .utils import categorize

ManagerListener = Callable[[Download], None]


@dataclass(slots=True)
class ManagerConfig:
    dest_dir: Path
    max_concurrent: int = 3
    connections_per_download: int = 8
    max_speed_bps: int = 0            # 0 = tanpa batas
    organize_by_category: bool = True
    user_agent: str = ""
    verify_tls: bool = True

    def dir_for(self, filename: str) -> Path:
        if self.organize_by_category:
            return self.dest_dir / categorize(filename)
        return self.dest_dir


class DownloadManager:
    """Menyusun unduhan ke dalam antrean dan menjaga batas yang ditetapkan.

    Scheduler jalan di satu thread sendiri. Pemanggil cukup add/pause/resume;
    kapan sebuah unduhan benar-benar mulai diputuskan oleh scheduler sesuai
    slot yang tersedia.
    """

    def __init__(self, config: ManagerConfig) -> None:
        self.config = config
        self._limiter = RateLimiter(config.max_speed_bps)
        self._downloads: dict[str, Download] = {}
        self._order: list[str] = []
        self._queued: set[str] = set()          # ingin jalan, menunggu slot
        self._ids = itertools.count(1)
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._shutdown = False
        self._listeners: list[ManagerListener] = []

        self._scheduler = threading.Thread(
            target=self._schedule_loop, name="tdl-scheduler", daemon=True
        )
        self._scheduler.start()

    # ---- langganan event -------------------------------------------------

    def add_listener(self, fn: ManagerListener) -> None:
        with self._lock:
            self._listeners.append(fn)

    def _notify(self, dl: Download) -> None:
        self._wake.set()  # status berubah bisa membebaskan slot
        for fn in list(self._listeners):
            try:
                fn(dl)
            except Exception:  # noqa: BLE001
                pass

    # ---- API publik ------------------------------------------------------

    def add(
        self,
        url: str,
        *,
        filename: str = "",
        dest_dir: Path | None = None,
        headers: dict[str, str] | None = None,
        referer: str = "",
        connections: int | None = None,
        start: bool = True,
    ) -> Download:
        cfg = DownloadConfig(
            url=url.strip(),
            dest_dir=dest_dir or self.config.dir_for(filename or url),
            filename=filename,
            connections=connections or self.config.connections_per_download,
            headers=dict(headers or {}),
            referer=referer,
            user_agent=self.config.user_agent or DEFAULT_USER_AGENT,
            verify_tls=self.config.verify_tls,
            dir_resolver=None if dest_dir is not None else self.config.dir_for,
        )
        did = f"dl{next(self._ids)}"
        dl = Download(cfg, limiter=self._limiter, on_change=self._notify, did=did)
        if not start:
            dl.pause()
        with self._lock:
            self._downloads[did] = dl
            self._order.append(did)
            if start:
                self._queued.add(did)
        self._notify(dl)
        self._wake.set()
        return dl

    def add_media(
        self,
        url: str,
        *,
        audio_only: bool = False,
        format_spec: str = "",
        dest_dir: Path | None = None,
        headers: dict[str, str] | None = None,
        referer: str = "",
        connections: int | None = None,
        start: bool = True,
    ) -> MediaDownload:
        """Tambah unduhan video/audio yang ditangani yt-dlp."""
        subdir = "Musik" if audio_only else "Video"
        resolved_dir = dest_dir or (
            self.config.dest_dir / subdir
            if self.config.organize_by_category
            else self.config.dest_dir
        )
        cfg = MediaConfig(
            url=url.strip(),
            dest_dir=resolved_dir,
            connections=connections or self.config.connections_per_download,
            format=format_spec or "bv*+ba/b",
            audio_only=audio_only,
            headers=dict(headers or {}),
            referer=referer,
            max_speed_bps=self.config.max_speed_bps,
            verify_tls=self.config.verify_tls,
        )
        did = f"md{next(self._ids)}"
        dl = MediaDownload(cfg, on_change=self._notify, did=did)
        if not start:
            dl.pause()
        with self._lock:
            self._downloads[did] = dl
            self._order.append(did)
            if start:
                self._queued.add(did)
        self._notify(dl)
        self._wake.set()
        return dl

    def restore_http(
        self,
        *,
        url: str,
        status: Status,
        filename: str = "",
        dest_dir: Path | None = None,
        dest_path: Path | None = None,
        size: int | None = None,
        downloaded: int = 0,
        referer: str = "",
        headers: dict[str, str] | None = None,
        connections: int | None = None,
        error: str = "",
    ) -> Download:
        """Muat kembali entri unduhan HTTP dari sesi sebelumnya tanpa memulainya."""
        cfg = DownloadConfig(
            url=url.strip(),
            dest_dir=dest_dir or self.config.dir_for(filename or url),
            filename=filename,
            connections=connections or self.config.connections_per_download,
            headers=dict(headers or {}),
            referer=referer,
            user_agent=self.config.user_agent or DEFAULT_USER_AGENT,
            verify_tls=self.config.verify_tls,
            dir_resolver=self.config.dir_for if dest_dir is None else None,
        )
        did = f"dl{next(self._ids)}"
        dl = Download(cfg, limiter=self._limiter, on_change=self._notify, did=did)
        dl.restore_state(
            status=status,
            dest_path=dest_path,
            size=size,
            downloaded=downloaded,
            error=error,
        )
        with self._lock:
            self._downloads[did] = dl
            self._order.append(did)
        return dl

    def restore_media(
        self,
        *,
        url: str,
        status: Status,
        filename: str = "",
        dest_dir: Path | None = None,
        dest_path: Path | None = None,
        size: int | None = None,
        downloaded: int = 0,
        audio_only: bool = False,
        referer: str = "",
        headers: dict[str, str] | None = None,
        connections: int | None = None,
        error: str = "",
        format_spec: str = "",
    ) -> MediaDownload:
        """Muat kembali entri unduhan yt-dlp dari sesi sebelumnya tanpa memulainya."""
        subdir = "Musik" if audio_only else "Video"
        resolved_dir = dest_dir or (
            self.config.dest_dir / subdir
            if self.config.organize_by_category
            else self.config.dest_dir
        )
        cfg = MediaConfig(
            url=url.strip(),
            dest_dir=resolved_dir,
            connections=connections or self.config.connections_per_download,
            format=format_spec or "bv*+ba/b",
            audio_only=audio_only,
            headers=dict(headers or {}),
            referer=referer,
            max_speed_bps=self.config.max_speed_bps,
            verify_tls=self.config.verify_tls,
        )
        did = f"md{next(self._ids)}"
        dl = MediaDownload(cfg, on_change=self._notify, did=did)
        dl.restore_state(
            status=status,
            filename=filename,
            dest_path=dest_path,
            size=size,
            downloaded=downloaded,
            error=error,
        )
        with self._lock:
            self._downloads[did] = dl
            self._order.append(did)
        return dl

    def pause(self, did: str) -> None:
        with self._lock:
            self._queued.discard(did)
            dl = self._downloads.get(did)
        if dl is not None:
            dl.pause()
        self._wake.set()

    def resume(self, did: str) -> None:
        with self._lock:
            dl = self._downloads.get(did)
            if dl is None or dl.status in (
                Status.COMPLETED,
                Status.DOWNLOADING,
                Status.PROBING,
            ):
                return
            self._queued.add(did)
        dl.enqueue()
        self._wake.set()

    def cancel(self, did: str, remove: bool = False) -> None:
        with self._lock:
            self._queued.discard(did)
            dl = self._downloads.get(did)
            if remove and dl is not None:
                self._downloads.pop(did, None)
                if did in self._order:
                    self._order.remove(did)
        if dl is not None:
            dl.cancel()
        self._wake.set()

    def pause_all(self) -> None:
        with self._lock:
            ids = list(self._order)
        for did in ids:
            self.pause(did)

    def resume_all(self) -> None:
        with self._lock:
            ids = list(self._order)
        for did in ids:
            self.resume(did)

    def set_max_speed(self, bps: int) -> None:
        self._limiter.set_limit(bps)
        self.config.max_speed_bps = max(0, int(bps))

    def set_max_concurrent(self, n: int) -> None:
        self.config.max_concurrent = max(1, int(n))
        self._wake.set()

    def get(self, did: str) -> Download | None:
        with self._lock:
            return self._downloads.get(did)

    def all(self) -> list[Download]:
        with self._lock:
            return [self._downloads[d] for d in self._order if d in self._downloads]

    def active_count(self) -> int:
        with self._lock:
            return sum(
                1 for d in self._downloads.values()
                if d.status in (Status.DOWNLOADING, Status.PROBING)
            )

    def pending_count(self) -> int:
        """Jumlah unduhan yang sedang berjalan ATAU masih mengantre slot."""
        with self._lock:
            return sum(
                1
                for did, d in self._downloads.items()
                if did in self._queued
                or d.status in (Status.QUEUED, Status.PROBING, Status.DOWNLOADING)
            )

    def update_url(
        self,
        did: str,
        new_url: str,
        *,
        referer: str | None = None,
        headers: dict[str, str] | None = None,
        auto_resume: bool = True,
    ) -> None:
        """Ganti URL unduhan (otomatis jeda sejenak bila sedang aktif) lalu lanjutkan."""
        dl = self.get(did)
        if dl is None:
            raise KeyError(f"Unduhan tidak ditemukan: {did}")
        if dl.status in (Status.DOWNLOADING, Status.PROBING, Status.QUEUED):
            self.pause(did)
            dl.wait(timeout=4.0)
        dl.update_url(new_url, referer=referer, headers=headers)
        if auto_resume:
            self.resume(did)

    def shutdown(self, wait: bool = True, timeout: float = 10.0) -> None:
        with self._lock:
            self._shutdown = True
            downloads = list(self._downloads.values())
        self._wake.set()
        for dl in downloads:
            if dl.status in (Status.DOWNLOADING, Status.PROBING):
                dl.pause()
        if wait:
            for dl in downloads:
                dl.wait(timeout)
        self._scheduler.join(timeout)

    # ---- scheduler -------------------------------------------------------

    def _schedule_loop(self) -> None:
        while True:
            self._wake.wait(timeout=1.0)
            self._wake.clear()
            with self._lock:
                if self._shutdown:
                    return
                running = sum(
                    1 for d in self._downloads.values()
                    if d.status in (Status.DOWNLOADING, Status.PROBING)
                )
                free = max(0, self.config.max_concurrent - running)
                to_start: list[Download] = []
                for did in self._order:
                    if free <= 0:
                        break
                    if did not in self._queued:
                        continue
                    dl = self._downloads.get(did)
                    if dl is None:
                        self._queued.discard(did)
                        continue
                    if dl.status in (Status.DOWNLOADING, Status.PROBING):
                        self._queued.discard(did)
                        continue
                    if dl.status == Status.COMPLETED:
                        self._queued.discard(did)
                        continue
                    to_start.append(dl)
                    self._queued.discard(did)
                    free -= 1
            for dl in to_start:
                dl.start(only_if_queued=True)
