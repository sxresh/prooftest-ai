from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy.exc import OperationalError

from scripts import playwright_session_provisioner as provisioner
from scripts import run_playwright_e2e as runner
from scripts.playwright_session_provisioner import (
    analysis_report_matches,
    run_identity,
    safe_cli_result,
)
from scripts.run_playwright_e2e import (
    CapturedOutput,
    ChannelServer,
    DatabasePreflightError,
    ProvisionerFailure,
    _edge_executable_candidates,
    _format_structured_playwright_diagnostics,
    _parse_provisioner_response,
    _parse_runner_args,
    _playwright_filter_args,
    _provisioner_failure_diagnostic,
    _redact,
    _resolve_edge_executable,
    _run_provisioner,
    _safe_playwright_failure_diagnostic,
    _safe_provisioner_exception_class,
    _selected_environment,
    _validate_database,
)
from scripts.windows_runtime import (
    WindowsJob,
    WindowsNamedPipeServer,
    send_named_pipe_message,
    start_owned_process,
)

RUN_ID = "9f41bc63-1d8f-46e8-a176-5ba5e3d65011"
TOKEN = "A" * 43
ISOLATED_TEST_TITLE = "authenticated dashboard, workspace, and empty history load"


def test_structured_playwright_report_extracts_allowlisted_failure_details() -> None:
    report = {
        "version": 1,
        "runStatus": "failed",
        "runErrorCount": 0,
        "tests": [
            {
                "title": ISOLATED_TEST_TITLE,
                "file": "e2e/authenticated.spec.mjs",
                "line": 127,
                "column": 1,
                "status": "failed",
                "category": "HistoryHeadingAssertionFailure",
                "failureLine": 140,
                "expectedHttpStatus": 200,
                "actualHttpStatuses": [503],
            }
        ],
    }

    diagnostic = _format_structured_playwright_diagnostics(report)

    assert ISOLATED_TEST_TITLE in diagnostic
    assert "e2e/authenticated.spec.mjs:127:1" in diagnostic
    assert "status=failed" in diagnostic
    assert "category=HistoryHeadingAssertionFailure" in diagnostic
    assert "failure_line=140" in diagnostic
    assert "expected_http_status=200" in diagnostic
    assert "actual_http_statuses=[503]" in diagnostic
    assert "run_status=failed" in diagnostic
    assert "run_error_count=0" in diagnostic


def test_test_database_url_uses_ipv4_loopback_without_altering_password() -> None:
    password = "test password:/?@#"

    url = runner._test_database_url(password)

    assert url.host == "127.0.0.1"
    assert url.port == 5433
    assert url.database == "prooftest_test"
    assert url.username == "postgres"
    assert url.password == password


def test_structured_playwright_report_rejects_unknown_title_and_sensitive_fields() -> None:
    secret = f"{TOKEN} cookie=session-private source=untrusted"
    diagnostic = _format_structured_playwright_diagnostics(
        {
            "version": 1,
            "runStatus": "failed",
            "runErrorCount": 0,
            "tests": [
                {
                    "title": secret,
                    "file": "e2e/authenticated.spec.mjs",
                    "line": 127,
                    "column": 1,
                    "status": "failed",
                    "category": "UnknownFailure",
                    "failureLine": 140,
                    "message": secret,
                }
            ],
        }
    )

    assert diagnostic == "UnknownPlaywrightFailure; STRUCTURED_DIAGNOSTIC_INVALID"
    assert secret not in diagnostic


def test_structured_playwright_report_uses_unknown_category_safely() -> None:
    diagnostic = _format_structured_playwright_diagnostics(
        {
            "version": 1,
            "runStatus": "failed",
            "runErrorCount": 0,
            "tests": [
                {
                    "title": ISOLATED_TEST_TITLE,
                    "file": "e2e/authenticated.spec.mjs",
                    "line": 127,
                    "column": 1,
                    "status": "failed",
                    "category": "UnknownFailure",
                    "failureLine": None,
                }
            ],
        }
    )

    assert f"{ISOLATED_TEST_TITLE} @ e2e/authenticated.spec.mjs:127:1" in diagnostic
    assert "category=UnknownFailure" in diagnostic


@pytest.mark.parametrize(
    ("title", "location"),
    [
        ("analysis, history detail, and all persisted report downloads work", 153),
        ("CSRF and ownership boundaries reject unsafe or foreign requests", 227),
        ("expired sessions are rejected without changing session policy", 276),
        ("logout revokes the session and the old session cannot be reused", 289),
    ],
)
def test_structured_report_accepts_updated_test_declaration_locations(
    title: str, location: int
) -> None:
    diagnostic = _format_structured_playwright_diagnostics(
        {
            "version": 1,
            "runStatus": "passed",
            "runErrorCount": 0,
            "tests": [
                {
                    "title": title,
                    "file": "e2e/authenticated.spec.mjs",
                    "line": location,
                    "column": 1,
                    "status": "passed",
                    "category": "None",
                    "failureLine": None,
                }
            ],
        }
    )

    assert f"{title} @ e2e/authenticated.spec.mjs:{location}:1" in diagnostic


def test_structured_report_rejects_stale_test_declaration_location() -> None:
    report = {
        "version": 1,
        "runStatus": "passed",
        "runErrorCount": 0,
        "tests": [
            {
                "title": "analysis, history detail, and all persisted report downloads work",
                "file": "e2e/authenticated.spec.mjs",
                "line": 150,
                "column": 1,
                "status": "passed",
                "category": "None",
                "failureLine": None,
            }
        ],
    }

    assert _format_structured_playwright_diagnostics(report) == (
        "UnknownPlaywrightFailure; STRUCTURED_DIAGNOSTIC_INVALID"
    )


