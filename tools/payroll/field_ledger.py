"""Field Ledger test review for one Monday-Sunday week.

Reads the Job Detail text already parsed for the Sunday run. Does not publish,
and does not open the live Field Ledger site. Rates stay in the local payroll file.
"""

from __future__ import annotations

import html
import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from zoneinfo import ZoneInfo

from .clockshark import (
    ASIDE,
    claim_new_file,
    no_fuel_stipend,
    parse_job_detail,
    parse_timesheet_totals,
    rate_for_week,
    run_stamp,
)
from .config import data_dir
from .safety import blocked_google_drive

WD_RE = re.compile(
    r"26\s*-\s*WD|WD\s*-\s*26|26\s*-\s*WS|W\s*/\s*D|Noble\s+W\s*&\s*D|"
    r"Noble\s+Windows\s*&\s*Doors|Shaw\s+Butte|Andrew\s+Kelley"
    r"|Clayton|Jordan\s+and\s+Clayton\s+Hill"
    # Kelly (12/21/2026): 10130 E Larkspur Dr (Betancourt / Betandourt) is a WD job.
    # The parser drops the "Noble Windows & Doors LLC:26-WD-BETANDOURT..." header line,
    # so only the street address is left on these punches.
    r"|10130\s*E\.?\s*Larkspur|Larkspur|Betandourt|Betancourt|Beta[bn]court",
    re.I,
)
GC26_RE = re.compile(r"26\s*-\s*GC", re.I)
_WD_SHOP = re.compile(r"noble\s+(?:w\s*&\s*d|windows)", re.I)
_SPECIFIC_WD_JOB = re.compile(r"26\s*-\s*wd|wd\s*-\s*\d", re.I)
MILE_RE = re.compile(r"(?<![\d.])(\d{1,4}(?:\.\d+)?)\s*miles?\b", re.I)
# Six-digit odometer readings may sit against punctuation with no space
# (Matthew Laush, Tue 12/22: "office.301506"). A digit or a decimal fraction
# still does not start or end a reading.
PAIR_RE = re.compile(r"(?<!\d)(?<!\d\.)(\d{5,6})\s*[-–—]\s*(\d{5,6})(?!\d)(?!\.\d)")
SINGLE_RE = re.compile(r"(?<!\d)(?<!\d\.)(\d{5,6})(?!\d)(?!\.\d)")
BONUS_RE = re.compile(r"\$(\d+(?:\.\d{1,2})?)\s*bonus\b", re.I)


