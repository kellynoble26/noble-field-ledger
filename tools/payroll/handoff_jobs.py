"""Field Ledger week publish. This does not print a passcode."""

from __future__ import annotations

from pathlib import Path

from .safety import blocked_google_drive


def run_field_ledger_week(config, store, now, *, live: bool) -> list[str]:
    """Publish the latest reconciled week on OneDrive. Never write an unlocked page to git."""
    from .clockshark import week_ending_sunday
    from .ledger_publish import _publish_sealed_page, week_already_published

    start, end = week_ending_sunday(now.date())
    if config is None:
        folder = None
    else:
        base = Path(config.clockshark_report_dir) if live else None
        folder = (base / "Field Ledger") if base is not None else None
    lines = [f"Field Ledger week {start.isoformat()} to {end.isoformat()}. Nobody was paid."]
    if folder is None:
        lines.append("Dry run. The published week file was not written.")
        lines.extend(_publish_sealed_page("", None, live=False, repo=None))
        return lines
    refusal = blocked_google_drive(folder)
    if refusal:
        return [refusal]
    found = week_already_published(folder, start, end)
    if found is None:
        lines.append("Field Ledger week was not published. No reconciled week page is in the Field Ledger folder.")
        lines.append("The week stays unpublished until the Sunday run reconciles it.")
        return lines
    lines.append(f"Field Ledger week published: {found}")
    inner = found.read_text(encoding="utf-8")
    lines.extend(_publish_sealed_page(inner, store, live=live, repo=None))
    return lines
