"""ClockShark week math. Punches are not approved, edited, or paid."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import unicodedata
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from .config import AppConfig, data_dir
from .needs import publish
from .safety import blocked_google_drive
from .models import Need
from .state import Store

FUEL_NAMES = ("Cody McClary", "Andy Gomez")
FUEL_AMOUNT = 50
PAULINA = "Paulina Christina Moya"
PAULINA_LABEL = "A Angel Soto-Moya"
KEVIN = "Kevin Hollenbeck"
KEVIN_INACTIVE = date(2026, 11, 2)
# Hours stay out of pay totals. Their punches are listed at the bottom.
ASIDE = (
    frozenset({"george", "piekarski"}),
    frozenset({"nick", "sommer"}),
    frozenset({"nicholas", "sommer"}),
    frozenset({"manuel", "chaparro"}),
)


def convert_net_minutes(net_minutes: int) -> float:
    """Convert one punch. Leftover minutes map in six-minute bands."""
    if net_minutes < 0:
        net_minutes = 0
    hours = net_minutes // 60
    leftover = net_minutes % 60
    tenths = min(leftover // 6, 9)
    return hours + tenths / 10


def report_week(today: date, mode: str) -> tuple[date, date]:
    """Sunday report uses the week ending that Sunday. Monday pull uses the week that just ended."""
    if mode == "payroll":
        end = today - timedelta(days=(today.weekday() + 1) % 7)
    else:
        end = today + timedelta(days=(6 - today.weekday()) % 7)
    return end - timedelta(days=6), end


def week_ending_sunday(today: date) -> tuple[date, date]:
    """Monday through the most recent Sunday, including today when today is Sunday.

    A Sunday task that starts late on Monday still uses the week that just ended.
    """
    end = today - timedelta(days=(today.weekday() + 1) % 7)
    return end - timedelta(days=6), end


_HEADER_ALIASES = {
    "employee first name": "EmployeeFName",
    "first name": "EmployeeFName",
    "employeefname": "EmployeeFName",
    "employee last name": "EmployeeLName",
    "last name": "EmployeeLName",
    "employeelname": "EmployeeLName",
    "customer : job": "Customer: Job",
    "customer: job": "Customer: Job",
    "task": "Task",
    "start": "Start",
    "start time": "Start",
    "end": "End",
    "end time": "End",
    "minutesbreak": "MinutesBreak",
    "total break minutes": "MinutesBreak",
    "break minutes": "MinutesBreak",
    "minutestotal": "MinutesTotal",
    "total minutes (including break)": "MinutesTotal",
    "total minutes": "MinutesTotal",
    "notes": "Notes",
    "timesheet notes": "Notes",
    "gps": "GPS",
}


def parse_export(csv_text: str) -> list[dict]:
    reader = csv.DictReader(io.StringIO(csv_text))
    rows = []
    for raw in reader:
        rows.append(_canonical_row(raw))
    return rows


def _canonical_row(raw: dict) -> dict:
    """Map ClockShark's documented CSV labels onto the names the week math already uses."""
    out: dict[str, str] = {}
    paid = ""
    for key, value in raw.items():
        if not key:
            continue
        label = key.strip().casefold()
        text = (value or "").strip()
        if label in {"total paid minutes", "paid minutes"}:
            paid = text
            continue
        out[_HEADER_ALIASES.get(label, key.strip())] = text
    if "MinutesTotal" not in out and paid:
        try:
            brk = int(float(out.get("MinutesBreak") or 0))
            out["MinutesTotal"] = str(int(float(paid)) + brk)
        except ValueError:
            out["MinutesTotal"] = paid
    return out


