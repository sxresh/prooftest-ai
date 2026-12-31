import asyncio
import json
import os
import socket
import time
from threading import Event, Thread

import httpx
import pytest
import test_analyses as api
import uvicorn
from sqlalchemy import create_engine

from backend import sandbox_worker as worker
from backend.api import python_tests
from backend.sandbox_queue import TicketQueue


def test_rotation_expiry_and_bound(monkeypatch):
    q = TicketQueue()
    assert q.claim("a", None)
    a = q.join("a")
    b = q.join("b")
    assert not q.join("a")
    for i in range(22):
        assert q.join(i)
    assert not q.join("overflow")
    q.release()
    assert not q.claim("a", a)
    assert not q.claim("x", None)
    assert q.claim("b", b)
    q.release()
    now = time.monotonic()
    monkeypatch.setattr("backend.sandbox_queue.time.monotonic", lambda: now + 16)
    assert not q.status("a", a)
    assert q.claim("next", None)


def test_modal_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("PROOFTEST_WORKER_PROVIDER", "modal")
    monkeypatch.setattr(worker, "STATE", tmp_path)
    (tmp_path / "enabled").touch()
    now = time.time()
    ledger = tmp_path / "modal-budget"
    ledger.write_text(json.dumps([[now, "a", 40], [now, "other", 159]]))
    for owner, count in [("a", 1), ("b", 2)]:
        with pytest.raises(worker.BudgetExceeded), worker.reserve(owner, "job", count):
            pytest.fail()
    with worker.reserve("b", "job"):
        pass
    with pytest.raises(worker.BudgetExceeded), worker.reserve("c", "new"):
        pytest.fail()
    monkeypatch.setattr(worker.time, "time", lambda: now + 86401)
    with worker.reserve("c", "new"):
        pass


