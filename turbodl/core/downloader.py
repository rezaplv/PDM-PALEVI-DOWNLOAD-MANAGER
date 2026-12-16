"""Satu unduhan: beberapa koneksi paralel menulis ke satu berkas, bisa
dijeda, dilanjutkan, dan dipulihkan setelah aplikasi ditutup."""

from __future__ import annotations

import enum
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import requests

from . import probe as probe_mod
from . import store
from .probe import RemoteInfo, build_headers
from .segments import MIN_SPLIT_SIZE, Segment, SegmentTable
from .throttle import RateLimiter, SpeedMeter
from .utils import sanitize_filename, unique_path

CHUNK = 128 * 1024              # 128 KB per pembacaan socket
WRITE_BUFFER_SIZE = 512 * 1024  # 512 KB buffer tulis per-worker (tanpa global lock)
WRITE_FLUSH_INTERVAL = 0.20     # flush minimal tiap 200 ms agar UI tetap mulus
SPARSE_MIN_BYTES = 4 * 1024 * 1024


def _mark_sparse_file(fh) -> bool:
    """Aktifkan atribut NTFS Sparse File di Windows agar pre-alokasi berkas besar
    (multi-GB) selesai instan tanpa membekukan disk dengan zero-fill."""
    if not sys.platform.startswith("win"):
        return False
    try:
        import ctypes
        import msvcrt

        FSCTL_SET_SPARSE = 0x000900C4
        handle = msvcrt.get_osfhandle(fh.fileno())
        returned = ctypes.c_ulong(0)
        kernel32 = ctypes.windll.kernel32
        kernel32.DeviceIoControl.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.c_void_p,
        ]
        kernel32.DeviceIoControl.restype = ctypes.c_int
        ok = kernel32.DeviceIoControl(
            ctypes.c_void_p(handle),
            FSCTL_SET_SPARSE,
            None,
            0,
            None,
            0,
            ctypes.byref(returned),
            None,
        )
        return bool(ok)
    except Exception:  # noqa: BLE001
        return False


class Status(enum.Enum):
    QUEUED = "antre"
    PROBING = "memeriksa"
    DOWNLOADING = "mengunduh"
    PAUSED = "dijeda"
    COMPLETED = "selesai"
    ERROR = "gagal"
    CANCELED = "dibatalkan"


#: Status yang tidak akan berubah lagi tanpa aksi pengguna.
TERMINAL = {Status.COMPLETED, Status.ERROR, Status.CANCELED}


@dataclass(slots=True)
class DownloadConfig:
    url: str
    dest_dir: Path
    filename: str = ""                       # kosong = tentukan dari server
    connections: int = 8
    headers: dict[str, str] = field(default_factory=dict)
    referer: str = ""
    user_agent: str = probe_mod.DEFAULT_USER_AGENT
    max_retries: int = 5
    timeout: float = 30.0
    verify_tls: bool = True
    min_split: int = MIN_SPLIT_SIZE
    dir_resolver: Callable[[str], Path] | None = None

    def request_headers(self) -> dict[str, str]:
        return build_headers(self.headers, self.referer, self.user_agent)


@dataclass(slots=True)
class Progress:
    status: Status
    downloaded: int
    total: int | None
    speed: float
    connections: int
    eta: float | None
    error: str = ""


ProgressCallback = Callable[["Download"], None]


