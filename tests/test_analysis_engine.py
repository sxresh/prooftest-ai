"""Unit tests for static Python source analysis."""

import io
import json
import multiprocessing
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

import backend.analysis_engine as analysis_engine
from backend.analysis_engine import (
    AnalysisConfig,
    AnalysisWorkerError,
    Finding,
    RuffStatus,
    SourceTooLargeError,
    analyze_source,
)


class FakeMonotonicClock:
    def __init__(self, value: float = 0.0) -> None:
        self.value = value
        self.read_values: list[float] = []

    def __call__(self) -> float:
        if self.read_values:
            self.value = self.read_values.pop(0)
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds

    def sleep(self, seconds: float) -> None:
        self.advance(seconds)


class FakeProcess:
    def __init__(self, command: list[str], *, output: bytes = b"[]", returncode: int = 0) -> None:
        self.args = command
        self.stdout = io.BytesIO(output)
        self.returncode = returncode

    def poll(self) -> int:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode

    def terminate(self) -> None:
        self.returncode = -15

    def kill(self) -> None:
        self.returncode = -9


def test_valid_source_is_parsed_without_findings(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_popen(command: list[str], **kwargs: Any) -> FakeProcess:
        assert kwargs["shell"] is False
        return FakeProcess(command)

    monkeypatch.setattr("backend.analysis_engine.subprocess.Popen", fake_popen)
    result = analyze_source(
        '"""A documented module."""\n\ndef add(a, b):\n    """Add two values."""\n    return a + b\n'
    )

    assert result.ruff_status is RuffStatus.COMPLETED
    assert result.findings == ()
    assert result.findings_truncated is False


def test_syntax_error_is_reported_without_running_ruff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise AssertionError("Ruff must not run for invalid Python syntax")

    monkeypatch.setattr("backend.analysis_engine.subprocess.Popen", unexpected_run)
    result = analyze_source("def broken(:\n    pass\n", "src/broken.py")

    assert result.ruff_status is RuffStatus.SKIPPED_SYNTAX_ERROR
    assert len(result.findings) == 1
    finding = result.findings[0]
    assert finding.rule_id == "PY-SYNTAX"
    assert finding.severity == "error"
    assert finding.line_number == 1
    assert finding.column_number >= 1
    assert finding.source_location.startswith("src/broken.py:1:")
    assert finding.origin == "python_ast"


def test_empty_source_returns_a_finding_without_running_ruff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise AssertionError("Ruff must not run for empty source")

    monkeypatch.setattr("backend.analysis_engine.subprocess.Popen", unexpected_run)
    result = analyze_source(" \n\t")

    assert result.ruff_status is RuffStatus.SKIPPED_EMPTY
    assert len(result.findings) == 1
    assert result.findings[0].rule_id == "INPUT000"
    assert result.findings[0].source_location == "source.py:1:1"


def test_ruff_finding_is_normalized_and_temp_file_is_cleaned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Path] = {}

    def fake_popen(args: list[str], **kwargs: Any) -> FakeProcess:
        command = args
        source_path = Path(command[-1])
        captured["source_path"] = source_path
        assert source_path.exists()
        assert source_path.read_text(encoding="utf-8") == "import os\n"
        assert "--isolated" in command
        assert "--no-cache" in command
        assert "--cache-dir" in command
        cache_directory = Path(command[command.index("--cache-dir") + 1])
        assert cache_directory.parent == source_path.parent
        assert "--output-format" in command
        assert "json" in command
        assert kwargs["shell"] is False
        assert kwargs["stdout"] is subprocess.PIPE
        assert kwargs["stderr"] is subprocess.DEVNULL
        diagnostics = [
            {
                "code": "F401",
                "message": "`os` imported but unused",
                "location": {"row": 1, "column": 8},
                "filename": str(source_path),
            }
        ]
        return FakeProcess(command, output=json.dumps(diagnostics).encode(), returncode=1)

    monkeypatch.setattr("backend.analysis_engine.subprocess.Popen", fake_popen)
    result = analyze_source("import os\n", "src/example.py")

    assert result.ruff_status is RuffStatus.COMPLETED
    assert len(result.findings) == 1
    finding = result.findings[0]
    assert finding.rule_id == "F401"
    assert finding.title.startswith("F401:")
    assert finding.description == "`os` imported but unused"
    assert finding.severity == "warning"
    assert finding.line_number == 1
    assert finding.column_number == 8
    assert finding.source_location == "src/example.py:1:8"
    assert finding.origin == "ruff"
    assert not captured["source_path"].exists()
    assert not captured["source_path"].parent.exists()


@pytest.mark.skipif(
    shutil.which(analysis_engine._ruff_command("ruff")) is None,
    reason="Ruff executable is unavailable",
)
def test_installed_ruff_reports_a_real_finding() -> None:
    result = analyze_source("import os\n")

    assert result.ruff_status is RuffStatus.COMPLETED
    assert any(finding.rule_id == "F401" for finding in result.findings)


