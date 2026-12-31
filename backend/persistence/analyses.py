"""Owner-scoped persistence operations for synchronous analyses."""

from __future__ import annotations

import base64
import binascii
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TypeVar
from uuid import UUID, uuid4

from sqlalchemy import DateTime, and_, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as ORMSession
from sqlalchemy.orm import selectinload, sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from backend.analysis_engine import AnalysisResult
from backend.persistence.database import session_scope
from backend.persistence.models import AIUsageCall, Analysis, Finding, Suggestion, User
from backend.persistence.retention import (
    DEFAULT_RETENTION_CLEANUP_BATCH_SIZE,
    require_postgresql_retention_cleanup,
    validate_retention_cleanup_batch_size,
)

T = TypeVar("T")
PROCESSING_LEASE_SECONDS = 20
COMPLETED_RETENTION_DAYS = 30
FAILED_ATTEMPT_RETENTION_HOURS = 24
REQUESTS_PER_ROLLING_MINUTE = 5
REQUESTS_PER_UTC_DAY = 60


class ActiveAnalysisExists(Exception):
    """The owner already has a non-expired processing analysis."""


class AnalysisClaimUnavailable(Exception):
    """The processing claim is missing, expired, or no longer owned by this request."""


class AnalysisOperationExpired(Exception):
    """The API operation deadline elapsed before a persistence commit could begin."""


class AnalysisQuotaExceeded(Exception):
    """The authenticated owner has reached an approved analysis request quota."""


@dataclass(frozen=True)
class AnalysisAdmission:
    """Result of atomically recording one authenticated request attempt."""

    analysis_id: UUID
    active_conflict: bool


class InvalidAnalysisCursor(ValueError):
    """A history cursor is malformed or uses an unsupported version."""


@dataclass(frozen=True)
class AnalysisHistoryRecord:
    """One completed analysis and its bounded child counts for history output."""

    analysis: Analysis
    finding_count: int
    suggestion_count: int


MAX_HISTORY_PAGE_SIZE = 50
_CURSOR_VERSION = "v1"
_CURSOR_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,512}$")


