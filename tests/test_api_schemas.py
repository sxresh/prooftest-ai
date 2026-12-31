"""Contract-validation tests for the approved API schema surface."""

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from backend.api.schemas import (
    AIAssistanceResponse,
    AnalysisHistoryItem,
    AnalysisHistoryResponse,
    AnalysisRequest,
    AnalysisResponse,
    AnalysisSourceRequest,
    APIErrorResponse,
    FindingResponse,
    SuggestionResponse,
)

NOW = datetime(2026, 11, 12, 10, 30, tzinfo=timezone.utc)


def valid_finding(**overrides: object) -> dict[str, object]:
    finding: dict[str, object] = {
        "finding_id": "fd_550e8400-e29b-41d4-a716-446655440001",
        "category": "static_analysis",
        "rule_id": "AST100",
        "origin": "python_ast",
        "title": "Function has no docstring",
        "message": "Add a docstring describing the function.",
        "severity": "info",
        "file_path": "example.py",
        "line_start": 1,
        "line_end": 1,
        "column_start": 1,
        "source_location": "example.py:1:1",
    }
    finding.update(overrides)
    return finding


def valid_analysis(**overrides: object) -> dict[str, object]:
    response: dict[str, object] = {
        "request_id": "req_0a89",
        "analysis_id": "an_550e8400-e29b-41d4-a716-446655440000",
        "status": "completed",
        "created_at": NOW,
        "completed_at": NOW,
        "filename": "example.py",
        "ruff_status": "completed",
        "ruff_message": None,
        "findings_truncated": False,
        "findings": [valid_finding()],
        "suggestions": [],
        "ai_assistance": {"status": "not_requested", "code": None},
    }
    response.update(overrides)
    return response