class Download:
    """Siklus hidup: QUEUED -> PROBING -> DOWNLOADING -> COMPLETED.

    Aman dipanggil dari thread lain lewat start/pause/cancel. Perubahan nyata
    (jeda, batal) dikerjakan oleh thread kontrol sendiri, bukan oleh pemanggil.
    """

    def __init__(
        self,
        config: DownloadConfig,
        limiter: RateLimiter | None = None,
        on_change: ProgressCallback | None = None,
        did: str = "",
    ) -> None:
        self.id = did or f"dl-{id(self):x}"
        self.config = config
        self._limiter = limiter or RateLimiter(0)
        self._on_change = on_change

        self._status = Status.QUEUED
        self._error = ""
        self._info: RemoteInfo | None = None
        self._table: SegmentTable | None = None
        self._size: int | None = None
        self._downloaded_offset = 0   # byte yang sudah ada sebelum sesi ini

        self._dest: Path | None = None
        self._part: Path | None = None

        self._meter = SpeedMeter()
        self._speed = 0.0
        self._active_conns = 0

        self._stop = threading.Event()        # minta semua worker berhenti
        self._pause_requested = False
        self._cancel_requested = False
        self._url_refreshed = False
        self._worker_error = ""
        self._threads: list[threading.Thread] = []
        self._control: threading.Thread | None = None
        self._lock = threading.RLock()
        self._file_lock = threading.Lock()    # serialisasi seek+write
        self._fh = None

    # ---- properti baca, aman dari thread mana pun -------------------------

    @property
    def status(self) -> Status:
        return self._status

    @property
    def filename(self) -> str:
        if self._dest:
            return self._dest.name
        return self.config.filename or "(belum diketahui)"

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
        return bool(self._info and self._info.resumable)

    def segments_snapshot(self) -> list[Segment]:
        if self._table is not None:
            return self._table.snapshot()
        return []

    def downloaded(self) -> int:
        if self._table is not None:
            return self._table.downloaded()
        return self._downloaded_offset

    def progress(self) -> Progress:
        done = self.downloaded()
        total = self._size
        speed = self._speed
        eta: float | None = None
        if total and speed > 1 and self._status == Status.DOWNLOADING:
            eta = max(0.0, (total - done) / speed)
        return Progress(
            status=self._status,
            downloaded=done,
            total=total,
            speed=speed if self._status == Status.DOWNLOADING else 0.0,
            connections=self._active_conns,
            eta=eta,
            error=self._error,
        )

    def percent(self) -> float | None:
        if not self._size:
            return None
        return min(100.0, self.downloaded() * 100.0 / self._size)

    # ---- kontrol ----------------------------------------------------------

    def enqueue(self) -> None:
        """Tandai unduhan siap dijadwalkan ulang oleh manager."""
        with self._lock:
            if self._status in (Status.DOWNLOADING, Status.PROBING, Status.COMPLETED):
                return
            self._error = ""
            self._worker_error = ""
            self._set_status(Status.QUEUED)

    def start(self, *, only_if_queued: bool = False) -> None:
        prev_ctl: threading.Thread | None = None
        with self._lock:
            if only_if_queued and self._status != Status.QUEUED:
                return
            if self._status in (Status.DOWNLOADING, Status.PROBING, Status.COMPLETED):
                return
            if self._control is not None and self._control.is_alive():
                prev_ctl = self._control
        if prev_ctl is not None:
            prev_ctl.join(timeout=2.0)
        with self._lock:
            if only_if_queued and self._status != Status.QUEUED:
                return
            if self._status in (Status.DOWNLOADING, Status.PROBING, Status.COMPLETED):
                return
            self._stop.clear()
            self._pause_requested = False
            self._cancel_requested = False
            self._worker_error = ""
            self._error = ""
            self._set_status(Status.PROBING)
            self._control = threading.Thread(
                target=self._run, name=f"{self.id}-ctl", daemon=True
            )
            self._control.start()

    def update_url(
        self,
        new_url: str,
        *,
        referer: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        """Perbarui alamat URL (mis. saat link token kadaluarsa) tanpa menghapus .part."""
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
            self._url_refreshed = True
            self._error = ""
            if self._part is not None and store.meta_path(self._part).exists():
                old = store.load(self._part)
                if old is not None:
                    old.url = clean
                    store.save(self._part, old)

    def pause(self) -> None:
        with self._lock:
            if self._status == Status.QUEUED:
                self._set_status(Status.PAUSED)
                return
            if self._status not in (Status.DOWNLOADING, Status.PROBING):
                return
            self._pause_requested = True
            self._stop.set()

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
                # Tidak ada thread aktif: langsung bersihkan sisa berkas & tandai batal.
                self._cleanup_partial()
                self._set_status(Status.CANCELED)
                return
            self._cancel_requested = True
            self._stop.set()

    def restore_state(
        self,
        *,
        status: Status,
        dest_path: Path | None = None,
        size: int | None = None,
        downloaded: int = 0,
        error: str = "",
    ) -> None:
        """Pulihkan tampilan unduhan dari sesi sebelumnya tanpa koneksi jaringan."""
        with self._lock:
            self._dest = dest_path
            if dest_path is not None and status != Status.COMPLETED:
                part = dest_path.with_name(dest_path.name + ".part")
                self._part = part
                data = store.load(part) if store.meta_path(part).exists() else None
                if data is not None:
                    size = size or data.size
                    downloaded = sum(
                        max(0, int(s.get("pos", 0)) - int(s.get("start", 0)))
                        for s in data.segments
                    )
            self._size = size
            self._downloaded_offset = max(0, int(downloaded))
            self._error = error
            self._status = status

    def wait(self, timeout: float | None = None) -> None:
        ctl = self._control
        if ctl is not None:
            ctl.join(timeout)

    # ---- inti ------------------------------------------------------------

    def _run(self) -> None:
        try:
            self._prepare()
            if self._stop.is_set():
                if self._pause_requested or self._cancel_requested:
                    self._finish_stop()
                    return
            self._download_loop()
        except _Stopped:
            self._finish_stop()
        except _WorkerError as exc:
            self._fail(str(exc))
        except Exception as exc:  # noqa: BLE001 - dilaporkan ke pengguna
            if self._pause_requested or self._cancel_requested:
                self._finish_stop()
            else:
                self._fail(f"{type(exc).__name__}: {exc}")
        finally:
            self._close_file()

    def _prepare(self) -> None:
        cfg = self.config
        allow_html = cfg.filename.lower().endswith((".html", ".htm", ".xhtml"))
        session = requests.Session()
        try:
            info = probe_mod.probe(
                cfg.url,
                session=session,
                headers=cfg.request_headers(),
                timeout=cfg.timeout,
                verify_tls=cfg.verify_tls,
                reject_html=not allow_html,
            )
        finally:
            session.close()
        self._info = info
        self._size = info.size

        name = sanitize_filename(cfg.filename or info.filename)
        if cfg.dir_resolver is not None:
            cfg.dest_dir = cfg.dir_resolver(name)
        cfg.dest_dir.mkdir(parents=True, exist_ok=True)
        self._resolve_paths(name, info)
        self._open_file()
        self._build_table(info)

    def _can_resume_part(self, part: Path, info: RemoteInfo) -> bool:
        if not (info.resumable and info.size):
            return False
        if not part.exists() or not store.meta_path(part).exists():
            return False
        data = store.load(part)
        return bool(
            data
            and data.matches(
                info.url,
                info.size,
                info.validator(),
                ignore_url_mismatch=self._url_refreshed,
            )
        )

    def _resolve_paths(self, name: str, info: RemoteInfo) -> None:
        # Bila sesi ini melanjutkan jalur .part yang sudah ditetapkan sebelumnya,
        # gunakan kembali selama metadata resume masih cocok.
        if (
            self._dest is not None
            and self._part is not None
            and self._can_resume_part(self._part, info)
        ):
            return

        dest = self.config.dest_dir / name
        part = dest.with_name(dest.name + ".part")
        # Hanya pakai ulang .part yang sudah ada bila memang milik unduhan ini;
        # bila milik URL lain, pilih nama unik agar tidak merusak .part lama.
        if not self._can_resume_part(part, info):
            dest = unique_path(dest, avoid_part=True)
            part = dest.with_name(dest.name + ".part")
        self._dest = dest
        self._part = part

    def _build_table(self, info: RemoteInfo) -> None:
        assert self._part is not None
        size = info.size or 0
        resumed = self._try_resume(info)
        if resumed is not None:
            self._table = resumed
            self._emit()
            return

        # Mulai dari nol: siapkan berkas dengan ukuran akhir bila diketahui.
        self._truncate_part(size)
        if info.resumable and size > 0:
            conns = max(1, self.config.connections)
            self._table = SegmentTable.for_size(size, conns, self.config.min_split)
        else:
            # Server tak mendukung Range (atau ukuran tak diketahui): satu
            # koneksi menarik berurutan dari awal sampai habis.
            end = (size - 1) if size > 0 else (1 << 62)
            self._table = SegmentTable([Segment(0, 0, end, 0)], self.config.min_split)
        self._persist()

    def _try_resume(self, info: RemoteInfo) -> SegmentTable | None:
        assert self._part is not None
        if not (info.resumable and info.size):
            return None
        if not self._part.exists():
            return None
        data = store.load(self._part)
        if data is None or not data.matches(
            info.url,
            info.size,
            info.validator(),
            ignore_url_mismatch=self._url_refreshed,
        ):
            return None
        self._url_refreshed = False
        try:
            table = SegmentTable.from_list(data.segments, self.config.min_split)
        except (KeyError, ValueError, TypeError):
            return None
        # Jangan percaya begitu saja: berkas .part harus memang sebesar target.
        try:
            if self._part.stat().st_size != info.size:
                self._truncate_part(info.size)
        except OSError:
            return None
        self._downloaded_offset = table.downloaded()
        return table

    # ---- berkas ----------------------------------------------------------

    def _open_file(self) -> None:
        assert self._part is not None
        exists = self._part.exists()
        self._fh = open(self._part, "r+b" if exists else "w+b", buffering=0)

    def _truncate_part(self, size: int) -> None:
        assert self._fh is not None
        if size >= SPARSE_MIN_BYTES:
            _mark_sparse_file(self._fh)
        self._fh.seek(0)
        if size > 0:
            self._fh.truncate(size)
        else:
            self._fh.truncate(0)

    def _close_file(self) -> None:
        with self._file_lock:
            if self._fh is not None:
                try:
                    self._fh.flush()
                    os.fsync(self._fh.fileno())
                except OSError:
                    pass
                finally:
                    self._fh.close()
                    self._fh = None

    # ---- loop unduh ------------------------------------------------------

    def _download_loop(self) -> None:
        assert self._table is not None
        self._set_status(Status.DOWNLOADING)
        self._meter.reset(self._table.downloaded())

        worker_count = len(self._table.all_segments()) if self._size else 1
        self._threads = [
            threading.Thread(target=self._worker, name=f"{self.id}-w{i}", daemon=True)
            for i in range(max(1, worker_count))
        ]
        with self._lock:
            self._active_conns = len(self._threads)
        for t in self._threads:
            t.start()

        self._monitor()

        for t in self._threads:
            t.join()
        self._threads = []
        with self._lock:
            self._active_conns = 0
            worker_err = self._worker_error

        if self._cancel_requested:
            raise _Stopped()
        if self._pause_requested and not self._table.is_complete():
            raise _Stopped()
        if worker_err and not self._table.is_complete():
            raise _WorkerError(worker_err)
        if self._stop.is_set() and not self._table.is_complete():
            raise _Stopped()
        if not self._table.is_complete():
            raise _WorkerError("Unduhan berhenti sebelum lengkap")
        self._finalize()

    def _monitor(self) -> None:
        """Perbarui kecepatan dan simpan kemajuan selama worker bekerja."""
        assert self._table is not None
        last_save = time.monotonic()
        while any(t.is_alive() for t in self._threads):
            time.sleep(0.25)
            done = self._table.downloaded()
            self._speed = self._meter.update(done)
            with self._lock:
                self._active_conns = sum(
                    1 for s in self._table.snapshot() if s.active
                )
            self._emit()
            now = time.monotonic()
            if now - last_save >= 2.0:
                self._persist()
                last_save = now
        self._speed = 0.0

    def _worker(self) -> None:
        assert self._table is not None and self._part is not None
        session = requests.Session()
        worker_fh = None
        try:
            worker_fh = open(self._part, "r+b", buffering=0)
            while not self._stop.is_set():
                seg = self._table.acquire()
                if seg is None:
                    return
                try:
                    self._pump_segment(session, seg, worker_fh)
                finally:
                    self._table.release(seg)
        except _Stopped:
            # Jeda/batal: berhenti diam-diam, loop kontrol yang menilai hasil.
            return
        except Exception as exc:  # noqa: BLE001
            self._record_worker_error(f"{type(exc).__name__}: {exc}")
            self._stop.set()
        finally:
            if worker_fh is not None:
                try:
                    worker_fh.close()
                except OSError:
                    pass
            session.close()

    def _pump_segment(
        self, session: requests.Session, seg: Segment, worker_fh
    ) -> None:
        """Unduh (sisa) satu potongan, dengan retry dan backoff.

        Untuk server yang mendukung Range, setiap kali koneksi putus atau
        memberi lebih sedikit byte dari yang diminta (short read di ujung),
        kita cukup meminta ulang sisa `bytes={pos}-{end}`. Untuk server tanpa
        dukungan Range, resume tidak mungkin, jadi kegagalan berarti mengulang
        potongan dari awal.
        """
        cfg = self.config
        ranged = bool(self._size and self._info and self._info.resumable)
        url = self._info.url if self._info else cfg.url
        # (timeout koneksi, timeout baca): deteksi socket mati dengan cepat,
        # tapi beri napas untuk server yang lambat mengirim data.
        timeout = (min(10.0, cfg.timeout), cfg.timeout)
        attempt = 0

        while not self._stop.is_set():
            if ranged and seg.remaining <= 0:
                return
            before = seg.pos
            headers = cfg.request_headers()
            if ranged:
                headers["Range"] = f"bytes={seg.pos}-{seg.end}"
            try:
                resp = session.get(
                    url, headers=headers, stream=True,
                    timeout=timeout, verify=cfg.verify_tls,
                )
                try:
                    if ranged and resp.status_code != 206:
                        raise RuntimeError(
                            f"Server menolak Range (HTTP {resp.status_code})"
                        )
                    if not ranged and resp.status_code >= 400:
                        raise RuntimeError(f"HTTP {resp.status_code}")
                    self._consume(resp, seg, worker_fh)
                finally:
                    resp.close()
            except _Stopped:
                raise
            except (requests.RequestException, RuntimeError) as exc:
                attempt += 1
                if attempt > cfg.max_retries or self._stop.is_set():
                    raise RuntimeError(
                        f"Gagal setelah {attempt} percobaan: {exc}"
                    ) from exc
                if not ranged:
                    self._reset_segment(seg)  # mulai ulang dari awal
                if self._stop.wait(min(2.0 * attempt, 10.0)):
                    raise _Stopped()
                continue

            if not ranged:
                # Stream habis tanpa error. Bila ukuran diketahui tapi byte
                # yang diterima kurang, transfer terpotong -> ulang dari awal.
                if self._size and seg.pos <= seg.end:
                    attempt += 1
                    if attempt > cfg.max_retries:
                        raise RuntimeError("Transfer terpotong sebelum lengkap")
                    self._reset_segment(seg)
                    if self._stop.wait(min(2.0 * attempt, 10.0)):
                        raise _Stopped()
                    continue
                self._complete_sequential(seg)
                return

            if seg.remaining <= 0:
                return
            if seg.pos > before:
                attempt = 0          # ada kemajuan: reset hitungan percobaan
                continue
            # Tidak ada kemajuan dan tidak ada error: server menutup lebih awal.
            attempt += 1
            if attempt > cfg.max_retries:
                raise RuntimeError("Koneksi berakhir sebelum potongan selesai")
            if self._stop.wait(min(1.0 * attempt, 5.0)):
                raise _Stopped()

    def _flush_worker_buffer(
        self, seg: Segment, buf: bytearray, worker_fh
    ) -> bool:
        """Tulis buffer per-worker ke handle berkas independen tanpa global lock.
        Mengembalikan False bila segmen ini sudah mencapai batas `end`."""
        assert self._table is not None
        if not buf:
            return seg.remaining > 0
        offset, allowed = self._table.begin_write(seg, len(buf))
        if allowed <= 0:
            buf.clear()
            return False
        try:
            worker_fh.seek(offset)
            with memoryview(buf) as mv:
                written = 0
                while written < allowed:
                    with mv[written:allowed] as slice_mv:
                        n = worker_fh.write(slice_mv)
                    if not n:
                        raise OSError("Gagal menulis byte ke berkas .part")
                    written += n
        except BaseException:
            self._table.abort_write(seg)
            buf.clear()
            raise
        rem = self._table.end_write(seg, allowed)
        buf.clear()
        return rem > 0

    def _consume(
        self, resp: requests.Response, seg: Segment, worker_fh
    ) -> None:
        assert self._table is not None
        buf = bytearray()
        last_flush = time.monotonic()
        try:
            for chunk in resp.iter_content(CHUNK):
                if self._stop.is_set():
                    raise _Stopped()
                if not chunk:
                    continue
                # Batasi agar tidak membaca jauh melampaui sisa segmen saat ini.
                need = seg.remaining - len(buf)
                if need <= 0:
                    break
                if len(chunk) > need:
                    chunk = chunk[:need]
                self._limiter.acquire(len(chunk), self._stop)
                if self._stop.is_set() and self._cancel_requested:
                    buf.clear()
                    raise _Stopped()
                buf.extend(chunk)
                now = time.monotonic()
                if (
                    len(buf) >= WRITE_BUFFER_SIZE
                    or len(buf) >= seg.remaining
                    or (now - last_flush) >= WRITE_FLUSH_INTERVAL
                ):
                    if not self._flush_worker_buffer(seg, buf, worker_fh):
                        return
                    last_flush = now
        finally:
            if buf and not self._cancel_requested:
                self._flush_worker_buffer(seg, buf, worker_fh)

    def _reset_segment(self, seg: Segment) -> None:
        """Kembalikan potongan ke awal (dipakai saat server tanpa Range gagal)."""
        assert self._table is not None
        with self._table.lock:
            seg.pos = seg.start

    def _complete_sequential(self, seg: Segment) -> None:
        """Tandai potongan sekuensial selesai saat stream berakhir normal."""
        assert self._table is not None
        with self._table.lock:
            seg.end = seg.pos - 1
        if not self._size:
            self._size = seg.pos

    # ---- penyelesaian ----------------------------------------------------

    def _finalize(self) -> None:
        assert self._part is not None and self._dest is not None
        self._close_file()
        final = unique_path(self._dest)
        os.replace(self._part, final)
        self._dest = final
        store.discard(self._part)
        self._speed = 0.0
        self._set_status(Status.COMPLETED)

    def _finish_stop(self) -> None:
        self._close_file()
        if self._cancel_requested:
            self._cleanup_partial()
            self._set_status(Status.CANCELED)
        else:
            self._persist()
            self._set_status(Status.PAUSED)

    def _fail(self, message: str) -> None:
        self._close_file()
        self._persist()
        with self._lock:
            self._error = message
        self._set_status(Status.ERROR)

    def _cleanup_partial(self) -> None:
        if self._part is None:
            return
        store.discard(self._part)
        try:
            self._part.unlink()
        except OSError:
            pass

    def _persist(self) -> None:
        if self._part is None or self._table is None or self._info is None:
            return
        if not (self._info.resumable and self._size):
            return
        store.save(
            self._part,
            store.ResumeData(
                url=self._info.url,
                size=self._size,
                validator=self._info.validator(),
                segments=self._table.to_list(),
            ),
        )

    # ---- status ----------------------------------------------------------

    def _record_worker_error(self, message: str) -> None:
        with self._lock:
            if not self._worker_error:
                self._worker_error = message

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
            except Exception:  # noqa: BLE001 - callback UI tak boleh menjatuhkan unduhan
                pass


class _Stopped(Exception):
    """Sinyal internal: worker berhenti karena jeda atau pembatalan."""


class _WorkerError(Exception):
    """Sinyal internal: salah satu worker gagal setelah kehabisan retry."""
