import json
import os
from unittest.mock import MagicMock

import pytest

from backend import modal_runner as runner
from backend import sandbox_worker

LANGS = ["py", "java", "c", "cpp", "go", "js", "ts"]


@pytest.mark.parametrize("ext", LANGS)
def test_vm_request_and_result(ext):
    sdk = MagicMock()
    vm = sdk.Sandbox.create.return_value
    proc = vm.exec.return_value
    proc.wait.return_value = 0
    proc.stdout.read.return_value = b'{"status":"mismatch","stdout":"42"}'
    assert runner.execute_vm(sdk, "app", "image", "synthetic", "21", ext, True) == {
        "status": "completed",
        "stdout": "42",
    }
    options = sdk.Sandbox.create.call_args.kwargs
    assert options["runtime"] == "vm" and options["block_network"] is True
    assert options["include_oidc_identity_token"] is False
    assert not {"secrets", "volumes", "env", "encrypted_ports", "unencrypted_ports"}.intersection(
        options
    )
    assert options["timeout"] == 100 and options["cpu"][1] == 1 and options["memory"][1] == 3072
    assert "synthetic" not in str(vm.exec.call_args)
    assert json.loads(proc.stdin.write.call_args.args[0]) == dict(
        source="synthetic", stdin="21", language=ext, automated=True
    )
    vm.terminate.assert_called_once_with(wait=True)


@pytest.mark.parametrize("fault", ["startup", "exec", "oversize", "exit", "invalid"])
def test_cleanup(fault):
    sdk = MagicMock()
    vm = sdk.Sandbox.create.return_value
    proc = vm.exec.return_value
    if fault == "startup":
        vm.wait_until_ready.side_effect = TimeoutError
    if fault == "exec":
        vm.exec.side_effect = RuntimeError
    proc.wait.return_value = 1 if fault == "exit" else 0
    proc.stdout.read.return_value = b"x" * 210001 if fault == "oversize" else b'{"status":"forged"}'
    with pytest.raises((TimeoutError, RuntimeError)):
        runner.execute_vm(sdk, "app", "image", "pass", "", "py", False)
    vm.terminate.assert_called_once_with(wait=True)


def test_unpinned(monkeypatch):
    monkeypatch.delenv("PROOFTEST_MODAL_IMAGE", raising=False)
    with pytest.raises(RuntimeError):
        runner.run_modal("pass", "", "py", False)


def test_worker_route(monkeypatch):
    import time
    from contextlib import nullcontext

    monkeypatch.setenv("PROOFTEST_WORKER_PROVIDER", "modal")
    monkeypatch.setattr(sandbox_worker, "reserve", lambda *_: nullcontext())
    monkeypatch.setattr(sandbox_worker, "run_case", lambda *a, **kw: pytest.fail("fallback"))
    raw = json.dumps(
        dict(
            id="a" * 32,
            owner="b" * 64,
            expiry=int(time.time()) + 20,
            source="pass",
            stdin="",
            language="py",
            automated=True,
        )
    ).encode()
    monkeypatch.setattr(runner, "run_modal", lambda *a: {"status": "completed", "stdout": "42"})
    assert sandbox_worker.execute(raw)["result"]["stdout"] == "42"
    monkeypatch.setattr(runner, "run_modal", MagicMock(side_effect=RuntimeError))
    with pytest.raises(RuntimeError):
        sandbox_worker.execute(raw)


@pytest.fixture(scope="module")
def vm_app():
    import modal

    with modal.App().run() as app:
        yield app


@pytest.mark.skipif(os.getenv("PROOFTEST_MODAL_ACCEPTANCE") != "1", reason="Modal VM opt-in")
@pytest.mark.parametrize("ext", LANGS)
def test_real_modal_vm(ext, vm_app):
    from test_local_languages import SAMPLES
    from test_sandbox_worker import PROBES

    expected = "65534 " + ("0" if ext in ("c", "cpp") else "False" if ext == "py" else "false")
    probe = runner.run_modal(PROBES[ext], "", ext, False, app=vm_app)
    assert probe["status"] == "completed" and probe["stdout"].strip() == expected
    src = "print(int(input()))" if ext == "py" else SAMPLES[ext].replace(">=", ">")
    result = runner.run_modal(src, "100", ext, True, app=vm_app)
    assert result["status"] == "completed" and result["stdout"].strip() == "100"
