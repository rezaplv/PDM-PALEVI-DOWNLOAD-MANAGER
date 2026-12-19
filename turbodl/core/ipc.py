"""IPC lokal: kirim URL ke PDM yang sedang berjalan (single instance).

Server hanya mendengarkan di 127.0.0.1 pada port acak, dan setiap pesan wajib
menyertakan token rahasia yang disimpan di berkas konfigurasi. Ini mencegah
proses lain di mesin yang sama menyuntikkan unduhan sembarangan.
"""

from __future__ import annotations

import json
import secrets
import socket
import socketserver
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

HOST = "127.0.0.1"
_RECV_LIMIT = 64 * 1024


def info_path() -> Path:
    base = Path.home() / ".turbodl"
    base.mkdir(parents=True, exist_ok=True)
    return base / "ipc.json"


@dataclass
class IpcInfo:
    port: int
    token: str


def _read_info() -> IpcInfo | None:
    try:
        raw = json.loads(info_path().read_text(encoding="utf-8"))
        return IpcInfo(port=int(raw["port"]), token=str(raw["token"]))
    except (OSError, ValueError, KeyError):
        return None


MessageHandler = Callable[[dict], dict]


class IpcServer:
    """Server TCP ringan; memanggil `handler(message)` untuk tiap permintaan."""

    def __init__(self, handler: MessageHandler) -> None:
        self._handler = handler
        self._token = secrets.token_hex(16)
        self._server: socketserver.ThreadingTCPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def token(self) -> str:
        return self._token

    @property
    def port(self) -> int:
        if self._server is None:
            return 0
        return self._server.server_address[1]

    def start(self) -> None:
        token = self._token
        handler = self._handler

        class _Handler(socketserver.StreamRequestHandler):
            timeout = 5.0

            def handle(self) -> None:
                try:
                    line = self.rfile.readline(_RECV_LIMIT)
                    if not line:
                        return
                    msg = json.loads(line.decode("utf-8"))
                    if not isinstance(msg, dict) or msg.get("token") != token:
                        self._reply({"ok": False, "error": "token tidak sah"})
                        return
                    result = handler(msg)
                    self._reply(result if isinstance(result, dict) else {"ok": True})
                except (ValueError, OSError) as exc:
                    self._reply({"ok": False, "error": str(exc)})

            def _reply(self, obj: dict) -> None:
                try:
                    self.wfile.write((json.dumps(obj) + "\n").encode("utf-8"))
                    self.wfile.flush()
                except OSError:
                    pass

        server = socketserver.ThreadingTCPServer((HOST, 0), _Handler)
        server.daemon_threads = True
        self._server = server
        self._thread = threading.Thread(
            target=server.serve_forever, name="tdl-ipc", daemon=True
        )
        self._thread.start()
        info_path().write_text(
            json.dumps({"port": self.port, "token": self._token}),
            encoding="utf-8",
        )

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        try:
            current = _read_info()
            if current is None or current.token == self._token:
                info_path().unlink()
        except OSError:
            pass


def send(message: dict, timeout: float = 3.0) -> dict | None:
    """Kirim pesan ke instance yang berjalan. None bila tak ada yang mendengar."""
    info = _read_info()
    if info is None:
        return None
    payload = dict(message)
    payload["token"] = info.token
    try:
        with socket.create_connection((HOST, info.port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
            buf = b""
            while b"\n" not in buf and len(buf) < _RECV_LIMIT:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf += chunk
            if not buf:
                return {"ok": True}
            return json.loads(buf.decode("utf-8"))
    except (OSError, ValueError):
        return None


def is_running() -> bool:
    """Apakah ada instance PDM yang menerima IPC saat ini."""
    return send({"action": "ping"}) is not None


def wait_for_ipc(timeout: float = 8.0, interval: float = 0.15) -> bool:
    """Tunggu sampai server IPC instance utama siap menerima pesan."""
    deadline = time.monotonic() + max(0.5, float(timeout))
    while time.monotonic() < deadline:
        if is_running():
            return True
        time.sleep(interval)
    return False


class InstanceLock:
    """Kunci single-instance tingkat OS (Windows Named Mutex + fallback)."""

    def __init__(self, name: str = r"Local\PaleviDownloadManagerSingleInstance") -> None:
        self._name = name
        self._handle = None
        self._held = False

    def acquire(self) -> bool:
        if self._held:
            return True
        if sys.platform.startswith("win"):
            try:
                import ctypes

                kernel32 = ctypes.windll.kernel32
                kernel32.CreateMutexW.argtypes = [
                    ctypes.c_void_p,
                    ctypes.c_int,
                    ctypes.c_wchar_p,
                ]
                kernel32.CreateMutexW.restype = ctypes.c_void_p
                handle = kernel32.CreateMutexW(None, False, self._name)
                err = kernel32.GetLastError()
                ERROR_ALREADY_EXISTS = 183
                if handle:
                    if err == ERROR_ALREADY_EXISTS:
                        kernel32.CloseHandle(ctypes.c_void_p(handle))
                        return False
                    self._handle = handle
                    self._held = True
                    return True
            except Exception:  # noqa: BLE001
                pass
        return True

    def release(self) -> None:
        if self._handle is not None and sys.platform.startswith("win"):
            try:
                import ctypes

                ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(self._handle))
            except Exception:  # noqa: BLE001
                pass
        self._handle = None
        self._held = False
