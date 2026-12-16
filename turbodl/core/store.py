"""Berkas pendamping (.tdl) yang menyimpan kemajuan unduhan untuk resume."""

from __future__ import annotations

import json
import os
import tempfile
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

FORMAT_VERSION = 1


def _url_identity(url: str) -> str:
    """Identitas URL tanpa query/fragment (agar token tanda tangan baru tetap cocok)."""
    if not url:
        return ""
    parts = urllib.parse.urlsplit(url.strip())
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path}"


@dataclass(slots=True)
class ResumeData:
    url: str
    size: int
    validator: str                  # ETag / Last-Modified saat unduhan dimulai
    segments: list[dict] = field(default_factory=list)
    version: int = FORMAT_VERSION

    def matches(
        self,
        url: str,
        size: int,
        validator: str,
        *,
        ignore_url_mismatch: bool = False,
    ) -> bool:
        """Apakah data lama masih cocok dengan berkas di server sekarang."""
        if self.version != FORMAT_VERSION or self.size != size:
            return False
        if not self.segments:
            return False
        if ignore_url_mismatch:
            # Saat pengguna sengaja memperbarui link kadaluarsa (mis. pindah mirror CDN),
            # ukuran byte yang identik menjadi syarat wajib agar progres .part tetap aman.
            return True
        if self.validator and validator:
            return self.validator == validator
        # Bila server tidak memberi ETag/Last-Modified di salah satu sisi,
        # wajib pastikan identitas URL (host + path) sama agar tidak menimpa
        # berkas .part milik URL lain yang kebetulan berukuran sama.
        if self.url and url and _url_identity(self.url) != _url_identity(url):
            return False
        return True


def meta_path(part_file: Path) -> Path:
    return part_file.with_name(part_file.name + ".tdl")


def save(part_file: Path, data: ResumeData) -> None:
    """Tulis metadata secara atomik agar tidak rusak bila proses mati."""
    target = meta_path(part_file)
    payload = json.dumps(
        {
            "version": data.version,
            "url": data.url,
            "size": data.size,
            "validator": data.validator,
            "segments": data.segments,
        },
        ensure_ascii=False,
    )
    tmp_fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent), prefix=".tdl-", suffix=".tmp"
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


def load(part_file: Path) -> ResumeData | None:
    target = meta_path(part_file)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:
        return ResumeData(
            url=str(raw["url"]),
            size=int(raw["size"]),
            validator=str(raw.get("validator", "")),
            segments=list(raw.get("segments", [])),
            version=int(raw.get("version", 0)),
        )
    except (KeyError, TypeError, ValueError):
        return None


def discard(part_file: Path) -> None:
    try:
        meta_path(part_file).unlink()
    except OSError:
        pass
