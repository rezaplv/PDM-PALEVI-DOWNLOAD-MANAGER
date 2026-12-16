"""Pemeriksaan URL: ukuran berkas, dukungan Range, dan nama berkas."""

from __future__ import annotations

import email.utils
import mimetypes
import re
import urllib.parse
from dataclasses import dataclass, field

import requests

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

_CONTENT_RANGE = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", re.IGNORECASE)


class ProbeError(RuntimeError):
    """URL tidak bisa diperiksa atau server menolak permintaan."""


@dataclass(slots=True)
class RemoteInfo:
    url: str                      # URL final setelah redirect
    filename: str
    size: int | None              # None bila server tidak memberi tahu
    resumable: bool               # server menerima Range request
    mime: str = ""
    etag: str = ""
    last_modified: str = ""
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def size_known(self) -> bool:
        return self.size is not None and self.size > 0

    def validator(self) -> str:
        """Penanda versi berkas di server, dipakai untuk validasi resume."""
        return self.etag or self.last_modified or ""


def build_headers(
    extra: dict[str, str] | None = None,
    referer: str = "",
    user_agent: str = DEFAULT_USER_AGENT,
) -> dict[str, str]:
    headers = {
        "User-Agent": user_agent,
        "Accept": "*/*",
        "Accept-Encoding": "identity",  # wajib: byte range harus mentah
        "Connection": "keep-alive",
    }
    if referer:
        headers["Referer"] = referer
    if extra:
        headers.update({k: v for k, v in extra.items() if v})
    return headers


def filename_from_disposition(value: str) -> str:
    """Ambil nama berkas dari header Content-Disposition (RFC 6266)."""
    if not value:
        return ""
    # Bentuk RFC 5987: filename*=UTF-8''nama%20berkas.zip
    match = re.search(
        r"filename\*\s*=\s*([^']*)'([^']*)'([^;]+)", value, re.IGNORECASE
    )
    if match:
        charset = match.group(1) or "utf-8"
        try:
            return urllib.parse.unquote(
                match.group(3).strip(), encoding=charset, errors="replace"
            )
        except LookupError:
            return urllib.parse.unquote(match.group(3).strip())
    match = re.search(r'filename\s*=\s*"([^"]+)"', value, re.IGNORECASE)
    if match:
        return match.group(1).strip()
    match = re.search(r"filename\s*=\s*([^;]+)", value, re.IGNORECASE)
    if match:
        return match.group(1).strip().strip('"')
    return ""


def filename_from_url(url: str) -> str:
    path = urllib.parse.urlsplit(url).path
    name = urllib.parse.unquote(path.rsplit("/", 1)[-1])
    return name.strip()


def _ext_for_mime(mime: str) -> str:
    if not mime:
        return ""
    return mimetypes.guess_extension(mime.split(";")[0].strip()) or ""


def probe(
    url: str,
    session: requests.Session | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 20.0,
    verify_tls: bool = True,
    reject_html: bool = True,
) -> RemoteInfo:
    """Periksa URL dengan satu permintaan GET Range kecil.

    GET dengan `Range: bytes=0-0` lebih bisa diandalkan daripada HEAD: banyak
    CDN menolak atau salah menjawab HEAD, sementara jawaban 206 di sini
    sekaligus membuktikan server benar-benar mendukung unduhan paralel.
    """
    scheme = urllib.parse.urlsplit(url).scheme.lower()
    if scheme not in ("http", "https"):
        raise ProbeError(f"Skema URL tidak didukung: {scheme or '(kosong)'}")

    own_session = session is None
    session = session or requests.Session()
    req_headers = dict(headers or build_headers())
    req_headers["Range"] = "bytes=0-0"

    try:
        response = session.get(
            url,
            headers=req_headers,
            stream=True,
            allow_redirects=True,
            timeout=timeout,
            verify=verify_tls,
        )
    except requests.RequestException as exc:
        if own_session:
            session.close()
        raise ProbeError(f"Gagal menghubungi server: {exc}") from exc

    try:
        if response.status_code >= 400:
            raise ProbeError(
                f"Server menjawab HTTP {response.status_code} "
                f"({response.reason or 'tanpa keterangan'})"
            )

        hdr = {k.lower(): v for k, v in response.headers.items()}
        size: int | None = None
        resumable = False

        if response.status_code == 206:
            match = _CONTENT_RANGE.search(hdr.get("content-range", ""))
            if match and match.group(3) != "*":
                size = int(match.group(3))
                resumable = True
            elif match:
                resumable = True
        else:
            length = hdr.get("content-length")
            if length and length.isdigit():
                size = int(length)
            # Server mengabaikan Range, jadi anggap tidak bisa dipotong-potong
            # kecuali ia memang mengiklankan Accept-Ranges: bytes.
            resumable = "bytes" in hdr.get("accept-ranges", "").lower()

        if size is not None and size <= 0:
            size = None
        if size is None:
            resumable = False

        mime = hdr.get("content-type", "").split(";")[0].strip().lower()
        disposition = hdr.get("content-disposition", "")
        if reject_html and mime in ("text/html", "application/xhtml+xml"):
            orig_path = urllib.parse.urlsplit(url).path.lower()
            is_explicit_html = orig_path.endswith((".html", ".htm", ".xhtml"))
            is_attachment = "attachment" in disposition.lower()
            if not is_explicit_html and not is_attachment:
                raise ProbeError(
                    "URL mengarah ke halaman web HTML, bukan berkas langsung "
                    "(klik tombol Download di halaman tersebut, atau pakai opsi yt-dlp untuk video)."
                )

        name = (
            filename_from_disposition(disposition)
            or filename_from_url(response.url)
        )
        if not name:
            name = "unduhan" + _ext_for_mime(mime)
        elif "." not in name:
            name += _ext_for_mime(mime)

        last_modified = hdr.get("last-modified", "")
        if last_modified:
            try:
                email.utils.parsedate_to_datetime(last_modified)
            except (TypeError, ValueError):
                last_modified = ""

        return RemoteInfo(
            url=response.url,
            filename=name,
            size=size,
            resumable=resumable,
            mime=mime,
            etag=hdr.get("etag", ""),
            last_modified=last_modified,
            headers=hdr,
        )
    finally:
        response.close()
        if own_session:
            session.close()