def test_oversized_source_is_rejected_before_ruff_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise AssertionError("Ruff must not run for oversized source")

    monkeypatch.setattr("backend.analysis_engine.subprocess.Popen", unexpected_run)
    config = AnalysisConfig(max_source_bytes=4)

    with pytest.raises(SourceTooLargeError, match="byte limit"):
        analyze_source("12345", config=config)


def test_source_line_limit_is_enforced_before_ruff_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise AssertionError("Ruff must not run for oversized source")

    monkeypatch.setattr("backend.analysis_engine.subprocess.Popen", unexpected_run)
    config = AnalysisConfig(max_source_lines=1)

    with pytest.raises(SourceTooLargeError, match="line limit"):
        analyze_source("first_line\nsecond_line\n", config=config)


def test_null_byte_is_handled_as_a_parse_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise AssertionError("Ruff must not run when AST parsing fails")

    monkeypatch.setattr("backend.analysis_engine.subprocess.Popen", unexpected_run)
    result = analyze_source("\x00")

    assert result.ruff_status is RuffStatus.SKIPPED_SYNTAX_ERROR
    assert len(result.findings) == 1
    assert result.findings[0].rule_id in {"PY-SYNTAX", "PY-PARSE"}


def test_source_is_never_executed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    marker = tmp_path / "source-was-executed.txt"
    source = f"open({str(marker)!r}, 'w').write('executed')\n"

    def fake_popen(command: list[str], **kwargs: Any) -> FakeProcess:
        return FakeProcess(command)

    monkeypatch.setattr("backend.analysis_engine.subprocess.Popen", fake_popen)
    analyze_source(source)

    assert not marker.exists()


