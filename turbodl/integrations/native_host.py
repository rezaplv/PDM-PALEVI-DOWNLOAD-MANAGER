"""Native Messaging Host untuk ekstensi browser Chrome/Edge/Brave/Firefox.

Protokol Native Messaging memakai framing:
  4-byte unsigned int (little-endian) panjang payload + JSON UTF-8
melalui stdin/stdout biner. Host ini meneruskan perintah ke instance PDM
yang sedang berjalan lewat IPC lokal (`turbodl.core.ipc`), dan bila PDM
belum berjalan ia otomatis meluncurkan GUI PDM di latar belakang.
"""

from __future__ import annotations

import json
import secrets
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import BinaryIO

# Pastikan root proyek ada di sys.path saat dipanggil dari .bat browser.
_ROOT = str(Path(__file__).resolve().parents[2])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from turbodl import __version__  # noqa: E402
from turbodl.core import ipc  # noqa: E402

MAX_MESSAGE_BYTES = 1024 * 1024  # 1 MiB batas resmi Native Messaging

_LAUNCH_LOCK = threading.Lock()
_LAST_LAUNCH_AT = 0.0
_LAUNCH_COOLDOWN_SEC = 6.0


def _ensure_gui_or_forward(payload: dict, fallback_args: list[str]) -> dict:
    """Kirim `payload` ke GUI PDM yang berjalan; bila belum siap, luncurkan hanya 1
    proses GUI dan tunggu sebentar untuk pesan berikutnya agar tidak membuka banyak jendela."""
    global _LAST_LAUNCH_AT
    with _LAUNCH_LOCK:
        reply = ipc.send(payload)
        if reply and reply.get("ok"):
            return {"ok": True, "launched": False}

        now = time.monotonic()
        if (now - _LAST_LAUNCH_AT) < _LAUNCH_COOLDOWN_SEC:
            if ipc.wait_for_ipc(timeout=5.0):
                reply = ipc.send(payload)
                if reply and reply.get("ok"):
                    return {"ok": True, "launched": False}

        _LAST_LAUNCH_AT = time.monotonic()
        _launch_turbodl(fallback_args)
        return {"ok": True, "launched": True}


def read_message(stream: BinaryIO) -> dict | None:
    """Baca satu pesan Native Messaging dari stream biner. None bila EOF."""
    raw_len = stream.read(4)
    if not raw_len or len(raw_len) < 4:
        return None
    (length,) = struct.unpack("<I", raw_len)
    if length == 0 or length > MAX_MESSAGE_BYTES:
        raise ValueError(f"Panjang pesan tidak valid: {length}")
    payload = stream.read(length)
    if len(payload) < length:
        return None
    data = json.loads(payload.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Payload harus berupa objek JSON")
    return data


def write_message(stream: BinaryIO, message: dict) -> None:
    """Tulis satu pesan Native Messaging ke stream biner."""
    encoded = json.dumps(message, ensure_ascii=False).encode("utf-8")
    stream.write(struct.pack("<I", len(encoded)))
    stream.write(encoded)
    stream.flush()


def _pythonw_executable() -> str:
    exe = Path(sys.executable)
    if sys.platform.startswith("win"):
        candidate = exe.with_name("pythonw.exe")
        if candidate.exists():
            return str(candidate)
    return str(exe)


def _launch_turbodl(extra_args: list[str]) -> None:
    """Luncurkan PDM GUI secara terpisah tanpa memblokir browser."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        gui_exe = exe_dir / "PaleviDownloadManager.exe"
        target_exe = gui_exe if gui_exe.exists() else Path(sys.executable).resolve()
        cmd = [str(target_exe), *extra_args]
        workdir = str(exe_dir)
    else:
        launcher = Path(__file__).resolve().with_name("launch.py")
        cmd = [_pythonw_executable(), str(launcher), *extra_args]
        workdir = _ROOT
    kwargs: dict = {
        "cwd": workdir,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if sys.platform.startswith("win"):
        flags = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        kwargs["creationflags"] = flags
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **kwargs)


def handle_message(msg: dict) -> dict:
    """Proses satu pesan dari ekstensi browser dan kembalikan balasan JSON."""
    action = str(msg.get("action", "")).strip().lower()

    if action == "ping":
        return {
            "ok": True,
            "app": "PDM",
            "version": __version__,
            "running": ipc.is_running(),
        }

    if action == "focus":
        reply = ipc.send({"action": "focus"})
        if reply and reply.get("ok"):
            return {"ok": True, "launched": False}
        _launch_turbodl([])
        return {"ok": True, "launched": True}

def _sanitize_headers(raw: object) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    clean: dict[str, str] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not isinstance(v, str):
            continue
        key = k.strip()
        val = v.strip()
        if key and val and "\n" not in key and "\r" not in key and "\n" not in val and "\r" not in val:
            clean[key] = val
    return clean


def _write_pending_payload(payload: dict) -> Path | None:
    """Simpan payload (termasuk Cookie) ke berkas sementara privat di ~/.turbodl
    agar tidak terekspos di baris perintah proses saat auto-start."""
    try:
        base = Path.home() / ".turbodl"
        base.mkdir(parents=True, exist_ok=True)
        path = base / f"pending-{secrets.token_hex(8)}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path
    except OSError:
        return None


def handle_message(msg: dict) -> dict:
    """Proses satu pesan dari ekstensi browser dan kembalikan balasan JSON."""
    action = str(msg.get("action", "")).strip().lower()

    if action == "ping":
        return {
            "ok": True,
            "app": "PDM",
            "version": __version__,
            "running": ipc.is_running(),
        }

    if action == "focus":
        return _ensure_gui_or_forward({"action": "focus"}, [])

    if action == "add":
        url = str(msg.get("url", "")).strip()
        if not url.lower().startswith(("http://", "https://")):
            return {"ok": False, "error": "URL harus diawali http:// atau https://"}

        referer = str(msg.get("referer", "")).strip()
        filename = str(msg.get("filename", "")).strip()
        media = bool(msg.get("media", False))
        audio = bool(msg.get("audio", False))
        headers = _sanitize_headers(msg.get("headers"))

        payload = {
            "action": "add",
            "url": url,
            "referer": referer,
            "filename": filename,
            "media": media,
            "audio": audio,
            "headers": headers,
        }
        reply = ipc.send(payload)
        if reply and reply.get("ok"):
            return {"ok": True, "launched": False}

        # PDM belum berjalan: luncurkan GUI membawa payload lengkap.
        pending = _write_pending_payload(payload)
        if pending is not None:
            args = ["--pending-payload", str(pending)]
        else:
            args = ["--add", url]
            if referer:
                args.extend(["--referer", referer])
            if filename:
                args.extend(["--filename", filename])
            if media:
                args.append("--media")
            if audio:
                args.append("--audio")
        return _ensure_gui_or_forward(payload, args)

    return {"ok": False, "error": f"Aksi tidak dikenal: {action}"}


def main() -> int:
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    while True:
        try:
            msg = read_message(stdin)
        except Exception as exc:  # noqa: BLE001
            try:
                write_message(stdout, {"ok": False, "error": str(exc)})
            except OSError:
                pass
            return 1
        if msg is None:
            return 0
        try:
            reply = handle_message(msg)
        except Exception as exc:  # noqa: BLE001
            reply = {"ok": False, "error": str(exc)}
        try:
            write_message(stdout, reply)
        except OSError:
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
