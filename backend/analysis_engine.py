"""Static Python source analysis using the AST module and Ruff's CLI."""

from __future__ import annotations

import ast
import json
import math
import multiprocessing
import os
import pickle
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path, PureWindowsPath
from typing import Any

from backend.languages import SUFFIXES

DEFAULT_MAX_SOURCE_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_SOURCE_LINES = 50_000
DEFAULT_MAX_FINDINGS = 100
DEFAULT_RUFF_TIMEOUT_SECONDS = 5.0
DEFAULT_AST_TIMEOUT_SECONDS = 5.0
DEFAULT_ANALYSIS_TIMEOUT_SECONDS = 5.0
DEFAULT_MAX_RUFF_OUTPUT_BYTES = 1024 * 1024
_monotonic = time.monotonic


def _ruff_command(executable: str) -> str:
    """Prefer the interpreter's installed CLI even without shell activation."""
    if executable == "ruff" and sys.prefix != sys.base_prefix:
        local = Path(sys.executable).with_name("ruff.exe" if os.name == "nt" else "ruff")
        if local.is_file():
            return str(local)
    return executable


_sleep = time.sleep


class AnalysisInputError(ValueError):
    """Raised when source or source metadata is not supported."""


class SourceTooLargeError(AnalysisInputError):
    """Raised when source exceeds an approved size or line limit."""


