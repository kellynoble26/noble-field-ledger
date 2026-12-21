"""Slash dates for text Kelly reads. File names keep YYYY-MM-DD."""

from __future__ import annotations

from datetime import datetime


def slash_date(value: datetime) -> str:
    local = _local(value)
    return f"{local.month}/{local.day}/{local.year}"


def iso_to_slash(value: str | None) -> str:
    if not value:
        return "not printed"
    try:
        parsed = datetime.strptime(value[:10], "%Y-%m-%d")
    except ValueError:
        return "not printed"
    return f"{parsed.month}/{parsed.day}/{parsed.year}"


def slash_datetime(value: datetime) -> str:
    local = _local(value)
    hour = local.strftime("%I").lstrip("0") or "12"
    return f"{local.month}/{local.day}/{local.year} {hour}:{local.minute:02d} {local.strftime('%p')}"


def _local(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone()
