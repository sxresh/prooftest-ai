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

RUN apt-get update \
    && apt-get install -y --no-install-recommends openssh-client \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --system --gid 10001 prooftest \
    && useradd --system --uid 10001 --gid prooftest --home-dir /nonexistent \
        --shell /usr/sbin/nologin prooftest \
    && python -c "from urllib.request import urlopen; path='/etc/ssl/certs/rds-global-bundle.pem'; bundle=urlopen('https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem', timeout=30).read(); assert bundle.startswith(b'-----BEGIN CERTIFICATE-----'); open(path, 'wb').write(bundle)"

WORKDIR /app
COPY --from=builder /install/ /usr/local/
COPY alembic.ini ./alembic.ini
COPY backend/ ./backend/
USER 10001:10001

EXPOSE 8000
STOPSIGNAL SIGTERM
CMD ["python", "-m", "uvicorn", "backend.api.app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--workers", "1", "--limit-concurrency", "40", "--timeout-keep-alive", "2", "--timeout-graceful-shutdown", "30"]
