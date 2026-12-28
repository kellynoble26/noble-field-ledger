#!/usr/bin/env python3
"""Parser fixes for the 12/21-12/27 pay week (12/28/2026)."""

from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from payroll.clockshark import parse_job_detail
from payroll.field_ledger import _mileage, _mileage_days, _wd


def _payroll():
    return {
        "mileageRates": {"companyTruck": 0.60, "personalTruck": 0.76, "odometerCompanyMiles": 300000},
        "mileage": {"companyTruck": ["Nicholas Sturgeon", "Matthew Laush"], "odometerRule": ["Marco Garcia"]},
    }


class OdometerPunctuationTest(unittest.TestCase):
    """Kelly (12/28/2026): match a 6-digit odometer even when it is attached to punctuation."""

    def test_laush_tuesday_reading_attached_to_a_period(self):
        punches = [
            {"day": date(2026, 12, 21), "note": "301345 shop"},
            {"day": date(2026, 12, 21), "note": "301401"},
            {"day": date(2026, 12, 22), "note": "301401 leave office.301506"},
        ]
        miles, amount = _mileage(punches, "Matthew Laush", _payroll())
        self.assertEqual(miles, 161.0)
        self.assertEqual(amount, 96.60)
        days = {row["day"]: row for row in _mileage_days(punches)}
        self.assertEqual(days[date(2026, 12, 21)]["miles"], 56)
        self.assertEqual(days[date(2026, 12, 22)]["start"], 301401)
        self.assertEqual(days[date(2026, 12, 22)]["end"], 301506)
        self.assertEqual(days[date(2026, 12, 22)]["miles"], 105)

    def test_odometer_attached_to_other_punctuation(self):
        punches = [
            {"day": date(2026, 12, 22), "note": "office,301401 then office:301506"},
        ]
        miles, amount = _mileage(punches, "Matthew Laush", _payroll())
        self.assertEqual(miles, 105.0)
        self.assertEqual(amount, 63.00)

    def test_spaced_readings_still_count(self):
        punches = [
            {"day": date(2026, 12, 14), "note": "300625 Pick up cab handles for kampf"},
            {"day": date(2026, 12, 14), "note": "Check on paint progress 300754"},
        ]
        miles, amount = _mileage(punches, "Matthew Laush", _payroll())
        self.assertEqual(miles, 129.0)
        self.assertEqual(amount, 77.40)

    def test_marco_pair_still_counts_when_attached_to_punctuation(self):
        punches = [
            {"day": date(2026, 12, 22), "note": "start.245100-245180"},
        ]
        miles, amount = _mileage(punches, "Marco Garcia", _payroll())
        self.assertEqual(miles, 80.0)
        self.assertEqual(amount, 60.80)


_SHOP_AND_SHOWROOM = """
Job Detail Report
Date Range: Monday, December 21, 2026 - Sunday, December 27, 2026
Noble General Contracting LLC
Noble W&D Shop
Date Employee Task In Start Break End Break Break Total Out Total
Mon 12/21/2026 Gomez, Andy General labor 7:00 AM — — — 9:23 AM 2:23
Daily Total 2:23
Noble Showroom
Date Employee Task In Start Break End Break Break Total Out Total
Tue 12/22/2026 Laush, Matthew General labor 8:00 AM — — — 10:00 AM 2:00
Daily Total 2:00
Noble Windows & Doors LLC
Date Employee Task In Start Break End Break Break Total Out Total
Wed 12/23/2026 Havins, Eric General labor 7:00 AM — — — 3:00 PM 8:00
Daily Total 8:00
"""


class NobleJobHeaderTest(unittest.TestCase):
    """Kelly (12/28/2026): keep Noble W&D Shop and Noble Showroom as job headings."""

    def test_shop_and_showroom_headings_stay_on_the_punches(self):
        rows = parse_job_detail(_SHOP_AND_SHOWROOM)
        by_name = {(row["EmployeeFName"], row["EmployeeLName"]): row for row in rows}
        andy = by_name[("Andy", "Gomez")]
        matt = by_name[("Matthew", "Laush")]
        eric = by_name[("Eric", "Havins")]
        self.assertEqual(andy["Customer: Job"], "Noble W&D Shop")
        self.assertEqual(matt["Customer: Job"], "Noble Showroom")
        self.assertTrue(_wd(andy["Customer: Job"], "Andy Gomez", {}))
        self.assertFalse(_wd(matt["Customer: Job"], "Matthew Laush", {}))
        # Other Noble banners stay report chrome, so they do not become the job.
        self.assertNotIn("Noble Windows", eric["Customer: Job"])
        self.assertNotEqual(eric["Customer: Job"], "Noble General Contracting LLC")

    def test_warehouse_heading_is_still_kept(self):
        text = (
            "Noble Warehouse\n"
            "Date Employee Task In Start Break End Break Break Total Out Total\n"
            "Mon 12/21/2026 Garcia, Marco General labor 6:10 AM — — — 7:38 AM 1:29\n"
        )
        rows = parse_job_detail(text)
        self.assertEqual(rows[0]["Customer: Job"], "Noble Warehouse")


if __name__ == "__main__":
    unittest.main()
