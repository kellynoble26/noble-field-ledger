"""Command line for ClockShark, Field Ledger, and Monday payroll."""

from __future__ import annotations

import argparse
import importlib.util
import sys
from datetime import datetime, timezone
from pathlib import Path

from .config import ConfigError, actions_enabled, data_dir, load_config, repo_root
from .state import BusyError, Store, run_lock

COMMANDS = ("clockshark-sunday", "field-ledger", "payroll")


def main(argv: list[str] | None = None, *, store=None, now=None, page=None, secrets=None) -> int:
    parser = argparse.ArgumentParser(
        description="Noble Field Ledger jobs. Dry run unless --live and dryRun is false.",
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=COMMANDS,
        help="clockshark-sunday, field-ledger, or payroll.",
    )
    parser.add_argument("--live", action="store_true", help="Write the OneDrive reports.")
    parser.add_argument("--debug", action="store_true", help="Save a ClockShark screenshot after every step.")
    parser.add_argument("--headed", action="store_true", help="Show the ClockShark browser window.")
    parser.add_argument("--check", action="store_true", help="Read-only setup, dependency, and config check.")
    if argv is None:
        argv = sys.argv[1:]
    args = parser.parse_args(list(argv))
    if args.check:
        return check_setup()
    if not args.command:
        parser.print_help()
        return 0
    try:
        config = load_config()
    except ConfigError as exc:
        print(exc)
        return 2
    except Exception as exc:
        print(exc)
        return 2
    moment = now or datetime.now(timezone.utc)
    live = actions_enabled(test=False, live=args.live, dry_run=config.dry_run)
    if args.live and config.dry_run:
        print("config dryRun is true, so nothing was written to OneDrive.")
    try:
        with run_lock(data_dir()):
            active_store = store or Store(data_dir())
            lines = _run(args, config, live, active_store, moment, page, secrets)
    except BusyError as exc:
        print(exc)
        return 1
    except Exception as exc:
        print(exc)
        return 1
    log = data_dir() / "logs" / f"{args.command}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    if args.command == "clockshark-sunday":
        from .clockshark_download import clockshark_run_failed

        if clockshark_run_failed(lines):
            return 1
    return 0


def _run(args, config, live, store, now, page, secrets) -> list[str]:
    if args.command == "clockshark-sunday":
        from .clockshark_download import run_sunday

        return run_sunday(
            config,
            store,
            now,
            live=live,
            page=page,
            secrets=secrets,
            debug=args.debug,
            headed=args.headed,
        )
    if args.command == "payroll":
        from .clockshark import run_clockshark

        return run_clockshark(config, store, now, live=live, mode="payroll")
    from .handoff_jobs import run_field_ledger_week

    return run_field_ledger_week(config, store, now, live=live)


def check_setup() -> int:
    """Read-only. Does not write logs, reports, or the sealed page."""
    problems: list[str] = []
    notes: list[str] = []
    root = repo_root()
    index = root / "index.html"
    nojekyll = root / ".nojekyll"
    if not index.is_file():
        problems.append(f"Sealed page not found: {index}")
    else:
        text = index.read_text(encoding="utf-8")
        if "AES-GCM" not in text or "PBKDF2" not in text:
            problems.append("index.html is not the sealed Field Ledger page.")
        else:
            notes.append(f"Sealed page: {index}")
    if not nojekyll.is_file():
        problems.append(f".nojekyll is missing next to {index}")
    else:
        notes.append(".nojekyll is present.")
    home = data_dir()
    notes.append(f"Office data folder: {home}")
    payroll = home / "payroll.json"
    rates = home / "rates.json"
    if payroll.is_file():
        notes.append(f"payroll.json: {payroll}")
    else:
        notes.append(f"payroll.json is not in {home} yet. Field Ledger will use empty defaults.")
    if rates.is_file():
        notes.append(f"rates.json: {rates}")
    else:
        notes.append(f"rates.json is not in {home} yet. ClockShark will use empty rates.")
    try:
        config = load_config()
    except Exception as exc:
        problems.append(str(exc))
        config = None
    if config is not None:
        notes.append(f"ClockShark report folder: {config.clockshark_report_dir}")
        notes.append(f"Sunday time: {config.clockshark_sunday_time} Arizona")
        if config.using_defaults:
            notes.append("No config.json was found. ClockShark defaults are in use.")
        if config.dry_run:
            notes.append("dryRun is true, so --live still stays a dry run.")
    from .office_tokens import FIELD_LEDGER_TARGET, field_ledger_passcode

    if field_ledger_passcode():
        notes.append(f"{FIELD_LEDGER_TARGET} is available. The value was not printed.")
    else:
        notes.append(
            f"{FIELD_LEDGER_TARGET} is not stored, and FIELD_LEDGER_PASSCODE is not set. "
            "The sealed page will not be rewritten."
        )
    for module, label in (
        ("openpyxl", "openpyxl (payment summary workbook)"),
        ("reportlab", "reportlab (contractor PDFs)"),
        ("pypdf", "pypdf (ClockShark PDF text)"),
        ("playwright", "playwright (ClockShark download)"),
        ("cryptography", "cryptography (sealed page)"),
    ):
        if importlib.util.find_spec(module) is None:
            notes.append(f"{label} is not installed.")
        else:
            notes.append(f"{label} is installed.")
    example = root / "config" / "payroll.example.json"
    if example.is_file():
        notes.append(f"Example payroll rules: {example}")
    else:
        problems.append(f"Missing {example}")
    for line in notes:
        print(line)
    if problems:
        for problem in problems:
            print(problem)
        return 1
    print("Setup looks ready. Passcodes and passwords were not printed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
