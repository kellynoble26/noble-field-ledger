"""Download one ClockShark CSV. Punches are not approved, edited, or paid.

The email, password, and optional security code stay in Windows Credential
Manager. They are not written to the repo, the config, or the run log.
"""

from __future__ import annotations

import getpass
import os
import re
import threading
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .clockshark import week_ending_sunday
from .config import AppConfig, data_dir
from .safety import blocked_google_drive
from .models import Need
from .state import Store

CREDENTIAL_TARGET = "NobleMgrChecks-ClockShark"
CODE_TARGET = "NobleMgrChecks-ClockShark-Code"
LOGIN_URL = "https://app.clockshark.com/Login"
_VIEWPORT = {"width": 1280, "height": 900}
_EDGE_ARGS = ["--disable-features=DownloadBubble,DownloadBubbleV2"]
_RUN_LIMIT_SECONDS = 8 * 60
_ACTION_TIMEOUT_MS = 15000


class ClockSharkError(Exception):
    """A failure message that does not contain the sign-in."""


class Secrets:
    def __init__(self, email: str, password: str, code: str = "") -> None:
        self.email = email
        self.password = password
        self.code = code


class MemorySecretStore:
    """Test double. The Windows store is used on the office PC."""

    def __init__(self) -> None:
        self._saved: Secrets | None = None

    def save(self, email: str, password: str, code: str) -> None:
        self._saved = Secrets(email, password, code)

    def load(self) -> Secrets:
        if self._saved is None:
            raise ClockSharkError(
                "ClockShark sign-in is not saved on this PC. Run clockshark-setup. Nothing was downloaded."
            )
        return self._saved


def export_path() -> Path:
    return data_dir() / "clockshark-week.csv"


def read_setup(read_line, read_secret) -> tuple[str, str, str]:
    email = read_line("ClockShark email: ").strip()
    password = read_secret("ClockShark password: ")
    code = read_secret("Security code if ClockShark asks for one. Press Enter if there is none: ").strip()
    if not email or not password:
        raise ClockSharkError("ClockShark email and password are required. Nothing was saved.")
    return email, password, code


def save_setup(store, read_line, read_secret) -> list[str]:
    email, password, code = read_setup(read_line, read_secret)
    store.save(email, password, code)
    return [
        "ClockShark sign-in was saved in Windows Credential Manager.",
        "The email, password, and security code were not printed.",
    ]


def prompt_and_save(store=None) -> list[str]:
    """Interactive setup. Kelly runs this herself on the office PC."""
    return save_setup(store or windows_store(), input, getpass.getpass)


def download_week(
    store,
    page,
    start: date,
    end: date,
    dest: Path,
    report_dir: Path | None = None,
) -> list[str]:
    """Sign in through the page object and save the reports. Does not approve time."""
    from .clockshark import job_detail_filename, timesheet_filename

    secrets = store.load()
    try:
        bundle = _fetch_reports(page, secrets, start, end)
    except ClockSharkError:
        raise
    except Exception as exc:
        raise ClockSharkError(
            "ClockShark export did not finish. Nothing was approved or edited. "
            "The sign-in was not written to the log."
        ) from exc
    _reject_secret(bundle, secrets)
    folder = dest.parent
    folder.mkdir(parents=True, exist_ok=True)
    lines = [
        f"ClockShark reports saved for {start.isoformat()} to {end.isoformat()}.",
        "No punch was approved or edited.",
        "The sign-in was not written to the log.",
    ]
    job_pdf = bundle.get("job_pdf") or b""
    sheet_pdf = bundle.get("timesheet_pdf") or b""
    pdf_folder = Path(report_dir) if report_dir is not None else folder
    pdf_folder.mkdir(parents=True, exist_ok=True)
    if job_pdf:
        job_name = bundle.get("job_name") or job_detail_filename(start, end, _now_for_name())
        filed = bundle.get("job_filed") or ""
        if not filed or not Path(filed).is_file():
            filed = str(_place_pdf(pdf_folder, job_name, job_pdf, bundle.get("job_source") or ""))
        lines.append(f"Job Detail PDF: {job_name}")
        lines.append(f"Job Detail filed: {filed}")
    if sheet_pdf:
        sheet_name = bundle.get("timesheet_name") or timesheet_filename(start, end, _now_for_name())
        filed = bundle.get("timesheet_filed") or ""
        if not filed or not Path(filed).is_file():
            filed = str(_place_pdf(pdf_folder, sheet_name, sheet_pdf, bundle.get("timesheet_source") or ""))
        lines.append(f"Timesheet PDF: {sheet_name}")
        lines.append(f"Timesheet filed: {filed}")
    warning = str(bundle.get("warning") or "").strip()
    if warning:
        lines.append(f"Warning: {warning}")
    csv_text = bundle.get("csv") or ""
    if csv_text:
        dest.write_text(csv_text, encoding="utf-8")
        lines.append("CSV export saved as an extra parse file.")
    if not bundle.get("job_text") and not job_pdf and not csv_text:
        raise ClockSharkError(
            "The Job Detail report was not downloaded. Include Notes was not confirmed. "
            "Nothing was approved or edited."
        )
    download_week.last_bundle = bundle
    return lines


def run_download(config: AppConfig, store: Store, now, *, live: bool, page=None, secrets=None, debug: bool = False, headed: bool = False) -> list[str]:
    start, end = week_ending_sunday(now.date())
    if not live:
        return [
            f"Would download the Job Detail PDF and the Timesheet PDF for {start.isoformat()} to {end.isoformat()}.",
            "Include Notes would be checked on Job Details. No punch would be approved or edited. ClockShark was not opened.",
        ]
    holder = secrets if secrets is not None else windows_store()
    refusal = blocked_google_drive(config.clockshark_report_dir) if live else None
    if refusal:
        _need(store, now, refusal)
        return [refusal]
    report_dir = _office_report_dir(config) if live else None
    browser = page if page is not None else PlaywrightExport(debug=debug, headed=headed, report_dir=report_dir)
    try:
        lines = download_week(holder, browser, start, end, export_path(), report_dir=report_dir)
    except ClockSharkError as exc:
        download_week.last_bundle = {}
        _need(store, now, str(exc))
        return [str(exc)]
    run_download.last_bundle = getattr(download_week, "last_bundle", None) or getattr(browser, "last_bundle", None) or {}
    return lines


def run_sunday(config: AppConfig, store: Store, now, *, live: bool, page=None, secrets=None, debug: bool = False, headed: bool = False, **report_kwargs) -> list[str]:
    """Download the week that ends on the most recent Sunday, then build that report."""
    from .clockshark import run_clockshark

    start, end = week_ending_sunday(now.date())
    lines = run_download(config, store, now, live=live, page=page, secrets=secrets, debug=debug, headed=headed)
    if not live:
        lines.append(
            f"Would build the Sunday report for {start.isoformat()} to {end.isoformat()} "
            f"at {config.clockshark_sunday_time} Arizona."
        )
        lines.append("The OneDrive workbook would not be replaced.")
        return lines
    bundle = _sunday_bundle(page)
    return _build_sunday_workbook(config, store, now, lines, bundle, live=live, **report_kwargs)


def _sunday_bundle(page) -> dict:
    """The download keeps the PDFs. The CLI does not pass that browser object back."""
    if page is not None and getattr(page, "last_bundle", None):
        return page.last_bundle
    return getattr(run_download, "last_bundle", None) or {}


def _pdf_bytes(bundle: dict, key: str, filed_key: str) -> bytes:
    raw = bundle.get(key) or b""
    if raw:
        return raw
    filed = str(bundle.get(filed_key) or "")
    if filed and Path(filed).is_file():
        try:
            return Path(filed).read_bytes()
        except OSError:
            return b""
    return b""


def _text_of(bundle: dict, text_key: str, pdf_key: str, filed_key: str) -> str:
    text = str(bundle.get(text_key) or "").strip()
    if text:
        return text
    raw = _pdf_bytes(bundle, pdf_key, filed_key)
    if not raw:
        return ""
    try:
        return _pdf_text(raw)
    except ClockSharkError:
        return ""


