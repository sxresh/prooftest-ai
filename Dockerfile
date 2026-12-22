FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /build
COPY pyproject.toml ./
COPY backend/ ./backend/
RUN python -m pip install --prefix=/install .

FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --system --gid 10001 prooftest \
    && useradd --system --uid 10001 --gid prooftest --home-dir /nonexistent \
        --shell /usr/sbin/nologin prooftest

WORKDIR /app
COPY --from=builder /install/ /usr/local/
COPY alembic.ini ./alembic.ini
COPY backend/ ./backend/
USER 10001:10001

EXPOSE 8000
STOPSIGNAL SIGTERM
CMD ["python", "-m", "uvicorn", "backend.api.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--limit-concurrency", "4", "--timeout-graceful-shutdown", "30"]
