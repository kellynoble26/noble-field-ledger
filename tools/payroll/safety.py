"""Stops that apply even when a job is switched on."""

from __future__ import annotations

import re
from pathlib import Path


def blocked_google_drive(path: str | Path) -> str | None:
    """OneDrive is the only store. G:\\ and any My Drive folder are refused."""
    text = str(path).replace("/", "\\").casefold()
    if "my drive" in text or re.search(r"(^|\\)g:", text):
        return (
            f"Refused to save to {path}. Nothing was written. "
            "Reports go to OneDrive only. Google Drive, including G:\\My Drive, is not used."
        )
    return None