def test_failed_run_status_is_reported_when_no_test_is_marked_failed() -> None:
    diagnostic = _format_structured_playwright_diagnostics(
        {"version": 1, "runStatus": "failed", "runErrorCount": 0, "tests": []}
    )

    assert "run_status=failed" in diagnostic
    assert "failed_tests=0" in diagnostic
    assert "RUN_LEVEL_FAILURE" in diagnostic
    assert "reported_tests=0" in diagnostic


def test_passing_run_status_with_zero_test_failures_is_not_success_for_nonzero_exit() -> None:
    diagnostic = _format_structured_playwright_diagnostics(
        {"version": 1, "runStatus": "passed", "runErrorCount": 0, "tests": []}
    )

    assert "run_status=passed" in diagnostic
    assert "failed_tests=0" in diagnostic
    assert "PLAYWRIGHT_EXIT_STATUS_MISMATCH" in diagnostic


def test_structured_report_rejects_invalid_or_unbounded_run_error_count() -> None:
    for run_error_count in (-1, 21, True, "1"):
        diagnostic = _format_structured_playwright_diagnostics(
            {
                "version": 1,
                "runStatus": "failed",
                "runErrorCount": run_error_count,
                "tests": [],
            }
        )
        assert diagnostic == "UnknownPlaywrightFailure; STRUCTURED_DIAGNOSTIC_INVALID"


def test_runner_accepts_only_allowlisted_isolated_test_title() -> None:
    assert _parse_runner_args(["--test-title", ISOLATED_TEST_TITLE]) == (
        ISOLATED_TEST_TITLE,
        None,
    )


@pytest.mark.parametrize(
    "args",
    [
        ["--test-title", "another test"],
        ["--test-title", ISOLATED_TEST_TITLE, "--unknown"],
        ["--unknown", "value"],
        ["--test-title"],
    ],
)
def test_runner_rejects_unsupported_arguments(args: list[str]) -> None:
    with pytest.raises(ValueError, match="^Unsupported runner arguments\\.$"):
        _parse_runner_args(args)


def test_runner_forwards_exact_playwright_filter_and_preserves_full_suite() -> None:
    assert _playwright_filter_args(ISOLATED_TEST_TITLE) == ["--grep", ISOLATED_TEST_TITLE]
    assert _playwright_filter_args(None) == []


def test_runner_rejects_unsupported_arguments_before_database_preflight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "argv", ["run_playwright_e2e.py", "--unknown", "value"])
    monkeypatch.setattr(
        runner,
        "_test_database_url",
        lambda _password: pytest.fail("database preflight must not start"),
    )

    assert runner.main() == 2


def test_edge_executable_resolution_returns_canonical_verified_file() -> None:
    with tempfile.TemporaryDirectory() as temporary_directory:
        tmp_path = Path(temporary_directory)
        executable = tmp_path / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        executable.parent.mkdir(parents=True)
        executable.write_bytes(b"MZ\x00\x00test executable")

        resolved = _resolve_edge_executable([executable])

        assert resolved == executable.resolve()


def test_edge_executable_candidates_use_current_windows_install_roots() -> None:
    install_root = Path("C:/Program Files (x86)")
    candidates = _edge_executable_candidates({"ProgramFiles(x86)": str(install_root)})

    assert str(install_root / "Microsoft/Edge/Application/msedge.exe") in candidates


def test_edge_executable_resolution_skips_invalid_candidate_and_uses_valid_one() -> None:
    with tempfile.TemporaryDirectory() as temporary_directory:
        tmp_path = Path(temporary_directory)
        invalid = tmp_path / "not-edge.exe"
        invalid.write_bytes(b"MZ\x00\x00")
        valid = tmp_path / "msedge.exe"
        valid.write_bytes(b"MZ\x00\x00")

        assert _resolve_edge_executable([invalid, valid]) == valid.resolve()


def test_edge_executable_resolution_fails_safely_when_missing_or_invalid() -> None:
    with tempfile.TemporaryDirectory() as temporary_directory:
        tmp_path = Path(temporary_directory)
        missing = tmp_path / "missing" / "msedge.exe"
        wrong_image = tmp_path / "msedge.exe"
        wrong_image.write_bytes(b"not a Windows executable")
        invalid_directory = tmp_path / "directory" / "msedge.exe"
        invalid_directory.mkdir(parents=True)

        for candidate in (missing, wrong_image, invalid_directory, tmp_path / "other.exe"):
            with pytest.raises(RuntimeError) as caught:
                _resolve_edge_executable([candidate])
            assert str(caught.value) == "A verified Microsoft Edge executable could not be located."
            assert str(candidate) not in str(caught.value)


@pytest.fixture
def channel() -> ChannelServer:
    return ChannelServer(RUN_ID)


def _provision_result(run_id: str = RUN_ID) -> dict[str, object]:
    return {
        "action": "provision_result",
        "run_id": run_id,
        "sessions": {role: {"session_token": TOKEN} for role in ("owner", "foreign", "expired")},
    }


def _request(action: str, **values: object) -> dict[str, object]:
    return {"action": action, "run_id": RUN_ID, **values}


class _FakeProvisionerReader:
    def __init__(self) -> None:
        self.join_timeout: float | None = None

    def join(self, timeout: float) -> None:
        self.join_timeout = timeout


