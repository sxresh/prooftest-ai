"""Isolated command-line entry point for supervised PDF report generation."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from backend.reports.pdf_export import _pdf_worker

MAX_WORKER_INPUT_BYTES = 2 * 1024 * 1024


def main() -> None:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--max-bytes", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()

    report_json = sys.stdin.buffer.read(MAX_WORKER_INPUT_BYTES + 1)
    if len(report_json) > MAX_WORKER_INPUT_BYTES:
        raise SystemExit(12)
    try:
        decoded_report = report_json.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise SystemExit(11) from None
    _pdf_worker(decoded_report, arguments.max_bytes, str(arguments.output))


if __name__ == "__main__":
    main()