def test_missing_ruff_is_reported_without_losing_ast_findings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing_ruff(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError

    monkeypatch.setattr("backend.analysis_engine.subprocess.Popen", missing_ruff)
    result = analyze_source("def undocumented():\n    return 1\n")

    assert result.ruff_status is RuffStatus.UNAVAILABLE
    assert result.ruff_message == "Ruff executable was not found."
    assert any(finding.rule_id == "AST100" for finding in result.findings)


def test_function_docstring_finding_has_all_normalized_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_popen(command: list[str], **kwargs: Any) -> FakeProcess:
        return FakeProcess(command)

    monkeypatch.setattr("backend.analysis_engine.subprocess.Popen", fake_popen)
    result = analyze_source("def calculate():\n    return 42\n")

    finding = result.findings[0]
    assert finding.rule_id == "AST100"
    assert finding.title == "Function 'calculate' has no docstring"
    assert finding.description
    assert finding.severity == "info"
    assert finding.line_number == 1
    assert finding.column_number == 1
    assert finding.source_location == "source.py:1:1"
    assert finding.origin == "python_ast"


def test_ast_timeout_terminates_and_reaps_worker() -> None:
    with pytest.raises(AnalysisWorkerError) as captured:
        analyze_source(
            '"""module"""\n',
            config=AnalysisConfig(ast_timeout_seconds=0.001),
        )

    assert captured.value.code == "ast_timeout"
    assert captured.value.worker_pid is not None
    assert all(
        child.pid != captured.value.worker_pid for child in multiprocessing.active_children()
    )


def test_ruff_excessive_output_is_reported_without_partial_findings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def excessive_popen(command: list[str], **kwargs: Any) -> FakeProcess:
        return FakeProcess(command, output=b"[" + b" " * 4096, returncode=0)

    monkeypatch.setattr("backend.analysis_engine.subprocess.Popen", excessive_popen)
    result = analyze_source(
        '"""module"""\n',
        config=AnalysisConfig(max_ruff_output_bytes=64),
    )

    assert result.ruff_status is RuffStatus.FAILED
    assert "output exceeded the 64-byte limit" in (result.ruff_message or "")
    assert result.findings == ()


def test_normal_analysis_keeps_ast_and_ruff_findings(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_popen(command: list[str], **kwargs: Any) -> FakeProcess:
        output = json.dumps(
            [{"code": "F401", "message": "unused import", "location": {"row": 1, "column": 8}}]
        ).encode()
        return FakeProcess(command, output=output, returncode=1)

    monkeypatch.setattr("backend.analysis_engine.subprocess.Popen", fake_popen)
    result = analyze_source("import os\ndef undocumented():\n    return os.name\n")

    assert result.ruff_status is RuffStatus.COMPLETED
    assert {finding.rule_id for finding in result.findings} == {"AST100", "F401"}


def _sample_ast_finding() -> Finding:
    return Finding(
        rule_id="AST100",
        title="Function 'f' has no docstring",
        description="Add a docstring.",
        severity="info",
        line_number=1,
        column_number=1,
        source_location="source.py:1:1",
        origin="python_ast",
    )


def test_ast_and_ruff_receive_one_shared_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = FakeMonotonicClock(100.0)
    monkeypatch.setattr(analysis_engine, "_monotonic", clock)
    ast_finding = _sample_ast_finding()
    ruff_finding = Finding(
        rule_id="F401",
        title="F401: unused import",
        description="unused import",
        severity="warning",
        line_number=1,
        column_number=1,
        source_location="source.py:1:1",
        origin="ruff",
    )
    deadlines: list[float] = []

    def fake_ast(_source, _name, _config, *, deadline):
        deadlines.append(deadline)
        clock.advance(2.0)
        return analysis_engine._AstResult((ast_finding,))

    def fake_ruff(_source, _name, _config, *, deadline):
        deadlines.append(deadline)
        assert clock.value == 102.0
        return analysis_engine._RuffResult((ruff_finding,), RuffStatus.COMPLETED)

    monkeypatch.setattr(analysis_engine, "_parse_in_worker", fake_ast)
    monkeypatch.setattr(analysis_engine, "_run_ruff", fake_ruff)

    result = analyze_source("pass\n", config=AnalysisConfig(analysis_timeout_seconds=5.0))

    assert deadlines == [105.0, 105.0]
    assert {finding.origin for finding in result.findings} == {"python_ast", "ruff"}
    assert result.ruff_status is RuffStatus.COMPLETED


def test_completed_ast_is_kept_when_aggregate_budget_expires_before_ruff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeMonotonicClock(0.0)
    monkeypatch.setattr(analysis_engine, "_monotonic", clock)
    ast_finding = _sample_ast_finding()

    def completed_ast(_source, _name, _config, *, deadline):
        clock.value = deadline - 0.1
        # Simulate scheduling delay after AST completed but before Ruff can start.
        clock.read_values.append(deadline)
        return analysis_engine._AstResult((ast_finding,))

    def unexpected_ruff(*_args, **_kwargs):
        raise AssertionError("Ruff must not launch after the aggregate deadline")

    monkeypatch.setattr(analysis_engine, "_parse_in_worker", completed_ast)
    monkeypatch.setattr(subprocess, "Popen", unexpected_ruff)

    result = analyze_source("pass\n", config=AnalysisConfig(analysis_timeout_seconds=5.0))

    assert result.findings == (ast_finding,)
    assert result.ruff_status is RuffStatus.TIMED_OUT
    assert result.ruff_message == "Ruff analysis exceeded its time limit."


@pytest.mark.parametrize(
    ("ast_timeout", "analysis_timeout"),
    [(0.25, 5.0), (5.0, 0.25)],
)
def test_ast_worker_timeout_uses_effective_deadline_and_cleans_up_worker(
    monkeypatch: pytest.MonkeyPatch,
    ast_timeout: float,
    analysis_timeout: float,
) -> None:
    clock = FakeMonotonicClock()
    monkeypatch.setattr(analysis_engine, "_monotonic", clock)
    observed: dict[str, Any] = {}

    class Receiver:
        def poll(self, timeout: float) -> bool:
            observed["poll_timeout"] = timeout
            clock.advance(timeout)
            return False

        def close(self) -> None:
            observed["receiver_closed"] = True

    class Sender:
        def close(self) -> None:
            observed["sender_closed"] = True

    class Worker:
        pid: int | None = None

        def __init__(self) -> None:
            self.alive = False

        def start(self) -> None:
            self.pid = 12345
            self.alive = True

        def join(self, timeout: float | None = None) -> None:
            observed.setdefault("joins", []).append(timeout)

        def is_alive(self) -> bool:
            return self.alive

        def terminate(self) -> None:
            observed["terminated"] = True
            self.alive = False

        def kill(self) -> None:
            observed["killed"] = True
            self.alive = False

        def close(self) -> None:
            observed["worker_closed"] = True

    worker = Worker()

    class Context:
        def Pipe(self, *, duplex: bool):
            assert duplex is False
            return Receiver(), Sender()

        def Process(self, *, target, args, daemon):
            assert daemon is True
            return worker

    monkeypatch.setattr(analysis_engine.multiprocessing, "get_context", lambda _name: Context())

    with pytest.raises(AnalysisWorkerError) as captured:
        analyze_source(
            "pass\n",
            config=AnalysisConfig(
                ast_timeout_seconds=ast_timeout,
                analysis_timeout_seconds=analysis_timeout,
            ),
        )

    assert captured.value.code == "ast_timeout"
    assert observed["poll_timeout"] == pytest.approx(0.25)
    assert observed["terminated"] is True
    assert observed["worker_closed"] is True
    assert observed["receiver_closed"] is True
    assert observed["sender_closed"] is True


@pytest.mark.parametrize("timeout", [0.0, -1.0, float("inf"), float("nan")])
def test_aggregate_timeout_configuration_must_be_finite_and_positive(timeout: float) -> None:
    with pytest.raises(ValueError, match="analysis_timeout_seconds"):
        AnalysisConfig(analysis_timeout_seconds=timeout)


def test_ruff_stage_cap_remains_an_upper_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = FakeMonotonicClock()
    monkeypatch.setattr(analysis_engine, "_monotonic", clock)
    monkeypatch.setattr(analysis_engine, "_sleep", clock.sleep)

    class HangingProcess(FakeProcess):
        def __init__(self, command: list[str]) -> None:
            super().__init__(command)
            self.returncode = None
            self.terminated = False

        def poll(self) -> int | None:
            return self.returncode

        def terminate(self) -> None:
            self.terminated = True
            self.returncode = -15

    process: HangingProcess | None = None

    def fake_popen(command: list[str], **_kwargs: Any) -> HangingProcess:
        nonlocal process
        process = HangingProcess(command)
        return process

    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    result = analysis_engine._run_ruff(
        "pass\n",
        "source.py",
        AnalysisConfig(ruff_timeout_seconds=0.25, analysis_timeout_seconds=5.0),
        deadline=10.0,
    )

    assert result.status is RuffStatus.TIMED_OUT
    assert process is not None and process.terminated
    assert clock.value >= 0.25
    assert clock.value < 0.27


def test_ruff_cleanup_handoff_owns_blocked_reader_and_all_resources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeMonotonicClock()
    monkeypatch.setattr(analysis_engine, "_monotonic", clock)
    monkeypatch.setattr(analysis_engine, "_sleep", clock.sleep)
    release_reader = threading.Event()
    reader_started = threading.Event()

    class BlockingStdout:
        closed = False

        def read(self, _size: int) -> bytes:
            reader_started.set()
            release_reader.wait()
            return b""

        def close(self) -> None:
            self.closed = True

    class StubbornProcess:
        def __init__(self, command: list[str], cwd: str) -> None:
            self.args = command
            self.returncode: int | None = None
            self.stdout = BlockingStdout()
            self.wait_timeouts: list[float | None] = []
            self.cwd = cwd

        def poll(self) -> int | None:
            return self.returncode

        def terminate(self) -> None:
            pass

        def kill(self) -> None:
            self.returncode = -9

        def wait(self, timeout: float | None = None) -> int:
            self.wait_timeouts.append(timeout)
            raise subprocess.TimeoutExpired(self.args, timeout)

    processes: list[StubbornProcess] = []

    def fake_popen(command: list[str], *, cwd: str, **_kwargs: Any) -> StubbornProcess:
        process = StubbornProcess(command, cwd)
        processes.append(process)
        return process

    guardians: list[Any] = []
    real_guardian = analysis_engine._RuffCleanupGuardian

    class TrackingGuardian(real_guardian):
        def __init__(self) -> None:
            super().__init__()
            guardians.append(self)

    def completed_ast(_source, _name, _config, *, deadline):
        clock.value = deadline - 0.01
        return analysis_engine._AstResult((_sample_ast_finding(),))

    monkeypatch.setattr(analysis_engine, "_RuffCleanupGuardian", TrackingGuardian)
    monkeypatch.setattr(analysis_engine, "_parse_in_worker", completed_ast)
    monkeypatch.setattr(subprocess, "Popen", fake_popen)

    result = analyze_source("pass\n", config=AnalysisConfig(analysis_timeout_seconds=0.1))

    assert result.ruff_status is RuffStatus.TIMED_OUT
    assert result.findings == (_sample_ast_finding(),)
    assert reader_started.is_set()
    assert len(processes) == 1
    process = processes[0]
    assert process.wait_timeouts == [0.2, 0.2]
    assert all(timeout is not None and timeout <= 0.2 for timeout in process.wait_timeouts)
    assert len(guardians) == 1
    guardian = guardians[0]
    assert guardian._resources is not None
    owned_process, owned_reader, owned_stdout, owned_temporary_directory = guardian._resources
    assert owned_process is process
    assert owned_reader.is_alive()
    assert owned_stdout is process.stdout
    assert owned_temporary_directory.name == process.cwd

    release_reader.set()
    guardian._thread.join(timeout=2.0)

    assert not guardian._thread.is_alive()
    assert not owned_reader.is_alive()
    assert process.stdout.closed
    assert not Path(process.cwd).exists()


def test_ruff_without_shell_activation(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python"))
    cli = tmp_path / ("ruff.exe" if os.name == "nt" else "ruff")
    assert analysis_engine._ruff_command("ruff") == "ruff"
    cli.touch()
    assert analysis_engine._ruff_command("ruff") == str(cli)
    assert analysis_engine._ruff_command("custom") == "custom"