class AnalysisWorkerError(RuntimeError):
    """Raised when isolated AST parsing times out or fails."""

    def __init__(self, code: str, message: str, worker_pid: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.worker_pid = worker_pid


class RuffStatus(str, Enum):
    """Outcome of the optional Ruff subprocess invocation."""

    COMPLETED = "completed"
    SKIPPED_EMPTY = "skipped_empty"
    SKIPPED_SYNTAX_ERROR = "skipped_syntax_error"
    UNAVAILABLE = "unavailable"
    TIMED_OUT = "timed_out"
    FAILED = "failed"


@dataclass(frozen=True)
class AnalysisConfig:
    """Resource limits and executable selection for one analysis request."""

    max_source_bytes: int = DEFAULT_MAX_SOURCE_BYTES
    max_source_lines: int = DEFAULT_MAX_SOURCE_LINES
    max_findings: int = DEFAULT_MAX_FINDINGS
    ruff_timeout_seconds: float = DEFAULT_RUFF_TIMEOUT_SECONDS
    ast_timeout_seconds: float = DEFAULT_AST_TIMEOUT_SECONDS
    max_ruff_output_bytes: int = DEFAULT_MAX_RUFF_OUTPUT_BYTES
    ruff_executable: str = "ruff"
    analysis_timeout_seconds: float = DEFAULT_ANALYSIS_TIMEOUT_SECONDS

    def __post_init__(self) -> None:
        if self.max_source_bytes < 1:
            raise ValueError("max_source_bytes must be positive")
        if self.max_source_lines < 1:
            raise ValueError("max_source_lines must be positive")
        if self.max_findings < 1:
            raise ValueError("max_findings must be positive")
        if not math.isfinite(self.ruff_timeout_seconds) or self.ruff_timeout_seconds <= 0:
            raise ValueError("ruff_timeout_seconds must be a finite positive number")
        if not math.isfinite(self.ast_timeout_seconds) or self.ast_timeout_seconds <= 0:
            raise ValueError("ast_timeout_seconds must be a finite positive number")
        if not math.isfinite(self.analysis_timeout_seconds) or self.analysis_timeout_seconds <= 0:
            raise ValueError("analysis_timeout_seconds must be a finite positive number")
        if self.max_ruff_output_bytes < 1:
            raise ValueError("max_ruff_output_bytes must be positive")
        if not self.ruff_executable.strip():
            raise ValueError("ruff_executable must not be empty")


@dataclass(frozen=True)
class Finding:
    """Normalized, source-located static-analysis finding."""

    rule_id: str
    title: str
    description: str
    severity: str
    line_number: int
    column_number: int
    source_location: str
    origin: str


@dataclass(frozen=True)
class AnalysisResult:
    """Analysis output, including whether Ruff completed successfully."""

    source_name: str
    findings: tuple[Finding, ...]
    ruff_status: RuffStatus
    ruff_message: str | None = None
    findings_truncated: bool = False


@dataclass(frozen=True)
class _RuffResult:
    findings: tuple[Finding, ...]
    status: RuffStatus
    message: str | None = None


@dataclass(frozen=True)
class _AstResult:
    findings: tuple[Finding, ...]
    syntax_error: tuple[int, int, str] | None = None
    parse_failed: bool = False


def _ast_worker(source: str, source_name: str, max_findings: int, sender: Any) -> None:
    """Parse source in a spawned process; this worker never imports submitted code."""
    try:
        if not source_name.endswith(".py"):
            from backend.languages import inspect_source

            sender.send(("ok", tuple(inspect_source(source, source_name, max_findings))))
            return
        try:
            tree = ast.parse(source, filename=source_name, mode="exec")
        except SyntaxError as error:
            sender.send(
                (
                    "syntax",
                    max(error.lineno or 1, 1),
                    max(error.offset or 1, 1),
                    _truncate(error.msg, 300),
                )
            )
            return
        except (RecursionError, ValueError):
            sender.send(("parse_error",))
            return
        findings = _find_missing_function_docstrings(tree, source, source_name)
        findings.sort(
            key=lambda finding: (finding.line_number, finding.column_number, finding.rule_id)
        )
        sender.send(("ok", tuple(findings[: max_findings + 1])))
    except (
        AttributeError,
        EOFError,
        OSError,
        OverflowError,
        pickle.PicklingError,
        RecursionError,
        TypeError,
        ValueError,
    ):
        # Do not leak source or worker internals through the IPC channel.
        try:
            sender.send(("worker_error",))
        except (
            AttributeError,
            EOFError,
            OSError,
            pickle.PicklingError,
            TypeError,
            ValueError,
        ):
            pass
    finally:
        try:
            sender.close()
        except (OSError, ValueError):
            pass


_parser_method = "spawn"


def warm_parser():
    """Start a clean Linux fork server before importing the web application."""
    global _parser_method
    if sys.platform != "linux":
        return
    ctx = multiprocessing.get_context("forkserver")
    ctx.set_forkserver_preload(["backend.analysis_engine"])
    probe = ctx.Process(target=os.getpid)
    probe.start()
    probe.join(30)
    if probe.exitcode != 0:
        if probe.is_alive():
            probe.kill()
            probe.join()
        raise RuntimeError("Parser startup failed")
    probe.close()
    _parser_method = "forkserver"


def _parse_in_worker(
    source: str,
    source_name: str,
    config: AnalysisConfig,
    *,
    deadline: float,
) -> _AstResult:
    ast_deadline = min(deadline, _monotonic() + config.ast_timeout_seconds)
    context = multiprocessing.get_context(_parser_method)
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(
        target=_ast_worker,
        args=(source, source_name, config.max_findings, sender),
        daemon=True,
    )
    try:
        remaining = ast_deadline - _monotonic()
        if remaining <= 0:
            raise AnalysisWorkerError("ast_timeout", "AST analysis exceeded its time limit.")
        process.start()
        sender.close()
        worker_pid = process.pid
        remaining = ast_deadline - _monotonic()
        if remaining <= 0 or not receiver.poll(remaining):
            raise AnalysisWorkerError(
                "ast_timeout", "AST analysis exceeded its time limit.", worker_pid
            )
        try:
            message = receiver.recv()
        except (EOFError, OSError) as error:
            raise AnalysisWorkerError(
                "ast_worker_failed", "AST analysis worker failed.", worker_pid
            ) from error
        remaining = max(0.0, ast_deadline - _monotonic())
        process.join(timeout=remaining)
        if process.is_alive() or _monotonic() > ast_deadline:
            raise AnalysisWorkerError(
                "ast_timeout", "AST analysis exceeded its time limit.", worker_pid
            )
        if not isinstance(message, tuple) or not message:
            raise AnalysisWorkerError(
                "ast_worker_failed", "AST analysis worker returned invalid output.", worker_pid
            )
        if message[0] == "syntax":
            return _AstResult((), (message[1], message[2], message[3]))
        if message[0] == "parse_error":
            return _AstResult((), parse_failed=True)
        if message[0] != "ok" or not isinstance(message[1], tuple):
            raise AnalysisWorkerError(
                "ast_worker_failed", "AST analysis worker failed.", worker_pid
            )
        return _AstResult(message[1])
    except AnalysisWorkerError:
        raise
    except (OSError, RuntimeError, EOFError) as error:
        raise AnalysisWorkerError(
            "ast_worker_failed", "AST analysis worker could not start or communicate.", process.pid
        ) from error
    finally:
        receiver.close()
        try:
            sender.close()
        except OSError:
            pass
        _stop_process(process)


def _stop_process(process: Any) -> None:
    if process.pid is None:
        return
    if process.is_alive():
        process.terminate()
        process.join(timeout=0.2)
    if process.is_alive() and hasattr(process, "kill"):
        process.kill()
        process.join(timeout=0.2)
    try:
        if not process.is_alive():
            process.close()
    except ValueError:
        pass


def analyze_source(
    source: str,
    source_name: str = "source.py",
    *,
    config: AnalysisConfig | None = None,
) -> AnalysisResult:
    """Analyze Python text without importing or executing the submitted source.

    Python's AST parser runs in an isolated spawned process. Ruff receives a temporary ``.py`` file
    through a shell-free subprocess invocation with configuration discovery and
    cache reads disabled. AST and Ruff share one monotonic deadline; bounded process
    cleanup may extend wall-clock return time slightly beyond that analysis budget.
    The temporary directory is removed on every exit path or transferred to its cleanup guardian.
    """

    analysis_config = config or AnalysisConfig()
    display_name = _normalize_source_name(source_name)
    encoded_source = _encode_source(source, analysis_config.max_source_bytes)
    _enforce_source_limits(source, encoded_source, analysis_config)

    if not source.strip():
        empty_finding = Finding(
            rule_id="INPUT000",
            title="Empty source",
            description="No Python source was provided.",
            severity="info",
            line_number=1,
            column_number=1,
            source_location=_source_location(display_name, 1, 1),
            origin="analysis_engine",
        )
        return AnalysisResult(
            source_name=display_name,
            findings=(empty_finding,),
            ruff_status=RuffStatus.SKIPPED_EMPTY,
        )

    analysis_deadline = _monotonic() + analysis_config.analysis_timeout_seconds
    ast_result = _parse_in_worker(
        source,
        display_name,
        analysis_config,
        deadline=analysis_deadline,
    )
    if ast_result.syntax_error is not None:
        line_number, column_number, error_message = ast_result.syntax_error
        syntax_finding = Finding(
            rule_id="PY-SYNTAX",
            title="Invalid Python syntax",
            description=f"Syntax error: {_truncate(error_message, 300)}",
            severity="error",
            line_number=line_number,
            column_number=column_number,
            source_location=_source_location(display_name, line_number, column_number),
            origin="python_ast",
        )
        return AnalysisResult(
            source_name=display_name,
            findings=(syntax_finding,),
            ruff_status=RuffStatus.SKIPPED_SYNTAX_ERROR,
        )
    if ast_result.parse_failed:
        parse_finding = Finding(
            rule_id="PY-PARSE",
            title="Source could not be parsed safely",
            description="The source is too complex or contains unsupported characters.",
            severity="error",
            line_number=1,
            column_number=1,
            source_location=_source_location(display_name, 1, 1),
            origin="python_ast",
        )
        return AnalysisResult(display_name, (parse_finding,), RuffStatus.SKIPPED_SYNTAX_ERROR)

    if not display_name.endswith(".py"):
        return AnalysisResult(
            display_name,
            ast_result.findings[: analysis_config.max_findings],
            RuffStatus.UNAVAILABLE,
            "Ruff is Python-only. Tree-sitter completed.",
            len(ast_result.findings) > analysis_config.max_findings,
        )
    findings = list(ast_result.findings)
    ruff_result = _run_ruff(
        source,
        display_name,
        analysis_config,
        deadline=analysis_deadline,
    )
    findings.extend(ruff_result.findings)
    findings.sort(
        key=lambda finding: (
            finding.line_number,
            finding.column_number,
            finding.origin,
            finding.rule_id,
            finding.title,
        )
    )

    truncated = len(findings) > analysis_config.max_findings
    bounded_findings = tuple(findings[: analysis_config.max_findings])
    return AnalysisResult(
        source_name=display_name,
        findings=bounded_findings,
        ruff_status=ruff_result.status,
        ruff_message=ruff_result.message,
        findings_truncated=truncated,
    )


def _normalize_source_name(source_name: str) -> str:
    if not isinstance(source_name, str) or not source_name:
        raise AnalysisInputError("source_name must be a non-empty relative .py path")
    if len(source_name) > 512 or any(
        ord(character) < 32 or ord(character) == 127 for character in source_name
    ):
        raise AnalysisInputError("source_name contains unsupported characters or is too long")

    normalized = source_name.replace("\\", "/")
    windows_path = PureWindowsPath(source_name)
    path_parts = normalized.split("/")
    if (
        normalized.startswith("/")
        or windows_path.drive
        or windows_path.is_absolute()
        or any(part in {"", ".", ".."} for part in path_parts)
        or not path_parts[-1].endswith(SUFFIXES)
    ):
        raise AnalysisInputError("source_name must be a safe relative source path")
    return normalized


def _encode_source(source: str, maximum_bytes: int) -> bytes:
    if not isinstance(source, str):
        raise AnalysisInputError("source must be text")
    if len(source) > maximum_bytes:
        raise SourceTooLargeError(f"source exceeds the {maximum_bytes}-byte limit")
    try:
        encoded_source = source.encode("utf-8")
    except UnicodeEncodeError as error:
        raise AnalysisInputError("source must contain valid Unicode text") from error
    if len(encoded_source) > maximum_bytes:
        raise SourceTooLargeError(f"source exceeds the {maximum_bytes}-byte limit")
    return encoded_source


def _enforce_source_limits(
    source: str,
    encoded_source: bytes,
    config: AnalysisConfig,
) -> None:
    if len(encoded_source) > config.max_source_bytes:
        raise SourceTooLargeError(f"source exceeds the {config.max_source_bytes}-byte limit")
    if len(source.splitlines()) > config.max_source_lines:
        raise SourceTooLargeError(f"source exceeds the {config.max_source_lines}-line limit")


def _find_missing_function_docstrings(
    syntax_tree: ast.AST,
    source: str,
    source_name: str,
) -> list[Finding]:
    findings: list[Finding] = []
    source_lines = source.splitlines()
    for node in ast.walk(syntax_tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if ast.get_docstring(node) is not None:
            continue

        line_number = max(getattr(node, "lineno", 1), 1)
        byte_column = max(getattr(node, "col_offset", 0), 0)
        column_number = _human_column(source_lines, line_number, byte_column)
        function_name = _truncate(node.name, 80)
        title = f"Function '{function_name}' has no docstring"
        findings.append(
            Finding(
                rule_id="AST100",
                title=title,
                description="Add a docstring describing the function's purpose and behavior.",
                severity="info",
                line_number=line_number,
                column_number=column_number,
                source_location=_source_location(source_name, line_number, column_number),
                origin="python_ast",
            )
        )
    return findings


def _human_column(source_lines: list[str], line_number: int, byte_column: int) -> int:
    if line_number > len(source_lines):
        return byte_column + 1
    encoded_line = source_lines[line_number - 1].encode("utf-8")
    prefix = encoded_line[:byte_column].decode("utf-8", errors="ignore")
    return len(prefix) + 1


def _run_ruff(
    source: str,
    source_name: str,
    config: AnalysisConfig,
    *,
    deadline: float,
) -> _RuffResult:
    stage_started_at = _monotonic()
    stage_deadline = min(deadline, stage_started_at + config.ruff_timeout_seconds)
    if stage_started_at >= stage_deadline:
        return _RuffResult((), RuffStatus.TIMED_OUT, "Ruff analysis exceeded its time limit.")
    try:
        temporary_directory = tempfile.TemporaryDirectory(prefix="prooftest-ai-ruff-")
    except OSError:
        return _RuffResult((), RuffStatus.FAILED, "Ruff temporary source could not be prepared.")

    try:
        guardian = _RuffCleanupGuardian()
    except RuntimeError:
        temporary_directory.cleanup()
        return _RuffResult((), RuffStatus.FAILED, "Ruff cleanup could not be initialized safely.")

    process: subprocess.Popen[bytes] | None = None
    reader: threading.Thread | None = None
    stdout: Any = None
    output = bytearray()
    overflow = threading.Event()
    reader_failed = threading.Event()
    timed_out = False
    handoff = False
    result: _RuffResult | None = None

    try:
        temp_path = temporary_directory.name
        temporary_path = Path(temp_path)
        source_path = temporary_path / "submitted_source.py"
        if _monotonic() >= stage_deadline:
            timed_out = True
        else:
            source_path.write_text(source, encoding="utf-8")
            command = [
                _ruff_command(config.ruff_executable),
                "check",
                "--isolated",
                "--no-cache",
                "--cache-dir",
                str(temporary_path / "cache"),
                "--output-format",
                "json",
                str(source_path),
            ]
            if _monotonic() >= stage_deadline:
                timed_out = True
            else:
                try:
                    process = subprocess.Popen(
                        command,
                        cwd=temp_path,
                        env={
                            k: v
                            for k, v in os.environ.items()
                            if k.upper()
                            in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR"}
                        },
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        shell=False,
                    )
                except FileNotFoundError:
                    result = _RuffResult(
                        (), RuffStatus.UNAVAILABLE, "Ruff executable was not found."
                    )
                except OSError:
                    result = _RuffResult(
                        (),
                        RuffStatus.FAILED,
                        "Ruff could not analyze the temporary source file.",
                    )

        if process is not None:
            stdout = process.stdout

            def collect_stdout() -> None:
                assert stdout is not None
                try:
                    while chunk := stdout.read(8192):
                        remaining = config.max_ruff_output_bytes - len(output)
                        if remaining > 0:
                            output.extend(chunk[:remaining])
                        if len(chunk) > remaining:
                            overflow.set()
                except (OSError, ValueError):
                    reader_failed.set()

            reader = threading.Thread(target=collect_stdout, daemon=True)
            reader.start()
            while process.poll() is None:
                if overflow.is_set():
                    break
                if _monotonic() >= stage_deadline:
                    timed_out = True
                    break
                _sleep(0.01)
            if not timed_out and not overflow.is_set() and _monotonic() > stage_deadline:
                timed_out = True

            if timed_out or overflow.is_set():
                reaped = _stop_ruff_process(process)
            else:
                # poll() observed process completion and reaped it without waiting.
                reaped = process.poll() is not None
            reader.join(timeout=0.2)
            if not reaped or reader.is_alive():
                guardian.handoff((process, reader, stdout, temporary_directory))
                handoff = True
            if overflow.is_set():
                result = _RuffResult(
                    (),
                    RuffStatus.FAILED,
                    f"Ruff output exceeded the {config.max_ruff_output_bytes}-byte limit; findings are unavailable.",
                )
            elif timed_out:
                result = _RuffResult(
                    (), RuffStatus.TIMED_OUT, "Ruff analysis exceeded its time limit."
                )
            elif handoff or reader.is_alive():
                result = _RuffResult(
                    (), RuffStatus.FAILED, "Ruff output could not be collected safely."
                )
            elif reader_failed.is_set():
                result = _RuffResult(
                    (), RuffStatus.FAILED, "Ruff output could not be collected safely."
                )
            elif process.returncode not in (0, 1):
                result = _RuffResult((), RuffStatus.FAILED, "Ruff returned an analysis error.")
            else:
                try:
                    diagnostics = json.loads(output.decode("utf-8", errors="replace") or "[]")
                    if not isinstance(diagnostics, list):
                        raise TypeError("Ruff JSON output must be a list")
                    ruff_findings = tuple(
                        _normalize_ruff_diagnostic(item, source_name)
                        for item in diagnostics
                        if isinstance(item, dict)
                    )
                except (json.JSONDecodeError, TypeError, ValueError):
                    result = _RuffResult(
                        (), RuffStatus.FAILED, "Ruff returned invalid structured output."
                    )
                else:
                    result = _RuffResult(ruff_findings, RuffStatus.COMPLETED)
        elif timed_out:
            result = _RuffResult((), RuffStatus.TIMED_OUT, "Ruff analysis exceeded its time limit.")
    except OSError:
        result = _RuffResult((), RuffStatus.FAILED, "Ruff temporary source could not be prepared.")
    finally:
        if process is not None and not handoff:
            reaped = process.poll() is not None
            if not reaped:
                reaped = _stop_ruff_process(process)
            if not reaped or (reader is not None and reader.is_alive()):
                guardian.handoff((process, reader, stdout, temporary_directory))
                handoff = True

        if not handoff:
            if reader is not None and reader.is_alive():
                reader.join(timeout=0.2)
            if reader is not None and reader.is_alive() and process is not None:
                guardian.handoff((process, reader, stdout, temporary_directory))
                handoff = True
            else:
                if stdout is not None:
                    try:
                        stdout.close()
                    except (OSError, ValueError):
                        pass
                try:
                    temporary_directory.cleanup()
                except OSError:
                    pass
                guardian.cancel()

    return result or _RuffResult((), RuffStatus.FAILED, "Ruff analysis failed safely.")


def _normalize_ruff_diagnostic(diagnostic: dict[str, Any], source_name: str) -> Finding:
    rule_id = diagnostic.get("code")
    if not isinstance(rule_id, str) or not rule_id:
        rule_id = "RUFF"

    message = diagnostic.get("message")
    if not isinstance(message, str):
        message = "Ruff reported a finding without a description."
    description = _truncate(message, 500)
    first_line = description.splitlines()[0] if description else "Ruff finding"
    title = _truncate(f"{rule_id}: {first_line}", 120)

    location = diagnostic.get("location")
    if not isinstance(location, dict):
        location = {}
    line_number = _positive_integer(location.get("row"), default=1)
    column_number = _positive_integer(location.get("column"), default=1)
    severity = "error" if rule_id in {"E999", "F821", "F822", "F823"} else "warning"
    return Finding(
        rule_id=rule_id,
        title=title,
        description=description,
        severity=severity,
        line_number=line_number,
        column_number=column_number,
        source_location=_source_location(source_name, line_number, column_number),
        origin="ruff",
    )


def _positive_integer(value: Any, *, default: int) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return default


def _source_location(source_name: str, line_number: int, column_number: int) -> str:
    return f"{source_name}:{line_number}:{column_number}"


def _truncate(value: str, maximum_length: int) -> str:
    if len(value) <= maximum_length:
        return value
    return value[: maximum_length - 1] + "…"


class _RuffCleanupGuardian:
    """Own Ruff resources if bounded request-thread cleanup cannot finish them."""

    def __init__(self) -> None:
        self._handoff = threading.Event()
        self._resources: tuple[Any, Any, Any, Any] | None = None
        self._thread = threading.Thread(
            target=self._run,
            name="prooftest-ruff-cleanup-guardian",
            daemon=True,
        )
        self._thread.start()

    def handoff(self, resources: tuple[Any, Any, Any, Any]) -> None:
        self._resources = resources
        self._handoff.set()

    def cancel(self) -> None:
        """Release the guardian after request-thread cleanup has completed."""
        self._handoff.set()

    def _run(self) -> None:
        while not self._handoff.wait(timeout=0.1):
            pass
        resources = self._resources
        if resources is None:
            return
        process, reader, stdout, temporary_directory = resources

        # poll() is nonblocking and also reaps an exited child. The guardian owns
        # the Popen object, reader, pipe, and temporary directory until cleanup ends.
        poll_interval = threading.Event()
        while process.poll() is None:
            try:
                process.kill()
            except (OSError, ValueError):
                pass
            poll_interval.wait(0.05)

        try:
            if reader is not None:
                while reader.is_alive():
                    reader.join(timeout=0.05)
            if stdout is not None:
                try:
                    stdout.close()
                except (OSError, ValueError):
                    pass
            try:
                temporary_directory.cleanup()
            except OSError:
                pass
        finally:
            self._resources = None


def _stop_ruff_process(process: Any) -> bool:
    """Stop and reap Ruff using only bounded waits; return false for handoff."""
    if process.poll() is not None:
        return True
    try:
        process.terminate()
    except (OSError, ValueError):
        pass
    try:
        process.wait(timeout=0.2)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
        except (OSError, ValueError):
            pass
        try:
            process.wait(timeout=0.2)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return False
    except OSError:
        try:
            process.kill()
        except (OSError, ValueError):
            pass
        try:
            process.wait(timeout=0.2)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return False
    return process.poll() is not None
