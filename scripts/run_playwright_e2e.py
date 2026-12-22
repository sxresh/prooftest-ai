"""Run authenticated local Playwright tests against the isolated PostgreSQL DB."""

from __future__ import annotations

import getpass
import hmac
import json
import keyword
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import URL

from scripts.windows_runtime import WindowsJob, WindowsNamedPipeServer, start_owned_process

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
EXPECTED_HOST = "127.0.0.1"
EXPECTED_PORT = 5433
EXPECTED_DATABASE = "prooftest_test"
EXPECTED_USER = "postgres"
EXPECTED_ALEMBIC_REVISION = "20261221_0003"
FRONTEND_URL = "http://localhost:5175"
BACKEND_URL = "http://localhost:8000"
REQUIRED_TABLES = {
    "users",
    "sessions",
    "oidc_login_transactions",
    "analyses",
    "findings",
    "suggestions",
    "ai_usage_calls",
    "alembic_version",
}
SETTING_KEYS = (
    "GOOGLE_OIDC_CLIENT_ID",
    "GOOGLE_OIDC_CLIENT_SECRET",
    "GOOGLE_OIDC_REDIRECT_URI",
    "PROOFTEST_PKCE_FERNET_KEYS",
    "PROOFTEST_CSRF_CURRENT_KEY_ID",
    "PROOFTEST_CSRF_KEYS_JSON",
    "PROOFTEST_CSRF_PREVIOUS_VALID_UNTIL_JSON",
    "PROOFTEST_APP_NAME",
)
BASE_ENV_KEYS = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "COMSPEC",
    "PATHEXT",
)
ANALYSIS_ID_PATTERN = re.compile(
    r"an_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)
PLAYWRIGHT_DIAGNOSTIC_MAX_LINES = 100
PLAYWRIGHT_DIAGNOSTIC_MAX_LINE_LENGTH = 512
PLAYWRIGHT_SAFE_TEST_TITLES = frozenset(
    {
        "unauthenticated protected routes return to login",
        "authenticated dashboard, workspace, and empty history load",
        "analysis, history detail, and all persisted report downloads work",
        "CSRF and ownership boundaries reject unsafe or foreign requests",
        "expired sessions are rejected without changing session policy",
        "logout revokes the session and the old session cannot be reused",
    }
)
PLAYWRIGHT_SAFE_TEST_LOCATIONS = {
    "unauthenticated protected routes return to login": 114,
    "authenticated dashboard, workspace, and empty history load": 127,
    "analysis, history detail, and all persisted report downloads work": 153,
    "CSRF and ownership boundaries reject unsafe or foreign requests": 227,
    "expired sessions are rejected without changing session policy": 276,
    "logout revokes the session and the old session cannot be reused": 289,
}
PLAYWRIGHT_RUN_STATUSES = frozenset({"passed", "failed", "timedout", "interrupted", "unknown"})
PLAYWRIGHT_MAX_RUN_ERRORS = 20
ISOLATED_E2E_TEST_TITLE = "authenticated dashboard, workspace, and empty history load"
PLAYWRIGHT_DIAGNOSTIC_CATEGORIES = frozenset(
    {
        "None",
        "TestTimeout",
        "SessionProvisioningFailure",
        "SessionCookieSetupFailure",
        "CsrfResponseWaitFailure",
        "DashboardNavigationFailure",
        "DashboardHeadingAssertionFailure",
        "WorkspaceLinkAssertionFailure",
        "HistoryNavigationFailure",
        "HistoryHeadingAssertionFailure",
        "EmptyHistoryAssertionFailure",
        "NewAnalysisNavigationFailure",
        "NewAnalysisHeadingAssertionFailure",
        "FilenameInputAssertionFailure",
        "SourceEditorAssertionFailure",
        "ReportAbsenceAssertionFailure",
        "TestAssertionFailure",
        "UnknownFailure",
    }
)
PLAYWRIGHT_FAILED_TITLE_PATTERN = re.compile(
    r"^\s*x\s+\d+\s+e2e[\\/]authenticated\.spec\.mjs:\d+:\d+\s+›\s+"
    r"(.+?)(?:\s+\(\d+(?:\.\d+)?(?:ms|s|m)\))?\s*$"
)
PLAYWRIGHT_FAILURE_HEADER_PATTERN = re.compile(
    r"^\s*\d+\)\s+e2e[\\/]authenticated\.spec\.mjs:\d+:\d+\s+\u203a\s+(.+?)\s*$"
)
PLAYWRIGHT_MATCHER_FAILURE_PATTERNS = {
    "url": re.compile(r"^(?:Error:\s*)?expect\(page\)\.toHaveURL\(expected\) failed$"),
    "http_status": re.compile(
        r"^(?:Error:\s*)?expect\(received\)\.toContain\(expected\)"
        r"(?:\s+// indexOf)? failed$"
    ),
    "heading_visibility": re.compile(r"^(?:Error:\s*)?expect\(locator\)\.toBeVisible\(\) failed$"),
    "workspace_count": re.compile(
        r"^(?:Error:\s*)?expect\(locator\)\.toHaveCount\(expected\) failed$"
    ),
}
PLAYWRIGHT_FAILURE_CATEGORY_PATTERNS = (
    (
        "BrowserLaunchFailure",
        re.compile(r"^(?:Error:\s*)?browserType\.launch(?:PersistentContext)?:"),
    ),
    (
        "TestTimeout",
        re.compile(
            r"^(?:Test timeout of \d+(?:\.\d+)?(?:ms|s) exceeded\.|"
            r"Timed out \d+(?:\.\d+)?(?:ms|s) waiting for expect\b)"
        ),
    ),
    (
        "NavigationFailure",
        re.compile(r"^Error:\s*page\.(?:goto|reload|goBack|goForward):"),
    ),
    (
        "TestAssertionFailure",
        re.compile(
            r"^(?:Error:\s*)?expect\((?:page|locator|received)\)"
            r"(?:\.not)?\.[A-Za-z][A-Za-z0-9]*\([^()\r\n]*\)"
            r"(?:\s+// [A-Za-z0-9 _-]+)? failed$"
        ),
    ),
    (
        "TestProcessFailure",
        re.compile(r"^Playwright process could not start \([A-Za-z0-9_]+\)\.$"),
    ),
)
PROVISIONER_RESULT_MARKER = "PROOFTEST_E2E_RESULT:"
PROVISIONER_RESULT_KEYS = {
    "create": {"run_id", "users", "session_ids"},
    "cleanup": {
        "run_id",
        "verified",
        "reported_ids_match_database",
        "test_users_removed",
        "test_sessions_removed",
        "test_analyses_removed",
        "linked_usage_rows_removed",
        "recovery_required",
    },
}


class ChannelServer:
    """Run-bound message policy for the ACL and process-authenticated pipe."""

    TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")

    def __init__(self, run_id: str) -> None:
        self.run_id = str(UUID(run_id))
        self.sessions: dict[str, Any] | None = None
        self.analysis_ids: list[str] = []
        self._provision_retrieved = False
        self._provision_result_received = False
        self._analysis_ids_received = False

    def handle(self, message: dict[str, Any], pid: int, role: str) -> dict[str, Any]:
        if not isinstance(message, dict):
            return {"ok": False}
        supplied_run_id = message.get("run_id")
        if not isinstance(supplied_run_id, str) or not hmac.compare_digest(
            supplied_run_id.encode("utf-8"), self.run_id.encode("utf-8")
        ):
            return {"ok": False}
        action = message.get("action")
        if action == "provision_result" and role == "provisioner":
            if self._provision_result_received or set(message) != {"action", "run_id", "sessions"}:
                return {"ok": False}
            sessions = message.get("sessions")
            if not self._valid_sessions(sessions):
                return {"ok": False}
            self.sessions = sessions
            self._provision_result_received = True
            return {"ok": True}
        if action == "provision" and role == "playwright":
            if (
                self._provision_retrieved
                or not self._provision_result_received
                or set(message) != {"action", "run_id"}
            ):
                return {"ok": False}
            self._provision_retrieved = True
            return {
                "ok": True,
                "run_id": self.run_id,
                "sessions": self.sessions,
            }
        if action == "analysis_ids" and role == "playwright":
            if (
                not self._provision_retrieved
                or self._analysis_ids_received
                or set(message) != {"action", "run_id", "ids"}
            ):
                return {"ok": False}
            values = message.get("ids")
            if not isinstance(values, list) or len(values) > 100:
                return {"ok": False}
            if any(
                not isinstance(value, str) or not ANALYSIS_ID_PATTERN.fullmatch(value)
                for value in values
            ):
                return {"ok": False}
            if len(set(values)) != len(values):
                return {"ok": False}
            self.analysis_ids = list(values)
            self._analysis_ids_received = True
            return {"ok": True}
        return {"ok": False}

    @classmethod
    def _valid_sessions(cls, sessions: Any) -> bool:
        if not isinstance(sessions, dict) or set(sessions) != {"owner", "foreign", "expired"}:
            return False
        for session in sessions.values():
            if not isinstance(session, dict) or set(session) != {"session_token"}:
                return False
            token = session.get("session_token")
            if not isinstance(token, str) or cls.TOKEN_PATTERN.fullmatch(token) is None:
                return False
        return True


def _selected_environment(source: dict[str, str], *, backend: bool) -> dict[str, str]:
    selected = {key: source[key] for key in BASE_ENV_KEYS if key in source}
    selected["PYTHONDONTWRITEBYTECODE"] = "1"
    if backend:
        scripts = str(ROOT / ".venv" / "Scripts")
        selected["PATH"] = scripts + os.pathsep + selected.get("PATH", "")
        selected["PYTHONPATH"] = str(ROOT)
        selected["PROOFTEST_ENVIRONMENT"] = "development"
        selected["PROOFTEST_FRONTEND_ORIGINS"] = FRONTEND_URL
        for key in SETTING_KEYS:
            if key in source:
                selected[key] = source[key]
    return selected


def _edge_executable_candidates(source_environment: dict[str, str]) -> list[str]:
    candidates: list[str] = []
    try:
        import winreg

        registry_views = (
            winreg.KEY_WOW64_64KEY,
            winreg.KEY_WOW64_32KEY,
        )
        registry_key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for view in registry_views:
                try:
                    with winreg.OpenKey(hive, registry_key, 0, winreg.KEY_READ | view) as key:
                        value, _value_type = winreg.QueryValueEx(key, "")
                    if isinstance(value, str) and value.strip():
                        candidates.append(os.path.expandvars(value.strip().strip('"')))
                except OSError:
                    continue
    except ImportError:
        pass

    environment = {key.casefold(): value for key, value in source_environment.items()}
    for variable in ("programfiles(x86)", "programfiles", "localappdata"):
        root = environment.get(variable)
        if root and root.strip():
            candidates.append(str(Path(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe"))
    return candidates


def _resolve_edge_executable(
    candidates: list[str | Path] | None = None,
    *,
    source_environment: dict[str, str] | None = None,
) -> Path:
    """Return a canonical existing Edge PE path without exposing candidate values."""
    if candidates is None:
        candidates = _edge_executable_candidates(source_environment or os.environ)
    for candidate in candidates:
        try:
            path = Path(str(candidate).strip().strip('"')).resolve(strict=True)
            if path.name.casefold() != "msedge.exe" or not path.is_file():
                continue
            with path.open("rb") as executable:
                if executable.read(2) != b"MZ":
                    continue
            return path
        except (OSError, RuntimeError, ValueError):
            continue
    raise RuntimeError("A verified Microsoft Edge executable could not be located.")


def _test_database_url(password: str) -> URL:
    url = URL.create(
        "postgresql+psycopg",
        username=EXPECTED_USER,
        password=password,
        host=EXPECTED_HOST,
        port=EXPECTED_PORT,
        database=EXPECTED_DATABASE,
    )
    if (
        url.host != EXPECTED_HOST
        or url.port != EXPECTED_PORT
        or url.database != EXPECTED_DATABASE
        or url.username != EXPECTED_USER
    ):
        raise RuntimeError("The configured database target is not the approved test database.")
    return url


def _database_sqlstate(error: Exception) -> str | None:
    """Return only a valid SQLSTATE code, never the database driver's message."""
    original = getattr(error, "orig", None)
    for candidate in (error, original, getattr(original, "diag", None)):
        value = getattr(candidate, "sqlstate", None)
        if isinstance(value, str) and re.fullmatch(r"[0-9A-Za-z]{5}", value):
            return value.upper()
    return None


class DatabasePreflightError(RuntimeError):
    """Sanitized, stage-specific database preflight failure."""

    def __init__(self, stage: str, error: Exception) -> None:
        self.stage = stage
        self.exception_class = type(error).__name__
        self.sqlstate = _database_sqlstate(error)
        if self.sqlstate is None:
            self.sqlstate_category = None
        elif self.sqlstate.startswith("28"):
            self.sqlstate_category = "Authentication error"
        elif self.sqlstate.startswith("08"):
            self.sqlstate_category = "Connection error"
        else:
            self.sqlstate_category = "Other database error"
        detail = self.exception_class
        if self.sqlstate is None:
            detail += ", SQLSTATE unavailable"
        else:
            detail += f", SQLSTATE {self.sqlstate}, {self.sqlstate_category}"
        super().__init__(f"Database read-only preflight failed at {stage} ({detail}).")


def _validate_database(url: URL) -> str:
    engine = None
    stage = "engine creation"
    try:
        engine = create_engine(
            url,
            pool_pre_ping=True,
            connect_args={"options": "-c default_transaction_read_only=on"},
        )
        stage = "connection establishment"
        with engine.connect() as connection:
            stage = "SELECT 1"
            connection.execute(text("SELECT 1")).scalar_one()
            stage = "database identity validation"
            database, user = connection.execute(
                text("SELECT current_database(), current_user")
            ).one()
            if database != EXPECTED_DATABASE or user != EXPECTED_USER:
                raise RuntimeError(
                    "Connected PostgreSQL identity is not the approved E2E test database."
                )
            stage = "required-table validation"
            inspector = inspect(connection)
            tables = set(inspector.get_table_names(schema="public"))
            if not REQUIRED_TABLES.issubset(tables):
                missing = sorted(REQUIRED_TABLES - tables)
                raise RuntimeError(
                    f"Required migrated test schema is incomplete: {', '.join(missing)}"
                )
            stage = "Alembic revision validation"
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            if revision != EXPECTED_ALEMBIC_REVISION:
                raise RuntimeError("The test database is not at the expected Alembic head.")
    except DatabasePreflightError:
        raise
    except Exception as error:
        raise DatabasePreflightError(stage, error) from None
    finally:
        if engine is not None:
            engine.dispose()
    return url.render_as_string(hide_password=False)


def _port_available(port: int) -> bool:
    addresses = socket.getaddrinfo("localhost", port, type=socket.SOCK_STREAM)
    for family, socktype, protocol, _canonical_name, address in addresses:
        sock = socket.socket(family, socktype, protocol)
        try:
            sock.bind(address)
        except OSError:
            return False
        finally:
            sock.close()
    return bool(addresses)


def _wait_for(url: str, process: subprocess.Popen[bytes], label: str) -> None:
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(
                f"{label} stopped before becoming ready (exit {process.returncode})."
            )
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, TimeoutError, OSError):
            time.sleep(0.25)
    raise RuntimeError(f"{label} did not become ready within 45 seconds.")


def _capture(pipe: Any, lines: list[str]) -> None:
    for line in iter(pipe.readline, b""):
        decoded = line.decode("utf-8", errors="replace").rstrip()
        if len(decoded) > PLAYWRIGHT_DIAGNOSTIC_MAX_LINE_LENGTH:
            if isinstance(lines, CapturedOutput):
                lines.truncated = True
            decoded = decoded[:PLAYWRIGHT_DIAGNOSTIC_MAX_LINE_LENGTH]
        lines.append(decoded)
        if len(lines) > PLAYWRIGHT_DIAGNOSTIC_MAX_LINES:
            if isinstance(lines, CapturedOutput):
                lines.truncated = True
            del lines[:-PLAYWRIGHT_DIAGNOSTIC_MAX_LINES]


class CapturedOutput(list[str]):
    """Bounded process output with an internal flag when captured text was clipped."""

    def __init__(self) -> None:
        super().__init__()
        self.truncated = False


def _safe_playwright_failure_diagnostic(lines: list[str]) -> str:
    """Extract only allowlisted titles and fixed categories from bounded list output."""
    bounded_lines = lines[-PLAYWRIGHT_DIAGNOSTIC_MAX_LINES:]
    capture_incomplete = (
        bool(getattr(lines, "truncated", False))
        or len(lines) > PLAYWRIGHT_DIAGNOSTIC_MAX_LINES
        or any(
            isinstance(line, str) and len(line) > PLAYWRIGHT_DIAGNOSTIC_MAX_LINE_LENGTH
            for line in bounded_lines
        )
    )
    categories: list[str] = []
    failed_titles: list[str] = []
    failure_sections: list[tuple[str, list[str]]] = []
    failure_header_titles: list[str] = []
    saw_failure_header = False
    current_title: str | None = None
    current_section: list[str] = []

    for raw_line in bounded_lines:
        if not isinstance(raw_line, str):
            continue
        line = raw_line[:PLAYWRIGHT_DIAGNOSTIC_MAX_LINE_LENGTH]
        normalized_line = line.strip()
        for category, pattern in PLAYWRIGHT_FAILURE_CATEGORY_PATTERNS:
            if pattern.match(normalized_line) and category not in categories:
                categories.append(category)

        header_match = PLAYWRIGHT_FAILURE_HEADER_PATTERN.fullmatch(line)
        if header_match:
            saw_failure_header = True
            if current_title is not None:
                failure_sections.append((current_title, current_section))
            candidate_title = header_match.group(1)
            failure_header_titles.append(candidate_title)
            current_title = (
                candidate_title if candidate_title in PLAYWRIGHT_SAFE_TEST_TITLES else None
            )
            current_section = []
        elif current_title is not None:
            current_section.append(line.strip())

        title_match = PLAYWRIGHT_FAILED_TITLE_PATTERN.fullmatch(line)
        if title_match:
            title = title_match.group(1)
            if title in PLAYWRIGHT_SAFE_TEST_TITLES and title not in failed_titles:
                failed_titles.append(title)

    if current_title is not None:
        failure_sections.append((current_title, current_section))

    if not categories:
        categories.append("UnknownPlaywrightFailure")
    details = [", ".join(categories)]
    if failed_titles:
        details.append(f"failed_tests={len(failed_titles)}")
        details.append("failed_titles=[" + "; ".join(failed_titles) + "]")
    assertion_details = _safe_assertion_details(failure_sections)
    details.extend(assertion_details)
    reason_code = _playwright_diagnostic_reason(
        capture_incomplete=capture_incomplete,
        saw_failure_header=saw_failure_header,
        failure_header_titles=failure_header_titles,
        failed_titles=failed_titles,
        assertion_details=assertion_details,
    )
    if reason_code == "CAPTURE_INCOMPLETE" or (
        reason_code is not None
        and (
            "UnknownPlaywrightFailure" in categories
            or ("TestAssertionFailure" in categories and not assertion_details)
        )
    ):
        details.append(reason_code)
    return "; ".join(details)


def _parse_runner_args(args: list[str]) -> tuple[str | None, str | None]:
    """Validate supported runner arguments without echoing untrusted values."""
    if not args:
        return None, None
    if len(args) != 2:
        raise ValueError("Unsupported runner arguments.")
    option, value = args
    if option == "--test-title" and value == ISOLATED_E2E_TEST_TITLE:
        return value, None
    if option == "--cleanup-run-id":
        try:
            return None, str(UUID(value))
        except (ValueError, TypeError, AttributeError) as error:
            raise ValueError("Unsupported runner arguments.") from error
    raise ValueError("Unsupported runner arguments.")


def _playwright_filter_args(test_title: str | None) -> list[str]:
    if test_title is None:
        return []
    if test_title != ISOLATED_E2E_TEST_TITLE:
        raise ValueError("Unsupported runner arguments.")
    return ["--grep", test_title]


def _format_structured_playwright_diagnostics(report: Any) -> str:
    """Validate a reporter summary and render only allowlisted fields."""
    if not isinstance(report, dict) or set(report) != {
        "version",
        "runStatus",
        "runErrorCount",
        "tests",
    }:
        return "UnknownPlaywrightFailure; STRUCTURED_DIAGNOSTIC_INVALID"
    tests = report.get("tests")
    run_status = report.get("runStatus")
    run_error_count = report.get("runErrorCount")
    if (
        report.get("version") != 1
        or not isinstance(run_status, str)
        or run_status not in PLAYWRIGHT_RUN_STATUSES
        or not isinstance(run_error_count, int)
        or isinstance(run_error_count, bool)
        or not 0 <= run_error_count <= PLAYWRIGHT_MAX_RUN_ERRORS
        or not isinstance(tests, list)
        or len(tests) > len(PLAYWRIGHT_SAFE_TEST_TITLES)
    ):
        return "UnknownPlaywrightFailure; STRUCTURED_DIAGNOSTIC_INVALID"

    safe_tests: list[str] = []
    seen_titles: set[str] = set()
    for item in tests:
        if not isinstance(item, dict):
            return "UnknownPlaywrightFailure; STRUCTURED_DIAGNOSTIC_INVALID"
        required = {"title", "file", "line", "column", "status", "category", "failureLine"}
        allowed = required | {"expectedHttpStatus", "actualHttpStatuses"}
        if not required.issubset(item) or not set(item).issubset(allowed):
            return "UnknownPlaywrightFailure; STRUCTURED_DIAGNOSTIC_INVALID"
        title = item.get("title")
        line = item.get("line")
        column = item.get("column")
        failure_line = item.get("failureLine")
        status = item.get("status")
        category = item.get("category")
        if (
            not isinstance(title, str)
            or title not in PLAYWRIGHT_SAFE_TEST_TITLES
            or title in seen_titles
            or item.get("file") != "e2e/authenticated.spec.mjs"
            or not isinstance(line, int)
            or isinstance(line, bool)
            or line != PLAYWRIGHT_SAFE_TEST_LOCATIONS.get(title)
            or not isinstance(column, int)
            or isinstance(column, bool)
            or column < 1
            or not isinstance(status, str)
            or status not in {"passed", "failed", "timedOut", "skipped", "interrupted"}
            or not isinstance(category, str)
            or category not in PLAYWRIGHT_DIAGNOSTIC_CATEGORIES
            or (
                failure_line is not None
                and (
                    not isinstance(failure_line, int)
                    or isinstance(failure_line, bool)
                    or failure_line < 1
                )
            )
        ):
            return "UnknownPlaywrightFailure; STRUCTURED_DIAGNOSTIC_INVALID"
        seen_titles.add(title)
        if ("expectedHttpStatus" in item) != ("actualHttpStatuses" in item):
            return "UnknownPlaywrightFailure; STRUCTURED_DIAGNOSTIC_INVALID"
        if "expectedHttpStatus" in item:
            expected = item["expectedHttpStatus"]
            actual = item["actualHttpStatuses"]
            if (
                not isinstance(expected, int)
                or isinstance(expected, bool)
                or not 100 <= expected <= 599
                or not isinstance(actual, list)
                or len(actual) > 20
                or any(
                    not isinstance(code, int) or isinstance(code, bool) or not 100 <= code <= 599
                    for code in actual
                )
            ):
                return "UnknownPlaywrightFailure; STRUCTURED_DIAGNOSTIC_INVALID"
        summary = f"{title} @ {item['file']}:{line}:{column} status={status}; category={category}"
        if failure_line is not None:
            summary += f"; failure_line={failure_line}"
        if "expectedHttpStatus" in item:
            summary += (
                f"; expected_http_status={item['expectedHttpStatus']}"
                f"; actual_http_statuses={item['actualHttpStatuses']}"
            )
        safe_tests.append(summary)

    failed = [
        summary
        for summary in safe_tests
        if " status=failed;" in summary or " status=timedOut;" in summary
    ]
    details = [
        "StructuredPlaywrightFailure",
        f"run_status={run_status}",
        f"run_error_count={run_error_count}",
        f"failed_tests={len(failed)}",
    ]
    if run_status != "passed" and not failed:
        details.append("RUN_LEVEL_FAILURE")
    if run_status == "passed":
        details.append("PLAYWRIGHT_EXIT_STATUS_MISMATCH")
    details.extend(safe_tests)
    if not safe_tests:
        details.append("reported_tests=0")
    return "; ".join(details)


def _read_structured_playwright_diagnostics(artifact_root: Path) -> str:
    report_path = artifact_root / "diagnostics.json"
    try:
        if (
            report_path.resolve().parent != artifact_root.resolve()
            or report_path.stat().st_size > 65_536
        ):
            return "UnknownPlaywrightFailure; STRUCTURED_DIAGNOSTIC_INVALID"
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return "UnknownPlaywrightFailure; STRUCTURED_DIAGNOSTIC_UNAVAILABLE"
    return _format_structured_playwright_diagnostics(report)


def _playwright_diagnostic_reason(
    *,
    capture_incomplete: bool,
    saw_failure_header: bool,
    failure_header_titles: list[str],
    failed_titles: list[str],
    assertion_details: list[str],
) -> str | None:
    if capture_incomplete:
        return "CAPTURE_INCOMPLETE"
    if not saw_failure_header:
        return "FAILURE_SECTION_NOT_FOUND"
    if not any(
        title in PLAYWRIGHT_SAFE_TEST_TITLES and (not failed_titles or title in failed_titles)
        for title in failure_header_titles
    ):
        return "TEST_TITLE_NOT_ASSOCIATED"
    if not assertion_details:
        return "ASSERTION_PATTERN_UNRECOGNIZED"
    return None


def _safe_assertion_details(
    failure_sections: list[tuple[str, list[str]]],
) -> list[str]:
    """Summarize only known assertions from the unauthenticated-route test."""
    target_title = "unauthenticated protected routes return to login"
    summaries: list[str] = []

    for title, lines in failure_sections:
        if title != target_title:
            continue
        for index, line in enumerate(lines):
            block = lines[index + 1 : index + 21]
            if PLAYWRIGHT_MATCHER_FAILURE_PATTERNS["url"].fullmatch(line):
                actual = _actual_local_url_category(block)
                summary = "URLAssertionFailure; expected_url_category=login"
                if actual is not None:
                    summary += f"; actual_url_category={actual}"
                summaries.append(summary)
            elif PLAYWRIGHT_MATCHER_FAILURE_PATTERNS["http_status"].fullmatch(line):
                statuses = _actual_http_statuses(block)
                if "Expected value: 401" in block and statuses is not None:
                    actual = ",".join(str(status) for status in statuses)
                    summaries.append(
                        "HTTPStatusAssertionFailure; expected_http_status=401; "
                        f"actual_http_statuses=[{actual}]"
                    )
            elif PLAYWRIGHT_MATCHER_FAILURE_PATTERNS["heading_visibility"].fullmatch(line):
                if (
                    _has_exact_locator(
                        block,
                        "Locator: getByRole('heading', { name: 'Sign in to ProofTest AI' })",
                    )
                    and "Expected: visible" in block
                ):
                    received = _first_exact_value(block, "Received: ")
                    actual_visibility = {
                        "false": "not_visible",
                        "<element(s) not found>": "not_found",
                        "hidden": "hidden",
                    }.get(received)
                    summary = (
                        "HeadingVisibilityAssertionFailure; expected_heading_visibility=visible"
                    )
                    if actual_visibility is not None:
                        summary += f"; actual_heading_visibility={actual_visibility}"
                    summaries.append(summary)
            elif PLAYWRIGHT_MATCHER_FAILURE_PATTERNS["workspace_count"].fullmatch(line):
                if _has_exact_locator(block, "Locator: getByText('Personal workspace')"):
                    expected = _first_exact_value(block, "Expected: ")
                    actual = _first_exact_value(block, "Received: ")
                    if expected == "0" and actual is not None and actual.isdigit():
                        summaries.append(
                            "WorkspaceTextCountAssertionFailure; "
                            f"expected_workspace_text_count=0; actual_workspace_text_count={int(actual)}"
                        )

    return list(dict.fromkeys(summaries))


def _has_exact_locator(lines: list[str], expected_line: str) -> bool:
    return expected_line in lines


def _first_exact_value(lines: list[str], prefix: str) -> str | None:
    for line in lines:
        if line.startswith(prefix):
            return line[len(prefix) :].strip()
    return None


def _actual_http_statuses(lines: list[str]) -> list[int] | None:
    pattern = re.compile(r"^Received array:\s*\[\s*(\d{3}(?:\s*,\s*\d{3})*)?\s*\]$")
    for line in lines:
        match = pattern.fullmatch(line)
        if match:
            values = [int(value.strip()) for value in (match.group(1) or "").split(",") if value]
            if len(values) <= 10 and all(100 <= value <= 599 for value in values):
                return values
    return None


def _actual_local_url_category(lines: list[str]) -> str | None:
    pattern = re.compile(r'^Received string:\s*"(http://localhost:(?:5173|5175)(?:/[^"\s]*)?)"$')
    for line in lines:
        match = pattern.fullmatch(line)
        if not match:
            continue
        try:
            parsed = urlsplit(match.group(1))
        except ValueError:
            return None
        if parsed.hostname != "localhost" or parsed.port not in {5173, 5175}:
            return None
        if parsed.path == "/login":
            return "login"
        if parsed.path == "/app" or parsed.path.startswith("/app/"):
            return "protected_app"
        return "other_local_path"
    return None


def _start(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    job: WindowsJob,
    on_suspended: Any = None,
    stdin: Any = subprocess.DEVNULL,
):
    process = start_owned_process(
        job,
        command,
        cwd=cwd,
        env=env,
        stdin=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        on_suspended=on_suspended,
    )
    try:
        captured = CapturedOutput()
        thread = threading.Thread(target=_capture, args=(process.stdout, captured), daemon=True)
        thread.start()
    except BaseException:
        try:
            job.close()
        except BaseException:
            pass
        try:
            process.wait(timeout=8)
        except BaseException:
            pass
        raise
    return process, captured, thread


def _stop_job(job: WindowsJob | None, process: subprocess.Popen[bytes] | None) -> None:
    if job is not None:
        job.close()
    if process is not None:
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired as error:
            # Closing a kill-on-close Job Object should terminate every owned member.
            raise RuntimeError(
                "Owned Windows process job did not terminate within its bound"
            ) from error


def _stop_all(jobs: list[tuple[WindowsJob | None, subprocess.Popen[bytes] | None]]) -> None:
    failures: list[Exception] = []
    for job, process in jobs:
        try:
            _stop_job(job, process)
        except Exception as error:
            failures.append(error)
    if failures:
        raise RuntimeError(
            "One or more owned Windows process jobs could not be stopped"
        ) from failures[0]


def _close_job_and_wait_bounded(
    job: WindowsJob,
    process: subprocess.Popen[bytes],
    process_status: dict[str, bool] | None,
) -> tuple[bool, bool]:
    """Close this process's owned job, then verify its process exits within a bound."""
    job_closed = False
    try:
        job.close()
        job_closed = True
    except BaseException:
        pass

    process_exited = False
    try:
        process.wait(timeout=8)
        process_exited = True
    except BaseException:
        pass

    if process_status is not None:
        process_status["terminated"] = job_closed and process_exited
        process_status["job_close_failed"] = (
            process_status.get("job_close_failed", False) or not job_closed
        )
        process_status["process_wait_failed"] = (
            process_status.get("process_wait_failed", False) or not process_exited
        )
    return job_closed, process_exited


def _remove_artifact_root(artifact_root: Path, run_id: str) -> None:
    """Remove only this run's directory created directly under the system temp root."""
    temp_root = Path(tempfile.gettempdir()).resolve()
    target = artifact_root.resolve()
    expected_prefix = f"prooftest-playwright-{run_id}-"
    if target.parent != temp_root or not target.name.startswith(expected_prefix):
        raise RuntimeError("Refusing to remove an artifact directory outside this run's temp path")
    if target.exists():
        shutil.rmtree(target)


def _print_recovery_diagnostic(
    run_id: str | None,
    cleanup_status: str,
    primary_failure: str | None = None,
    secondary_failures: list[str] | None = None,
    *,
    cleanup_report_status: str | None = None,
    artifact_status: str | None = None,
    artifact_path: str | None = None,
) -> None:
    """Print recovery metadata only; never emit captured browser/test output."""
    if run_id is not None:
        print(f"Recovery run ID: {run_id}")
        print(
            "Recovery command: & .\\.venv\\Scripts\\python.exe "
            f"scripts\\run_playwright_e2e.py --cleanup-run-id {run_id}"
        )
    print(f"Cleanup status: {cleanup_status}")
    if cleanup_report_status is not None:
        print(f"Analysis ID report status: {cleanup_report_status}")
    if artifact_status is not None:
        print(f"Artifact cleanup status: {artifact_status}")
    if artifact_path is not None:
        print(f"Artifact directory: {artifact_path}")
    if primary_failure is not None:
        print(f"Primary failure: {primary_failure}")
    for failure in secondary_failures or []:
        print(f"Secondary failure: {failure}")


def _record_failure(
    primary_failure: str | None,
    secondary_failures: list[str],
    failure: str,
) -> str:
    """Keep the first failure primary and retain later failures separately."""
    if primary_failure is None:
        return failure
    secondary_failures.append(failure)
    return primary_failure


def _redact(output: str, url: str, provisioned: dict[str, Any] | None = None) -> str:
    safe = output.replace(url, "[REDACTED DATABASE URL]")
    safe = re.sub(r"postgres(?:ql)?(?:\+[^:/]+)?://[^\s\"'<>]+", "[REDACTED DATABASE URL]", safe)
    if provisioned:
        for record in provisioned.get("sessions", {}).values():
            if isinstance(record, dict):
                token = record.get("session_token")
                if isinstance(token, str) and token:
                    safe = safe.replace(token, "[REDACTED SESSION CREDENTIAL]")
    safe = safe.replace("e2e-source-comment-sentinel-7c2a", "[SOURCE REDACTED]")
    safe = safe.replace("e2e-string-literal-sentinel-7c2a", "[SOURCE REDACTED]")
    safe = safe.replace("e2e_sample_function", "[IDENTIFIER REDACTED]")
    safe = safe.replace("e2e_sample_parameter", "[IDENTIFIER REDACTED]")
    safe = safe.replace("e2e_unused_variable", "[IDENTIFIER REDACTED]")
    return safe


class ProvisionerFailure(RuntimeError):
    """A provisioner failure with a fixed, sanitized category for diagnostics."""

    def __init__(
        self,
        category: str,
        *,
        exception_class: str | None = None,
        additional_categories: tuple[str, ...] = (),
    ) -> None:
        self.category = category
        self.exception_class = exception_class
        self.additional_categories = additional_categories
        super().__init__(category)


def _safe_provisioner_exception_class(output: list[str]) -> str | None:
    """Extract only the provisioner's exact, class-only diagnostic line."""
    prefix = "Playwright test-data operation failed ("
    suffix = ")."
    for line in output:
        if line.startswith(prefix) and line.endswith(suffix):
            exception_class = line[len(prefix) : -len(suffix)]
            if exception_class.isidentifier() and not keyword.iskeyword(exception_class):
                return exception_class
    return None


def _parse_provisioner_response(output: list[str], action: str, run_id: str) -> dict[str, Any]:
    marker_count = sum(line.count(PROVISIONER_RESULT_MARKER) for line in output)
    if marker_count == 0:
        raise ProvisionerFailure("ProvisionerResponseMarkerMissing")
    if marker_count != 1:
        raise ProvisionerFailure("ProvisionerResponseMarkerDuplicate")

    marked_line = next(line for line in output if PROVISIONER_RESULT_MARKER in line)
    if not marked_line.startswith(PROVISIONER_RESULT_MARKER):
        raise ProvisionerFailure("ProvisionerResponseMalformed")
    try:
        result = json.loads(marked_line[len(PROVISIONER_RESULT_MARKER) :])
    except (ValueError, TypeError):
        raise ProvisionerFailure("ProvisionerResponseMalformedJSON") from None

    allowed_keys = PROVISIONER_RESULT_KEYS.get(action)
    if not isinstance(result, dict) or allowed_keys is None:
        raise ProvisionerFailure("ProvisionerResponseInvalidObject")
    if set(result) - allowed_keys:
        raise ProvisionerFailure("ProvisionerResponseInvalidMetadata")
    if result.get("run_id") != run_id:
        raise ProvisionerFailure("ProvisionerReturnedMismatchedRunMetadata")
    return result


def _provisioner_failure_diagnostic(
    error: BaseException,
    process_status: dict[str, bool] | None = None,
) -> str:
    if isinstance(error, ProvisionerFailure):
        details = [error.category]
        if error.exception_class is not None:
            details[0] += f"({error.exception_class})"
        details.extend(error.additional_categories)
    else:
        details = [f"ProvisionerError({type(error).__name__})"]

    if process_status is not None:
        if process_status.get("job_close_failed"):
            details.append("ProvisionerJobObjectCloseFailed")
        if process_status.get("process_wait_failed"):
            details.append("ProvisionerProcessTerminationUnverified")
        if not process_status.get("terminated", True) and not any(
            item in details
            for item in (
                "ProvisionerJobObjectCloseFailed",
                "ProvisionerProcessTerminationUnverified",
            )
        ):
            details.append("ProvisionerTerminationUnverified")
    return "; ".join(dict.fromkeys(details))


def _run_provisioner(
    action: str,
    env: dict[str, str],
    run_id: str,
    pipe_name: str,
    payload: dict[str, Any] | None = None,
    *,
    job: WindowsJob | None = None,
    on_suspended: Any = None,
    process_status: dict[str, bool] | None = None,
):
    command = [str(PYTHON), str(ROOT / "scripts" / "playwright_session_provisioner.py"), action]
    child_env = env.copy()
    child_env["PROOFTEST_E2E_RUN_ID"] = run_id
    child_env["PROOFTEST_E2E_PIPE_NAME"] = pipe_name
    created_job = job is None
    job = job or WindowsJob()
    previously_verified = process_status is None or process_status.get("terminated", True)
    if process_status is not None:
        process_status["terminated"] = False
        process_status.setdefault("job_close_failed", False)
        process_status.setdefault("process_wait_failed", False)
    try:
        process = _start(
            command,
            cwd=ROOT,
            env=child_env,
            job=job,
            on_suspended=on_suspended,
            stdin=subprocess.PIPE if payload is not None else subprocess.DEVNULL,
        )
    except BaseException:
        if created_job:
            job.close()
        raise
    proc, output, reader = process
    current_process_status = {"terminated": False}
    try:
        if payload is not None:
            # Cleanup stdin contains only a run ID and validated analysis IDs.
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
            proc.stdin.close()
        exit_code = proc.wait(timeout=45)
        current_process_status["terminated"] = True
        if process_status is not None:
            process_status["terminated"] = previously_verified
    except subprocess.TimeoutExpired as error:
        job_closed, process_exited = _close_job_and_wait_bounded(job, proc, current_process_status)
        if process_status is not None:
            process_status["terminated"] = (
                previously_verified and current_process_status["terminated"]
            )
            process_status["job_close_failed"] = (
                process_status.get("job_close_failed", False) or not job_closed
            )
            process_status["process_wait_failed"] = (
                process_status.get("process_wait_failed", False) or not process_exited
            )
        additional = tuple(
            category
            for failed, category in (
                (not job_closed, "ProvisionerJobObjectCloseFailed"),
                (not process_exited, "ProvisionerProcessTerminationUnverified"),
            )
            if failed
        )
        raise ProvisionerFailure("ProvisionerTimedOut", additional_categories=additional) from error
    except BaseException as error:
        additional: tuple[str, ...] = ()
        if not current_process_status["terminated"]:
            job_closed, process_exited = _close_job_and_wait_bounded(
                job, proc, current_process_status
            )
            additional = tuple(
                category
                for failed, category in (
                    (not job_closed, "ProvisionerJobObjectCloseFailed"),
                    (not process_exited, "ProvisionerProcessTerminationUnverified"),
                )
                if failed
            )
        if process_status is not None:
            process_status["terminated"] = (
                previously_verified and current_process_status["terminated"]
            )
            if "ProvisionerJobObjectCloseFailed" in additional:
                process_status["job_close_failed"] = True
            if "ProvisionerProcessTerminationUnverified" in additional:
                process_status["process_wait_failed"] = True
        if additional:
            raise ProvisionerFailure(
                "ProvisionerOperationFailed",
                exception_class=type(error).__name__,
                additional_categories=additional,
            ) from error
        raise
    finally:
        reader.join(timeout=3)
        if created_job:
            try:
                job.close()
            except BaseException:
                if process_status is not None:
                    process_status["terminated"] = False
                    process_status["job_close_failed"] = True
    if exit_code != 0:
        raise ProvisionerFailure(
            "ProvisionerReturnedNonZeroExitCode",
            exception_class=_safe_provisioner_exception_class(output),
        )
    return _parse_provisioner_response(output, action, run_id)


def main(argv: list[str] | None = None) -> int:
    try:
        test_title, cleanup_run_id = _parse_runner_args(sys.argv[1:] if argv is None else argv)
    except ValueError:
        print("Unsupported runner arguments.")
        return 2
    if os.name != "nt":
        print("This approved local runner is configured for Windows only.")
        return 2
    if not PYTHON.is_file():
        print("The project virtual-environment Python executable is unavailable.")
        return 2
    password = getpass.getpass("PostgreSQL password for postgres@127.0.0.1:5433/prooftest_test: ")
    try:
        url = _test_database_url(password)
        print("Database target validated: 127.0.0.1:5433/prooftest_test.")
        url_string = _validate_database(url)
    except DatabasePreflightError as error:
        print(error)
        return 2
    except Exception as error:
        print(f"Database target validation failed ({type(error).__name__}).")
        return 2
    finally:
        password = ""
    print("Read-only preflight passed; required schema and Alembic head are present.")
    source_env = os.environ.copy()
    backend_env = _selected_environment(source_env, backend=True)
    backend_env["DATABASE_URL"] = url_string
    frontend_env = _selected_environment(source_env, backend=False)
    if cleanup_run_id is not None:
        recovery_id: str | None = None
        recovery_process_status = {"terminated": True}
        try:
            recovery_id = cleanup_run_id
            recovery_pipe = rf"\\.\pipe\prooftest-ai-recovery-{recovery_id}"
            result = _run_provisioner(
                "cleanup",
                backend_env,
                recovery_id,
                recovery_pipe,
                {"run_id": recovery_id, "analysis_ids": None},
                process_status=recovery_process_status,
            )
        except Exception as error:
            _print_recovery_diagnostic(
                recovery_id,
                "failed",
                "CleanupRecoveryError("
                f"{_provisioner_failure_diagnostic(error, recovery_process_status)})",
            )
            return 1
        if not recovery_process_status["terminated"]:
            status = "verified" if result.get("verified") else "failed"
            failure = _provisioner_failure_diagnostic(
                ProvisionerFailure("ProvisionerTerminationUnverified"),
                recovery_process_status,
            )
            _print_recovery_diagnostic(recovery_id, status, f"CleanupRecoveryError({failure})")
            return 1
        if result.get("verified"):
            print("Cleanup status: verified")
            return 0
        _print_recovery_diagnostic(recovery_id, "failed", "CleanupUnverified")
        return 1
    if not _port_available(8000) or not _port_available(5175):
        print("A required localhost port is occupied; no process was stopped.")
        return 2
    try:
        edge_executable = _resolve_edge_executable(source_environment=source_env)
    except RuntimeError:
        print("A verified Microsoft Edge executable is unavailable.")
        return 2
    run_id = str(uuid4())
    pipe_name = rf"\\.\pipe\prooftest-ai-e2e-{run_id}"
    artifact_root = Path(tempfile.mkdtemp(prefix=f"prooftest-playwright-{run_id}-"))
    frontend_env["PROOFTEST_E2E_ARTIFACT_DIR"] = str(artifact_root)
    node = shutil.which("node", path=frontend_env.get("PATH"))
    if node is None:
        try:
            _remove_artifact_root(artifact_root, run_id)
        except Exception as error:
            _print_recovery_diagnostic(
                run_id,
                "not attempted; artifact removal failed",
                f"ArtifactRemovalError({type(error).__name__})",
                artifact_status="failed",
                artifact_path=str(artifact_root),
            )
            return 1
        print("Node.js is unavailable in the sanitized frontend environment.")
        return 2

    backend = frontend = e2e_process = None
    e2e_code = 1
    channel = ChannelServer(run_id)
    services_job = provisioner_job = e2e_job = None
    pipe_server = None
    provision_attempted = False
    cleanup_status = "not attempted"
    cleanup_report_status = "not checked"
    artifact_status = "not removed"
    primary_failure: str | None = None
    secondary_failures: list[str] = []
    provisioner_process_status = {"terminated": True}
    try:
        services_job = WindowsJob()
        provisioner_job = WindowsJob()
        e2e_job = WindowsJob()
        pipe_server = WindowsNamedPipeServer(
            pipe_name,
            channel.handle,
            e2e_job=e2e_job,
            provisioner_job=provisioner_job,
            expected_node_image=node,
            expected_provisioner_image=getattr(sys, "_base_executable", str(PYTHON)),
        )
        pipe_server.start()
        backend, _, _ = _start(
            [
                str(PYTHON),
                "-m",
                "uvicorn",
                "backend.api.app:app",
                "--host",
                "localhost",
                "--port",
                "8000",
            ],
            cwd=ROOT,
            env=backend_env,
            job=services_job,
        )
        _wait_for(f"{BACKEND_URL}/health", backend, "Backend")
        frontend, _, _ = _start(
            [
                node,
                str(FRONTEND / "node_modules" / "vite" / "bin" / "vite.js"),
                "--host",
                "localhost",
                "--port",
                "5175",
            ],
            cwd=FRONTEND,
            env=frontend_env,
            job=services_job,
        )
        _wait_for(FRONTEND_URL, frontend, "Frontend")
        provision_attempted = True
        metadata = _run_provisioner(
            "create",
            backend_env,
            run_id,
            pipe_name,
            job=provisioner_job,
            on_suspended=lambda process: pipe_server.set_provisioner(process.pid),
            process_status=provisioner_process_status,
        )
        if metadata.get("run_id") != run_id or not channel._provision_result_received:
            raise RuntimeError("Provisioner did not complete private session transfer")
        e2e_env = frontend_env.copy()
        e2e_env["PROOFTEST_E2E_RUN_ID"] = run_id
        e2e_env["PROOFTEST_E2E_PIPE_NAME"] = pipe_name
        e2e_env["PROOFTEST_E2E_EDGE_EXECUTABLE"] = str(edge_executable)
        e2e_process, lines, reader = _start(
            [
                node,
                str(FRONTEND / "e2e" / "run-playwright.mjs"),
                *_playwright_filter_args(test_title),
            ],
            cwd=FRONTEND,
            env=e2e_env,
            job=e2e_job,
        )
        playwright_timed_out = False
        try:
            e2e_code = e2e_process.wait(timeout=300)
        except subprocess.TimeoutExpired:
            e2e_job.close()
            e2e_process.wait(timeout=8)
            reader.join(timeout=3)
            playwright_timed_out = True
            primary_failure = _record_failure(
                primary_failure,
                secondary_failures,
                "TestTimeout",
            )
            if reader.is_alive():
                primary_failure = _record_failure(
                    primary_failure,
                    secondary_failures,
                    "PlaywrightOutputCaptureIncomplete",
                )
            e2e_code = 1
        if not playwright_timed_out and e2e_code != 0:
            reader.join(timeout=3)
            output_capture_incomplete = reader.is_alive()
            safe_diagnostic = (
                "UnknownPlaywrightFailure; CAPTURE_INCOMPLETE"
                if output_capture_incomplete
                else _read_structured_playwright_diagnostics(artifact_root)
            )
            primary_failure = _record_failure(
                primary_failure,
                secondary_failures,
                f"PlaywrightExitCode({e2e_code}); {safe_diagnostic}",
            )
            if output_capture_incomplete:
                primary_failure = _record_failure(
                    primary_failure,
                    secondary_failures,
                    "PlaywrightOutputCaptureIncomplete",
                )
        elif not playwright_timed_out and reader.is_alive():
            reader.join(timeout=3)
            if reader.is_alive():
                primary_failure = _record_failure(
                    primary_failure,
                    secondary_failures,
                    "PlaywrightOutputCaptureIncomplete",
                )
                e2e_code = 1
    except Exception as error:
        primary_failure = _record_failure(
            primary_failure, secondary_failures, f"RunnerError({type(error).__name__})"
        )
    except KeyboardInterrupt:
        primary_failure = _record_failure(
            primary_failure, secondary_failures, "RunnerError(KeyboardInterrupt)"
        )
        e2e_code = 130
    finally:
        if pipe_server is not None:
            try:
                pipe_server.close()
            except BaseException as error:
                primary_failure = _record_failure(
                    primary_failure,
                    secondary_failures,
                    f"IPCShutdownError({type(error).__name__})",
                )
                e2e_code = 1
        if provision_attempted:
            try:
                result = _run_provisioner(
                    "cleanup",
                    backend_env,
                    run_id,
                    pipe_name,
                    {"run_id": run_id, "analysis_ids": channel.analysis_ids},
                    process_status=provisioner_process_status,
                )
                cleanup_status = "verified" if result.get("verified") else "failed"
                if not result.get("verified"):
                    primary_failure = _record_failure(
                        primary_failure, secondary_failures, "CleanupUnverified"
                    )
                    e2e_code = 1
                cleanup_report_status = (
                    "matched" if result.get("reported_ids_match_database") else "mismatch"
                )
                if cleanup_report_status == "mismatch":
                    primary_failure = _record_failure(
                        primary_failure, secondary_failures, "CleanupReportMismatch"
                    )
                    e2e_code = 1
            except BaseException as error:
                cleanup_status = "failed"
                primary_failure = _record_failure(
                    primary_failure,
                    secondary_failures,
                    "CleanupError("
                    f"{_provisioner_failure_diagnostic(error, provisioner_process_status)})",
                )
                e2e_code = 1
        process_shutdown_verified = provisioner_process_status["terminated"]
        if not process_shutdown_verified:
            termination_failure = _provisioner_failure_diagnostic(
                ProvisionerFailure("ProvisionerTerminationUnverified"),
                provisioner_process_status,
            )
            primary_failure = _record_failure(
                primary_failure,
                secondary_failures,
                termination_failure,
            )
            e2e_code = 1
        try:
            _stop_all(
                [
                    (e2e_job, e2e_process),
                    (services_job, frontend),
                    (provisioner_job, None),
                ]
            )
        except BaseException as error:
            process_shutdown_verified = False
            primary_failure = _record_failure(
                primary_failure,
                secondary_failures,
                f"ProcessShutdownError({type(error).__name__})",
            )
            e2e_code = 1
        if backend is not None:
            try:
                backend.wait(timeout=3)
            except subprocess.TimeoutExpired as error:
                process_shutdown_verified = False
                primary_failure = _record_failure(
                    primary_failure,
                    secondary_failures,
                    f"BackendShutdownTimeout({type(error).__name__})",
                )
                e2e_code = 1
            except BaseException as error:
                process_shutdown_verified = False
                primary_failure = _record_failure(
                    primary_failure,
                    secondary_failures,
                    f"BackendShutdownError({type(error).__name__})",
                )
                e2e_code = 1
        if not process_shutdown_verified:
            artifact_status = (
                "unverified; directory intentionally retained because owned process "
                "shutdown was not verified"
            )
            primary_failure = _record_failure(
                primary_failure,
                secondary_failures,
                "ArtifactCleanupUnverified(OwnedProcessShutdownUnverified)",
            )
            e2e_code = 1
        else:
            try:
                _remove_artifact_root(artifact_root, run_id)
                artifact_status = "removed"
            except BaseException as error:
                artifact_status = "failed"
                primary_failure = _record_failure(
                    primary_failure,
                    secondary_failures,
                    f"ArtifactRemovalError({type(error).__name__})",
                )
                e2e_code = 1

    if e2e_code == 0:
        print("Playwright E2E completed; cleanup verified; artifacts removed.")
    else:
        if primary_failure is None:
            primary_failure = f"RunnerExitCode({e2e_code})"
        _print_recovery_diagnostic(
            run_id,
            cleanup_status,
            primary_failure,
            secondary_failures,
            cleanup_report_status=cleanup_report_status,
            artifact_status=artifact_status,
            artifact_path=(str(artifact_root) if artifact_status != "removed" else None),
        )
    return e2e_code


if __name__ == "__main__":
    raise SystemExit(main())
