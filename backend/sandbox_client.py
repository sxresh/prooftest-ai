"""Isolated worker exchanges for individual cases or fixed batches. No Docker privileges needed."""

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path
from uuid import uuid4

from backend.sandbox_queue import TicketQueue

SSH = (
    "/usr/bin/ssh",
    "-F",
    "/dev/null",
    "-T",
    "-a",
    "-x",
    "-oBatchMode=yes",
    "-oIdentitiesOnly=yes",
    "-oIdentityAgent=none",
    "-oStrictHostKeyChecking=yes",
    "-oGlobalKnownHostsFile=/dev/null",
    "-oUserKnownHostsFile=/etc/prooftest/worker_known_hosts",
    "-oClearAllForwardings=yes",
    "-oConnectTimeout=5",
    "-oUpdateHostKeys=no",
    "-i",
    "/etc/prooftest/worker_key",
    "runner@prooftest-worker.internal",
    "verify",
)


class WorkerBusy(RuntimeError):
    """No sandbox started. Safe to retry after admission becomes available."""


class WorkerBudget(RuntimeError):
    pass


class WorkerQuota(RuntimeError):
    """The worker refused this envelope. Do not resubmit it."""


class Admission:
    """One active job and at most one in-memory waiter per API process."""

    def __init__(self):
        self.queue = TicketQueue()
        self.slots = asyncio.Semaphore(2)
        self.worker = asyncio.Lock()


def worker_host(env):
    host = env.get("PROOFTEST_WORKER_HOST", "prooftest-worker.internal")
    if len(host) > 253 or not re.fullmatch(
        r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host
    ):
        raise ValueError("Invalid SSH worker hostname")
    return host


async def exchange(raw):
    cmd = SSH
    if os.getenv("PROOFTEST_WORKER_HOST"):
        cmd = (
            *SSH[:-2],
            "-oHostKeyAlias=prooftest-worker.internal",
            "-oPreferredAuthentications=publickey",
            "runner@" + worker_host(os.environ),
            "verify",
        )
    env = {
        "PATH": "/usr/bin:/bin",
        **{
            k: os.environ[k]
            for k in ("SystemRoot", "USERPROFILE", "TEMP", "TMP", "LOCALAPPDATA", "APPDATA")
            if os.name == "nt" and k in os.environ
        },
    }
    if os.getenv("PROOFTEST_MODAL_DEV") == "1":
        python = Path(os.environ.get("PROOFTEST_MODAL_PYTHON", ""))
        if not python.is_absolute() or not python.is_file():
            raise RuntimeError("Missing worker interpreter")
        cmd = (
            str(python),
            "-I",
            str(Path(__file__).resolve().parents[1] / "scripts/modal_dev_worker.py"),
        )
        env.update(
            PROOFTEST_MODAL_DEV="1",
            PROOFTEST_MODAL_IMAGE=os.getenv("PROOFTEST_MODAL_IMAGE", ""),
            HOME=str(Path.home()),
            PROOFTEST_MODAL_DEV_STATE=os.getenv(
                "PROOFTEST_MODAL_DEV_STATE", str(Path.home() / ".prooftest-modal")
            ),
        )
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(250):
            proc.stdin.write(raw)
            await proc.stdin.drain()
            proc.stdin.close()
            reply = bytearray()
            while chunk := await proc.stdout.read(8192):
                reply.extend(chunk)
                if len(reply) > 1050000:
                    raise RuntimeError
            status = await proc.wait()
            if status == 77:
                raise WorkerBudget
            if status == 75:
                raise WorkerQuota
            if status == 76:
                raise WorkerBusy
            if status:
                logging.getLogger(__name__).warning("sandbox: worker exit %d", status)
                raise RuntimeError
            try:
                return json.loads(reply)
            except (ValueError, RecursionError):
                logging.getLogger(__name__).warning("sandbox: invalid worker response")
                raise
    except TimeoutError:
        logging.getLogger(__name__).warning("sandbox: worker timeout")
        raise
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            # A full stdout pipe can keep asyncio.wait() pending even after kill.
            async with asyncio.timeout(5):
                while await proc.stdout.read(8192):
                    pass
                await proc.wait()


async def verify_remote(job, language, user_id, request):
    app = getattr(request, "app", None)
    gate = app.state.worker_admission if app is not None else Admission()
    if gate.slots.locked():
        raise WorkerBusy
    async with gate.slots:
        try:
            await asyncio.wait_for(gate.worker.acquire(), timeout=40)
        except TimeoutError:
            raise WorkerBusy from None
        try:
            return await _verify_admitted(job, language, user_id, request)
        finally:
            gate.worker.release()


async def _verify_admitted(job, language, user_id, request):

    results = []
    batch = os.getenv("PROOFTEST_MODAL_BATCH") == "1"
    groups = [job.cases] if batch else [[case] for case in job.cases]
    for group in groups:
        raw, reply = await _dispatch(job, language, user_id, request, group, batch)
        if not isinstance(reply, dict) or reply.get("binding") != hashlib.sha256(raw).hexdigest():
            logging.getLogger(__name__).warning("sandbox: invalid response binding")
            raise RuntimeError
        rows = reply.get("result") if batch else [reply.get("result")]
        if not isinstance(rows, list) or len(rows) != len(group):
            raise RuntimeError
        for case, row in zip(group, rows, strict=True):
            if not isinstance(row, dict):
                raise RuntimeError
            status = row.get("status")
            if status == "completed":
                actual = row.get("stdout")
                if not isinstance(actual, str) or len(actual.encode()) > 32768:
                    raise RuntimeError
                expected = case.expected.replace("\r\n", "\n").removesuffix("\n")
                match = actual.removesuffix("\n") == expected
                results.append({"status": "passed" if match else "mismatch", "stdout": actual})
            elif status in (
                "compile_error",
                "timeout",
                "runtime_error",
                "resource_limit",
                "output_limit",
                "invalid_output",
                "blocked",
            ):
                results.append({"status": status})
            else:
                raise RuntimeError
    return results


async def _dispatch(job, language, user_id, request, group, batch):
    for delay in (0, 1, 3):
        if delay:
            await asyncio.sleep(delay)
        if await request.is_disconnected():
            raise RuntimeError
        raw = json.dumps(
            dict(
                owner=hashlib.sha256(str(user_id).encode()).hexdigest(),
                id=uuid4().hex,
                expiry=int(time.time()) + 20,
                language=language,
                source=job.draft,
                stdin=[c.stdin for c in group] if batch else group[0].stdin,
                automated=job.automated,
            ),
            ensure_ascii=False,
        ).encode()
        try:
            return raw, await exchange(raw)
        except WorkerBusy:
            if delay == 3:
                raise
