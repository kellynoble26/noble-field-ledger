#!/usr/bin/env python3
"""Payroll fixes for ClockShark parsing, Esias PDFs, weekly folders, and reallocated shop time."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from payroll.clockshark import parse_job_detail
from payroll.field_ledger import (
    _mileage,
    _mileage_days,
    _wd,
    build_review,
    pay_pdf_week_folder,
    write_contractor_pdfs,
)

NOW = datetime(2026, 12, 28, 18, 0, tzinfo=timezone.utc)
START, END = date(2026, 12, 21), date(2026, 12, 27)
WEEK_FOLDER = "2026_12-21 to 12-27"


def _payroll() -> dict:
    return {
        "rates": {
            "Andy Gomez": 28,
            "Brandon Hermaszewski": 28,
            "Daniel Smalley": 45,
            "Jacob Jones": 28,
            "Matthew Laush": 25,
            "Marco Garcia": 25,
            "Angel Soto Moya": 42,
        },
        "assurity": {},
        "fuelStipend": {},
        "mileageRates": {"companyTruck": 0.60, "personalTruck": 0.76, "odometerCompanyMiles": 300000},
        "mileage": {"companyTruck": ["Nicholas Sturgeon", "Matthew Laush"], "odometerRule": ["Marco Garcia"]},
        "alwaysWd": [],
        "flatWeek": {},
        "addOns": [
            {"memo": "Esias", "paidThrough": "Angel Soto Moya", "rate": 15, "noteMatch": "esias"},
            {
                "memo": "Exceptional Cleaning — Paulina",
                "paidThrough": "Angel Soto Moya",
                "rate": 35,
                "cleaningRate": 35,
                "otherRate": 20,
                "noteMatch": "paulina",
            },
        ],
        "weeklyBonus": {"label": "Sample bonus", "amount": 0, "includeNoHours": []},
        "oneOff": [],
        "aliases": {},
    }


_WD_SHOP_WEEK = """
Job Detail Report
Date Range: Monday, December 21, 2026 - Sunday, December 27, 2026
Noble General Contracting:Noble Office-4001 E Broadway Rd Suite B-11 Phx,
Az 85040
Date Employee Task In Start Break End Break Break Total Out Total
Tue 12/22/2026 Soto Moya, Angel ESTIMATING 7:49 AM — — — 10:23 AM 2:34
Daily Total 2:34
Noble Windows & Doors LLC:Noble W&D
Date Employee Task In Start Break End Break Break Total Out Total
Mon 12/21/2026 Gomez, Andy General labor 7:00 AM — — — 1:26 PM 6:26
Daily Total 6:26
Tue 12/22/2026 Hermaszewski, Brandon General labor 7:00 AM — — — 8:27 AM 1:27
Daily Total 1:27
Wed 12/23/2026 Smalley, Daniel General labor 7:00 AM — — — 10:21 AM 3:21
Daily Total 3:21
Noble Showroom
Date Employee Task In Start Break End Break Break Total Out Total
Thu 12/24/2026 Laush, Matthew General labor 8:00 AM — — — 10:00 AM 2:00
Daily Total 2:00
Noble Warehouse
Date Employee Task In Start Break End Break Break Total Out Total
Fri 12/25/2026 Garcia, Marco General labor 6:10 AM — — — 7:38 AM 1:29
Daily Total 1:29
Noble Windows & Doors LLC:26-WD-BETANDOURT-WINDOWS DOORS-222- 10130 E Larkspur Dr Scottsdale, Az 85260
Date Employee Task In Start Break End Break Break Total Out Total
Mon 12/21/2026 Jones, Jacob Install 8:00 AM — — — 10:48 AM 2:48
Daily Total 2:48
"""


class NobleWdShopParseTest(unittest.TestCase):
    """12/21-12/27 W&D shop punches must stay on the W&D job, not Az 85040 / GC."""

    def test_wd_shop_showroom_and_warehouse_jobs_are_parsed_and_classified(self):
        rows = parse_job_detail(_WD_SHOP_WEEK)
        by_name = {(row["EmployeeFName"], row["EmployeeLName"]): row for row in rows}
        andy = by_name[("Andy", "Gomez")]
        brandon = by_name[("Brandon", "Hermaszewski")]
        daniel = by_name[("Daniel", "Smalley")]
        matt = by_name[("Matthew", "Laush")]
        marco = by_name[("Marco", "Garcia")]
        jacob = by_name[("Jacob", "Jones")]
        self.assertEqual(andy["Customer: Job"], "Noble Windows & Doors LLC:Noble W&D")
        self.assertEqual(brandon["Customer: Job"], "Noble Windows & Doors LLC:Noble W&D")
        self.assertEqual(daniel["Customer: Job"], "Noble Windows & Doors LLC:Noble W&D")
        self.assertNotEqual(andy["Customer: Job"], "Az 85040")
        self.assertEqual(matt["Customer: Job"], "Noble Showroom")
        self.assertEqual(marco["Customer: Job"], "Noble Warehouse")
        self.assertIn("26-WD-BETANDOURT", jacob["Customer: Job"])
        self.assertTrue(_wd(andy["Customer: Job"], "Andy Gomez", {}))
        self.assertTrue(_wd(brandon["Customer: Job"], "Brandon Hermaszewski", {}))
        self.assertTrue(_wd(daniel["Customer: Job"], "Daniel Smalley", {}))
        self.assertTrue(_wd(matt["Customer: Job"], "Matthew Laush", {}))
        self.assertTrue(_wd(jacob["Customer: Job"], "Jacob Jones", {}))
        self.assertFalse(_wd(marco["Customer: Job"], "Marco Garcia", {}))

    def test_parsed_wd_shop_hours_land_on_wd_not_gc(self):
        review = build_review(_WD_SHOP_WEEK, "", _payroll(), START, END)
        people = {person["name"]: person for person in review["people"]}
        self.assertGreater(people["Andy Gomez"]["wd"], 0)
        self.assertEqual(people["Andy Gomez"]["gc"], 0.0)
        self.assertGreater(people["Brandon Hermaszewski"]["wd"], 0)
        self.assertEqual(people["Brandon Hermaszewski"]["gc"], 0.0)
        self.assertGreater(people["Daniel Smalley"]["wd"], 0)
        self.assertEqual(people["Daniel Smalley"]["gc"], 0.0)
        self.assertGreater(people["Matthew Laush"]["wd"], 0)
        self.assertEqual(people["Matthew Laush"]["gc"], 0.0)
        self.assertEqual(people["Jacob Jones"]["wd"], 2.8)
        self.assertEqual(people["Jacob Jones"]["gc"], 0.0)
        self.assertGreater(people["Marco Garcia"]["gc"], 0)
        self.assertEqual(people["Marco Garcia"]["wd"], 0.0)
        jacob_jobs = {punch["job"] for punch in people["Jacob Jones"]["punches"]}
        self.assertTrue(any("BETANDOURT" in job for job in jacob_jobs), jacob_jobs)


class OdometerPunctuationRegressionTest(unittest.TestCase):
    def test_laush_office_period_reading_pays_161_miles(self):
        punches = [
            {"day": date(2026, 12, 21), "note": "301345 shop"},
            {"day": date(2026, 12, 21), "note": "301401"},
            {"day": date(2026, 12, 22), "note": "301401 leave office.301506"},
        ]
        miles, amount = _mileage(punches, "Matthew Laush", _payroll())
        self.assertEqual(miles, 161.0)
        self.assertEqual(amount, 96.60)
        days = {row["day"]: row for row in _mileage_days(punches)}
        self.assertEqual(days[date(2026, 12, 22)]["end"], 301506)
        self.assertEqual(days[date(2026, 12, 22)]["miles"], 105)

    def test_zip_code_is_not_an_odometer_reading(self):
        punches = [
            {"day": date(2026, 12, 22), "note": "301401 leave office Az 85040"},
            {"day": date(2026, 12, 22), "note": "back to shop"},
        ]
        miles, amount = _mileage(punches, "Matthew Laush", _payroll())
        self.assertEqual(miles, 0.0)
        self.assertEqual(amount, 0.0)


_ESIAS_WEEK = """
Job Detail Report
Date Range: Monday, December 21, 2026 - Sunday, December 27, 2026
Noble Warehouse
Date Employee Task In Start Break End Break Break Total Out Total
Mon 12/21/2026 Soto Moya, Angel General labor 7:00 AM — — — 11:00 AM 4:00
Notes: esias same time
Daily Total 4:00
Noble Windows & Doors LLC:26-WD-PINO
Date Employee Task In Start Break End Break Break Total Out Total
Tue 12/22/2026 Soto Moya, Angel Install 7:00 AM — — — 10:00 AM 3:00
Notes: esias same time
Daily Total 3:00
Noble Warehouse
Date Employee Task In Start Break End Break Break Total Out Total
Wed 12/23/2026 Soto Moya, Angel General labor 7:00 AM — — — 8:00 AM 1:00
Notes: paulina same time cleaning
Daily Total 1:00
"""

_ESIAS_GC_ONLY = """
Job Detail Report
Date Range: Monday, December 21, 2026 - Sunday, December 27, 2026
Noble Warehouse
Date Employee Task In Start Break End Break Break Total Out Total
Mon 12/21/2026 Soto Moya, Angel General labor 7:00 AM — — — 11:00 AM 4:00
Notes: esias same time
Daily Total 4:00
"""

_NO_ESIAS = """
Job Detail Report
Date Range: Monday, December 21, 2026 - Sunday, December 27, 2026
Noble Warehouse
Date Employee Task In Start Break End Break Break Total Out Total
Mon 12/21/2026 Soto Moya, Angel General labor 7:00 AM — — — 11:00 AM 4:00
Daily Total 4:00
"""


def _pdf_text(path: Path) -> str:
    from pypdf import PdfReader

    return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)


class EsiasPayPdfTest(unittest.TestCase):
    def test_esias_gets_separate_gc_and_wd_pdfs_and_is_not_on_angel(self):
        payroll = _payroll()
        review = build_review(_ESIAS_WEEK, "", payroll, START, END)
        names = [person["name"] for person in review["people"]]
        angel = names.index("Angel Soto Moya")
        self.assertIn("esias", names[angel + 1].casefold(), names)
        self.assertIn("paulina", names[angel + 2].casefold(), names)

        folder = Path(tempfile.mkdtemp()) / "Pay PDFs"
        paths = write_contractor_pdfs(folder, review, payroll)
        gc_esias = folder / "GC" / WEEK_FOLDER / "GC - Esias - Pay 12-21 to 12-27-2026.pdf"
        wd_esias = folder / "WD" / WEEK_FOLDER / "WD - Esias - Pay 12-21 to 12-27-2026.pdf"
        self.assertTrue(gc_esias.is_file(), [path.name for path in paths])
        self.assertTrue(wd_esias.is_file(), [path.name for path in paths])
        gc_text = _pdf_text(gc_esias)
        wd_text = _pdf_text(wd_esias)
        for text, company in ((gc_text, "Noble General Contracting"), (wd_text, "Noble Windows & Doors")):
            self.assertIn("Contractor: Esias", text)
            self.assertIn(company, text)
            self.assertIn("Helper / Paid to Angel Soto", text)
            self.assertIn("Hours", text)
            self.assertIn("Rate", text)
            self.assertIn("Cost", text)
            self.assertIn("Subtotal:", text)
            self.assertIn("Total:", text)
            self.assertIn("$15.00", text)
        self.assertIn("Noble Warehouse", gc_text)
        self.assertIn("26-WD-PINO", wd_text)

        angel_pdfs = [path for path in paths if "Moya, Angel" in path.name and " Pay " in path.name]
        self.assertTrue(angel_pdfs)
        for path in angel_pdfs:
            text = _pdf_text(path)
            self.assertNotIn("Esias / Helper", text)
            self.assertNotIn("Contractor: Esias", text)
        gc_angel = next(path for path in angel_pdfs if path.parent.parent.name == "GC")
        self.assertIn("Paulina", _pdf_text(gc_angel))

    def test_esias_pdf_is_omitted_when_that_company_has_no_hours(self):
        payroll = _payroll()
        review = build_review(_ESIAS_GC_ONLY, "", payroll, START, END)
        folder = Path(tempfile.mkdtemp()) / "Pay PDFs"
        write_contractor_pdfs(folder, review, payroll)
        self.assertTrue((folder / "GC" / WEEK_FOLDER / "GC - Esias - Pay 12-21 to 12-27-2026.pdf").is_file())
        self.assertFalse((folder / "WD" / WEEK_FOLDER / "WD - Esias - Pay 12-21 to 12-27-2026.pdf").is_file())

    def test_zero_hour_helpers_stay_under_angel_on_the_ledger(self):
        review = build_review(_NO_ESIAS, "", _payroll(), START, END)
        names = [person["name"] for person in review["people"]]
        angel = names.index("Angel Soto Moya")
        self.assertIn("esias", names[angel + 1].casefold(), names)
        self.assertIn("paulina", names[angel + 2].casefold(), names)
        self.assertEqual(float(review["people"][angel + 1].get("should") or 0), 0.0)
        folder = Path(tempfile.mkdtemp()) / "Pay PDFs"
        write_contractor_pdfs(folder, review, _payroll())
        self.assertFalse(any(folder.rglob("*Esias*Pay*.pdf")))


class WeeklyPayPdfFolderTest(unittest.TestCase):
    def test_week_folder_name_matches_kellys_pattern(self):
        self.assertEqual(pay_pdf_week_folder(date(2026, 12, 14), date(2026, 12, 20)), "2026_12-14 to 12-20")
        self.assertEqual(pay_pdf_week_folder(START, END), WEEK_FOLDER)

    def test_rerun_replaces_this_weeks_pdfs_and_leaves_other_weeks_alone(self):
        payroll = _payroll()
        payroll["addOns"] = []
        review = build_review(_NO_ESIAS, "", payroll, START, END)
        folder = Path(tempfile.mkdtemp()) / "Pay PDFs"
        other_week = folder / "GC" / "2026_12-14 to 12-20"
        other_week.mkdir(parents=True)
        stale_other = other_week / "GC - Moya, Angel Soto - Pay 12-14 to 12-20-2026.pdf"
        stale_other.write_bytes(b"%PDF-other-week")
        week_dir = folder / "GC" / WEEK_FOLDER
        week_dir.mkdir(parents=True)
        stale = week_dir / "GC - Old Job - Pay 12-21 to 12-27-2026.pdf"
        stale.write_bytes(b"%PDF-stale")
        renamed = week_dir / "WD - Moya, Angel Soto - Pay 12-21 to 12-27-2026.pdf"
        renamed.write_bytes(b"%PDF-wrong-company")

        paths = write_contractor_pdfs(folder, review, payroll)
        self.assertTrue(paths)
        self.assertFalse(stale.exists())
        self.assertFalse(renamed.exists())
        self.assertTrue(stale_other.exists())
        self.assertEqual(stale_other.read_bytes(), b"%PDF-other-week")
        written = list((folder / "GC" / WEEK_FOLDER).glob("*.pdf"))
        self.assertTrue(written)
        for path in written:
            self.assertNotIn(" ran ", path.name)
            self.assertTrue(path.name.endswith(".pdf"))
            self.assertIn("12-21 to 12-27-2026", path.name)


_REALLOC_WEEK = """
Job Detail Report
Date Range: Monday, December 21, 2026 - Sunday, December 27, 2026
Noble Windows & Doors LLC:Noble W&D
Date Employee Task In Start Break End Break Break Total Out Total
Mon 12/21/2026 Jones, Jacob General labor 7:00 AM — — — 7:30 AM 0:30
Daily Total 0:30
26-WD-LEPLER Toma and Dawna Lepler
Date Employee Task In Start Break End Break Break Total Out Total
Mon 12/21/2026 Jones, Jacob Install 8:00 AM — — — 12:00 PM 4:00
Daily Total 4:00
Noble Windows & Doors LLC:26-WD-PINO
Date Employee Task In Start Break End Break Break Total Out Total
Tue 12/22/2026 Jones, Jacob Install 8:00 AM — — — 10:00 AM 2:00
Daily Total 2:00
Noble Windows & Doors LLC:Noble W&D
Date Employee Task In Start Break End Break Break Total Out Total
Tue 12/22/2026 Jones, Jacob General labor 7:00 AM — — — 7:48 AM 0:48
Daily Total 0:48
"""


class ReallocatedShopTimePdfTest(unittest.TestCase):
    """Reallocated shop hours stay on their own Pay PDF line."""

    def test_reallocated_shop_time_is_its_own_pdf_line(self):
        payroll = _payroll()
        payroll["addOns"] = []
        payroll["alwaysWd"] = []
        review = build_review(_REALLOC_WEEK, "", payroll, START, END)
        jacob = next(person for person in review["people"] if person["name"] == "Jacob Jones")
        weekly = float(jacob["should"])
        wages = float(jacob["wages"])
        folder = Path(tempfile.mkdtemp()) / "Pay PDFs"
        write_contractor_pdfs(folder, review, payroll)
        pdf = folder / "WD" / WEEK_FOLDER / "WD - Jones, Jacob - Pay 12-21 to 12-27-2026.pdf"
        self.assertTrue(pdf.is_file())
        text = _pdf_text(pdf)
        compact = " ".join(text.split())
        self.assertIn("26-WD-LEPLER Toma and Dawna Lepler", compact)
        self.assertIn("26-WD-PINO", compact)
        self.assertIn("Reallocated from", compact)
        self.assertIn("Noble W&D", compact)
        self.assertRegex(
            compact,
            r"26-WD-LEPLER Toma and Dawna Lepler \(Reallocated from .*Noble W&D.*shop time 12/21\)",
        )
        self.assertRegex(compact, r"26-WD-PINO \(Reallocated from .*Noble W&D.*shop time 12/22\)")
        # The target project's regular line stays separate from the reallocated shop hours.
        self.assertIn("4.00", compact)
        self.assertIn("0.50", compact)
        self.assertNotIn("Noble W&D shop time", compact)
        self.assertIn(f"${wages:,.2f}", text)
        self.assertAlmostEqual(weekly, jacob["wd"] + jacob["gc"])
        rebuilt = build_review(_REALLOC_WEEK, "", payroll, START, END)
        again = next(person for person in rebuilt["people"] if person["name"] == "Jacob Jones")
        self.assertEqual(again["should"], jacob["should"])
        self.assertEqual(again["wages"], jacob["wages"])


if __name__ == "__main__":
    unittest.main()