def test_http_burst(tmp_path, monkeypatch):
    engine = create_engine("sqlite+pysqlite:///" + (tmp_path / "load.db").as_posix())
    api.Base.metadata.create_all(engine)
    app = api.create_app(
        settings=api.SETTINGS,
        database_engine_factory=lambda _: engine,
        provider_transport=httpx.MockTransport(lambda _: httpx.Response(404)),
    )
    monkeypatch.setenv("PROOFTEST_ISOLATED_WORKER", "1")
    monkeypatch.delenv("PROOFTEST_LOCAL_PYTHON", raising=False)
    monkeypatch.delenv("PROOFTEST_MODAL_DEV", raising=False)
    start = Event()
    release = Event()
    calls = []

    docker = os.getenv("PROOFTEST_SANDBOX_TESTS") == "1"
    original = python_tests.verify_remote
    if docker:
        from backend import sandbox_client
        from backend.python_sandbox import run_case

        monkeypatch.setattr(worker, "STATE", tmp_path)
        (tmp_path / "enabled").touch()
        monkeypatch.delenv("PROOFTEST_MODAL_BATCH", raising=False)
        monkeypatch.setenv("PROOFTEST_WORKER_PROVIDER", "kata")

        def desktop(*args, **kwargs):
            assert kwargs.pop("isolated")
            return run_case(*args, **kwargs)

        async def exchange(raw):
            return await asyncio.to_thread(worker.execute, raw)

        monkeypatch.setattr(worker, "run_case", desktop)
        monkeypatch.setattr(sandbox_client, "exchange", exchange)

    async def execute(job, language, user, request):
        calls.append(user)
        start.set()
        async with asyncio.timeout(20):
            while not release.is_set():
                await asyncio.sleep(0.01)
        if docker:
            return await original(job, language, user, request)
        return [{"status": "passed", "stdout": "42"}]

    monkeypatch.setattr(python_tests, "verify_remote", execute)
    server = uvicorn.Server(
        uvicorn.Config(
            app, log_level="error", access_log=False, limit_concurrency=40, timeout_keep_alive=2
        )
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(500):
                if server.started:
                    break
                time.sleep(0.01)
            assert server.started
            runtime = app.state.auth_runtime
            with httpx.Client(
                base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=22
            ) as client:
                headers = []
                bodies = []
                for i in range(20):
                    with runtime.session_factory.begin() as db:
                        user = api.User(oidc_issuer="https://issuer.example", oidc_subject=str(i))
                        db.add(user)
                        db.flush()
                        uid = user.id
                    session = runtime.sessions.create_session(uid)
                    h = {
                        "Origin": api.ORIGIN,
                        "X-CSRF-Token": session.csrf_token,
                        "Cookie": api.SESSION_COOKIE_NAME + "=" + session.session_token,
                    }
                    headers.append(h)
                    res = api._post(client, headers=h, include_security=False)
                    assert res.status_code == 201 or res.status_code == 200
                    bodies.append(
                        dict(
                            analysis_id=res.json()["analysis_id"],
                            draft="print(42)",
                            consent=True,
                            enqueue=True,
                            cases=[dict(stdin="", expected="42")],
                        )
                    )

                def submit(i):
                    return client.post(
                        "/api/v1/analyses/code-tests", json=bodies[i], headers=headers[i]
                    )

                def poll(i, ticket, action="poll"):
                    return client.post(
                        "/api/v1/analyses/sandbox-queue",
                        headers=headers[i],
                        json=dict(ticket=ticket, action=action),
                    )

                with api.ThreadPoolExecutor(max_workers=20) as pool:
                    first = pool.submit(submit, 0)
                    assert start.wait(5)
                    begin = time.monotonic()
                    replies = list(pool.map(submit, range(1, 20)))
                    print(
                        "HTTP burst",
                        [r.status_code for r in replies],
                        round(time.monotonic() - begin, 3),
                    )
                    assert all(r.status_code == 202 for r in replies)
                    order = sorted(range(1, 20), key=lambda i: replies[i - 1].json()["position"])

                    def ticket(i):
                        return replies[i - 1].json()["ticket"]

                    a, b = order[:2]
                    assert poll(b, ticket(a), "cancel").status_code == 404
                    assert poll(a, ticket(a), "cancel").json()["state"] == "cancelled"
                    assert poll(b, ticket(b)).json()["position"] == 1
                    release.set()
                    assert first.result().json()["results"][0]["status"] == "passed"
                    for index, i in enumerate(order[1:], 1):
                        if index % 5 == 0:
                            assert all(
                                r.status_code == 200
                                for r in pool.map(lambda j: poll(j, ticket(j)), order[index:])
                            )
                        assert poll(i, ticket(i)).json()["state"] == "ready"
                        bodies[i]["ticket"] = ticket(i)
                        res = submit(i)
                        assert res.status_code == 200
                        assert res.json()["results"][0]["status"] == "passed"
                    assert submit(b).status_code == 409
                    assert len(set(calls)) == len(calls) == 19
        finally:
            release.set()
            server.should_exit = True
            thread.join(5)
            engine.dispose()


def test_ready_poll_does_not_extend_lease(monkeypatch):
    clock = [100]
    monkeypatch.setattr("backend.sandbox_queue.time.monotonic", lambda: clock[0])
    queue = TicketQueue()
    first = queue.join("a")
    next_ticket = queue.join("b")
    clock[0] += 10
    assert queue.status("a", first)["state"] == "ready"
    assert queue.status("b", next_ticket)["position"] == 2
    clock[0] += 6
    assert queue.status("a", first) is None
    assert queue.claim("b", next_ticket)


def test_expensive_route_capacity():
    from backend.sandbox_queue import RequestCapacity

    async def run():
        done = asyncio.Event()

        async def app(scope, receive, send):
            if scope["path"] != "/health":
                await done.wait()

        gate = RequestCapacity(app)
        responses = []

        async def send(msg):
            responses.append(msg)

        scope = {"type": "http", "path": "/api/v1/analyses"}
        tasks = [asyncio.create_task(gate(scope, None, send)) for _ in range(3)]
        await asyncio.sleep(0)
        await gate(scope, None, send)
        assert responses[0]["status"] == 503
        await gate(dict(scope, path="/health"), None, send)
        assert len(responses) == 2
        done.set()
        await asyncio.gather(*tasks)
        assert gate.running == 0

    asyncio.run(run())