def _build_sunday_workbook(config, store, now, lines: list[str], bundle: dict, *, live: bool, **report_kwargs) -> list[str]:
    """Build the workbook from the Job Detail PDF. The Timesheet PDF is only the cross-check."""
    from .clockshark import compare_raw_totals, parse_job_detail, parse_timesheet_totals, run_clockshark

    start, end = week_ending_sunday(now.date())
    job_saved = any(line.startswith("Job Detail PDF:") for line in lines) or bool(bundle.get("job_filed"))
    failed = any(
        "did not" in line or "not saved" in line or "Nothing was downloaded" in line or "was not downloaded" in line
        for line in lines
        if not line.startswith("Warning:")
    )
    if failed and not job_saved:
        lines.append("The Sunday workbook was not built because the Job Detail report was not saved.")
        return lines
    job_text = _text_of(bundle, "job_text", "job_pdf", "job_filed")
    sheet_text = _text_of(bundle, "timesheet_text", "timesheet_pdf", "timesheet_filed")
    saved_csv = str(bundle.get("csv") or "").strip()
    if not job_text and saved_csv:
        report_kwargs = dict(report_kwargs)
        report_kwargs["csv_text"] = saved_csv
        lines.extend(
            run_clockshark(
                config,
                store,
                now,
                live=live,
                mode="sunday",
                week=(start, end),
                **report_kwargs,
            )
        )
        lines.append("Workbook built from the saved time entries.")
        return lines
    if not job_text:
        if job_saved:
            lines.append(
                "The Job Detail PDF was filed, but its text could not be read, so the workbook was not built."
            )
        else:
            lines.append("The Sunday workbook was not built because the Job Detail report was not saved.")
        return lines
    job_rows = parse_job_detail(job_text)
    if not job_rows:
        lines.append("The Job Detail report had no shifts. The workbook was not built. Nothing was approved.")
        return lines
    report_kwargs = dict(report_kwargs)
    report_kwargs["csv_text"] = _rows_to_csv(job_rows)
    if sheet_text:
        for note in compare_raw_totals(job_rows, parse_timesheet_totals(sheet_text)):
            _need(store, now, note)
            lines.append(note)
    else:
        note = "The Timesheet cross-check is missing. The workbook was built from the Job Detail report alone."
        _need(store, now, note)
        lines.append(note)
    lines.extend(
        run_clockshark(
            config,
            store,
            now,
            live=live,
            mode="sunday",
            week=(start, end),
            **report_kwargs,
        )
    )
    lines.append("Workbook built from the Job Detail PDF.")
    lines.extend(_field_review(config, store, now, job_text, sheet_text, start, end, live, report_kwargs.get("output_dir")))
    return lines


def _field_review(config, store, now, job_text: str, sheet_text: str, start: date, end: date, live: bool, output_dir) -> list[str]:
    from .field_ledger import load_payroll, review_lines, write_field_review

    if output_dir:
        base = Path(output_dir)
    elif live and os.name == "nt":
        base = Path(config.clockshark_report_dir)
    else:
        base = data_dir() / "clockshark-preview"
    refusal = blocked_google_drive(base)
    if refusal:
        _need(store, now, refusal)
        return [refusal]
    folder = base / "Field Ledger"
    try:
        _path, stats = write_field_review(folder, job_text, sheet_text, load_payroll(), start, end, now)
    except Exception as exc:
        note = f"The Field Ledger test review was not written ({type(exc).__name__}). The pay files were not changed."
        _need(store, now, note)
        return [note]
    for name in stats["missing"]:
        _need(store, now, f"No hourly rate is on file for {name}. Pay was left blank.")
    for index, note in enumerate(stats.get("needs_review") or [], start=1):
        store.upsert_need(
            Need(
                noticed_at=now,
                mailbox="gc",
                sender="Noble Mgr Checks",
                subject="Field Ledger test review",
                message_date=now,
                needed=note,
                reason="field-ledger-review",
                message_id=f"field-ledger-review-{index}",
            )
        )
    if stats["missing"] or stats.get("needs_review"):
        from .needs import publish

        publish(config, store, now)
    lines = review_lines(stats)
    if live and stats.get("published"):
        from .ledger_publish import publish_week

        lines.extend(
            publish_week(
                folder,
                stats.get("html") or "",
                start,
                end,
                now,
                reconciled=True,
                page=Path(stats["path"]),
                store=None,
                live=live,
            )
        )
    elif live:
        lines.append("Field Ledger week was not published. The review stayed a review. Nobody was paid.")
    return lines


def _fetch_reports(page, secrets: Secrets, start: date, end: date) -> dict:
    if hasattr(page, "export_reports"):
        bundle = page.export_reports(secrets.email, secrets.password, secrets.code, start, end)
    else:
        bundle = {"csv": page.export_week(secrets.email, secrets.password, secrets.code, start, end)}
    page.last_bundle = bundle
    return bundle


def _reject_secret(bundle: dict, secrets: Secrets) -> None:
    blob = "\n".join(
        str(bundle.get(key) or "")
        for key in ("csv", "job_text", "timesheet_text")
    )
    if secrets.password and secrets.password in blob:
        raise ClockSharkError("The export was refused because it contained the sign-in. Nothing was saved.")


def _timesheet_warning(trace, secrets: Secrets, page, exc: Exception) -> str:
    """Keep the Job Detail file when the Timesheet step fails. Log the miss as a warning."""
    message = sanitize_text(f"{type(exc).__name__}: {exc}", secrets)
    if trace is not None:
        trace.lines.append(f"Warning: Timesheet cross-check was skipped. {message}")
        try:
            trace._capture(getattr(trace, "page", None) or page, "timesheet-warning")
        except Exception:
            pass
    return f"Timesheet cross-check was skipped. {message}"


def _now_for_name() -> datetime:
    return datetime.now(ZoneInfo("America/Phoenix"))


def _file_clockshark_pdf(folder: Path | None, name: str, content: bytes, source: str) -> str:
    """Copy one finished PDF into the report folder before the next browser step."""
    if not content or folder is None:
        return ""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        return str(_place_pdf(folder, name, content, source))
    except OSError:
        return ""


def _latest_saved(context) -> str:
    paths = list(getattr(context, "_noble_saved_paths", []) or [])
    return paths[-1] if paths else ""


def _place_pdf(folder: Path, name: str, content: bytes, source: str) -> Path:
    """Put the PDF in a new report file. An existing file is left closed."""
    from .clockshark import claim_new_file

    target = claim_new_file(folder / name)
    with target.open("r+b") as handle:
        handle.write(content)
    source_path = Path(source) if source else None
    if source_path is not None and source_path.is_file():
        try:
            if source_path.resolve() != target.resolve():
                source_path.unlink()
        except OSError:
            pass
    return target


def _office_report_dir(config: AppConfig) -> Path | None:
    """OneDrive report folder on the office PC. Tests on this machine keep the local folder."""
    if os.environ.get("NOBLE_MGR_HOME"):
        return None
    folder = Path(config.clockshark_report_dir)
    if blocked_google_drive(folder):
        return None
    if os.name != "nt":
        return None
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _pdf_text(content: bytes) -> str:
    if not content:
        return ""
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ClockSharkError("The PDF reader is not installed, so the Job Detail report was not read.") from exc
    import io

    reader = PdfReader(io.BytesIO(content))
    return "\n".join((page.extract_text() or "") for page in reader.pages)


def _rows_to_csv(rows: list[dict]) -> str:
    import csv
    import io

    fields = [
        "EmployeeFName",
        "EmployeeLName",
        "Customer: Job",
        "Task",
        "Start",
        "End",
        "MinutesBreak",
        "MinutesTotal",
        "Notes",
        "GPS",
    ]
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


