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


def test_spawned_parser_does_not_import_web_application():
    import subprocess
    import sys

    subprocess.run(
        [
            sys.executable,
            "-c",
            "import backend.production, sys; "
            "assert not {'backend.api.app', 'backend.preview', 'uvicorn'} & sys.modules.keys()",
        ],
        check=True,
    )


def test_linux_parser_reuses_server_but_isolates_jobs():
    import subprocess
    import sys

    if sys.platform != "linux":
        pytest.skip("Linux production parser")
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import time
from backend.analysis_engine import warm_parser, _parse_in_worker, AnalysisConfig
warm_parser()
for code, expected in [('if :', True), ('print(1)', False)]:
    result = _parse_in_worker(code, 'test.py', AnalysisConfig(), deadline=time.monotonic()+5)
    assert bool(result.syntax_error) == expected
""",
        ],
        check=True,
        timeout=60,
    )
