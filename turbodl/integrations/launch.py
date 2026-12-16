"""Peluncur utama Palevi Download Manager (PDM) — berfungsi baik dari kode sumber
maupun sebagai titik masuk binary `.exe` hasil PyInstaller.
"""

from __future__ import annotations

import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    _ROOT = str(Path(__file__).resolve().parents[2])
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)


def _entry() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--native-host":
        from turbodl.integrations.native_host import main as host_main

        return host_main()
    from turbodl.gui.app import main as gui_main

    return gui_main()


if __name__ == "__main__":
    raise SystemExit(_entry())
