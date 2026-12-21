"""Office sign-ins. Credential Manager first, then the token files already on the PC.

A token, refresh value, or passcode is never written to a log.
"""

from __future__ import annotations

import json
from pathlib import Path

from .config import ConfigError, data_dir

# Targets written by signin_setup.py, plus the names the daily jobs already used as files.
GRAPH_TARGETS = {
    "gc": "NobleMgrChecks-Graph-Gc",
    "kelly": "NobleMgrChecks-Graph-Kelly",
    "onedrive": "NobleMgrChecks-Graph-Onedrive",
    "george": "NobleMgrChecks-Graph-George",
}
GMAIL_TARGETS = {
    "wd": "NobleMgrChecks-Gmail-Wd",
    "receipts": "NobleMgrChecks-Gmail-Receipts",
}
GMAIL_FILES = {
    "wd": "gmail.json",
    "receipts": "gmail-receipts.json",
}
FIELD_LEDGER_TARGET = "NobleMgrChecks-FieldLedger"


class MemoryCredentialStore:
    """Test stand-in. The office PC uses Windows Credential Manager."""

    def __init__(self, items: dict[str, str] | None = None) -> None:
        self._items = dict(items or {})

    def read(self, target: str) -> str | None:
        value = self._items.get(target)
        return value or None

    def write(self, target: str, username: str, secret: str) -> None:
        del username
        self._items[target] = secret


def windows_credentials():
    return _WindowsCredentials()


def credential_store(store=None):
    if store is not None and hasattr(store, "read") and hasattr(store, "write"):
        return store
    return windows_credentials()


def graph_cache_text(account: str, store=None) -> tuple[str, str]:
    """Return (cache JSON, where it was read). Credential Manager wins over the file."""
    target = GRAPH_TARGETS.get(account)
    if target:
        saved = credential_store(store).read(target)
        if saved:
            return saved, "credential"
    path = graph_cache_path(account)
    if path.is_file():
        return path.read_text(encoding="utf-8"), "file"
    where = target or f"tokens/graph-{account}.json"
    raise ConfigError(
        f"No saved Microsoft sign-in for {account}. "
        f"Looked in Windows Credential Manager ({where}) and {path}. "
        "The daily job did not ask for a new sign-in."
    )


def save_graph_cache(account: str, text: str, source: str, store=None) -> None:
    if source == "credential":
        target = GRAPH_TARGETS[account]
        credential_store(store).write(target, account, text)
        return
    path = graph_cache_path(account)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def gmail_token_json(account: str, store=None) -> tuple[str, str]:
    """Return (authorized-user JSON, where it was read)."""
    if account not in GMAIL_FILES:
        raise ConfigError("Gmail sign-in is only for the WD mailbox or GC Receipts.")
    target = GMAIL_TARGETS[account]
    saved = credential_store(store).read(target)
    if saved:
        return saved, "credential"
    path = gmail_token_path(account)
    if path.is_file():
        return path.read_text(encoding="utf-8"), "file"
    raise ConfigError(
        f"No saved Google sign-in for {account}. "
        f"Looked in Windows Credential Manager ({target}) and {path}. "
        "The daily job did not ask for a new sign-in."
    )


def save_gmail_token(account: str, text: str, source: str, store=None) -> None:
    if source == "credential":
        credential_store(store).write(GMAIL_TARGETS[account], account, text)
        return
    path = gmail_token_path(account)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def field_ledger_passcode(store=None) -> str | None:
    """The passcode stays in memory. Callers must not log or print it.

    Windows Credential Manager wins. FIELD_LEDGER_PASSCODE is the fallback
    when that target is empty.
    """
    import os

    value = credential_store(store).read(FIELD_LEDGER_TARGET)
    if value is None:
        value = os.environ.get("FIELD_LEDGER_PASSCODE")
    if value is None:
        return None
    text = value.strip()
    return text or None


def graph_cache_path(account: str) -> Path:
    return data_dir() / "tokens" / f"graph-{account}.json"


def gmail_token_path(account: str) -> Path:
    return data_dir() / "tokens" / GMAIL_FILES[account]


def os_name() -> str:
    import os

    return os.name


def looks_like_json(text: str) -> bool:
    try:
        json.loads(text)
    except json.JSONDecodeError:
        return False
    return True


class _WindowsCredentials:
    def read(self, target: str) -> str | None:
        if os_name() != "nt":
            return None
        try:
            secret = _cred_read(target)
        except OSError:
            return None
        return secret or None

    def write(self, target: str, username: str, secret: str) -> None:
        _cred_write(target, username, secret)


def _cred_write(target: str, username: str, secret: str) -> None:
    import ctypes
    from ctypes import wintypes

    class CREDENTIAL(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_char)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    blob = secret.encode("utf-8")
    buffer = ctypes.create_string_buffer(blob)
    cred = CREDENTIAL()
    cred.Type = 1
    cred.TargetName = target
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))
    cred.Persist = 2
    cred.UserName = username
    if not ctypes.windll.advapi32.CredWriteW(ctypes.byref(cred), 0):
        raise ConfigError("Windows Credential Manager did not save the refreshed sign-in.")


def _cred_read(target: str) -> str:
    import ctypes
    from ctypes import wintypes

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class CREDENTIAL(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_char)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    pointer = ctypes.POINTER(CREDENTIAL)()
    if not ctypes.windll.advapi32.CredReadW(target, 1, 0, ctypes.byref(pointer)):
        raise OSError("not saved")
    try:
        cred = pointer.contents
        size = int(cred.CredentialBlobSize)
        return ctypes.string_at(cred.CredentialBlob, size).decode("utf-8") if size else ""
    finally:
        ctypes.windll.advapi32.CredFree(pointer)
