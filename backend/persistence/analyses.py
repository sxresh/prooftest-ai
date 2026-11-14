"""Owner-scoped persistence operations for synchronous analyses."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TypeVar
from uuid import UUID, uuid4

from sqlalchemy import DateTime, delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as ORMSession
from sqlalchemy.orm import sessionmaker

from backend.analysis_engine import AnalysisResult
from backend.persistence.database import session_scope
from backend.persistence.models import Analysis, Finding

T = TypeVar("T")
PROCESSING_LEASE_SECONDS = 20
COMPLETED_RETENTION_DAYS = 30


class ActiveAnalysisExists(Exception):
    """The owner already has a non-expired processing analysis."""


class AnalysisClaimUnavailable(Exception):
    """The processing claim is missing, expired, or no longer owned by this request."""


class AnalysisOperationExpired(Exception):
    """The API operation deadline elapsed before a persistence commit could begin."""


class AnalysisRepository:
    """Persist analysis lifecycle transitions without persisting submitted source."""

    def __init__(self, factory: sessionmaker[ORMSession]) -> None:
        self._factory = factory

    def create_claim(
        self,
        owner_user_id: UUID,
        include_ai_explanation: bool,
        operation_deadline: float,
        *,
        analysis_id: UUID | None = None,
        before_commit: Callable[[], None] | None = None,
        after_commit: Callable[[], None] | None = None,
    ) -> Analysis:
        """Atomically reclaim expired work and create a short-lived owner claim."""
        claim = Analysis(
            id=analysis_id or uuid4(),
            owner_user_id=owner_user_id,
            status="processing",
            source_kind="text",
            source_name=None,
            include_ai_explanation=include_ai_explanation,
            created_at=datetime.now(UTC),
            lease_expires_at=datetime.now(UTC) + timedelta(seconds=PROCESSING_LEASE_SECONDS),
            ai_status="unavailable" if include_ai_explanation else "not_requested",
            ai_code="ai_not_enabled" if include_ai_explanation else None,
        )
        try:
            with session_scope(
                self._factory,
                before_commit=before_commit,
                after_commit=after_commit,
            ) as db:
                db.execute(
                    delete(Analysis).where(
                        Analysis.owner_user_id == owner_user_id,
                        Analysis.status == "processing",
                        Analysis.lease_expires_at <= _database_now(db),
                    )
                )
                database_now = db.scalar(select(_database_now(db)))
                if database_now is None:
                    raise RuntimeError("Database clock is unavailable.")
                if database_now.tzinfo is None:
                    database_now = database_now.replace(tzinfo=UTC)
                claim.created_at = database_now
                claim.lease_expires_at = database_now + timedelta(seconds=PROCESSING_LEASE_SECONDS)
                db.add(claim)
                db.flush()
                if time.monotonic() >= operation_deadline:
                    raise AnalysisOperationExpired
        except IntegrityError:
            if self._has_active_claim(owner_user_id):
                raise ActiveAnalysisExists from None
            raise
        return claim

    def complete_claim(
        self,
        *,
        analysis_id: UUID,
        owner_user_id: UUID,
        source_name: str,
        result: AnalysisResult,
        response_builder: Callable[[Analysis, list[Finding]], T],
    ) -> T:
        """Fence completion to a live claim and validate the response before committing."""
        now = datetime.now(UTC)
        with session_scope(self._factory) as db:
            analysis = db.execute(
                update(Analysis)
                .where(
                    Analysis.id == analysis_id,
                    Analysis.owner_user_id == owner_user_id,
                    Analysis.status == "processing",
                    Analysis.lease_expires_at > _database_now(db),
                )
                .values(
                    status="completed",
                    source_name=source_name,
                    lease_expires_at=None,
                    finished_at=now,
                    retention_expires_at=now + timedelta(days=COMPLETED_RETENTION_DAYS),
                    ruff_status=result.ruff_status.value,
                    ruff_message=result.ruff_message,
                    findings_truncated=result.findings_truncated,
                )
                .returning(Analysis)
                .execution_options(synchronize_session=False)
            ).scalar_one_or_none()
            if analysis is None:
                raise AnalysisClaimUnavailable

            finding_records = [
                Finding(
                    id=uuid4(),
                    analysis_id=analysis.id,
                    ordinal=ordinal,
                    category="static_analysis",
                    rule_id=finding.rule_id,
                    origin=finding.origin,
                    severity=finding.severity,
                    title=finding.title,
                    description=finding.description,
                    line_number=finding.line_number,
                    column_number=finding.column_number,
                )
                for ordinal, finding in enumerate(result.findings)
            ]
            db.add_all(finding_records)
            db.flush()
            # Response validation occurs inside this transaction. Any failure rolls back
            # both the completed state and its findings.
            response = response_builder(analysis, finding_records)
        return response

    def remove_claim(self, analysis_id: UUID, owner_user_id: UUID) -> None:
        """Remove only this owner's still-processing claim after a failed request."""
        with session_scope(self._factory) as db:
            db.execute(
                delete(Analysis).where(
                    Analysis.id == analysis_id,
                    Analysis.owner_user_id == owner_user_id,
                    Analysis.status == "processing",
                )
            )

    def _has_active_claim(self, owner_user_id: UUID) -> bool:
        with self._factory() as db:
            return (
                db.scalar(
                    select(Analysis.id).where(
                        Analysis.owner_user_id == owner_user_id,
                        Analysis.status == "processing",
                        Analysis.lease_expires_at > _database_now(db),
                    )
                )
                is not None
            )


def _database_now(db: ORMSession):
    """Return a database-clock expression for lease comparisons."""
    if db.get_bind().dialect.name == "postgresql":
        # Unlike CURRENT_TIMESTAMP, clock_timestamp() advances during lock waits.
        return func.clock_timestamp()
    if db.get_bind().dialect.name == "sqlite":
        return func.strftime("%Y-%m-%d %H:%M:%f", "now", type_=DateTime(timezone=True))
    raise RuntimeError("Analysis lease checks require PostgreSQL or SQLite.")
