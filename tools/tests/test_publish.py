#!/usr/bin/env python3
"""ClockShark date labels and Field Ledger publish."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from payroll.clockshark_download import clockshark_run_failed, range_text_matches
from payroll.ledger_publish import publish_week
from payroll.office_tokens import MemoryCredentialStore

class RangeMatchTest(unittest.TestCase):
    def test_unpadded_clockshark_dates_match(self):
        self.assertTrue(
            range_text_matches(
                "Mon 12/7/26 – Sun 12/13/26",
                date(2026, 12, 7),
                date(2026, 12, 13),
            )
        )
        self.assertTrue(
            range_text_matches(
                "Mon 12/07/26 – Sun 12/13/26",
                date(2026, 12, 7),
                date(2026, 12, 13),
            )
        )
        self.assertFalse(
            range_text_matches(
                "Mon 12/7/26 – Sun 12/13/26",
                date(2026, 12, 14),
                date(2026, 12, 20),
            )
        )

    def test_a_failed_download_is_a_failed_run(self):
        self.assertTrue(
            clockshark_run_failed(
                ["The date range showed Mon 12/7/26 instead of Mon 12/14/26. Nothing was downloaded and nothing was approved."]
            )
        )
        self.assertFalse(clockshark_run_failed(["Would download the Job Detail PDF."]))
        self.assertFalse(
            clockshark_run_failed(
                ["Job Detail PDF: report.pdf", "Workbook built from the Job Detail PDF.", "Nobody was paid."]
            )
        )


class PublishTest(unittest.TestCase):
    def test_reconciled_week_is_published_without_the_passcode_in_the_log(self):
        folder = Path(tempfile.mkdtemp())
        secret = "4821"
        store = MemoryCredentialStore({"NobleMgrChecks-FieldLedger": secret})
        lines = publish_week(
            folder,
            "<html>week</html>",
            date(2026, 12, 14),
            date(2026, 12, 20),
            datetime(2026, 12, 20, 1, 0, tzinfo=timezone.utc),
            reconciled=True,
            store=store,
        )
        text = "\n".join(lines)
        self.assertIn("Field Ledger week published", text)
        self.assertIn("Nobody was paid", text)
        self.assertNotIn(secret, text)
        self.assertTrue(any(folder.glob("Field Ledger 2026-12-14 to 12-20*.html")))

    def test_unreconciled_week_stays_unpublished(self):
        folder = Path(tempfile.mkdtemp())
        lines = publish_week(
            folder,
            "<html>week</html>",
            date(2026, 12, 14),
            date(2026, 12, 20),
            datetime(2026, 12, 20, 1, 0, tzinfo=timezone.utc),
            reconciled=False,
        )
        self.assertIn("was not published", "\n".join(lines))
        self.assertEqual(list(folder.glob("*.html")), [])




if __name__ == "__main__":
    unittest.main()