class StepLog:
    """Numbered screenshots. Failure shots are always saved. Step shots need --debug."""

    def __init__(self, secrets: Secrets, debug: bool) -> None:
        self.secrets = secrets
        self.debug = debug
        self.lines: list[str] = []
        self.count = 0
        self.page = None
        stamp = datetime.now(ZoneInfo("America/Phoenix")).strftime("%Y%m%d-%H%M%S")
        self.folder = data_dir() / "logs" / f"clockshark-debug-{stamp}"

    def step(self, page, name: str) -> None:
        self.count += 1
        self.lines.append(f"Step {self.count}: {name}")
        if self.debug:
            self._capture(page, f"{self.count:02d}-{_slug(name)}")

    def fail(self, page, exc: Exception) -> str:
        detail = sanitize_text(f"{type(exc).__name__}: {exc}", self.secrets)
        self.lines.append(f"Failed: {detail}")
        branch = _download_branch(page)
        if branch:
            self.lines.append(f"Download branch: {branch}")
        urls = _context_page_urls(page)
        if urls:
            self.lines.append("Open pages: " + " | ".join(urls))
        seen = _pages_seen(page)
        if seen:
            self.lines.append("Page URLs seen: " + " | ".join(seen))
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "failure-pages.txt").write_text("\n".join(self.lines), encoding="utf-8")
        self._capture(page, "failure")
        return "\n".join(self.lines + [f"Screenshot folder: {self.folder}"])

    def _capture(self, page, label: str) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        for frame in _frames(page):
            if hasattr(frame, "evaluate"):
                try:
                    frame.evaluate("() => document.querySelectorAll('input').forEach(el => { el.value = ''; })")
                except Exception:
                    pass
        html = ""
        if hasattr(page, "content"):
            try:
                html = page.content() or ""
            except Exception:
                html = ""
        (self.folder / f"{label}.html").write_text(redact_page(html, self.secrets), encoding="utf-8")
        if hasattr(page, "screenshot"):
            try:
                _screenshot(page, str(self.folder / f"{label}.png"))
            except Exception:
                pass


def _mark(page, name: str) -> None:
    trace = getattr(page, "_noble_trace", None)
    if trace is not None:
        trace.step(page, name)


def _slug(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower()
    return cleaned or "step"


def sanitize_text(text: str, secrets: Secrets) -> str:
    return redact_page(text, secrets)


class PlaywrightExport:
    """Drive the ClockShark web page the way a person would. No approval clicks."""

    def __init__(self, debug: bool = False, headed: bool = False, report_dir: Path | None = None) -> None:
        self.debug = debug
        self.headed = headed
        self.report_dir = Path(report_dir) if report_dir else None

    def export_week(self, email: str, password: str, code: str, start: date, end: date) -> str:
        return self.export_reports(email, password, code, start, end).get("csv") or ""

    def export_reports(self, email: str, password: str, code: str, start: date, end: date) -> dict:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise ClockSharkError(
                "The browser package is not installed on this PC. The ClockShark export was not downloaded."
            ) from exc
        secrets = Secrets(email, password, code)
        with sync_playwright() as playwright:
            browser = _launch(playwright, headed=self.headed)
            context = browser.new_context(viewport=_VIEWPORT, accept_downloads=True)
            _set_context_timeouts(context)
            watchdog = _arm_watchdog(None, seconds=_RUN_LIMIT_SECONDS)
            try:
                page = context.new_page()
                trace = StepLog(secrets, debug=self.debug)
                context._noble_pdf = _PdfCatcher()
                _bind(page, context, trace)
                _remember_page(context, page)
                _listen_pdf(page, context._noble_pdf)

                def _adopt(new):
                    if _is_browser_page(new):
                        _remember_page(context, new)
                        return
                    new._noble_context = context
                    new._noble_trace = trace
                    _set_viewport(new)
                    _remember_page(context, new)
                    _listen_pdf(new, context._noble_pdf)
                    if getattr(context, "_noble_main", None) is None:
                        trace.page = new

                context.on("page", _adopt)
                watchdog = _arm_watchdog(trace, seconds=_RUN_LIMIT_SECONDS, previous=watchdog)
                from .clockshark import job_detail_filename, timesheet_filename

                stamp = _now_for_name()
                held = {
                    "job_pdf": b"",
                    "job_name": "",
                    "job_source": "",
                    "job_filed": "",
                    "timesheet_pdf": b"",
                    "timesheet_name": "",
                    "timesheet_source": "",
                    "timesheet_filed": "",
                    "csv": "",
                    "warning": "",
                }
                try:
                    _goto(page, LOGIN_URL)
                    _wait_settled(page)
                    sign_into_clockshark(page, email, password, code)
                    page = wait_for_dashboard(page)
                    trace.step(page, "after login")
                    _suggested, job_pdf = _download_job_detail(page, start, end)
                    held["job_pdf"] = job_pdf
                    held["job_name"] = job_detail_filename(start, end, stamp)
                    held["job_source"] = _latest_saved(context)
                    held["job_filed"] = _file_clockshark_pdf(
                        self.report_dir, held["job_name"], job_pdf, held["job_source"]
                    )
                    trace.step(page, "Job Detail filed")
                    page = _return_to_main(page)
                    saved_before = len(list(getattr(context, "_noble_saved_paths", []) or []))
                    try:
                        _suggested, sheet_pdf = _download_timesheet(page, start, end)
                        held["timesheet_pdf"] = sheet_pdf
                        held["timesheet_name"] = timesheet_filename(start, end, stamp)
                        saved_after = list(getattr(context, "_noble_saved_paths", []) or [])
                        held["timesheet_source"] = saved_after[-1] if len(saved_after) > saved_before else ""
                        held["timesheet_filed"] = _file_clockshark_pdf(
                            self.report_dir, held["timesheet_name"], sheet_pdf, held["timesheet_source"]
                        )
                        trace.step(page, "Timesheet filed")
                    except Exception as exc:
                        held["warning"] = _timesheet_warning(trace, secrets, page, exc)
                    page = _return_to_main(page)
                except Exception as exc:
                    if held["job_pdf"]:
                        held["warning"] = _timesheet_warning(trace, secrets, page, exc)
                    else:
                        detail = trace.fail(trace.page or page, exc)
                        raise ClockSharkError(detail) from None
                return held
            finally:
                if _close_playwright(context, browser) and watchdog is not None:
                    watchdog.cancel()


def windows_store():
    if os.name != "nt":
        raise ClockSharkError("Windows Credential Manager is only available on the office PC.")
    return WindowsSecretStore()


class WindowsSecretStore:
    def save(self, email: str, password: str, code: str) -> None:
        _cred_write(CREDENTIAL_TARGET, email, password)
        if code:
            _cred_write(CODE_TARGET, "code", code)
        else:
            _cred_delete(CODE_TARGET)

    def load(self) -> Secrets:
        email, password = _cred_read(CREDENTIAL_TARGET)
        if not email or not password:
            raise ClockSharkError(
                "ClockShark sign-in is not saved on this PC. Run clockshark-setup. Nothing was downloaded."
            )
        try:
            _label, code = _cred_read(CODE_TARGET)
        except ClockSharkError:
            code = ""
        return Secrets(email, password, code)


def _launch(playwright, headed: bool = False):
    headless = not headed
    try:
        return playwright.chromium.launch(channel="msedge", headless=headless, args=list(_EDGE_ARGS))
    except Exception:
        try:
            return playwright.chromium.launch(headless=headless)
        except Exception as exc:
            raise ClockSharkError(
                "Microsoft Edge could not open ClockShark. The export was not downloaded and nothing was approved."
            ) from exc


def _set_context_timeouts(context) -> None:
    for name, value in (("set_default_timeout", _ACTION_TIMEOUT_MS), ("set_default_navigation_timeout", 30000)):
        setter = getattr(context, name, None)
        if callable(setter):
            try:
                setter(value)
            except Exception:
                pass


def _arm_watchdog(trace, seconds: int = _RUN_LIMIT_SECONDS, exit_fn=os._exit, previous=None):
    """Stop a stuck browser run. The timer thread can exit even if Playwright is blocked."""
    if previous is not None:
        previous.cancel()

    def expire():
        killer = threading.Timer(15, lambda: exit_fn(1))
        killer.daemon = True
        killer.start()
        message = "ClockShark run exceeded 8 minutes and was stopped. Nothing was approved or edited."
        try:
            folder = data_dir() / "logs"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "clockshark-watchdog.log").write_text(message + "\n", encoding="utf-8")
        except Exception:
            pass
        try:
            page = getattr(trace, "page", None) if trace is not None else None
            if trace is not None and hasattr(trace, "fail"):
                trace.fail(page, TimeoutError(message))
        except Exception:
            pass
        exit_fn(1)

    timer = threading.Timer(seconds, expire)
    timer.daemon = True
    timer.start()
    return timer


