"""CLI pengelola integrasi PDM (Native Messaging & menu klik-kanan Windows).

Contoh:
    python -m turbodl.integrations status
    python -m turbodl.integrations install-context-menu
    python -m turbodl.integrations uninstall-context-menu
    python -m turbodl.integrations install-native-host --ext-id <32-char-id>
    python -m turbodl.integrations uninstall-native-host
"""

from __future__ import annotations

import argparse
import json
import sys

from .windows import (
    context_menu_status,
    extension_dir,
    install_context_menu,
    install_native_host,
    install_shortcuts,
    is_autostart_enabled,
    native_host_status,
    set_autostart,
    shortcuts_status,
    uninstall_context_menu,
    uninstall_native_host,
    uninstall_shortcuts,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="turbodl.integrations",
        description="Pasang/hapus integrasi browser dan menu klik-kanan Windows.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="tampilkan status pemasangan integrasi")
    sub.add_parser("install-context-menu", help="pasang menu klik-kanan Windows")
    sub.add_parser("uninstall-context-menu", help="hapus menu klik-kanan Windows")

    p_nh = sub.add_parser(
        "install-native-host", help="pasang Native Messaging Host untuk ekstensi browser"
    )
    p_nh.add_argument(
        "--ext-id",
        default="",
        help="ID ekstensi tambahan opsional (bila kosong, dideteksi otomatis)",
    )
    sub.add_parser("uninstall-native-host", help="hapus Native Messaging Host")
    sub.add_parser("install-shortcuts", help="buat shortcut Desktop & Start Menu berikon PDM")
    sub.add_parser("uninstall-shortcuts", help="hapus shortcut Desktop & Start Menu PDM")
    sub.add_parser("enable-autostart", help="jalankan PDM otomatis di tray saat Windows menyala")
    sub.add_parser("disable-autostart", help="matikan auto-start Windows")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "status":
            info = {
                "extension_dir": str(extension_dir()),
                "native_host": native_host_status(),
                "context_menu": context_menu_status(),
                "shortcuts": shortcuts_status(),
                "autostart": is_autostart_enabled(),
            }
            print(json.dumps(info, indent=2, ensure_ascii=False))
            return 0
        if args.cmd == "install-context-menu":
            entries = install_context_menu()
            print(f"Menu klik-kanan terpasang ({len(entries)} entri).")
            return 0
        if args.cmd == "uninstall-context-menu":
            uninstall_context_menu()
            print("Menu klik-kanan dihapus.")
            return 0
        if args.cmd == "install-native-host":
            res = install_native_host(args.ext_id)
            print("Native Messaging Host terpasang untuk:", ", ".join(res["browsers"]))
            print("Manifest Chromium:", res["chromium_manifest"])
            return 0
        if args.cmd == "uninstall-native-host":
            uninstall_native_host()
            print("Native Messaging Host dihapus.")
            return 0
        if args.cmd == "install-shortcuts":
            created = install_shortcuts()
            print("Shortcut dibuat:", ", ".join(created))
            return 0
        if args.cmd == "uninstall-shortcuts":
            uninstall_shortcuts()
            print("Shortcut dihapus.")
            return 0
        if args.cmd == "enable-autostart":
            set_autostart(True)
            print("Auto-start Windows diaktifkan.")
            return 0
        if args.cmd == "disable-autostart":
            set_autostart(False)
            print("Auto-start Windows dimatikan.")
            return 0
    except Exception as exc:  # noqa: BLE001
        print(f"Gagal: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