class AnalysisRepository:
    """Persist analysis lifecycle transitions without persisting submitted source."""

    def __init__(self, factory: sessionmaker[ORMSession]) -> None:
        self._factory = factory

    def admit_attempt(
        self,
        owner_user_id: UUID,
        operation_deadline: float,
        *,
        analysis_id: UUID | None = None,
        before_commit: Callable[[], None] | None = None,
        after_commit: Callable[[], None] | None = None,
    ) -> AnalysisAdmission:
        """Serialize quota admission, recover stale attempts, and record this request."""
        attempt_id = analysis_id or uuid4()
        quota_exceeded = False
        admission: AnalysisAdmission | None = None
        with session_scope(
            self._factory,
            before_commit=before_commit,
            after_commit=after_commit,
        ) as db:
            owner = db.scalar(select(User.id).where(User.id == owner_user_id).with_for_update())
            if owner is None:
                raise RuntimeError("Authenticated owner is unavailable.")

            database_now = _database_time(db)

            # Keep expired processing rows as counted failed attempts instead of deleting them.
            db.execute(
                update(Analysis)
                .where(
                    Analysis.owner_user_id == owner_user_id,
                    Analysis.status == "processing",
                    Analysis.lease_expires_at <= database_now,
                )
                .values(
                    status="failed",
                    lease_expires_at=None,
                    finished_at=database_now,
                    retention_expires_at=database_now
                    + timedelta(hours=FAILED_ATTEMPT_RETENTION_HOURS),
                    error_code="analysis_abandoned",
                )
            )

            utc_day_start = database_now.replace(hour=0, minute=0, second=0, microsecond=0)
            rolling_start = database_now - timedelta(seconds=60)
            rolling_count = db.scalar(
                select(func.count(Analysis.id)).where(
                    Analysis.owner_user_id == owner_user_id,
                    Analysis.created_at >= rolling_start,
                    Analysis.created_at <= database_now,
                )
            )
            daily_count = db.scalar(
                select(func.count(Analysis.id)).where(
                    Analysis.owner_user_id == owner_user_id,
                    Analysis.created_at >= utc_day_start,
                    Analysis.created_at <= database_now,
                )
            )
            quota_exceeded = (
                int(rolling_count or 0) >= REQUESTS_PER_ROLLING_MINUTE
                or int(daily_count or 0) >= REQUESTS_PER_UTC_DAY
            )

            if not quota_exceeded:
                active_id = db.scalar(
                    select(Analysis.id).where(
                        Analysis.owner_user_id == owner_user_id,
                        Analysis.status == "processing",
                        Analysis.lease_expires_at > database_now,
                    )
                )
                if active_id is not None:
                    # A conflict is still an admitted request, but must never create a
                    # second processing row under uq_analyses_one_processing_per_owner.
                    db.add(
                        Analysis(
                            id=attempt_id,
                            owner_user_id=owner_user_id,
                            status="failed",
                            source_kind="text",
                            source_name=None,
                            include_ai_explanation=False,
                            created_at=database_now,
                            lease_expires_at=None,
                            finished_at=database_now,
                            retention_expires_at=database_now
                            + timedelta(hours=FAILED_ATTEMPT_RETENTION_HOURS),
                            error_code="analysis_already_active",
                            ai_status="not_requested",
                        )
                    )
                    admission = AnalysisAdmission(attempt_id, active_conflict=True)
                else:
                    db.add(
                        Analysis(
                            id=attempt_id,
                            owner_user_id=owner_user_id,
                            status="processing",
                            source_kind="text",
                            source_name=None,
                            include_ai_explanation=False,
                            created_at=database_now,
                            lease_expires_at=database_now
                            + timedelta(seconds=PROCESSING_LEASE_SECONDS),
                            ai_status="not_requested",
                        )
                    )
                    admission = AnalysisAdmission(attempt_id, active_conflict=False)
                db.flush()

            if time.monotonic() >= operation_deadline:
                raise AnalysisOperationExpired

        # Commit stale-claim recovery even when this request is over quota, while
        # inserting no row for the rejected request itself.
        if quota_exceeded:
            raise AnalysisQuotaExceeded
        if admission is None:
            raise RuntimeError("Analysis admission did not produce a result.")
        return admission

    def prepare_attempt(
        self,
        analysis_id: UUID,
        owner_user_id: UUID,
        *,
        source_name: str,
        include_ai_explanation: bool,
    ) -> bool:
        """Store validated safe metadata on this still-live processing attempt."""
        with session_scope(self._factory) as db:
            result = db.execute(
                update(Analysis)
                .where(
                    Analysis.id == analysis_id,
                    Analysis.owner_user_id == owner_user_id,
                    Analysis.status == "processing",
                    Analysis.lease_expires_at > _database_now(db),
                )
                .values(
                    source_name=source_name,
                    include_ai_explanation=include_ai_explanation,
                    ai_status="unavailable" if include_ai_explanation else "not_requested",
                    ai_code="ai_not_enabled" if include_ai_explanation else None,
                )
            )
            return result.rowcount == 1

    def finalize_failed_attempt(
        self,
        analysis_id: UUID,
        owner_user_id: UUID,
        error_code: str,
        *,
        source_name: str | None = None,
    ) -> bool:
        """Retain safe failure metadata for 24 hours without storing request source."""
        with session_scope(self._factory) as db:
            database_now = _database_time(db)
            result = db.execute(
                update(Analysis)
                .where(
                    Analysis.id == analysis_id,
                    Analysis.owner_user_id == owner_user_id,
                    Analysis.status == "processing",
                )
                .values(
                    status="failed",
                    source_name=source_name,
                    lease_expires_at=None,
                    finished_at=database_now,
                    retention_expires_at=database_now
                    + timedelta(hours=FAILED_ATTEMPT_RETENTION_HOURS),
                    error_code=error_code,
                )
            )
            return result.rowcount == 1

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
        with session_scope(self._factory) as db:
            # Use the same clock as admission and recheck the lease at UPDATE time.
            start = db.scalar(
                select(Analysis.created_at)
                .where(
                    Analysis.id == analysis_id,
                    Analysis.owner_user_id == owner_user_id,
                    Analysis.status == "processing",
                )
                .with_for_update()
            )
            if start is None:
                raise AnalysisClaimUnavailable
            if start.tzinfo is None:
                start = start.replace(tzinfo=UTC)
            now = max(start, _database_time(db))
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

    def delete_expired_analyses(
        self, batch_size: int = DEFAULT_RETENTION_CLEANUP_BATCH_SIZE
    ) -> int:
        """Delete one bounded batch of expired terminal analyses across all owners.

        PostgreSQL row locks with SKIP LOCKED allow concurrent cleanup workers and
        user-initiated deletion to proceed without selecting the same parent rows.
        Findings and suggestions are removed by their existing foreign-key cascades;
        linked AI usage rows are retained and detached by ON DELETE SET NULL.
        """
        validate_retention_cleanup_batch_size(batch_size)
        with session_scope(self._factory) as db:
            require_postgresql_retention_cleanup(db)
            expired_ids = (
                select(Analysis.id)
                .where(
                    Analysis.status.in_(("completed", "failed")),
                    Analysis.retention_expires_at <= func.current_timestamp(),
                )
                .order_by(Analysis.retention_expires_at, Analysis.id)
                .limit(batch_size)
                .with_for_update(skip_locked=True)
                .cte("expired_analysis_batch")
            )
            result = db.execute(
                delete(Analysis)
                .where(Analysis.id.in_(select(expired_ids.c.id)))
                .execution_options(synchronize_session=False)
            )
            return max(result.rowcount or 0, 0)

    def delete_expired_ai_usage_calls(
        self, batch_size: int = DEFAULT_RETENTION_CLEANUP_BATCH_SIZE
    ) -> int:
        """Delete one bounded batch of ledger rows after their own expiry deadline."""
        validate_retention_cleanup_batch_size(batch_size)
        with session_scope(self._factory) as db:
            require_postgresql_retention_cleanup(db)
            expired_ids = (
                select(AIUsageCall.id)
                .where(AIUsageCall.retention_expires_at <= func.current_timestamp())
                .order_by(AIUsageCall.retention_expires_at, AIUsageCall.id)
                .limit(batch_size)
                .with_for_update(skip_locked=True)
                .cte("expired_ai_usage_batch")
            )
            result = db.execute(
                delete(AIUsageCall)
                .where(AIUsageCall.id.in_(select(expired_ids.c.id)))
                .execution_options(synchronize_session=False)
            )
            return max(result.rowcount or 0, 0)

    def list_completed(
        self,
        owner_user_id: UUID,
        limit: int,
        cursor: str | None = None,
    ) -> tuple[list[AnalysisHistoryRecord], str | None]:
        """Return one owner's unexpired completed page and its next opaque cursor."""
        if not 1 <= limit <= MAX_HISTORY_PAGE_SIZE:
            raise ValueError("History page size is outside the allowed range.")
        after = _decode_history_cursor(cursor) if cursor is not None else None
        finding_count = (
            select(func.count(Finding.id))
            .where(Finding.analysis_id == Analysis.id)
            .correlate(Analysis)
            .scalar_subquery()
        )
        suggestion_count = (
            select(func.count(Suggestion.id))
            .where(Suggestion.analysis_id == Analysis.id)
            .correlate(Analysis)
            .scalar_subquery()
        )
        with session_scope(self._factory) as db:
            statement = select(Analysis, finding_count, suggestion_count).where(
                Analysis.owner_user_id == owner_user_id,
                Analysis.status == "completed",
                Analysis.retention_expires_at > _database_now(db),
            )
            if after is not None:
                created_at, analysis_id = after
                statement = statement.where(
                    or_(
                        Analysis.created_at < created_at,
                        and_(Analysis.created_at == created_at, Analysis.id < analysis_id),
                    )
                )
            rows = db.execute(
                statement.order_by(Analysis.created_at.desc(), Analysis.id.desc()).limit(limit + 1)
            ).all()

        has_more = len(rows) > limit
        page_rows = rows[:limit]
        records = [
            AnalysisHistoryRecord(analysis, int(findings), int(suggestions))
            for analysis, findings, suggestions in page_rows
        ]
        next_cursor = _encode_history_cursor(records[-1].analysis) if has_more and records else None
        return records, next_cursor

    def get_completed(self, analysis_id: UUID, owner_user_id: UUID) -> Analysis | None:
        """Load an owner's retained completed analysis and ordered response children."""
        result = self.get_completed_with_time(analysis_id, owner_user_id)
        return result[0] if result else None

    def get_completed_with_time(
        self, analysis_id: UUID, owner_user_id: UUID
    ) -> tuple[Analysis, datetime] | None:
        """Read the retained result and export time on the same database connection."""
        with session_scope(self._factory) as db:
            row = db.execute(
                select(Analysis, _database_now(db))
                .options(
                    selectinload(Analysis.findings),
                    selectinload(Analysis.suggestions),
                )
                .where(
                    Analysis.id == analysis_id,
                    Analysis.owner_user_id == owner_user_id,
                    Analysis.status == "completed",
                    Analysis.retention_expires_at > _database_now(db),
                )
            ).one_or_none()
            return (row[0], row[1]) if row is not None else None

    def delete_completed(self, analysis_id: UUID, owner_user_id: UUID) -> bool:
        """Delete only this owner's completed analysis; expiration does not prevent deletion."""
        try:
            with session_scope(self._factory) as db:
                analysis = db.scalar(
                    select(Analysis)
                    .options(
                        selectinload(Analysis.findings),
                        selectinload(Analysis.suggestions),
                        selectinload(Analysis.ai_usage_calls),
                    )
                    .where(
                        Analysis.id == analysis_id,
                        Analysis.owner_user_id == owner_user_id,
                        Analysis.status == "completed",
                    )
                    .with_for_update()
                )
                if analysis is None:
                    return False
                db.delete(analysis)
            return True
        except StaleDataError:
            # Another delete committed after this transaction read the row.
            return False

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


