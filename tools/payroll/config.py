"""Load the office-PC payroll config. Secrets stay in %LOCALAPPDATA%\\NobleMgrChecks."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_CLOCKSHARK_REPORT_DIR = r"C:\Users\kelly\OneDrive\Documents\ClockShark Weekly Time Reports"
DEFAULT_SUNDAY_TIME = "6:00pm"


class ConfigError(Exception):
    pass


@dataclass
class AppConfig:
    dry_run: bool = True
    workspace_dir: str = ""
    clockshark_report_dir: str = DEFAULT_CLOCKSHARK_REPORT_DIR
    clockshark_sunday_time: str = DEFAULT_SUNDAY_TIME
    using_defaults: bool = False

    def workspace(self) -> Path:
        if self.workspace_dir.strip():
            return Path(self.workspace_dir)
        return repo_root()


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def data_dir() -> Path:
    override = os.environ.get("NOBLE_MGR_HOME")
    if override:
        return Path(override)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "NobleMgrChecks"
    return Path.home() / "AppData" / "Local" / "NobleMgrChecks"


def config_path() -> Path:
    override = os.environ.get("NOBLE_MGR_CONFIG")
    if override:
        return Path(override)
    return data_dir() / "config.json"


def load_config(path: Path | None = None) -> AppConfig:
    target = path if path is not None else config_path()
    if not target.is_file():
        return AppConfig(using_defaults=True)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Could not read {target}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"{target} must be a JSON object.")
    return from_dict(raw)


def from_dict(raw: dict) -> AppConfig:
    clockshark = raw.get("clockshark") or {}
    if clockshark and not isinstance(clockshark, dict):
        raise ConfigError("clockshark must be an object.")
    report_dir = str(clockshark.get("reportDir") or DEFAULT_CLOCKSHARK_REPORT_DIR)
    sunday_time = str(clockshark.get("sundayTime") or DEFAULT_SUNDAY_TIME)
    return AppConfig(
        dry_run=bool(raw.get("dryRun", True)),
        workspace_dir=str(raw.get("workspaceDir") or ""),
        clockshark_report_dir=report_dir,
        clockshark_sunday_time=sunday_time,
    )


def actions_enabled(*, test: bool, live: bool, dry_run: bool) -> bool:
    """Writes stay off unless every gate is open."""
    if test or not live or dry_run:
        return False
    return True
