#!/usr/bin/env python3
"""Fixes for the 12/14-12/20 pay week (12/21/2026)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from payroll import clockshark
from payroll.clockshark import build_week, parse_job_detail, rate_for_week
from payroll.clockshark_download import _rows_to_csv

NOW = datetime(2026, 12, 21, 22, 0, tzinfo=timezone.utc)
START, END = date(2026, 12, 14), date(2026, 12, 20)

# Weekday, date, contractor and a shift with a break all on one line (Marco, Fri 12/18).
_INLINE_BREAK = """
Job Detail Report
Date Range: Monday, December 14, 2026 - Sunday, December 20, 2026
Noble Warehouse
Date Employee Task In Start Break End Break Break Total Out Total
Thu
12/17/2026
Garcia, Marco
General labor 6:10 AM — — — 7:38 AM 1:29
Daily Total 1:29
Fri 12/18/2026 Garcia, Marco General labor 6:04 AM 12:30 PM 3:15 PM 2:45 3:23 PM 6:34
Notes: REMOVED TIME FOR LUNCHEON
Fri 12/18/2026 Meske,
Robert
General labor 7:05 AM — — — 12:05 PM 5:00
"""

_SALARY_BONUS = """
Job Detail Report
Date Range: Monday, December 14, 2026 - Sunday, December 20, 2026
Az 85040
Date Employee Task In Start Break End Break Break Total Out Total
Sat
12/19/2026
Blank,
Christian
Other 7:00 AM — — — 3:00 PM 8:00
Notes: 8HR BONUS
"""

_TWO_PROJECTS = """
Job Detail Report
Date Range: Monday, December 14, 2026 - Sunday, December 20, 2026
Job A
Date Employee Task In Start Break End Break Break Total Out Total
Mon
12/14/2026
Orona, Joe Hang 8:00 AM — — — 4:00 PM 8:00
Notes:
Daily Total 8:00
Grand Total 8:00
Customer: Job B
Date Employee Task In Start Break End Break Break Total Out Total
Tue
12/15/2026
Orona, Joe Hang 8:00 AM — — — 4:00 PM 8:00
Notes:
Daily Total 8:00
Grand Total 8:00
Customer: Host Job
Date Employee Task In Start Break End Break Break Total Out Total
Mon
12/14/2026
Soto Moya,
Angel
Hang 8:00 AM — — — 4:00 PM 8:00
Notes: esias same time
Daily Total 8:00
Grand Total 8:00
Customer: Later Job
Date Employee Task In Start Break End Break Break Total Out Total
Wed
12/16/2026
Zane,
Tony
Hang 8:00 AM — — — 4:00 PM 8:00
Notes:
Daily Total 8:00
Grand Total 8:00
"""


def _payroll() -> dict:
    return {
        "rates": {},
        "assurity": {},
        "fuelStipend": {},
        "mileageRates": {"companyTruck": 0.6, "personalTruck": 0.76, "odometerCompanyMiles": 300000},
        "mileage": {"companyTruck": [], "odometerRule": []},
        "alwaysWd": [],
        "flatWeek": {},
        "addOns": [],
        "weeklyBonus": {"label": "Sample bonus", "amount": 0, "includeNoHours": []},
        "oneOff": [],
        "aliases": {},
    }


class InlineBreakRowTest(unittest.TestCase):
    def test_weekday_date_and_break_on_one_line_is_kept(self):
        rows = parse_job_detail(_INLINE_BREAK)
        marco = [row for row in rows if "Marco" in json.dumps(row)]
        self.assertEqual(len(marco), 2, rows)
        friday = [row for row in marco if "12/18" in json.dumps(row)]
        self.assertEqual(len(friday), 1, rows)
        self.assertEqual(int(friday[0]["MinutesTotal"]) - int(friday[0]["MinutesBreak"]), 394)
        robert = [row for row in rows if "Robert" in json.dumps(row)]
        self.assertEqual(len(robert), 1, rows)


class SalaryBonusTest(unittest.TestCase):
    def _review(self):
        from payroll.field_ledger import build_review

        payroll = _payroll()
        payroll["rates"] = {"Christian Ellis Blank": 43.75}
        payroll["flatWeek"] = {"Christian Ellis Blank": {"hours": 40, "company": "GC"}}
        payroll["aliases"] = {"Christian Blank": "Christian Ellis Blank", "Blank, Christian": "Christian Ellis Blank"}
        return build_review(_SALARY_BONUS, "", payroll, START, END), payroll

    def test_salary_plus_eight_hour_bonus(self):
        review, _payroll_data = self._review()
        person = next(p for p in review["people"] if p["name"] == "Christian Ellis Blank")
        self.assertEqual(person["should"], 40)
        self.assertEqual(person["wages"], 1750)
        self.assertEqual(person["additional"], 350)

    def test_pay_pdf_shows_salary_bonus_and_total(self):
        from pypdf import PdfReader

        from payroll.field_ledger import write_contractor_pdfs

        review, payroll = self._review()
        folder = Path(tempfile.mkdtemp())
        paths = write_contractor_pdfs(folder, review, payroll)
        pdf = next(p for p in paths if "Blank, Christian" in p.name)
        text = "\n".join(page.extract_text() or "" for page in PdfReader(pdf).pages)
        self.assertIn("Salary", text)
        self.assertIn("$1,750.00", text)
        self.assertIn("8 hr bonus: $350.00", text)
        self.assertIn("Total: $2,100.00", text)

    def test_payment_summary_has_salary_and_bonus(self):
        from openpyxl import load_workbook

        from payroll.field_ledger import write_field_review

        _review, payroll = self._review()
        folder = Path(tempfile.mkdtemp())
        _path, stats = write_field_review(folder, _SALARY_BONUS, "", payroll, START, END, NOW)
        book = load_workbook(stats["payment_summary"])
        sheet = book["GC Breakdown"]
        values = [cell for row in sheet.iter_rows(values_only=True) for cell in row if cell is not None]
        self.assertIn("Salary", [str(v).strip() for v in values])
        self.assertTrue(any("8 hr bonus" in str(v) for v in values), values)


class HelpersUnderHostTest(unittest.TestCase):
    def test_helpers_are_listed_under_angel_even_at_zero_hours(self):
        from payroll.field_ledger import build_review

        payroll = _payroll()
        payroll["rates"] = {"Angel Soto Moya": 42, "Tony Zane": 28}
        payroll["addOns"] = [
            {"memo": "Esias", "paidThrough": "Angel Soto Moya", "rate": 15, "noteMatch": "esias"},
            {"memo": "Exceptional Cleaning — Paulina", "paidThrough": "Angel Soto Moya", "rate": 35,
             "cleaningRate": 35, "otherRate": 20, "noteMatch": "paulina"},
        ]
        review = build_review(_TWO_PROJECTS, "", payroll, START, END)
        names = [p["name"] for p in review["people"]]
        angel = names.index("Angel Soto Moya")
        self.assertIn("esias", names[angel + 1].casefold(), names)
        self.assertIn("paulina", names[angel + 2].casefold(), names)
        paulina = review["people"][angel + 2]
        self.assertEqual(float(paulina.get("should") or 0), 0.0)


class RateFormulaTest(unittest.TestCase):
    def test_two_project_lines_use_and_not_equals_zero(self):
        from openpyxl import load_workbook

        from payroll.field_ledger import write_field_review

        payroll = _payroll()
        payroll["rates"] = {"Joe Orona": 32, "Angel Soto Moya": 42, "Tony Zane": 28}
        folder = Path(tempfile.mkdtemp())
        _path, stats = write_field_review(folder, _TWO_PROJECTS, "", payroll, START, END, NOW)
        book = load_workbook(stats["payment_summary"])
        sheet = book["Payment Report"]
        formulas = []
        for row in sheet.iter_rows():
            if row[0].value == "Joe Orona":
                formulas.append(str(row[1].value))
        self.assertEqual(len(formulas), 1)
        self.assertIn("AND(", formulas[0])
        self.assertNotIn("<>", formulas[0])


class TimeReportAliasRateTest(unittest.TestCase):
    def test_christian_blank_uses_christian_ellis_blank_rate(self):
        table = {"rates": {"Christian Ellis Blank": 43.75}}
        aliases = {"Christian Blank": "Christian Ellis Blank"}
        self.assertEqual(rate_for_week(table["rates"], "Christian Blank", START, aliases), 43.75)
        self.assertIsNone(rate_for_week(table["rates"], "Christian Blank", START))

    def test_load_rates_reads_aliases_from_payroll_json(self):
        home = Path(tempfile.mkdtemp())
        (home / "rates.json").write_text(json.dumps({"rates": {"Christian Ellis Blank": 43.75}}))
        (home / "payroll.json").write_text(json.dumps({"aliases": {"Christian Blank": "Christian Ellis Blank"}}))
        old = os.environ.get("NOBLE_MGR_HOME")
        os.environ["NOBLE_MGR_HOME"] = str(home)
        try:
            loaded = clockshark.load_rates()
            rows = parse_job_detail(_SALARY_BONUS)
            built = build_week(clockshark.parse_export(_rows_to_csv(rows)), START, END, loaded)
        finally:
            if old is None:
                os.environ.pop("NOBLE_MGR_HOME", None)
            else:
                os.environ["NOBLE_MGR_HOME"] = old
        self.assertEqual(built["missingRates"], [])
        christian = next(r for r in built["summary"] if r["name"] == "Christian Blank")
        self.assertEqual(christian["rate"], 43.75)


if __name__ == "__main__":
    unittest.main()


def _bonus_week(with_bonus: bool) -> str:
    bonus = """