def _close_playwright(context, browser) -> bool:
    """Close the browser without waiting forever. Returns when the close finished."""
    done = threading.Event()

    def close() -> None:
        try:
            for item in (context, browser):
                closer = getattr(item, "close", None)
                if not callable(closer):
                    continue
                try:
                    closer()
                except Exception:
                    pass
        finally:
            done.set()

    threading.Thread(target=close, daemon=True).start()
    return done.wait(20)


def _goto(page, url: str) -> None:
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
    except TypeError:
        page.goto(url, wait_until="domcontentloaded")


def _screenshot(page, path: str) -> None:
    if page is None or not hasattr(page, "screenshot") or _is_browser_page(page):
        return
    try:
        page.screenshot(path=path, full_page=True, timeout=10000)
    except TypeError:
        try:
            page.screenshot(path=path, full_page=True)
        except Exception:
            return
    except Exception:
        return


def _click(target) -> None:
    node = target.first if hasattr(target, "first") else target
    try:
        node.click(timeout=_ACTION_TIMEOUT_MS)
    except TypeError:
        node.click()


def sign_into_clockshark(page, email: str, password: str, code: str) -> None:
    """Wait for app.clockshark.com or id.clockshark.com, including a Continue step and iframes."""
    _wait_settled(page)
    email_box = _find_in_frames(page, ("Email", "E-mail", "Username", "User name"), "input[type='email'], input[name*='user' i], input[name*='email' i], input[id*='user' i]")
    password_box = _find_in_frames(page, ("Password",), "input[type='password']")
    if email_box is None and password_box is None:
        raise ClockSharkError(
            "The ClockShark sign-in page did not show an email or username field. Nothing was downloaded."
        )
    if email_box is not None and password_box is None:
        email_box.fill(email)
        if not _click_named(page, ("Continue", "Next")):
            raise ClockSharkError("ClockShark did not offer a Continue step after the email. Nothing was downloaded.")
        _wait_settled(page)
        password_box = _find_in_frames(page, ("Password",), "input[type='password']")
    elif email_box is not None:
        email_box.fill(email)
    if password_box is None:
        raise ClockSharkError("The ClockShark sign-in page did not show a password field. Nothing was downloaded.")
    password_box.fill(password)
    code_box = _find_in_frames(page, ("Code", "Verification code", "Security code"), "input[name*='code' i]")
    if code_box is not None:
        if not code:
            raise ClockSharkError(
                "ClockShark asked for a security code. Run clockshark-setup again and enter it. "
                "Nothing was downloaded or approved."
            )
        code_box.fill(code)
    if not _click_named(page, ("Log In", "Sign In", "Sign in", "Login", "Continue")):
        raise ClockSharkError("The ClockShark sign-in page did not show a Log In button. Nothing was downloaded.")


def _frames(page):
    frames = getattr(page, "frames", None)
    if frames:
        return list(frames)
    return [page]


def _find_in_frames(page, labels: tuple[str, ...], css: str):
    for frame in _frames(page):
        for label in labels:
            found = _count_first(frame.get_by_label(label))
            if found is not None:
                return found
        if hasattr(frame, "locator"):
            found = _count_first(frame.locator(css))
            if found is not None:
                return found
    return None


def _count_first(locator):
    if locator is None or locator.count() == 0:
        return None
    return locator.first if hasattr(locator, "first") else locator


def _click_named(page, names: tuple[str, ...]) -> bool:
    roles = ("tab", "link", "button", "menuitem")
    for frame in _frames(page):
        for name in names:
            pattern = re.compile(rf"^\s*{re.escape(name)}\s*$", re.I)
            for role in roles:
                for candidate in (name, pattern):
                    locator = _role(frame, role, candidate)
                    if locator is None:
                        continue
                    _click(locator)
                    return True
            if _click_nav_text(frame, pattern):
                return True
    return False


def _role(frame, role: str, name):
    try:
        locator = frame.get_by_role(role, name=name)
    except TypeError:
        return None
    except Exception:
        return None
    try:
        if locator is None or locator.count() == 0:
            return None
    except Exception:
        return None
    return locator


def _click_nav_text(frame, pattern: re.Pattern) -> bool:
    if not hasattr(frame, "locator"):
        return False
    locator = frame.locator("nav a, nav button, header a, header button, [role='navigation'] a, [role='navigation'] button, [role='tab']")
    if not hasattr(locator, "filter"):
        return False
    match = locator.filter(has_text=pattern)
    if match.count() == 0:
        return False
    _click(match)
    return True


def _wait_for_menu(page, attempts: int = 20) -> None:
    """The top menu is a late SPA render. Poll until Reports is present."""
    for _ in range(attempts):
        if _clickable(page, "Reports"):
            return
        if not hasattr(page, "wait_for_timeout"):
            return
        page.wait_for_timeout(500)


def _clickable(page, name: str) -> bool:
    pattern = re.compile(rf"^\s*{re.escape(name)}\s*$", re.I)
    for frame in _frames(page):
        for role in ("tab", "link", "button", "menuitem"):
            if _role(frame, role, name) is not None or _role(frame, role, pattern) is not None:
                return True
            if hasattr(frame, "locator"):
                locator = frame.locator("nav a, nav button, header a, header button, [role='tab']")
                if hasattr(locator, "filter") and locator.filter(has_text=pattern).count():
                    return True
    return False


def open_reports(page):
    """Click the REPORTS tab in the top bar. Returns the main page, or None.

    Does not open a guessed reports address. Those addresses have come back as a 404.
    """
    page = _live(page)
    _wait_for_menu(page)
    page = _live(page)
    if _click_named(page, ("Reports",)):
        _wait_settled(page)
        page = _live(page)
        _mark(page, "Reports tab")
        return page
    return None


def wait_for_dashboard(page):
    """After Log In, ClockShark redirects to /App/ and may replace the page."""
    for _ in range(40):
        page = _live(page)
        if "/App/" in _url(page):
            _wait_settled(page)
            page = _live(page)
            _pin_main(page)
            return page
        if not hasattr(page, "wait_for_timeout"):
            break
        try:
            page.wait_for_timeout(500)
        except Exception:
            page = _live(page)
    page = _live(page)
    if "/App/" in _url(page) or _clickable(page, "Reports"):
        _pin_main(page)
        return page
    raise ClockSharkError("ClockShark did not finish opening the dashboard. Nothing was approved or edited.")


def _bind(page, context, trace) -> None:
    page._noble_context = context
    page._noble_trace = trace
    _set_viewport(page)
    if getattr(context, "_noble_main", None) is None and trace is not None:
        trace.page = page


def _pin_main(page) -> None:
    """Remember the dashboard window. Later popups must not replace it."""
    context = getattr(page, "_noble_context", None)
    if context is not None and page is not None and not _is_closed(page):
        context._noble_main = page
    trace = getattr(page, "_noble_trace", None)
    if trace is not None:
        trace.page = page
    _set_viewport(page)
    _remember_page(context, page)


def _is_browser_page(page) -> bool:
    """Browser UI such as the Edge Downloads flyout. Never wait on it or close it."""
    url = _url(page).strip().lower()
    if not url or url.startswith(("http://", "https://")):
        return False
    return url.startswith(("edge://", "chrome://", "about:", "devtools"))


