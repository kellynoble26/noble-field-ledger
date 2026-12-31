#!/usr/bin/env python3
"""ClockShark week math and Field Ledger review."""

from __future__ import annotations

import sys
import tempfile
import unittest
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from payroll.clockshark import build_week, convert_net_minutes, parse_export, rate_for_week, report_week, run_clockshark
from payroll.config import from_dict
from payroll.state import Store

NOW = datetime(2026, 11, 16, 15, 0, tzinfo=timezone.utc)

CSV = """EmployeeFName,EmployeeLName,Customer: Job,Task,Start,End,MinutesBreak,MinutesTotal,Hours:Minutes,Notes,GPS,Approved
Cody,McClary,Job A,Hang,2026-11-10 08:00,2026-11-10 08:05,0,5,0:05,,,
Cody,McClary,Job A,Hang,2026-11-10 09:00,2026-11-10 09:05,0,5,0:05,,,
Cody,McClary,Job A,Hang,2026-11-10 10:00,2026-11-10 10:05,0,5,0:05,,,
Andy,Gomez,Job B,Install,2026-11-11 08:00,2026-11-11 09:00,0,60,1:00,Out Of Bounds,Out Of Bounds,
Paulina,Christina Moya,Job C,Paint,2026-11-12 08:00,2026-11-12 09:00,0,60,1:00,,,
Kevin,Hollenbeck,Job D,Clean,2026-11-03 08:00,2026-11-03 09:00,0,60,1:00,,,
Sam,Open,Job E,Wait,2026-11-13 08:00,,0,30,0:30,,,
Zero,Person,Job F,Skip,2026-11-13 08:00,2026-11-13 08:00,0,0,0:00,,,
Miss,Person,Job G,Missing Clock In,2026-11-13 08:00,2026-11-13 09:00,0,60,1:00,Missing Clock In,,
"""

_JOB = """
Job Detail Report
Date Range: Monday, November 23, 2026 - Sunday, November 29, 2026
Sample Job
Date Employee Task In Start Break End Break Break Total Out Total
Mon
11/23/2026
Sample,
Ada
Hang
8:00 AM — — — 9:00 AM 1:00
Notes:
"""

_BLANK_PUNCH = """
Job Detail Report
Date Range: Monday, November 23, 2026 - Sunday, November 29, 2026
Sample Job
Date Employee Task In Start Break End Break Break Total Out Total
Mon
11/23/2026
Blank,
Christian
Hang
8:00 AM — — — 9:00 AM 1:00
Notes:
"""

_BAD_PUNCHES = """
Job Detail Report
Date Range: Monday, November 23, 2026 - Sunday, November 29, 2026
Sample Job
Date Employee Task In Start Break End Break Break Total Out Total
Mon
11/23/2026
Sample,
Ada
Hang
6:32 AM — — — 5:32 AM 1:00
Notes:
Mon
11/23/2026
Sample,
Ada
Hang
6:35 AM — — — 7:30 PM 12:55
Notes:
"""

_PAGE_SPLIT = """
Job Detail Report
Date Range: Monday, November 23, 2026 - Sunday, November 29, 2026
Sample Job
Date Employee Task In Start Break End Break Break Total Out Total
Mon
11/23/2026
Sample,
Bea
Hang
7:00 AM — — — 7:33 PM 12:33
Notes:
Tue
11/24/2026
Sample,
Bea
Hang
7:00 AM — — — 8:00 PM 13:00
Notes:
Sun
Powered by ClockShark
Page 13
Generated: 11/30/2026 9:32 PM
Noble Placeholder
Job Detail Report
Date Range: Monday, November 23, 2026 - Sunday, November 29, 2026
Date Employee Task In Start Break End Break Break Total Out Total
11/29/2026
Sample,
Bea
Hang
10:08 AM — — — 8:00 PM 9:52
Notes: helper same time
"""

def _sheet(name: str, total: str) -> str:
    return f"{name}\nCustomer:\nWeek Total Regular {total}\n"


def _sample_payroll() -> dict:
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


