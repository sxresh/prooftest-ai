"""Supervised, bounded PDF generation for AnalysisReportV1."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unicodedata
from contextlib import ExitStack
from html import escape
from importlib.resources import as_file, files
from io import BytesIO
from pathlib import Path, PureWindowsPath
from re import fullmatch
from threading import BoundedSemaphore

from backend.reports.export_schema import AnalysisReportFindingV1, AnalysisReportV1
from backend.reports.json_export import MAX_REPORT_BYTES, ReportTooLarge

# Include interpreter and font startup on fractional CPU hosts.
PDF_GENERATION_TIMEOUT_SECONDS = 20.0
PDF_WORKER_SLOTS = 2
_PDF_WORKER_SEMAPHORE = BoundedSemaphore(PDF_WORKER_SLOTS)
_FONT_PACKAGE = "reportlab"
_FONT_FILES = {
    "ProofTestVera": "fonts/Vera.ttf",
    "ProofTestVera-Bold": "fonts/VeraBd.ttf",
    "ProofTestVera-Italic": "fonts/VeraIt.ttf",
    "ProofTestVera-BoldItalic": "fonts/VeraBI.ttf",
}
_SEVERITY_ORDER = (("error", "Errors"), ("warning", "Warnings"), ("info", "Informational"))


class PDFGenerationError(Exception):
    """The PDF worker failed without producing a complete document."""


class PDFGenerationTimeout(PDFGenerationError):
    """The PDF worker exceeded its wall-clock deadline."""

    def __init__(self, process_id: int | None) -> None:
        super().__init__("PDF generation exceeded its deadline")
        self.process_id = process_id


class _BoundedPDFBuffer(BytesIO):
    """Seekable in-memory PDF output that rejects any write beyond its byte cap."""

    def __init__(self, max_bytes: int) -> None:
        super().__init__()
        self._max_bytes = max_bytes

    def write(self, data: bytes | bytearray | memoryview) -> int:
        if self.tell() + len(data) > self._max_bytes:
            raise ReportTooLarge
        return super().write(data)

    def truncate(self, size: int | None = None) -> int:
        requested_size = self.tell() if size is None else size
        if requested_size > self._max_bytes:
            raise ReportTooLarge
        return super().truncate(size)


def _is_vera_supported(character: str, character_map: dict[int, int]) -> bool:
    codepoint = ord(character)
    if character in "\n\r\t":
        return True
    if 0x20 <= codepoint <= 0x7E:
        return character_map.get(codepoint, 0) != 0
    category = unicodedata.category(character)
    name = unicodedata.name(character, "")
    if "LATIN" in name and category.startswith("L"):
        return character_map.get(codepoint, 0) != 0
    if 0xA0 <= codepoint <= 0xFF or 0x2000 <= codepoint <= 0x206F:
        return character_map.get(codepoint, 0) != 0
    return codepoint == 0x20AC and character_map.get(codepoint, 0) != 0


def _safe_pdf_text(value: str, character_map: dict[int, int]) -> str:
    """Preserve supported Latin text and visibly mark every unsupported codepoint."""
    result: list[str] = []
    for character in value:
        codepoint = ord(character)
        if _is_vera_supported(character, character_map):
            result.append(" " if character in "\r\n\t" else character)
        else:
            result.append(f"[U+{codepoint:04X}]")
    return "".join(result)


def _escaped_paragraph_text(value: object, character_map: dict[int, int]) -> str:
    """Convert to the supported repertoire and escape XML before Paragraph parsing."""
    return escape(_safe_pdf_text(str(value), character_map))


def _group_findings(
    findings: tuple[AnalysisReportFindingV1, ...],
) -> dict[str, list[AnalysisReportFindingV1]]:
    grouped: dict[str, list[AnalysisReportFindingV1]] = {
        severity: [] for severity, _label in _SEVERITY_ORDER
    }
    for finding in findings:
        if finding.severity not in grouped:
            raise ValueError("finding severity is not supported by the PDF report")
        grouped[finding.severity].append(finding)
    return grouped


def _source_location(finding: AnalysisReportFindingV1) -> str:
    location = finding.source_location
    if not isinstance(location, str):
        return "Location unavailable"
    match = fullmatch(r"(.+):([1-9][0-9]*):([1-9][0-9]*)", location)
    if match is None:
        return "Location unavailable"
    path, line, column = match.groups()
    normalized_path = path.replace("\\", "/")
    windows_path = PureWindowsPath(path)
    if (
        normalized_path.startswith("/")
        or windows_path.drive
        or windows_path.is_absolute()
        or any(part in {"", ".", ".."} for part in normalized_path.split("/"))
        or normalized_path != finding.file_path.replace("\\", "/")
        or int(line) != finding.line_start
        or finding.line_start != finding.line_end
        or int(column) != finding.column_start
    ):
        return "Location unavailable"
    return f"{normalized_path}:{line}:{column}"


def _register_bundled_fonts():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    resources = files(_FONT_PACKAGE)
    stack = ExitStack()
    try:
        font_paths = {
            font_name: stack.enter_context(as_file(resources.joinpath(resource_path)))
            for font_name, resource_path in _FONT_FILES.items()
        }
        for font_name, path in font_paths.items():
            pdfmetrics.registerFont(TTFont(font_name, str(path)))
        pdfmetrics.registerFontFamily(
            "ProofTestVera",
            normal="ProofTestVera",
            bold="ProofTestVera-Bold",
            italic="ProofTestVera-Italic",
            boldItalic="ProofTestVera-BoldItalic",
        )
        # TTFont reads font data at construction; keep resource contexts alive through build.
        character_map = pdfmetrics.getFont("ProofTestVera").face.charToGlyph
        return stack, character_map
    except Exception:
        stack.close()
        raise


def _build_pdf(report: AnalysisReportV1, max_bytes: int) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        KeepTogether,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
    )

    output = _BoundedPDFBuffer(max_bytes)
    font_context: ExitStack | None = None
    try:
        font_context, character_map = _register_bundled_fonts()
        styles = getSampleStyleSheet()
        styles.add(
            ParagraphStyle(
                "PTTitle",
                parent=styles["Title"],
                fontName="ProofTestVera-Bold",
                fontSize=18,
                leading=23,
                alignment=TA_LEFT,
                textColor=colors.HexColor("#1F2328"),
                spaceAfter=4 * mm,
            )
        )
        styles.add(
            ParagraphStyle(
                "PTSection",
                parent=styles["Heading2"],
                fontName="ProofTestVera-Bold",
                fontSize=12,
                leading=16,
                textColor=colors.HexColor("#1F2328"),
                spaceBefore=5 * mm,
                spaceAfter=2 * mm,
                keepWithNext=True,
            )
        )
        styles.add(
            ParagraphStyle(
                "PTFindingTitle",
                parent=styles["Heading3"],
                fontName="ProofTestVera-Bold",
                fontSize=10,
                leading=13,
                textColor=colors.HexColor("#1F2328"),
                spaceBefore=2 * mm,
                spaceAfter=1 * mm,
                keepWithNext=True,
            )
        )
        styles.add(
            ParagraphStyle(
                "PTBody",
                parent=styles["BodyText"],
                fontName="ProofTestVera",
                fontSize=9,
                leading=12,
                splitLongWords=1,
                spaceAfter=1.5 * mm,
            )
        )
        styles.add(
            ParagraphStyle(
                "PTMuted",
                parent=styles["BodyText"],
                fontName="ProofTestVera",
                fontSize=8,
                leading=10,
                textColor=colors.HexColor("#656D76"),
                splitLongWords=1,
                spaceAfter=1 * mm,
            )
        )
        styles.add(
            ParagraphStyle(
                "PTNote",
                parent=styles["BodyText"],
                fontName="ProofTestVera-Italic",
                fontSize=7,
                leading=9,
                textColor=colors.HexColor("#656D76"),
                spaceBefore=3 * mm,
            )
        )
        styles.add(
            ParagraphStyle(
                "PTBrand",
                parent=styles["BodyText"],
                fontName="ProofTestVera-Bold",
                fontSize=9,
                leading=12,
                alignment=TA_CENTER,
                textColor=colors.HexColor("#1F883D"),
            )
        )

        def safe_text(value: object) -> str:
            return _escaped_paragraph_text(value, character_map)

        def footer(canvas, _document) -> None:
            canvas.saveState()
            canvas.setFont("ProofTestVera", 7)
            canvas.setFillColor(colors.HexColor("#656D76"))
            footer_text = _safe_pdf_text(
                f"ProofTest AI | {report.analysis_id} | Page {canvas.getPageNumber()}",
                character_map,
            )
            canvas.drawString(18 * mm, 10 * mm, footer_text)
            canvas.restoreState()

        doc = SimpleDocTemplate(
            output,
            pagesize=A4,
            rightMargin=18 * mm,
            leftMargin=18 * mm,
            topMargin=17 * mm,
            bottomMargin=18 * mm,
            title="ProofTest AI Static Analysis Report",
            author="ProofTest AI",
            pageCompression=0,
        )
        story = [
            Paragraph("ProofTest AI", styles["PTBrand"]),
            Spacer(1, 2 * mm),
            Paragraph("Static Analysis Report", styles["PTTitle"]),
            Paragraph("Static analysis only. Submitted code was not executed.", styles["PTBody"]),
            Paragraph("Report metadata", styles["PTSection"]),
        ]
        metadata = (
            ("Public analysis ID", report.analysis_id),
            ("Report schema version", report.schema_version),
            ("Generated at (UTC)", report.generated_at.isoformat()),
            ("Analysis created at (UTC)", report.created_at.isoformat()),
            ("Analysis completed at (UTC)", report.completed_at.isoformat()),
            ("Filename", report.filename),
            ("Analysis status", report.status),
            ("Ruff status", report.ruff_status),
            (
                "Findings completeness",
                "Findings were truncated."
                if report.findings_truncated
                else "All retained findings are shown.",
            ),
        )
        for label, value in metadata:
            story.append(Paragraph(f"<b>{escape(label)}:</b> {safe_text(value)}", styles["PTBody"]))

        grouped = _group_findings(report.findings)
        summary = ", ".join(
            f"{len(grouped[severity])} {label.lower()}" for severity, label in _SEVERITY_ORDER
        )
        story.extend(
            [
                Paragraph("Findings", styles["PTSection"]),
                Paragraph(
                    f"{len(report.findings)} finding(s): {escape(summary)}.", styles["PTBody"]
                ),
            ]
        )
        for severity, label in _SEVERITY_ORDER:
            findings = grouped[severity]
            story.append(Paragraph(f"{label} ({len(findings)})", styles["PTSection"]))
            for finding in findings:
                location = _source_location(finding)
                story.append(
                    KeepTogether(
                        [
                            Paragraph(safe_text(finding.title), styles["PTFindingTitle"]),
                            Paragraph(
                                f"<b>Rule:</b> {safe_text(finding.rule_id)} | "
                                f"<b>Origin:</b> {safe_text(finding.origin)} · "
                                f"<b>Severity:</b> {safe_text(finding.severity)}",
                                styles["PTMuted"],
                            ),
                            Paragraph(f"<b>Location:</b> {safe_text(location)}", styles["PTMuted"]),
                        ]
                    )
                )
                story.append(Paragraph(safe_text(finding.message), styles["PTBody"]))
                story.append(Spacer(1, 2 * mm))
        story.append(
            Paragraph(
                "Unsupported characters are shown as [U+XXXX]. "
                "Text support is limited to available bundled Vera Latin glyphs and "
                "selected punctuation; complex-script shaping, including Telugu, "
                "is not supported.",
                styles["PTNote"],
            )
        )
        doc.build(story, onFirstPage=footer, onLaterPages=footer)
        result = output.getvalue()
        if len(result) > max_bytes:
            raise ReportTooLarge
        return result
    finally:
        if font_context is not None:
            font_context.close()
        output.close()


def _pdf_worker(report_json: str, max_bytes: int, output_path: str) -> None:
    """Spawn target: receive only model JSON, size limit, and private output path."""
    try:
        report = AnalysisReportV1.model_validate_json(report_json)
        pdf_bytes = _build_pdf(report, max_bytes)
        written = 0
        with Path(output_path).open("xb") as output_file:
            for offset in range(0, len(pdf_bytes), 64 * 1024):
                chunk = pdf_bytes[offset : offset + 64 * 1024]
                if written + len(chunk) > max_bytes:
                    raise ReportTooLarge
                written += output_file.write(chunk)
        if written != len(pdf_bytes):
            raise OSError("incomplete PDF output")
    except ReportTooLarge:
        raise SystemExit(10) from None
    except Exception:
        raise SystemExit(11) from None


_WINDOWS_WORKER_ENVIRONMENT_ALLOWLIST = ("SYSTEMROOT", "WINDIR")


def _worker_environment(
    temporary_directory: str, *, platform_name: str | None = None
) -> dict[str, str]:
    """Build a minimal child environment without touching the parent environment."""
    if (platform_name or os.name) == "nt":
        environment = {
            name: os.environ[name]
            for name in _WINDOWS_WORKER_ENVIRONMENT_ALLOWLIST
            if os.environ.get(name)
        }
        environment.update({"TEMP": temporary_directory, "TMP": temporary_directory})
        return environment
    return {"TMPDIR": temporary_directory}


def _worker_command(output_path: Path, max_bytes: int) -> list[str]:
    import_root = Path(__file__).resolve().parents[2]
    bootstrap = (
        "import sys; sys.path.insert(0, sys.argv.pop(1)); "
        "from backend.reports.pdf_worker import main; main()"
    )
    return [
        sys.executable,
        "-I",
        "-c",
        bootstrap,
        str(import_root),
        "--max-bytes",
        str(max_bytes),
        "--output",
        str(output_path),
    ]


def _stop_and_reap(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        process.wait()
        return
    process.terminate()
    try:
        process.wait(timeout=1.0)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _run_supervised_worker(
    report_json: str,
    *,
    max_bytes: int,
    timeout_seconds: float,
    worker_command_builder=None,
) -> bytes:
    if max_bytes < 1 or timeout_seconds <= 0:
        raise ValueError("PDF output and timeout limits must be positive")
    deadline = time.monotonic() + timeout_seconds
    remaining = max(0.0, deadline - time.monotonic())
    if not _PDF_WORKER_SEMAPHORE.acquire(timeout=remaining):
        raise PDFGenerationTimeout(None)

    process: subprocess.Popen[bytes] | None = None
    temporary_directory: tempfile.TemporaryDirectory[str] | None = None
    try:
        temporary_directory = tempfile.TemporaryDirectory(prefix="prooftest-pdf-")
        output_path = Path(temporary_directory.name) / "report.pdf"
        command_builder = worker_command_builder or _worker_command
        process = subprocess.Popen(
            command_builder(output_path, max_bytes),
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=Path(__file__).resolve().parents[2],
            env=_worker_environment(temporary_directory.name),
            shell=False,
        )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PDFGenerationTimeout(process.pid)
        try:
            process.communicate(report_json.encode("utf-8"), timeout=remaining)
        except subprocess.TimeoutExpired:
            raise PDFGenerationTimeout(process.pid) from None
        if time.monotonic() >= deadline:
            raise PDFGenerationTimeout(process.pid)
        if process.returncode == 10:
            raise ReportTooLarge
        if process.returncode != 0:
            raise PDFGenerationError("PDF worker exited unsuccessfully")
        if not output_path.is_file():
            raise PDFGenerationError("PDF worker exited without an output")
        if output_path.stat().st_size > max_bytes:
            raise ReportTooLarge
        pdf_bytes = output_path.read_bytes()
        if len(pdf_bytes) > max_bytes:
            raise ReportTooLarge
        if not pdf_bytes.startswith(b"%PDF-") or not pdf_bytes.rstrip().endswith(b"%%EOF"):
            raise PDFGenerationError("PDF worker produced an invalid document")
        return pdf_bytes
    finally:
        if process is not None:
            _stop_and_reap(process)
        if temporary_directory is not None:
            temporary_directory.cleanup()
        _PDF_WORKER_SEMAPHORE.release()


def generate_pdf_report(
    report: AnalysisReportV1,
    *,
    max_bytes: int = MAX_REPORT_BYTES,
    timeout_seconds: float = PDF_GENERATION_TIMEOUT_SECONDS,
) -> bytes:
    """Generate a complete PDF in a supervised spawn worker with hard limits."""
    return _run_supervised_worker(
        report.model_dump_json(),
        max_bytes=max_bytes,
        timeout_seconds=timeout_seconds,
    )
