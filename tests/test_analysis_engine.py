"""Unit tests for static Python source analysis."""

import io
import json
import multiprocessing
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from backend.analysis_engine import (
    AnalysisConfig,
    AnalysisWorkerError,
    RuffStatus,
    SourceTooLargeError,
    analyze_source,
)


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


@pytest.mark.skipif(shutil.which("ruff") is None, reason="Ruff executable is unavailable")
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
