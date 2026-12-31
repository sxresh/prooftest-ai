import asyncio
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from backend import gemini
from backend import sandbox_client as client
from backend import sandbox_worker as worker
from backend.api.app import validate_production_worker


def test_connect_retry_only(monkeypatch):
    async def run(fault, expected):
        send = AsyncMock(side_effect=[fault, "ok"])
        monkeypatch.setattr(gemini, "_send", send)
        if expected:
            assert await gemini.generate("fixture", "test") == "ok"
        else:
            with pytest.raises(type(fault)):
                await gemini.generate("fixture", "test")
        assert send.await_count == (2 if expected else 1)

    asyncio.run(run(httpx.ConnectTimeout("connect"), True))
    asyncio.run(run(httpx.ReadTimeout("read"), False))
    asyncio.run(run(httpx.WriteError("write"), False))
    asyncio.run(run(gemini.ProviderBusy(), False))


def test_provider_deadline(monkeypatch):
    async def slow(*args):
        await asyncio.sleep(2)

    monkeypatch.setattr(gemini, "_send", slow)
    monkeypatch.setattr(gemini, "PROVIDER_TIMEOUT", 0.1)
    with pytest.raises(TimeoutError):
        asyncio.run(gemini.generate("fixture", "test"))


def test_admission_quota_and_replay(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "STATE", tmp_path)
    (tmp_path / "enabled").touch()
    with worker.reserve("a", "unique", 5):
        with pytest.raises(worker.WorkerOccupied), worker.reserve("b", "another"):
            pytest.fail()
    with pytest.raises(worker.AdmissionDenied), worker.reserve("a", "unique"):
        pytest.fail()
    for n in range(2):
        with worker.reserve("a", str(n), 5):
            pass
    with pytest.raises(worker.AdmissionDenied), worker.reserve("a", "extra"):
        pytest.fail()
    assert len(json.loads((tmp_path / "quota").read_text())) == 15


def fixtures():
    job = SimpleNamespace(
        draft="pass", cases=[SimpleNamespace(stdin="", expected="42")], automated=True
    )
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(worker_admission=client.Admission())),
        is_disconnected=AsyncMock(return_value=False),
    )
    return job, request


def response(raw):
    return {
        "binding": hashlib.sha256(raw).hexdigest(),
        "result": {"status": "completed", "stdout": "42"},
    }


def test_one_waiter_and_overload(monkeypatch):
    monkeypatch.delenv("PROOFTEST_MODAL_BATCH", raising=False)

    async def scenario():
        job, request = fixtures()
        released = asyncio.Event()
        started = asyncio.Event()
        calls = []

        async def exchange(raw):
            calls.append(True)
            started.set()
            await released.wait()
            return response(raw)

        monkeypatch.setattr(client, "exchange", exchange)

        async def run():
            return await client.verify_remote(job, "py", "test", request)

        first = asyncio.create_task(run())
        await asyncio.wait_for(started.wait(), 1)
        second = asyncio.create_task(run())
        await asyncio.sleep(0)
        with pytest.raises(client.WorkerBusy):
            await run()
        assert len(calls) == 1
        released.set()
        assert await first == await second
        assert len(calls) == 2

    asyncio.run(scenario())


def test_pre_execution_retry_only(monkeypatch):
    monkeypatch.delenv("PROOFTEST_MODAL_BATCH", raising=False)
    job, request = fixtures()
    calls = []

    async def exchange(raw):
        calls.append(json.loads(raw)["id"])
        if len(calls) == 1:
            raise client.WorkerBusy
        return response(raw)

    monkeypatch.setattr(client, "exchange", exchange)
    monkeypatch.setattr(client.asyncio, "sleep", AsyncMock())
    assert asyncio.run(client.verify_remote(job, "py", "test", request))[0]["status"] == "passed"
    assert len(set(calls)) == 2
    for error in (client.WorkerQuota, RuntimeError, TimeoutError):
        send = AsyncMock(side_effect=error)
        monkeypatch.setattr(client, "exchange", send)
        with pytest.raises(error):
            asyncio.run(client.verify_remote(job, "py", "test", request))
        assert send.await_count == 1


@pytest.mark.parametrize(
    "name",
    [
        "PROOFTEST_LOCAL_PYTHON",
        "PROOFTEST_MODAL_DEV",
        "MODAL_TOKEN_SECRET",
        "MIGRATION_DATABASE_URL",
    ],
)
def test_production_separation(name, monkeypatch):
    monkeypatch.setenv(name, "1")
    with pytest.raises(RuntimeError):
        validate_production_worker()


def test_provider_capacity_is_distinct():
    async def run():
        transport = httpx.MockTransport(lambda req: httpx.Response(429))
        async with httpx.AsyncClient(transport=transport) as session:
            with pytest.raises(gemini.ProviderBusy):
                await gemini._send(session, "fixture", {})

    asyncio.run(run())


def test_secret_rejected_before_request():
    with pytest.raises(ValueError):
        gemini.prompt("AQ." + "x" * 48, "py", [])


def test_oversize_worker_reply_releases_slot(monkeypatch):
    import sys

    monkeypatch.delenv("PROOFTEST_MODAL_DEV", raising=False)
    monkeypatch.setattr(
        client,
        "SSH",
        (sys.executable, "-c", "import sys;sys.stdin.read();sys.stdout.buffer.write(b'a'*4000000)"),
    )

    async def scenario():
        job, request = fixtures()
        with pytest.raises(RuntimeError):
            await asyncio.wait_for(client.verify_remote(job, "py", "test", request), 8)
        assert not request.app.state.worker_admission.worker.locked()

    asyncio.run(scenario())


def test_untrusted_worker_directory(monkeypatch, tmp_path):
    from pathlib import Path

    from backend.api.app import validate_worker_files

    original = Path.lstat

    def stat(path):
        if path == tmp_path:
            return SimpleNamespace(st_uid=10001, st_mode=0o40777)
        return original(path)

    monkeypatch.setattr(Path, "lstat", stat)
    with pytest.raises(RuntimeError, match="SSH directory"):
        validate_worker_files(tmp_path, 10001)