def build_week(rows: list[dict], start: date, end: date, rates: dict) -> dict:
    punches = []
    aside = []
    skipped = []
    open_punches = []
    out_of_bounds = []
    missing_rates = []
    for raw in rows:
        first = _first(raw, "EmployeeFName", "FirstName", "First Name")
        last = _first(raw, "EmployeeLName", "LastName", "Last Name")
        name = f"{first} {last}".strip()
        if _is_paulina(name, raw):
            name = PAULINA
        start_text = _first(raw, "Start")
        end_text = _first(raw, "End")
        notes = _first(raw, "Notes")
        task = _first(raw, "Task")
        gps = _first(raw, "GPS")
        job = _first(raw, "Customer: Job", "Customer", "Job")
        started = _parse_start(start_text)
        if started is None or not (start <= started <= end):
            continue
        total = _minutes(_first(raw, "MinutesTotal"))
        brk = _minutes(_first(raw, "MinutesBreak"))
        net = total - brk
        if _is_aside(name):
            aside.append({
                "name": name,
                "job": job,
                "task": task,
                "start": start_text,
                "end": end_text,
                "net": net if end_text else "",
                "notes": notes,
            })
            continue
        if _missing_clock_in(notes, task, start_text):
            skipped.append(name or "Unknown")
            continue
        if not end_text:
            open_punches.append(name or "Unknown")
            continue
        if total <= 0 or net <= 0:
            skipped.append(name or "Unknown")
            continue
        if name.casefold() == KEVIN.casefold() and started >= KEVIN_INACTIVE:
            skipped.append(name)
            continue
        bounds = _out_of_bounds(notes, gps, task)
        punch = {
            "name": name,
            "job": job,
            "task": task,
            "start": start_text,
            "end": end_text,
            "break": brk,
            "net": net,
            "converted": convert_net_minutes(net),
            "started": started.isoformat(),
            "outOfBounds": bounds,
            "notes": notes,
        }
        punches.append(punch)
        if bounds:
            out_of_bounds.append(name)
    people: dict[str, list[dict]] = {}
    for punch in punches:
        people.setdefault(punch["name"], []).append(punch)
    summary = []
    paulina = []
    fuel_map = {key.casefold(): value for key, value in (rates.get("fuelStipend") or {}).items()}
    for name, person_punches in people.items():
        pay_hours = round(sum(item["converted"] for item in person_punches), 1)
        weekly = convert_net_minutes(sum(item["net"] for item in person_punches))
        rate = rate_for_week(rates.get("rates") or {}, name, start, rates.get("aliases"))
        if rate is None:
            missing_rates.append(name)
            rate = ""
        fuel = 0 if no_fuel_stipend(name) else (
            fuel_map.get(name.casefold(), 0) or (FUEL_AMOUNT if name.casefold() in {item.casefold() for item in FUEL_NAMES} else 0)
        )
        row = {
            "name": PAULINA_LABEL if name == PAULINA else name,
            "payHours": pay_hours,
            "weeklyHours": weekly,
            "rate": rate,
            "fuel": fuel,
            "punches": person_punches,
        }
        if name == PAULINA:
            paulina.append(row)
        else:
            summary.append(row)
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "summary": summary,
        "paulina": paulina,
        "aside": aside,
        "open": open_punches,
        "outOfBounds": out_of_bounds,
        "missingRates": missing_rates,
        "skipped": skipped,
    }


