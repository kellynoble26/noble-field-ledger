"""Processed-message log and the open Needs Kelly items. Both stay off git."""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .models import Need


class Store:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.processed_path = directory / "processed.json"
        self.needs_path = directory / "needs-kelly.json"
        self.sweep_path = directory / "sweep.json"
        self._processed = _read(self.processed_path, {"messages": {}})
        self._needs = _read(self.needs_path, {"items": {}})
        self._sweep = _read(self.sweep_path, {})

    def processed(self, key: str) -> dict:
        return dict(self._processed["messages"].get(key) or {})

    def mark(self, key: str, field: str, when: datetime) -> None:
        row = dict(self._processed["messages"].get(key) or {})
        row[field] = when.astimezone(timezone.utc).isoformat()
        self._processed["messages"][key] = row
        _write(self.processed_path, self._processed)

    def upsert_need(self, item: Need) -> None:
        current = self._needs["items"].get(item.dedupe)
        if current and current.get("needed") == item.needed:
            return
        self._needs["items"][item.dedupe] = {
            "noticedAt": item.noticed_at.astimezone(timezone.utc).isoformat(),
            "mailbox": item.mailbox,
            "sender": item.sender,
            "subject": item.subject,
            "messageDate": item.message_date.astimezone(timezone.utc).isoformat(),
            "needed": item.needed,
            "reason": item.reason,
            "messageId": item.message_id,
        }
        _write(self.needs_path, self._needs)

    def needs(self) -> list[dict]:
        rows = list(self._needs["items"].values())
        rows.sort(key=lambda row: row.get("noticedAt") or "", reverse=True)
        return rows

    def set_sweep(self, payload: dict) -> None:
        self._sweep = payload
        _write(self.sweep_path, self._sweep)

    def sweep(self) -> dict:
        return dict(self._sweep)


def _read(path: Path, fallback: dict) -> dict:
    if not path.is_file():
        return json.loads(json.dumps(fallback))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return json.loads(json.dumps(fallback))
    return data if isinstance(data, dict) else json.loads(json.dumps(fallback))


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temp.replace(path)


def _process_running(pid: int) -> bool:
    """True when pid is a live process. A dead PID must not keep the lock."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _stale_lock(lock: Path) -> bool:
    """A lock is stale when its process is gone, or it has sat for more than two hours."""
    pid_text = ""
    try:
        pid_text = lock.read_text(encoding="utf-8").strip()
    except OSError:
        pid_text = ""
    if pid_text.isdigit() and not _process_running(int(pid_text)):
        return True
    try:
        age = datetime.now(timezone.utc) - datetime.fromtimestamp(lock.stat().st_mtime, timezone.utc)
    except OSError:
        return False
    return age > timedelta(hours=2)


@contextmanager
def run_lock(directory: Path):
    """One check at a time, so two overlapping runs cannot print the same invoice."""
    directory.mkdir(parents=True, exist_ok=True)
    lock = directory / "run.lock"
    if lock.exists() and _stale_lock(lock):
        lock.unlink(missing_ok=True)
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise BusyError("Another Noble Mgr Checks run is already going, so this one stopped.") from exc
    try:
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        yield
    finally:
        lock.unlink(missing_ok=True)


class BusyError(Exception):
    pass
