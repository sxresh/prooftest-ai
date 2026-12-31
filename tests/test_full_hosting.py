from pathlib import Path

import pytest
from test_preview import config

from backend.preview import preview_settings
from backend.sandbox_client import worker_host


def full():
    return dict(
        config(),
        PROOFTEST_ISOLATED_WORKER="1",
        PROOFTEST_MODAL_BATCH="1",
        PROOFTEST_WORKER_HOST="worker.example.org",
        PROOFTEST_GEMINI_ENABLED="true",
        GEMINI_API_KEY="fixture",
    )


def test_modes_do_not_overlap():
    assert preview_settings(full(), full=True).environment == "production"
    with pytest.raises(ValueError):
        preview_settings(full())
    with pytest.raises(ValueError):
        preview_settings(config(), full=True)


@pytest.mark.parametrize(
    "field",
    [
        "PROOFTEST_MODAL_BATCH",
        "PROOFTEST_ISOLATED_WORKER",
        "PROOFTEST_WORKER_HOST",
        "PROOFTEST_GEMINI_ENABLED",
        "GEMINI_API_KEY",
    ],
)
def test_missing_integration(field):
    env = full()
    del env[field]
    with pytest.raises(ValueError):
        preview_settings(env, full=True)


@pytest.mark.parametrize(
    "bad", ["-F", "127.0.0.1", "user@host", "host.org:22", "host.org\n", "host.org extra"]
)
def test_worker_target(bad):
    with pytest.raises(ValueError):
        worker_host(dict(PROOFTEST_WORKER_HOST=bad))


def test_build_contexts_match():
    root = Path(__file__).resolve().parents[1]
    rules = (root / "Dockerfile.full.dockerignore").read_text()
    assert rules == (root / "Dockerfile.render.dockerignore").read_text()
    for name in ("**/.env*", "**/worker_key", "**/modal.toml", "**/*.pem"):
        assert name in rules.splitlines()