def write_workbook(path: Path, built: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    summary_rows = [
        ["Contractor", "Pay hours", "Weekly-total hours", "Rate", "Pay", "Fuel", "Note"]
    ]
    for index, row in enumerate(built["summary"], start=2):
        rate = row["rate"]
        summary_rows.append(
            [
                row["name"],
                row["payHours"],
                row["weeklyHours"],
                "" if rate == "" else rate,
                f'=IF(D{index}="", "", B{index}*D{index})',
                "",
                "",
            ]
        )
    for row in built["summary"]:
        if row["fuel"]:
            summary_rows.append([f"{row['name']} fuel stipend", "", "", "", "", row["fuel"], "Weekly fuel stipend"])
    punch_rows = [[
        "Contractor",
        "Job",
        "Task",
        "Start",
        "End",
        "Break minutes",
        "Net minutes",
        "Converted hours",
        "Out of bounds",
        "Notes",
    ]]
    for row in built["summary"]:
        for punch in row["punches"]:
            punch_rows.append([
                row["name"],
                punch["job"],
                punch["task"],
                punch["start"],
                punch["end"],
                punch["break"],
                punch["net"],
                punch["converted"],
                "Yes" if punch["outOfBounds"] else "",
                punch["notes"],
            ])
    if built.get("aside"):
        summary_rows.append([])
        summary_rows.append(["Not in pay totals", "", "", "", "", "", ""])
        summary_rows.append(["Contractor", "Job", "Task", "Start", "End", "Net minutes", "Notes"])
        for punch in built["aside"]:
            summary_rows.append([
                punch["name"],
                punch["job"],
                punch["task"],
                punch["start"],
                punch["end"],
                punch["net"],
                punch["notes"],
            ])
    _xlsx(path, [("Summary", summary_rows), ("Punches", punch_rows)])


def write_paulina(path: Path, built: dict) -> None:
    rows = [["Contractor", "Pay hours", "Weekly-total hours", "Start", "End", "Net minutes", "Notes"]]
    for row in built["paulina"]:
        for punch in row["punches"]:
            rows.append([
                PAULINA_LABEL,
                row["payHours"],
                row["weeklyHours"],
                punch["start"],
                punch["end"],
                punch["net"],
                punch["notes"],
            ])
    _xlsx(path, [(f"{built['start']} to {built['end']}"[:31], rows)])


def run_clockshark(
    config: AppConfig,
    store: Store,
    now: datetime,
    *,
    live: bool,
    mode: str,
    csv_text: str | None = None,
    output_dir: Path | None = None,
    rates: dict | None = None,
    week: tuple[date, date] | None = None,
) -> list[str]:
    if csv_text is None:
        csv_path = data_dir() / "clockshark-week.csv"
        if not csv_path.is_file():
            store.upsert_need(
                Need(
                    noticed_at=now,
                    mailbox="gc",
                    sender="Noble Mgr Checks",
                    subject="ClockShark export",
                    message_date=now,
                    needed=(
                        "No ClockShark time-entries file is on this PC. "
                        "Sign in once and save the export. Punches were not changed."
                    ),
                    reason="clockshark-missing",
                    message_id="clockshark-missing",
                )
            )
            publish(config, store, now)
            return ["ClockShark export is missing. Nothing was approved or edited."]
        csv_text = csv_path.read_text(encoding="utf-8")
    rate_table = rates if rates is not None else load_rates()
    start, end = week if week is not None else report_week(now.date(), mode)
    built = build_week(parse_export(csv_text), start, end, rate_table)
    folder = Path(output_dir) if output_dir else (
        Path(config.clockshark_report_dir) if live else data_dir() / "clockshark-preview"
    )
    refusal = blocked_google_drive(folder)
    if refusal:
        publish(config, store, now)
        return [refusal]
    folder.mkdir(parents=True, exist_ok=True)
    start_day = date.fromisoformat(built["start"])
    end_day = date.fromisoformat(built["end"])
    workbook = claim_new_file(folder / report_filename(start_day, end_day, now))
    write_workbook(workbook, built)
    lines = [
        "ClockShark report built. No punch was approved or edited. Nobody was paid.",
        f"Week {built['start']} to {built['end']}.",
        f"Workbook: {workbook}",
    ]
    if built["paulina"]:
        paulina_path = claim_new_file(folder / paulina_filename(start_day, end_day, now))
        write_paulina(paulina_path, built)
        lines.append(f"Paulina workbook: {paulina_path}")
    if not live:
        lines.append("Dry run. The OneDrive copy was not replaced.")
    for person in built["missingRates"]:
        needed = f"No hourly rate is on file for {person}. Pay was left blank."
        store.upsert_need(_flag(now, person, "missing-rate", needed))
        lines.append(needed)
    for person in built["open"]:
        needed = f"{person} is still clocked in. The open punch was not closed."
        store.upsert_need(_flag(now, person, "open-punch", needed))
        lines.append(needed)
    if built["outOfBounds"]:
        needed = "Out of bounds punches were counted: " + ", ".join(built["outOfBounds"]) + "."
        store.upsert_need(_flag(now, "bounds", "out-of-bounds", needed))
        lines.append(needed)
    publish(config, store, now)
    return lines


def no_fuel_stipend(name: str) -> bool:
    """Jose Luis Carranza is not on the fuel stipend. A configured amount is ignored."""
    text = unicodedata.normalize("NFKD", name or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    parts = set(re.findall(r"[a-z']+", text.casefold()))
    return "jose" in parts and "carranza" in parts


def rate_for_week(rates: dict, name: str, week_start: date, aliases: dict | None = None):
    """The rate in effect on the Monday of the week. A plain number applies to every week."""
    raw = _rate_entry(rates, name)
    if raw in (None, ""):
        alias = _rate_alias(aliases, name)
        if alias:
            raw = _rate_entry(rates, alias)
    if raw in (None, ""):
        return None
    if isinstance(raw, dict):
        return _rate_from_change(raw, week_start)
    if isinstance(raw, list):
        chosen = None
        chosen_on = None
        for item in raw:
            if not isinstance(item, dict):
                continue
            effective = _rate_day(item.get("effective") or item.get("effectiveFrom"))
            if effective is not None and effective > week_start:
                continue
            stamp = effective or date.min
            if chosen_on is None or stamp >= chosen_on:
                chosen = item.get("rate", item.get("amount"))
                chosen_on = stamp
        return _rate_number(chosen)
    return _rate_number(raw)


def _rate_entry(rates: dict, name: str):
    for key, value in (rates or {}).items():
        if str(key).casefold() == str(name).casefold():
            return value
    return None


def _rate_alias(aliases, name: str) -> str:
    """The payroll name a ClockShark name is an alias for (payroll.json aliases)."""
    if not isinstance(aliases, dict):
        return ""
    wanted = " ".join(str(name or "").replace("-", " ").split()).casefold()
    for key, value in aliases.items():
        if " ".join(str(key).replace("-", " ").split()).casefold() == wanted and value:
            return str(value)
    return ""


def _rate_from_change(raw: dict, week_start: date):
    effective = _rate_day(raw.get("effective") or raw.get("effectiveFrom"))
    current = raw.get("rate", raw.get("amount"))
    previous = raw.get("previous")
    if effective is not None and week_start < effective:
        return _rate_number(previous)
    return _rate_number(current)


def _rate_day(value) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _rate_number(value):
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def load_rates() -> dict:
    path = data_dir() / "rates.json"
    if not path.is_file():
        return {"rates": {}, "fuelStipend": {name: FUEL_AMOUNT for name in FUEL_NAMES}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"rates": {}, "fuelStipend": {name: FUEL_AMOUNT for name in FUEL_NAMES}}
    data.setdefault("rates", {})
    data.setdefault("fuelStipend", {name: FUEL_AMOUNT for name in FUEL_NAMES})
    # Name aliases (for example "Christian Blank" -> "Christian Ellis Blank") live in payroll.json.
    payroll_path = data_dir() / "payroll.json"
    if payroll_path.is_file():
        try:
            payroll = json.loads(payroll_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payroll = {}
        aliases = dict(data.get("aliases") or {}) if isinstance(data.get("aliases"), dict) else {}
        if isinstance(payroll, dict) and isinstance(payroll.get("aliases"), dict):
            aliases.update(payroll["aliases"])
        if aliases:
            data["aliases"] = aliases
    return data


def _flag(now: datetime, person: str, reason: str, needed: str) -> Need:
    return Need(
        noticed_at=now,
        mailbox="gc",
        sender="Noble Mgr Checks",
        subject=person,
        message_date=now,
        needed=needed,
        reason=reason,
        message_id=reason + "-" + re.sub(r"\s+", "-", person.lower()),
    )


def _first(raw: dict, *names: str) -> str:
    folded = {key.casefold(): value for key, value in raw.items()}
    for name in names:
        if name.casefold() in folded:
            return folded[name.casefold()]
    return ""


def _minutes(raw: str) -> int:
    if not raw:
        return 0
    try:
        return int(float(raw))
    except ValueError:
        return 0


def _parse_start(raw: str) -> date | None:
    for fmt in ("%Y-%m-%d %H:%M", "%m/%d/%Y %I:%M %p", "%m/%d/%Y %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def _missing_clock_in(notes: str, task: str, start: str) -> bool:
    blob = f"{notes} {task}".lower()
    return "missing clock in" in blob or not start


def _out_of_bounds(notes: str, gps: str, task: str) -> bool:
    return "out of bounds" in f"{notes} {gps} {task}".lower()


def _is_aside(name: str) -> bool:
    parts = set(re.findall(r"[a-z']+", name.casefold()))
    return any(pair <= parts for pair in ASIDE)


def _is_paulina(name: str, raw: dict) -> bool:
    """Paulina's own ClockShark user. Angel Soto Moya is a different person."""
    folded = " ".join(name.casefold().replace("-", " ").split())
    notes = " ".join(_first(raw, "Notes").casefold().replace("-", " ").split())
    if folded == PAULINA.casefold():
        return True
    return folded == "a angel soto moya" or "a angel soto moya" in notes


_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_TIME_TOKEN = r"\d{1,2}:\d{2}\s*[AP]M"
_DURATION = r"\d{1,2}:\d{2}"
_NO_BREAK = re.compile(
    rf"^(?:(?P<task>.*?)\s+)?(?P<inn>{_TIME_TOKEN})\s+[—–-]\s+[—–-]\s+[—–-]\s+(?P<out>{_TIME_TOKEN})\s+(?P<total>{_DURATION})\s*$"
)
_WITH_BREAK = re.compile(
    rf"^(?:(?P<task>.*?)\s+)?(?P<inn>{_TIME_TOKEN})\s+(?P<break_start>{_TIME_TOKEN})\s+"
    rf"(?P<break_end>{_TIME_TOKEN})\s+(?P<break_total>{_DURATION})\s+(?P<out>{_TIME_TOKEN})\s+(?P<total>{_DURATION})\s*$"
)


def parse_job_detail(text: str) -> list[dict]:
    """Read clock-in, clock-out, duration, job, and notes from a Job Detail report."""
    lines = [line.strip() for line in text.splitlines()]
    rows: list[dict] = []
    job_lines: list[str] = []
    current_job = ""
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.startswith("Date Employee"):
            if job_lines:
                current_job = " ".join(job_lines).strip()
            job_lines = []
            index += 1
            continue
        if _job_detail_noise(line):
            index += 1
            continue
        if line.startswith("Daily Total") or line.startswith("Grand Total") or line.startswith("Employee Total") or line.startswith("Task Total"):
            index = _skip_total_block(lines, index)
            job_lines = []
            continue
        if _shift_starts(line):
            row, index = _read_shift(lines, index, current_job)
            if row:
                rows.append(row)
            continue
        if line and not line.startswith("Notes:"):
            job_lines.append(line)
        index += 1
    return rows


def parse_timesheet_totals(text: str) -> dict[str, int]:
    """Raw week minutes from an Employee Timesheet: regular plus overtime plus double time."""
    totals: dict[str, int] = {}
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    current = ""
    for index, line in enumerate(lines):
        following = lines[index + 1 : index + 5]
        if re.match(r"^[A-Za-z][A-Za-z' .\-]{0,40},\s+[A-Za-z][A-Za-z' .\-]{0,40}$", line) and following and following[0] == "Customer:":
            current = _flip_name(line)
        match = re.match(r"^Week Total (Regular|Overtime|Doubletime)\s+(\d{1,3}:\d{2})\s*$", line)
        if match and current:
            totals[current] = totals.get(current, 0) + _hhmm_minutes(match.group(2))
    return totals


def compare_raw_totals(job_rows: list[dict], timesheet: dict[str, int]) -> list[str]:
    """Flag a contractor whose Job Detail minutes do not match the Timesheet week total."""
    job_minutes: dict[str, int] = {}
    for row in job_rows:
        name = f"{row.get('EmployeeFName', '')} {row.get('EmployeeLName', '')}".strip()
        if _is_paulina(name, row):
            name = PAULINA
        net = _minutes(row.get("MinutesTotal", "")) - _minutes(row.get("MinutesBreak", ""))
        job_minutes[name] = job_minutes.get(name, 0) + net
    notes = []
    names = set(job_minutes) | set(timesheet)
    for name in sorted(names):
        left = job_minutes.get(name)
        right = timesheet.get(name)
        if (left or 0) == (right or 0):
            continue
        if left != right:
            notes.append(
                f"Timesheet raw total for {name} is {_show_minutes(right)} "
                f"and the Job Detail total is {_show_minutes(left)}."
            )
    return notes


def run_stamp(when: datetime) -> str:
    """Arizona run time, as in '11-29 9-32 PM'. Windows file names cannot use a colon."""
    local = when.astimezone(ZoneInfo("America/Phoenix"))
    hour = int(local.strftime("%I"))
    return f"{local:%m-%d} {hour}-{local:%M} {local:%p}"


def _week_token(start: date, end: date) -> str:
    return f"{start:%m%d}to{end:%m%d}"


def job_detail_filename(start: date, end: date, when: datetime) -> str:
    return f"ClockShark JobDetail Rpt {_week_token(start, end)} ran {run_stamp(when)}.pdf"


def timesheet_filename(start: date, end: date, when: datetime) -> str:
    return f"EmployeeTimeSheets {_week_token(start, end)} ran {run_stamp(when)}.pdf"


def report_filename(start: date, end: date, when: datetime) -> str:
    return f"ClockShark Time Report {_week_token(start, end)} ran {run_stamp(when)}.xlsx"


def paulina_filename(start: date, end: date, when: datetime) -> str:
    return f"Paulina Christina Moya Time Report {_week_token(start, end)} ran {run_stamp(when)}.xlsx"


def claim_new_file(path: Path) -> Path:
    """Create an empty file this run may fill. An existing file is left closed."""
    number = 2
    candidate = path
    while True:
        try:
            fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            return candidate
        except FileExistsError:
            candidate = path.with_name(f"{path.stem} ({number}){path.suffix}")
            number += 1


# ClockShark Job Detail headings start with the company, then the job:
# "Noble Windows & Doors LLC:Noble W&D" and "Noble General Contracting:Noble GC:Noble Showrooom".
_KEEP_NOBLE_JOB = re.compile(
    r"Noble\s+W\s*&\s*D(?:\s+Shop)?\b|Noble\s+Showro+m\b|Noble\s+Office\b",
    re.I,
)


def _job_detail_noise(line: str) -> bool:
    if not line:
        return True
    # Company banners that start with "Noble " are report chrome. Customer: Job
    # headings such as "Noble Windows & Doors LLC:Noble W&D" and
    # "Noble Windows & Doors LLC:26-WD-..." are real jobs and must stay.
    noble_banner = (
        line.startswith("Noble ")
        and ":" not in line
        and "warehouse" not in line.casefold()
        and not _KEEP_NOBLE_JOB.search(line)
    )
    return (
        noble_banner
        or line.startswith("Job Detail")
        or line.startswith("Date Range:")
        or line.startswith("Generated:")
        or line.startswith("Powered by")
        or line.startswith("Date Employee")
        or bool(re.match(r"^Page\s+\d+(\s+of\s+\d+)?$", line, re.I))
    )


def _kept_job_heading(line: str) -> bool:
    folded = line.casefold()
    return (
        (line.startswith("Noble ") and (":" in line or "warehouse" in folded))
        or bool(_KEEP_NOBLE_JOB.search(line))
    )


def _skip_total_block(lines: list[str], index: int) -> int:
    index += 1
    while index < len(lines):
        line = lines[index].strip()
        if (
            _shift_starts(line)
            or line.startswith("Date Employee")
            or _kept_job_heading(line)
            or (line and not _total_line(line) and not _job_detail_noise(line))
        ):
            break
        index += 1
        if line.startswith("Powered by"):
            break
    return index


def _total_line(line: str) -> bool:
    return (
        line.startswith("Daily Total")
        or line.startswith("Grand Total")
        or line.startswith("Employee Total")
        or line.startswith("Task Total")
        or line.startswith("Total ")
        or bool(re.match(r"^.+\s+\d{1,3}:\d{2}$", line))
    )


def _shift_starts(line: str) -> bool:
    return bool(re.match(rf"^({'|'.join(_WEEKDAYS)})(?:\s+\d{{1,2}}/\d{{1,2}}/\d{{4}})?(?:\s+\S.*)?$", line))


def _read_shift(lines: list[str], index: int, job: str) -> tuple[dict | None, int]:
    line = lines[index].strip()
    match = re.match(rf"^({'|'.join(_WEEKDAYS)})(?:\s+(\d{{1,2}}/\d{{1,2}}/\d{{4}}))?(?:\s+(.*))?$", line)
    if not match:
        return None, index + 1
    date_text = match.group(2) or ""
    pending = (match.group(3) or "").strip()
    index += 1
    wrapped = _clock_suffix(pending) if pending else None
    inline_break = ""
    if not wrapped and pending and date_text:
        # Weekday, date, contractor, and a shift with a break all on one line.
        inline_break = _break_suffix(pending) or ""
        if inline_break:
            wrapped = (inline_break[0], "", "", "")
    if wrapped:
        lead, inn, out, total = wrapped
        index = _skip_page_break(lines, index)
        continuation = ""
        if not date_text and index < len(lines):
            dated = re.match(r"^(\d{1,2}/\d{1,2}/\d{4})(?:\s+(.*))?$", lines[index].strip())
            if dated:
                date_text = dated.group(1)
                continuation = (dated.group(2) or "").strip()
                index += 1
        first, last, task = _wrapped_name(lead, continuation)
        task_bits = [task] if task else []
        time_line = inline_break[1] if inline_break else f"{inn} — — — {out} {total}"
    else:
        first, last, task_bits, time_line, index, date_text = _read_shift_body(lines, index, pending, date_text)
    if not time_line or not date_text:
        return None, index
    clock = _NO_BREAK.match(time_line) or _WITH_BREAK.match(time_line)
    if not clock:
        return None, index
    inline_task = (clock.group("task") or "").strip()
    if inline_task:
        task_bits.append(inline_task)
    notes: list[str] = []
    # A page can break between a punch and its note (12/18 Matthew Laush, odometer 301197).
    note_index = _skip_page_break(lines, index)
    if note_index < len(lines) and lines[note_index].strip().startswith("Notes:"):
        index = note_index
    if index < len(lines) and lines[index].strip().startswith("Notes:"):
        notes.append(lines[index].strip()[6:].strip())
        index += 1
        while index < len(lines):
            index = _skip_page_break(lines, index)
            if index >= len(lines):
                break
            current = lines[index].strip()
            if _shift_starts(current) or current.startswith("Daily Total") or current.startswith("Grand Total"):
                break
            if current:
                notes.append(current)
            index += 1
    break_text = clock.groupdict().get("break_total") or "0:00"
    total_text = clock.group("total")
    if not first or not last:
        return None, index
    return {
        "EmployeeFName": first,
        "EmployeeLName": last,
        "Customer: Job": job,
        "Task": " ".join(task_bits),
        "Start": f"{date_text} {clock.group('inn')}",
        "End": f"{date_text} {clock.group('out')}",
        "MinutesBreak": str(_hhmm_minutes(break_text)),
        "MinutesTotal": str(_hhmm_minutes(total_text) + _hhmm_minutes(break_text)),
        "Notes": " ".join(notes).strip(),
        "GPS": "",
    }, index


def _read_shift_body(lines: list[str], index: int, pending: str, date_text: str):
    index = _skip_page_break(lines, index)
    if not date_text and index < len(lines) and re.match(r"^\d{1,2}/\d{1,2}/\d{4}$", lines[index].strip()):
        date_text = lines[index].strip()
        index += 1
    name_bits = [pending] if pending else []
    time_line = ""
    while not _person_complete(name_bits) and index < len(lines) and len(name_bits) < 3:
        index = _skip_page_break(lines, index)
        if index >= len(lines):
            break
        current = lines[index].strip()
        if not current:
            index += 1
            continue
        if _row_boundary(current):
            break
        if re.search(_TIME_TOKEN, current):
            person, remainder = _split_person_and_time(current)
            if person:
                name_bits = [person]
                time_line = remainder
                index += 1
            break
        if re.match(r"^[A-Za-z],", current) and name_bits:
            name_bits[-1] = name_bits[-1] + current
        else:
            name_bits.append(current)
        index += 1
    first, last, leftover = _peel_person(" ".join(name_bits))
    if leftover:
        task_bits_seed = [leftover]
    else:
        task_bits_seed = []
    task_bits: list[str] = list(task_bits_seed)
    while not time_line and index < len(lines):
        index = _skip_page_break(lines, index)
        if index >= len(lines):
            break
        current = lines[index].strip()
        if not current:
            index += 1
            continue
        if _row_boundary(current):
            break
        if _NO_BREAK.match(current) or _WITH_BREAK.match(current) or re.search(_TIME_TOKEN, current):
            time_line = current
            index += 1
            break
        task_bits.append(current)
        index += 1
    return first, last, task_bits, time_line, index, date_text


def _clock_suffix(text: str) -> tuple[str, str, str, str] | None:
    """Times already on the weekday line. The date may be on the next page."""
    match = re.match(
        rf"^(?P<lead>.*?)(?P<inn>{_TIME_TOKEN})\s+[—–-]\s+[—–-]\s+[—–-]\s+(?P<out>{_TIME_TOKEN})\s+(?P<total>{_DURATION})\s*$",
        text.strip(),
    )
    if not match or not match.group("lead").strip():
        return None
    return match.group("lead").strip(), match.group("inn"), match.group("out"), match.group("total")


def _break_suffix(text: str) -> tuple[str, str] | None:
    """Contractor and a shift with a break, all on the weekday-and-date line."""
    match = _WITH_BREAK.match(text.strip())
    if not match:
        return None
    task = (match.group("task") or "").strip()
    _first, last, _rest = _peel_person(task)
    if not last or "," not in task:
        return None
    return task, text.strip()[len(task):].strip()


def _wrapped_name(lead: str, continuation: str) -> tuple[str, str, str]:
    """'Soto Moya, General' plus 'Angel Labor' is Angel Soto Moya, General Labor."""
    lead = " ".join(lead.split())
    continuation = " ".join(continuation.split())
    if not continuation:
        return _peel_person(lead)
    if "," not in lead:
        return _peel_person(f"{lead} {continuation}")
    last, _, pre_task = lead.partition(",")
    first, _, post_task = continuation.partition(" ")
    task = " ".join(part for part in (pre_task.strip(), post_task.strip()) if part)
    return first.strip(), last.strip(), task


def _row_boundary(line: str) -> bool:
    return (
        _shift_starts(line)
        or line.startswith("Daily Total")
        or line.startswith("Grand Total")
        or line.startswith("Employee Total")
        or line.startswith("Task Total")
        or line.startswith("Date Employee")
        or line.startswith("Total ")
    )


def _skip_page_break(lines: list[str], index: int) -> int:
    """A punch can start on one page and finish on the next. Drop the footer and the repeated header."""
    while index < len(lines) and _job_detail_noise(lines[index].strip()):
        index += 1
    return index


def _split_person_and_time(line: str) -> tuple[str, str]:
    match = re.match(rf"^(.+?,\s+\S+)\s+(?=(?:.*\s)?{_TIME_TOKEN})(.*)$", line.strip())
    if not match:
        return "", ""
    return match.group(1).strip(), match.group(2).strip()


def _peel_person(text: str) -> tuple[str, str, str]:
    """'Gomez, Andy Demolition,' -> first Andy, last Gomez, leftover task words."""
    match = re.match(r"^(.+?),\s+(\S+)(?:\s+(.*))?$", " ".join(text.split()))
    if not match:
        return "", "", text.strip()
    return match.group(2), match.group(1).strip(), (match.group(3) or "").strip(" ,")


def _person_complete(bits: list[str]) -> bool:
    text = " ".join(bit.strip() for bit in bits if bit.strip())
    return bool(re.match(r"^.+,\s+\S+", text))


def _split_person(raw: str) -> tuple[str, str]:
    text = " ".join(raw.replace("\n", " ").split())
    if "," in text:
        last, _, first = text.partition(",")
        return first.strip(), last.strip()
    parts = text.split()
    if len(parts) >= 2:
        return parts[0], " ".join(parts[1:])
    return text, ""


def _flip_name(raw: str) -> str:
    first, last = _split_person(raw)
    name = f"{first} {last}".strip().replace("-", " ")
    name = " ".join(name.split())
    if _is_paulina(name, {}):
        return PAULINA
    return name


def _hhmm_minutes(raw: str) -> int:
    match = re.match(r"^(\d{1,3}):(\d{2})$", raw.strip())
    if not match:
        return 0
    return int(match.group(1)) * 60 + int(match.group(2))


def _show_minutes(minutes: int | None) -> str:
    if minutes is None:
        return "missing"
    return f"{minutes // 60}:{minutes % 60:02d}"


def write_xlsx(path: Path, sheets: list) -> None:
    """Write a workbook. A sheet may be (title, rows) or (title, rows, layout)."""
    _xlsx(path, sheets)


def _xlsx(path: Path, sheets: list) -> None:
    content_types = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
        '<Default Extension="xml" ContentType="application/xml"/>',
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
    ]
    overrides = []
    workbook_sheets = []
    rels = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">',
    ]
    files = {
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>"
        )
    }
    styled = _uses_styles(sheets)
    for index, item in enumerate(sheets, start=1):
        title, rows = item[0], item[1]
        layout = item[2] if len(item) > 2 else None
        content_types.append(
            f'<Override PartName="/xl/worksheets/sheet{index}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        )
        workbook_sheets.append(f'<sheet name="{_xml(title)}" sheetId="{index}" r:id="rId{index}"/>')
        rels.append(
            f'<Relationship Id="rId{index}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{index}.xml"/>'
        )
        files[f"xl/worksheets/sheet{index}.xml"] = _sheet(rows, layout)
    if styled:
        content_types.append(
            '<Override PartName="/xl/styles.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        )
        rels.append(
            '<Relationship Id="rIdStyles" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
            'Target="styles.xml"/>'
        )
        files["xl/styles.xml"] = _styles()
    content_types.append("</Types>")
    rels.append("</Relationships>")
    files["[Content_Types].xml"] = "".join(content_types)
    files["xl/_rels/workbook.xml.rels"] = "".join(rels)
    files["xl/workbook.xml"] = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        "<sheets>" + "".join(workbook_sheets) + "</sheets></workbook>"
    )
    page = "\n".join(files.values())
    if re.search(r"(?i)\bemployee\b", page):
        raise RuntimeError("The workbook used a word Kelly does not want contractors called.")
    if path.exists() and path.stat().st_size > 0:
        raise FileExistsError(f"Refusing to change {path.name}. It was already there.")
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as book:
        for name, body in files.items():
            book.writestr(name, body)


def _uses_styles(sheets: list) -> bool:
    for item in sheets:
        for row in item[1]:
            if any(isinstance(cell, tuple) for cell in row):
                return True
    return False


def _styles() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<numFmts count="2">'
        '<numFmt numFmtId="164" formatCode="0.00"/>'
        '<numFmt numFmtId="165" formatCode="$#,##0.00"/>'
        "</numFmts>"
        '<fonts count="3">'
        '<font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="16"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/></font>'
        "</fonts>"
        '<fills count="2"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="7">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
        '<xf numFmtId="165" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        '<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        '<xf numFmtId="164" fontId="2" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyFont="1"/>'
        '<xf numFmtId="165" fontId="2" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyFont="1"/>'
        "</cellXfs></styleSheet>"
    )


_CELL_STYLE = {
    "text": 0,
    "hours": 1,
    "money": 2,
    "title": 3,
    "header": 4,
    "section": 4,
    "hours_bold": 5,
    "money_bold": 6,
}


def _sheet(rows: list[list], layout: dict | None = None) -> str:
    if not layout:
        body = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>',
        ]
    else:
        body = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
            '<sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>',
        ]
        widths = layout.get("widths") or []
        if widths:
            cols = ["<cols>"]
            for index, width in enumerate(widths, start=1):
                cols.append(f'<col min="{index}" max="{index}" width="{width}" customWidth="1"/>')
            cols.append("</cols>")
            body.append("".join(cols))
        body.append("<sheetData>")
    for row_index, row in enumerate(rows, start=1):
        body.append(f'<row r="{row_index}">')
        for col_index, value in enumerate(row):
            body.append(_emit_cell(f"{_col(col_index)}{row_index}", value))
        body.append("</row>")
    body.append("</sheetData>")
    if layout and layout.get("landscape"):
        body.append(
            '<pageMargins left="0.5" right="0.5" top="0.6" bottom="0.5" header="0.3" footer="0.3"/>'
            '<pageSetup paperSize="1" orientation="landscape" fitToWidth="1" fitToHeight="0"/>'
        )
        header = layout.get("header")
        if header:
            body.append(f"<headerFooter><oddHeader>&amp;C {_xml(header)}</oddHeader></headerFooter>")
    body.append("</worksheet>")
    return "".join(body)


def _emit_cell(ref: str, value) -> str:
    if isinstance(value, tuple):
        return _styled_cell(ref, value)
    text = "" if value is None else str(value)
    if text.startswith("="):
        return f'<c r="{ref}"><f>{_xml(text[1:])}</f></c>'
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f'<c r="{ref}"><v>{value}</v></c>'
    return f'<c r="{ref}" t="inlineStr"><is><t>{_xml(text)}</t></is></c>'


def _styled_cell(ref: str, value: tuple) -> str:
    kind = value[0]
    payload = value[1] if len(value) > 1 else ""
    style_name = value[2] if len(value) > 2 else kind
    style = _CELL_STYLE.get(style_name, 0)
    if kind == "formula":
        return f'<c r="{ref}" s="{style}"><f>{_xml(str(payload))}</f></c>'
    if kind in ("hours", "money") and isinstance(payload, (int, float)) and not isinstance(payload, bool):
        return f'<c r="{ref}" s="{style}"><v>{payload}</v></c>'
    return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t>{_xml("" if payload is None else str(payload))}</t></is></c>'


def _col(index: int) -> str:
    letters = ""
    number = index + 1
    while number:
        number, remainder = divmod(number - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def _xml(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