def _set_viewport(page) -> None:
    if page is None or _is_browser_page(page) or not hasattr(page, "set_viewport_size"):
        return
    try:
        page.set_viewport_size(_VIEWPORT)
    except Exception:
        pass


def _remember_page(context, page) -> None:
    if context is None or page is None:
        return
    seen = getattr(context, "_noble_page_log", None)
    if seen is None:
        seen = []
        context._noble_page_log = seen
    url = _url(page) or "(no url)"
    if not seen or seen[-1] != url:
        seen.append(url)


def _download_branch(page) -> str:
    context = getattr(page, "_noble_context", None) if page is not None else None
    branch = getattr(context, "_noble_download_branch", "") if context is not None else ""
    if branch:
        return str(branch)
    return str(getattr(page, "_noble_download_branch", "") or "")


def _context_page_urls(page) -> list[str]:
    context = getattr(page, "_noble_context", None) if page is not None else None
    pages = list(getattr(context, "pages", []) or []) if context is not None else []
    if not pages and page is not None:
        pages = [page]
    return [f"{index} {_url(item) or '(no url)'}" for index, item in enumerate(pages)]


def _pages_seen(page) -> list[str]:
    context = getattr(page, "_noble_context", None) if page is not None else None
    return [str(item) for item in (getattr(context, "_noble_page_log", None) or [])]


def _note_branch(page, branch: str) -> None:
    try:
        page._noble_download_branch = branch
    except Exception:
        pass
    context = getattr(page, "_noble_context", None)
    if context is not None:
        context._noble_download_branch = branch
    _mark(page, f"download branch {branch}")


def _return_to_main(page):
    """Close extra tabs and use the original dashboard window."""
    context = getattr(page, "_noble_context", None) if page is not None else None
    main = getattr(context, "_noble_main", None) if context is not None else None
    if main is None or _is_closed(main):
        main = page if page is not None and not _is_closed(page) else _live(page)
    if context is not None:
        for extra in list(getattr(context, "pages", []) or []):
            if extra is main or _is_closed(extra) or _is_browser_page(extra):
                continue
            _close_quietly(extra)
    trace = None
    if main is not None:
        trace = getattr(main, "_noble_trace", None)
    if trace is None and page is not None:
        trace = getattr(page, "_noble_trace", None)
    if main is not None and trace is not None:
        main._noble_trace = trace
        trace.page = main
    if main is not None and context is not None:
        main._noble_context = context
        context._noble_main = main
    _set_viewport(main)
    return main


def _close_quietly(page) -> None:
    if page is None or _is_browser_page(page):
        return
    context = getattr(page, "_noble_context", None)
    _remember_page(context, page)
    trace = getattr(page, "_noble_trace", None)
    main = getattr(context, "_noble_main", None) if context is not None else None
    if trace is not None and page is not main and hasattr(trace, "_capture"):
        try:
            trace._capture(page, "extra-tab")
        except Exception:
            pass
    closer = getattr(page, "close", None)
    if not callable(closer):
        return
    try:
        closer(timeout=5000)
    except TypeError:
        try:
            closer()
        except Exception:
            pass
    except Exception:
        pass


def _is_closed(page) -> bool:
    closed = getattr(page, "is_closed", None)
    if not callable(closed):
        return False
    try:
        return bool(closed())
    except Exception:
        return True


def _url(page) -> str:
    try:
        return str(getattr(page, "url", "") or "")
    except Exception:
        return ""


def _live(page):
    """Stay on the pinned dashboard window. Before that, replace a closed login page."""
    context = getattr(page, "_noble_context", None) if page is not None else None
    main = getattr(context, "_noble_main", None) if context is not None else None
    if main is not None and not _is_closed(main):
        return main
    if page is not None and not _is_closed(page):
        return page
    trace = getattr(page, "_noble_trace", None) if page is not None else None
    if context is None:
        return page
    try:
        open_pages = [item for item in context.pages if not _is_closed(item) and not _is_browser_page(item)]
    except Exception:
        return page
    if not open_pages:
        return page
    fresh = open_pages[-1]
    if trace is not None:
        _bind(fresh, context, trace)
    else:
        fresh._noble_context = context
        _set_viewport(fresh)
    return fresh


def _wait_settled(page) -> None:
    if hasattr(page, "wait_for_load_state"):
        try:
            page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            try:
                page.wait_for_load_state("domcontentloaded", timeout=15000)
            except Exception:
                return


def _save_login_failure(page, secrets: Secrets, kind: str = "login") -> None:
    """Save the page that failed. Typed secrets are cleared first."""
    for frame in _frames(page):
        if hasattr(frame, "evaluate"):
            try:
                frame.evaluate("() => document.querySelectorAll('input').forEach(el => { el.value = ''; })")
            except Exception:
                pass
    html = ""
    if hasattr(page, "content"):
        try:
            html = page.content() or ""
        except Exception:
            html = ""
    html = redact_page(html, secrets)
    folder = data_dir() / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(ZoneInfo("America/Phoenix")).strftime("%Y%m%d-%H%M%S")
    html_path = folder / f"clockshark-{kind}-{stamp}.html"
    html_path.write_text(html, encoding="utf-8")
    if hasattr(page, "screenshot"):
        try:
            _screenshot(page, str(folder / f"clockshark-{kind}-{stamp}.png"))
        except Exception:
            pass


def redact_page(html: str, secrets: Secrets) -> str:
    cleaned = html
    for secret in (secrets.password, secrets.code, secrets.email):
        if secret:
            cleaned = cleaned.replace(secret, "[redacted]")
    cleaned = re.sub(r'(type="password"[^>]*value=")[^"]*"', r'\1"', cleaned, flags=re.I)
    return cleaned


_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def range_text_matches(text: str, start: date, end: date) -> bool:
    """True when the picker label shows this Monday and Sunday.

    ClockShark may print 12/07/26 or 12/7/26. Both are the same day.
    """
    folded = text.replace("–", "-").replace("—", "-").replace("−", "-")
    folded = re.sub(r"\s+", " ", folded).strip().lower()
    shown = _dates_in_label(folded)
    return (
        _WEEKDAYS[start.weekday()].lower() in folded
        and _WEEKDAYS[end.weekday()].lower() in folded
        and start in shown
        and end in shown
    )


def _dates_in_label(text: str) -> set[date]:
    found: set[date] = set()
    for match in re.finditer(r"\b(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})\b", text or ""):
        year = int(match.group(3))
        if year < 100:
            year += 2000
        try:
            found.add(date(year, int(match.group(1)), int(match.group(2))))
        except ValueError:
            continue
    return found


def clockshark_run_failed(lines: list[str]) -> bool:
    """True when a live ClockShark run did not finish. A dry run is not a failure."""
    text = "\n".join(lines)
    if "Would download" in text or "Would build the Sunday report" in text:
        return False
    if any(line.startswith("Job Detail PDF:") for line in lines) and (
        "Workbook built" in text or "Nobody was paid" in text
    ):
        return False
    markers = (
        "nothing was downloaded",
        "was not downloaded",
        "was not saved",
        "workbook was not built",
        "sign-in is not saved",
        "export did not finish",
        "did not finish opening",
        "date range showed",
    )
    folded = text.casefold()
    return any(marker in folded for marker in markers)


def _set_range(page, start: date, end: date) -> None:
    """Set the Monday-Sunday week. The 365-day shortcut and its disabled inputs are not used."""
    page = _live(page)
    _mark(page, "date range")
    if not _range_shows(page, start, end):
        if not _try_named_ranges(page, start, end) and not _set_range_with_jquery(page, start, end):
            _pick_calendar_range(page, start, end)
    _require_week(page, start, end)
    _mark(page, "date range verified")
    _close_picker(page)
    _require_week(page, start, end)
    _mark(page, "date range still verified")


_PAY_PERIODS = ("This Pay Period", "Last Pay Period", "Prior Pay Period")


