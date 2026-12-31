"""Build a private test image containing only an approved runner and two trusted files."""

import gzip
import shutil
import subprocess
import tempfile
from pathlib import Path

from backend.python_sandbox import RUNNER

ROOT = Path(__file__).resolve().parents[1]


def archive(target):
    with subprocess.Popen(["docker", "save", RUNNER], stdout=subprocess.PIPE) as proc:
        with gzip.open(target, "wb", compresslevel=1) as out:
            shutil.copyfileobj(proc.stdout, out, length=1024 * 1024)
        if proc.wait():
            raise RuntimeError("Docker image export failed")


def build():
    import modal

    with tempfile.TemporaryDirectory() as directory:
        target = Path(directory) / "runner.tar.gz"
        archive(target)
        image = (
            modal.Image.debian_slim(python_version="3.12")
            .apt_install("docker.io")
            .add_local_file(target, "/opt/prooftest/runner.tar.gz", copy=True)
            .add_local_file(
                ROOT / "backend/python_sandbox.py", "/opt/prooftest/python_sandbox.py", copy=True
            )
            .add_local_file(ROOT / "scripts/modal_guest.py", "/opt/prooftest/guest.py", copy=True)
        )
        with modal.App().run() as app:
            return image.build(app).object_id


if __name__ == "__main__":
    print(build())
