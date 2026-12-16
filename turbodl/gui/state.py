"""Penyimpanan dan pemulihan daftar unduhan GUI antar sesi (`~/.turbodl/queue.json`)."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from ..core.downloader import Status
from ..core.manager import DownloadManager
from ..core.media import MediaDownload

FORMAT_VERSION = 1

_STATUS_BY_VALUE = {s.value: s for s in Status}


def queue_path() -> Path:
    base = Path.home() / ".turbodl"
    base.mkdir(parents=True, exist_ok=True)
    return base / "queue.json"


def serialize_queue(manager: DownloadManager) -> dict:
    items: list[dict] = []
    for dl in manager.all():
        is_media = isinstance(dl, MediaDownload)
        st = dl.status
        if st in (Status.QUEUED, Status.PROBING, Status.DOWNLOADING):
            st = Status.PAUSED
        dest_path_str = str(dl.dest_path) if dl.dest_path is not None else ""
        items.append(
            {
                "kind": "media" if is_media else "http",
                "url": dl.config.url,
                "status": st.value,
                "filename": dl.filename if is_media else dl.config.filename,
                "dest_dir": str(dl.config.dest_dir) if dest_path_str else "",
                "dest_path": dest_path_str,
                "size": dl.size,
                "downloaded": dl.downloaded(),
                "referer": dl.config.referer,
                "headers": dict(dl.config.headers),
                "connections": dl.config.connections,
                "audio_only": bool(getattr(dl.config, "audio_only", False)),
                "format": str(getattr(dl.config, "format", "")) if is_media else "",
                "error": dl.error,
            }
        )
    return {"version": FORMAT_VERSION, "items": items}


def save_queue(manager: DownloadManager) -> None:
    """Simpan daftar unduhan secara atomik ke disk."""
    try:
        target = queue_path()
        payload = json.dumps(
            serialize_queue(manager), indent=2, ensure_ascii=False
        )
        tmp_fd, tmp_name = tempfile.mkstemp(
            dir=str(target.parent), prefix=".queue-", suffix=".tmp"
        )
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, target)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except OSError:
        pass


def load_queue(manager: DownloadManager) -> int:
    """Muat daftar unduhan dari sesi sebelumnya ke dalam `manager`."""
    try:
        raw = json.loads(queue_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    if not isinstance(raw, dict) or raw.get("version") != FORMAT_VERSION:
        return 0
    entries = raw.get("items")
    if not isinstance(entries, list):
        return 0

    restored = 0
    for item in entries:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url", "")).strip()
        if not url.lower().startswith(("http://", "https://")):
            continue
        status = _STATUS_BY_VALUE.get(str(item.get("status", "")), Status.PAUSED)
        if status in (Status.QUEUED, Status.PROBING, Status.DOWNLOADING):
            status = Status.PAUSED

        dest_dir_str = str(item.get("dest_dir", "")).strip()
        dest_path_str = str(item.get("dest_path", "")).strip()
        dest_dir = Path(dest_dir_str) if dest_dir_str else None
        dest_path = Path(dest_path_str) if dest_path_str else None
        raw_size = item.get("size")
        size = int(raw_size) if isinstance(raw_size, int) and raw_size > 0 else None
        downloaded = int(item.get("downloaded") or 0)
        referer = str(item.get("referer", ""))
        headers = item.get("headers") if isinstance(item.get("headers"), dict) else {}
        conns_raw = item.get("connections")
        connections = int(conns_raw) if isinstance(conns_raw, int) and conns_raw > 0 else None
        error = str(item.get("error", ""))

        if item.get("kind") == "media":
            manager.restore_media(
                url=url,
                status=status,
                filename=str(item.get("filename", "")),
                dest_dir=dest_dir,
                dest_path=dest_path,
                size=size,
                downloaded=downloaded,
                audio_only=bool(item.get("audio_only", False)),
                format_spec=str(item.get("format", "") or ""),
                referer=referer,
                headers=headers,
                connections=connections,
                error=error,
            )
        else:
            manager.restore_http(
                url=url,
                status=status,
                filename=str(item.get("filename", "")),
                dest_dir=dest_dir,
                dest_path=dest_path,
                size=size,
                downloaded=downloaded,
                referer=referer,
                headers=headers,
                connections=connections,
                error=error,
            )
        restored += 1
    return restored
