"""Pemuatan dan penyimpanan preferensi pengguna ke JSON."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path


DEFAULT_FOLDER_NAME = "Palevi Download Manager"
_LEGACY_FOLDER_NAMES = ("TurboDL",)


def default_download_dir() -> Path:
    candidate = Path.home() / "Downloads"
    if candidate.exists():
        return candidate / DEFAULT_FOLDER_NAME
    return Path.home() / DEFAULT_FOLDER_NAME


def _legacy_default_dirs() -> set[Path]:
    dirs: set[Path] = set()
    for name in _LEGACY_FOLDER_NAMES:
        dirs.add(Path.home() / "Downloads" / name)
        dirs.add(Path.home() / name)
    return dirs


def config_path() -> Path:
    base = Path.home() / ".turbodl"
    base.mkdir(parents=True, exist_ok=True)
    return base / "settings.json"


@dataclass
class Settings:
    dest_dir: str = ""
    max_concurrent: int = 3
    connections_per_download: int = 8
    max_speed_bps: int = 0
    organize_by_category: bool = True
    verify_tls: bool = True
    show_download_info_popup: bool = True
    show_progress_popup: bool = True
    monitor_clipboard: bool = True
    minimize_to_tray: bool = True
    notify_on_complete: bool = True
    start_with_windows: bool = False
    schedule_start_enabled: bool = False
    schedule_start_time: str = "00:00"
    schedule_stop_enabled: bool = False
    schedule_stop_time: str = "06:00"
    # Alias kompatibilitas lama
    confirm_external_downloads: bool | None = None

    def __post_init__(self) -> None:
        if not self.dest_dir:
            self.dest_dir = str(default_download_dir())
        else:
            # Pengguna lama yang masih memakai folder bawaan "TurboDL" dipindah
            # ke folder bawaan baru; folder pilihan sendiri tidak disentuh.
            try:
                if Path(self.dest_dir) in _legacy_default_dirs():
                    self.dest_dir = str(default_download_dir())
            except (OSError, ValueError):
                pass
        if self.confirm_external_downloads is not None:
            self.show_download_info_popup = bool(self.confirm_external_downloads)
        else:
            self.confirm_external_downloads = self.show_download_info_popup

    @classmethod
    def load(cls) -> "Settings":
        path = config_path()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        # Abaikan kunci lama `confirm_external_downloads` bila `show_download_info_popup`
        # belum pernah diatur pengguna, agar popup bergaya IDM langsung aktif secara default.
        raw.pop("confirm_external_downloads", None)
        allowed = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in raw.items() if k in allowed})

    def save(self) -> None:
        try:
            data = asdict(self)
            data.pop("confirm_external_downloads", None)
            config_path().write_text(
                json.dumps(data, indent=2), encoding="utf-8"
            )
        except OSError:
            pass