class TenthsTest(unittest.TestCase):
    def test_leftover_minute_bands(self):
        self.assertEqual(convert_net_minutes(5), 0.0)
        self.assertEqual(convert_net_minutes(6), 0.1)
        self.assertEqual(convert_net_minutes(11), 0.1)
        self.assertEqual(convert_net_minutes(12), 0.2)
        self.assertEqual(convert_net_minutes(54), 0.9)
        self.assertEqual(convert_net_minutes(59), 0.9)
        self.assertEqual(convert_net_minutes(60), 1.0)

    def test_three_short_punches_differ_from_the_weekly_total(self):
        built = build_week(parse_export(CSV), date(2026, 11, 9), date(2026, 11, 15), {"rates": {}})
        cody = next(row for row in built["summary"] if row["name"] == "Cody McClary")
        self.assertEqual(cody["payHours"], 0.0)
        self.assertEqual(cody["weeklyHours"], 0.2)
        self.assertEqual(cody["fuel"], 50)
        self.assertIn("Cody McClary", built["missingRates"])
        self.assertIn("Andy Gomez", built["outOfBounds"])
        self.assertIn("Sam Open", built["open"])
        self.assertTrue(built["paulina"])
        self.assertNotIn("Paulina Christina Moya", [row["name"] for row in built["summary"]])
        self.assertNotIn("Kevin Hollenbeck", [row["name"] for row in built["summary"]])
        manuel = build_week(
            parse_export(CSV + "Manuel,Chaparro,Job H,Paint,2026-11-12 08:00,2026-11-12 09:00,0,60,1:00,cash,\n"),
            date(2026, 11, 9),
            date(2026, 11, 15),
            {"rates": {}},
        )
        self.assertNotIn("Manuel Chaparro", [row["name"] for row in manuel["summary"]])
        self.assertTrue(any(item["name"] == "Manuel Chaparro" for item in manuel["aside"]))

    def test_workbook_uses_a_pay_formula_and_says_contractor(self):
        built = build_week(parse_export(CSV), date(2026, 11, 9), date(2026, 11, 15), {"rates": {"Andy Gomez": 10}})
        folder = Path(tempfile.mkdtemp())
        from payroll.clockshark import write_workbook

        path = folder / "week.xlsx"
        write_workbook(path, built)
        with zipfile.ZipFile(path) as book:
            sheet = book.read("xl/worksheets/sheet1.xml").decode()
        self.assertIn("IF(D2", sheet.replace(" ", ""))
        self.assertIn("Contractor", sheet)
        self.assertNotIn("employee", sheet.lower())
        self.assertIn("fuel stipend", sheet)

    def test_existing_files_stay_closed_and_george_and_nick_are_not_paid(self):
        home = Path(tempfile.mkdtemp())
        folder = home / "out"
        folder.mkdir()
        kept = folder / "Paulina_Christina_Moya_Time_Report_2026.xlsx"
        kept.write_bytes(b"kelly-yearly-file")
        extra = (
            "George,Piekarski,Job H,Frame,2026-11-10 07:00,2026-11-10 08:00,0,60,1:00,mileage,\n"
            "Nick,Sommer,Job I,Hang,2026-11-11 07:00,2026-11-11 09:00,0,120,2:00,piecework,\n"
        )
        cfg = from_dict({"dryRun": False, "workspaceDir": str(home), "clockshark": {"reportDir": str(folder)}})
        lines = run_clockshark(
            cfg,
            Store(home / "state"),
            NOW,
            live=True,
            mode="sunday",
            csv_text=CSV + extra,
            output_dir=folder,
            rates={"rates": {"Cody McClary": 10}},
            week=(date(2026, 11, 9), date(2026, 11, 15)),
        )
        self.assertEqual(kept.read_bytes(), b"kelly-yearly-file")
        text = "\n".join(lines)
        self.assertNotIn("Paulina_Christina_Moya_Time_Report_2026.xlsx", text)
        paulina = next(folder.glob("Paulina Christina Moya Time Report *.xlsx"))
        report = next(folder.glob("ClockShark Time Report *.xlsx"))
        self.assertNotEqual(paulina, kept)
        with zipfile.ZipFile(report) as book:
            sheet = book.read("xl/worksheets/sheet1.xml").decode().lower()
        self.assertNotIn("employee", sheet)
        self.assertIn("not in pay totals", sheet)
        self.assertIn("george piekarski", sheet)
        self.assertIn("nick sommer", sheet)
        self.assertIn("mileage", sheet)
        self.assertIn("piecework", sheet)
        original = report.read_bytes()
        again = run_clockshark(
            cfg,
            Store(home / "state2"),
            NOW,
            live=True,
            mode="sunday",
            csv_text=CSV + extra,
            output_dir=folder,
            rates={"rates": {"Cody McClary": 10}},
            week=(date(2026, 11, 9), date(2026, 11, 15)),
        )
        self.assertEqual(kept.read_bytes(), b"kelly-yearly-file")
        self.assertEqual(report.read_bytes(), original)
        self.assertTrue(any(" (2).xlsx" in line for line in again))

    def test_field_review_reconciles_without_guessing_a_rate(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from payroll.field_ledger import build_review, render_review

        text = """
Job Detail Report
Date Range: Monday, November 23, 2026 - Sunday, November 29, 2026
Sample Job
Date Employee Task In Start Break End Break Break Total Out Total
Mon
11/23/2026
Sample,
Ada
Hang
8:00 AM — — — 9:00 AM 1:00
Notes: 10 miles
"""
        payroll = {
            "rates": {},
            "assurity": {},
            "fuelStipend": {},
            "mileageRates": {"companyTruck": 0.6, "personalTruck": 0.76, "odometerCompanyMiles": 300000},
            "mileage": {"companyTruck": ["Ada Sample"], "odometerRule": []},
            "alwaysWd": [],
            "flatWeek": {},
            "addOns": [],
            "weeklyBonus": {"label": "Thanksgiving bonus", "amount": 0, "includeNoHours": []},
            "oneOff": [],
            "aliases": {},
        }
        review = build_review(text, "", payroll, date(2026, 11, 23), date(2026, 11, 29))
        self.assertEqual(review["missing"], ["Ada Sample"])
        self.assertTrue(review["reconciled"])
        page = render_review(review, datetime(2026, 11, 29, 21, 32, tzinfo=ZoneInfo("America/Phoenix")))
        self.assertIn("Company summary", page)
        self.assertIn("Not in pay totals", page)
        self.assertIn("contractor", page.lower())
        self.assertNotIn("employee", page.lower())
        self.assertIn("Ada Sample", page)
        self.assertNotIn("Thanksgiving", page)
        self.assertFalse(review["summary"]["show_bonus"])
        self.assertIn(">Converted<", page)
        self.assertIn("Raw 1:00. Converted 1.0.", page)
        self.assertNotIn("Calculated", page)
        self.assertNotIn("Should have", page)
        self.assertNotIn("Difference", page)
        self.assertNotIn("<h2>Needs review</h2>", page)

    def test_flat_week_is_kept_when_there_are_no_punches(self):
        from payroll.field_ledger import build_review, render_review

        payroll = _sample_payroll()
        payroll["rates"] = {"Christian Ellis Blank": 10, "Ada Sample": 10}
        payroll["assurity"] = {"Christian Ellis Blank": 1}
        payroll["fuelStipend"] = {"Christian Ellis Blank": 2}
        payroll["flatWeek"] = {"Christian Ellis Blank": {"hours": 40, "company": "GC"}}
        payroll["aliases"] = {
            "Christian Blank": "Christian Ellis Blank",
            "Blank, Christian": "Christian Ellis Blank",
        }
        review = build_review(_JOB, "", payroll, date(2026, 11, 23), date(2026, 11, 29))
        names = [person["name"] for person in review["people"]]
        self.assertEqual(names.count("Christian Ellis Blank"), 1)
        flat = next(person for person in review["people"] if person["name"] == "Christian Ellis Blank")
        self.assertEqual(flat["raw"], "flat 40:00")
        self.assertEqual(flat["punches"], [])
        self.assertEqual(flat["should"], 40)
        self.assertEqual(flat["gc"], 40)
        self.assertEqual(flat["wd"], 0)
        self.assertEqual(flat["wages"], 400)
        self.assertEqual(flat["assurity"], 1)
        self.assertEqual(flat["fuel"], 2)
        self.assertTrue(review["reconciled"])
        page = render_review(review, NOW)
        self.assertIn("flat 40:00", page)
        self.assertNotIn("Calculated", page)
        self.assertNotIn("Should have", page)
        self.assertNotIn("Difference", page)

    def test_clockshark_alias_maps_onto_the_flat_week_name(self):
        from payroll.field_ledger import _canon, build_review

        payroll = _sample_payroll()
        payroll["rates"] = {"Christian Ellis Blank": 10}
        payroll["flatWeek"] = {"Christian Ellis Blank": {"hours": 40, "company": "GC"}}
        payroll["aliases"] = {"Blank, Christian": "Christian Ellis Blank"}
        self.assertEqual(_canon("Christian Blank", payroll), "Christian Ellis Blank")
        self.assertEqual(_canon("Blank, Christian", payroll), "Christian Ellis Blank")
        review = build_review(_BLANK_PUNCH, "", payroll, date(2026, 11, 23), date(2026, 11, 29))
        self.assertEqual([person["name"] for person in review["people"]], ["Christian Ellis Blank"])
        self.assertEqual(review["people"][0]["should"], 40)
        self.assertEqual(len(review["people"][0]["punches"]), 1)

    def test_bad_punch_is_held_out_of_pay(self):
        from payroll.field_ledger import build_review, render_review

        payroll = _sample_payroll()
        payroll["rates"] = {"Ada Sample": 10}
        sheet = """
Sample, Ada
Customer:
Week Total Regular 1:00
"""
        review = build_review(_BAD_PUNCHES, sheet, payroll, date(2026, 11, 23), date(2026, 11, 29))
        person = review["people"][0]
        self.assertEqual(person["name"], "Ada Sample")
        self.assertEqual(person["should"], 0)
        self.assertEqual(person["wages"], 0)
        self.assertFalse(any(punch["paid"] for punch in person["punches"]))
        self.assertFalse(review["reconciled"])
        notes = "\n".join(review["needs_review"])
        self.assertIn("6:32 AM–5:32 AM (1:00)", notes)
        self.assertIn("end is before the start", notes)
        self.assertIn("crosses midnight", notes)
        self.assertIn("longer than 16 hours", notes)
        self.assertIn("6:35 AM–7:30 PM", notes)
        self.assertEqual(notes.count("overlaps another punch"), 2)
        self.assertIn("Timesheet total is 1:00 and the Job Detail total is 13:55", notes)
        self.assertIn("NEEDS_KELLY", notes)
        self.assertNotIn("Calculated", notes)
        self.assertNotIn("Difference", notes)
        page = render_review(review, NOW)
        self.assertLess(page.index("Needs review"), page.index("Company summary"))
        self.assertIn("NEEDS_KELLY", page)
        self.assertNotIn("Calculated", page)
        self.assertNotIn("Should have", page)
        self.assertNotIn(">Difference<", page)

    def test_bad_punch_is_listed_for_kelly(self):
        import json
        import os

        from payroll.clockshark_download import _field_review

        home = Path(tempfile.mkdtemp())
        payroll = _sample_payroll()
        payroll["rates"] = {"Ada Sample": 10}
        previous = os.environ.get("NOBLE_MGR_HOME")
        os.environ["NOBLE_MGR_HOME"] = str(home)
        try:
            (home / "payroll.json").write_text(json.dumps(payroll), encoding="utf-8")
            lines = _field_review(
                from_dict({"dryRun": False, "workspaceDir": str(home)}),
                Store(home / "state"),
                NOW,
                _BAD_PUNCHES,
                "Sample, Ada\nCustomer:\nWeek Total Regular 1:00\n",
                date(2026, 11, 23),
                date(2026, 11, 29),
                False,
                home / "out",
            )
            text = (home / "NEEDS_KELLY.md").read_text(encoding="utf-8")
        finally:
            if previous is None:
                os.environ.pop("NOBLE_MGR_HOME", None)
            else:
                os.environ["NOBLE_MGR_HOME"] = previous
        self.assertIn("6:32 AM–5:32 AM", text)
        self.assertIn("overlaps another punch", text)
        self.assertIn("Not counted toward pay", text)
        self.assertTrue(any("need review" in line for line in lines))
        self.assertTrue(any("do not reconcile" in line for line in lines))

    def test_printed_total_is_the_punch_minutes(self):
        from payroll.field_ledger import build_review

        text = """
Job Detail Report
Date Range: Monday, November 23, 2026 - Sunday, November 29, 2026
Sample Job
Date Employee Task In Start Break End Break Break Total Out Total
Mon
11/23/2026
Sample,
Ada
Hang
12:04 PM — — — 5:47 PM 5:42
"""
        payroll = _sample_payroll()
        payroll["rates"] = {"Ada Sample": 10}
        review = build_review(text, _sheet("Sample, Ada", "5:42"), payroll, date(2026, 11, 23), date(2026, 11, 29))
        person = review["people"][0]
        self.assertEqual(person["raw"], "5:42")
        self.assertEqual(person["should"], 5.7)
        self.assertFalse(any("Timesheet total" in note for note in review["needs_review"]))

    def test_one_minute_timesheet_gap_is_not_a_review(self):
        from payroll.field_ledger import build_review

        payroll = _sample_payroll()
        payroll["rates"] = {"Ada Sample": 10}
        close = build_review(_JOB, _sheet("Sample, Ada", "1:01"), payroll, date(2026, 11, 23), date(2026, 11, 29))
        self.assertFalse(any("Timesheet total" in note for note in close["needs_review"]))
        self.assertTrue(close["reconciled"])
        short = build_review(_JOB, _sheet("Sample, Ada", "0:59"), payroll, date(2026, 11, 23), date(2026, 11, 29))
        self.assertFalse(any("Timesheet total" in note for note in short["needs_review"]))
        wide = build_review(_JOB, _sheet("Sample, Ada", "1:02"), payroll, date(2026, 11, 23), date(2026, 11, 29))
        self.assertTrue(any("Timesheet total is 1:02" in note for note in wide["needs_review"]))
        self.assertFalse(wide["reconciled"])

    def test_addon_paid_through_someone_else_skips_the_timesheet_check(self):
        from payroll.field_ledger import build_review

        payroll = _sample_payroll()
        payroll["rates"] = {"Bea Sample": 10}
        payroll["addOns"] = [{
            "memo": "Nia Sample",
            "paidThrough": "Bea Sample",
            "rate": 10,
            "noteMatch": "nia",
            "hoursFromNote": True,
        }]
        text = """
Job Detail Report
Date Range: Monday, November 23, 2026 - Sunday, November 29, 2026
Sample Job
Date Employee Task In Start Break End Break Break Total Out Total
Mon
11/23/2026
Sample,
Bea
Hang
8:00 AM — — — 9:00 AM 1:00
Notes: nia
"""
        sheet = _sheet("Sample, Bea", "1:00") + _sheet("Sample, Nia", "35:25")
        review = build_review(text, sheet, payroll, date(2026, 11, 23), date(2026, 11, 29))
        notes = "\n".join(review["needs_review"])
        self.assertNotIn("Nia Sample", notes)
        self.assertNotIn("35:25", notes)
        self.assertFalse(any("Timesheet total" in note for note in review["needs_review"]))
        self.assertTrue(any(person["name"] == "Nia Sample" and person["paid_through"] == "Bea Sample" for person in review["people"]))

    def test_same_time_notes_sum_before_the_tenths_table(self):
        from payroll.field_ledger import build_review, render_review

        payroll = _sample_payroll()
        payroll["rates"] = {"Bea Sample": 10}
        payroll["aliases"] = {
            "Paulina Christina Moya": "Paulina",
            "Moya, Paulina": "Paulina",
        }
        payroll["addOns"] = [{
            "memo": "Paulina",
            "paidThrough": "Bea Sample",
            "rate": 0,
            "noteMatch": "paulina",
            "hoursFromNote": True,
        }]
        text = """
Job Detail Report
Date Range: Monday, November 23, 2026 - Sunday, November 29, 2026
Sample Job
Date Employee Task In Start Break End Break Break Total Out Total
Fri
11/27/2026
Sample,
Bea
Hang
8:00 AM — — — 5:26 PM 9:26
Notes: Paulina clean 35 an hour same time today
Sun
11/29/2026
Sample,
Bea
Hang
10:08 AM — — — 8:00 PM 9:52
Notes: Paulina same time 35 an hour..
"""
        sheet = _sheet("Moya, Paulina", "35:25")
        review = build_review(text, sheet, payroll, date(2026, 11, 23), date(2026, 11, 29))
        helper = next(person for person in review["people"] if person["name"] == "Paulina")
        self.assertEqual(helper["raw"], "19:18")
        self.assertEqual(helper["should"], 19.3)
        self.assertEqual(helper["rate"], 35)
        self.assertEqual(helper["wages"], 675.5)
        self.assertEqual(helper["paid_through"], "Bea Sample")
        notes = "\n".join(review["needs_review"])
        self.assertNotIn("35:25", notes)
        self.assertNotIn("Timesheet total", notes)
        page = render_review(review, NOW)
        self.assertIn("Exceptional Cleaning LLC.", page)
        self.assertIn("19.3", page)
        self.assertNotIn("Calculated", page)
        self.assertNotIn("Should have", page)
        self.assertNotIn(">Difference<", page)

    def test_same_time_without_a_work_word_is_not_guessed(self):
        from payroll.field_ledger import build_review, render_review

        payroll = _sample_payroll()
        payroll["rates"] = {"Bea Sample": 10}
        payroll["addOns"] = [{
            "memo": "Paulina",
            "paidThrough": "Bea Sample",
            "noteMatch": "paulina",
        }]
        text = """
Job Detail Report
Date Range: Monday, November 23, 2026 - Sunday, November 29, 2026
Sample Job
Date Employee Task In Start Break End Break Break Total Out Total
Mon
11/23/2026
Sample,
Bea
Hang
8:00 AM — — — 9:00 AM 1:00
Notes: same time Paulina today
Mon
11/23/2026
Sample,
Bea
Hang
1:00 PM — — — 3:00 PM 2:00
Notes: Isaias same time on the job
"""
        payroll["addOns"].append({
            "memo": "Esias (Isaias)",
            "paidThrough": "Bea Sample",
            "noteMatch": "esias|isaias",
            "rate": 0,
        })
        review = build_review(text, "", payroll, date(2026, 11, 23), date(2026, 11, 29))
        self.assertFalse(any(person["name"] == "Paulina" and person["should"] for person in review["people"]))
        self.assertTrue(any("does not say whether it was cleaning" in note for note in review["needs_review"]))
        self.assertFalse(review["reconciled"])
        esias = next(person for person in review["people"] if person["name"] == "Esias")
        self.assertEqual(esias["should"], 2.0)
        self.assertEqual(esias["rate"], 15)
        self.assertEqual(esias["raw"], "2:00")
        shown = render_review(review, NOW)
        self.assertEqual(esias["name"], "Esias")
        self.assertNotIn("(Isaias)", shown)
        self.assertNotIn(">Isaias<", shown)

    def test_other_work_uses_the_lower_rate_and_word_order_does_not_matter(self):
        from payroll.field_ledger import build_review

        payroll = _sample_payroll()
        payroll["rates"] = {"Bea Sample": 10}
        payroll["addOns"] = [{
            "memo": "Paulina",
            "paidThrough": "Bea Sample",
            "noteMatch": "paulina",
        }]
        text = """
Job Detail Report
Date Range: Monday, November 23, 2026 - Sunday, November 29, 2026
Sample Job
Date Employee Task In Start Break End Break Break Total Out Total
Tue
11/24/2026
Sample,
Bea
Hang
8:00 AM — — — 10:00 AM 2:00
Notes: same time Paulina paint the doors
"""
        review = build_review(text, "", payroll, date(2026, 11, 23), date(2026, 11, 29))
        helper = next(person for person in review["people"] if person["paid_through"] == "Bea Sample" and person["addon"])
        self.assertEqual(helper["should"], 2.0)
        self.assertEqual(helper["rate"], 20)
        self.assertNotIn("cleaning", "\n".join(review["needs_review"]).casefold())

    def test_helper_clockshark_punches_are_not_skipped(self):
        from payroll.field_ledger import build_review

        payroll = _sample_payroll()
        payroll["rates"] = {"Bea Sample": 10}
        payroll["aliases"] = {"Moya, Paulina": "Paulina", "Paulina Christina Moya": "Paulina"}
        payroll["addOns"] = [{
            "memo": "Paulina",
            "paidThrough": "Bea Sample",
            "noteMatch": "paulina",
        }]
        text = """
Job Detail Report
Date Range: Monday, November 23, 2026 - Sunday, November 29, 2026
Sample Job
Date Employee Task In Start Break End Break Break Total Out Total
Wed
11/25/2026
Moya,
Paulina
Hang
8:00 AM — — — 9:00 AM 1:00
Notes:
"""
        review = build_review(text, _sheet("Moya, Paulina", "35:25"), payroll, date(2026, 11, 23), date(2026, 11, 29))
        notes = "\n".join(review["needs_review"])
        self.assertIn("add-on helper has a ClockShark punch", notes)
        self.assertIn("Timesheet total is 35:25", notes)

    def test_a_page_split_sunday_punch_is_kept_and_the_week_converts_once(self):
        from payroll.clockshark import parse_job_detail
        from payroll.field_ledger import build_review

        rows = parse_job_detail(_PAGE_SPLIT)
        self.assertEqual(len(rows), 3)
        sunday = rows[-1]
        self.assertEqual(sunday["EmployeeFName"], "Bea")
        self.assertEqual(sunday["Start"], "11/29/2026 10:08 AM")
        self.assertEqual(sunday["End"], "11/29/2026 8:00 PM")
        self.assertEqual(sunday["Notes"], "helper same time")
        self.assertNotIn("Powered by", sunday["Notes"])
        payroll = _sample_payroll()
        payroll["rates"] = {"Bea Sample": 10}
        review = build_review(_PAGE_SPLIT, _sheet("Sample, Bea", "35:25"), payroll, date(2026, 11, 23), date(2026, 11, 29))
        person = next(person for person in review["people"] if person["name"] == "Bea Sample")
        self.assertEqual(person["raw"], "35:25")
        self.assertEqual(person["should"], 35.4)
        self.assertFalse(any("Timesheet total" in note for note in review["needs_review"]))
        self.assertTrue(review["reconciled"])
        short = _PAGE_SPLIT.split("\nSun\n", 1)[0]
        missed = build_review(short, _sheet("Sample, Bea", "35:25"), payroll, date(2026, 11, 23), date(2026, 11, 29))
        self.assertTrue(any("Timesheet total is 35:25 and the Job Detail total is 25:33" in note for note in missed["needs_review"]))
        self.assertFalse(missed["reconciled"])

    def test_real_page_split_keeps_the_sunday_row_and_the_next_punch(self):
        from payroll.clockshark import parse_job_detail, parse_timesheet_totals

        text = """
Sample Job
Date Employee Task In Start Break End Break Break Total Out Total
Sun Sample, General 10:08 AM — — — 8:00 PM 9:52
Powered by ClockShark Page 13
Generated: 11/30/2026 9:32 PM
11/29/2026 Bea Labor
Notes: helper same time
Noble Placeholder
Next Job
Date Employee Task In Start Break End Break Break Total Out Total
Wed
11/25/2026
Sample,
Bea
Hang
7:44 AM — — — 10:11 AM 2:27
"""
        rows = parse_job_detail(text)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["EmployeeFName"], "Bea")
        self.assertEqual(rows[0]["EmployeeLName"], "Sample")
        self.assertEqual(rows[0]["Task"], "General Labor")
        self.assertEqual(rows[0]["Start"], "11/29/2026 10:08 AM")
        self.assertEqual(rows[0]["End"], "11/29/2026 8:00 PM")
        self.assertEqual(rows[1]["Start"], "11/25/2026 7:44 AM")
        self.assertEqual(rows[1]["End"], "11/25/2026 10:11 AM")
        from payroll.field_ledger import _canon

        sheet = parse_timesheet_totals("Soto-Moya, Bea\nCustomer:\nWeek Total Regular 9:52\n")
        self.assertEqual(_canon(next(iter(sheet)), {}), "Bea Soto Moya")
        self.assertNotIn("Paulina Christina Moya", sheet)

    def test_helper_rate_keys_override_the_rule(self):
        from payroll.field_ledger import build_review

        payroll = _sample_payroll()
        payroll["rates"] = {"Bea Sample": 10}
        payroll["addOns"] = [{
            "memo": "Paulina",
            "paidThrough": "Bea Sample",
            "noteMatch": "paulina",
            "cleaningRate": 6,
            "otherRate": 4,
        }]
        text = """
Job Detail Report
Date Range: Monday, November 23, 2026 - Sunday, November 29, 2026
Sample Job
Date Employee Task In Start Break End Break Break Total Out Total
Tue
11/24/2026
Sample,
Bea
Hang
8:00 AM — — — 10:00 AM 2:00
Notes: same time Paulina paint the doors
Wed
11/25/2026
Sample,
Bea
Hang
8:00 AM — — — 9:00 AM 1:00
Notes: Paulina clean same time
"""
        review = build_review(text, "", payroll, date(2026, 11, 23), date(2026, 11, 29))
        cleaning = next(person for person in review["people"] if person["name"] == "Paulina")
        other = next(person for person in review["people"] if person["name"] == "Paulina other work")
        self.assertEqual(cleaning["rate"], 6)
        self.assertEqual(cleaning["should"], 1.0)
        self.assertEqual(other["rate"], 4)
        self.assertEqual(other["should"], 2.0)

    def test_bonus_column_follows_the_payroll_label_and_hides_when_unused(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from payroll.field_ledger import build_review, render_review

        text = """
Job Detail Report
Date Range: Monday, November 23, 2026 - Sunday, November 29, 2026
Sample Job
Date Employee Task In Start Break End Break Break Total Out Total
Mon
11/23/2026
Sample,
Ada
Hang
8:00 AM — — — 9:00 AM 1:00
Notes:
"""
        when = datetime(2026, 11, 29, 21, 32, tzinfo=ZoneInfo("America/Phoenix"))

        def payroll(bonus):
            return {
                "rates": {"Ada Sample": 10},
                "assurity": {},
                "fuelStipend": {},
                "mileageRates": {"companyTruck": 0.6, "personalTruck": 0.76, "odometerCompanyMiles": 300000},
                "mileage": {"companyTruck": [], "odometerRule": []},
                "alwaysWd": [],
                "flatWeek": {},
                "addOns": [],
                "weeklyBonus": bonus,
                "oneOff": [],
                "aliases": {},
            }

        for empty in (None, {"label": "Sample bonus", "amount": 0, "includeNoHours": []}, {"label": None, "amount": None}):
            review = build_review(text, "", payroll(empty), date(2026, 11, 23), date(2026, 11, 29))
            page = render_review(review, when)
            self.assertFalse(review["summary"]["show_bonus"])
            self.assertNotIn("Sample bonus", page)
            self.assertNotIn("Thanksgiving", page)
            self.assertEqual(review["summary"]["Week"]["net"], review["summary"]["Week"]["subtotal"])

        shown = build_review(
            text,
            "",
            payroll({"label": "Sample bonus", "amount": 1, "includeNoHours": []}),
            date(2026, 11, 23),
            date(2026, 11, 29),
        )
        page = render_review(shown, when)
        self.assertTrue(shown["summary"]["show_bonus"])
        self.assertEqual(page.count("Sample bonus"), 2)
        self.assertNotIn("Thanksgiving", page)
        self.assertEqual(shown["summary"]["Week"]["net"], shown["summary"]["Week"]["subtotal"] + 1)

    def test_google_drive_output_is_refused(self):
        from payroll.safety import blocked_google_drive

        self.assertIsNone(blocked_google_drive(r"C:\Users\kelly\OneDrive\Documents\ClockShark Weekly Time Reports"))
        self.assertIn("OneDrive only", blocked_google_drive(r"G:\My Drive\Project Folders") or "")
        self.assertIn("Nothing was written", blocked_google_drive(r"D:\Shared drives\My Drive\Reports") or "")
        home = Path(tempfile.mkdtemp())
        target = home / "My Drive" / "reports"
        lines = run_clockshark(
            from_dict({"dryRun": False, "workspaceDir": str(home)}),
            Store(home / "state"),
            NOW,
            live=True,
            mode="sunday",
            csv_text=CSV,
            output_dir=target,
            rates={"rates": {}},
            week=(date(2026, 11, 9), date(2026, 11, 15)),
        )
        self.assertTrue(any("Refused to save" in line for line in lines))
        self.assertFalse(target.exists())

    def test_monday_and_sunday_name_the_same_week(self):
        self.assertEqual(report_week(date(2026, 11, 15), "sunday"), (date(2026, 11, 9), date(2026, 11, 15)))
        self.assertEqual(report_week(date(2026, 11, 16), "payroll"), (date(2026, 11, 9), date(2026, 11, 15)))

    def test_dry_run_does_not_require_a_rate_to_be_in_git(self):
        home = Path(tempfile.mkdtemp())
        cfg = from_dict({"dryRun": True, "workspaceDir": str(home)})
        store = Store(home / "state")
        lines = run_clockshark(
            cfg,
            store,
            NOW,
            live=False,
            mode="payroll",
            csv_text=CSV,
            output_dir=home / "out",
            rates={"rates": {}},
        )
        self.assertTrue(any("Nobody was paid" in line for line in lines))
        self.assertTrue((home / "out").glob("*.xlsx"))
        self.assertTrue(cfg.dry_run)


class RateChangeTest(unittest.TestCase):
    def test_a_rate_change_starts_on_its_monday(self):
        table = {
            "Ada Sample": [
                {"effective": "2026-01-05", "rate": 10},
                {"effective": "2026-12-07", "rate": 12},
            ]
        }
        self.assertEqual(rate_for_week(table, "Ada Sample", date(2026, 11, 30)), 10)
        self.assertEqual(rate_for_week(table, "Ada Sample", date(2026, 12, 7)), 12)
        self.assertEqual(rate_for_week(table, "Ada Sample", date(2026, 12, 14)), 12)
        self.assertEqual(rate_for_week({"Ada Sample": 10}, "Ada Sample", date(2026, 12, 7)), 10)

        from payroll.field_ledger import build_review

        text = """
Job Detail Report
Date Range: Monday, December 7, 2026 - Sunday, December 13, 2026
Sample Job
Date Employee Task In Start Break End Break Break Total Out Total
Mon
12/07/2026
Sample,
Ada
Hang
8:00 AM — — — 9:00 AM 1:00
"""
        payroll = _sample_payroll()
        payroll["rates"] = table
        later = build_review(text, "", payroll, date(2026, 12, 7), date(2026, 12, 13))
        self.assertEqual(later["people"][0]["rate"], 12)


class PaymentSummaryTest(unittest.TestCase):
    def test_summary_is_a_landscape_draft_with_formulas(self):
        from payroll.field_ledger import build_review, review_lines, write_payment_summary

        text = """
Job Detail Report
Date Range: Monday, December 7, 2026 - Sunday, December 13, 2026
Noble Warehouse
Date Employee Task In Start Break End Break Break Total Out Total
Mon
12/07/2026
Sample,
Ada
Hang
8:00 AM — — — 9:00 AM 1:00
Notes: helper on site
Daily Total 1:00
Customer: Baylor
Date Employee Task In Start Break End Break Break Total Out Total
Mon
12/07/2026
Sample,
Ada
Hang
10:00 AM — — — 11:00 AM 1:00
Sun
12/13/2026
Sample,
Ada
Hang
1:00 PM — — — 2:00 PM 1:00
Daily Total 2:00
Customer: Sampson
Date Employee Task In Start Break End Break Break Total Out Total
Tue
12/08/2026
Sample,
Ada
Hang
8:00 AM — — — 9:00 AM 1:00
Daily Total 1:00
Customer: 26-WD Sample
Date Employee Task In Start Break End Break Break Total Out Total
Wed
12/09/2026
Sample,
Ada
Hang
8:00 AM — — — 9:00 AM 1:00
Daily Total 1:00
Customer: 26-WD Other
Date Employee Task In Start Break End Break Break Total Out Total
Thu
12/10/2026
Sample,
Bea
Hang
8:00 AM — — — 9:00 AM 1:00
Daily Total 1:00
Customer: Office
Date Employee Task In Start Break End Break Break Total Out Total
Fri
12/11/2026
Piekarski,
George
Hang
8:00 AM — — — 9:00 AM 1:00
"""
        payroll = _sample_payroll()
        payroll["rates"] = {
            "Ada Sample": [
                {"effective": "2026-01-05", "rate": 1},
                {"effective": "2026-12-07", "rate": 2},
            ],
            "Bea Sample": 1,
        }
        payroll["assurity"] = {"Ada Sample": 0.25, "Bea Sample": 0.4}
        payroll["assurityNotes"] = {"Ada Sample": "Sample premium"}
        payroll["fuelStipend"] = {"Ada Sample": 0.5}
        payroll["addOns"] = [{
            "memo": "Sample Helper",
            "paidThrough": "Ada Sample",
            "rate": 3,
            "noteMatch": "helper",
            "hours": 1,
        }]
        review = build_review(text, "", payroll, date(2026, 12, 7), date(2026, 12, 13))
        self.assertFalse(any("switch" in note.casefold() for note in review["needs_review"]))
        self.assertFalse(any("warehouse" in note.casefold() for note in review["needs_review"]))
        folder = Path(tempfile.mkdtemp())
        path = folder / "summary.xlsx"
        write_payment_summary(path, review, payroll)
        from openpyxl import load_workbook

        book = load_workbook(path)
        self.assertEqual(book.sheetnames, ["Payment Report", "GC Breakdown", "WD Breakdown"])
        report = book["Payment Report"]
        self.assertEqual(report.freeze_panes, "C7")
        self.assertEqual(report.page_setup.orientation, "landscape")
        self.assertEqual(report.page_setup.fitToWidth, 1)
        self.assertTrue(report["A6"].alignment.wrap_text)
        self.assertEqual([report.cell(6, col).value for col in range(1, 13)], [
            "Contractor", "Rate", "Hours", "Additional Pay", "Subtotal", "Deductions", "Total Pay",
            "Rate", "WD Hours", "Additional Pay", "Deductions", "WD Net",
        ])
        self.assertIn("DRAFT for review", report["A3"].value)
        self.assertIn("12/07/2026", report["A2"].value)
        self.assertNotIn("employee", " ".join(book.sheetnames).lower())
        gc = book["GC Breakdown"]
        wd = book["WD Breakdown"]
        gc_lines = {gc.cell(row, 1).value: gc.cell(row, 2).value for row in range(1, gc.max_row + 1)}
        wd_lines = {wd.cell(row, 1).value: (wd.cell(row, 2).value, wd.cell(row, 3).value) for row in range(1, wd.max_row + 1)}
        self.assertEqual(gc_lines["    Customer: Baylor"], 2)
        self.assertEqual(gc_lines["    Noble Warehouse"], 1)
        self.assertIn("    Customer: 26-WD Sample", [wd.cell(row, 1).value for row in range(1, wd.max_row + 1)])
        self.assertNotIn("    Customer: 26-WD Sample", gc_lines)
        names = [report.cell(row, 1).value for row in range(7, 12)]
        self.assertIn("Ada Sample", names)
        self.assertIn("Sample Helper - paid to Ada Sample", names)
        self.assertIn("Bea Sample", names)
        self.assertNotIn("George Piekarski", names)
        self.assertIn("George Piekarski", " ".join(str(report.cell(row, 1).value or "") for row in range(1, report.max_row + 1)))
        ada_row = names.index("Ada Sample") + 7
        helper_row = names.index("Sample Helper - paid to Ada Sample") + 7
        self.assertNotIn("Sample Helper", str(report.cell(ada_row, 3).value))
        self.assertIsNotNone(report.cell(helper_row, 3).value)
        self.assertIn("GC TOTAL", names)
        self.assertEqual(report.cell(names.index("GC TOTAL") + 7, 8).value, "WD TOTAL")
        blob = " ".join(str(gc.cell(row, 5).value or "") for row in range(1, gc.max_row + 1))
        blob += " ".join(str(wd.cell(row, 5).value or "") for row in range(1, wd.max_row + 1))
        self.assertIn("from GC", blob)
        self.assertIn("from WD", blob)
        self.assertIn("Weekly fuel bonus", blob)
        self.assertNotIn("employee", blob.lower())
        lines = review_lines({
            "paid": 1,
            "aside": 1,
            "missing": [],
            "reconciled": True,
            "path": "review.html",
            "needs_review": [],
            "payment_summary": str(path),
        })
        self.assertTrue(any("Contractor payment summary draft" in line for line in lines))
        self.assertNotIn("$", "\n".join(lines))

        earlier_text = """
Job Detail Report
Date Range: Monday, November 30, 2026 - Sunday, December 6, 2026
Baylor
Date Employee Task In Start Break End Break Break Total Out Total
Mon
11/30/2026
Sample,
Ada
Hang
8:00 AM — — — 9:00 AM 1:00
"""
        earlier = build_review(earlier_text, "", payroll, date(2026, 11, 30), date(2026, 12, 6))
        earlier_path = folder / "earlier.xlsx"
        write_payment_summary(earlier_path, earlier, payroll)
        earlier_book = load_workbook(earlier_path)
        earlier_gc = earlier_book["GC Breakdown"]
        earlier_rate = next(
            earlier_gc.cell(row, 3).value
            for row in range(1, earlier_gc.max_row + 1)
            if earlier_gc.cell(row, 1).value == "    Baylor"
        )
        self.assertEqual(earlier_rate, 1)

    def test_each_project_converts_on_its_own_and_one_contractor_gets_no_fuel(self):
        from payroll.clockshark import build_week, no_fuel_stipend
        from payroll.field_ledger import _fuel_for, _hour_lines

        self.assertTrue(no_fuel_stipend("Jose Luis Carranza"))
        self.assertTrue(no_fuel_stipend("Carranza, Jose Luis"))
        self.assertFalse(no_fuel_stipend("Ada Sample"))
        built = build_week(
            [{
                "EmployeeFName": "Jose Luis",
                "EmployeeLName": "Carranza",
                "Customer: Job": "Shop",
                "Task": "Hang",
                "Start": "2026-12-07 08:00",
                "End": "2026-12-07 09:00",
                "MinutesBreak": "0",
                "MinutesTotal": "60",
            }],
            date(2026, 12, 7),
            date(2026, 12, 13),
            {"rates": {}, "fuelStipend": {"Jose Luis Carranza": 1}},
        )
        self.assertEqual(built["summary"][0]["fuel"], 0)
        self.assertEqual(_fuel_for("Jose Luis Carranza", {"fuelStipend": {"Jose Luis Carranza": 1}}), 0.0)
        self.assertEqual(_fuel_for("Ada Sample", {"fuelStipend": {"Ada Sample": 1}}), 1.0)
        person = {
            "name": "Ada Sample",
            "rate": 1,
            "gc": 32.1,
            "wd": 0,
            "addon": False,
            "punches": [
                {"paid": True, "job": "Long job", "bucket": "GC", "minutes": 32 * 60 + 4, "day": date(2026, 12, 7)},
                {"paid": True, "job": "Short job", "bucket": "GC", "minutes": 4, "day": date(2026, 12, 8)},
            ],
        }
        gc_lines, wd_lines, _extra = _hour_lines(person, {"rates": {"Ada Sample": 1}}, date(2026, 12, 7))
        by_job = {line["label"]: line["hours"] for line in gc_lines}
        self.assertEqual(by_job["Long job"], 32.1)  # weekly total 32:08 -> 32.1 (Kelly 12/21)
        self.assertEqual(by_job["Short job"], 0.0)
        self.assertEqual(wd_lines, [])

    def test_shop_time_moves_onto_the_first_other_wd_job_that_day(self):
        from datetime import datetime

        from payroll.field_ledger import _hour_lines

        monday = date(2026, 12, 7)
        tuesday = date(2026, 12, 8)
        person = {
            "name": "Ada Sample",
            "rate": 1,
            "gc": 0,
            "wd": 2,
            "addon": False,
            "punches": [
                {"paid": True, "job": "Noble W&D", "bucket": "WD", "minutes": 30, "day": monday, "started": datetime(2026, 12, 7, 7, 0)},
                {"paid": True, "job": "26-WD Sample Job", "bucket": "WD", "minutes": 60, "day": monday, "started": datetime(2026, 12, 7, 8, 0)},
                {"paid": True, "job": "Noble Windows & Doors", "bucket": "WD", "minutes": 12, "day": tuesday, "started": datetime(2026, 12, 8, 7, 0)},
            ],
        }
        _gc, wd, _extra = _hour_lines(person, {"rates": {}}, monday)
        by_job = {line["label"]: line["hours"] for line in wd}
        self.assertEqual(by_job["26-WD Sample Job"], 1.8)  # lines add up to the weekly converted WD total 2.0 (Kelly 12/21)
        self.assertEqual(by_job["Noble W&D shop time"], 0.2)
        self.assertNotIn("Noble W&D", by_job)
        self.assertNotIn("Noble Windows & Doors", by_job)

    def test_mileage_days_keep_readings_only_when_logged(self):
        from datetime import datetime

        from payroll.field_ledger import _mileage_days

        monday = date(2026, 12, 7)
        tuesday = date(2026, 12, 8)
        rows = _mileage_days([
            {"day": monday, "started": datetime(2026, 12, 7, 8, 0), "note": "100100-100130"},
            {"day": tuesday, "started": datetime(2026, 12, 8, 8, 0), "note": "40 miles"},
            {"day": date(2026, 12, 9), "started": datetime(2026, 12, 9, 8, 0), "note": "no trip"},
        ])
        self.assertEqual(rows[0]["start"], 100100)
        self.assertEqual(rows[0]["end"], 100130)
        self.assertEqual(rows[0]["miles"], 30)
        self.assertIsNone(rows[1]["start"])
        self.assertIsNone(rows[1]["end"])
        self.assertEqual(rows[1]["miles"], 40)
        self.assertEqual(len(rows), 2)

    def test_a_helper_stays_on_the_host_pdf_and_a_deduction_shows_a_minus(self):
        from pypdf import PdfReader

        from payroll.field_ledger import build_review, write_contractor_pdfs

        text = """
Job Detail Report
Date Range: Monday, December 7, 2026 - Sunday, December 13, 2026
Sample Job
Date Employee Task In Start Break End Break Break Total Out Total
Mon
12/07/2026
Sample,
Ada
Hang
8:00 AM — — — 9:00 AM 1:00
Notes: helper on site
"""
        payroll = _sample_payroll()
        payroll["rates"] = {"Ada Sample": 2}
        payroll["assurity"] = {"Ada Sample": 0.25}
        payroll["assurityNotes"] = {
            "Ada Sample": "A long deduction note that must remain fully readable in the description column.",
        }
        payroll["addOns"] = [{
            "memo": "Sample Helper",
            "paidThrough": "Ada Sample",
            "rate": 3,
            "noteMatch": "helper",
            "hours": 1,
        }]
        review = build_review(text, "", payroll, date(2026, 12, 7), date(2026, 12, 13))
        folder = Path(tempfile.mkdtemp())
        paths = write_contractor_pdfs(folder, review, payroll)
        names = [path.name for path in paths]
        ada = next(path for path in paths if path.name.startswith("GC - Sample, Ada"))
        self.assertEqual(ada.parent.name, "GC")
        self.assertTrue(any(name.startswith("GC - Sample, Ada") for name in names))
        self.assertFalse(any("Helper" in name for name in names))
        page = "\n".join(page.extract_text() or "" for page in PdfReader(ada).pages)
        self.assertNotIn("Nothing has been paid", page)
        self.assertIn("Billing for Contractor Work", page)
        self.assertLess(page.index("Contractor: Ada Sample"), page.index("Billing for Contractor Work"))
        self.assertIn("Week of:", page)
        self.assertNotIn("Pay week:", page)
        self.assertIn("Sample Helper", page)
        self.assertIn("Sample Helper / Helper", page)
        self.assertIn("Paid to Ada", page)
        self.assertNotIn("Paid to Ada Sample", page)
        self.assertIn("-$0.25", page)
        self.assertIn("Subtotal:", page)
        self.assertIn("Total: $1.75", page)
        self.assertIn("fully readable in the description column", page)
        self.assertNotIn("Fuel", page)
        self.assertNotIn("employee", page.lower())




class ManuelHelpersAsideTest(unittest.TestCase):
    def _payroll(self) -> dict:
        payroll = _sample_payroll()
        payroll["rates"] = {
            "Manuel Chaparro": 42.50,
            "Manny's Helper 1": 42.50,
            "Manny's Helper 2": 42.50,
            "Ada Sample": 10,
        }
        payroll["asideHosts"] = [{
            "name": "Manuel Chaparro",
            "rate": 42.50,
            "helpers": ["Manny's Helper 1", "Manny's Helper 2"],
        }]
        return payroll

    def test_helpers_sit_under_manuel_and_stay_out_of_pay_totals(self):
        from payroll.field_ledger import build_review, render_review

        text = """
Job Detail Report
Date Range: Monday, December 14, 2026 - Sunday, December 20, 2026
Lawton
Date Employee Task In Start Break End Break Break Total Out Total
Mon
12/14/2026
Sample,
Ada
Hang
8:00 AM — — — 9:00 AM 1:00
Mon
12/14/2026
Chaparro,
Manuel
Paint
9:30 AM — — — 12:50 PM 3:20
Notes: Forgot to clock in time in 9:30 me and one guy
Wed
12/16/2026
Chaparro,
Manuel
Paint
9:30 AM — — — 12:22 PM 2:52
Notes: Me and one guy start time 9:30 am
"""
        review = build_review(text, "", self._payroll(), date(2026, 12, 14), date(2026, 12, 20))
        names = [person["name"] for person in review["people"]]
        self.assertNotIn("Manuel Chaparro", names)
        self.assertNotIn("Manny's Helper 1", names)
        self.assertEqual(review["summary"]["Week"]["hours"], 1.0)
        aside = [group["name"] for group in review["aside"]]
        manuel = aside.index("Manuel Chaparro")
        self.assertEqual(aside[manuel + 1], "Manny's Helper 1")
        self.assertEqual(aside[manuel + 2], "Manny's Helper 2")
        host = review["aside"][manuel]
        helper1 = review["aside"][manuel + 1]
        helper2 = review["aside"][manuel + 2]
        self.assertEqual(host["raw"], "6:12")
        self.assertEqual(host["converted"], 6.2)
        self.assertEqual(host["wages"], 263.50)
        self.assertEqual(helper1["raw"], "6:12")
        self.assertEqual(helper1["converted"], 6.2)
        self.assertEqual(helper1["wages"], 263.50)
        self.assertEqual(helper2["raw"], "0:00")
        self.assertEqual(helper2["converted"], 0.0)
        self.assertEqual(helper2["wages"], 0.0)
        page = render_review(review, NOW)
        self.assertIn("Manny&#x27;s Helper 1", page)
        self.assertIn("$42.50", page)
        self.assertIn("$263.50", page)
        self.assertNotIn("employee", page.lower())

    def test_two_helpers_and_zero_hour_week(self):
        from payroll.field_ledger import build_review

        text = """
Job Detail Report
Date Range: Monday, December 7, 2026 - Sunday, December 13, 2026
Lawton
Date Employee Task In Start Break End Break Break Total Out Total
Mon
12/07/2026
Chaparro,
Manuel
Paint
8:20 AM — — — 4:27 PM 8:07
Notes: Got here at 7:30 Me and 2 guys
Tue
12/08/2026
Chaparro,
Manuel
Paint
6:32 AM — — — 4:18 PM 9:46
Notes: Me +1 worker
Wed
12/09/2026
Chaparro,
Manuel
Paint
7:00 AM — — — 4:02 PM 9:02
Notes: Start time was at 7 am me and 2guys
"""
        review = build_review(text, "", self._payroll(), date(2026, 12, 7), date(2026, 12, 13))
        by_name = {group["name"]: group for group in review["aside"]}
        self.assertEqual(by_name["Manuel Chaparro"]["raw"], "26:55")
        self.assertEqual(by_name["Manuel Chaparro"]["converted"], 26.9)
        self.assertEqual(by_name["Manuel Chaparro"]["wages"], 1143.25)
        self.assertEqual(by_name["Manny's Helper 1"]["raw"], "26:55")
        self.assertEqual(by_name["Manny's Helper 1"]["wages"], 1143.25)
        self.assertEqual(by_name["Manny's Helper 2"]["raw"], "17:09")
        self.assertEqual(by_name["Manny's Helper 2"]["converted"], 17.1)
        self.assertEqual(by_name["Manny's Helper 2"]["wages"], 726.75)
        empty = build_review(_JOB, "", self._payroll(), date(2026, 12, 21), date(2026, 12, 27))
        empty_names = [group["name"] for group in empty["aside"]]
        self.assertEqual(empty_names[:3], ["Manuel Chaparro", "Manny's Helper 1", "Manny's Helper 2"])
        self.assertTrue(all(group["raw"] == "0:00" for group in empty["aside"] if "Manny" in group["name"] or group["name"] == "Manuel Chaparro"))
        self.assertNotIn("Manuel Chaparro", [person["name"] for person in empty["people"]])


if __name__ == "__main__":
    unittest.main()
