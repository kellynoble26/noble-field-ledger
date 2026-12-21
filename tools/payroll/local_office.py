"""Synced OneDrive folder helpers. Outlook mail is not used by payroll."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

ONEDRIVE_ROOT = Path(r"C:\Users\kelly\OneDrive")


def onedrive_root() -> Path:
    raw = os.environ.get("NOBLE_ONEDRIVE_ROOT", "").strip()
    if raw:
        return Path(raw)
    return ONEDRIVE_ROOT


def workbook_locked(path: Path) -> bool:
    """True when Excel has the workbook open, or Windows will not let this run write it."""
    lock = path.with_name("~$" + path.name)
    if lock.exists():
        return True
    if not path.is_file():
        return False
    try:
        with path.open("r+b"):
            return False
    except OSError:
        return True


def copy_backup(source: Path, backup: Path) -> None:
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, backup)