class _FakeProvisionerJob:
    def __init__(self, *, fail_close: bool = False) -> None:
        self.fail_close = fail_close
        self.close_calls = 0

    def close(self) -> None:
        self.close_calls += 1
        if self.fail_close:
            raise OSError("sensitive job close message")


class _FakeProvisionerStdin:
    def write(self, _value: bytes) -> None:
        return None

    def close(self) -> None:
        return None


class _FakeProvisionerProcess:
    def __init__(self, actions: list[int | BaseException]) -> None:
        self.actions = list(actions)
        self.wait_timeouts: list[float] = []
        self.stdin = _FakeProvisionerStdin()

    def wait(self, *, timeout: float) -> int:
        self.wait_timeouts.append(timeout)
        action = self.actions.pop(0)
        if isinstance(action, BaseException):
            raise action
        return action


def _mock_provisioner_start(
    monkeypatch: pytest.MonkeyPatch,
    process: _FakeProvisionerProcess,
    output: list[str],
    job: _FakeProvisionerJob,
) -> _FakeProvisionerReader:
    reader = _FakeProvisionerReader()
    monkeypatch.setattr(runner, "WindowsJob", lambda: job)
    monkeypatch.setattr(
        runner,
        "_start",
        lambda *_args, **_kwargs: (process, output, reader),
    )
    return reader


def test_ipc_accepts_one_provisioner_payload_and_one_playwright_retrieval(
    channel: ChannelServer,
) -> None:
    assert channel.handle(_provision_result(), 100, "playwright") == {"ok": False}
    assert channel.handle(_provision_result(), 100, "provisioner") == {"ok": True}
    message = channel.handle(_request("provision"), 200, "playwright")
    assert message["ok"] is True
    assert message["sessions"]["owner"]["session_token"] == TOKEN
    assert channel.handle(_request("provision"), 200, "playwright") == {"ok": False}
    assert channel.handle(_request("provision"), 201, "provisioner") == {"ok": False}


def test_ipc_rejects_malformed_payload_and_wrong_run(channel: ChannelServer) -> None:
    malformed = _provision_result()
    malformed["sessions"] = {"owner": {"session_token": TOKEN}}
    assert channel.handle(malformed, 100, "provisioner") == {"ok": False}
    assert channel.handle(
        _provision_result("8a72c0a6-12e1-4bb9-bda2-ae83e7b2d721"), 100, "provisioner"
    ) == {"ok": False}
    assert channel.sessions is None


def test_analysis_ids_are_run_bound_single_use_and_uuid_validated(
    channel: ChannelServer,
) -> None:
    assert channel.handle(_provision_result(), 100, "provisioner") == {"ok": True}
    assert channel.handle(_request("provision"), 200, "playwright")["ok"] is True
    valid = "an_12345678-1234-4234-8234-123456789abc"
    assert channel.handle(_request("analysis_ids", ids=[valid]), 200, "playwright") == {"ok": True}
    assert channel.analysis_ids == [valid]
    assert channel.handle(_request("analysis_ids", ids=[valid]), 200, "playwright") == {"ok": False}


@pytest.mark.parametrize(
    "message",
    [
        _request("analysis_ids", ids=["an_not-a-uuid"]),
        _request("analysis_ids", ids=["an_12345678-1234-4234-8234-123456789abc"] * 2),
        {"action": "analysis_ids", "run_id": "bad", "ids": []},
    ],
)
def test_analysis_id_transfer_rejects_malformed_duplicate_and_wrong_run(
    channel: ChannelServer, message: dict[str, object]
) -> None:
    channel.handle(_provision_result(), 100, "provisioner")
    channel.handle(_request("provision"), 200, "playwright")
    assert channel.handle(message, 200, "playwright") == {"ok": False}
    assert channel.analysis_ids == []


def test_cli_stdout_allowlist_never_serializes_session_credentials() -> None:
    safe = safe_cli_result(
        "create",
        {
            "run_id": RUN_ID,
            "users": {"owner": str(UUID(int=1)), "foreign": str(UUID(int=2))},
            "session_ids": [str(UUID(int=value)) for value in (3, 4, 5)],
            "sessions": {"owner": {"session_token": TOKEN}},
            "unexpected": TOKEN,
        },
    )
    assert TOKEN not in repr(safe)
    assert set(safe) == {"run_id", "users", "session_ids"}


