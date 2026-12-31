"""Optional Modal transport for the independent worker. Never deploy an app."""

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext

from backend.python_sandbox import LANGUAGES


def run_modal(source, stdin, language, automated, *, app=None):
    return run_batch(source, [stdin], language, automated, app=app)[0]


def run_batch(source, inputs, language, automated, *, app=None):
    if not 1 <= len(inputs) <= 5:
        raise ValueError
    image_id = os.environ.get("PROOFTEST_MODAL_IMAGE", "")
    if not re.fullmatch(r"im-[a-zA-Z0-9_-]{8,100}", image_id):
        raise RuntimeError("Pinned Modal image required")
    import modal

    image = modal.Image.from_id(image_id)
    name = os.getenv("PROOFTEST_MODAL_APP")
    if app is None and name:
        app = modal.App.lookup(name, create_if_missing=False)
    context = nullcontext(app) if app is not None else modal.App().run()
    with context as active:

        def one(value):
            return execute_vm(modal, active, image, source, value, language, automated)

        with ThreadPoolExecutor(max_workers=3) as pool:
            return list(pool.map(one, inputs))


def execute_vm(sdk, app, image, source, stdin, language, automated):
    if (
        language not in LANGUAGES
        or type(automated) is not bool
        or not source.strip()
        or len(source.encode()) > 32768
        or "\0" in source
        or len(stdin) > 2000
    ):
        raise ValueError
    payload = json.dumps(
        dict(source=source, stdin=stdin, language=language, automated=automated), ensure_ascii=False
    ).encode()
    vm = sdk.Sandbox.create(
        "dockerd",
        "--bridge=none",
        "--iptables=false",
        "--ip6tables=false",
        app=app,
        image=image,
        runtime="vm",
        block_network=True,
        include_oidc_identity_token=False,
        timeout=100,
        cpu=(0.5, 1.0),
        memory=(1024, 3072),
        readiness_probe=sdk.Probe.with_exec("docker", "info", interval_ms=500),
    )
    try:
        vm.wait_until_ready(timeout=25)
        proc = vm.exec(
            "python3", "-I", "-B", "-S", "/opt/prooftest/guest.py", timeout=70, text=False
        )
        proc.stdin.write(payload)
        proc.stdin.write_eof()
        proc.stdin.drain()
        if proc.wait() != 0:
            raise RuntimeError("VM verification failed")
        raw = proc.stdout.read()
        if len(raw) > 210000:
            raise RuntimeError("Invalid guest response")
        result = json.loads(raw)
        if not isinstance(result, dict) or result.get("status") not in (
            "passed",
            "mismatch",
            "runtime_error",
            "compile_error",
            "blocked",
            "timeout",
            "resource_limit",
            "output_limit",
            "invalid_output",
        ):
            raise RuntimeError("Invalid guest result")
        if result["status"] in ("passed", "mismatch"):
            output = result.get("stdout")
            if not isinstance(output, str) or len(output.encode()) > 32768:
                raise RuntimeError("Invalid output")
            return {"status": "completed", "stdout": output}
        return {"status": result["status"]}
    finally:
        vm.terminate(wait=True)
