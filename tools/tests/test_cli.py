#!/usr/bin/env python3
"""Standalone CLI, config paths, and sealed-page targeting."""

from __future__ import annotations

import hashlib
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from payroll.cli import main
from payroll.config import DEFAULT_CLOCKSHARK_REPORT_DIR, data_dir, from_dict, load_config
from payroll.ledger_publish import is_sealed_page, seal_page, sealed_index_path, write_sealed_index
from payroll.office_tokens import FIELD_LEDGER_TARGET, MemoryCredentialStore, field_ledger_passcode

REPO = Path(__file__).resolve().parents[2]
INDEX = REPO / "index.html"
NOJEKYLL = REPO / ".nojekyll"
INDEX_HASH = "1bfd241d920502755102744a256d97d1272aff19f7111faa3a8bb7f54400127d"
NOJEKYLL_HASH = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def _restore(name: str, previous: str | None) -> None:
    if previous is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = previous


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.prev_home = os.environ.get("NOBLE_MGR_HOME")
        self.prev_config = os.environ.get("NOBLE_MGR_CONFIG")
        os.environ["NOBLE_MGR_HOME"] = str(self.home)
        os.environ.pop("NOBLE_MGR_CONFIG", None)
        self.addCleanup(lambda: _restore("NOBLE_MGR_HOME", self.prev_home))
        self.addCleanup(lambda: _restore("NOBLE_MGR_CONFIG", self.prev_config))

    def test_help_lists_the_three_commands(self):
        buf = io.StringIO()
        with self.assertRaises(SystemExit) as raised:
            with redirect_stdout(buf):
                main(["--help"])
        self.assertEqual(raised.exception.code, 0)
        text = buf.getvalue()
        self.assertIn("clockshark-sunday", text)
        self.assertIn("field-ledger", text)
        self.assertIn("payroll", text)
        self.assertIn("--live", text)
        self.assertIn("--check", text)

    def test_check_is_read_only_and_does_not_print_secrets(self):
        before_index = INDEX.read_bytes()
        before_nojekyll = NOJEKYLL.read_bytes()
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["--check"])
        text = buf.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("Setup looks ready", text)
        self.assertIn("ClockShark Weekly Time Reports", text)
        self.assertNotIn("4821", text)
        self.assertEqual(INDEX.read_bytes(), before_index)
        self.assertEqual(NOJEKYLL.read_bytes(), before_nojekyll)
        self.assertFalse((self.home / "logs").exists())

    def test_payroll_dry_run_does_not_need_live_network(self):
        (self.home / "clockshark-week.csv").write_text(
            "EmployeeFName,EmployeeLName,Customer: Job,Task,Start,End,MinutesBreak,MinutesTotal,Notes,GPS\n"
            "Ada,Sample,Job A,Hang,2026-11-10 08:00,2026-11-10 09:00,0,60,,\n",
            encoding="utf-8",
        )
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["payroll"], now=datetime(2026, 11, 16, 15, 0, tzinfo=timezone.utc))
        text = buf.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("Nobody was paid", text)
        self.assertIn("Dry run", text)

    def test_clockshark_sunday_dry_run_does_not_open_the_site(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["clockshark-sunday"], now=datetime(2026, 11, 15, 20, 0, tzinfo=timezone.utc))
        text = buf.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("Would download", text)
        self.assertIn("ClockShark was not opened", text)

    def test_field_ledger_dry_run_does_not_write_the_week(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["field-ledger"], now=datetime(2026, 11, 16, 15, 0, tzinfo=timezone.utc))
        text = buf.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("Dry run", text)
        self.assertIn("Nobody was paid", text)
        self.assertEqual(hashlib.sha256(INDEX.read_bytes().replace(b"\r", b"")).hexdigest(), INDEX_HASH)
        self.assertEqual(hashlib.sha256(NOJEKYLL.read_bytes()).hexdigest(), NOJEKYLL_HASH)