def test_provisioner_never_prints_credentials_on_stdout_or_stderr(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PROOFTEST_E2E_RUN_ID", RUN_ID)
    monkeypatch.setattr(sys, "argv", ["provisioner", "create"])
    monkeypatch.setattr(
        provisioner,
        "provision",
        lambda _run_id: {
            "run_id": RUN_ID,
            "users": {"owner": str(UUID(int=1)), "foreign": str(UUID(int=2))},
            "session_ids": [str(UUID(int=value)) for value in (3, 4, 5)],
            "session_token": TOKEN,
        },
    )
    assert provisioner.main() == 0
    captured = capsys.readouterr()
    assert TOKEN not in captured.out
    assert TOKEN not in captured.err
    assert captured.out.startswith(provisioner.RESULT_MARKER)
    response_json = captured.out.removeprefix(provisioner.RESULT_MARKER).strip()
    assert TOKEN not in json.dumps(json.loads(response_json))


def test_provisioner_error_does_not_echo_credential_payload(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PROOFTEST_E2E_RUN_ID", RUN_ID)
    monkeypatch.setattr(sys, "argv", ["provisioner", "create"])

    def fail_with_sensitive_message(_run_id: str) -> dict[str, object]:
        raise RuntimeError(f"credential={TOKEN}")

    monkeypatch.setattr(provisioner, "provision", fail_with_sensitive_message)
    assert provisioner.main() == 1
    captured = capsys.readouterr()
    assert TOKEN not in captured.out
    assert TOKEN not in captured.err


def test_runner_environment_does_not_pass_authentication_material() -> None:
    source = {
        "PATH": "safe-path",
        "PROOFTEST_E2E_IPC_KEY": TOKEN,
        "PROOFTEST_E2E_SESSION_TOKEN": TOKEN,
        "DATABASE_URL": "not-copied-to-frontend",
    }
    selected = _selected_environment(source, backend=False)
    assert selected == {"PATH": "safe-path", "PYTHONDONTWRITEBYTECODE": "1"}
    assert TOKEN not in repr(selected)


def test_runner_diagnostics_redact_session_credentials() -> None:
    output = _redact(
        f"failure text {TOKEN}",
        "postgresql://user:password@localhost/db",
        {"sessions": {"owner": {"session_token": TOKEN}}},
    )
    assert TOKEN not in output
    assert "password@" not in output


def test_run_id_recovery_key_is_unique_and_non_secret() -> None:
    issuer, recovered_id = run_identity(RUN_ID)
    assert recovered_id == RUN_ID
    assert issuer == f"https://e2e-{RUN_ID}.prooftest.invalid"
    with pytest.raises(ValueError):
        run_identity("../../not-a-run-id")


def test_cleanup_result_stdout_contains_only_nonsecret_status() -> None:
    result = safe_cli_result(
        "cleanup",
        {"run_id": RUN_ID, "verified": True, "private": TOKEN, "session_token": TOKEN},
    )
    assert result == {"run_id": RUN_ID, "verified": True}
    assert TOKEN not in repr(result)


def test_cleanup_report_verification_handles_empty_run_and_mismatch() -> None:
    analysis_id = UUID("12345678-1234-4234-8234-123456789abc")
    assert analysis_report_matches(set(), set())
    assert analysis_report_matches(None, {analysis_id})
    assert not analysis_report_matches(set(), {analysis_id})
    assert analysis_report_matches({analysis_id}, {analysis_id})


@pytest.mark.parametrize(
    "failure_stage",
    [
        "engine creation",
        "connection establishment",
        "SELECT 1",
        "database identity validation",
        "required-table validation",
        "Alembic revision validation",
    ],
)
def test_database_preflight_reports_failure_stage(
    monkeypatch: pytest.MonkeyPatch, failure_stage: str
) -> None:
    class DriverFailure(Exception):
        pass

    class Result:
        def __init__(self, value: object) -> None:
            self.value = value

        def scalar_one(self) -> object:
            return self.value

        def one(self) -> object:
            return self.value

    class Connection:
        def __enter__(self) -> Connection:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, statement: object) -> Result:
            sql = str(statement)
            if failure_stage == "SELECT 1" and sql == "SELECT 1":
                raise DriverFailure("sensitive diagnostic must not escape")
            if "current_database" in sql:
                if failure_stage == "database identity validation":
                    return Result(("unexpected_database", runner.EXPECTED_USER))
                return Result((runner.EXPECTED_DATABASE, runner.EXPECTED_USER))
            if "version_num" in sql:
                if failure_stage == "Alembic revision validation":
                    return Result("unexpected_revision")
                return Result(runner.EXPECTED_ALEMBIC_REVISION)
            return Result(1)

    class Inspector:
        def get_table_names(self, *, schema: str) -> list[str]:
            assert schema == "public"
            if failure_stage == "required-table validation":
                raise DriverFailure("sensitive table diagnostic must not escape")
            return list(runner.REQUIRED_TABLES)

    class Engine:
        def connect(self) -> Connection:
            if failure_stage == "connection establishment":
                raise DriverFailure("sensitive connection diagnostic must not escape")
            return Connection()

        def dispose(self) -> None:
            return None

    def create_engine(*_args: object, **_kwargs: object) -> Engine:
        if failure_stage == "engine creation":
            raise DriverFailure("sensitive engine diagnostic must not escape")
        return Engine()

    monkeypatch.setattr(runner, "create_engine", create_engine)
    monkeypatch.setattr(runner, "inspect", lambda _connection: Inspector())

    with pytest.raises(DatabasePreflightError) as caught:
        _validate_database(object())  # type: ignore[arg-type]

    assert caught.value.stage == failure_stage
    assert "sensitive" not in str(caught.value)


@pytest.mark.parametrize(
    ("sqlstate", "expected_category"),
    [
        ("28P01", "Authentication error"),
        ("08001", "Connection error"),
        ("22000", "Other database error"),
        (None, "SQLSTATE unavailable"),
        ("bad-state", "SQLSTATE unavailable"),
    ],
)
def test_database_preflight_reports_safe_sqlstate_category(
    monkeypatch: pytest.MonkeyPatch,
    sqlstate: str | None,
    expected_category: str,
) -> None:
    secret = f"{TOKEN} postgresql://user:password@localhost/private"

    class DriverFailure(Exception):
        pass

    original = DriverFailure(secret)
    if sqlstate is not None:
        original.sqlstate = sqlstate  # type: ignore[attr-defined]
    failure = OperationalError(secret, {"credential": secret}, original)

    def fail_engine_creation(*_args: object, **_kwargs: object) -> None:
        raise failure

    monkeypatch.setattr(runner, "create_engine", fail_engine_creation)

    with pytest.raises(DatabasePreflightError) as caught:
        _validate_database(object())  # type: ignore[arg-type]

    diagnostic = str(caught.value)
    assert caught.value.stage == "engine creation"
    assert caught.value.exception_class == "OperationalError"
    if sqlstate is None or sqlstate == "bad-state":
        assert caught.value.sqlstate is None
        assert "SQLSTATE unavailable" in diagnostic
    else:
        normalized_sqlstate = sqlstate.upper()
        assert caught.value.sqlstate == normalized_sqlstate
        assert f"SQLSTATE {normalized_sqlstate}" in diagnostic
    assert expected_category in diagnostic
    assert TOKEN not in diagnostic
    assert "password@" not in diagnostic
    assert "private" not in diagnostic


@pytest.mark.skipif(os.name != "nt", reason="Runner preflight command is Windows-only")
def test_database_preflight_failure_stops_before_services_or_provisioning(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = f"{TOKEN} postgresql://user:password@localhost/private"
    original = RuntimeError(secret)
    original.sqlstate = "08001"  # type: ignore[attr-defined]

    class PythonExecutable:
        @staticmethod
        def is_file() -> bool:
            return True

    monkeypatch.setattr(runner, "PYTHON", PythonExecutable())
    monkeypatch.setattr(runner.getpass, "getpass", lambda _prompt: secret)
    monkeypatch.setattr(runner, "_test_database_url", lambda _password: object())

    def fail_preflight(_url: object) -> str:
        raise DatabasePreflightError("SELECT 1", original)

    monkeypatch.setattr(
        runner,
        "_validate_database",
        fail_preflight,
    )
    monkeypatch.setattr(
        runner, "_port_available", lambda _port: pytest.fail("services must not be checked")
    )
    monkeypatch.setattr(
        runner, "_run_provisioner", lambda *_args, **_kwargs: pytest.fail("must not provision")
    )

    assert runner.main([]) == 2
    output = capsys.readouterr().out
    assert "SELECT 1" in output
    assert "RuntimeError" in output
    assert "SQLSTATE 08001, Connection error" in output
    assert TOKEN not in output
    assert "password@" not in output
    assert "private" not in output


def test_provisioner_diagnostic_extracts_only_exact_identifier() -> None:
    assert (
        _safe_provisioner_exception_class(
            ["other output", "Playwright test-data operation failed (RuntimeError)."]
        )
        == "RuntimeError"
    )


@pytest.mark.parametrize(
    "line",
    [
        "arbitrary output",
        "Playwright test-data operation failed (RuntimeError). extra text",
        "prefix Playwright test-data operation failed (RuntimeError).",
        "Playwright test-data operation failed (not-an-identifier!).",
        "Playwright test-data operation failed (class).",
        f"Playwright test-data operation failed (RuntimeError). token={TOKEN}",
    ],
)
def test_provisioner_diagnostic_rejects_arbitrary_and_secret_lines(line: str) -> None:
    assert _safe_provisioner_exception_class([line]) is None


def test_nonzero_provisioner_exit_reports_safe_child_exception_class(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = f"{TOKEN} postgresql://user:password@localhost/private"
    output = [
        f"arbitrary output containing {secret}",
        "Playwright test-data operation failed (RuntimeError).",
    ]
    process = _FakeProvisionerProcess([9])
    job = _FakeProvisionerJob()
    reader = _mock_provisioner_start(monkeypatch, process, output, job)
    process_status = {"terminated": True}

    with pytest.raises(ProvisionerFailure) as caught:
        _run_provisioner(
            "cleanup",
            {},
            RUN_ID,
            "test-pipe",
            {"run_id": RUN_ID, "analysis_ids": []},
            job=job,
            process_status=process_status,
        )

    diagnostic = _provisioner_failure_diagnostic(caught.value, process_status)
    assert diagnostic == "ProvisionerReturnedNonZeroExitCode(RuntimeError)"
    assert secret not in diagnostic
    assert reader.join_timeout == 3


def test_nonzero_provisioner_exit_without_valid_diagnostic_is_generic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = f"credential={TOKEN}"
    process = _FakeProvisionerProcess([4])
    job = _FakeProvisionerJob()
    _mock_provisioner_start(monkeypatch, process, [secret], job)
    process_status = {"terminated": True}

    with pytest.raises(ProvisionerFailure) as caught:
        _run_provisioner(
            "cleanup",
            {},
            RUN_ID,
            "test-pipe",
            {"run_id": RUN_ID, "analysis_ids": []},
            job=job,
            process_status=process_status,
        )

    diagnostic = _provisioner_failure_diagnostic(caught.value, process_status)
    assert diagnostic == "ProvisionerReturnedNonZeroExitCode"
    assert TOKEN not in diagnostic
    assert "credential" not in diagnostic


@pytest.mark.parametrize(
    ("output", "expected_category"),
    [
        (["PROOFTEST_E2E_RESULT:not JSON"], "ProvisionerResponseMalformedJSON"),
        (
            [f"PROOFTEST_E2E_RESULT:{json.dumps({'run_id': 'different-run'})}"],
            "ProvisionerReturnedMismatchedRunMetadata",
        ),
    ],
)
def test_provisioner_rejects_invalid_json_and_mismatched_metadata(
    monkeypatch: pytest.MonkeyPatch,
    output: list[str],
    expected_category: str,
) -> None:
    process = _FakeProvisionerProcess([0])
    job = _FakeProvisionerJob()
    _mock_provisioner_start(monkeypatch, process, output, job)

    with pytest.raises(ProvisionerFailure) as caught:
        _run_provisioner("cleanup", {}, RUN_ID, "test-pipe", job=job)

    assert _provisioner_failure_diagnostic(caught.value) == expected_category


def test_provisioner_accepts_single_marked_json_with_surrounding_logs() -> None:
    result = {"run_id": RUN_ID, "verified": True}
    output = [
        "harmless startup log",
        f"PROOFTEST_E2E_RESULT:{json.dumps(result, separators=(',', ':'))}",
        "harmless shutdown log",
    ]

    assert _parse_provisioner_response(output, "cleanup", RUN_ID) == result


@pytest.mark.parametrize(
    ("output", "expected_category"),
    [
        (["ordinary output"], "ProvisionerResponseMarkerMissing"),
        (
            [
                f"PROOFTEST_E2E_RESULT:{json.dumps({'run_id': RUN_ID})}",
                f"PROOFTEST_E2E_RESULT:{json.dumps({'run_id': RUN_ID})}",
            ],
            "ProvisionerResponseMarkerDuplicate",
        ),
        (["PROOFTEST_E2E_RESULT:{malformed"], "ProvisionerResponseMalformedJSON"),
        (
            [f"PROOFTEST_E2E_RESULT:{json.dumps({'run_id': RUN_ID, 'private': TOKEN})}"],
            "ProvisionerResponseInvalidMetadata",
        ),
    ],
)
def test_provisioner_rejects_invalid_marked_responses(
    output: list[str], expected_category: str
) -> None:
    with pytest.raises(ProvisionerFailure) as caught:
        _parse_provisioner_response(output, "cleanup", RUN_ID)

    diagnostic = _provisioner_failure_diagnostic(caught.value)
    assert diagnostic == expected_category
    assert TOKEN not in diagnostic


def test_secret_bearing_logs_are_not_in_response_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret_log = f"credential={TOKEN} database=postgresql://user:password@localhost/private"
    output = [secret_log, "PROOFTEST_E2E_RESULT:not JSON", secret_log]
    process = _FakeProvisionerProcess([0])
    job = _FakeProvisionerJob()
    _mock_provisioner_start(monkeypatch, process, output, job)

    with pytest.raises(ProvisionerFailure) as caught:
        _run_provisioner("cleanup", {}, RUN_ID, "test-pipe", job=job)

    diagnostic = _provisioner_failure_diagnostic(caught.value)
    assert diagnostic == "ProvisionerResponseMalformedJSON"
    assert TOKEN not in diagnostic
    assert "postgresql://" not in diagnostic
    assert "password" not in diagnostic


def test_provisioner_timeout_uses_bounded_job_shutdown_and_preserves_cause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timeout = subprocess.TimeoutExpired("provisioner", 45)
    process = _FakeProvisionerProcess([timeout, 0])
    job = _FakeProvisionerJob()
    reader = _mock_provisioner_start(monkeypatch, process, [], job)
    process_status = {"terminated": True}

    with pytest.raises(ProvisionerFailure) as caught:
        _run_provisioner(
            "cleanup",
            {},
            RUN_ID,
            "test-pipe",
            job=job,
            process_status=process_status,
        )

    assert process.wait_timeouts == [45, 8]
    assert job.close_calls == 1
    assert process_status["terminated"] is True
    assert caught.value.__cause__ is timeout
    assert _provisioner_failure_diagnostic(caught.value, process_status) == "ProvisionerTimedOut"
    assert reader.join_timeout == 3


def test_provisioner_timeout_reports_job_close_and_termination_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = _FakeProvisionerProcess(
        [
            subprocess.TimeoutExpired("provisioner", 45),
            subprocess.TimeoutExpired("provisioner", 8),
        ]
    )
    job = _FakeProvisionerJob(fail_close=True)
    _mock_provisioner_start(monkeypatch, process, [], job)
    process_status = {"terminated": True}

    with pytest.raises(ProvisionerFailure) as caught:
        _run_provisioner(
            "cleanup",
            {},
            RUN_ID,
            "test-pipe",
            job=job,
            process_status=process_status,
        )

    diagnostic = _provisioner_failure_diagnostic(caught.value, process_status)
    assert "ProvisionerTimedOut" in diagnostic
    assert "ProvisionerJobObjectCloseFailed" in diagnostic
    assert "ProvisionerProcessTerminationUnverified" in diagnostic
    assert process_status["terminated"] is False
    assert job.close_calls == 1


def _playwright_failed_title(title: str, index: int = 1) -> str:
    return f"  x  {index} e2e\\authenticated.spec.mjs:124:1 › {title} (12ms)"


def test_playwright_failure_diagnostic_recognizes_allowlisted_failed_title() -> None:
    title = "unauthenticated protected routes return to login"

    diagnostic = _safe_playwright_failure_diagnostic([_playwright_failed_title(title)])

    assert "UnknownPlaywrightFailure" in diagnostic
    assert "failed_tests=1" in diagnostic
    assert title in diagnostic


@pytest.mark.parametrize(
    ("error_line", "expected_category"),
    [
        (
            "expect(locator).toBeVisible() failed",
            "TestAssertionFailure; FAILURE_SECTION_NOT_FOUND",
        ),
        ("Test timeout of 45000ms exceeded.", "TestTimeout"),
        ("Error: browserType.launch: launch failed", "BrowserLaunchFailure"),
        ("Error: page.goto: net::ERR_CONNECTION_REFUSED", "NavigationFailure"),
        ("Playwright process could not start (ENOENT).", "TestProcessFailure"),
    ],
)
def test_playwright_failure_diagnostic_classifies_safe_failure_categories(
    error_line: str, expected_category: str
) -> None:
    diagnostic = _safe_playwright_failure_diagnostic([error_line])

    assert diagnostic == expected_category
    assert error_line not in diagnostic


def test_playwright_failure_diagnostic_rejects_arbitrary_and_secret_output() -> None:
    secret_line = f"token={TOKEN} cookie=private session password=secret"
    diagnostic = _safe_playwright_failure_diagnostic(
        [
            secret_line,
            "arbitrary expect(locator).toBeVisible() failed extra",
            "  x  1 e2e\\authenticated.spec.mjs:124:1 › unapproved test title (12ms)",
            "untrusted prefix browserType.launch: embedded malicious text",
        ]
    )

    assert diagnostic == "UnknownPlaywrightFailure; FAILURE_SECTION_NOT_FOUND"
    for secret in (TOKEN, "cookie", "private", "password", "secret", "malicious"):
        assert secret not in diagnostic


def test_playwright_failure_diagnostic_handles_empty_or_incomplete_output() -> None:
    assert (
        _safe_playwright_failure_diagnostic([])
        == "UnknownPlaywrightFailure; FAILURE_SECTION_NOT_FOUND"
    )
    assert (
        _safe_playwright_failure_diagnostic(["  x  1 e2e\\authenticated.spec.mjs:124:1 ›"])
        == "UnknownPlaywrightFailure; FAILURE_SECTION_NOT_FOUND"
    )


def test_playwright_failure_diagnostic_reports_multiple_failed_titles() -> None:
    first = "unauthenticated protected routes return to login"
    second = "logout revokes the session and the old session cannot be reused"

    diagnostic = _safe_playwright_failure_diagnostic(
        [
            _playwright_failed_title(first, 1),
            _playwright_failed_title(second, 2),
            "expect(locator).toBeVisible() failed",
        ]
    )

    assert diagnostic.startswith("TestAssertionFailure; failed_tests=2;")
    assert first in diagnostic
    assert second in diagnostic


def _playwright_failure_header(title: str) -> str:
    return f"  1) e2e\\authenticated.spec.mjs:124:1 \u203a {title}"


@pytest.mark.parametrize(
    ("failure_lines", "expected_details"),
    [
        (
            [
                "expect(received).toContain(expected) // indexOf failed",
                "Expected value: 401",
                "Received array: [403]",
            ],
            "HTTPStatusAssertionFailure; expected_http_status=401; actual_http_statuses=[403]",
        ),
        (
            [
                "expect(page).toHaveURL(expected) failed",
                r"Expected pattern: /\/login$/",
                'Received string: "http://localhost:5175/app?token=private"',
            ],
            "URLAssertionFailure; expected_url_category=login; actual_url_category=protected_app",
        ),
        (
            [
                "expect(locator).toBeVisible() failed",
                "Locator: getByRole('heading', { name: 'Sign in to ProofTest AI' })",
                "Expected: visible",
                "Received: false",
            ],
            "HeadingVisibilityAssertionFailure; expected_heading_visibility=visible; "
            "actual_heading_visibility=not_visible",
        ),
        (
            [
                "expect(locator).toHaveCount(expected) failed",
                "Locator: getByText('Personal workspace')",
                "Expected: 0",
                "Received: 2",
            ],
            "WorkspaceTextCountAssertionFailure; expected_workspace_text_count=0; "
            "actual_workspace_text_count=2",
        ),
    ],
)
def test_playwright_diagnostic_reports_allowlisted_assertion_details(
    failure_lines: list[str], expected_details: str
) -> None:
    title = "unauthenticated protected routes return to login"
    diagnostic = _safe_playwright_failure_diagnostic(
        [
            _playwright_failed_title(title),
            _playwright_failure_header(title),
            *failure_lines,
            f"token={TOKEN} source=private SQL=SELECT private_value",
        ]
    )

    assert expected_details in diagnostic
    assert TOKEN not in diagnostic
    assert "private" not in diagnostic
    assert "SELECT" not in diagnostic


def test_playwright_assertion_details_require_recognized_test_and_matcher() -> None:
    diagnostic = _safe_playwright_failure_diagnostic(
        [
            _playwright_failure_header("unapproved test title"),
            "expect(received).toContain(expected) // indexOf failed",
            "Expected value: 401",
            "Received array: [403]",
        ]
    )

    assert diagnostic == "TestAssertionFailure; TEST_TITLE_NOT_ASSOCIATED"
    assert "HTTPStatusAssertionFailure" not in diagnostic


def test_playwright_failure_diagnostic_bounds_lines_and_line_length() -> None:
    title_line = _playwright_failed_title("unauthenticated protected routes return to login")
    diagnostic = _safe_playwright_failure_diagnostic(
        [title_line, *("untrusted filler" for _ in range(100))]
    )
    oversized_line = "x" * 10_000 + " Error: expect(locator).toBeVisible()"

    assert diagnostic == "UnknownPlaywrightFailure; CAPTURE_INCOMPLETE"
    assert (
        _safe_playwright_failure_diagnostic([oversized_line])
        == "UnknownPlaywrightFailure; CAPTURE_INCOMPLETE"
    )


def test_playwright_failure_diagnostic_reports_unrecognized_assertion_reason() -> None:
    title = "unauthenticated protected routes return to login"
    diagnostic = _safe_playwright_failure_diagnostic(
        [
            _playwright_failed_title(title),
            _playwright_failure_header(title),
            "expect(locator).toBeClickable() failed",
            "Expected: clickable",
            "Received: false",
        ]
    )

    assert "TestAssertionFailure" in diagnostic
    assert "ASSERTION_PATTERN_UNRECOGNIZED" in diagnostic


def test_capture_marks_output_truncation_without_retaining_unbounded_lines() -> None:
    class _Pipe:
        def __init__(self) -> None:
            self.remaining = [b"safe diagnostic fixture\n"] * 101

        def readline(self) -> bytes:
            return self.remaining.pop(0) if self.remaining else b""

    captured = CapturedOutput()
    runner._capture(_Pipe(), captured)

    assert len(captured) == 100
    assert captured.truncated is True
    assert (
        _safe_playwright_failure_diagnostic(captured)
        == "UnknownPlaywrightFailure; CAPTURE_INCOMPLETE"
    )


@pytest.mark.skipif(os.name != "nt", reason="Windows named-pipe authorization")
def test_named_pipe_rejects_same_user_process_outside_runner_job() -> None:
    pipe_name = rf"\\.\pipe\prooftest-security-{UUID(RUN_ID)}"
    channel = ChannelServer(RUN_ID)
    e2e_job = WindowsJob()
    provisioner_job = WindowsJob()
    server = WindowsNamedPipeServer(
        pipe_name,
        channel.handle,
        e2e_job=e2e_job,
        provisioner_job=provisioner_job,
        expected_node_image=shutil.which("node") or "node.exe",
        expected_provisioner_image=getattr(sys, "_base_executable", sys.executable),
    )
    server.start()
    assert server.thread.is_alive()
    local_outsider = send_named_pipe_message(pipe_name, {"action": "provision", "run_id": RUN_ID})
    assert local_outsider == {"ok": False}
    provision_code = (
        "from scripts.windows_runtime import send_named_pipe_message\n"
        "import json, sys\n"
        "message = json.load(sys.stdin)\n"
        f"print(send_named_pipe_message({pipe_name!r}, message)['ok'])\n"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path.cwd())

    def remember_pid(process: subprocess.Popen[bytes]) -> None:
        server.set_provisioner(process.pid)

    process = start_owned_process(
        provisioner_job,
        [sys.executable, "-c", provision_code],
        cwd=Path.cwd(),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        on_suspended=remember_pid,
    )
    try:
        provision_message = {
            "action": "provision_result",
            "run_id": RUN_ID,
            "sessions": {
                role: {"session_token": TOKEN} for role in ("owner", "foreign", "expired")
            },
        }
        stdout, _ = process.communicate(
            input=json.dumps(provision_message).encode("utf-8"), timeout=15
        )
        assert process.returncode == 0, (
            f"{stdout.decode('ascii', errors='replace')} "
            f"server_alive={server.thread.is_alive()} "
            f"native_error={server.runtime_error_code}"
        )
        assert stdout.strip() == b"True"
        assert channel._provision_result_received

        node = shutil.which("node")
        assert node is not None
        node_code = (
            "const net=require('node:net');"
            f"const s=net.createConnection({pipe_name!r});"
            "let b='';"
            "s.on('error',()=>{});"
            f"s.on('connect',()=>s.write(JSON.stringify({{action:'provision',run_id:{RUN_ID!r}}})+'\\n'));"
            "s.on('data',c=>{b+=c.toString();const i=b.indexOf('\\n');if(i<0)return;"
            "const r=JSON.parse(b.slice(0,i));"
            "process.stdout.write(String(r.ok&&r.sessions.owner.session_token.length===43));"
            "s.write('{\"ack\":true}\\n');});"
        )
        node_process = start_owned_process(
            e2e_job,
            [node, "-e", node_code],
            cwd=Path.cwd(),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        node_output, _ = node_process.communicate(timeout=15)
        assert node_process.returncode == 0, node_output.decode("utf-8", errors="replace")
        assert node_output.strip() == b"true"
        assert channel._provision_retrieved
    finally:
        server.close()
        e2e_job.close()
        provisioner_job.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object behavior")
def test_job_object_terminates_owned_process_tree() -> None:
    child_code = "import time; time.sleep(60)"
    parent_code = (
        "import subprocess,sys,time; "
        f"p=subprocess.Popen([sys.executable,'-c',{child_code!r}]); "
        "print(p.pid,flush=True); time.sleep(60)"
    )
    job = WindowsJob()
    process = start_owned_process(
        job,
        [sys.executable, "-c", parent_code],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert process.stdout is not None
    child_pid = int(process.stdout.readline())
    child_handle = ctypes.windll.kernel32.OpenProcess(0x00100000, False, child_pid)
    assert child_handle
    try:
        job.close()
        process.wait(timeout=8)
        assert ctypes.windll.kernel32.WaitForSingleObject(child_handle, 5000) == 0
    finally:
        ctypes.windll.kernel32.CloseHandle(child_handle)


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object behavior")
def test_startup_failure_after_assignment_cleans_suspended_process() -> None:
    job = WindowsJob()

    def fail_after_assignment(_process: subprocess.Popen[bytes]) -> None:
        raise RuntimeError("intentional lifecycle test failure")

    with pytest.raises(RuntimeError, match="intentional"):
        start_owned_process(job, [sys.executable, "-c", "pass"], on_suspended=fail_after_assignment)
    job.close()
