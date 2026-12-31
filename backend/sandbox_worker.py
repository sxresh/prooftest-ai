"""Forced SSH command. No app configuration, database or provider credentials."""

import hashlib
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from backend.python_sandbox import LANGUAGES, run_case

STATE = Path("/var/lib/prooftest-worker")
MAX_REQUEST = 270000


class AdmissionDenied(Exception):
    """A quota or replay check rejected the request before execution."""


class BudgetExceeded(Exception):
    pass


class WorkerOccupied(Exception):
    """Another batch currently owns the host lock."""


@contextmanager
def reserve(owner, job, count=1):

    # One worker host, one active batch. Never queue source on disk.
    with (STATE / "lock").open("a") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise WorkerOccupied from exc
        else:
            import fcntl

            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise WorkerOccupied from exc
        if not (STATE / "enabled").is_file():
            raise RuntimeError
        ledger = STATE / "quota"
        now = time.time()
        rows = json.loads(ledger.read_bytes()) if ledger.exists() else []
        rows = [row for row in rows if row[0] > now - 60]
        if (
            len(rows) + count > 40
            or sum(r[1] == owner for r in rows) + count > 15
            or any(r[2] == job for r in rows)
        ):
            raise AdmissionDenied
        if os.getenv("PROOFTEST_WORKER_PROVIDER") == "modal":
            # Reserve before starting the VM. Failed work can still cost credits.
            budget = STATE / "modal-budget"
            day = json.loads(budget.read_bytes()) if budget.exists() else []
            day = [entry for entry in day if entry[0] > now - 86400]
            if (
                sum(n for _, _, n in day) + count > 200
                or sum(n for _, who, n in day if who == owner) + count > 40
            ):
                raise BudgetExceeded
            day.append([now, owner, count])
            pending = STATE / "modal-budget.new"
            pending.write_text(json.dumps(day))
            pending.replace(budget)
        rows.extend([[now, owner, job]] * count)
        temp = STATE / "quota.new"
        temp.write_text(json.dumps(rows))
        temp.replace(ledger)
        yield


def execute(raw):
    if len(raw) > MAX_REQUEST:
        raise ValueError
    msg = json.loads(raw)
    if type(msg) is not dict or set(msg) != {
        "owner",
        "id",
        "expiry",
        "language",
        "source",
        "stdin",
        "automated",
    }:
        raise ValueError
    owner, job = msg["owner"], msg["id"]
    if not re.fullmatch("[0-9a-f]{64}", owner) or not re.fullmatch("[0-9a-f]{32}", job):
        raise ValueError
    if type(msg["expiry"]) is not int or not 0 < msg["expiry"] - time.time() <= 30:
        raise ValueError
    source, stdin = msg["source"], msg["stdin"]
    batch = isinstance(stdin, list)
    inputs = stdin if batch else [stdin]
    if (
        msg["language"] not in LANGUAGES
        or type(msg["automated"]) is not bool
        or type(source) is not str
        or not source.strip()
        or len(source.encode()) > 32768
        or "\0" in source
        or not 1 <= len(inputs) <= 5
        or any(not isinstance(x, str) or len(x) > 2000 for x in inputs)
    ):
        raise ValueError
    kwargs = dict(language=msg["language"], automated=msg["automated"], isolated=True)
    if batch:
        if os.getenv("PROOFTEST_WORKER_PROVIDER") != "modal":
            raise ValueError
        from backend.modal_runner import run_batch

        with reserve(owner, job, len(inputs)):
            rows = run_batch(source, inputs, msg["language"], msg["automated"])
        return {"binding": hashlib.sha256(raw).hexdigest(), "result": rows}
    with reserve(owner, job):
        provider = os.getenv("PROOFTEST_WORKER_PROVIDER", "kata")
        if provider == "modal":
            from backend.modal_runner import run_modal

            result = run_modal(source, stdin, msg["language"], msg["automated"])
        elif provider == "kata":
            result = run_case(source, stdin, "", **kwargs)
        else:
            raise RuntimeError("Invalid worker provider")
    if result["status"] in ("passed", "mismatch"):
        result["status"] = "completed"
    return {"binding": hashlib.sha256(raw).hexdigest(), "result": result}


def main():
    try:
        raw = sys.stdin.buffer.read(MAX_REQUEST + 1)
        reply = execute(raw)
        sys.stdout.buffer.write(json.dumps(reply, ensure_ascii=False).encode())
    except BudgetExceeded:
        return 77
    except WorkerOccupied:
        return 76
    except AdmissionDenied:
        return 75
    except Exception:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
