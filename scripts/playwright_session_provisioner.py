"""Provision and recover exact run-owned records for local browser tests."""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.api.app import create_app
from backend.core.config import get_settings
from backend.persistence.database import session_scope
from backend.persistence.models import AIUsageCall, Analysis, User
from backend.persistence.models import Session as SessionRecord
from backend.security.sessions import ABSOLUTE_LIFETIME, SessionService
from backend.security.tokens import CSRFTokenManager
from scripts.windows_runtime import send_named_pipe_message

ANALYSIS_ID_PATTERN = re.compile(
    r"an_([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
    re.IGNORECASE,
)
ROLES = ("owner", "foreign")
RUN_ID_PATTERN = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", re.IGNORECASE
)
RESULT_MARKER = "PROOFTEST_E2E_RESULT:"


def run_identity(run_id: str) -> tuple[str, str]:
    canonical = str(UUID(run_id))
    if RUN_ID_PATTERN.fullmatch(canonical) is None:
        raise ValueError("Invalid run identifier")
    return f"https://e2e-{canonical}.prooftest.invalid", canonical


def safe_cli_result(action: str, result: dict[str, object]) -> dict[str, object]:
    """Allow only non-secret metadata through the helper's stdout protocol."""
    run_id = str(UUID(str(result.get("run_id", ""))))
    if action == "create":
        users = result.get("users")
        sessions = result.get("session_ids")
        if not isinstance(users, dict) or set(users) != set(ROLES):
            raise ValueError("Invalid user metadata")
        if not isinstance(sessions, list) or len(sessions) != 3:
            raise ValueError("Invalid session metadata")
        return {
            "run_id": run_id,
            "users": {role: str(UUID(str(users[role]))) for role in ROLES},
            "session_ids": [str(UUID(str(value))) for value in sessions],
        }
    allowed = {
        "run_id",
        "verified",
        "reported_ids_match_database",
        "test_users_removed",
        "test_sessions_removed",
        "test_analyses_removed",
        "linked_usage_rows_removed",
        "recovery_required",
    }
    return {key: result[key] for key in allowed if key in result}


def _session_payload(session: object) -> dict[str, str]:
    return {"session_token": session.session_token}


def _parse_analysis_ids(values: object) -> set[UUID] | None:
    if values is None:
        return None
    if not isinstance(values, list) or len(values) > 100:
        raise ValueError("Invalid analysis identifier report")
    parsed: list[UUID] = []
    for value in values:
        if not isinstance(value, str) or (match := ANALYSIS_ID_PATTERN.fullmatch(value)) is None:
            raise ValueError("Invalid analysis identifier")
        parsed.append(UUID(match.group(1)))
    if len(set(parsed)) != len(parsed):
        raise ValueError("Duplicate analysis identifier")
    return set(parsed)


def analysis_report_matches(reported: set[UUID] | None, owned: set[UUID]) -> bool:
    return reported is None or reported == owned


def provision(run_id: str) -> dict[str, object]:
    issuer, run_id = run_identity(run_id)
    app = create_app()
    metadata: dict[str, object] = {"run_id": run_id}
    sessions_payload: dict[str, dict[str, str]] = {}

    with TestClient(app, base_url="http://localhost:8000"):
        runtime = app.state.auth_runtime
        users: dict[str, UUID] = {}
        session_ids: list[UUID] = []
        owner = runtime.identities.get_or_create_user_id(issuer, "owner")
        users["owner"] = owner
        active = runtime.sessions.create_session(owner)
        session_ids.append(active.session_id)
        settings = get_settings()
        assert settings.csrf_key_ring is not None
        old_clock = datetime.now(UTC) - ABSOLUTE_LIFETIME - timedelta(minutes=1)
        expired_service = SessionService(
            runtime.session_factory,
            CSRFTokenManager(settings.csrf_key_ring),
            clock=lambda: old_clock,
        )
        expired = expired_service.create_session(owner)
        session_ids.append(expired.session_id)
        foreign = runtime.identities.get_or_create_user_id(issuer, "foreign")
        users["foreign"] = foreign
        foreign_session = runtime.sessions.create_session(foreign)
        session_ids.append(foreign_session.session_id)
        sessions_payload = {
            "owner": _session_payload(active),
            "expired": _session_payload(expired),
            "foreign": _session_payload(foreign_session),
        }
        metadata.update(
            users={role: str(user_id) for role, user_id in users.items()},
            session_ids=[str(session_id) for session_id in session_ids],
        )

    pipe_name = os.environ.get("PROOFTEST_E2E_PIPE_NAME", "")
    if not pipe_name:
        raise RuntimeError("Private test IPC is unavailable")
    response = send_named_pipe_message(
        pipe_name,
        {"action": "provision_result", "run_id": run_id, "sessions": sessions_payload},
    )
    if response != {"ok": True}:
        raise RuntimeError("Private test IPC rejected provisioned session data")
    return metadata