def _try_named_ranges(page, start: date, end: date) -> bool:
    """Use This Pay Period or Last Pay Period when that label is the target Monday-Sunday."""
    if not _open_visible_picker(page):
        return False
    _mark(page, "date picker open")
    for key in _PAY_PERIODS:
        item = _locator(page, f'.daterangepicker li[data-range-key="{key}"]')
        if item is None:
            continue
        try:
            _click(item)
        except Exception:
            continue
        _settle_range(page)
        _mark(page, f"range {key}")
        if _range_shows(page, start, end):
            return True
    return False


def _open_visible_picker(page) -> bool:
    if hasattr(page, "evaluate"):
        try:
            opened = page.evaluate(
                """() => {
                  const nodes = [...document.querySelectorAll('#date-picker, .fromto-datepicker, .datepicker, .fromto-daterange')];
                  const visible = nodes.find((el) => {
                    const rect = el.getBoundingClientRect();
                    return rect.width > 0 && rect.height > 0;
                  });
                  const target = visible || nodes[0];
                  if (!target) return false;
                  target.click();
                  return true;
                }"""
            )
            if opened:
                return True
        except Exception:
            pass
    opener = _locator(page, "#date-picker") or _locator(page, ".fromto-datepicker, .fromto-daterange")
    if opener is None:
        return False
    try:
        _click(opener)
    except Exception:
        return False
    return True


def _settle_range(page) -> None:
    if not hasattr(page, "wait_for_timeout"):
        return
    try:
        page.wait_for_timeout(300)
    except Exception:
        return


def _require_week(page, start: date, end: date) -> None:
    shown = _range_label(page)
    if range_text_matches(shown, start, end):
        return
    raise ClockSharkError(
        f"The date range showed {shown or 'nothing'} instead of "
        f"{_WEEKDAYS[start.weekday()]} {start:%m/%d/%y} – {_WEEKDAYS[end.weekday()]} {end:%m/%d/%y}. "
        "Nothing was downloaded and nothing was approved."
    )


def _close_picker(page) -> None:
    """The open picker covers Include Notes. Done is the blue button beside From and To."""
    page = _live(page)
    if not _picker_visible(page):
        return
    if _click_named(page, ("Done",)):
        _mark(page, "Done clicked")
    elif hasattr(page, "evaluate"):
        page.evaluate(
            """() => {
              const $ = window.jQuery || window.$;
              const nodes = [...document.querySelectorAll('#date-picker, .fromto-datepicker, .datepicker')];
              let hid = false;
              if ($) {
                for (const el of nodes) {
                  const picker = $(el).data('daterangepicker');
                  if (picker && typeof picker.hide === 'function') {
                    picker.hide();
                    hid = true;
                  }
                }
              }
              if (!hid) document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
            }"""
        )
        _mark(page, "date picker hidden")
    _wait_picker_hidden(page)
    if _picker_visible(page):
        raise ClockSharkError(
            "The date picker stayed open and would block Include Notes. Nothing was downloaded and nothing was approved."
        )
    _mark(page, "date picker closed")


def _picker_visible(page) -> bool:
    popup = _locator(page, ".daterangepicker")
    if popup is None:
        return False
    if hasattr(popup, "is_visible"):
        try:
            return bool(popup.is_visible())
        except Exception:
            return False
    return True


def _wait_picker_hidden(page) -> None:
    if not hasattr(page, "wait_for_timeout"):
        return
    for _ in range(20):
        if not _picker_visible(page):
            return
        try:
            page.wait_for_timeout(250)
        except Exception:
            return


def _pick_calendar_range(page, start: date, end: date) -> bool:
    if not _picker_visible(page) and not _open_visible_picker(page):
        return False
    _mark(page, "date picker open")
    popup = _locator(page, ".daterangepicker")
    if popup is None:
        return False
    if not _click_calendar_day(page, start) or not _click_calendar_day(page, end):
        return False
    _mark(page, "calendar days clicked")
    _settle_range(page)
    apply = _locator(page, ".daterangepicker .applyBtn, .daterangepicker button.applyBtn")
    if apply is not None:
        try:
            enabled = True
            visible = True
            if hasattr(apply, "is_enabled"):
                enabled = apply.is_enabled()
            if hasattr(apply, "is_visible"):
                visible = apply.is_visible()
            if enabled and visible:
                _click(apply)
                _mark(page, "Apply clicked")
        except Exception:
            return False
    return _range_shows(page, start, end)


def _click_calendar_day(page, day: date) -> bool:
    for _ in range(18):
        for side in (".calendar.left", ".calendar.right"):
            calendar = _locator(page, f".daterangepicker {side}")
            if calendar is None or not hasattr(calendar, "locator"):
                continue
            header = _locator_text(calendar, "th.month")
            if not _month_matches(header, day):
                continue
            cells = calendar.locator("td.available:not(.off)")
            try:
                count = cells.count()
            except Exception:
                count = 0
            for index in range(count):
                cell = cells.nth(index) if hasattr(cells, "nth") else cells
                text = ""
                try:
                    text = cell.inner_text().strip()
                except Exception:
                    text = ""
                if text == str(day.day):
                    _click(cell)
                    return True
        if not _nudge_calendar(page, day):
            return False
    return False


def _nudge_calendar(page, day: date) -> bool:
    header = _locator_text(_locator(page, ".daterangepicker .calendar.left") or page, "th.month")
    shown = _parse_month(header)
    if shown is None:
        return False
    control = "th.prev" if (shown.year, shown.month) > (day.year, day.month) else "th.next"
    button = _locator(page, f".daterangepicker .calendar.left {control}")
    if button is None:
        return False
    _click(button)
    return True


def _set_range_with_jquery(page, start: date, end: date) -> bool:
    """Set the daterangepicker on the visible date field. The Timesheet id may not be #date-picker."""
    if not hasattr(page, "evaluate"):
        return False
    _mark(page, "jquery date range")
    try:
        result = page.evaluate(
            """(range) => {
              const $ = window.jQuery || window.$;
              if (!$) return 'no-jquery';
              const nodes = [...document.querySelectorAll('#date-picker, .fromto-datepicker, .datepicker, [data-bind*="weekPicker"], [data-bind*="datePicker"]')];
              const visible = nodes.filter((el) => {
                const rect = el.getBoundingClientRect();
                return rect.width > 0 && rect.height > 0;
              });
              const list = visible.length ? visible : nodes;
              for (const el of list) {
                const picker = $(el).data('daterangepicker');
                if (!picker || typeof picker.setStartDate !== 'function') continue;
                picker.setStartDate(range.start);
                picker.setEndDate(range.end);
                $(el).trigger('apply.daterangepicker', picker);
                if (typeof picker.callback === 'function') {
                  picker.callback(picker.startDate, picker.endDate, picker.chosenLabel || '');
                }
                return 'ok';
              }
              return 'no-picker';
            }""",
            {"start": start.strftime("%m/%d/%Y"), "end": end.strftime("%m/%d/%Y")},
        )
    except Exception:
        return False
    _settle_range(page)
    return result == "ok" and _range_shows(page, start, end)


def _range_shows(page, start: date, end: date) -> bool:
    return range_text_matches(_range_label(page), start, end)


def _range_label(page) -> str:
    """Read the date label that is on screen, not a hidden picker left over from Job Detail."""
    if hasattr(page, "evaluate"):
        try:
            text = page.evaluate(
                """() => {
                  const nodes = [...document.querySelectorAll('.fromto-daterange')];
                  const visible = nodes.find((el) => {
                    const rect = el.getBoundingClientRect();
                    return rect.width > 0 && rect.height > 0;
                  });
                  const node = visible || nodes[0];
                  return node ? (node.innerText || '') : '';
                }"""
            )
            if isinstance(text, str) and text.strip():
                return text.strip()
        except Exception:
            pass
    label = _locator(page, "#date-picker .fromto-daterange, .fromto-daterange")
    if label is None:
        return ""
    try:
        return label.inner_text()
    except Exception:
        return ""