def _database_time(db: ORMSession) -> datetime:
    value = db.scalar(select(_database_now(db)))
    if value is None:
        raise RuntimeError("Database clock is unavailable.")
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _database_now(db: ORMSession):
    """Return a database-clock expression for lease comparisons."""
    if db.get_bind().dialect.name == "postgresql":
        # Unlike CURRENT_TIMESTAMP, clock_timestamp() advances during lock waits.
        return func.clock_timestamp()
    if db.get_bind().dialect.name == "sqlite":
        return func.strftime("%Y-%m-%d %H:%M:%f", "now", type_=DateTime(timezone=True))
    raise RuntimeError("Analysis lease checks require PostgreSQL or SQLite.")


def _encode_history_cursor(analysis: Analysis) -> str:
    """Encode only cursor version, timestamp, and analysis UUID using Base64URL."""
    created_at = analysis.created_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    payload = f"{_CURSOR_VERSION}|{created_at.astimezone(UTC).isoformat()}|{analysis.id}"
    return base64.urlsafe_b64encode(payload.encode("ascii")).decode("ascii").rstrip("=")


def _decode_history_cursor(cursor: str) -> tuple[datetime, UUID]:
    """Strictly decode a versioned Base64URL timestamp/UUID cursor."""
    if not _CURSOR_PATTERN.fullmatch(cursor):
        raise InvalidAnalysisCursor
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.b64decode(padded, altchars=b"-_", validate=True)
        if base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") != cursor:
            raise InvalidAnalysisCursor
        version, timestamp_value, analysis_id_value = raw.decode("ascii").split("|", 2)
        if version != _CURSOR_VERSION:
            raise InvalidAnalysisCursor
        created_at = datetime.fromisoformat(timestamp_value)
        if created_at.tzinfo is None or created_at.utcoffset() is None:
            raise InvalidAnalysisCursor
        return created_at.astimezone(UTC), UUID(analysis_id_value)
    except (UnicodeDecodeError, ValueError, binascii.Error):
        raise InvalidAnalysisCursor from None
