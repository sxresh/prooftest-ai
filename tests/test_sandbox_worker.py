import asyncio
import json
import os
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend import sandbox_client as client
from backend import sandbox_worker as worker
from backend.api.python_tests import Verification

# Local test adapter only. Production worker has no selectable runtime.
ADAPTER = """
import contextlib,json,sys
from backend import sandbox_worker as w
from backend.python_sandbox import run_case
w.reserve=lambda *_:contextlib.nullcontext()
def local(*args,**kwargs):
    assert kwargs.pop('isolated') is True
    return run_case(*args,**kwargs)
w.run_case=local
print(json.dumps(w.execute(sys.stdin.buffer.read())))
"""

PROBES = {
    "py": "import os;print(os.getuid(),os.path.exists('/var/run/docker.sock'))",
    "js": "console.log(process.getuid(),require('fs').existsSync('/var/run/docker.sock'))",
    "ts": "console.log(process.getuid(),require('fs').existsSync('/var/run/docker.sock'))",
    "java": 'class Main {public static void main(String[] a)throws Exception{System.out.println(java.nio.file.Files.getAttribute(java.nio.file.Path.of("Main.java"),"unix:uid")+" "+new java.io.File("/var/run/docker.sock").exists());}}',
    "go": 'package main\nimport ("fmt";"os")\nfunc main(){_,e:=os.Stat("/var/run/docker.sock");fmt.Println(os.Getuid(),e==nil)}',
    "c": '#include <unistd.h>\n#include <stdio.h>\nint main(){printf("%d %d",getuid(),access("/var/run/docker.sock",F_OK)==0);}',
    "cpp": '#include <unistd.h>\n#include <iostream>\nint main(){std::cout<<getuid()<<" "<<(access("/var/run/docker.sock",F_OK)==0);}',
}


def job(src, expected):
    return Verification(
        analysis_id="a", draft=src, consent=True, cases=[dict(stdin="", expected=expected)]
    )


def verify(j, ext):
    request = SimpleNamespace(is_disconnected=AsyncMock(return_value=False))
    return asyncio.run(client.verify_remote(j, ext, "owner", request))


@pytest.mark.skipif(os.getenv("PROOFTEST_SANDBOX_TESTS") != "1", reason="Docker Desktop opt-in")
@pytest.mark.parametrize("ext", PROBES)
def test_local_subprocess_protocol(monkeypatch, ext):
    async def exchange(raw):
        assert set(json.loads(raw)) == {
            "id",
            "owner",
            "language",
            "source",
            "stdin",
            "automated",
            "expiry",
        }
        env = {
            k: os.environ[k]
            for k in ("SystemRoot", "PATH", "USERPROFILE", "TEMP", "TMP")
            if k in os.environ
        }
        proc = subprocess.run(
            [sys.executable, "-c", ADAPTER],
            input=raw,
            env=env,
            timeout=55,
            capture_output=True,
            check=True,
        )
        return json.loads(proc.stdout)

    monkeypatch.setattr(client, "exchange", exchange)
    expected = "65534 " + ("0" if ext in ("c", "cpp") else "False" if ext == "py" else "false")
    assert verify(job(PROBES[ext], expected), ext)[0]["status"] == "passed"


@pytest.mark.parametrize(
    "change",
    [
        {"language": "shell"},
        {"expiry": 1},
        {"id": "bad"},
        {"owner": ""},
        {"expected": "fake"},
        {"runtime": "runc"},
        {"source": "x" * 32769},
        {"automated": 1},
        {"stdin": "x" * 2001},
    ],
)
def test_reject_before_reserving(change, monkeypatch):
    monkeypatch.setattr(worker, "reserve", lambda *_: pytest.fail("invalid envelope accepted"))
    data = dict(
        language="py",
        source="pass",
        owner="a" * 64,
        id="b" * 32,
        expiry=int(time.time()) + 20,
        automated=False,
        stdin="",
    )
    with pytest.raises(ValueError):
        worker.execute(json.dumps({**data, **change}).encode())


@pytest.mark.parametrize(
    "reply", [{}, {"status": "passed"}, {"status": "completed", "stdout": "x" * 32769}]
)
def test_reject_invalid_result(monkeypatch, reply):
    async def exchange(raw):
        return dict(binding=worker.hashlib.sha256(raw).hexdigest(), result=reply)

    monkeypatch.setattr(client, "exchange", exchange)
    with pytest.raises(RuntimeError):
        verify(job("pass", ""), "py")