def _locator(page, selector: str):
    if not hasattr(page, "locator"):
        return None
    try:
        found = page.locator(selector)
    except Exception:
        return None
    try:
        if found is None or found.count() == 0:
            return None
    except Exception:
        return None
    return found.first if hasattr(found, "first") else found


def _locator_text(node, selector: str) -> str:
    if node is None or not hasattr(node, "locator"):
        return ""
    try:
        target = node.locator(selector)
        if target.count() == 0:
            return ""
        item = target.first if hasattr(target, "first") else target
        return item.inner_text().strip()
    except Exception:
        return ""


def _month_matches(header: str, day: date) -> bool:
    shown = _parse_month(header)
    return shown is not None and shown.year == day.year and shown.month == day.month


def _parse_month(header: str) -> date | None:
    match = re.search(r"([A-Za-z]+)\s+(\d{4})", header or "")
    if not match:
        return None
    name = match.group(1).lower()
    for index, month in enumerate(_MONTHS, start=1):
        if month.lower().startswith(name[:3]):
            return date(int(match.group(2)), index, 1)
    return None


def ensure_include_notes(page) -> bool:
    """Include Notes starts unchecked. Check #includeNotes only after the picker is closed."""
    page = _live(page)
    notes = _locator(page, "#includeNotes")
    if notes is None:
        notes = _find_in_frames(page, ("Include Notes",), "#includeNotes")
    if notes is None:
        return False
    try:
        if not (hasattr(notes, "is_checked") and notes.is_checked()):
            notes.check()
    except Exception:
        if not _check_include_notes_script(page):
            return False
    if hasattr(notes, "is_checked") and not notes.is_checked():
        if not _check_include_notes_script(page) or not notes.is_checked():
            return False
    _mark(page, "Include Notes checkbox")
    return True


def _check_include_notes_script(page) -> bool:
    if not hasattr(page, "evaluate"):
        return False
    result = page.evaluate(
        """() => {
          const el = document.querySelector('#includeNotes');
          if (!el) return false;
          el.checked = true;
          el.dispatchEvent(new MouseEvent('click', {bubbles: true}));
          el.dispatchEvent(new Event('change', {bubbles: true}));
          const ko = window.ko;
          if (ko && ko.dataFor) {
            const owner = ko.dataFor(el);
            if (owner && ko.isObservable && ko.isObservable(owner.includeNotes)) owner.includeNotes(true);
          }
          return !!el.checked;
        }"""
    )
    return bool(result)


def _download_job_detail(page, start: date, end: date) -> tuple[str, bytes]:
    page = open_reports(page)
    if page is None:
        raise ClockSharkError("Reports was not found in the top menu. Nothing was approved or edited.")
    if not _open_job_details(page):
        raise ClockSharkError("Job Details was not found under Reports. Nothing was approved or edited.")
    page = _live(page)
    _mark(page, "Job Details page")
    _set_range(page, start, end)
    if not ensure_include_notes(page):
        raise ClockSharkError(
            "Include Notes was not on the Job Details page, so the PDF was not downloaded. Nothing was approved."
        )
    try:
        saved = _download_pdf(page)
        _mark(page, "Job Detail download click")
        return saved
    finally:
        _return_to_main(page)


def _open_job_details(page) -> bool:
    """Details under the Job section, not the employee Details link."""
    page = _live(page)
    if _click_named(page, ("Job Details", "Job Detail")):
        return True
    for frame in _frames(page):
        try:
            links = frame.get_by_role("link", name=re.compile(r"^\s*Details\s*$", re.I))
        except Exception:
            continue
        try:
            count = links.count()
        except Exception:
            continue
        chosen = None
        for index in range(count):
            link = links.nth(index) if hasattr(links, "nth") else links.first
            blob = ""
            if hasattr(link, "evaluate"):
                try:
                    blob = link.evaluate(
                        "el => ((el.closest('section,div,li') || el.parentElement).innerText || '')"
                    )
                except Exception:
                    blob = ""
            lowered = str(blob).lower()
            if "job" in lowered and "clock" in lowered:
                chosen = link
                break
        if chosen is None and count:
            chosen = links.nth(1) if count >= 2 and hasattr(links, "nth") else links.first
        if chosen is not None:
            _click(chosen)
            return True
    return False


def _open_timesheets(page) -> bool:
    """Timesheets under Time Tracking. Stays on the Reports page. No guessed address."""
    page = _live(page)
    pattern = re.compile(r"^\s*Timesheets\s*$", re.I)
    for frame in _frames(page):
        try:
            links = frame.get_by_role("link", name=pattern)
        except Exception:
            continue
        try:
            count = links.count()
        except Exception:
            continue
        for index in range(count):
            link = links.nth(index) if hasattr(links, "nth") else links.first
            blob = ""
            if hasattr(link, "evaluate"):
                try:
                    blob = link.evaluate(
                        """el => {
                          let node = el;
                          for (let i = 0; i < 8 && node; i++) {
                            const text = (node.innerText || '').trim();
                            if (/time tracking/i.test(text) && text.length < 800) return text;
                            node = node.parentElement;
                          }
                          return '';
                        }"""
                    )
                except Exception:
                    blob = ""
            if "time tracking" in str(blob).lower():
                _click(link)
                return True
    return _click_named(page, ("Timesheets",))


def _download_timesheet(page, start: date, end: date) -> tuple[str, bytes]:
    page = _return_to_main(page)
    page = open_reports(page)
    if page is None:
        raise ClockSharkError("Reports was not found in the top menu. Nothing was approved or edited.")
    if not _open_timesheets(page):
        raise ClockSharkError(
            "Timesheets under Time Tracking was not found. Nothing was approved or edited."
        )
    page = _live(page)
    _mark(page, "Timesheet page")
    _set_range(page, start, end)
    _mark(page, "Timesheet dates filled")
    try:
        saved = _download_pdf(page)
        _mark(page, "Timesheet download click")
        return saved
    finally:
        _return_to_main(page)


_PORTRAIT = "a.dropdown-item[data-bind*='downloadReportPortrait']"


class _PdfCatcher:
    """Remember network responses whose content type is application/pdf."""

    def __init__(self) -> None:
        self.items: list[bytes] = []
        self._start = 0

    def mark(self) -> None:
        self._start = len(self.items)

    def handle(self, response) -> None:
        try:
            headers = getattr(response, "headers", {}) or {}
            ctype = ""
            if isinstance(headers, dict):
                for key, value in headers.items():
                    if str(key).lower() == "content-type":
                        ctype = str(value).lower()
                        break
            if "application/pdf" not in ctype:
                return
            body = response.body()
            if isinstance(body, str):
                body = body.encode("utf-8")
            if _is_pdf(body):
                self.items.append(bytes(body))
        except Exception:
            return

    def since_mark(self) -> bytes:
        if len(self.items) > self._start:
            return self.items[-1]
        return b""


def _listen_pdf(page, catcher) -> None:
    if page is None or catcher is None or not hasattr(page, "on"):
        return
    if getattr(page, "_noble_pdf_listening", False):
        return
    try:
        page.on("response", catcher.handle)
        page._noble_pdf_listening = True
    except Exception:
        pass


def _is_pdf(content) -> bool:
    return isinstance(content, (bytes, bytearray)) and bytes(content)[:4] == b"%PDF"


