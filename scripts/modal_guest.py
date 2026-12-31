"""Trusted VM supervisor. Only the inner Docker container sees the test program."""

import json
import subprocess
import sys


def main():
    sys.path.insert(0, "/opt/prooftest")
    from python_sandbox import GUEST_RUNNER, run_case

    data = json.loads(sys.stdin.buffer.read(160001))
    subprocess.run(
        ["docker", "load", "-i", "/opt/prooftest/runner.tar.gz"],
        check=True,
        timeout=25,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    actual = subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{.Id}}", GUEST_RUNNER], timeout=3
    )
    if actual.decode().strip() != GUEST_RUNNER:
        raise RuntimeError
    result = run_case(
        data["source"],
        data["stdin"],
        "",
        language=data["language"],
        automated=data["automated"],
        modal_guest=True,
    )
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode())


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(1)