def tenth_once(minutes: int) -> float:
    """One h:mm converted on the tenths table. 36:14 becomes 36.2. Never divide by 60."""
    hours, leftover = divmod(int(minutes), 60)
    return round(hours + (leftover // 6) / 10, 1)


def q2(value) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def money(value) -> str:
    if value is None:
        return "—"
    sign = "-" if value < 0 else ""
    return f"{sign}${abs(value):,.2f}"


def deduction(amount) -> str:
    if not amount:
        return money(0)
    return money(-abs(amount))


def hmm(minutes: int) -> str:
    hours, mins = divmod(int(minutes), 60)
    return f"{hours}:{mins:02d}"


def load_payroll(directory: Path | None = None) -> dict:
    """Merge rates.json and payroll.json. payroll.json wins when both set a key."""
    folder = directory or data_dir()
    merged = _empty_payroll()
    for name in ("rates.json", "payroll.json"):
        path = folder / name
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(raw, dict):
            _merge(merged, raw)
    return merged


def _empty_payroll() -> dict:
    return {
        "rates": {},
        "assurity": {},
        "assurityNotes": {},
        "fuelStipend": {},
        "mileageRates": {"companyTruck": 0.60, "personalTruck": 0.76, "odometerCompanyMiles": 300000},
        "mileage": {"companyTruck": [], "odometerRule": []},
        "alwaysWd": [],
        "flatWeek": {},
        "addOns": [],
        "weeklyBonus": {"label": "Thanksgiving bonus", "amount": 0, "includeNoHours": []},
        "oneOff": [],
        "aliases": {},
        "asideHosts": [],
    }


def _merge(base: dict, raw: dict) -> None:
    for key in ("rates", "assurity", "assurityNotes", "fuelStipend", "aliases", "flatWeek"):
        if isinstance(raw.get(key), dict):
            base[key].update(raw[key])
    if isinstance(raw.get("mileageRates"), dict):
        base["mileageRates"].update(raw["mileageRates"])
    if isinstance(raw.get("mileage"), dict):
        for side in ("companyTruck", "odometerRule"):
            if isinstance(raw["mileage"].get(side), list):
                base["mileage"][side] = list(raw["mileage"][side])
    if isinstance(raw.get("alwaysWd"), list):
        base["alwaysWd"] = list(raw["alwaysWd"])
    if isinstance(raw.get("addOns"), list):
        base["addOns"] = list(raw["addOns"])
    if isinstance(raw.get("weeklyBonus"), dict):
        base["weeklyBonus"].update(raw["weeklyBonus"])
    if isinstance(raw.get("oneOff"), list):
        base["oneOff"] = list(raw["oneOff"])
    if isinstance(raw.get("asideHosts"), list):
        base["asideHosts"] = list(raw["asideHosts"])


def _fold_hyphen(name: str) -> str:
    """Soto-Moya and Soto Moya are the same name."""
    return re.sub(r"\s+", " ", (name or "").replace("-", " ")).strip()


def _canon(name: str, payroll: dict) -> str:
    """Map a ClockShark name to the payroll name. 'Last, First' and 'First Last' both match."""
    text = _fold_hyphen(name)
    aliases = payroll.get("aliases") or {}
    if not text or not isinstance(aliases, dict):
        return text
    folded = {_fold_hyphen(str(key)): value for key, value in aliases.items()}
    if text in folded and folded[text]:
        return str(folded[text])
    wanted = _name_forms(text)
    for key, value in folded.items():
        if value and wanted & _name_forms(str(key)):
            return str(value)
    return text


def _name_forms(name: str) -> set[str]:
    text = _fold_hyphen(name)
    forms = {text} if text else set()
    if "," in text:
        last, _, rest = text.partition(",")
        flipped = re.sub(r"\s+", " ", f"{rest} {last}").strip()
        if flipped:
            forms.add(flipped)
    else:
        parts = text.split()
        if len(parts) >= 2:
            forms.add(f"{parts[-1]}, {' '.join(parts[:-1])}")
    return forms


def _canon_sheet(sheet: dict[str, int], payroll: dict) -> dict[str, int]:
    totals: dict[str, int] = {}
    for name, minutes in sheet.items():
        key = _canon(str(name), payroll)
        totals[key] = totals.get(key, 0) + int(minutes)
    return totals


def _aside(name: str) -> bool:
    parts = set(re.findall(r"[a-z']+", name.casefold()))
    return any(pair <= parts for pair in ASIDE)


def _wd(job: str, name: str, payroll: dict) -> bool:
    if name in set(payroll.get("alwaysWd") or []):
        return True
    return bool(WD_RE.search(job or ""))


def review_name(start: date, end: date, when: datetime) -> str:
    return f"Field Ledger Test Review {start:%m%d}to{end:%m%d} ran {run_stamp(when)}.html"


def published_review_name(start: date, end: date, when: datetime) -> str:
    return f"Field Ledger {start.isoformat()} to {end.strftime('%m-%d')} ran {run_stamp(when)}.html"


def build_review(job_text: str, timesheet_text: str, payroll: dict, start: date, end: date) -> dict:
    rows = parse_job_detail(job_text or "")
    sheet = _canon_sheet(parse_timesheet_totals(timesheet_text or ""), payroll)
    punches = _punches(rows, payroll, start, end)
    people, aside, missing, needs_review = _people(punches, payroll, start, sheet)
    summary = _companies(people)
    show_bonus = any(person.get("bonus") for person in people)
    _label_amount, bonus_label = _bonus_spec(payroll)
    if not show_bonus:
        for row in (summary["WD"], summary["GC"], summary["Week"]):
            row["thanksgiving"] = 0.0
            row["net"] = q2(
                row["subtotal"] + row["fuel"] + row["misc"] + row["mileage"] + row["piece"] + row["additional"]
            )
        for person in people:
            if person.get("net") is None:
                continue
            person["bonus"] = 0.0
            person["net"] = _net(person)
    summary["show_bonus"] = show_bonus
    summary["bonus_label"] = bonus_label or "Bonus"
    reconciled = _reconciles(summary, people) and not needs_review
    return {
        "people": people,
        "aside": aside,
        "missing": missing,
        "needs_review": needs_review,
        "summary": summary,
        "reconciled": reconciled,
        "start": start,
        "end": end,
    }


def render_review(review: dict, when: datetime, *, published: bool = False) -> str:
    start, end = review["start"], review["end"]
    stamp = when.astimezone(ZoneInfo("America/Phoenix"))
    updated = f"{stamp.month}/{stamp.day}/{stamp.year} {int(stamp.strftime('%I'))}:{stamp:%M} {stamp:%p} Arizona"
    needs = _needs_section(review.get("needs_review") or [])
    summary = _summary_table(review["summary"])
    contractors = _contractor_table(review["people"], review["summary"])
    notes = _under_table(review)
    sections = []
    for person in review["people"]:
        sections.append(_person_section(person, start))
    aside = _aside_section(review["aside"], start)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>{'Field Ledger' if published else 'Test review'} · pay week {html.escape(start.isoformat())} through {html.escape(end.isoformat())}</title>
<style>
@page {{ size: letter; margin: 0.45in; }}
body {{ margin: 0; font: 11.5px/1.35 "Segoe UI", system-ui, sans-serif; color: #1c1917; }}
h1 {{ font-size: 18px; margin: 8px 0 2px; }}
h2 {{ font-size: 14px; margin: 16px 0 6px; color: #1f4e79; }}
.banner {{ background: #7f1d1d; color: #fff; padding: 7px 10px; font-weight: 700; }}
table {{ border-collapse: collapse; width: 100%; margin: 6px 0 10px; }}
th, td {{ border: 1px solid #d6d3d1; padding: 3px 5px; vertical-align: top; }}
th {{ background: #1f4e79; color: #fff; text-align: left; }}
.num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
tr.total td {{ background: #f5f5f4; font-weight: 700; }}
tr.wd-only td {{ background: #E3F0FB !important; color: #000 !important; }}
.tag {{ color: #1f4e79; font-size: 10px; }}
.note {{ color: #444; }}
h2.company-summary {{ font-size: 22px; color: #000; margin: 0 0 4px; }}
.updated {{ font-size: 18px; font-weight: 700; color: #000; margin: 0 0 8px; }}
.wd-legend {{ font-size: 22px; line-height: 1.3; font-weight: 700; color: #000; background: #E3F0FB; padding: 10px 12px; margin: 16px 0 8px; }}
.person {{ page-break-before: always; }}
ul {{ margin: 4px 0 8px 18px; }}
</style></head><body>
{needs}
<h2 class="company-summary">Company summary</h2>
<p class="updated">Updated {html.escape(updated)}</p>
{summary}
<div class="banner">{'Published week. Nobody has been paid from this page.' if published else 'TEST ONLY · DO NOT MERGE · DO NOT DEPLOY · This week is not on the live site.'}</div>
<h1>Noble Field Ledger — {'published week' if published else 'test review'}, {html.escape(start.strftime('%m/%d/%Y'))} through {html.escape(end.strftime('%m/%d/%Y'))}</h1>
<p class="wd-legend">Blue rows are paid only through Windows &amp; Doors.</p>
{contractors}
{notes}
<h2>Read these before the detail</h2>
<ul>
<li>Call every person a contractor. Hours in the pay tables are the week total converted once on the tenths table.</li>
<li>Converted is that one week total, converted once.</li>
<li>Assurity is a deduction. A contractor who is not enrolled stays at $0.00. Do not add Assurity into net.</li>
<li>26-GC hours stay inside GC. They are not a separate total.</li>
<li>A punch in Needs review is not counted toward pay.</li>
</ul>
{''.join(sections)}
{aside}
</body></html>
"""


def write_field_review(folder: Path, job_text: str, timesheet_text: str, payroll: dict, start: date, end: date, when: datetime) -> tuple[Path, dict]:
    review = build_review(job_text, timesheet_text, payroll, start, end)
    folder.mkdir(parents=True, exist_ok=True)
    published = bool(review["reconciled"])
    name = published_review_name(start, end, when) if published else review_name(start, end, when)
    path = claim_new_file(folder / name)
    page = render_review(review, when, published=published)
    path.write_text(page, encoding="utf-8")
    payment_path, payment_note, pay_pdfs = _write_payment_draft(
        folder, review, payroll, start, end, when, published=published
    )
    paid = sum(1 for person in review["people"] if person["paid"])
    sections = [
        "Company summary",
        "Contractor table",
        "Read these before the detail",
        "Contractor detail",
        "Not in pay totals",
    ]
    if review.get("needs_review"):
        sections.insert(0, "Needs review")
    return path, {
        "sections": sections,
        "needs_review": list(review.get("needs_review") or []),
        "paid": paid,
        "aside": len(review["aside"]),
        "missing": list(review["missing"]),
        "reconciled": review["reconciled"],
        "path": str(path),
        "payment_summary": payment_path,
        "payment_note": payment_note,
        "pay_pdfs": pay_pdfs,
        "published": published,
        "html": page,
    }


def review_lines(stats: dict) -> list[str]:
    missing = ", ".join(stats["missing"]) if stats["missing"] else "none"
    check = "reconcile" if stats["reconciled"] else "do not reconcile"
    lines = [
        (
            f"Field Ledger {'week' if stats.get('published') else 'test review'}: {stats['paid']} contractors paid, "
            f"{stats['aside']} set aside, {len(stats['missing'])} missing a rate ({missing}). "
            f"Week totals {check}."
        ),
        f"Field Ledger {'week' if stats.get('published') else 'test review'}: {stats['path']}",
    ]
    waiting = len(stats.get("needs_review") or [])
    if waiting:
        lines.insert(1, f"Field Ledger test review: {waiting} need review. The week is not reconciled.")
    if stats.get("payment_summary"):
        kind = "Contractor payment summary" if stats.get("published") else "Contractor payment summary draft"
        lines.append(f"{kind}: {stats['payment_summary']}")
    elif stats.get("payment_note"):
        lines.append(stats["payment_note"])
    if stats.get("pay_pdfs"):
        lines.append(f"Contractor pay drafts: {stats['pay_pdfs']} files.")
    return lines


def payment_summary_name(start: date, end: date, when: datetime) -> str:
    return f"Contractor Payment Summary {start:%m%d}to{end:%m%d} ran {run_stamp(when)}.xlsx"


def _write_payment_draft(folder: Path, review: dict, payroll: dict, start: date, end: date, when: datetime, *, published: bool = False) -> tuple[str, str]:
    refusal = blocked_google_drive(folder)
    if refusal:
        return "", refusal, 0
    try:
        path = claim_new_file(folder / payment_summary_name(start, end, when))
        write_payment_summary(path, review, payroll, published=published)
    except Exception:
        return "", "Contractor payment summary draft was not written.", 0
    pdf_count = 0
    try:
        pdf_count = len(write_contractor_pdfs(folder / "Pay PDFs", review, payroll))
    except Exception:
        pdf_count = 0
    return str(path), "", pdf_count


def _fuel_for(name: str, payroll: dict) -> float:
    if no_fuel_stipend(name):
        return 0.0
    table = payroll.get("fuelStipend") or {}
    for key, value in table.items():
        if str(key).casefold() == str(name).casefold():
            try:
                return float(value or 0)
            except (TypeError, ValueError):
                return 0.0
    return 0.0


def write_payment_summary(path: Path, review: dict, payroll: dict, *, published: bool = False) -> None:
    """Three-tab week summary. Each contractor's weekly total is converted once. GC and WD are not added together."""
    review = dict(review)
    review["published_summary"] = published
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.page import PageMargins

    blocks = _payment_blocks(review, payroll)
    book = Workbook()
    gc_sheet = book.active
    gc_sheet.title = "GC Breakdown"
    wd_sheet = book.create_sheet("WD Breakdown")
    pay = book.create_sheet("Payment Report", 0)
    gc_refs = _write_breakdown(gc_sheet, "GC", blocks)
    wd_refs = _write_breakdown(wd_sheet, "WD", blocks)
    _write_payment_report(pay, review, blocks, gc_refs, wd_refs)
    for sheet in (pay, gc_sheet, wd_sheet):
        sheet.page_setup.orientation = "landscape"
        sheet.page_setup.paperSize = sheet.PAPERSIZE_LETTER
        sheet.page_setup.fitToWidth = 1
        sheet.page_setup.fitToHeight = 0
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_margins = PageMargins(left=0.5, right=0.5, top=0.6, bottom=0.5, header=0.3, footer=0.3)
        sheet.oddHeader.center.text = "Pay week" if published else "DRAFT for review"
        sheet.sheet_view.showGridLines = True
    pay.freeze_panes = "C7"
    pay.page_setup.orientation = "landscape"
    for sheet, widths in (
        (pay, [42, 12, 12, 14, 14, 13, 13, 12, 12, 14, 13, 13]),
        (gc_sheet, [46, 12, 12, 14, 42]),
        (wd_sheet, [46, 12, 12, 14, 42]),
    ):
        for index, width in enumerate(widths, start=1):
            sheet.column_dimensions[get_column_letter(index)].width = width
    for cell in pay[6]:
        cell.alignment = Alignment(wrap_text=True, horizontal="center", vertical="center")
        cell.font = Font(name="Calibri", bold=True, size=11)
    for column in range(1, 8):
        pay.cell(6, column).fill = PatternFill("solid", fgColor="D9E1F2")
    for column in range(8, 13):
        pay.cell(6, column).fill = PatternFill("solid", fgColor="DDEBF7")
    book.save(path)


def _payment_blocks(review: dict, payroll: dict) -> list[dict]:
    start = review["start"]
    blocks = []
    for host, helpers in _pay_groups(review.get("people") or []):
        if _has_pay(host):
            blocks.append(_one_block(host, payroll, start, ""))
        clusters: list[list[dict]] = []
        for helper in helpers:
            placed = False
            for cluster in clusters:
                if any(_names_match(helper["name"], other["name"]) for other in cluster):
                    cluster.append(helper)
                    placed = True
                    break
            if not placed:
                clusters.append([helper])
        for cluster in clusters:
            merged = _one_block(cluster[0], payroll, start, host["name"])
            for extra in cluster[1:]:
                more = _one_block(extra, payroll, start, host["name"])
                merged["gc"].extend(more["gc"])
                merged["wd"].extend(more["wd"])
                merged["notes"].extend(more["notes"])
            if len(cluster) > 1:
                merged["name"] = _say_contractor(min((item["name"] for item in cluster), key=len))
            merged["paid_to"] = host["name"]
            blocks.append(merged)
    return blocks


def _one_block(person: dict, payroll: dict, start: date, host_name: str) -> dict:
    gc, wd, extra = _hour_lines(person, payroll, start)
    if person.get("addon"):
        note = person.get("rate_note") or (f"under {_say_contractor(host_name)}" if host_name else "")
        for line in extra:
            line["note"] = note or line.get("note") or ""
        gc = extra
        wd = []
    label = person["name"]
    if person.get("addon") and host_name:
        label = f"{person['name']} - paid to {_say_contractor(host_name)}"
    gc_cost = round(sum(line["hours"] * line["rate"] for line in gc if line.get("rate") is not None) + 1e-9, 2)
    side = _assurity_side(person, bool(gc), gc_cost)
    if side and not (gc if side == "GC" else wd) and (gc or wd):
        side = "WD" if gc else "GC"
    fuel_side = "GC" if gc else ("WD" if wd else "")
    additions = {"GC": [], "WD": []}
    for label_text, amount, note in _additional_lines(person, payroll, start):
        if label_text == "Weekly fuel bonus":
            target = fuel_side or "GC"
        else:
            target = "GC" if gc else "WD"
        additions[target].append((label_text, amount, note))
    deductions = {"GC": [], "WD": []}
    if side:
        for item in _deduction_lines(person, payroll):
            deductions[side].append(item)
    notes = [person.get("rate_note") or ""]
    return {
        "name": _say_contractor(label),
        "gc": gc,
        "wd": wd,
        "add": additions,
        "ded": deductions,
        "notes": notes,
        "missing": bool(person.get("missing_rate")),
        "paid_to": host_name,
        "addon": bool(person.get("addon")),
        "mileage_days": _mileage_days(person.get("punches") or []),
    }


def write_contractor_pdfs(folder: Path, review: dict, payroll: dict) -> list[Path]:
    """One PDF per contractor per company. A helper is a table on the host PDF, not a file."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    folder.mkdir(parents=True, exist_ok=True)
    blocks = _payment_blocks(review, payroll)
    hosts = [block for block in blocks if not block.get("paid_to")]
    start, end = review["start"], review["end"]
    written = []
    companies = {"GC": "Noble General Contracting", "WD": "Noble Windows & Doors"}
    body = ParagraphStyle("body", fontName="Times-Roman", fontSize=10, leading=13)
    desc = ParagraphStyle("desc", fontName="Times-Roman", fontSize=9, leading=12)
    for host in hosts:
        helpers = [
            block for block in blocks
            if block.get("paid_to") and _names_match(block["paid_to"], host["name"])
        ]
        for side, company in companies.items():
            own = _side_lines(host, side)
            helper_sides = [(block, _side_lines(block, side)) for block in helpers]
            helper_sides = [(block, lines) for block, lines in helper_sides if lines["projects"] or lines["add"] or lines["ded"]]
            if not (own["projects"] or own["add"] or own["ded"] or helper_sides):
                continue
            path = folder / side / _pay_pdf_name(side, host["name"], start, end, "Pay")
            story = _pdf_heading(company, "Billing for Contractor Work", host["name"], start, end, body)
            if own["projects"] or _assurity_lines(own):
                story.extend(_pdf_work(own, desc, extra=_salary_bonus_lines(own)))
            for helper, lines in helper_sides:
                shown = helper["name"].split(" - paid to ")[0]
                host_first = _pdf_person(host["name"])[1] or host["name"]
                story.append(Spacer(1, 14))
                story.append(Paragraph(f"{shown} / Helper", ParagraphStyle("hn", fontName="Times-Bold", fontSize=11, leading=14)))
                story.append(Paragraph(f"Paid to {host_first}", ParagraphStyle("hp", fontName="Times-Roman", fontSize=10, leading=13)))
                story.extend(_pdf_work(lines, desc, with_assurity=False))
            _save_pdf(path, story)
            written.append(path)
            for label, amount, note in own["add"]:
                if _is_fuel(label):
                    fuel_path = folder / side / _pay_pdf_name(side, host["name"], start, end, "Fuel Bonus")
                    _save_pdf(fuel_path, _pdf_extra(company, "Fuel Bonus", host["name"], start, end, body, desc, [("Weekly fuel bonus", amount, note)]))
                    written.append(fuel_path)
                elif _is_mileage(label):
                    mile_path = folder / side / _pay_pdf_name(side, host["name"], start, end, "Mileage Reimbursement")
                    _save_pdf(mile_path, _pdf_mileage(company, host["name"], start, end, body, desc, amount, note, host.get("mileage_days") or []))
                    written.append(mile_path)
    return written


def _side_lines(block: dict, side: str) -> dict:
    return {"projects": list(block.get(side.lower()) or block.get(side) or []), "add": list((block.get("add") or {}).get(side) or []), "ded": list((block.get("ded") or {}).get(side) or [])}


def _pdf_heading(company, title, name, start, end, body):
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph, Spacer

    return [
        Paragraph(f"Contractor: {name}", ParagraphStyle("who", fontName="Times-Bold", fontSize=16, leading=19)),
        Paragraph(title, ParagraphStyle("ti", fontName="Times-Bold", fontSize=14, leading=17)),
        Paragraph(company, ParagraphStyle("co", fontName="Times-Bold", fontSize=12, leading=15, textColor=colors.HexColor("#1f4e79"))),
        Paragraph(f"Week of: {start:%m/%d/%Y}–{end:%m/%d/%Y}", body),
        Spacer(1, 10),
    ]


def _save_pdf(path: Path, story: list) -> None:
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.units import inch
    from reportlab.platypus import SimpleDocTemplate

    path.parent.mkdir(parents=True, exist_ok=True)
    SimpleDocTemplate(
        str(path), pagesize=letter, leftMargin=0.7 * inch, rightMargin=0.7 * inch,
        topMargin=0.65 * inch, bottomMargin=0.65 * inch, title=path.name,
    ).build(story)
    if b"employee" in path.read_bytes().lower():
        path.unlink()
        raise RuntimeError("A pay draft used a word Kelly does not want contractors called.")


def _assurity_lines(lines: dict) -> list:
    return [item for item in lines.get("ded") or [] if "assurity" in str(item[0]).casefold()]


def _is_fuel(label: str) -> bool:
    return "fuel" in str(label).casefold()


def _is_mileage(label: str) -> bool:
    return "mileage" in str(label).casefold() or "mile" in str(label).casefold()


def _salary_bonus_lines(lines: dict) -> list[tuple[str, float, str]]:
    """A salaried contractor's hour bonus (for example '8 hr bonus'), paid on top of the salary."""
    return [
        (label, amount, note) for label, amount, note in lines.get("add") or []
        if re.fullmatch(r"\d+(\.\d+)? hr bonus", str(label).strip())
    ]


def _pdf_work(lines: dict, desc_style, with_assurity: bool = True, extra: list | None = None) -> list:
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph, Spacer

    story = []
    wages = 0.0
    data = [["Project", "Hours", "Rate", "Cost"]]
    for line in lines["projects"]:
        rate = line.get("rate")
        hours = float(line.get("hours") or 0)
        cost = round(hours * float(rate) + 1e-9, 2) if rate is not None else 0.0
        wages += cost
        data.append([
            Paragraph(_say_contractor(str(line.get("label") or "")), desc_style),
            f"{hours:.2f}",
            "" if rate is None else _pdf_money(rate),
            "" if rate is None else _pdf_money(cost),
        ])
    if len(data) == 1:
        data.append(["No project hours", "", "", ""])
    story.append(_pdf_table(data, [3.6 * 72, 0.9 * 72, 0.9 * 72, 1.0 * 72]))
    story.append(Spacer(1, 8))
    story.append(Paragraph(f"Subtotal: {_pdf_money(wages)}", ParagraphStyle("sub", fontName="Times-Bold", fontSize=11, leading=14)))
    deducted = 0.0
    added = 0.0
    if with_assurity:
        for label, amount, _note in extra or []:
            added += float(amount)
            story.append(Paragraph(f"{label}: {_pdf_money(float(amount))}", desc_style))
        for label, amount, note in _assurity_lines(lines):
            deducted += abs(float(amount))
            story.append(Paragraph(f"{_pdf_desc(label, note)}: {_pdf_money(-abs(float(amount)))}", desc_style))
        total = round(wages + added - deducted + 1e-9, 2)
        story.append(Paragraph(f"Total: {_pdf_money(total)}", ParagraphStyle("tot", fontName="Times-Bold", fontSize=12, leading=15)))
    return story


def _pdf_extra(company, title, name, start, end, body, desc_style, rows) -> list:
    from reportlab.platypus import Paragraph

    story = _pdf_heading(company, title, name, start, end, body)
    data = [["Description", "Amount"]]
    for label, amount, note in rows:
        data.append([Paragraph(_pdf_desc(label, note), desc_style), _pdf_money(amount)])
    story.append(_pdf_table(data, [5.4 * 72, 1.0 * 72]))
    return story


def _pdf_mileage(company, name, start, end, body, desc_style, amount, note, days=None) -> list:
    miles, rate = _miles_and_rate(amount, note)
    story = _pdf_heading(company, "Mileage Reimbursement", name, start, end, body)
    day_rows = [["Date", "Start odometer", "End odometer", "Miles"]]
    for day in days or []:
        when = day.get("day")
        shown = when.strftime("%m/%d/%Y") if hasattr(when, "strftime") else str(when or "")
        day_rows.append([
            shown,
            "" if day.get("start") in (None, "") else str(int(day["start"])),
            "" if day.get("end") in (None, "") else str(int(day["end"])),
            f"{float(day.get('miles') or 0):g}",
        ])
    if len(day_rows) > 1:
        story.append(_pdf_table(day_rows, [1.4 * 72, 1.5 * 72, 1.5 * 72, 1.1 * 72]))
        from reportlab.platypus import Spacer
        story.append(Spacer(1, 10))
    data = [["Miles", "Rate", "Amount"]]
    data.append([
        "" if miles is None else f"{miles:g}",
        "" if rate is None else _pdf_money(rate),
        _pdf_money(amount),
    ])
    story.append(_pdf_table(data, [1.6 * 72, 1.4 * 72, 1.6 * 72]))
    return story


def _mileage_days(punches: list[dict]) -> list[dict]:
    """One row per day that has logged miles. Start and end only when the note has readings."""
    grouped: dict = defaultdict(list)
    for punch in punches or []:
        day = punch.get("day")
        if day is not None:
            grouped[day].append(punch)
    rows = []
    bare = re.compile(r"(?<!\d)(?<!\d\.)(\d{6})(?!\d)(?!\.\d)")
    for day in sorted(grouped):
        items = sorted(grouped[day], key=lambda item: item.get("started") or datetime.min)
        pairs = []
        readings = []
        explicit = 0.0
        found_miles = False
        for punch in items:
            note = punch.get("note") or ""
            for match in PAIR_RE.finditer(note):
                start_n, end_n = int(match.group(1)), int(match.group(2))
                if 0 < end_n - start_n <= 1000:
                    pairs.append((start_n, end_n))
            stripped = PAIR_RE.sub(" ", note)
            readings.extend(int(match.group(1)) for match in bare.finditer(stripped))
            for match in MILE_RE.finditer(note):
                explicit += float(match.group(1))
                found_miles = True
        start = end = None
        miles = None
        if pairs:
            start, end = pairs[0][0], pairs[-1][1]
            miles = sum(finish - begin for begin, finish in pairs)
        elif len(readings) >= 2 and 0 < readings[-1] - readings[0] <= 1000:
            start, end = readings[0], readings[-1]
            miles = end - start
        elif found_miles:
            miles = explicit
        if miles is None:
            continue
        rows.append({"day": day, "start": start, "end": end, "miles": miles})
    return rows


def _miles_and_rate(amount, note):
    match = re.search(r"(\d+(?:\.\d+)?)\s*miles?", str(note or ""), re.I)
    if not match:
        return None, None
    miles = float(match.group(1))
    if not miles:
        return miles, None
    return miles, round(float(amount) / miles + 1e-9, 2)


def _pdf_desc(label, note) -> str:
    label = _say_contractor(str(label or ""))
    note = _safe_note(str(note or ""))
    if not note or note == label:
        return label
    return f"{label}. {note}"


def _pdf_money(value) -> str:
    number = float(value or 0)
    sign = "-" if number < 0 else ""
    return f"{sign}${abs(number):,.2f}"


def _pdf_table(data, widths, header_color=None, header_text=None):
    from reportlab.lib import colors
    from reportlab.platypus import Table, TableStyle

    header_color = header_color or colors.HexColor("#1f4e79")
    header_text = header_text or colors.white
    table = Table(data, colWidths=widths)
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), "Times-Bold"),
        ("FONTNAME", (0, 1), (-1, -1), "Times-Roman"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("BACKGROUND", (0, 0), (-1, 0), header_color),
        ("TEXTCOLOR", (0, 0), (-1, 0), header_text),
        ("ALIGN", (1, 1), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#d6d3d1")),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    return table


def _pay_pdf_name(side: str, name: str, start: date, end: date, kind: str) -> str:
    last, first = _pdf_person(name)
    who = f"{last}, {first}".strip().strip(",")
    return f"{side} - {who} - {kind} {start:%m-%d} to {end:%m-%d-%Y}.pdf"


def _pdf_person(name: str) -> tuple[str, str]:
    text = " ".join(str(name or "").split())
    if "," in text:
        last, _, first = text.partition(",")
        return last.strip(), first.strip()
    parts = text.split()
    if len(parts) <= 1:
        return text, ""
    return parts[-1], " ".join(parts[:-1])


ASSURITY_SIDE_OVERRIDE = {"Jacob Jones": "GC"}


def _assurity_side(person: dict, has_gc: bool, gc_cost: float) -> str | None:
    """Kelly's rule: more WD hours than GC hours -> WD; otherwise GC. Never dropped; if the chosen side cannot cover it, the other side."""
    amount = float(person.get("assurity") or 0)
    if not amount:
        return None
    # Kelly (12/21/2026): move Assurity to GC for Jacob Jones (whenever his GC pay covers it).
    forced = ASSURITY_SIDE_OVERRIDE.get(str(person.get("name") or ""))
    if forced == "GC" and float(person.get("gc") or 0) and float(person.get("gc_wages") or 0) + 0.001 >= amount:
        return "GC"
    if forced == "WD" and float(person.get("wd") or 0) and float(person.get("wd_wages") or 0) + 0.001 >= amount:
        return "WD"
    wd_h = float(person.get("wd") or 0)
    gc_h = float(person.get("gc") or 0)
    wd_wages = float(person.get("wd_wages") or 0)
    gc_wages = float(person.get("gc_wages") or 0)
    if not wd_h and not gc_h:
        return "GC" if has_gc else "WD"
    if wd_h > gc_h:
        first, second = "WD", "GC"
    else:
        first, second = "GC", "WD"
    cover = {"WD": wd_wages, "GC": gc_wages}
    hours = {"WD": wd_h, "GC": gc_h}
    if hours[first] and cover[first] + 0.001 >= amount:
        return first
    if hours[second] and cover[second] + 0.001 >= amount:
        return second
    return first if hours[first] else second


def _write_breakdown(sheet, company: str, blocks: list[dict]) -> list[dict]:
    from openpyxl.styles import Font

    sheet["A1"] = f"{company} DETAIL BY CONTRACTOR"
    sheet["A1"].font = Font(name="Calibri", bold=True, size=14)
    headers = ("Line", "Hours", "Rate", "Amount", "Note")
    for index, header in enumerate(headers, start=1):
        cell = sheet.cell(2, index, header)
        cell.font = Font(name="Calibri", bold=True, size=11)
    refs = []
    row = 3
    for block in blocks:
        lines = block["gc"] if company == "GC" else block["wd"]
        adds = block["add"][company]
        deds = block["ded"][company]
        if not lines and not adds and not deds:
            refs.append({})
            continue
        sheet.cell(row, 1, block["name"]).font = Font(name="Calibri", bold=True, size=11)
        row += 1
        sheet.cell(row, 1, f"  {company} hours by project")
        row += 1
        rate_cells = []
        cost_cells = []
        first = row
        if lines:
            for line in lines:
                sheet.cell(row, 1, "    " + _say_contractor(line["label"]))
                sheet.cell(row, 2, line["hours"]).number_format = "0.00"
                if line.get("rate") is None:
                    sheet.cell(row, 3, None)
                else:
                    sheet.cell(row, 3, line["rate"]).number_format = "0.00"
                sheet.cell(row, 4, f"=B{row}*C{row}").number_format = "$#,##0.00"
                raw = line.get("raw") or ""
                note = line.get("note") or ""
                sheet.cell(row, 5, " ".join(part for part in (raw, note) if part))
                rate_cells.append(f"C{row}")
                cost_cells.append(f"D{row}")
                row += 1
            last = row - 1
            sheet.cell(row, 1, f"  {company} total").font = Font(name="Calibri", bold=True)
            sheet.cell(row, 2, f"=SUM(B{first}:B{last})").number_format = "0.00"
            sheet.cell(row, 4, f"=SUM(D{first}:D{last})").number_format = "$#,##0.00"
            total_row = row
            row += 1
        else:
            sheet.cell(row, 1, f"    No {company} hours this week")
            row += 1
            total_row = None
        add_cells = []
        if adds:
            sheet.cell(row, 1, "  Additional pay")
            row += 1
            for label, amount, note in adds:
                sheet.cell(row, 1, "    " + label)
                sheet.cell(row, 4, amount).number_format = "$#,##0.00"
                sheet.cell(row, 5, _safe_note(note))
                add_cells.append(f"D{row}")
                row += 1
        ded_cells = []
        if deds:
            sheet.cell(row, 1, f"  Deductions ({company})")
            row += 1
            for label, amount, note in deds:
                sheet.cell(row, 1, "    " + label)
                sheet.cell(row, 4, amount).number_format = "$#,##0.00"
                sheet.cell(row, 5, _safe_note(note))
                ded_cells.append(f"D{row}")
                row += 1
        refs.append({
            "rates": rate_cells,
            "costs": cost_cells,
            "hours": f"B{total_row}" if total_row else "",
            "adds": add_cells,
            "deds": ded_cells,
        })
        row += 1
    return refs


def _write_payment_report(sheet, review: dict, blocks: list[dict], gc_refs: list[dict], wd_refs: list[dict]) -> None:
    from openpyxl.styles import Font

    start, end = review["start"], review["end"]
    sheet["A1"] = "Noble General Contracting - Contractor Payment Report by Project"
    sheet["A1"].font = Font(name="Calibri", bold=True, size=16)
    sheet["A2"] = f"Pay week Monday {start.strftime('%m/%d/%Y')} - Sunday {end.strftime('%m/%d/%Y')}"
    sheet["A3"] = (
        "Published week - nothing has been paid or sent"
        if review.get("published_summary")
        else "DRAFT for review - not approved; nothing has been paid or sent"
    )
    sheet["A5"] = "GC SUBTOTALS"
    sheet["A5"].font = Font(name="Calibri", bold=True, size=12)
    sheet["H5"] = "WD (Noble Windows & Doors) - paid separately"
    sheet["H5"].font = Font(name="Calibri", bold=True, size=12)
    headers = (
        "Contractor", "Rate", "Hours", "Additional Pay", "Subtotal", "Deductions", "Total Pay",
        "Rate", "WD Hours", "Additional Pay", "Deductions", "WD Net",
    )
    for index, header in enumerate(headers, start=1):
        sheet.cell(6, index, header)
    first = 7
    row = first
    for block, gc, wd in zip(blocks, gc_refs, wd_refs):
        sheet.cell(row, 1, block["name"])
        _side_formulas(sheet, row, "GC Breakdown", gc, rate_col=2, hours_col=3, add_col=4, sub_col=5, ded_col=6, pay_col=7)
        _side_formulas(sheet, row, "WD Breakdown", wd, rate_col=8, hours_col=9, add_col=10, ded_col=11, pay_col=12, sub_col=None)
        row += 1
    last = row - 1
    sheet.cell(row, 1, "GC TOTAL").font = Font(name="Calibri", bold=True)
    if last >= first:
        for column, letter in ((3, "C"), (4, "D"), (5, "E"), (6, "F"), (7, "G")):
            sheet.cell(row, column, f"=SUM({letter}{first}:{letter}{last})")
        sheet.cell(row, 8, "WD TOTAL").font = Font(name="Calibri", bold=True)
        for column, letter in ((9, "I"), (10, "J"), (11, "K"), (12, "L")):
            sheet.cell(row, column, f"=SUM({letter}{first}:{letter}{last})")
    row += 2
    needs = [item for item in (review.get("needs_review") or []) if "switch" not in item.casefold()]
    if needs:
        sheet.cell(row, 1, "NEEDS KELLY").font = Font(name="Calibri", bold=True)
        row += 1
        for item in needs:
            sheet.cell(row, 1, _safe_note(item))
            row += 1
        row += 1
    sheet.cell(row, 1, "NOT IN PAY TOTALS").font = Font(name="Calibri", bold=True)
    row += 1
    aside = review.get("aside") or []
    if not aside:
        sheet.cell(row, 1, "No contractors in this section.")
        row += 1
    else:
        sheet.cell(row, 1, "These contractors are paid manually. Their hours and wages are not in the totals above.")
        row += 1
        for group in aside:
            sheet.cell(row, 1, _aside_summary_line(group))
            row += 1
    row += 1
    sheet.cell(
        row,
        1,
        "Hours: each contractor's weekly total is converted once on the tenths table. "
        "Project lines add up to that weekly converted total. GC hours and WD hours are not added together.",
    )
    if block_missing := [block["name"] for block in blocks if block.get("missing")]:
        row += 1
        sheet.cell(row, 1, "No hourly rate is on file for: " + ", ".join(block_missing) + ". Cost was left blank.")


def _side_formulas(sheet, row, book_name, refs, rate_col, hours_col, add_col, ded_col, pay_col, sub_col) -> None:
    if not refs or not (refs.get("hours") or refs.get("adds") or refs.get("deds")):
        return
    quote = f"'{book_name}'"
    rates = refs.get("rates") or []
    if len(rates) == 1:
        sheet.cell(row, rate_col, f"={quote}!{rates[0]}")
    elif len(rates) > 1:
        first = rates[0]
        same = ",".join(f"{quote}!{cell}={quote}!{first}" for cell in rates[1:])
        sheet.cell(row, rate_col, f'=IF(AND({same}),{quote}!{first},"mixed")')
    if refs.get("hours"):
        sheet.cell(row, hours_col, f"={quote}!{refs['hours']}")
    add_expr = _sum_expr([f"{quote}!{cell}" for cell in refs.get("adds") or []])
    ded_expr = _sum_expr([f"{quote}!{cell}" for cell in refs.get("deds") or []])
    sheet.cell(row, add_col, f"={add_expr}")
    sheet.cell(row, ded_col, f"={ded_expr}")
    rate_letter = chr(64 + rate_col)
    hours_letter = chr(64 + hours_col)
    add_letter = chr(64 + add_col)
    ded_letter = chr(64 + ded_col)
    if len(rates) > 1 and refs.get("costs"):
        wage = _sum_expr([f"{quote}!{cell}" for cell in refs["costs"]])
    elif refs.get("hours"):
        wage = f"{hours_letter}{row}*{rate_letter}{row}"
    else:
        wage = "0"
    if sub_col:
        sheet.cell(row, sub_col, f"={wage}+{add_letter}{row}")
        sub_letter = chr(64 + sub_col)
        sheet.cell(row, pay_col, f"={sub_letter}{row}-{ded_letter}{row}")
    else:
        sheet.cell(row, pay_col, f"={wage}+{add_letter}{row}-{ded_letter}{row}")


def _pay_groups(people: list[dict]) -> list[tuple[dict, list[dict]]]:
    helpers = [person for person in people if person.get("addon")]
    hosts = [person for person in people if not person.get("addon")]
    used: set[int] = set()
    groups = []
    for host in sorted(hosts, key=lambda person: person["name"].casefold()):
        mine = [
            helper for helper in helpers
            if _names_match(str(helper.get("paid_through") or ""), host["name"])
        ]
        if not _has_pay(host) and not mine:
            continue
        groups.append((host, mine))
        used.update(id(helper) for helper in mine)
    for helper in helpers:
        if id(helper) not in used and _has_pay(helper):
            groups.append((helper, []))
    return groups


def _has_pay(person: dict) -> bool:
    if person.get("should") or person.get("gc") or person.get("wd"):
        return True
    if person.get("wages"):
        return True
    return any(float(person.get(key) or 0) for key in ("fuel", "misc", "mileage", "bonus", "piece", "additional", "assurity"))


def _sum_expr(cells: list[str]) -> str:
    if not cells:
        return "0"
    if len(cells) == 1:
        return cells[0]
    return "SUM(" + ",".join(cells) + ")"


def _hour_lines(person: dict, payroll: dict | None = None, start: date | None = None) -> tuple[list[dict], list[dict], list[dict]]:
    """Each project is converted on its own. The lines are not stretched to a week total."""
    rate = person.get("rate")
    if person.get("flat_week"):
        line = {"label": "Salary", "hours": float(person.get("should") or 0), "rate": rate, "note": "", "raw": ""}
        if str(person.get("flat_company") or "GC").upper() == "WD":
            return [], [dict(line, note="WD")], []
        return [line], [], []
    if person.get("addon"):
        hours = float(person.get("should") or 0)
        return [], [], [{
            "label": person["name"],
            "hours": hours,
            "rate": rate,
            "note": person.get("rate_note") or "",
            "raw": "",
        }]
    grouped: dict[str, dict[tuple, int]] = {"GC": defaultdict(int), "WD": defaultdict(int)}
    only_wd = bool(person.get("wd")) and not person.get("gc")
    wd_rows = []
    for punch in person.get("punches") or []:
        if not punch.get("paid"):
            continue
        job = _project_label(punch.get("job") or "")
        minutes = int(punch.get("minutes") or 0)
        day = punch.get("day") or start
        line_rate = rate
        if payroll is not None and day is not None:
            found = rate_for_week(payroll.get("rates") or {}, person["name"], day)
            if found is not None:
                line_rate = found
        company = "WD" if only_wd or punch.get("bucket") == "WD" else "GC"
        if company == "GC":
            grouped["GC"][(job, line_rate)] += minutes
        else:
            wd_rows.append({"job": job, "minutes": minutes, "day": day, "rate": line_rate, "started": punch.get("started"), "shop": _is_wd_shop(job)})
    _fold_shop_time(grouped["WD"], wd_rows)
    gc = _converted_lines(grouped["GC"], person.get("gc") or 0, rate)
    wd = _converted_lines(grouped["WD"], person.get("wd") or 0, rate, note="WD")
    return gc, wd, []


def _project_label(job: str) -> str:
    """The ClockShark job line, not a shortened customer name."""
    text = " ".join(str(job or "").split())
    text = re.sub(r"(?<=\S)-\s+(?=\S)", "-", text)
    return text or "Project"


def _is_wd_shop(job: str) -> bool:
    text = job or ""
    if _SPECIFIC_WD_JOB.search(text):
        return False
    return bool(_WD_SHOP.search(text))


def _fold_shop_time(bucket: dict, rows: list[dict]) -> None:
    """Shop time loads material for that day's first other WD job."""
    shop = [row for row in rows if row["shop"]]
    other = [row for row in rows if not row["shop"]]
    by_day: dict = defaultdict(list)
    for row in other:
        by_day[row["day"]].append(row)
        bucket[(row["job"], row["rate"])] += row["minutes"]
    for row in shop:
        choices = by_day.get(row["day"]) or []
        if not choices:
            bucket[("Noble W&D shop time", row["rate"])] += row["minutes"]
            continue
        first = min(choices, key=lambda item: item["started"] or datetime.max)
        bucket[(first["job"], row["rate"])] += row["minutes"]


def _converted_lines(minutes_by_key: dict, target, rate, note: str = "") -> list[dict]:
    lines = []
    for (job, line_rate), minutes in sorted(minutes_by_key.items(), key=lambda item: (str(item[0][0]), item[0][1] is None, float(item[0][1] or 0))):
        if not minutes:
            continue
        lines.append({
            "label": job,
            "hours": tenth_once(minutes),
            "rate": line_rate,
            "note": note,
            "raw": f"{hmm(minutes)} raw",
        })
    target_hours = round(float(target or 0), 1)
    if lines and target_hours:
        drift = round(target_hours - sum(float(line["hours"]) for line in lines), 1)
        if drift:
            largest = max(lines, key=lambda line: float(line["hours"]))
            largest["hours"] = round(float(largest["hours"]) + drift, 1)
    if not lines and target_hours:
        lines.append({
            "label": "Flat week",
            "hours": target_hours,
            "rate": rate,
            "note": note,
            "raw": "",
        })
    return [line for line in lines if line["hours"] > 0 or line.get("raw") or line["label"] == "Flat week"]


def _additional_lines(person: dict, payroll: dict, start: date) -> list[tuple[str, float, str]]:
    lines = []
    if person.get("fuel"):
        lines.append(("Weekly fuel bonus", float(person["fuel"]), "Weekly fuel bonus"))
    if person.get("mileage"):
        miles = float(person.get("miles") or 0)
        note = f"{miles:g} miles" if miles else "Mileage"
        lines.append(("Mileage", float(person["mileage"]), note))
    if person.get("misc"):
        memos = []
        for item in payroll.get("oneOff") or []:
            if not isinstance(item, dict):
                continue
            if item.get("name") != person["name"] or str(item.get("weekStart") or "") != start.isoformat():
                continue
            memo = str(item.get("memo") or "").strip()
            if memo:
                memos.append(memo)
        lines.append(("Misc. reimbursement", float(person["misc"]), ", ".join(memos) or "Misc. reimbursement"))
    if person.get("bonus"):
        label = str((payroll.get("weeklyBonus") or {}).get("label") or "Bonus")
        lines.append((label, float(person["bonus"]), label))
    if person.get("piece"):
        lines.append(("Piecework", float(person["piece"]), "Piecework"))
    if person.get("additional"):
        if person.get("salary_bonus_hours"):
            hours = float(person["salary_bonus_hours"])
            lines.append((f"{hours:g} hr bonus", float(person["additional"]), f"{hours:g} hr bonus"))
        else:
            lines.append(("Additional pay", float(person["additional"]), "Additional pay"))
    return lines


def _deduction_lines(person: dict, payroll: dict) -> list[tuple[str, float, str]]:
    amount = float(person.get("assurity") or 0)
    if not amount:
        return []
    side = _assurity_side(person, bool(person.get("gc")), float(person.get("gc_wages") or 0))
    where = "from WD" if side == "WD" else "from GC"
    note = str((payroll.get("assurityNotes") or {}).get(person["name"]) or "").strip()
    if note and not re.search(r"\d{5,}", note):
        where = f"{where}. {note}"
    return [("Assurity", amount, where)]


def _aside_rows(aside: list[dict]) -> list[list]:
    rows: list[list] = [
        [],
        [("section", "Not in pay totals")],
        [("text", "These contractors are paid manually. Their hours are not in the totals above.")],
    ]
    if not aside:
        rows.append([("text", "No contractors in this section.")])
        return rows
    for group in aside:
        rows.append([("text", _aside_summary_line(group))])
        punches = group.get("punches") or []
        if not punches:
            continue
        for punch in punches:
            day = punch["day"].strftime("%m/%d") if hasattr(punch.get("day"), "strftime") else ""
            clock = f"{punch.get('in') or ''}–{punch.get('out') or ''}".strip("–")
            text = " ".join(
                part for part in (
                    group.get("name") or "",
                    day,
                    clock,
                    punch.get("job") or "",
                    punch.get("task") or "",
                    _safe_note(punch.get("note") or ""),
                )
                if part
            )
            rows.append([("text", _say_contractor(text))])
    return rows


def _aside_summary_line(group: dict) -> str:
    name = _say_contractor(group.get("name") or "")
    raw = group.get("raw") or "0:00"
    converted = float(group.get("converted") or 0)
    rate = float(group.get("rate") or 0)
    wages = float(group.get("wages") or 0)
    if rate:
        return f"{name}  {raw}  converted {converted:.1f}  {money(rate)}/hr  {money(wages)}  (not in pay totals)"
    return f"{name}  {raw}  converted {converted:.1f}  (not in pay totals)"


def _say_contractor(text: str) -> str:
    cleaned = re.sub(r"(?i)\bemployees\b", "contractors", text or "")
    return re.sub(r"(?i)\bemployee\b", "contractor", cleaned)


def _safe_note(text: str) -> str:
    """Drop a long digit run so a note cannot carry an account, routing, or tax number."""
    if re.search(r"\d{8,}", text or ""):
        return ""
    return _say_contractor(text or "")


def _punches(rows: list[dict], payroll: dict, start: date, end: date) -> list[dict]:
    punches = []
    for row in rows:
        name = _canon(f"{row.get('EmployeeFName', '')} {row.get('EmployeeLName', '')}".strip(), payroll)
        started = _parse_when(row.get("Start") or "")
        if started is None or not (start <= started.date() <= end):
            continue
        ended = _parse_when(row.get("End") or "")
        brk = int(float(row.get("MinutesBreak") or 0))
        job = row.get("Customer: Job") or ""
        note = row.get("Notes") or ""
        task = row.get("Task") or ""
        missing = bool(re.search(r"missing\s+clock\s*in", f"{job} {task} {note}", re.I))
        flags, interval_end = _clock_span(started, ended)
        net = _reported_minutes(row)
        wd = _wd(job, name, payroll)
        punches.append({
            "name": name,
            "day": started.date(),
            "in": started.strftime("%I:%M %p").lstrip("0"),
            "out": _clock_out(row.get("End") or ""),
            "raw": hmm(net) if net else "0:00",
            "minutes": net,
            "tenth": 0.0,
            "job": job,
            "task": task,
            "note": note,
            "break": hmm(brk),
            "bucket": "WD" if wd else "GC",
            "gc26": (not wd) and bool(GC26_RE.search(job)),
            "paid": False,
            "aside": _aside(name),
            "missing": missing,
            "flags": flags,
            "started": started,
            "interval_end": interval_end,
        })
    _flag_overlaps(punches)
    for punch in punches:
        punch["paid"] = (
            not punch["flags"]
            and punch["minutes"] > 0
            and not punch["missing"]
            and punch["interval_end"] is not None
        )
        punch["tenth"] = tenth_once(punch["minutes"]) if punch["paid"] else 0.0
    punches.sort(key=lambda item: (item["name"], item["started"]))
    return punches


def _parse_when(text: str) -> datetime | None:
    match = re.search(r"(\d{1,2}/\d{1,2}/\d{4})\s+(\d{1,2}:\d{2}\s*[AP]M)", text or "", re.I)
    if not match:
        return None
    try:
        return datetime.strptime(f"{match.group(1)} {match.group(2).upper()}", "%m/%d/%Y %I:%M %p")
    except ValueError:
        return None


def _clock_span(started: datetime, ended: datetime | None) -> tuple[list[str], datetime | None]:
    """Clock times only decide whether the punch is valid. They are not the paid minutes."""
    if ended is None:
        return [], None
    flags: list[str] = []
    interval_end = ended
    if ended < started:
        flags.append("end is before the start")
        interval_end = ended + timedelta(days=1)
        flags.append("crosses midnight")
    elif interval_end.date() > started.date():
        flags.append("crosses midnight")
    span = int((interval_end - started).total_seconds() // 60)
    if span > 16 * 60:
        flags.append("longer than 16 hours")
    return flags, interval_end


def _reported_minutes(row: dict) -> int:
    """ClockShark's own duration. Seconds are already rounded into MinutesTotal."""
    try:
        total = int(float(row.get("MinutesTotal") or 0))
        brk = int(float(row.get("MinutesBreak") or 0))
    except (TypeError, ValueError):
        return 0
    return max(0, total - brk)


def _flag_overlaps(punches: list[dict]) -> None:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for punch in punches:
        if punch.get("started") and punch.get("interval_end"):
            grouped[punch["name"]].append(punch)
    for items in grouped.values():
        items.sort(key=lambda item: (item["started"], item["interval_end"]))
        for index, left in enumerate(items):
            for right in items[index + 1 :]:
                if right["started"] >= left["interval_end"]:
                    break
                _add_flag(left, "overlaps another punch")
                _add_flag(right, "overlaps another punch")


def _add_flag(punch: dict, reason: str) -> None:
    if reason not in punch["flags"]:
        punch["flags"].append(reason)


def _punch_need(punch: dict) -> str:
    reasons = ", ".join(punch["flags"])
    return (
        f"{punch['name']} {punch['day'].strftime('%m/%d')} {punch['in']}–{punch['out']} "
        f"({punch['raw']}): {reasons}. NEEDS_KELLY. Not counted toward pay."
    )


_HELPER_TOKENS = {"paulina", "esias", "isaias"}
_CLEANING_RATE = 35.0
_OTHER_WORK_RATE = 20.0
_ESIAS_RATE = 15.0
_SAME_TIME = re.compile(r"same\s+time", re.I)
_CLEANING_WORD = re.compile(r"\bclean", re.I)
_RATE_35 = re.compile(r"(?:\$\s*35\b|\b35\b(?:\s+\w+){0,3}\s+h(?:ou)?rs?\b|\b35\s*/\s*h)", re.I)
_RATE_20 = re.compile(r"(?:\$\s*20\b|\b20\b(?:\s+\w+){0,3}\s+h(?:ou)?rs?\b|\b20\s*/\s*h)", re.I)


def _name_tokens(name: str) -> set[str]:
    return set(re.findall(r"[a-z']+", (name or "").casefold().replace("-", " ")))


def _names_match(left: str, right: str) -> bool:
    """'Moya, Paulina' and 'Paulina Christina Moya' are the same person. 'Ada Sample' is not 'Bea Sample'."""
    one, two = _name_tokens(left), _name_tokens(right)
    if not one or not two:
        return False
    if one == two:
        return True
    small, big = (one, two) if len(one) <= len(two) else (two, one)
    if not small <= big:
        return False
    if len(small) >= 2:
        return True
    return bool(small & _HELPER_TOKENS)


def _helper_tokens(spec: dict) -> set[str]:
    blob = f"{spec.get('memo') or ''} {spec.get('noteMatch') or ''}".casefold()
    tokens = set()
    if "paulina" in blob:
        tokens.add("paulina")
    if "esias" in blob or "isaias" in blob:
        tokens.update({"esias", "isaias"})
    return tokens


def _is_helper_person(name: str, spec: dict, payroll: dict) -> bool:
    memo = str(spec.get("memo") or "")
    if _names_match(name, memo):
        return True
    tokens = _helper_tokens(spec)
    for key, value in (payroll.get("aliases") or {}).items():
        if _names_match(str(key), memo) or _names_match(str(value), memo) or _name_tokens(str(key)) & tokens or _name_tokens(str(value)) & tokens:
            if _names_match(name, str(key)) or _names_match(name, str(value)):
                return True
    return bool(tokens and _name_tokens(name) & tokens)


def _addon_timesheet_plan(payroll: dict, punches: list[dict], sheet: dict[str, int]) -> tuple[set[str], list[str]]:
    """Skip the Timesheet check for an add-on helper. Her own ClockShark punches are reviewed instead."""
    skip: set[str] = set()
    flags: list[str] = []
    for spec in payroll.get("addOns") or []:
        if not isinstance(spec, dict) or not spec.get("paidThrough"):
            continue
        own = [punch for punch in punches if _is_helper_person(punch["name"], spec, payroll)]
        if own:
            for punch in own:
                flags.append(
                    f"{punch['name']} {punch['day'].strftime('%m/%d')} {punch['in']}–{punch['out']} "
                    f"({punch['raw']}): add-on helper has a ClockShark punch. NEEDS_KELLY."
                )
            continue
        candidates = {str(spec.get("memo") or "")}
        candidates.update(sheet)
        for key, value in (payroll.get("aliases") or {}).items():
            candidates.add(str(key))
            candidates.add(str(value))
        for name in candidates:
            if name and _is_helper_person(name, spec, payroll):
                skip.add(name)
                skip.add(_canon(name, payroll))
    return skip, flags


def _timesheet_gap(name: str, job_minutes: int, sheet: dict[str, int], skipped: set[str] | None = None) -> str | None:
    if skipped and name in skipped:
        return None
    if name not in sheet:
        return None
    other = int(sheet[name])
    if abs(other - job_minutes) <= 1:
        return None
    return (
        f"{name}: Timesheet total is {hmm(other)} and the Job Detail total is {hmm(job_minutes)}. NEEDS_KELLY."
    )


def _people(punches: list[dict], payroll: dict, start: date, sheet: dict[str, int]) -> tuple[list[dict], list[dict], list[str], list[str]]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for punch in punches:
        grouped[punch["name"]].append(punch)
    aside = []
    people = []
    missing = []
    flags = [_punch_need(item) for item in punches if item.get("flags")]
    skipped, own_flags = _addon_timesheet_plan(payroll, punches, sheet)
    flags.extend(own_flags)
    rates = {str(key): value for key, value in (payroll.get("rates") or {}).items()}
    for name, items in sorted(grouped.items()):
        if _aside(name) or any(item["aside"] for item in items):
            aside.append({"name": name, "punches": items})
            gap = _timesheet_gap(name, sum(item["minutes"] for item in items), sheet, skipped)
            if gap:
                flags.append(gap)
            continue
        paid = [item for item in items if item["paid"]]
        all_minutes = sum(item["minutes"] for item in items)
        bonus_minutes = sum(item["minutes"] for item in items if _is_hour_bonus(item))
        worked_minutes = all_minutes - bonus_minutes
        minutes = sum(item["minutes"] for item in paid)
        wd_min = sum(item["minutes"] for item in paid if item["bucket"] == "WD")
        gc_min = minutes - wd_min
        if name in set(payroll.get("alwaysWd") or []):
            wd_min, gc_min = minutes, 0
        should = tenth_once(minutes) if paid else 0.0
        calculated = round(sum(item["tenth"] for item in paid), 1)
        wd_h = tenth_once(wd_min) if wd_min else 0.0
        gc_h = tenth_once(gc_min) if gc_min else 0.0
        if paid and abs((wd_h + gc_h) - should) > 0.05:
            if wd_min >= gc_min:
                wd_h = round(should - gc_h, 1)
            else:
                gc_h = round(should - wd_h, 1)
        rate = rate_for_week(rates, name, start)
        flat = _flat_for(name, payroll)
        if paid and rate is None and not (isinstance(flat, dict) and flat.get("hours")):
            missing.append(name)
        wages = None if rate is None else q2(should * rate)
        wd_wages, gc_wages = _split_wages(wd_h, gc_h, rate, wages)
        miles, mileage_pay = _mileage(items, name, payroll)
        piece = _piecework(items)
        fuel = _fuel_for(name, payroll)
        assurity = float((payroll.get("assurity") or {}).get(name) or 0)
        bonus = _bonus(name, should, payroll)
        misc = _one_off(name, start, payroll)
        additional = 0.0
        salary_bonus_hours = 0.0
        is_flat = isinstance(flat, dict) and bool(flat.get("hours"))
        if is_flat:
            should = float(flat["hours"])
            calculated = should
            company = str(flat.get("company") or "GC").upper()
            wd_h, gc_h = (should, 0.0) if company == "WD" else (0.0, should)
            if rate is not None:
                wages = q2(should * rate)
                wd_wages, gc_wages = _split_wages(wd_h, gc_h, rate, wages)
            bonus = _bonus(name, should, payroll)
            salary_bonus_hours = _hour_bonus_hours(paid)
            if salary_bonus_hours and rate is not None:
                additional = q2(salary_bonus_hours * rate)
        person = {
            "name": name,
            "paid": wages is not None or bonus or fuel or mileage_pay or piece or misc,
            "missing_rate": name in missing,
            "raw": hmm(worked_minutes),
            "bonus_minutes": bonus_minutes,
            "total_raw": hmm(all_minutes),
            "sheet": hmm(sheet.get(name, 0)) if name in sheet else "",
            "calculated": calculated,
            "should": should,
            "difference": round(should - calculated, 1) if paid else 0.0,
            "wd": wd_h,
            "gc": gc_h,
            "wd_wages": wd_wages,
            "gc_wages": gc_wages,
            "rate": rate,
            "wages": wages,
            "assurity": assurity,
            "fuel": fuel,
            "misc": misc,
            "miles": miles,
            "mileage": mileage_pay,
            "bonus": bonus,
            "piece": piece,
            "additional": additional,
            "addon": False,
            "paid_through": "",
            "punches": items,
            "job_minutes": sum(item["minutes"] for item in items),
        }
        if is_flat:
            person["flat_week"] = True
            person["flat_company"] = str(flat.get("company") or "GC").upper()
            person["salary_bonus_hours"] = salary_bonus_hours
            person["paid"] = bool(person["paid"] or additional)
        people.append(person)
        gap = _timesheet_gap(name, person["job_minutes"], sheet, skipped)
        if gap:
            flags.append(gap)
    seen = {person["name"] for person in people} | {item["name"] for item in aside}
    for raw_name, flat in sorted((payroll.get("flatWeek") or {}).items()):
        if not isinstance(flat, dict) or not flat.get("hours"):
            continue
        name = _canon(str(raw_name), payroll)
        if name in seen or _aside(name):
            continue
        person = _flat_person(name, flat, payroll, rates, start, sheet, missing)
        people.append(person)
        seen.add(name)
        gap = _timesheet_gap(name, 0, sheet, skipped)
        if gap:
            flags.append(gap)
    for name in sorted(sheet):
        if name in seen or not sheet[name]:
            continue
        gap = _timesheet_gap(name, 0, sheet, skipped)
        if gap:
            flags.append(gap)
            seen.add(name)
    for addon in payroll.get("addOns") or []:
        rows, extra = _addon_people(addon, punches, payroll)
        people.extend(rows)
        flags.extend(extra)
    bonus_amount, _bonus_label = _bonus_spec(payroll)
    if bonus_amount:
        for name in (payroll.get("weeklyBonus") or {}).get("includeNoHours") or []:
            if any(person["name"] == name for person in people):
                continue
            people.append(_no_hours(name, bonus_amount))
    people.sort(key=lambda person: (person["addon"], person["name"]))
    people = _helpers_under_host(people)
    aside, host_flags = _aside_with_helpers(aside, payroll, start)
    flags.extend(host_flags)
    return people, aside, missing, flags


_MANUEL_HOST = {
    "name": "Manuel Chaparro",
    "rate": 42.50,
    "helpers": ["Manny's Helper 1", "Manny's Helper 2"],
}
_TWO_HELPERS = re.compile(r"\b(?:2|two)\s*guys?\b|\b2guys\b", re.I)
_ONE_HELPER = re.compile(r"\+\s*1\s*worker|\b(?:1|one)\s*(?:guy|worker)\b", re.I)
_HELPER_NC = re.compile(r"\bn/?c\b|no charge", re.I)


def _aside_host_specs(payroll: dict) -> list[dict]:
    """Manuel Chaparro stays in Not in pay totals, with helpers listed under him."""
    specs = payroll.get("asideHosts")
    if isinstance(specs, list) and specs:
        return [item for item in specs if isinstance(item, dict) and item.get("name")]
    return [dict(_MANUEL_HOST)]


def _helper_count(note: str) -> int | None:
    """How many of Manuel's helpers worked this punch. None means the note is unclear."""
    text = note or ""
    two = bool(_TWO_HELPERS.search(text))
    one = bool(_ONE_HELPER.search(text))
    if two and _HELPER_NC.search(text):
        return None
    if two:
        return 2
    if one:
        return 1
    return 0


def _aside_rate(name: str, spec: dict, payroll: dict, start: date) -> float:
    rates = {str(key): value for key, value in (payroll.get("rates") or {}).items()}
    found = rate_for_week(rates, name, start, payroll.get("aliases"))
    if found is not None:
        return float(found)
    if spec.get("rate") not in (None, ""):
        return float(spec["rate"])
    return 0.0


def _aside_group(name: str, punches: list[dict], rate: float, *, helper: bool = False, host: str = "") -> dict:
    minutes = sum(int(punch.get("minutes") or 0) for punch in punches)
    converted = tenth_once(minutes) if minutes else 0.0
    wages = q2(converted * rate) if rate else 0.0
    return {
        "name": name,
        "punches": punches,
        "raw": hmm(minutes) if minutes else "0:00",
        "minutes": minutes,
        "converted": converted,
        "rate": rate,
        "wages": wages,
        "helper": helper,
        "paid_through": host,
        "host": bool(host) is False and helper is False,
    }


def _aside_with_helpers(aside: list[dict], payroll: dict, start: date) -> tuple[list[dict], list[str]]:
    """Keep Manuel and his helpers in Not in pay totals, listed like Esias under Angel, even at 0 hours."""
    flags: list[str] = []
    specs = _aside_host_specs(payroll)
    host_names = {str(spec["name"]) for spec in specs}
    helper_names = {
        str(helper)
        for spec in specs
        for helper in (spec.get("helpers") or [])
        if helper
    }
    by_name = {group["name"]: group for group in aside}
    built: list[dict] = []
    for spec in specs:
        host = str(spec["name"])
        host_punches = list((by_name.get(host) or {}).get("punches") or [])
        helper_punches: dict[str, list[dict]] = {str(name): [] for name in (spec.get("helpers") or [])}
        helpers = [str(name) for name in (spec.get("helpers") or []) if name]
        for punch in host_punches:
            count = _helper_count(punch.get("note") or "")
            if count is None:
                flags.append(
                    f"{host} {punch['day'].strftime('%m/%d')} {punch.get('in') or ''}–{punch.get('out') or ''}: "
                    "the note names helpers and also says no charge. NEEDS_KELLY. Helper hours were not guessed."
                )
                continue
            for index, helper in enumerate(helpers):
                if count > index:
                    copy = dict(punch)
                    copy["name"] = helper
                    note = punch.get("note") or ""
                    copy["note"] = f"Same time as {host}." + (f" {note}" if note else "")
                    helper_punches[helper].append(copy)
        host_rate = _aside_rate(host, spec, payroll, start)
        built.append(_aside_group(host, host_punches, host_rate))
        for helper in helpers:
            built.append(
                _aside_group(
                    helper,
                    helper_punches.get(helper) or [],
                    _aside_rate(helper, spec, payroll, start),
                    helper=True,
                    host=host,
                )
            )
    others = [
        _aside_group(group["name"], list(group.get("punches") or []), 0.0)
        for group in aside
        if group["name"] not in host_names and group["name"] not in helper_names
    ]
    others.sort(key=lambda item: item["name"].casefold())
    ordered: list[dict] = []
    host_block = {item["name"]: item for item in built}
    names = sorted({item["name"] for item in others} | host_names, key=str.casefold)
    other_by_name = {item["name"]: item for item in others}
    for name in names:
        if name in host_names:
            ordered.append(host_block[name])
            spec = next(item for item in specs if str(item["name"]) == name)
            for helper in spec.get("helpers") or []:
                ordered.append(host_block[str(helper)])
        elif name in other_by_name:
            ordered.append(other_by_name[name])
    return ordered, flags


def _helpers_under_host(people: list[dict]) -> list[dict]:
    """Esias and Paulina (Exceptional Cleaning) are listed directly under Angel Soto Moya, even at 0 hours."""
    helpers = [person for person in people if person.get("addon")]
    if not helpers:
        return people
    ordered: list[dict] = []
    placed: set[int] = set()
    for person in people:
        if person.get("addon"):
            continue
        ordered.append(person)
        mine = [
            helper for helper in helpers
            if id(helper) not in placed and _names_match(str(helper.get("paid_through") or ""), person["name"])
        ]
        mine.sort(key=_helper_sort)
        for helper in mine:
            ordered.append(helper)
            placed.add(id(helper))
    ordered.extend(helper for helper in helpers if id(helper) not in placed)
    return ordered


def _helper_sort(helper: dict) -> tuple:
    tokens = _name_tokens(helper.get("name") or "")
    rank = 0 if tokens & {"esias", "isaias"} else (1 if "paulina" in tokens else 2)
    return (rank, str(helper.get("name") or "").casefold())


def _flat_for(name: str, payroll: dict) -> dict | None:
    flats = payroll.get("flatWeek") or {}
    direct = flats.get(name)
    if isinstance(direct, dict):
        return direct
    for key, flat in flats.items():
        if isinstance(flat, dict) and _canon(str(key), payroll) == name:
            return flat
    return None


def _flat_person(name: str, flat: dict, payroll: dict, rates: dict, start: date, sheet: dict[str, int], missing: list[str]) -> dict:
    """A flat week is paid even when ClockShark has no punches for that contractor."""
    hours = float(flat["hours"])
    company = str(flat.get("company") or "GC").upper()
    wd_h, gc_h = (hours, 0.0) if company == "WD" else (0.0, hours)
    rate = rate_for_week(rates, name, start)
    if rate is None:
        missing.append(name)
        wages = None
        wd_wages, gc_wages = None, None
    else:
        wages = q2(hours * rate)
        wd_wages, gc_wages = _split_wages(wd_h, gc_h, rate, wages)
    fuel = _fuel_for(name, payroll)
    assurity = float((payroll.get("assurity") or {}).get(name) or 0)
    bonus = _bonus(name, hours, payroll)
    misc = _one_off(name, start, payroll)
    return {
        "name": name,
        "paid": wages is not None or bool(bonus or fuel or misc),
        "missing_rate": name in missing,
        "raw": f"flat {hmm(int(round(hours * 60)))}",
        "sheet": hmm(sheet.get(name, 0)) if name in sheet else "",
        "calculated": hours,
        "should": hours,
        "difference": 0.0,
        "wd": wd_h,
        "gc": gc_h,
        "wd_wages": wd_wages,
        "gc_wages": gc_wages,
        "rate": rate,
        "wages": wages,
        "assurity": assurity,
        "fuel": fuel,
        "misc": misc,
        "miles": 0.0,
        "mileage": 0.0,
        "bonus": bonus,
        "piece": 0.0,
        "additional": 0.0,
        "addon": False,
        "paid_through": "",
        "punches": [],
        "job_minutes": 0,
        "flat_week": True,
        "flat_company": company,
        "salary_bonus_hours": 0.0,
    }


_HOUR_BONUS = re.compile(r"\bbonus\b", re.I)


def _is_hour_bonus(punch: dict) -> bool:
    """An hour-bonus punch (for example the note '8HR BONUS'), whether named in Notes, Task, or Customer: Job."""
    text = f"{punch.get('note') or ''} {punch.get('task') or ''} {punch.get('job') or ''}"
    return bool(_HOUR_BONUS.search(text))


def _hour_bonus_hours(paid: list[dict]) -> float:
    """Hours on a salaried contractor's bonus punches (for example '8HR BONUS'), paid on top of salary."""
    by_job: dict[str, int] = defaultdict(int)
    for punch in paid:
        if _is_hour_bonus(punch):
            by_job[punch.get("job") or ""] += int(punch.get("minutes") or 0)
    return round(sum(tenth_once(minutes) for minutes in by_job.values()), 1)


def _split_wages(wd_h, gc_h, rate, wages):
    if wages is None or rate is None:
        return None, None
    wd_wages = q2(wd_h * rate)
    gc_wages = q2(gc_h * rate)
    drift = q2(wages - (wd_wages + gc_wages))
    if drift:
        if gc_h and not wd_h:
            gc_wages = q2(gc_wages + drift)
        elif wd_h and not gc_h:
            wd_wages = q2(wd_wages + drift)
        elif gc_h >= wd_h:
            gc_wages = q2(gc_wages + drift)
        else:
            wd_wages = q2(wd_wages + drift)
    return wd_wages, gc_wages


def _mileage(punches: list[dict], name: str, payroll: dict) -> tuple[float, float]:
    rates = payroll.get("mileageRates") or {}
    company = float(rates.get("companyTruck") or 0.60)
    personal = float(rates.get("personalTruck") or 0.76)
    limit = int(rates.get("odometerCompanyMiles") or 300000)
    groups = payroll.get("mileage") or {}
    miles = 0.0
    amount = 0.0
    if name in set(groups.get("companyTruck") or []):
        explicit = 0.0
        for punch in punches:
            for match in MILE_RE.finditer(punch["note"] or ""):
                explicit += float(match.group(1))
        if explicit:
            miles += explicit
            amount += explicit * company
        else:
            # Kelly: start and end odometer readings in punch notes count as mileage
            # even when the note does not say "miles" (Matthew Laush logs readings only).
            for day in _mileage_days(punches):
                count = float(day.get("miles") or 0)
                miles += count
                amount += count * company
    if name in set(groups.get("odometerRule") or []):
        by_day = defaultdict(list)
        for punch in punches:
            if punch["note"]:
                by_day[punch["day"]].append(punch)
        for day_punches in by_day.values():
            for punch in day_punches:
                for match in PAIR_RE.finditer(punch["note"]):
                    start_n, end_n = int(match.group(1)), int(match.group(2))
                    if 0 < end_n - start_n <= 1000:
                        count = end_n - start_n
                        rate = company if max(start_n, end_n) > limit else personal
                        miles += count
                        amount += count * rate
    return miles, q2(amount)


def _piecework(punches: list[dict]) -> float:
    total = 0.0
    for punch in punches:
        if not punch["paid"]:
            continue
        for match in BONUS_RE.findall(punch["note"] or ""):
            total += float(match)
    return q2(total)


def _bonus_spec(payroll: dict) -> tuple[float, str]:
    """Return the week bonus amount and its label. Missing, null, or 0 means no bonus."""
    weekly = payroll.get("weeklyBonus")
    if not isinstance(weekly, dict):
        return 0.0, ""
    raw = weekly.get("amount")
    if raw in (None, ""):
        return 0.0, ""
    try:
        amount = float(raw)
    except (TypeError, ValueError):
        return 0.0, ""
    if not amount:
        return 0.0, ""
    label = str(weekly.get("label") or "").strip() or "Bonus"
    return amount, label


def _bonus(name: str, hours: float, payroll: dict) -> float:
    amount, _label = _bonus_spec(payroll)
    if not amount or hours <= 0:
        return 0.0
    return amount


def _one_off(name: str, start: date, payroll: dict) -> float:
    total = 0.0
    for item in payroll.get("oneOff") or []:
        if item.get("name") != name:
            continue
        if str(item.get("weekStart") or "") != start.isoformat():
            continue
        total += float(item.get("miscReimb") or 0)
    return q2(total)


def _addon_people(spec: dict, punches: list[dict], payroll: dict) -> tuple[list[dict], list[str]]:
    kind = "paulina" if "paulina" in _helper_tokens(spec) else ""
    if not kind and _helper_tokens(spec) & {"esias", "isaias"}:
        kind = "esias"
    if kind:
        return _same_time_people(spec, punches, kind)
    return [_legacy_addon(spec, punches)], []


def _host_punch(punch: dict, spec: dict) -> bool:
    return _names_match(punch["name"], str(spec.get("paidThrough") or ""))


def _same_time_hit(note: str, tokens: set[str]) -> bool:
    words = set(re.findall(r"[a-z']+", note.casefold()))
    if not _SAME_TIME.search(note):
        return False
    if "paulina" in tokens and "paulina" in words:
        return True
    return bool(tokens & {"esias", "isaias"} and words & {"esias", "isaias"})


def _paulina_kind(note: str) -> str:
    """Cleaning is Exceptional Cleaning LLC. A note that does not say the work is not guessed."""
    cleaning = bool(_CLEANING_WORD.search(note) or _RATE_35.search(note))
    other = bool(_RATE_20.search(note))
    if cleaning and other:
        return "unclear"
    if cleaning:
        return "cleaning"
    if other:
        return "other"
    words = re.findall(r"[a-z']+", note.casefold())
    filler = {
        "same", "time", "today", "an", "hour", "hours", "hr", "hrs", "paulina",
        "the", "a", "and", "with", "for", "on", "to", "of", "her", "she",
    }
    if any(word not in filler for word in words):
        return "other"
    return "unclear"


def _same_time_people(spec: dict, punches: list[dict], kind: str) -> tuple[list[dict], list[str]]:
    tokens = _helper_tokens(spec)
    grouped: dict[str, list[dict]] = {"cleaning": [], "other": [], "esias": []}
    flags: list[str] = []
    memo = "Esias" if kind == "esias" else str(spec.get("memo") or "Additional line")
    for punch in punches:
        if not _host_punch(punch, spec):
            continue
        note = punch.get("note") or ""
        blob = f"{note} {punch.get('task') or ''}"
        if not _same_time_hit(blob, tokens):
            continue
        if kind == "esias":
            grouped["esias"].append(punch)
            continue
        work = _paulina_kind(note)
        if work == "unclear":
            flags.append(
                f"{punch['name']} {punch['day'].strftime('%m/%d')} {punch['in']}–{punch['out']}: "
                f"{memo} worked the same time, and the note does not say whether it was cleaning. "
                "NEEDS_KELLY. Hours were not guessed."
            )
            continue
        grouped[work].append(punch)
    cleaning_rate, other_rate = _stated_rates(spec, kind)
    rows = []
    if kind == "esias":
        rows.append(_helper_row(memo, spec, grouped["esias"], cleaning_rate, ""))
    else:
        if grouped["cleaning"]:
            rows.append(_helper_row(memo, spec, grouped["cleaning"], cleaning_rate, "Exceptional Cleaning LLC."))
        if grouped["other"]:
            label = memo if not grouped["cleaning"] else f"{memo} other work"
            rows.append(_helper_row(label, spec, grouped["other"], other_rate, "Other work."))
    if not rows and not flags:
        rows.append(_helper_row(memo, spec, [], float(spec.get("rate") or 0), ""))
    return rows, flags


def _stated_rates(spec: dict, kind: str) -> tuple[float, float]:
    """payroll.json keys: cleaningRate, otherRate, and rate. A blank or 0 keeps Kelly's rule."""
    if kind == "esias":
        amount = _positive_rate(spec.get("rate"), _ESIAS_RATE)
        return amount, amount
    return _positive_rate(spec.get("cleaningRate"), _CLEANING_RATE), _positive_rate(spec.get("otherRate"), _OTHER_WORK_RATE)


def _positive_rate(value, default: float) -> float:
    if value in (None, "", 0, 0.0):
        return default
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return default
    return amount if amount > 0 else default


def _helper_row(name: str, spec: dict, punches: list[dict], rate: float, rate_note: str) -> dict:
    minutes = sum(punch["minutes"] for punch in punches)
    hours = tenth_once(minutes) if punches else 0.0
    wages = q2(hours * rate) if punches and rate else 0.0
    wd_min = sum(punch["minutes"] for punch in punches if punch.get("bucket") == "WD")
    gc_min = minutes - wd_min
    wd_h = tenth_once(wd_min) if wd_min else 0.0
    gc_h = tenth_once(gc_min) if gc_min else 0.0
    if punches and abs((wd_h + gc_h) - hours) > 0.05:
        if wd_min >= gc_min:
            wd_h = round(hours - gc_h, 1)
        else:
            gc_h = round(hours - wd_h, 1)
    row_wages = wages if punches else 0.0
    wd_wages, gc_wages = _split_wages(wd_h, gc_h, rate if punches else None, row_wages)
    if wd_wages is None:
        wd_wages = 0.0
    if gc_wages is None:
        gc_wages = 0.0
    return {
        "name": name,
        "paid": bool(punches),
        "missing_rate": False,
        "raw": hmm(minutes) if punches else "",
        "sheet": "",
        "calculated": hours,
        "should": hours,
        "difference": 0.0,
        "wd": wd_h,
        "gc": gc_h,
        "wd_wages": wd_wages,
        "gc_wages": gc_wages,
        "rate": rate if punches else None,
        "wages": wages if punches else 0.0,
        "assurity": 0.0,
        "fuel": 0.0,
        "misc": 0.0,
        "miles": 0.0,
        "mileage": 0.0,
        "bonus": 0.0,
        "piece": 0.0,
        "additional": 0.0,
        "addon": True,
        "paid_through": spec.get("paidThrough") or "",
        "punches": [],
        "rate_note": rate_note,
    }


def _legacy_addon(spec: dict, punches: list[dict]) -> dict:
    pattern = spec.get("noteMatch") or ""
    hours = float(spec.get("hours") or 0)
    if pattern:
        regex = re.compile(pattern, re.I)
        for punch in punches:
            if not _host_punch(punch, spec) and punch["name"] != spec.get("paidThrough"):
                continue
            if regex.search(f"{punch['note']} {punch['task']}"):
                if spec.get("hoursFromNote") or not hours:
                    hours = tenth_once(punch["minutes"])
                break
    rate = float(spec.get("rate") or 0)
    wages = q2(hours * rate) if rate else 0.0
    return {
        "name": spec.get("memo") or "Additional line",
        "paid": True,
        "missing_rate": False,
        "raw": "",
        "sheet": "",
        "calculated": hours,
        "should": hours,
        "difference": 0.0,
        "wd": 0.0,
        "gc": hours,
        "wd_wages": 0.0,
        "gc_wages": wages,
        "rate": rate,
        "wages": wages,
        "assurity": 0.0,
        "fuel": 0.0,
        "misc": 0.0,
        "miles": 0.0,
        "mileage": 0.0,
        "bonus": 0.0,
        "piece": 0.0,
        "additional": 0.0,
        "addon": True,
        "paid_through": spec.get("paidThrough") or "",
        "punches": [],
        "rate_note": "",
    }


def _no_hours(name: str, bonus: float) -> dict:
    return {
        "name": name,
        "paid": True,
        "missing_rate": False,
        "raw": "0:00",
        "sheet": "",
        "calculated": 0.0,
        "should": 0.0,
        "difference": 0.0,
        "wd": 0.0,
        "gc": 0.0,
        "wd_wages": 0.0,
        "gc_wages": 0.0,
        "rate": None,
        "wages": 0.0,
        "assurity": 0.0,
        "fuel": 0.0,
        "misc": 0.0,
        "miles": 0.0,
        "mileage": 0.0,
        "bonus": bonus,
        "piece": 0.0,
        "additional": 0.0,
        "addon": False,
        "paid_through": "",
        "punches": [],
    }


def _clock_out(text: str) -> str:
    match = re.search(r"(\d{1,2}:\d{2}\s*[AP]M)", text)
    if not match:
        return ""
    clock = match.group(1)
    return clock[1:] if clock[:1] == "0" else clock


def _net(person: dict) -> float | None:
    if person["missing_rate"]:
        return None
    extras = person["fuel"] + person["misc"] + person["mileage"] + person["bonus"] + person["piece"] + person["additional"]
    if person["wages"] is None and not person["addon"] and not extras:
        return None
    return q2((person["wages"] or 0) + extras - person["assurity"])


def _side(person: dict) -> str | None:
    if person["addon"] or person["missing_rate"] or person["wages"] is None and not person["should"]:
        return None
    if person["wd"] and not person["gc"]:
        return "WD"
    if person["gc"] and not person["wd"]:
        return "GC"
    return None


def _companies(people: list[dict]) -> dict:
    rows = {"WD": _blank_company("WD"), "GC": _blank_company("GC"), "Week": _blank_company("Week")}
    named = []
    for person in people:
        person["net"] = _net(person)
        if person["addon"]:
            # Esias and Paulina are paid through Angel Soto Moya: count them once, on the side they worked.
            helper_wages = float(person["wages"] or 0)
            if person["wd"] or person["gc"]:
                rows["WD"]["hours"] = round(rows["WD"]["hours"] + float(person["wd"] or 0), 1)
                rows["GC"]["hours"] = round(rows["GC"]["hours"] + float(person["gc"] or 0), 1)
                rows["WD"]["wages"] = q2(rows["WD"]["wages"] + float(person["wd_wages"] or 0))
                rows["GC"]["wages"] = q2(rows["GC"]["wages"] + float(person["gc_wages"] or 0))
            else:
                rows["GC"]["hours"] = round(rows["GC"]["hours"] + float(person["should"] or 0), 1)
                rows["GC"]["wages"] = q2(rows["GC"]["wages"] + helper_wages)
            rows["Week"]["wages"] = q2(rows["Week"]["wages"] + helper_wages)
            person["side"] = None
            continue
        if person["missing_rate"] or person["wages"] is None and not person["should"]:
            person["side"] = None
            if person["bonus"]:
                rows["Week"]["thanksgiving"] = q2(rows["Week"]["thanksgiving"] + person["bonus"])
                named.append(person["name"])
            continue
        side = _side(person)
        person["side"] = side
        rows["WD"]["hours"] = round(rows["WD"]["hours"] + person["wd"], 1)
        rows["GC"]["hours"] = round(rows["GC"]["hours"] + person["gc"], 1)
        rows["WD"]["wages"] = q2(rows["WD"]["wages"] + (person["wd_wages"] or 0))
        rows["GC"]["wages"] = q2(rows["GC"]["wages"] + (person["gc_wages"] or 0))
        rows["Week"]["wages"] = q2(rows["Week"]["wages"] + (person["wages"] or 0))
        target = rows[side] if side else None
        mixed_side = None
        if not side and (person["wd"] or person["gc"]):
            mixed_side = "WD" if float(person["wd"] or 0) > float(person["gc"] or 0) else "GC"
        assurity_side = _assurity_side(person, bool(person["gc"]), float(person.get("gc_wages") or 0))
        for field, week_field in (
            ("fuel", "fuel"),
            ("misc", "misc"),
            ("mileage", "mileage"),
            ("bonus", "thanksgiving"),
            ("piece", "piece"),
            ("additional", "additional"),
            ("assurity", "assurity"),
        ):
            amount = person[field] or 0
            rows["Week"][week_field] = q2(rows["Week"][week_field] + amount)
            if field == "assurity":
                if assurity_side:
                    rows[assurity_side][week_field] = q2(rows[assurity_side][week_field] + amount)
                continue
            if target:
                target[week_field] = q2(target[week_field] + amount)
            elif mixed_side:
                rows[mixed_side][week_field] = q2(rows[mixed_side][week_field] + amount)
            elif amount:
                named.append(person["name"])
        if person["wd"] and person["gc"]:
            named.append(person["name"])
    for row in rows.values():
        row["subtotal"] = q2(row["wages"] - row["assurity"])
        row["net"] = q2(
            row["subtotal"] + row["fuel"] + row["misc"] + row["mileage"] + row["thanksgiving"] + row["piece"] + row["additional"]
        )
    rows["Week"]["hours"] = round(rows["WD"]["hours"] + rows["GC"]["hours"], 1)
    rows["named"] = sorted(set(named))
    return rows


def _blank_company(label: str) -> dict:
    return {
        "label": label,
        "hours": 0.0,
        "wages": 0.0,
        "assurity": 0.0,
        "subtotal": 0.0,
        "fuel": 0.0,
        "misc": 0.0,
        "mileage": 0.0,
        "thanksgiving": 0.0,
        "piece": 0.0,
        "additional": 0.0,
        "net": 0.0,
        "net_parts": [],
    }


def _reconciles(summary: dict, people: list[dict]) -> bool:
    week = summary["Week"]
    paid = [person for person in people if person.get("net") is not None and not person["missing_rate"]]
    nets = q2(sum(person["net"] for person in paid))
    hours_ok = abs(week["hours"] - (summary["WD"]["hours"] + summary["GC"]["hours"])) < 0.05
    wages_ok = abs((summary["WD"]["wages"] + summary["GC"]["wages"]) - week["wages"]) < 0.02
    net_ok = abs(nets - week["net"]) < 0.05
    bonus = week["thanksgiving"] if summary.get("show_bonus") else 0
    formula = q2(week["subtotal"] + week["fuel"] + week["misc"] + week["mileage"] + bonus + week["piece"] + week["additional"])
    return hours_ok and wages_ok and net_ok and abs(formula - week["net"]) < 0.02


def _needs_section(items: list[str]) -> str:
    if not items:
        return ""
    rows = "".join(f"<li>{html.escape(item)}</li>" for item in items)
    return f"<h2>Needs review</h2><ul>{rows}</ul>"


def _summary_table(summary: dict) -> str:
    show = bool(summary.get("show_bonus"))
    headers = [
        "Company", "Hours", "Wages", "Assurity", "Subtotal", "Weekly fuel bonus", "Misc. Reimb.", "Mileage",
    ]
    if show:
        headers.append(summary.get("bonus_label") or "Bonus")
    headers.extend(["Piecework", "Additional lines", "Misc deduction", "Net payable"])
    body = [
        _row_html(summary["WD"], blue=True, show_bonus=show),
        _row_html(summary["GC"], blue=False, show_bonus=show),
        _row_html(summary["Week"], total=True, show_bonus=show),
    ]
    head = "".join(f"<th>{html.escape(item)}</th>" for item in headers)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def _row_html(row: dict, blue: bool = False, total: bool = False, show_bonus: bool = False) -> str:
    cells = [
        f"<b>{html.escape(row['label'])}</b>" if total or blue else html.escape(row["label"]),
        f"{row['hours']:.1f}",
        money(row["wages"]),
        deduction(row["assurity"]),
        money(row["subtotal"]),
        money(row["fuel"]),
        money(row["misc"]),
        money(row["mileage"]),
    ]
    if show_bonus:
        cells.append(money(row["thanksgiving"]))
    cells.extend([
        money(row["piece"]),
        money(row["additional"]),
        money(0),
        money(row["net"]),
    ])
    attrs = []
    if total:
        attrs.append(" class='total'")
    elif blue:
        attrs.append(" class='wd-only'")
    rendered = []
    for index, text in enumerate(cells):
        style = " style='background:#E3F0FB;color:#000;'" if blue else ""
        cls = " class='num'" if index else ""
        rendered.append(f"<td{cls}{style}>{text}</td>")
    return f"<tr{''.join(attrs)}>{''.join(rendered)}</tr>"


def _contractor_table(people: list[dict], summary: dict) -> str:
    show = bool(summary.get("show_bonus"))
    show_hours_bonus = any(int(person.get("bonus_minutes") or 0) for person in people)
    headers = ["Contractor", "Raw"]
    if show_hours_bonus:
        headers.extend(["Bonus hrs", "Total hrs"])
    headers.extend([
        "Converted", "Rate", "GC hours", "GC wages",
        "WD hours", "WD wages", "Wages", "Assurity", "Subtotal", "Weekly fuel bonus",
        "Misc. Reimb.", "Mileage",
    ])
    if show:
        headers.append(summary.get("bonus_label") or "Bonus")
    headers.extend(["Piecework", "Additional lines", "Misc deduction", "Net payable"])
    rows = []
    for person in people:
        subtotal = None if person["wages"] is None else q2(person["wages"] - person["assurity"])
        blue = person.get("side") == "WD"
        values = [
            person["name"] + (f" — paid through {person['paid_through']}" if person["paid_through"] else ""),
            person["raw"],
        ]
        if show_hours_bonus:
            own_bonus = int(person.get("bonus_minutes") or 0)
            values.append(hmm(own_bonus) if own_bonus else "—")
            values.append(person.get("total_raw") or person["raw"])
        values.extend([
            f"{person['should']:.1f}",
            "—" if person["rate"] is None else money(person["rate"]),
            f"{person['gc']:.1f}",
            money(person["gc_wages"]),
            f"{person['wd']:.1f}",
            money(person["wd_wages"]),
            money(person["wages"]),
            deduction(person["assurity"]),
            money(subtotal),
            money(person["fuel"]),
            money(person["misc"]),
            money(person["mileage"]),
        ])
        if show:
            values.append(money(person["bonus"]))
        values.extend([
            money(person["piece"]),
            money(person["additional"]),
            money(0),
            money(person["net"]),
        ])
        cells = []
        for index, text in enumerate(values):
            style = " style='background:#E3F0FB;color:#000;'" if blue else ""
            cls = " class='num'" if index else ""
            cells.append(f"<td{cls}{style}>{html.escape(str(text))}</td>")
        cls = " class='wd-only'" if blue else ""
        rows.append(f"<tr{cls}>{''.join(cells)}</tr>")
    head = "".join(f"<th>{html.escape(item)}</th>" for item in headers)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(rows)}</tbody></table>"


def _under_table(review: dict) -> str:
    names = review["summary"].get("named") or []
    if not names:
        return ""
    shown = ", ".join(html.escape(name) for name in names)
    return (
        "<p>These contractors are named here because a non-hour amount stays in the week total only: "
        f"{shown}.</p>"
    )


def _person_section(person: dict, start: date) -> str:
    days = [start + timedelta(days=offset) for offset in range(7)]
    jobs: dict[str, dict] = defaultdict(lambda: {day: 0 for day in days})
    buckets = {}
    for punch in person["punches"]:
        if not punch["paid"]:
            continue
        jobs[punch["job"]][punch["day"]] += punch["minutes"]
        buckets[punch["job"]] = punch["bucket"]
    head = "".join(f"<th>{html.escape(day.strftime('%a %m/%d'))}</th>" for day in days)
    body = []
    for job, totals in jobs.items():
        blue = buckets.get(job) == "WD"
        cells = [f"<td>{html.escape(job)} <span class='tag'>{buckets.get(job, '')}</span></td>"]
        for day in days:
            minutes = totals[day]
            cells.append(f"<td class='num'>{hmm(minutes) if minutes else ''}</td>")
        raw = sum(totals.values())
        cells.append(f"<td class='num'>{hmm(raw)}</td>")
        cells.append(f"<td class='num'>{tenth_once(raw):.1f}</td>")
        style = " style='background:#E3F0FB;color:#000;'" if blue else ""
        rendered = "".join(cell.replace("<td", f"<td{style}", 1) if style else cell for cell in cells)
        cls = " class='wd-only'" if blue else ""
        body.append(f"<tr{cls}>{rendered}</tr>")
    notes = "".join(
        f"<li>{html.escape(punch['day'].strftime('%m/%d'))} {html.escape(punch['in'])}–{html.escape(punch['out'])} "
        f"{html.escape(punch['job'])}: {html.escape(punch['note'] or punch['task'])}</li>"
        for punch in person["punches"]
        if punch["note"] or punch["task"]
    )
    return (
        f"<section class='person'><h2>{html.escape(person['name'])}</h2>"
        f"<p>Raw {html.escape(person['raw'])}. Converted {person['should']:.1f}."
        f"{(' ' + html.escape(person['rate_note'])) if person.get('rate_note') else ''}</p>"
        f"<table class='sheet'><thead><tr><th>Job on the timesheet</th>{head}"
        f"<th>Raw total</th><th>Tenths</th></tr></thead><tbody>{''.join(body)}</tbody></table>"
        f"<ul>{notes}</ul></section>"
    )


def _aside_section(aside: list[dict], start: date) -> str:
    if not aside:
        return "<h2>Not in pay totals</h2><p>No contractors in this section.</p>"
    summary = []
    rows = []
    for group in aside:
        rate = float(group.get("rate") or 0)
        summary.append(
            "<tr><td>"
            + html.escape(group.get("name") or "")
            + "</td><td class='num'>"
            + html.escape(group.get("raw") or "0:00")
            + "</td><td class='num'>"
            + f"{float(group.get('converted') or 0):.1f}"
            + "</td><td class='num'>"
            + (money(rate) if rate else "—")
            + "</td><td class='num'>"
            + (money(group.get("wages") or 0) if rate else "—")
            + "</td></tr>"
        )
        punches = group.get("punches") or []
        if not punches:
            rows.append(
                "<tr><td>"
                + html.escape(group.get("name") or "")
                + "</td><td></td><td></td><td></td><td class='num'>0:00</td><td></td><td></td><td></td></tr>"
            )
            continue
        for punch in punches:
            rows.append(
                "<tr><td>"
                + "</td><td>".join(
                    html.escape(str(punch.get(key) or ""))
                    for key in ("name", "day", "in", "out", "raw", "job", "task", "note")
                )
                + "</td></tr>"
            )
    return (
        "<h2>Not in pay totals</h2>"
        "<p>These hours stay out of every pay table, total, and net. "
        "Manuel Chaparro and his helpers are listed here with wages at their rate. "
        "Those wages stay out of the company totals.</p>"
        "<table><thead><tr><th>Contractor</th><th>Raw</th><th>Converted</th><th>Rate</th><th>Wages</th>"
        "</tr></thead><tbody>"
        + "".join(summary)
        + "</tbody></table>"
        "<table><thead><tr><th>Contractor</th><th>Day</th><th>In</th><th>Out</th><th>Raw</th>"
        "<th>Job</th><th>Task</th><th>Notes</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
    )
