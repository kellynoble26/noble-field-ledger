#!/usr/bin/env python3
"""ClockShark download. No network, no browser, and no real password."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from payroll.clockshark import job_detail_filename, parse_export, parse_job_detail, week_ending_sunday
from payroll.clockshark_download import (
    ClockSharkError,
    MemorySecretStore,
    Secrets,
    StepLog,
    _EDGE_ARGS,
    _arm_watchdog,
    _bind,
    _is_browser_page,
    _persist_download,
    _download_pdf,
    _live,
    _open_timesheets,
    _return_to_main,
    _save_login_failure,
    _set_range,
    download_week,
    ensure_include_notes,
    open_reports,
    range_text_matches,
    redact_page,
    run_download,
    run_sunday,
    save_setup,
    sign_into_clockshark,
    wait_for_dashboard,
)
from payroll.config import from_dict

PASSWORD = "clock-secret-value"
CODE = "clock-code-value"
CSV = """Employee first name,Employee last name,Customer : Job,Task,Start time,End time,Total break minutes,Total paid minutes,Timesheet notes,Approved status
Cody,McClary,Job A,Hang,2026-11-10 08:00,2026-11-10 09:06,6,60,Out of bounds,No
"""
SUNDAY = datetime(2026, 11, 15, 20, 0, tzinfo=timezone.utc)
MONDAY = datetime(2026, 11, 16, 14, 0, tzinfo=timezone.utc)


class FakePage:
    def __init__(self, csv_text=CSV, fail=False):
        self.csv_text = csv_text
        self.fail = fail
        self.calls = []
        self.approved = False

    def export_week(self, email, password, code, start, end):
        self.calls.append((email, password, code, start, end))
        if self.fail:
            raise RuntimeError(password)
        return self.csv_text

    def approve(self):
        self.approved = True


class DownloadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        previous = os.environ.get("NOBLE_MGR_HOME")
        os.environ["NOBLE_MGR_HOME"] = str(self.home)
        self.addCleanup(lambda: _restore_env(previous))
        self.store = MemorySecretStore()
        self.store.save("kelly@example.com", PASSWORD, CODE)
        self.page = FakePage()

    def test_sunday_and_monday_use_the_week_that_ended_sunday(self):
        self.assertEqual(week_ending_sunday(date(2026, 11, 15)), (date(2026, 11, 9), date(2026, 11, 15)))
        self.assertEqual(week_ending_sunday(date(2026, 11, 16)), (date(2026, 11, 9), date(2026, 11, 15)))

    def test_documented_columns_subtract_the_break(self):
        row = parse_export(CSV)[0]
        self.assertEqual(row["EmployeeFName"], "Cody")
        self.assertEqual(row["MinutesBreak"], "6")
        self.assertEqual(row["MinutesTotal"], "66")
        self.assertEqual(row["Customer: Job"], "Job A")
        self.assertEqual(row["Notes"], "Out of bounds")

    def test_setup_saves_the_sign_in_and_does_not_repeat_it(self):
        store = MemorySecretStore()
        answers = iter(["kelly@example.com", PASSWORD, CODE])

        def hidden(_prompt):
            return next(answers)

        lines = save_setup(store, lambda _prompt: next(answers), hidden)
        text = "\n".join(lines)
        self.assertNotIn(PASSWORD, text)
        self.assertNotIn(CODE, text)
        self.assertNotIn("kelly@example.com", text)
        loaded = store.load()
        self.assertEqual(loaded.password, PASSWORD)
        self.assertEqual(loaded.code, CODE)

    def test_download_asks_for_monday_through_sunday_and_does_not_approve(self):
        lines = download_week(self.store, self.page, date(2026, 11, 9), date(2026, 11, 15), self.home / "clockshark-week.csv")
        self.assertEqual(self.page.calls[0][3:], (date(2026, 11, 9), date(2026, 11, 15)))
        self.assertFalse(self.page.approved)
        saved = (self.home / "clockshark-week.csv").read_text(encoding="utf-8")
        self.assertNotIn(PASSWORD, saved)
        self.assertNotIn(PASSWORD, "\n".join(lines))
        self.assertIn("No punch was approved", "\n".join(lines))

    def test_a_failed_export_does_not_keep_the_password_in_the_log(self):
        from payroll.state import Store

        page = FakePage(fail=True)
        cfg = from_dict({"dryRun": False, "workspaceDir": str(self.home)})
        lines = run_download(cfg, Store(self.home / "state"), SUNDAY, live=True, page=page, secrets=self.store)
        text = "\n".join(lines)
        self.assertNotIn(PASSWORD, text)
        self.assertIn("not written to the log", text)
        self.assertFalse((self.home / "clockshark-week.csv").exists())

    def test_sunday_run_builds_the_workbook_from_the_download(self):
        from payroll.state import Store

        cfg = from_dict({"dryRun": False, "workspaceDir": str(self.home), "clockshark": {"sundayTime": "8:00pm"}})
        lines = run_sunday(
            cfg,
            Store(self.home / "state"),
            MONDAY,
            live=True,
            page=self.page,
            secrets=self.store,
            output_dir=self.home / "out",
            rates={"rates": {"Cody McClary": 10}},
        )
        text = "\n".join(lines)
        self.assertEqual(self.page.calls[0][3:], (date(2026, 11, 9), date(2026, 11, 15)))
        self.assertFalse(self.page.approved)
        self.assertNotIn(PASSWORD, text)
        self.assertTrue(any("Nobody was paid" in line for line in lines))
        self.assertTrue(any("2026-11-09 to 2026-11-15" in line for line in lines))
        self.assertNotIn("export is missing", text)
        self.assertTrue((self.home / "out").glob("*.xlsx"))

    def test_workbook_is_built_without_the_removed_csv(self):
        from payroll.state import Store

        from payroll.clockshark_download import _build_sunday_workbook, _sunday_bundle

        page = JobPage()
        cfg = from_dict({"dryRun": False, "workspaceDir": str(self.home)})
        store = Store(self.home / "state")
        lines = run_download(cfg, store, MONDAY, live=True, page=page, secrets=self.store)
        page.last_bundle = None
        bundle = _sunday_bundle(None)
        self.assertTrue(bundle.get("job_text"))
        self.assertFalse((self.home / "clockshark-week.csv").exists())
        built = _build_sunday_workbook(
            cfg,
            store,
            MONDAY,
            lines,
            bundle,
            live=True,
            output_dir=self.home / "out",
            rates={"rates": {"Cody McClary": 10}},
        )
        text = "\n".join(built)
        self.assertNotIn("export is missing", text)
        self.assertIn("Workbook built from the Job Detail PDF.", text)
        self.assertTrue((self.home / "out").glob("*.xlsx"))

    def test_a_dry_run_does_not_open_clockshark(self):
        from payroll.state import Store

        cfg = from_dict({"dryRun": True, "workspaceDir": str(self.home)})
        lines = run_sunday(cfg, Store(self.home / "state"), SUNDAY, live=False, page=self.page, secrets=self.store)
        self.assertEqual(self.page.calls, [])
        self.assertTrue(any("Would download" in line for line in lines))
        self.assertTrue(any("6:00pm" in line for line in lines))

    def test_example_config_keeps_sunday_at_six(self):
        loaded = from_dict({})
        self.assertEqual(loaded.clockshark_sunday_time, "6:00pm")
        self.assertIn("ClockShark Weekly Time Reports", loaded.clockshark_report_dir)
        example = Path(__file__).resolve().parents[2] / "config" / "payroll.example.json"
        self.assertTrue(example.is_file())

    def test_job_detail_notes_are_the_report_and_totals_are_checked(self):
        from payroll.state import Store

        page = JobPage()
        cfg = from_dict({"dryRun": False, "workspaceDir": str(self.home)})
        lines = run_sunday(
            cfg,
            Store(self.home / "state"),
            MONDAY,
            live=True,
            page=page,
            secrets=self.store,
            output_dir=self.home / "out",
            rates={"rates": {"Cody McClary": 10}},
        )
        text = "\n".join(lines)
        self.assertFalse(page.approved)
        self.assertTrue(page.notes_checked)
        self.assertNotIn(PASSWORD, text)
        workbook = next((self.home / "out").glob("*.xlsx"))
        import zipfile

        with zipfile.ZipFile(workbook) as book:
            sheet = book.read("xl/worksheets/sheet2.xml").decode()
        self.assertIn("12 miles", sheet)
        self.assertIn("piecework", sheet)
        self.assertTrue(any("Timesheet raw total for Cody McClary" in line for line in lines))
        saved = list(self.home.glob("ClockShark JobDetail Rpt *.pdf"))
        self.assertTrue(saved)

    def test_login_uses_username_in_an_iframe_and_a_continue_step(self):
        page = TwoStepLogin()
        sign_into_clockshark(page, "kelly@example.com", PASSWORD, "")
        self.assertEqual(page.child.email.value, "kelly@example.com")
        self.assertEqual(page.child.password.value, PASSWORD)
        self.assertTrue(page.child.submitted)

    def test_a_failed_login_saves_html_without_the_password(self):
        from payroll.clockshark_download import _save_login_failure

        page = EmptyLogin(f"<html><input type='password' value='{PASSWORD}'></html>")
        with self.assertRaises(Exception):
            sign_into_clockshark(page, "kelly@example.com", PASSWORD, CODE)
        _save_login_failure(page, Secrets("kelly@example.com", PASSWORD, CODE))
        html = next((self.home / "logs").glob("clockshark-login-*.html")).read_text(encoding="utf-8")
        self.assertNotIn(PASSWORD, html)
        self.assertNotIn(CODE, html)
        self.assertNotIn("kelly@example.com", html)
        self.assertTrue(page.screenshot_path)
        self.assertEqual(redact_page(f"secret {PASSWORD}", Secrets("a@b.c", PASSWORD, CODE)), "secret [redacted]")

    def test_pdf_portrait_uses_the_download_link(self):
        page = PortraitPage(self.home)
        name, content = _download_pdf(page)
        self.assertIn("downloadReportPortrait", page.used)
        self.assertNotIn("viewReportPortrait", page.used)
        self.assertTrue(content.startswith(b"%PDF"))
        self.assertEqual(page.timeout, 120000)
        self.assertEqual(page._noble_download_branch, "expect_download")
        self.assertTrue(name)

    def test_pdf_response_is_saved_when_the_download_event_does_not_fire(self):
        page = ResponsePage(self.home)
        name, content = _download_pdf(page)
        self.assertEqual(page._noble_download_branch, "response")
        self.assertEqual(content, b"%PDF-network")
        self.assertEqual(name, "report.pdf")
        self.assertIn("downloadReportPortrait", page.used)

    def test_a_404_tab_is_not_the_pdf_and_the_main_window_stays_open(self):
        page = PopupPage(self.home)
        with self.assertRaises(ClockSharkError) as caught:
            _download_pdf(page)
        self.assertIn("did not download", str(caught.exception))
        self.assertEqual(page._noble_download_branch, "new_tab_not_pdf")
        self.assertTrue(page.popup.closed)
        self.assertEqual(page.popup.viewport, {"width": 1280, "height": 900})
        self.assertFalse(page.closed)
        self.assertIn(page.popup.url, page._noble_context._noble_page_log)

    def test_timesheet_uses_the_main_reports_page(self):
        main = TimesheetPage()
        popup = TabPage("https://app.clockshark.com/missing")
        context = Context([main, popup])
        context._noble_main = main
        main._noble_context = context
        popup._noble_context = context
        page = _return_to_main(popup)
        self.assertIs(page, main)
        self.assertTrue(popup.closed)
        self.assertTrue(open_reports(page))
        self.assertEqual(main.clicked, ["Reports"])
        self.assertTrue(_open_timesheets(main))
        self.assertEqual(main.picked, "time-tracking")
        self.assertEqual(main.urls, [])

    def test_reports_tab_does_not_open_a_guessed_address(self):
        page = GuessPage()
        self.assertIsNone(open_reports(page))
        self.assertEqual(page.urls, [])

    def test_pages_use_a_desktop_viewport_and_stay_on_the_pinned_window(self):
        page = TabPage("https://app.clockshark.com/App/Reports")
        popup = TabPage("https://app.clockshark.com/missing")
        context = Context([page, popup])
        trace = type("Trace", (), {"page": None})()
        _bind(page, context, trace)
        self.assertEqual(page.viewport, {"width": 1280, "height": 900})
        context._noble_main = page
        page._noble_context = context
        popup._noble_context = context
        self.assertIs(_live(popup), page)

    def test_failure_lists_the_download_branch_and_every_page_url(self):
        main = EmptyLogin("<html>reports</html>")
        main.url = "https://app.clockshark.com/App/Reports"
        popup = EmptyLogin("<html>404 Page Not Found</html>")
        popup.url = "https://app.clockshark.com/missing"
        context = Context([main, popup])
        context._noble_download_branch = "response"
        context._noble_page_log = [main.url, popup.url]
        main._noble_context = context
        log = StepLog(Secrets("kelly@example.com", PASSWORD, CODE), debug=False)
        text = log.fail(main, ClockSharkError("Reports was not found in the top menu."))
        self.assertIn("Download branch: response", text)
        self.assertIn("https://app.clockshark.com/App/Reports", text)
        self.assertIn("https://app.clockshark.com/missing", text)
        self.assertNotIn(PASSWORD, text)

    def test_browser_pages_are_not_closed_or_waited_on(self):
        for url in ("edge://downloads/hub", "chrome://downloads", "about:blank", "devtools://devtools/bundled"):
            self.assertTrue(_is_browser_page(TabPage(url)))
        self.assertFalse(_is_browser_page(TabPage("https://app.clockshark.com/App/Reports")))
        page = PortraitPage(self.home)
        edge = TabPage("edge://downloads/hub")
        edge.close_calls = 0

        def close(timeout=None):
            del timeout
            edge.close_calls += 1
            raise AssertionError("waited on the downloads page")

        edge.close = close
        context = Context([page, edge])
        context._noble_main = page
        page._noble_context = context
        edge._noble_context = context
        page.download = SaveAsDownload()
        _name, content = _download_pdf(page)
        self.assertEqual(content, b"%PDF-saved-now")
        self.assertGreater(len(content), 0)
        self.assertTrue(page.download.saved)
        self.assertFalse(page.download.path_used)
        self.assertEqual(edge.close_calls, 0)
        self.assertIn("DownloadBubble", _EDGE_ARGS[0])
        self.assertIn("DownloadBubbleV2", _EDGE_ARGS[0])

    def test_a_blank_download_is_not_a_pdf(self):
        class EmptyDownload:
            suggested_filename = "empty.pdf"

            def save_as(self, path):
                Path(path).write_bytes(b"")

        _name, content = _persist_download(EmptyDownload())
        self.assertEqual(content, b"")

    def test_watchdog_saves_a_failure_and_exits(self):
        seen = []

        class Trace:
            page = EmptyLogin("<html>still here</html>")

            def fail(self, page, exc):
                del page
                seen.append(str(exc))
                return "failed"

        timer = _arm_watchdog(Trace(), seconds=0.15, exit_fn=lambda code: seen.append(code))
        self.addCleanup(timer.cancel)
        deadline = time.time() + 2
        while time.time() < deadline and 1 not in seen:
            time.sleep(0.05)
        self.assertIn(1, seen)
        self.assertTrue(any("8 minutes" in item for item in seen if isinstance(item, str)))
        self.assertIn("8 minutes", (self.home / "logs" / "clockshark-watchdog.log").read_text(encoding="utf-8"))

    def test_monday_sunday_range_uses_the_picker_and_is_checked(self):
        page = RangePage()
        _set_range(page, date(2026, 11, 23), date(2026, 11, 29))
        self.assertEqual(page.applied, {"start": "11/23/2026", "end": "11/29/2026"})
        self.assertTrue(range_text_matches(page.label, date(2026, 11, 23), date(2026, 11, 29)))
        self.assertTrue(
            range_text_matches(
                "This Pay Period Mon 11/23/26 – Sun 11/29/26",
                date(2026, 11, 23),
                date(2026, 11, 29),
            )
        )
        page.keep_label = True
        page.label = "Sun 11/30/25 – Sun 11/29/26"
        with self.assertRaises(Exception) as caught:
            _set_range(page, date(2026, 11, 23), date(2026, 11, 29))
        self.assertIn("11/23/26", str(caught.exception))
        self.assertNotIn(PASSWORD, str(caught.exception))
        self.assertIn("setStartDate", page.script)
        self.assertIn("getBoundingClientRect", page.script)

    def test_pay_period_shortcut_is_kept_when_the_label_matches(self):
        page = PayPeriodPage()
        _set_range(page, date(2026, 11, 23), date(2026, 11, 29))
        self.assertTrue(page.used_shortcut)
        self.assertIsNone(page.applied)
        self.assertTrue(range_text_matches(page.label, date(2026, 11, 23), date(2026, 11, 29)))

    def test_calendar_day_uses_the_named_month_and_skips_off_days(self):
        from payroll.clockshark_download import _click_calendar_day

        cell = CalendarCell("23")
        calendar = MonthCalendar("NOVEMBER 2026", cell)
        page = CalendarPage(calendar)
        self.assertTrue(_click_calendar_day(page, date(2026, 11, 23)))
        self.assertIn("td.available:not(.off)", calendar.seen)
        self.assertTrue(cell.clicked)
        self.assertNotIn("td.available", [item for item in calendar.seen if item != "td.available:not(.off)"])

    def test_job_detail_is_filed_when_the_timesheet_fails(self):
        from payroll.state import Store

        page = JobPage()

        def export_reports(email, password, code, start, end):
            bundle = JobPage.export_reports(page, email, password, code, start, end)
            bundle["timesheet_pdf"] = b""
            bundle["timesheet_text"] = ""
            bundle["warning"] = (
                "The date range showed Thu 10/29/26 – Fri 10/30/26 instead of Mon 11/23/26 – Sun 11/29/26. "
                "Nothing was downloaded and nothing was approved."
            )
            return bundle

        page.export_reports = export_reports
        cfg = from_dict({"dryRun": False, "workspaceDir": str(self.home)})
        lines = run_sunday(
            cfg,
            Store(self.home / "state"),
            MONDAY,
            live=True,
            page=page,
            secrets=self.store,
            output_dir=self.home / "out",
            rates={"rates": {"Cody McClary": 10}},
        )
        text = "\n".join(lines)
        self.assertIn("Warning:", text)
        self.assertIn("cross-check is missing", text)
        self.assertTrue(any("Nobody was paid" in line for line in lines))
        saved = list(self.home.glob("ClockShark JobDetail Rpt *.pdf"))
        self.assertEqual(len(saved), 1)
        self.assertIn("1109to1115", saved[0].name)
        self.assertTrue(saved[0].read_bytes().startswith(b"%PDF"))
        self.assertTrue((self.home / "out").glob("*.xlsx"))

    def test_each_pdf_is_filed_before_a_later_step(self):
        from zoneinfo import ZoneInfo

        from payroll.clockshark import job_detail_filename, timesheet_filename
        from payroll.clockshark_download import _file_clockshark_pdf

        folder = self.home / "ClockShark Weekly Time Reports"
        when = datetime(2026, 11, 29, 21, 19, tzinfo=ZoneInfo("America/Phoenix"))
        start, end = date(2026, 11, 23), date(2026, 11, 29)
        job_name = job_detail_filename(start, end, when)
        sheet_name = timesheet_filename(start, end, when)
        job_path = _file_clockshark_pdf(folder, job_name, b"%PDF-job", "")
        sheet_path = _file_clockshark_pdf(folder, sheet_name, b"%PDF-timesheet", "")

        class FiledPage:
            def export_reports(self, email, password, code, start, end):
                del email, password, code
                return {
                    "job_pdf": b"%PDF-job",
                    "job_name": job_name,
                    "job_filed": job_path,
                    "timesheet_pdf": b"%PDF-timesheet",
                    "timesheet_name": sheet_name,
                    "timesheet_filed": sheet_path,
                    "csv": "",
                }

        lines = download_week(self.store, FiledPage(), start, end, self.home / "clockshark-week.csv", report_dir=folder)
        self.assertEqual(sorted(item.name for item in folder.glob("*.pdf")), sorted([job_name, sheet_name]))
        self.assertEqual(job_name, "ClockShark JobDetail Rpt 1123to1129 ran 11-29 9-19 PM.pdf")
        self.assertEqual(sheet_name, "EmployeeTimeSheets 1123to1129 ran 11-29 9-19 PM.pdf")
        self.assertTrue(any(job_path in line for line in lines))
        self.assertTrue(any(sheet_path in line for line in lines))
        self.assertNotIn("CSV export", "\n".join(lines))

    def test_a_dead_run_lock_is_cleared_and_a_live_one_stops(self):
        from payroll.state import BusyError, run_lock

        folder = self.home / "locks"
        lock = folder / "run.lock"
        folder.mkdir()
        lock.write_text("999999", encoding="utf-8")
        with run_lock(folder):
            self.assertEqual(lock.read_text(encoding="utf-8").strip(), str(os.getpid()))
        self.assertFalse(lock.exists())
        lock.write_text(str(os.getpid()), encoding="utf-8")
        with self.assertRaises(BusyError):
            with run_lock(folder):
                pass

    def test_login_waits_for_the_dashboard_page(self):
        closed = ClosedPage()
        dashboard = ReportsTab()
        dashboard.url = "https://app.clockshark.com/App/TimeSheetsPaged"
        context = type("Ctx", (), {})()
        context.pages = [closed, dashboard]
        closed._noble_context = context
        dashboard._noble_context = context
        self.assertIs(wait_for_dashboard(closed), dashboard)

    def test_reports_is_a_top_tab_and_a_miss_saves_the_page(self):
        page = ReportsTab()
        self.assertTrue(open_reports(page))
        self.assertEqual(page.clicked, ["Reports"])
        missed = EmptyLogin("<nav>Home only</nav>")
        self.assertFalse(open_reports(missed))
        _save_login_failure(missed, Secrets("kelly@example.com", PASSWORD, CODE), "nav")
        html = next((self.home / "logs").glob("clockshark-nav-*.html")).read_text(encoding="utf-8")
        self.assertNotIn(PASSWORD, html)
        self.assertTrue(missed.screenshot_path)

    def test_job_detail_filename_matches_kellys_pattern(self):
        name = job_detail_filename(date(2026, 11, 16), date(2026, 11, 22), datetime(2026, 11, 23, 15, 53, tzinfo=timezone.utc))
        self.assertEqual(name, "ClockShark JobDetail Rpt 1116to1122 ran 11-23 8-53 AM.pdf")
        rows = parse_job_detail(JOB_TEXT)
        self.assertEqual(rows[0]["Notes"], "12 miles and piecework")
        self.assertEqual(rows[0]["EmployeeFName"], "Cody")

    def test_debug_saves_every_step_and_a_failure_hides_the_password(self):
        from payroll.clockshark_download import StepLog

        page = EmptyLogin(f"<html>{PASSWORD}</html>")
        log = StepLog(Secrets("kelly@example.com", PASSWORD, CODE), debug=True)
        log.step(page, "after login")
        text = log.fail(page, TimeoutError(f"click {PASSWORD}"))
        self.assertIn("Step 1: after login", text)
        self.assertIn("TimeoutError", text)
        self.assertNotIn(PASSWORD, text)
        self.assertNotIn("kelly@example.com", text)
        folder = next((self.home / "logs").glob("clockshark-debug-*"))
        htmls = list(folder.glob("*.html"))
        self.assertGreaterEqual(len(htmls), 2)
        for html in htmls:
            self.assertNotIn(PASSWORD, html.read_text(encoding="utf-8"))


class Slot:
    def __init__(self, present=True):
        self.present = present
        self.value = None
        self.checked = False

    def count(self):
        return 1 if self.present else 0

    def fill(self, value):
        self.value = value

    def click(self):
        self.clicked = True

    def check(self):
        self.checked = True

    def is_checked(self):
        return self.checked

    @property
    def first(self):
        return self


class ChildFrame:
    def __init__(self):
        self.email = Slot()
        self.password = Slot(False)
        self.submitted = False

    def get_by_label(self, name):
        if name == "Username":
            return self.email
        if name == "Password":
            return self.password
        return Slot(False)

    def locator(self, css):
        del css
        return Slot(False)

    def get_by_role(self, role, name):
        del role
        if name == "Continue":
            slot = Slot()

            def click():
                self.password.present = True

            slot.click = click
            return slot
        if name in {"Log In", "Sign In", "Continue"}:
            slot = Slot()

            def click():
                self.submitted = True

            slot.click = click
            return slot
        return Slot(False)


class TwoStepLogin:
    def __init__(self):
        self.child = ChildFrame()
        self.frames = [self.child]


class PortraitLink:
    def __init__(self, page):
        self.page = page

    def count(self):
        return 1

    def click(self):
        self.page.used = "a.dropdown-item[data-bind*='downloadReportPortrait']"
        self.page.fired = True

    @property
    def first(self):
        return self


class PortraitDownload:
    def __init__(self, folder: Path):
        self.file = folder / "portrait.pdf"
        self.file.write_bytes(b"%PDF-portrait")
        self.suggested_filename = "ClockShark_JobDetail_Rpt_1123-1129_2026.pdf"

    def path(self):
        return str(self.file)


class PortraitExpect:
    def __init__(self, page):
        self.page = page
        self.value = page.download

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class PortraitPage:
    def __init__(self, folder: Path):
        self.folder = folder
        self.used = ""
        self.fired = False
        self.timeout = None
        self.download = PortraitDownload(folder)
        self.frames = [self]

    def locator(self, selector):
        if "downloadReportPortrait" in selector:
            return PortraitLink(self)
        return Slot(False)

    def get_by_role(self, role, name):
        if name == "Download":
            slot = Slot()
            slot.click = lambda: None
            return slot
        return Slot(False)

    def expect_download(self, timeout=0):
        self.timeout = timeout
        return PortraitExpect(self)


class SaveAsDownload:
    def __init__(self):
        self.suggested_filename = "f89496fd-0b65-446c-a07e-15502092cd3b"
        self.saved = ""
        self.path_used = False

    def save_as(self, path):
        self.saved = path
        Path(path).write_bytes(b"%PDF-saved-now")

    def path(self):
        self.path_used = True
        raise AssertionError("path() was used")


class BoomExpect:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type:
            return False
        raise TimeoutError("download did not start")


class ResponseLink(PortraitLink):
    def click(self):
        super().click()
        response = type("PdfResponse", (), {})()
        response.headers = {"Content-Type": "application/pdf"}
        response.body = lambda: b"%PDF-network"
        for handler in self.page.handlers:
            handler(response)


class ResponsePage(PortraitPage):
    def __init__(self, folder: Path):
        super().__init__(folder)
        self.handlers = []

    def on(self, event, handler):
        if event == "response":
            self.handlers.append(handler)

    def locator(self, selector):
        if "downloadReportPortrait" in selector:
            return ResponseLink(self)
        return Slot(False)

    def expect_download(self, timeout=0):
        self.timeout = timeout
        return BoomExpect()


class Context:
    def __init__(self, pages):
        self.pages = list(pages)
        self.page_handlers = []

    def on(self, event, handler):
        if event == "page":
            self.page_handlers.append(handler)


class TabPage:
    def __init__(self, url):
        self.url = url
        self.closed = False
        self.viewport = None
        self.frames = [self]
        self.request = self

    def set_viewport_size(self, size):
        self.viewport = size

    def close(self):
        self.closed = True

    def is_closed(self):
        return self.closed

    def get(self, url):
        del url
        return type("HtmlBody", (), {"body": lambda self: b"<html>404 Page Not Found</html>"})()


class PopupLink(PortraitLink):
    def click(self):
        super().click()
        context = self.page._noble_context
        context.pages.append(self.page.popup)
        for handler in list(context.page_handlers):
            handler(self.page.popup)


class PopupPage(PortraitPage):
    def __init__(self, folder: Path):
        super().__init__(folder)
        self.popup = TabPage("https://app.clockshark.com/missing")
        self.closed = False
        self._noble_context = Context([self])
        self._noble_context._noble_main = self

    def is_closed(self):
        return self.closed

    def close(self):
        self.closed = True

    def locator(self, selector):
        if "downloadReportPortrait" in selector:
            return PopupLink(self)
        return Slot(False)

    def expect_download(self, timeout=0):
        self.timeout = timeout
        return BoomExpect()


class TimesheetLinks:
    def __init__(self, page):
        self.page = page

    def count(self):
        return 2

    def nth(self, index):
        return TimesheetLink(self.page, index)

    @property
    def first(self):
        return self.nth(0)


class TimesheetLink:
    def __init__(self, page, index):
        self.page = page
        self.index = index

    def evaluate(self, script):
        del script
        if self.index == 1:
            return "Time Tracking\nTimesheets"
        return "Job\nDetails"

    def click(self):
        self.page.picked = "time-tracking" if self.index == 1 else "other"


class TimesheetPage:
    def __init__(self):
        self.clicked = []
        self.picked = ""
        self.urls = []
        self.frames = [self]
        self.url = "https://app.clockshark.com/App/Reports"
        self.closed = False

    def is_closed(self):
        return self.closed

    def get_by_role(self, role, name):
        if role == "tab" and name == "Reports":
            slot = Slot()
            slot.click = lambda: self.clicked.append("Reports")
            return slot
        if role == "link" and hasattr(name, "search"):
            return TimesheetLinks(self)
        return Slot(False)

    def locator(self, css):
        del css
        return Slot(False)

    def goto(self, url, wait_until="domcontentloaded"):
        del wait_until
        self.urls.append(url)


class GuessPage:
    def __init__(self):
        self.urls = []
        self.frames = [self]

    def get_by_role(self, role, name):
        del role, name
        return Slot(False)

    def locator(self, css):
        del css
        return Slot(False)

    def goto(self, url, wait_until="domcontentloaded"):
        del wait_until
        self.urls.append(url)


class RangeSlot:
    def __init__(self, page, kind):
        self.page = page
        self.kind = kind

    def count(self):
        if self.kind == "popup":
            return 0
        return 1

    def click(self):
        self.page.clicked.append(self.kind)

    @property
    def first(self):
        return self

    def inner_text(self):
        return self.page.label


class CalendarCell:
    def __init__(self, text):
        self.text = text
        self.clicked = False

    def inner_text(self):
        return self.text

    def click(self, timeout=None):
        del timeout
        self.clicked = True


class MonthCells:
    def __init__(self, cell):
        self.cell = cell

    def count(self):
        return 1

    def nth(self, index):
        del index
        return self.cell

    @property
    def first(self):
        return self.cell


class MonthHeader:
    def count(self):
        return 1

    @property
    def first(self):
        return self

    def inner_text(self):
        return "NOVEMBER 2026"


class MonthCalendar:
    def __init__(self, header, cell):
        del header
        self.cell = cell
        self.seen = []

    def count(self):
        return 1

    @property
    def first(self):
        return self

    def locator(self, selector):
        self.seen.append(selector)
        if selector == "th.month":
            return MonthHeader()
        if selector == "td.available:not(.off)":
            return MonthCells(self.cell)
        return type("EmptyCells", (), {"count": lambda self: 0})()


class CalendarPage:
    def __init__(self, calendar):
        self.calendar = calendar
        self.frames = [self]

    def locator(self, selector):
        if selector.endswith(".calendar.left"):
            return self.calendar
        return type("EmptyCells", (), {"count": lambda self: 0})()


class RangePage:
    def __init__(self):
        self.clicked = []
        self.applied = None
        self.label = "Sun 11/30/25 – Sun 11/29/26"
        self.keep_label = False
        self.frames = [self]

    def locator(self, selector):
        if selector == "#date-picker":
            return RangeSlot(self, "picker")
        if "fromto-daterange" in selector:
            return RangeSlot(self, "label")
        return RangeSlot(self, "popup") if False else type("Empty", (), {"count": lambda self: 0, "first": self})()

    def evaluate(self, script, arg):
        self.script = script
        self.applied = arg
        if not self.keep_label:
            self.label = "Mon 11/23/26 – Sun 11/29/26"
        return "ok"

    def get_by_role(self, role, name):
        del role, name
        return Slot(False)

    def get_by_label(self, name):
        del name
        return Slot(False)


class PayPeriodPage(RangePage):
    def __init__(self):
        super().__init__()
        self.used_shortcut = False

    def locator(self, selector):
        if 'data-range-key="This Pay Period"' in selector:
            return PayLink(self)
        return super().locator(selector)


class PayLink:
    def __init__(self, page):
        self.page = page

    def count(self):
        return 1

    @property
    def first(self):
        return self

    def click(self, timeout=None):
        del timeout
        self.page.used_shortcut = True
        self.page.label = "This Pay Period Mon 11/23/26 – Sun 11/29/26"


class ClosedPage:
    url = "https://id.clockshark.com/"

    def is_closed(self):
        return True

    def wait_for_timeout(self, ms):
        del ms


class ReportsTab:
    def __init__(self):
        self.clicked = []
        self.frames = [self]

    def get_by_role(self, role, name):
        if role == "tab" and name == "Reports":
            slot = Slot()

            def click():
                self.clicked.append("Reports")

            slot.click = click
            return slot
        return Slot(False)

    def locator(self, css):
        del css
        return Slot(False)


class EmptyLogin:
    def __init__(self, html):
        self.html = html
        self.frames = [ChildFrame()]
        self.frames[0].email.present = False
        self.screenshot_path = None

    def content(self):
        return self.html

    def screenshot(self, path, full_page=False):
        del full_page
        self.screenshot_path = path
        Path(path).write_bytes(b"png")


class NotesBox(Slot):
    def __init__(self):
        super().__init__(True)
        self.checked = False


class JobPage(FakePage):
    def __init__(self):
        super().__init__()
        self.notes = NotesBox()
        self.notes_checked = False

    def export_reports(self, email, password, code, start, end):
        self.calls.append((email, password, code, start, end))
        ensure_include_notes(self)
        self.notes_checked = self.notes.checked
        self.approved = False
        return {
            "job_text": JOB_TEXT,
            "timesheet_text": SHEET_TEXT,
            "job_pdf": b"%PDF-job",
            "timesheet_pdf": b"%PDF-sheet",
            "csv": "",
        }

    def get_by_label(self, name):
        if name == "Include Notes":
            return self.notes
        return Slot(False)


JOB_TEXT = """
Job Detail Report
Date Range: Monday, November 16, 2026 - Sunday, November 22, 2026
Sample Job
Date Employee Task In Start Break End Break Break Total Out Total
Tue
11/10/2026
McClary,
Cody
Hang
8:00 AM — — — 9:06 AM 1:00
Notes: 12 miles and piecework
"""
SHEET_TEXT = """
McClary, Cody
Customer:
Week Total Regular 2:00
Week Total Overtime 0:00
"""


def _restore_env(previous):
    if previous is None:
        os.environ.pop("NOBLE_MGR_HOME", None)
    else:
        os.environ["NOBLE_MGR_HOME"] = previous


if __name__ == "__main__":
    unittest.main()