def test_binding(monkeypatch):
    monkeypatch.setattr(
        client,
        "exchange",
        AsyncMock(
            return_value={"binding": "wrong", "result": {"status": "completed", "stdout": ""}}
        ),
    )
    with pytest.raises(RuntimeError):
        verify(job("pass", ""), "py")


@pytest.mark.parametrize("ext", PROBES)
def test_missing_isolation_fails_closed(ext, monkeypatch):
    from backend import python_sandbox

    monkeypatch.setattr(
        python_sandbox, "os", SimpleNamespace(name="nt", environ={}, getenv=os.getenv)
    )
    monkeypatch.setattr(python_sandbox.shutil, "which", lambda _: "docker")
    with pytest.raises(RuntimeError):
        worker.run_case(PROBES[ext], "", "", language=ext, isolated=True)


@pytest.mark.parametrize("ext", PROBES)
def test_reject_wrong_runtime_before_start(monkeypatch, ext):
    from backend import python_sandbox as runner

    monkeypatch.setattr(
        runner,
        "os",
        SimpleNamespace(
            name="posix",
            getuid=lambda: 1000,
            environ={"PROOFTEST_RUNNER_IMAGE": runner.RUNNER},
            getenv=lambda _, default: default,
        ),
    )
    monkeypatch.setattr(runner.shutil, "which", lambda _: "/usr/bin/docker")
    calls = []
    monkeypatch.setattr(runner.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    monkeypatch.setattr(
        runner.subprocess, "check_output", lambda cmd, **kw: b"runc" if "inspect" in cmd else b""
    )
    monkeypatch.setattr(
        runner.subprocess, "Popen", lambda *a, **kw: pytest.fail("started before validation")
    )
    with pytest.raises(RuntimeError, match="VM runtime required"):
        runner.run_case(PROBES[ext], "", "", language=ext, isolated=True)
    create, cleanup = calls
    assert "--runtime=io.containerd.kata.v2" in create
    assert "--network=none" in create and "--read-only" in create
    assert "--user=65534:65534" in create and "--cap-drop=ALL" in create
    assert "rm" in cleanup and cleanup[-1] == create[create.index("--name") + 1]


@pytest.mark.skipif(
    os.getenv("PROOFTEST_KATA_ACCEPTANCE") != "1", reason="Requires approved isolated host"
)
@pytest.mark.parametrize("ext", PROBES)
def test_dedicated_worker(ext):
    expected = "65534 " + ("0" if ext in ("c", "cpp") else "False" if ext == "py" else "false")
    assert verify(job(PROBES[ext], expected), ext)[0]["status"] == "passed"
    assert verify(job(PROBES[ext], "incorrect"), ext)[0]["status"] == "mismatch"


@pytest.mark.skipif(os.getenv("PROOFTEST_SANDBOX_TESTS") != "1", reason="Docker Desktop opt-in")
def test_worker_bursts(monkeypatch, tmp_path):
    """Real admission, ledger and Docker cases. Substitute local transport for SSH."""
    from backend.python_sandbox import run_case

    monkeypatch.delenv("PROOFTEST_MODAL_BATCH", raising=False)
    monkeypatch.setenv("PROOFTEST_WORKER_PROVIDER", "kata")
    monkeypatch.setattr(worker, "STATE", tmp_path)
    (tmp_path / "enabled").touch()

    def desktop(*args, **kwargs):
        assert kwargs.pop("isolated") is True
        return run_case(*args, **kwargs)

    async def exchange(raw):
        return await asyncio.to_thread(worker.execute, raw)

    monkeypatch.setattr(worker, "run_case", desktop)
    monkeypatch.setattr(client, "exchange", exchange)

    async def scenario():
        gate = client.Admission()
        app = SimpleNamespace(state=SimpleNamespace(worker_admission=gate))
        for ext, source in PROBES.items():
            expected = "65534 " + (
                "0" if ext in ("c", "cpp") else "False" if ext == "py" else "false"
            )

            async def submit(i):
                request = SimpleNamespace(app=app, is_disconnected=AsyncMock(return_value=False))
                try:
                    rows = await client.verify_remote(job(source, expected), ext, i, request)
                    return rows[0]["status"]
                except client.WorkerBusy:
                    return "busy"

            start = time.monotonic()
            statuses = await asyncio.gather(*(submit(i) for i in range(20)))
            print(
                ext,
                round(time.monotonic() - start, 2),
                statuses.count("passed"),
                statuses.count("busy"),
            )
            assert statuses.count("passed") == 2
            assert statuses.count("busy") == 18

    asyncio.run(scenario())