def test_analysis_request_defaults_ai_opt_in_to_false() -> None:
    request = AnalysisRequest.model_validate(
        {"source": {"kind": "text", "filename": "example.py", "source_text": ""}}
    )

    assert request.include_ai_explanation is False


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"source": {"filename": "example.py", "source_text": "print(1)"}},
        {"source": {"kind": "github", "filename": "example.py", "source_text": ""}},
        {
            "source": {
                "kind": "text",
                "filename": "../example.py",
                "source_text": "print(1)",
            }
        },
        {
            "source": {
                "kind": "text",
                "filename": "C:\\example.py",
                "source_text": "print(1)",
            }
        },
        {
            "source": {
                "kind": "text",
                "filename": "example.txt",
                "source_text": "print(1)",
            }
        },
        {
            "source": {
                "kind": "text",
                "filename": "example.py",
                "source_text": "print(1)",
            },
            "include_ai_explanation": "false",
        },
        {
            "source": {
                "kind": "text",
                "filename": "example.py",
                "source_text": "print(1)",
                "unexpected": "field",
            }
        },
    ],
)
def test_analysis_request_rejects_missing_invalid_and_extra_fields(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        AnalysisRequest.model_validate(payload)


def test_source_request_enforces_utf8_byte_limit() -> None:
    with pytest.raises(ValidationError, match="2 MiB"):
        AnalysisSourceRequest.model_validate(
            {"kind": "text", "filename": "example.py", "source_text": "é" * 1_048_577}
        )


def test_source_request_enforces_line_limit() -> None:
    with pytest.raises(ValidationError, match="50,000-line"):
        AnalysisSourceRequest.model_validate(
            {"kind": "text", "filename": "example.py", "source_text": "\n" * 50_000 + "x"}
        )


def test_finding_validates_enums_bounds_and_line_order() -> None:
    finding = FindingResponse.model_validate(valid_finding())
    assert finding.origin == "python_ast"

    for invalid in (
        {"origin": "gemini"},
        {"severity": "critical"},
        {"category": "ai_suggestion"},
        {"line_start": 0},
        {"line_end": 0},
        {"column_start": 0},
        {"line_start": 3, "line_end": 2},
        {"line_start": 2, "line_end": 3},
        {"title": "x" * 121},
        {"message": "x" * 501},
    ):
        with pytest.raises(ValidationError):
            FindingResponse.model_validate(valid_finding(**invalid))


def test_suggestion_requires_advisory_true_and_model_provenance() -> None:
    suggestion = SuggestionResponse.model_validate(
        {
            "suggestion_id": "sg_example",
            "text": "Consider an empty-input test.",
            "advisory": True,
            "model_identifier": "gemini-model",
        }
    )
    assert suggestion.advisory is True

    with pytest.raises(ValidationError):
        SuggestionResponse.model_validate(
            {
                "suggestion_id": "sg_example",
                "text": "Consider an empty-input test.",
                "advisory": False,
                "model_identifier": "gemini-model",
            }
        )

    with pytest.raises(ValidationError):
        SuggestionResponse.model_validate(
            {"suggestion_id": "sg_example", "text": "Suggestion", "advisory": True}
        )


@pytest.mark.parametrize("status", ["not_requested", "completed", "unavailable"])
def test_ai_assistance_accepts_only_external_states(status: str) -> None:
    assert AIAssistanceResponse(status=status, code=None).status == status


def test_ai_pending_state_is_not_externally_valid() -> None:
    with pytest.raises(ValidationError):
        AIAssistanceResponse(status="pending", code=None)


def test_analysis_response_validates_limits_and_serializes_allowlisted_fields() -> None:
    response = AnalysisResponse.model_validate(valid_analysis())
    serialized = response.model_dump()

    assert serialized["request_id"] != serialized["analysis_id"]
    assert "source_text" not in serialized
    assert response.status == "completed"

    with pytest.raises(ValidationError):
        AnalysisResponse.model_validate(valid_analysis(findings=[valid_finding()] * 101))

    with pytest.raises(ValidationError):
        AnalysisResponse.model_validate(
            valid_analysis(
                suggestions=[
                    {
                        "suggestion_id": f"sg_{index}",
                        "text": "Suggestion",
                        "advisory": True,
                        "model_identifier": "model",
                    }
                    for index in range(11)
                ]
            )
        )

    with pytest.raises(ValidationError):
        AnalysisResponse.model_validate(valid_analysis(unexpected="not in contract"))

    with pytest.raises(ValidationError, match="256 KiB"):
        AnalysisResponse.model_validate(valid_analysis(request_id="r" * (256 * 1024)))

    incomplete = valid_analysis()
    del incomplete["request_id"]
    with pytest.raises(ValidationError):
        AnalysisResponse.model_validate(incomplete)


def test_analysis_response_requires_utc_aware_timestamps() -> None:
    with pytest.raises(ValidationError, match="timezone-aware UTC"):
        AnalysisResponse.model_validate(valid_analysis(created_at=datetime(2026, 11, 12)))


def test_history_item_and_page_enforce_counts_and_page_limit() -> None:
    item = AnalysisHistoryItem(
        analysis_id="an_example",
        status="completed",
        filename="example.py",
        created_at=NOW,
        completed_at=NOW,
        finding_count=100,
        suggestion_count=10,
        ruff_status="completed",
        findings_truncated=False,
        ai_status="not_requested",
    )
    page = AnalysisHistoryResponse(items=[item], next_cursor=None)
    assert page.items[0].finding_count == 100

    with pytest.raises(ValidationError):
        AnalysisHistoryItem(
            analysis_id="an_example",
            status="completed",
            filename="example.py",
            created_at=NOW,
            completed_at=NOW,
            finding_count=101,
            suggestion_count=0,
            ruff_status="completed",
            findings_truncated=False,
            ai_status="not_requested",
        )

    with pytest.raises(ValidationError):
        AnalysisHistoryResponse(items=[item] * 51, next_cursor=None)


def test_safe_error_envelope_serializes_exactly_three_fields() -> None:
    error = APIErrorResponse.model_validate(
        {
            "error": {
                "code": "invalid_request",
                "message": "The request is invalid.",
                "request_id": "req_example",
            }
        }
    )

    serialized = error.model_dump(mode="json")
    assert serialized == {
        "error": {
            "code": "invalid_request",
            "message": "The request is invalid.",
            "request_id": "req_example",
        }
    }
    assert set(serialized["error"]) == {"code", "message", "request_id"}


@pytest.mark.parametrize(
    "payload",
    [
        {"message": "The request is invalid.", "request_id": "req_example"},
        {"code": "invalid_request", "request_id": "req_example"},
        {"code": "invalid_request", "message": "The request is invalid."},
        {"code": 400, "message": "The request is invalid.", "request_id": "req_example"},
        {"code": "invalid_request", "message": None, "request_id": "req_example"},
        {
            "code": "invalid_request",
            "message": "The request is invalid.",
            "request_id": ["req_example"],
        },
        {
            "code": "invalid_request",
            "message": "The request is invalid.",
            "request_id": "req_example",
            "details": [{"source_text": "print('submitted source')"}],
        },
        {
            "code": "invalid_request",
            "message": "The request is invalid.",
            "request_id": "req_example",
            "details": [{"password": "sensitive-password"}],
        },
        {
            "code": "invalid_request",
            "message": "The request is invalid.",
            "request_id": "req_example",
            "details": [{"exception": "database stack trace"}],
        },
    ],
)
def test_safe_error_envelope_rejects_missing_invalid_and_extra_fields(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        APIErrorResponse.model_validate({"error": payload})