Sat
12/19/2026
Garcia, Marco
Other 7:00 AM — — — 3:00 PM 8:00
Notes: 8HR BONUS
Sat
12/19/2026
Blank,
Christian
Other 7:00 AM — — — 3:00 PM 8:00
Notes: 8HR BONUS
""" if with_bonus else ""
    return """
Job Detail Report
Date Range: Monday, December 14, 2026 - Sunday, December 20, 2026
Noble Warehouse
Date Employee Task In Start Break End Break Break Total Out Total
Mon
12/14/2026
Garcia, Marco
General labor 6:00 AM — — — 2:00 PM 8:00
Daily Total 8:00
Tue
12/15/2026
Garcia, Marco
General labor 6:00 AM — — — 2:00 PM 8:00
""" + ("\nAz 85040\nDate Employee Task In Start Break End Break Break Total Out Total\n" + bonus if with_bonus else "")


def _bonus_payroll() -> dict:
    payroll = _payroll()
    payroll["rates"] = {"Marco Garcia": 25, "Christian Ellis Blank": 43.75}
    payroll["flatWeek"] = {"Christian Ellis Blank": {"hours": 40, "company": "GC"}}
    payroll["aliases"] = {"Christian Blank": "Christian Ellis Blank", "Blank, Christian": "Christian Ellis Blank"}
    return payroll


def _table_rows(page: str) -> list[list[str]]:
    import html as html_mod
    import re

    table = re.findall(r"<table.*?</table>", page, re.S)[1]
    rows = []
    for tr in re.findall(r"<tr.*?</tr>", table, re.S):
        rows.append([
            html_mod.unescape(re.sub("<[^>]+>", "", cell)).strip()
            for cell in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S)
        ])
    return rows


class BonusHoursColumnTest(unittest.TestCase):
    def _page(self, with_bonus: bool) -> tuple[str, dict, Path]:
        from payroll.field_ledger import write_field_review

        folder = Path(tempfile.mkdtemp())
        path, stats = write_field_review(
            folder, _bonus_week(with_bonus), "", _bonus_payroll(), START, END, NOW
        )
        return path.read_text(encoding="utf-8"), stats, folder

    def test_bonus_hours_backed_out_of_raw_into_columns_before_converted(self):
        page, _stats, _folder = self._page(True)
        rows = _table_rows(page)
        self.assertEqual(rows[0][:5], ["Contractor", "Raw", "Bonus hrs", "Total hrs", "Converted"])
        marco = next(row for row in rows if row[0] == "Marco Garcia")
        self.assertEqual(marco[1:5], ["16:00", "8:00", "24:00", "24.0"])
        christian = next(row for row in rows if row[0] == "Christian Ellis Blank")
        self.assertEqual(christian[1:5], ["0:00", "8:00", "8:00", "40.0"])

    def test_bonus_columns_hidden_when_nobody_has_bonus_hours(self):
        page, _stats, _folder = self._page(False)
        rows = _table_rows(page)
        self.assertEqual(rows[0][:3], ["Contractor", "Raw", "Converted"])
        self.assertNotIn("Bonus hrs", rows[0])
        self.assertNotIn("Total hrs", rows[0])

    def test_worked_hours_plus_bonus_pay_reconcile(self):
        from pypdf import PdfReader

        page, stats, folder = self._page(True)
        rows = _table_rows(page)
        marco = next(row for row in rows if row[0] == "Marco Garcia")
        # Hourly: Converted is the converted Total hrs, so the 8 bonus hours stay in his pay.
        self.assertEqual(marco[4], "24.0")
        self.assertIn("$600.00", marco)
        christian = next(row for row in rows if row[0] == "Christian Ellis Blank")
        self.assertIn("$1,750.00", christian)
        self.assertIn("$350.00", christian)
        self.assertIn("$2,100.00", christian)
        self.assertTrue(stats["reconciled"])

        from openpyxl import load_workbook

        sheet = load_workbook(stats["payment_summary"])["GC Breakdown"]
        values = [str(c) for row in sheet.iter_rows(values_only=True) for c in row if c is not None]
        self.assertTrue(any("8 hr bonus" in v for v in values), values)

        pdfs = list(folder.rglob("*Blank, Christian*Pay*.pdf"))
        self.assertTrue(pdfs)
        text = "\n".join(p.extract_text() or "" for p in PdfReader(pdfs[0]).pages)
        self.assertIn("8 hr bonus: $350.00", text)
        self.assertIn("Total: $2,100.00", text)

    def test_bonus_named_in_job_or_task_is_matched(self):
        from payroll.field_ledger import _is_hour_bonus

        self.assertTrue(_is_hour_bonus({"note": "8HR BONUS", "task": "Other", "job": "Az 85040"}))
        self.assertTrue(_is_hour_bonus({"note": "", "task": "Bonus", "job": ""}))
        self.assertTrue(_is_hour_bonus({"note": "", "task": "", "job": "Noble: 8 hr bonus"}))
        self.assertFalse(_is_hour_bonus({"note": "", "task": "General labor", "job": "Noble Warehouse"}))



def _summary_rows(page: str) -> dict[str, list[str]]:
    import html as html_mod
    import re

    table = re.findall(r"<table.*?</table>", page, re.S)[0]
    rows = {}
    for tr in re.findall(r"<tr.*?</tr>", table, re.S):
        cells = [
            html_mod.unescape(re.sub("<[^>]+>", "", cell)).strip()
            for cell in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S)
        ]
        rows[cells[0]] = cells
    return rows


def _amount(text: str) -> float:
    text = text.replace("$", "").replace(",", "").strip()
    return float(text) if text and text != "\u2014" else 0.0


class CompanySummaryBalanceTest(unittest.TestCase):
    def test_assurity_side_follows_hours(self):
        from payroll.field_ledger import _assurity_side

        daniel = {"assurity": 60.39, "wd": 24.8, "gc": 21.5, "wd_wages": 1116.0, "gc_wages": 967.5}
        jacob = {"assurity": 47.29, "wd": 13.9, "gc": 34.7, "wd_wages": 389.2, "gc_wages": 971.6}
        eric = {"assurity": 48.31, "wd": 53.7, "gc": 0.0, "wd_wages": 2148.0, "gc_wages": 0.0}
        andy = {"assurity": 60.49, "wd": 0.0, "gc": 43.0, "wd_wages": 0.0, "gc_wages": 1204.0}
        self.assertEqual(_assurity_side(daniel, True, 967.5), "WD")
        self.assertEqual(_assurity_side(jacob, True, 971.6), "GC")
        self.assertEqual(_assurity_side(eric, False, 0.0), "WD")
        self.assertEqual(_assurity_side(andy, True, 1204.0), "GC")
        # Fallback: the side with more hours cannot cover it, so the other side takes it.
        small_wd = {"assurity": 50.0, "wd": 2.0, "gc": 1.0, "wd_wages": 36.0, "gc_wages": 60.0}
        self.assertEqual(_assurity_side(small_wd, True, 60.0), "GC")
        # Neither side covers it: it still stays on the side with more hours, never dropped.
        neither = {"assurity": 500.0, "wd": 2.0, "gc": 1.0, "wd_wages": 36.0, "gc_wages": 18.0}
        self.assertEqual(_assurity_side(neither, True, 18.0), "WD")

    def test_gc_plus_wd_equals_week_including_esias_and_assurity(self):
        jd = Path("/workspace/cs1221/jd215.txt")
        ts = Path("/workspace/cs1221/ts215.txt")
        data = Path("/workspace/eve63/data")
        if not (jd.is_file() and data.is_dir()):
            self.skipTest("12/14-12/20 sample reports are not on this machine")
        from payroll.field_ledger import load_payroll, write_field_review

        folder = Path(tempfile.mkdtemp())
        path, stats = write_field_review(
            folder, jd.read_text(), ts.read_text() if ts.is_file() else "", load_payroll(data), START, END, NOW
        )
        rows = _summary_rows(path.read_text(encoding="utf-8"))
        header = rows["Company"]
        for index in range(1, len(header)):
            gc, wd, week = (_amount(rows[name][index]) for name in ("GC", "WD", "Week"))
            self.assertAlmostEqual(gc + wd, week, places=2, msg=header[index])
        esias_hours = 27.0
        self.assertGreaterEqual(_amount(rows["GC"][header.index("Hours")]), esias_hours)


class WeeklyTotalConversionTest(unittest.TestCase):
    def test_reports_agree_to_the_penny(self):
        jd = Path("/workspace/cs1221/jd215.txt")
        ts = Path("/workspace/cs1221/ts215.txt")
        data = Path("/workspace/eve63/data")
        if not (jd.is_file() and data.is_dir()):
            self.skipTest("12/14-12/20 sample reports are not on this machine")
        import shutil
        import subprocess

        from openpyxl import load_workbook
        from pypdf import PdfReader

        from payroll.field_ledger import load_payroll, write_field_review

        folder = Path(tempfile.mkdtemp())
        path, stats = write_field_review(
            folder, jd.read_text(), ts.read_text() if ts.is_file() else "", load_payroll(data), START, END, NOW
        )
        rows = _summary_rows(path.read_text(encoding="utf-8"))
        header = rows["Company"]
        net_col = header.index("Net payable")
        week_net = _amount(rows["Week"][net_col])

        book_path = Path(stats["payment_summary"])
        soffice = shutil.which("soffice") or shutil.which("libreoffice")
        if soffice:
            out = Path(tempfile.mkdtemp())
            subprocess.run([soffice, "--headless", "--convert-to", "xlsx", "--outdir", str(out), str(book_path)],
                           check=True, capture_output=True)
            book_path = next(out.glob("*.xlsx"))
        book = load_workbook(book_path, data_only=bool(soffice))
        sheet = book["Payment Report"]
        total_row = next(r for r in range(1, sheet.max_row + 1) if sheet.cell(r, 1).value == "GC TOTAL")
        if soffice:
            excel_net = float(sheet.cell(total_row, 7).value) + float(sheet.cell(total_row, 12).value)
            self.assertAlmostEqual(excel_net, week_net, places=2)
            self.assertAlmostEqual(float(sheet.cell(total_row, 7).value), _amount(rows["GC"][net_col]), places=2)
            self.assertAlmostEqual(float(sheet.cell(total_row, 12).value), _amount(rows["WD"][net_col]), places=2)

        pdf_total = 0.0
        import re

        for pdf in sorted(folder.rglob("*.pdf")):
            text = "\n".join(page.extract_text() or "" for page in PdfReader(pdf).pages)
            if "Mileage Reimbursement" in text:
                amounts = re.findall(r"\$[\d,]+\.\d\d", text)
                pdf_total += _amount(amounts[-1])
                continue
            if "Fuel Bonus" in text:
                amounts = re.findall(r"\$[\d,]+\.\d\d", text)
                pdf_total += _amount(amounts[-1])
                continue
            for match in re.findall(r"(?:Total|Subtotal):\s*\$([\d,]+\.\d\d)", text):
                pass
            totals = re.findall(r"^Total:\s*\$([\d,]+\.\d\d)", text, re.M)
            if totals:
                pdf_total += sum(_amount(t) for t in totals)
            else:
                pdf_total += sum(_amount(t) for t in re.findall(r"^Subtotal:\s*\$([\d,]+\.\d\d)", text, re.M))
            # Helper tables on the host PDF have a Subtotal but the host Total excludes them.
            if "Helper" in text and totals:
                subs = re.findall(r"^Subtotal:\s*\$([\d,]+\.\d\d)", text, re.M)
                pdf_total += sum(_amount(t) for t in subs[1:])
        self.assertAlmostEqual(pdf_total, week_net, places=2)


WITH_BONUS_ORDER = [
    "Contractor", "Raw", "Bonus hrs", "Total hrs", "Converted", "Rate", "GC hours", "GC wages",
    "WD hours", "WD wages", "Wages", "Assurity", "Subtotal", "Weekly fuel bonus", "Misc. Reimb.",
    "Mileage", "Piecework", "Additional lines", "Misc deduction", "Net payable",
]
NO_BONUS_ORDER = [h for h in WITH_BONUS_ORDER if h not in ("Bonus hrs", "Total hrs")]


class ColumnOrderTest(unittest.TestCase):
    def _rows(self, with_bonus: bool) -> list[list[str]]:
        from payroll.field_ledger import write_field_review

        folder = Path(tempfile.mkdtemp())
        path, _stats = write_field_review(folder, _bonus_week(with_bonus), "", _bonus_payroll(), START, END, NOW)
        return _table_rows(path.read_text(encoding="utf-8"))

    def _check_alignment(self, rows: list[list[str]], order: list[str]) -> None:
        self.assertEqual(rows[0], order)
        col = {name: i for i, name in enumerate(order)}
        for row in rows[1:]:
            self.assertEqual(len(row), len(order), row)
        marco = next(r for r in rows if r[0] == "Marco Garcia")
        self.assertEqual(marco[col["Rate"]], "$25.00")
        self.assertEqual(marco[col["GC hours"]], marco[col["Converted"]])
        self.assertEqual(marco[col["GC wages"]], marco[col["Wages"]])
        self.assertEqual(marco[col["WD hours"]], "0.0")

    def test_column_order_with_bonus_hours(self):
        rows = self._rows(True)
        self._check_alignment(rows, WITH_BONUS_ORDER)
        marco = next(r for r in rows if r[0] == "Marco Garcia")
        self.assertEqual(marco[1:6], ["16:00", "8:00", "24:00", "24.0", "$25.00"])

    def test_column_order_without_bonus_hours(self):
        self._check_alignment(self._rows(False), NO_BONUS_ORDER)


class HelperGcColumnsTest(unittest.TestCase):
    def test_esias_hours_and_pay_are_in_gc_columns_without_double_counting(self):
        jd = Path("/workspace/cs1221/jd215.txt")
        ts = Path("/workspace/cs1221/ts215.txt")
        data = Path("/workspace/eve63/data")
        if not (jd.is_file() and data.is_dir()):
            self.skipTest("12/14-12/20 sample reports are not on this machine")
        from payroll.field_ledger import load_payroll, write_field_review

        folder = Path(tempfile.mkdtemp())
        path, _stats = write_field_review(
            folder, jd.read_text(), ts.read_text() if ts.is_file() else "", load_payroll(data), START, END, NOW
        )
        page = path.read_text(encoding="utf-8")
        rows = _table_rows(page)
        col = {name: i for i, name in enumerate(rows[0])}
        esias = next(r for r in rows if r[0].startswith("Esias"))
        self.assertEqual(esias[col["GC hours"]], "27.0")
        self.assertEqual(esias[col["GC wages"]], "$405.00")
        self.assertEqual(esias[col["WD hours"]], "0.0")
        paulina = next(r for r in rows if "Paulina" in r[0])
        self.assertEqual(paulina[col["GC hours"]], "0.0")
        self.assertEqual(paulina[col["GC wages"]], "$0.00")

        summary = _summary_rows(page)
        header = summary["Company"]
        for name in ("GC hours", "GC wages", "WD hours", "WD wages"):
            total = sum(_amount(r[col[name]]) for r in rows[1:])
            side, kind = name.split()
            self.assertAlmostEqual(total, _amount(summary[side][header.index(kind.capitalize())]), places=2, msg=name)
        for index in range(1, len(header)):
            gc, wd, week = (_amount(summary[name][index]) for name in ("GC", "WD", "Week"))
            self.assertAlmostEqual(gc + wd, week, places=2, msg=header[index])
        self.assertAlmostEqual(_amount(summary["Week"][header.index("Net payable")]), 29711.88, places=2)


class ClaytonWdTest(unittest.TestCase):
    """Kelly (12/21/2026): Clayton is a WD job."""

    def test_jordan_and_clayton_hill_is_wd(self):
        from payroll.field_ledger import _wd

        for job in (
            "Jordan and Clayton Hill:Jordan and Clayton Hill-Jordan and Clayton Hill",
            "Jordan and Clayton Hill: Jordan and Clayton Hill- Jordan and Clayton Hill",
            "Clayton Hill",
        ):
            self.assertTrue(_wd(job, "Brandon Hermaszewski", {}), job)
        self.assertFalse(_wd("Noble General Contracting:Noble GC:Noble Warehouse", "Marco Garcia", {}))

    def test_clayton_hours_are_wd_and_reports_agree_to_the_penny(self):
        jd = Path("/workspace/cs1221/jd215.txt")
        ts = Path("/workspace/cs1221/ts215.txt")
        data = Path("/workspace/eve63/data")
        if not (jd.is_file() and data.is_dir()):
            self.skipTest("12/14-12/20 sample reports are not on this machine")
        import re
        import shutil
        import subprocess

        from openpyxl import load_workbook
        from pypdf import PdfReader

        from payroll.field_ledger import build_review, load_payroll, write_field_review

        payroll = load_payroll(data)
        review = build_review(jd.read_text(), ts.read_text() if ts.is_file() else "", payroll, START, END)
        clayton = [
            p for person in review["people"] for p in (person.get("punches") or [])
            if "clayton" in str(p.get("job", "")).lower()
        ]
        self.assertEqual(len(clayton), 6)
        for punch in clayton:
            self.assertEqual(punch["bucket"], "WD", punch["job"])

        folder = Path(tempfile.mkdtemp())
        path, stats = write_field_review(
            folder, jd.read_text(), ts.read_text() if ts.is_file() else "", payroll, START, END, NOW
        )
        page = path.read_text(encoding="utf-8")
        summary = _summary_rows(page)
        header = summary["Company"]
        for index in range(1, len(header)):
            gc, wd, week = (_amount(summary[name][index]) for name in ("GC", "WD", "Week"))
            self.assertAlmostEqual(gc + wd, week, places=2, msg=header[index])
        rows = _table_rows(page)
        col = {name: i for i, name in enumerate(rows[0])}
        for name in ("GC hours", "GC wages", "WD hours", "WD wages"):
            side, kind = name.split()
            self.assertAlmostEqual(
                sum(_amount(r[col[name]]) for r in rows[1:]),
                _amount(summary[side][header.index(kind.capitalize())]), places=2, msg=name,
            )
        net_col = header.index("Net payable")
        week_net = _amount(summary["Week"][net_col])
        self.assertAlmostEqual(week_net, 29711.88, places=2)

        # Clayton is on the WD breakdown only.
        book_path = Path(stats["payment_summary"])
        book = load_workbook(book_path)
        for title in book.sheetnames:
            text = " ".join(str(c.value) for row in book[title].iter_rows() for c in row if c.value is not None)
            if "Clayton" in text and title.upper().startswith("GC"):
                self.fail(f"Clayton is still on {title}")
        soffice = shutil.which("soffice") or shutil.which("libreoffice")
        if soffice:
            out = Path(tempfile.mkdtemp())
            subprocess.run([soffice, "--headless", "--convert-to", "xlsx", "--outdir", str(out), str(book_path)],
                           check=True, capture_output=True)
            sheet = load_workbook(next(out.glob("*.xlsx")), data_only=True)["Payment Report"]
            total_row = next(r for r in range(1, sheet.max_row + 1) if sheet.cell(r, 1).value == "GC TOTAL")
            self.assertAlmostEqual(float(sheet.cell(total_row, 7).value), _amount(summary["GC"][net_col]), places=2)
            self.assertAlmostEqual(float(sheet.cell(total_row, 12).value), _amount(summary["WD"][net_col]), places=2)

        pdf_side = {"GC": 0.0, "WD": 0.0}
        for pdf in sorted(folder.rglob("*.pdf")):
            text = "\n".join(pg.extract_text() or "" for pg in PdfReader(pdf).pages)
            side = next(part for part in pdf.parts if part in {"GC", "WD"})
            if "clayton" in text.lower():
                self.assertEqual(side, "WD", pdf.name)
            if "Mileage Reimbursement" in text or "Fuel Bonus" in text:
                pdf_side[side] += _amount(re.findall(r"\$[\d,]+\.\d\d", text)[-1])
                continue
            totals = re.findall(r"^Total:\s*\$([\d,]+\.\d\d)", text, re.M)
            if totals:
                pdf_side[side] += sum(_amount(t) for t in totals)
            else:
                pdf_side[side] += sum(_amount(t) for t in re.findall(r"^Subtotal:\s*\$([\d,]+\.\d\d)", text, re.M))
            if "Helper" in text and totals:
                pdf_side[side] += sum(_amount(t) for t in re.findall(r"^Subtotal:\s*\$([\d,]+\.\d\d)", text, re.M)[1:])
        self.assertAlmostEqual(sum(pdf_side.values()), week_net, places=2)
        self.assertAlmostEqual(pdf_side["GC"], _amount(summary["GC"][net_col]), places=2)
        self.assertAlmostEqual(pdf_side["WD"], _amount(summary["WD"][net_col]), places=2)


class LarkspurBetandourtWdTest(unittest.TestCase):
    """Kelly (12/21/2026): 10130 E Larkspur Dr (Betancourt / Betandourt) is a WD job.

    Kelly disregarded the earlier Chad Miller request, so Chad Miller stays GC.
    """

    def test_larkspur_betandourt_is_wd_and_chad_miller_stays_gc(self):
        from payroll.field_ledger import _wd

        for job in (
            "10130 E Larkspur Dr Scottsdale, Az  85260",
            "Noble Windows & Doors LLC:26-WD-BETANDOURT-WINDOWS DOORS-222- 10130 E Larkspur Dr Scottsdale, Az 85260",
            "BETANDOURT",
            "Betancourt",
        ):
            self.assertTrue(_wd(job, "Jacob Jones", {}), job)
        for job in (
            "Chad Miller:26-GC-Miller-Bathroom Shower-4419 E Thorn Tree Dr-007",
            "Chad Miller: 26- GC-Miller- Bathroom Shower-4419 E Thorn Tree Dr- 007",
            "Noble General Contracting:Noble GC:Noble Warehouse",
        ):
            self.assertFalse(_wd(job, "Andy Gomez", {}), job)

    def test_jacob_and_daniel_larkspur_hours_are_wd_and_reports_agree_to_the_penny(self):
        jd = Path("/workspace/cs1221/jd215.txt")
        ts = Path("/workspace/cs1221/ts215.txt")
        data = Path("/workspace/eve63/data")
        if not (jd.is_file() and data.is_dir()):
            self.skipTest("12/14-12/20 sample reports are not on this machine")
        import re
        import shutil
        import subprocess

        from openpyxl import load_workbook
        from pypdf import PdfReader

        from payroll.field_ledger import build_review, load_payroll, write_field_review

        payroll = load_payroll(data)
        review = build_review(jd.read_text(), ts.read_text() if ts.is_file() else "", payroll, START, END)
        larkspur = [
            p for person in review["people"] for p in (person.get("punches") or [])
            if "larkspur" in str(p.get("job", "")).lower()
        ]
        self.assertEqual(sorted(p["name"] for p in larkspur), ["Daniel Smalley", "Jacob Jones"])
        for punch in larkspur:
            self.assertEqual(punch["bucket"], "WD", punch["job"])
        miller = [
            p for person in review["people"] for p in (person.get("punches") or [])
            if "chad miller" in str(p.get("job", "")).lower()
        ]
        self.assertEqual(len(miller), 2)
        for punch in miller:
            self.assertEqual(punch["bucket"], "GC", punch["job"])

        people = {p["name"]: p for p in review["people"]}
        jacob = people["Jacob Jones"]
        self.assertGreater(jacob["wd"], jacob["gc"])
        daniel = people["Daniel Smalley"]
        self.assertGreater(daniel["wd"], daniel["gc"])

        folder = Path(tempfile.mkdtemp())
        path, stats = write_field_review(
            folder, jd.read_text(), ts.read_text() if ts.is_file() else "", payroll, START, END, NOW
        )
        page = path.read_text(encoding="utf-8")
        summary = _summary_rows(page)
        header = summary["Company"]
        for index in range(1, len(header)):
            gc, wd, week = (_amount(summary[name][index]) for name in ("GC", "WD", "Week"))
            self.assertAlmostEqual(gc + wd, week, places=2, msg=header[index])
        rows = _table_rows(page)
        col = {name: i for i, name in enumerate(rows[0])}
        for name in ("GC hours", "GC wages", "WD hours", "WD wages"):
            side, kind = name.split()
            self.assertAlmostEqual(
                sum(_amount(r[col[name]]) for r in rows[1:]),
                _amount(summary[side][header.index(kind.capitalize())]), places=2, msg=name,
            )
        for who in ("Jacob Jones", "Daniel Smalley"):
            row = next(r for r in rows[1:] if r[0] == who)
            self.assertGreater(_amount(row[col["WD hours"]]), _amount(row[col["GC hours"]]), who)
            self.assertEqual(row[col["Assurity"]], "-$47.29" if who == "Jacob Jones" else "-$60.39", who)
        net_col = header.index("Net payable")
        week_net = _amount(summary["Week"][net_col])

        book_path = Path(stats["payment_summary"])
        soffice = shutil.which("soffice") or shutil.which("libreoffice")
        if soffice:
            out = Path(tempfile.mkdtemp())
            subprocess.run([soffice, "--headless", "--convert-to", "xlsx", "--outdir", str(out), str(book_path)],
                           check=True, capture_output=True)
            sheet = load_workbook(next(out.glob("*.xlsx")), data_only=True)["Payment Report"]
            total_row = next(r for r in range(1, sheet.max_row + 1) if sheet.cell(r, 1).value == "GC TOTAL")
            self.assertAlmostEqual(float(sheet.cell(total_row, 7).value), _amount(summary["GC"][net_col]), places=2)
            self.assertAlmostEqual(float(sheet.cell(total_row, 12).value), _amount(summary["WD"][net_col]), places=2)

        pdf_side = {"GC": 0.0, "WD": 0.0}
        jacob_pdfs = set()
        daniel_pdfs = set()
        for pdf in sorted(folder.rglob("*.pdf")):
            text = "\n".join(pg.extract_text() or "" for pg in PdfReader(pdf).pages)
            side = next(part for part in pdf.parts if part in {"GC", "WD"})
            if "larkspur" in text.lower() or "betandourt" in text.lower():
                self.assertEqual(side, "WD", pdf.name)
            if "chad miller" in text.lower():
                self.assertEqual(side, "GC", pdf.name)
            if "Jones, Jacob" in pdf.name and " Pay " in pdf.name:
                jacob_pdfs.add(side)
            if "Smalley, Daniel" in pdf.name and " Pay " in pdf.name:
                daniel_pdfs.add(side)
            if "Mileage Reimbursement" in text or "Fuel Bonus" in text:
                pdf_side[side] += _amount(re.findall(r"\$[\d,]+\.\d\d", text)[-1])
                continue
            totals = re.findall(r"^Total:\s*\$([\d,]+\.\d\d)", text, re.M)
            if totals:
                pdf_side[side] += sum(_amount(t) for t in totals)
            else:
                pdf_side[side] += sum(_amount(t) for t in re.findall(r"^Subtotal:\s*\$([\d,]+\.\d\d)", text, re.M))
            if "Helper" in text and totals:
                pdf_side[side] += sum(_amount(t) for t in re.findall(r"^Subtotal:\s*\$([\d,]+\.\d\d)", text, re.M)[1:])
        self.assertEqual(jacob_pdfs, {"GC", "WD"})
        self.assertEqual(daniel_pdfs, {"GC", "WD"})
        self.assertAlmostEqual(sum(pdf_side.values()), week_net, places=2)
        self.assertAlmostEqual(pdf_side["GC"], _amount(summary["GC"][net_col]), places=2)
        self.assertAlmostEqual(pdf_side["WD"], _amount(summary["WD"][net_col]), places=2)


class JacobAssurityGcOverrideTest(unittest.TestCase):
    """Kelly (12/21/2026): move Assurity to GC for Jacob Jones."""

    def test_override_puts_jacob_on_gc_and_leaves_everyone_else(self):
        from payroll.field_ledger import _assurity_side

        jacob = {"name": "Jacob Jones", "assurity": 47.29, "wd": 29.1, "gc": 19.5, "wd_wages": 814.8, "gc_wages": 546.0}
        self.assertEqual(_assurity_side(jacob, True, 546.0), "GC")
        # Same split under another name still follows the general more-WD-hours rule.
        other = dict(jacob, name="Someone Else")
        self.assertEqual(_assurity_side(other, True, 546.0), "WD")
        daniel = {"name": "Daniel Smalley", "assurity": 60.39, "wd": 30.2, "gc": 16.1, "wd_wages": 1359.0, "gc_wages": 724.5}
        self.assertEqual(_assurity_side(daniel, True, 724.5), "WD")

    def test_jacob_assurity_is_on_gc_pay_pdf_and_reports_agree(self):
        jd = Path("/workspace/cs1221/jd215.txt")
        ts = Path("/workspace/cs1221/ts215.txt")
        data = Path("/workspace/eve63/data")
        if not (jd.is_file() and data.is_dir()):
            self.skipTest("12/14-12/20 sample reports are not on this machine")
        import re

        from pypdf import PdfReader

        from payroll.field_ledger import load_payroll, write_field_review

        payroll = load_payroll(data)
        payroll["alwaysWd"] = ["Eric Havins"]  # as on the office PC
        folder = Path(tempfile.mkdtemp())
        path, stats = write_field_review(
            folder, jd.read_text(), ts.read_text() if ts.is_file() else "", payroll, START, END, NOW
        )
        page = path.read_text(encoding="utf-8")
        summary = _summary_rows(page)
        header = summary["Company"]
        a_col, net_col = header.index("Assurity"), header.index("Net payable")
        for index in range(1, len(header)):
            gc, wd, week = (_amount(summary[name][index]) for name in ("GC", "WD", "Week"))
            self.assertAlmostEqual(gc + wd, week, places=2, msg=header[index])
        self.assertAlmostEqual(_amount(summary["GC"][a_col]), -286.62, places=2)
        self.assertAlmostEqual(_amount(summary["WD"][a_col]), -108.70, places=2)
        week_net = _amount(summary["Week"][net_col])

        gc_pdf = next(folder.rglob("GC - Jones, Jacob - Pay*.pdf"))
        wd_pdf = next(folder.rglob("WD - Jones, Jacob - Pay*.pdf"))
        gc_text = "\n".join(pg.extract_text() or "" for pg in PdfReader(gc_pdf).pages)
        wd_text = "\n".join(pg.extract_text() or "" for pg in PdfReader(wd_pdf).pages)
        self.assertIn("Assurity. from GC: -$47.29", gc_text)
        self.assertIn("Total: $498.71", gc_text)
        self.assertNotIn("Assurity", wd_text)
        self.assertIn("Total: $814.80", wd_text)
        daniel_wd = next(folder.rglob("WD - Smalley, Daniel - Pay*.pdf"))
        self.assertIn("Assurity. from WD: -$60.39", "\n".join(pg.extract_text() or "" for pg in PdfReader(daniel_wd).pages))

        pdf_side = {"GC": 0.0, "WD": 0.0}
        for pdf in sorted(folder.rglob("*.pdf")):
            text = "\n".join(pg.extract_text() or "" for pg in PdfReader(pdf).pages)
            side = next(part for part in pdf.parts if part in {"GC", "WD"})
            if "Mileage Reimbursement" in text or "Fuel Bonus" in text:
                pdf_side[side] += _amount(re.findall(r"\$[\d,]+\.\d\d", text)[-1])
                continue
            totals = re.findall(r"^Total:\s*\$([\d,]+\.\d\d)", text, re.M)
            if totals:
                pdf_side[side] += sum(_amount(t) for t in totals)
            else:
                pdf_side[side] += sum(_amount(t) for t in re.findall(r"^Subtotal:\s*\$([\d,]+\.\d\d)", text, re.M))
            if "Helper" in text and totals:
                pdf_side[side] += sum(_amount(t) for t in re.findall(r"^Subtotal:\s*\$([\d,]+\.\d\d)", text, re.M)[1:])
        self.assertAlmostEqual(sum(pdf_side.values()), week_net, places=2)
        self.assertAlmostEqual(pdf_side["GC"], _amount(summary["GC"][net_col]), places=2)
        self.assertAlmostEqual(pdf_side["WD"], _amount(summary["WD"][net_col]), places=2)


class LaushOdometerMileageTest(unittest.TestCase):
    """Kelly (12/21/2026): Matthew Laush's odometer readings count as mileage at $0.60/mile, on GC."""

    LAUSH_NOTES = [
        (date(2026, 12, 14), "300625 Pick up cab handles for kampf"),
        (date(2026, 12, 14), "Check on paint progress 300754"),
        (date(2026, 12, 15), "300754 Water test check. Source and pick up prism grout."),
        (date(2026, 12, 15), "300889"),
        (date(2026, 12, 16), "300889 Tile 300952"),
        (date(2026, 12, 17), "300952 Check on floor tile at home depot."),
        (date(2026, 12, 17), "Fix spots of tile in master shower 301064"),
        (date(2026, 12, 18), "301064 Check on progress with girardo. Scrap out job. Haul off dump trailer"),
        (date(2026, 12, 18), "Help unload multi-slide doors. Oil change 301197"),
    ]

    def _payroll(self):
        return {
            "mileageRates": {"companyTruck": 0.60, "personalTruck": 0.76, "odometerCompanyMiles": 300000},
            "mileage": {"companyTruck": ["Nicholas Sturgeon", "Matthew Laush"], "odometerRule": ["Marco Garcia"]},
        }

    def test_laush_odometer_readings_without_the_word_miles(self):
        from payroll.field_ledger import _mileage

        punches = [{"day": day, "note": note} for day, note in self.LAUSH_NOTES]
        miles, amount = _mileage(punches, "Matthew Laush", self._payroll())
        self.assertEqual(miles, 572.0)
        self.assertEqual(amount, 343.20)

    def test_sturgeon_explicit_miles_are_not_double_counted(self):
        from payroll.field_ledger import _mileage

        punches = [
            {"day": date(2026, 12, 15), "note": "Install cabinets at BBQ area Haul trailer and store 25 miles"},
            {"day": date(2026, 12, 18), "note": "Haul extra materials/tools out 43 miles"},
        ]
        self.assertEqual(_mileage(punches, "Nicholas Sturgeon", self._payroll()), (68.0, 40.80))

    def test_note_after_a_page_break_stays_with_its_punch(self):
        text = (
            "Noble General Contracting:Noble GC:Noble Warehouse\n"
            "Date Employee Task In Start Break End Break Break Total Out Total\n"
            "Fri 12/18/2026 Laush, \nMatthew\nGeneral labor 9:27 AM — — — 12:23 PM 2:56\n"
            "Powered by ClockShark Page 25\n"
            "Generated: Monday, December 21, 2026 8:01 PM\n"
            "Notes: Help unload multi-slide doors. \nOil change \n301197\n"
            "Daily Total 2:56\n"
        )
        rows = parse_job_detail(text)
        laush = [r for r in rows if r.get("EmployeeLName") == "Laush"]
        self.assertEqual(len(laush), 1)
        self.assertIn("301197", laush[0].get("Notes") or "")

    def test_week_reports_include_laush_mileage_and_agree_to_the_penny(self):
        jd = Path("/workspace/cs1221/jd215.txt")
        ts = Path("/workspace/cs1221/ts215.txt")
        data = Path("/workspace/eve63/data")
        if not (jd.is_file() and data.is_dir()):
            self.skipTest("12/14-12/20 sample reports are not on this machine")
        import re

        from pypdf import PdfReader

        from payroll.field_ledger import build_review, load_payroll, write_field_review

        payroll = load_payroll(data)
        payroll["alwaysWd"] = ["Eric Havins"]
        payroll["mileage"] = {"companyTruck": ["Nicholas Sturgeon", "Matthew Laush"], "odometerRule": ["Marco Garcia"]}
        review = build_review(jd.read_text(), ts.read_text() if ts.is_file() else "", payroll, START, END)
        people = {p["name"]: p for p in review["people"]}
        self.assertEqual(people["Matthew Laush"]["miles"], 572.0)
        self.assertEqual(people["Matthew Laush"]["mileage"], 343.20)
        self.assertEqual(people["Nicholas Sturgeon"]["mileage"], 40.80)
        self.assertEqual(people["Marco Garcia"]["mileage"], 231.80)

        folder = Path(tempfile.mkdtemp())
        path, stats = write_field_review(
            folder, jd.read_text(), ts.read_text() if ts.is_file() else "", payroll, START, END, NOW
        )
        summary = _summary_rows(path.read_text(encoding="utf-8"))
        header = summary["Company"]
        m_col, net_col = header.index("Mileage"), header.index("Net payable")
        self.assertAlmostEqual(_amount(summary["GC"][m_col]), 615.80, places=2)
        self.assertAlmostEqual(_amount(summary["WD"][m_col]), 0.0, places=2)
        for index in range(1, len(header)):
            gc, wd, week = (_amount(summary[name][index]) for name in ("GC", "WD", "Week"))
            self.assertAlmostEqual(gc + wd, week, places=2, msg=header[index])
        week_net = _amount(summary["Week"][net_col])

        mile_pdf = next(folder.rglob("GC - Laush, Matthew - Mileage Reimbursement*.pdf"))
        text = "\n".join(pg.extract_text() or "" for pg in PdfReader(mile_pdf).pages)
        for day, start_odo, end_odo, miles in (
            ("12/14/2026", "300625", "300754", "129"),
            ("12/15/2026", "300754", "300889", "135"),
            ("12/16/2026", "300889", "300952", "63"),
            ("12/17/2026", "300952", "301064", "112"),
            ("12/18/2026", "301064", "301197", "133"),
        ):
            self.assertRegex(text, rf"{day}\s+{start_odo}\s+{end_odo}\s+{miles}\b")
        self.assertIn("$343.20", text)

        pdf_side = {"GC": 0.0, "WD": 0.0}
        for pdf in sorted(folder.rglob("*.pdf")):
            body = "\n".join(pg.extract_text() or "" for pg in PdfReader(pdf).pages)
            side = next(part for part in pdf.parts if part in {"GC", "WD"})
            if "Mileage Reimbursement" in body or "Fuel Bonus" in body:
                pdf_side[side] += _amount(re.findall(r"\$[\d,]+\.\d\d", body)[-1])
                continue
            totals = re.findall(r"^Total:\s*\$([\d,]+\.\d\d)", body, re.M)
            if totals:
                pdf_side[side] += sum(_amount(t) for t in totals)
            else:
                pdf_side[side] += sum(_amount(t) for t in re.findall(r"^Subtotal:\s*\$([\d,]+\.\d\d)", body, re.M))
            if "Helper" in body and totals:
                pdf_side[side] += sum(_amount(t) for t in re.findall(r"^Subtotal:\s*\$([\d,]+\.\d\d)", body, re.M)[1:])
        self.assertAlmostEqual(sum(pdf_side.values()), week_net, places=2)
        self.assertAlmostEqual(pdf_side["GC"], _amount(summary["GC"][net_col]), places=2)
        self.assertAlmostEqual(pdf_side["WD"], _amount(summary["WD"][net_col]), places=2)