def cleanup(run_id: str, reported_values: object = None) -> dict[str, object]:
    expected_issuer, run_id = run_identity(run_id)
    reported_ids = _parse_analysis_ids(reported_values)
    app = create_app()
    deleted_usage_ids: set[UUID] = set()
    deleted_analysis_ids: set[UUID] = set()
    user_ids: set[UUID] = set()
    session_ids: set[UUID] = set()

    with TestClient(app, base_url="http://localhost:8000"):
        factory = app.state.auth_runtime.session_factory
        with session_scope(factory) as db:
            identity_rows = db.execute(
                select(User.id, User.oidc_subject).where(User.oidc_issuer == expected_issuer)
            ).all()
            if any(row.oidc_subject not in ROLES for row in identity_rows):
                raise RuntimeError("Run identity set failed ownership validation")
            user_ids = {row.id for row in identity_rows}
            owned_analysis_ids = (
                set(db.scalars(select(Analysis.id).where(Analysis.owner_user_id.in_(user_ids))))
                if user_ids
                else set()
            )
            report_matches = analysis_report_matches(reported_ids, owned_analysis_ids)
            if not user_ids and reported_ids:
                existing_reported_ids = set(
                    db.scalars(select(Analysis.id).where(Analysis.id.in_(reported_ids)))
                )
                report_matches = not existing_reported_ids
            # The ownership query is authoritative for recovery, including when the
            # browser failed before it could report IDs. Never delete by report alone.
            if owned_analysis_ids:
                deleted_usage_ids = set(
                    db.scalars(
                        select(AIUsageCall.id).where(
                            AIUsageCall.analysis_id.in_(owned_analysis_ids)
                        )
                    )
                )
                if deleted_usage_ids:
                    db.execute(delete(AIUsageCall).where(AIUsageCall.id.in_(deleted_usage_ids)))
                db.execute(
                    delete(Analysis).where(
                        Analysis.id.in_(owned_analysis_ids),
                        Analysis.owner_user_id.in_(user_ids),
                    )
                )
                deleted_analysis_ids = owned_analysis_ids
            if user_ids:
                session_ids = set(
                    db.scalars(select(SessionRecord.id).where(SessionRecord.user_id.in_(user_ids)))
                )
                if session_ids:
                    db.execute(delete(SessionRecord).where(SessionRecord.id.in_(session_ids)))
                db.execute(delete(User).where(User.id.in_(user_ids)))

        with factory() as db:
            remaining_users = set(
                db.scalars(select(User.id).where(User.oidc_issuer == expected_issuer))
            )
            remaining_sessions = (
                set(db.scalars(select(SessionRecord.id).where(SessionRecord.id.in_(session_ids))))
                if session_ids
                else set()
            )
            remaining_analyses = (
                set(db.scalars(select(Analysis.id).where(Analysis.id.in_(deleted_analysis_ids))))
                if deleted_analysis_ids
                else set()
            )
            remaining_usage = (
                set(db.scalars(select(AIUsageCall.id).where(AIUsageCall.id.in_(deleted_usage_ids))))
                if deleted_usage_ids
                else set()
            )

    verified = not any((remaining_users, remaining_sessions, remaining_analyses, remaining_usage))
    return {
        "run_id": run_id,
        "verified": verified,
        "reported_ids_match_database": report_matches,
        "test_users_removed": len(user_ids),
        "test_sessions_removed": len(session_ids),
        "test_analyses_removed": len(deleted_analysis_ids),
        "linked_usage_rows_removed": len(deleted_usage_ids),
        "recovery_required": not verified,
    }


def main() -> int:
    try:
        action = sys.argv[1] if len(sys.argv) == 2 else ""
        run_id = os.environ.get("PROOFTEST_E2E_RUN_ID", "")
        run_identity(run_id)
        if action == "create":
            result = provision(run_id)
        elif action == "cleanup":
            request = json.load(sys.stdin)
            if not isinstance(request, dict) or request.get("run_id") != run_id:
                raise ValueError("Invalid cleanup request")
            result = cleanup(run_id, request.get("analysis_ids"))
        else:
            raise ValueError("Invalid operation")
        sys.stdout.write(
            f"{RESULT_MARKER}{json.dumps(safe_cli_result(action, result), separators=(',', ':'))}\n"
        )
        sys.stdout.flush()
        return 0
    except Exception as error:
        # Deliberately omit exception messages and payloads: they may contain secrets.
        sys.stderr.write(f"Playwright test-data operation failed ({type(error).__name__}).\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