class ConfigTest(unittest.TestCase):
    def test_default_clockshark_folder_matches_the_office_pc(self):
        previous_home = os.environ.get("NOBLE_MGR_HOME")
        previous_config = os.environ.get("NOBLE_MGR_CONFIG")
        folder = Path(tempfile.mkdtemp())
        os.environ["NOBLE_MGR_HOME"] = str(folder)
        os.environ.pop("NOBLE_MGR_CONFIG", None)
        try:
            loaded = load_config()
        finally:
            _restore("NOBLE_MGR_HOME", previous_home)
            _restore("NOBLE_MGR_CONFIG", previous_config)
        self.assertTrue(loaded.using_defaults)
        self.assertEqual(loaded.clockshark_report_dir, DEFAULT_CLOCKSHARK_REPORT_DIR)
        self.assertEqual(
            loaded.clockshark_report_dir,
            r"C:\Users\kelly\OneDrive\Documents\ClockShark Weekly Time Reports",
        )

    def test_noble_mgr_config_override_is_honored(self):
        folder = Path(tempfile.mkdtemp())
        path = folder / "custom.json"
        path.write_text(
            '{"dryRun": false, "clockshark": {"reportDir": "D:\\\\Reports", "sundayTime": "7:00pm"}}',
            encoding="utf-8",
        )
        previous = os.environ.get("NOBLE_MGR_CONFIG")
        os.environ["NOBLE_MGR_CONFIG"] = str(path)
        try:
            loaded = load_config()
        finally:
            _restore("NOBLE_MGR_CONFIG", previous)
        self.assertFalse(loaded.dry_run)
        self.assertEqual(loaded.clockshark_report_dir, r"D:\Reports")
        self.assertEqual(loaded.clockshark_sunday_time, "7:00pm")

    def test_payroll_and_rates_stay_in_noble_mgr_home(self):
        previous = os.environ.get("NOBLE_MGR_HOME")
        folder = Path(tempfile.mkdtemp())
        os.environ["NOBLE_MGR_HOME"] = str(folder)
        try:
            self.assertEqual(data_dir(), folder)
        finally:
            _restore("NOBLE_MGR_HOME", previous)

    def test_from_dict_ignores_invoice_keys_in_the_existing_config(self):
        loaded = from_dict({"dryRun": True, "printerName": "Lexmark XC4342", "bankRules": []})
        self.assertTrue(loaded.dry_run)
        self.assertIn("ClockShark Weekly Time Reports", loaded.clockshark_report_dir)


class PasscodeTest(unittest.TestCase):
    def test_credential_target_name_is_unchanged(self):
        self.assertEqual(FIELD_LEDGER_TARGET, "NobleMgrChecks-FieldLedger")

    def test_env_passcode_is_the_fallback(self):
        previous = os.environ.get("FIELD_LEDGER_PASSCODE")
        os.environ["FIELD_LEDGER_PASSCODE"] = "2468"
        try:
            store = MemoryCredentialStore({})
            self.assertEqual(field_ledger_passcode(store), "2468")
            store.write(FIELD_LEDGER_TARGET, "kelly", "1357")
            self.assertEqual(field_ledger_passcode(store), "1357")
        finally:
            _restore("FIELD_LEDGER_PASSCODE", previous)


class SealTest(unittest.TestCase):
    def test_sealed_target_is_this_repo_index(self):
        self.assertEqual(sealed_index_path(), INDEX)
        self.assertTrue(INDEX.is_file())
        self.assertTrue(NOJEKYLL.is_file())
        self.assertEqual(hashlib.sha256(INDEX.read_bytes().replace(b"\r", b"")).hexdigest(), INDEX_HASH)
        self.assertEqual(hashlib.sha256(NOJEKYLL.read_bytes()).hexdigest(), NOJEKYLL_HASH)

    def test_seal_round_trip_does_not_touch_the_live_page(self):
        before = INDEX.read_bytes()
        sealed = seal_page("<!doctype html><title>Noble Field Ledger 2026</title><p>week</p>", "1357")
        self.assertTrue(is_sealed_page(sealed))
        self.assertNotIn("week</p>", sealed)
        self.assertNotIn("1357", sealed.split("D=`", 1)[0])
        folder = Path(tempfile.mkdtemp())
        dest = folder / "index.html"
        write_sealed_index("<!doctype html><p>week</p>", "1357", dest, source_gate=INDEX)
        self.assertTrue(is_sealed_page(dest.read_text(encoding="utf-8")))
        self.assertEqual(INDEX.read_bytes(), before)
        self.assertTrue((REPO / ".nojekyll").is_file())


if __name__ == "__main__":
    unittest.main()
