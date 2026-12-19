"""Pemasang integrasi Windows (Registry HKCU — tanpa perlu hak Administrator):
1. Native Messaging Host untuk Chrome, Edge, Brave, dan Firefox.
2. Menu klik-kanan Windows Explorer (background folder/desktop, berkas .url, berkas .txt).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import zlib
from pathlib import Path

NATIVE_HOST_NAME = "com.turbodl.host"
FIREFOX_EXTENSION_ID = "turbodl@local"

_CHROMIUM_REG_KEYS: dict[str, str] = {
    "Chrome": rf"Software\Google\Chrome\NativeMessagingHosts\{NATIVE_HOST_NAME}",
    "Edge": rf"Software\Microsoft\Edge\NativeMessagingHosts\{NATIVE_HOST_NAME}",
    "Brave": rf"Software\BraveSoftware\Brave-Browser\NativeMessagingHosts\{NATIVE_HOST_NAME}",
}
_FIREFOX_REG_KEY = rf"Software\Mozilla\NativeMessagingHosts\{NATIVE_HOST_NAME}"

_CONTEXT_MENU_ENTRIES: list[tuple[str, str, str]] = [
    # (subkey di bawah HKCU\Software\Classes, label menu, argumen launch.py)
    (
        r"Directory\Background\shell\PDMClipboard",
        "Unduh URL dari Clipboard (PDM)",
        "--from-clipboard",
    ),
    (
        r"InternetShortcut\shell\PDM",
        "Unduh dengan PDM",
        '--from-file "%1"',
    ),
    (
        r"SystemFileAssociations\.url\shell\PDM",
        "Unduh dengan PDM",
        '--from-file "%1"',
    ),
    (
        r"SystemFileAssociations\.txt\shell\PDM",
        "Unduh daftar URL dengan PDM",
        '--from-file "%1"',
    ),
]

# Kunci menu klik-kanan versi lama (sebelum ganti nama ke PDM) yang ikut dibersihkan.
_LEGACY_CONTEXT_MENU_KEYS: tuple[str, ...] = (
    r"Directory\Background\shell\TurboDLClipboard",
    r"InternetShortcut\shell\TurboDL",
    r"SystemFileAssociations\.url\shell\TurboDL",
    r"SystemFileAssociations\.txt\shell\TurboDL",
)

_EXT_ID_RE = re.compile(r"^[a-p]{32}$")


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def project_root() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def extension_dir() -> Path:
    direct = project_root() / "browser-extension"
    if direct.exists() or not is_frozen():
        return direct
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        bundled = Path(meipass) / "browser-extension"
        if bundled.exists():
            return bundled
    return direct


def native_host_dir() -> Path:
    base = Path.home() / ".turbodl" / "native-host"
    base.mkdir(parents=True, exist_ok=True)
    return base


def installed_extension_dir() -> Path:
    """Lokasi permanen ekstensi di drive sistem (C:) agar tidak terpengaruh
    keterlambatan mount drive sekunder (D:) saat Windows baru menyala."""
    return Path.home() / ".turbodl" / "browser-extension"


def ensure_installed_extension_dir() -> Path:
    """Salin/sinkronkan `browser-extension` ke drive sistem pengguna (`~/.turbodl/browser-extension`)."""
    src = extension_dir()
    dst = installed_extension_dir()
    if src.exists() and src.resolve() != dst.resolve():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dst, dirs_exist_ok=True)
        return dst
    return src


def _python_exe(*, windowless: bool = False) -> Path:
    exe = Path(sys.executable).resolve()
    if windowless and sys.platform.startswith("win"):
        candidate = exe.with_name("pythonw.exe")
        if candidate.exists():
            return candidate
    return exe


def _require_windows():
    if not sys.platform.startswith("win"):
        raise RuntimeError("Pemasangan registry ini hanya tersedia di Windows.")
    import winreg  # type: ignore[import-not-found]
    return winreg


def _delete_tree(winreg, root, subkey: str) -> None:
    try:
        with winreg.OpenKey(root, subkey, 0, winreg.KEY_ALL_ACCESS) as key:
            while True:
                try:
                    child = winreg.EnumKey(key, 0)
                except OSError:
                    break
                _delete_tree(winreg, root, f"{subkey}\\{child}")
        winreg.DeleteKey(root, subkey)
    except FileNotFoundError:
        pass


def _sha256_to_ext_id(raw: bytes) -> str:
    digest = hashlib.sha256(raw).digest()[:16]
    return "".join(
        chr(ord("a") + (b >> 4)) + chr(ord("a") + (b & 0x0F)) for b in digest
    )


def default_extension_ids() -> list[str]:
    """Hitung otomatis semua kemungkinan ID ekstensi bawaan (dari `key` manifest
    maupun dari path folder `browser-extension` untuk ekstensi yang sudah telanjur
    dimuat sebelum reload) sehingga pengguna tidak perlu salin-tempel ID manual.
    """
    ids: list[str] = []
    ext_path = extension_dir().resolve()
    manifest_file = ext_path / "manifest.json"
    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        key_b64 = str(manifest.get("key", "")).strip()
        if key_b64:
            der = base64.b64decode(key_b64)
            ids.append(_sha256_to_ext_id(der))
    except (OSError, ValueError):
        pass

    raw_paths = [str(ext_path)]
    inst_path = installed_extension_dir()
    if str(inst_path) not in raw_paths:
        raw_paths.append(str(inst_path))

    variants: list[str] = []
    for raw_path in raw_paths:
        variants.append(raw_path)
        if len(raw_path) >= 2 and raw_path[1] == ":":
            variants.append(raw_path[0].upper() + raw_path[1:])
            variants.append(raw_path[0].lower() + raw_path[1:])
        variants.append(raw_path.lower())

    for variant in variants:
        eid = _sha256_to_ext_id(variant.encode("utf-16-le"))
        if eid not in ids:
            ids.append(eid)
    return ids


def normalize_extension_ids(raw: str | list[str] | None) -> list[str]:
    """Ambil daftar ID ekstensi Chromium yang valid dari teks/daftar."""
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = re.split(r"[\s,;]+", raw.strip())
    else:
        parts = [str(p).strip() for p in raw]
    result: list[str] = []
    for item in parts:
        clean = item.strip().lower()
        if not clean:
            continue
        if clean.startswith("chrome-extension://"):
            clean = clean[len("chrome-extension://"):].strip("/")
        if not _EXT_ID_RE.match(clean):
            raise ValueError(
                f"ID ekstensi Chromium tidak valid: '{item}' "
                "(harus 32 huruf kecil a-p, atau kosongkan untuk deteksi otomatis)."
            )
        if clean not in result:
            result.append(clean)
    return result


# ---- Native Messaging Host -----------------------------------------------


def _write_native_host_files(extension_ids: list[str]) -> tuple[Path, Path, Path]:
    """Tulis wrapper .bat dan manifest JSON untuk Chromium & Firefox."""
    host_dir = native_host_dir()
    bat_path = host_dir / "turbodl-native-host.bat"
    chromium_manifest_path = host_dir / f"{NATIVE_HOST_NAME}.chromium.json"
    firefox_manifest_path = host_dir / f"{NATIVE_HOST_NAME}.firefox.json"

    if is_frozen():
        exe_dir = Path(sys.executable).resolve().parent
        host_exe = exe_dir / "pdm-native-host.exe"
        if host_exe.exists():
            bat_content = f'@echo off\r\n"{host_exe}"\r\n'
        else:
            bat_content = f'@echo off\r\n"{Path(sys.executable).resolve()}" --native-host\r\n'
    else:
        py_exe = _python_exe(windowless=False)  # WAJIB python.exe agar stdin/stdout aktif
        host_script = Path(__file__).resolve().with_name("native_host.py")
        bat_content = (
            "@echo off\r\n"
            f'"{py_exe}" -u "{host_script}"\r\n'
        )
    bat_path.write_text(bat_content, encoding="utf-8")

    chromium_manifest = {
        "name": NATIVE_HOST_NAME,
        "description": "PDM Native Messaging Host",
        "path": str(bat_path),
        "type": "stdio",
        "allowed_origins": [f"chrome-extension://{eid}/" for eid in extension_ids],
    }
    chromium_manifest_path.write_text(
        json.dumps(chromium_manifest, indent=2), encoding="utf-8"
    )

    firefox_manifest = {
        "name": NATIVE_HOST_NAME,
        "description": "PDM Native Messaging Host",
        "path": str(bat_path),
        "type": "stdio",
        "allowed_extensions": [FIREFOX_EXTENSION_ID],
    }
    firefox_manifest_path.write_text(
        json.dumps(firefox_manifest, indent=2), encoding="utf-8"
    )
    return bat_path, chromium_manifest_path, firefox_manifest_path


def install_native_host(extension_ids: str | list[str] | None = None) -> dict:
    """Pasang Native Messaging Host ke HKCU untuk Chrome, Edge, Brave, dan Firefox.

    Jika `extension_ids` dikosongkan, ID ekstensi dihitung otomatis dari
    `browser-extension/manifest.json` dan path folder ekstensi.
    """
    winreg = _require_windows()
    extra_ids = normalize_extension_ids(extension_ids)
    existing_ids = native_host_status().get("extension_ids", [])
    ids: list[str] = []
    for eid in (*default_extension_ids(), *extra_ids, *existing_ids):
        if _EXT_ID_RE.match(eid) and eid not in ids:
            ids.append(eid)
    if not ids:
        raise ValueError("Tidak dapat menentukan ID ekstensi Chromium.")

    bat_path, chromium_manifest, firefox_manifest = _write_native_host_files(ids)

    registered: list[str] = []
    for browser, reg_path in _CHROMIUM_REG_KEYS.items():
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, reg_path) as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, str(chromium_manifest))
        registered.append(browser)

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _FIREFOX_REG_KEY) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, str(firefox_manifest))
    registered.append("Firefox")

    return {
        "browsers": registered,
        "extension_ids": ids,
        "bat_path": str(bat_path),
        "chromium_manifest": str(chromium_manifest),
        "firefox_manifest": str(firefox_manifest),
    }


def uninstall_native_host() -> None:
    """Hapus registrasi Native Messaging Host dari HKCU dan berkas pendukungnya."""
    winreg = _require_windows()
    for reg_path in (*_CHROMIUM_REG_KEYS.values(), _FIREFOX_REG_KEY):
        _delete_tree(winreg, winreg.HKEY_CURRENT_USER, reg_path)
    host_dir = native_host_dir()
    for name in (
        "turbodl-native-host.bat",
        f"{NATIVE_HOST_NAME}.chromium.json",
        f"{NATIVE_HOST_NAME}.firefox.json",
    ):
        try:
            (host_dir / name).unlink()
        except OSError:
            pass


def native_host_status() -> dict:
    """Periksa apakah Native Messaging Host sudah terpasang dan baca ID ekstensinya."""
    if not sys.platform.startswith("win"):
        return {"installed": False, "browsers": [], "extension_ids": []}
    import winreg  # type: ignore[import-not-found]

    browsers: list[str] = []
    manifest_path: str = ""
    for browser, reg_path in _CHROMIUM_REG_KEYS.items():
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_path) as key:
                val, _ = winreg.QueryValueEx(key, "")
                if val and Path(val).exists():
                    browsers.append(browser)
                    if not manifest_path:
                        manifest_path = val
        except OSError:
            pass

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _FIREFOX_REG_KEY) as key:
            val, _ = winreg.QueryValueEx(key, "")
            if val and Path(val).exists():
                browsers.append("Firefox")
    except OSError:
        pass

    ext_ids: list[str] = []
    if manifest_path:
        try:
            data = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
            for origin in data.get("allowed_origins", []):
                if isinstance(origin, str) and origin.startswith("chrome-extension://"):
                    ext_ids.append(origin[len("chrome-extension://"):].strip("/"))
        except (OSError, ValueError):
            pass

    return {
        "installed": bool(browsers),
        "browsers": browsers,
        "extension_ids": ext_ids,
        "manifest_path": manifest_path,
    }


def ensure_native_host_installed() -> bool:
    """Pastikan Native Messaging Host terdaftar otomatis dengan semua ID bawaan.

    Aman dipanggil setiap aplikasi dibuka; tidak melempar galat bila bukan Windows
    atau bila akses registry dibatasi.
    """
    if not sys.platform.startswith("win"):
        return False
    try:
        ensure_installed_extension_dir()
        st = native_host_status()
        needed = set(default_extension_ids())
        current = set(st.get("extension_ids", []))
        if st.get("installed") and needed.issubset(current):
            return True
        install_native_host()
        return True
    except Exception:  # noqa: BLE001
        return False


# ---- Menu Klik-Kanan Windows ---------------------------------------------


def install_context_menu() -> list[str]:
    """Pasang menu klik-kanan Windows di HKCU\\Software\\Classes (tanpa admin)."""
    winreg = _require_windows()
    pyw = _python_exe(windowless=True)
    launcher = Path(__file__).resolve().with_name("launch.py")
    installed: list[str] = []

    # Bersihkan entri lama bernama TurboDL agar tidak muncul menu ganda.
    for legacy in _LEGACY_CONTEXT_MENU_KEYS:
        _delete_tree(winreg, winreg.HKEY_CURRENT_USER, rf"Software\Classes\{legacy}")

    ico = str(ensure_app_ico())
    for subkey, label, args in _CONTEXT_MENU_ENTRIES:
        full_key = rf"Software\Classes\{subkey}"
        if is_frozen():
            cmd = f'"{Path(sys.executable).resolve()}" {args}'
        else:
            cmd = f'"{pyw}" "{launcher}" {args}'
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, full_key) as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, label)
            winreg.SetValueEx(key, "Icon", 0, winreg.REG_SZ, ico)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{full_key}\command") as cmd_key:
            winreg.SetValueEx(cmd_key, "", 0, winreg.REG_SZ, cmd)
        installed.append(label)

    return installed


def uninstall_context_menu() -> None:
    """Hapus semua entri menu klik-kanan PDM dari HKCU."""
    winreg = _require_windows()
    keys = [subkey for subkey, _, _ in _CONTEXT_MENU_ENTRIES]
    keys.extend(_LEGACY_CONTEXT_MENU_KEYS)
    for subkey in keys:
        _delete_tree(winreg, winreg.HKEY_CURRENT_USER, rf"Software\Classes\{subkey}")


def context_menu_status() -> dict:
    """Periksa status pemasangan menu klik-kanan Windows."""
    if not sys.platform.startswith("win"):
        return {"installed": False, "entries": []}
    import winreg  # type: ignore[import-not-found]

    present: list[str] = []
    for subkey, label, _ in _CONTEXT_MENU_ENTRIES:
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, rf"Software\Classes\{subkey}\command"
            ) as key:
                val, _ = winreg.QueryValueEx(key, "")
                if val:
                    present.append(label)
        except OSError:
            pass
    return {
        "installed": len(present) == len(_CONTEXT_MENU_ENTRIES),
        "partial": 0 < len(present) < len(_CONTEXT_MENU_ENTRIES),
        "entries": present,
    }


# ---- Ikon Resmi (.ico), Shortcut Desktop/Start Menu, Auto-Start, Power ----

_RUN_REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_VALUE_NAME = "PaleviDownloadManager"
SHORTCUT_FILENAME = "Palevi Download Manager.lnk"


def _make_logo_png_bytes(size: int) -> bytes:
    """Render PNG 32-bit RGBA ikon sapphire-cyan PDM tanpa dependensi eksternal."""
    raw = bytearray()
    cx = (size - 1) / 2.0
    cy = (size - 1) / 2.0
    half_inner = size * 0.28
    corner_r = size * 0.20

    for y in range(size):
        raw.append(0)  # filter byte None
        t = y / max(1, size - 1)
        # Gradien sapphire -> royal blue (#38BDF8 -> #2563EB -> #1E3A8A)
        if t < 0.45:
            u = t / 0.45
            br = int(56 + (37 - 56) * u)
            bg = int(189 + (99 - 189) * u)
            bb = int(248 + (235 - 248) * u)
        else:
            u = (t - 0.45) / 0.55
            br = int(37 + (30 - 37) * u)
            bg = int(99 + (58 - 99) * u)
            bb = int(235 + (138 - 235) * u)

        ny = (y - cy) / size
        for x in range(size):
            dx = max(0.0, abs(x - cx) - half_inner)
            dy = max(0.0, abs(y - cy) - half_inner)
            dist = (dx * dx + dy * dy) ** 0.5
            if dist > corner_r + 0.75:
                raw.extend((0, 0, 0, 0))
                continue
            alpha = 255
            if dist > corner_r - 0.75:
                alpha = max(0, min(255, int((corner_r + 0.75 - dist) / 1.5 * 255)))

            nx = (x - cx) / size
            stem = abs(nx) <= 0.085 and -0.29 <= ny <= 0.05
            head = (-0.03 <= ny <= 0.21) and (abs(nx) <= (0.21 - ny) * 1.05)
            bar = abs(nx) <= 0.24 and 0.25 <= ny <= 0.325
            if stem or head or bar:
                raw.extend((255, 255, 255, alpha))
            else:
                raw.extend((br, bg, bb, alpha))

    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack("!I", len(payload)) + tag + payload + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), 9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )


def build_ico_bytes(sizes: tuple[int, ...] = (16, 32, 48, 256)) -> bytes:
    """Bangun berkas .ico multi-resolusi berbasis frame PNG 32-bit."""
    frames = [(sz, _make_logo_png_bytes(sz)) for sz in sizes]
    header = struct.pack("<HHH", 0, 1, len(frames))
    entries = bytearray()
    blobs = bytearray()
    offset = 6 + 16 * len(frames)
    for sz, png in frames:
        dim = 0 if sz >= 256 else sz
        entries.extend(
            struct.pack(
                "<BBBBHHII",
                dim,
                dim,
                0,
                0,
                1,
                32,
                len(png),
                offset,
            )
        )
        blobs.extend(png)
        offset += len(png)
    return header + bytes(entries) + bytes(blobs)


def app_ico_path() -> Path:
    assets_dir = project_root() / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    return assets_dir / "pdm.ico"


def ensure_app_ico() -> Path:
    """Pastikan berkas ikon resmi `assets/pdm.ico` sudah tersedia di disk."""
    target = app_ico_path()
    if not target.exists() or target.stat().st_size < 512:
        target.write_bytes(build_ico_bytes())
    return target


def set_autostart(enabled: bool) -> None:
    """Aktifkan atau matikan fitur jalankan otomatis PDM saat Windows menyala."""
    winreg = _require_windows()
    if is_frozen():
        cmd = f'"{Path(sys.executable).resolve()}" --tray'
    else:
        pyw = _python_exe(windowless=True)
        launcher = Path(__file__).resolve().with_name("launch.py")
        cmd = f'"{pyw}" "{launcher}" --tray'
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN_REG_KEY) as key:
        if enabled:
            winreg.SetValueEx(key, _RUN_VALUE_NAME, 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(key, _RUN_VALUE_NAME)
            except FileNotFoundError:
                pass


def is_autostart_enabled() -> bool:
    if not sys.platform.startswith("win"):
        return False
    import winreg  # type: ignore[import-not-found]

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_REG_KEY) as key:
            val, _ = winreg.QueryValueEx(key, _RUN_VALUE_NAME)
            return bool(val)
    except OSError:
        return False


def _known_windows_folder(folder_name: str) -> Path:
    """Ambil lokasi Desktop atau Start Menu pengguna aktif (mendukung OneDrive Desktop)."""
    if sys.platform.startswith("win"):
        try:
            import winreg  # type: ignore[import-not-found]

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            ) as key:
                raw, _ = winreg.QueryValueEx(key, folder_name)
                expanded = os.path.expandvars(str(raw))
                if expanded:
                    return Path(expanded)
        except OSError:
            pass
    if folder_name == "Desktop":
        return Path.home() / "Desktop"
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def shortcut_paths() -> dict[str, Path]:
    return {
        "desktop": _known_windows_folder("Desktop") / SHORTCUT_FILENAME,
        "start_menu": _known_windows_folder("Programs") / SHORTCUT_FILENAME,
    }


def install_shortcuts(*, desktop: bool = True, start_menu: bool = True) -> list[str]:
    """Buat shortcut resmi berikon PDM (.lnk) di Desktop & Start Menu tanpa terminal hitam."""
    if not sys.platform.startswith("win"):
        raise RuntimeError("Pembuatan shortcut .lnk hanya didukung di Windows.")
    ico = ensure_app_ico()
    workdir = project_root()
    if is_frozen():
        target_bin = str(Path(sys.executable).resolve())
        target_args = ""
    else:
        target_bin = str(_python_exe(windowless=True))
        target_args = f'"{Path(__file__).resolve().with_name("launch.py")}"'
    paths = shortcut_paths()

    targets: list[Path] = []
    if desktop:
        targets.append(paths["desktop"])
    if start_menu:
        targets.append(paths["start_menu"])
    if not targets:
        return []

    def _ps_escape(val: str) -> str:
        return val.replace("'", "''")

    lines = ["$ws = New-Object -ComObject WScript.Shell"]
    for lnk in targets:
        lnk.parent.mkdir(parents=True, exist_ok=True)
        lines.extend(
            [
                f"$s = $ws.CreateShortcut('{_ps_escape(str(lnk))}')",
                f"$s.TargetPath = '{_ps_escape(target_bin)}'",
                f"$s.Arguments = '{_ps_escape(target_args)}'",
                f"$s.WorkingDirectory = '{_ps_escape(str(workdir))}'",
                f"$s.IconLocation = '{_ps_escape(str(ico))},0'",
                "$s.Description = 'Palevi Download Manager (PDM)'",
                "$s.Save()",
            ]
        )
    script = "; ".join(lines)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        timeout=15,
        creationflags=flags,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "Gagal membuat shortcut Windows.")
    return [str(t) for t in targets if t.exists()]


def uninstall_shortcuts() -> None:
    for p in shortcut_paths().values():
        try:
            p.unlink()
        except OSError:
            pass


def shortcuts_status() -> dict:
    paths = shortcut_paths()
    d_ok = paths["desktop"].exists()
    s_ok = paths["start_menu"].exists()
    return {
        "desktop": d_ok,
        "start_menu": s_ok,
        "installed": d_ok or s_ok,
        "desktop_path": str(paths["desktop"]),
        "start_menu_path": str(paths["start_menu"]),
        "ico_path": str(app_ico_path()),
    }


def trigger_system_power_action(action: str) -> bool:
    """Jalankan aksi daya setelah semua unduhan selesai: 'sleep' atau 'shutdown'."""
    mode = (action or "").strip().lower()
    if mode == "sleep":
        if sys.platform.startswith("win"):
            try:
                import ctypes

                # SetSuspendState(Hibernate=0, ForceCritical=0, DisableWakeEvent=0)
                ctypes.windll.powrprof.SetSuspendState(0, 0, 0)
                return True
            except Exception:  # noqa: BLE001
                return False
        return False
    if mode == "shutdown":
        if sys.platform.startswith("win"):
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.Popen(
                [
                    "shutdown",
                    "/s",
                    "/t",
                    "5",
                    "/c",
                    "Palevi Download Manager: Semua unduhan telah selesai.",
                ],
                creationflags=flags,
            )
            return True
        return False
    return False