def _download_pdf(page) -> tuple[str, bytes]:
    """Click the Download menu's PDF Portrait, not the View menu's copy."""
    page = _live(page)
    context = getattr(page, "_noble_context", None) or getattr(page, "context", None)
    catcher = getattr(context, "_noble_pdf", None) if context is not None else None
    if not isinstance(catcher, _PdfCatcher):
        catcher = _PdfCatcher()
        if context is not None:
            try:
                context._noble_pdf = catcher
            except Exception:
                pass
    _listen_pdf(page, catcher)
    _mark(page, "Download menu")
    if not _click_named(page, ("Download",)):
        raise ClockSharkError("Download was not found. Nothing was approved or edited.")
    _mark(page, "Download menu open")
    opened: list = []

    def _watch(new) -> None:
        if _is_browser_page(new):
            _remember_page(context, new)
            return
        opened.append(new)
        _set_viewport(new)
        _listen_pdf(new, catcher)
        _remember_page(context, new)

    if context is not None and hasattr(context, "on"):
        try:
            context.on("page", _watch)
        except Exception:
            pass
    catcher.mark()
    clicked = ""
    download_bytes = b""
    download_name = ""
    try:
        with page.expect_download(timeout=120000) as download_info:
            clicked = _click_portrait(page)
            if not clicked:
                raise ClockSharkError("PDF Portrait was not in the Download menu. Nothing was approved or edited.")
        download_name, download_bytes = _persist_download(download_info.value)
        if _is_pdf(download_bytes):
            _remember_saved(page, download_info.value)
    except ClockSharkError:
        raise
    except Exception:
        download_bytes = b""
    if _is_pdf(download_bytes):
        return _finish_pdf(page, "expect_download", download_name, download_bytes)
    saved = catcher.since_mark()
    if _is_pdf(saved):
        return _finish_pdf(page, "response", "report.pdf", saved)
    popups = _popup_pages(page, context, opened)
    for popup in popups:
        saved = _pdf_bytes_from_page(popup)
        if _is_pdf(saved):
            return _finish_pdf(page, "new_tab", "report.pdf", saved)
    if clicked == "locator" and not download_bytes and not popups:
        try:
            with page.expect_download(timeout=120000) as download_info:
                if not _js_click_portrait(page):
                    raise TimeoutError("PDF Portrait script click did not find the download item.")
            name, content = _persist_download(download_info.value)
            if _is_pdf(content):
                _remember_saved(page, download_info.value)
                return _finish_pdf(page, "js_download", name, content)
        except ClockSharkError:
            raise
        except Exception:
            pass
        saved = catcher.since_mark()
        if _is_pdf(saved):
            return _finish_pdf(page, "js_response", "report.pdf", saved)
        for popup in _popup_pages(page, context, opened):
            saved = _pdf_bytes_from_page(popup)
            if _is_pdf(saved):
                return _finish_pdf(page, "js_new_tab", "report.pdf", saved)
    branch = "download_not_pdf" if download_bytes else ("new_tab_not_pdf" if popups else "none")
    _note_branch(page, branch)
    _return_to_main(page)
    raise ClockSharkError("PDF Portrait did not download or open. Nothing was approved or edited.")


def _finish_pdf(page, branch: str, name: str, content: bytes) -> tuple[str, bytes]:
    _note_branch(page, branch)
    _mark(page, "download click")
    _return_to_main(page)
    return name, bytes(content)


def _popup_pages(page, context, opened: list) -> list:
    found = []
    main = getattr(context, "_noble_main", None) if context is not None else None
    if main is None:
        main = page
    for item in list(opened) + list(getattr(context, "pages", []) or [] if context is not None else []):
        if item is main or item is page or _is_closed(item) or _is_browser_page(item) or item in found:
            continue
        found.append(item)
    return found


def _persist_download(download) -> tuple[str, bytes]:
    """Copy a finished download to disk before any other page is closed."""
    folder = data_dir() / "logs" / "clockshark-downloads"
    folder.mkdir(parents=True, exist_ok=True)
    suggested = str(getattr(download, "suggested_filename", "") or "report.pdf")
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(suggested).name).strip("._") or "report.pdf"
    if not safe.lower().endswith(".pdf"):
        safe += ".pdf"
    stamp = datetime.now(ZoneInfo("America/Phoenix")).strftime("%Y%m%d-%H%M%S-%f")
    target = folder / f"{stamp}-{safe}"
    if hasattr(download, "save_as"):
        download.save_as(str(target))
    else:
        target.write_bytes(Path(download.path()).read_bytes())
    content = target.read_bytes() if target.is_file() else b""
    if len(content) == 0 or not _is_pdf(content):
        return suggested, b""
    try:
        download._noble_saved_path = str(target)
    except Exception:
        pass
    return suggested, content


def _remember_saved(page, download) -> None:
    path = str(getattr(download, "_noble_saved_path", "") or "")
    if not path:
        return
    context = getattr(page, "_noble_context", None)
    holder = context if context is not None else page
    paths = getattr(holder, "_noble_saved_paths", None)
    if not isinstance(paths, list):
        paths = []
        try:
            holder._noble_saved_paths = paths
        except Exception:
            return
    paths.append(path)


def _click_portrait(page) -> str:
    link = _locator(page, _PORTRAIT)
    if link is not None:
        try:
            _click(link)
            return "locator"
        except Exception:
            pass
    if _js_click_portrait(page):
        return "js"
    return ""


def _js_click_portrait(page) -> bool:
    if not hasattr(page, "evaluate"):
        return False
    try:
        return bool(
            page.evaluate(
                """(selector) => {
                  const el = document.querySelector(selector);
                  if (!el) return false;
                  el.click();
                  return true;
                }""",
                _PORTRAIT,
            )
        )
    except Exception:
        return False


def _pdf_bytes_from_page(new_page) -> bytes:
    """Read a PDF from a tab only when the body is actually a PDF."""
    if _is_browser_page(new_page):
        return b""
    if hasattr(new_page, "wait_for_load_state"):
        try:
            new_page.wait_for_load_state("load", timeout=15000)
        except Exception:
            pass
    url = _url(new_page)
    request = getattr(new_page, "request", None)
    if request is not None and url:
        try:
            response = request.get(url)
            body = response.body()
            if _is_pdf(body):
                return bytes(body)
        except Exception:
            pass
    if hasattr(new_page, "evaluate") and url:
        try:
            import base64

            encoded = new_page.evaluate(
                """async () => {
                  const response = await fetch(location.href);
                  const bytes = new Uint8Array(await response.arrayBuffer());
                  let text = '';
                  for (const item of bytes) text += String.fromCharCode(item);
                  return btoa(text);
                }"""
            )
            body = base64.b64decode(encoded)
            if _is_pdf(body):
                return body
        except Exception:
            pass
    return b""


def _need(store: Store, now, needed: str) -> None:
    store.upsert_need(
        Need(
            noticed_at=now,
            mailbox="gc",
            sender="Noble Mgr Checks",
            subject="ClockShark export",
            message_date=now,
            needed=needed,
            reason="clockshark-download",
            message_id="clockshark-download",
        )
    )


def _cred_write(target: str, username: str, secret: str) -> None:
    import ctypes
    from ctypes import wintypes

    blob = secret.encode("utf-8")
    class CREDENTIAL(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_char)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    buffer = ctypes.create_string_buffer(blob)
    cred = CREDENTIAL()
    cred.Type = 1
    cred.TargetName = target
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))
    cred.Persist = 2
    cred.UserName = username
    if not ctypes.windll.advapi32.CredWriteW(ctypes.byref(cred), 0):
        raise ClockSharkError("Windows Credential Manager did not save the ClockShark sign-in.")


def _cred_read(target: str) -> tuple[str, str]:
    import ctypes
    from ctypes import wintypes

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class CREDENTIAL(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_char)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    pointer = ctypes.POINTER(CREDENTIAL)()
    if not ctypes.windll.advapi32.CredReadW(target, 1, 0, ctypes.byref(pointer)):
        raise ClockSharkError("ClockShark sign-in is not saved on this PC. Run clockshark-setup.")
    try:
        cred = pointer.contents
        username = cred.UserName or ""
        size = int(cred.CredentialBlobSize)
        secret = ctypes.string_at(cred.CredentialBlob, size).decode("utf-8") if size else ""
        return username, secret
    finally:
        ctypes.windll.advapi32.CredFree(pointer)


def _cred_delete(target: str) -> None:
    import ctypes

    ctypes.windll.advapi32.CredDeleteW(target, 1, 0)
