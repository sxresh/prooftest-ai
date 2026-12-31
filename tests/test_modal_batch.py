import asyncio
import json
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend import modal_runner, sandbox_client, sandbox_worker
from backend.api.python_tests import Verification


def test_limit_and_order(monkeypatch):
    sdk = MagicMock()
    monkeypatch.setitem(sys.modules, "modal", sdk)
    monkeypatch.setenv("PROOFTEST_MODAL_IMAGE", "im-123456789")
    barrier = threading.Barrier(3, timeout=4)
    values = ["1", "2", "3", "4", "5"]

    def run(client, app, image, source, value, language, automated):
        if value in values[:3]:
            barrier.wait()
        return value

    monkeypatch.setattr(modal_runner, "execute_vm", run)
    assert modal_runner.run_batch("pass", values, "py", True, app=object()) == values
    sdk.Image.from_id.assert_called_once()
    with pytest.raises(ValueError):
        modal_runner.run_batch("pass", values + ["6"], "py", True)


@pytest.mark.parametrize("mode", ["ok", "short", "wrong", "quota", "disabled", "kata"])
def test_worker_protocol(mode, tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox_worker, "STATE", tmp_path)
    monkeypatch.setenv("PROOFTEST_MODAL_BATCH", "1")
    monkeypatch.setenv("PROOFTEST_WORKER_PROVIDER", "kata" if mode == "kata" else "modal")
    if mode != "disabled":
        (tmp_path / "enabled").touch()

    def batch(source, inputs, language, automated):
        assert inputs == ["1", "2", "3"]
        return [{"status": "completed", "stdout": str(int(i) * 2)} for i in inputs]

    monkeypatch.setattr(modal_runner, "run_batch", batch)

    async def exchange(raw):
        assert b"expected" not in raw
        reply = sandbox_worker.execute(raw)
        if mode == "short":
            reply["result"].pop()
        if mode == "wrong":
            reply["binding"] = "incorrect"
        return reply

    monkeypatch.setattr(sandbox_client, "exchange", exchange)
    job = Verification(
        analysis_id="a",
        consent=True,
        draft="sample",
        cases=[{"stdin": str(i), "expected": str(2 * i)} for i in (1, 2, 3)],
    )
    request = SimpleNamespace(is_disconnected=AsyncMock(return_value=False))

    def check():
        return asyncio.run(sandbox_client.verify_remote(job, "py", "user", request))

    if mode in ("short", "wrong", "disabled", "kata"):
        with pytest.raises((RuntimeError, ValueError)):
            check()
        return
    assert [r["status"] for r in check()] == ["passed"] * 3
    assert len(json.loads((tmp_path / "quota").read_text())) == 3
    if mode == "quota":
        for _ in range(4):
            check()
        with pytest.raises(sandbox_worker.AdmissionDenied):
            check()
