import asyncio
import base64
import os
import secrets
import subprocess
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from fastapi.testclient import TestClient

from backend import sandbox_client
from backend.production import application


def key():
    return base64.b64encode(secrets.token_bytes(32)).decode()


if __name__ != "__main__" or os.getenv("PT_IMAGE_TEST") != "1":
    raise RuntimeError("Only run in the disposable full image test container")
for directory in ("/etc/secrets", "/etc/prooftest"):
    if any(Path(directory).iterdir()) or not any(
        row.split()[1:3] == [directory, "tmpfs"]
        for row in Path("/proc/mounts").read_text().splitlines()
    ):
        raise RuntimeError("Empty test tmpfs required")

os.environ.update(
    PROOFTEST_ENVIRONMENT="production",
    PROOFTEST_PUBLIC_HOST="prooftest.in",
    GOOGLE_OIDC_CLIENT_ID="test.apps.googleusercontent.com",
    GOOGLE_OIDC_CLIENT_SECRET="fixture",
    DATABASE_URL="postgresql+psycopg://fixture:test@ep-example-pooler.ap-southeast-1.aws.neon.tech/test",
    PROOFTEST_RENDER_PKCE=key(),
    PROOFTEST_RENDER_CSRF=key(),
    PROOFTEST_ISOLATED_WORKER="1",
    PROOFTEST_MODAL_BATCH="1",
    PROOFTEST_WORKER_HOST="worker.example.org",
    PROOFTEST_GEMINI_ENABLED="true",
    GEMINI_API_KEY="fixture",
)
assert os.getuid() == 10001 and not Path("/var/run/docker.sock").exists()
try:
    application()
except FileNotFoundError:
    print("Missing SSH files rejected")
else:
    raise AssertionError()
src = Path("/etc/secrets")
(src / "worker_key").write_bytes(
    Ed25519PrivateKey.generate().private_bytes(Encoding.PEM, PrivateFormat.OpenSSH, NoEncryption())
)
pin = Ed25519PrivateKey.generate().public_key().public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH)
(src / "worker_known_hosts").write_bytes(b"* " + pin)
try:
    application()
except ValueError:
    print("Wildcard pin rejected")
else:
    raise AssertionError()
(src / "worker_known_hosts").write_bytes(b"prooftest-worker.internal " + pin)
app = application()
assert Path("/etc/prooftest/worker_key").stat().st_mode & 0o777 == 0o600
print("Synthetic identity accepted")
assert any(
    "Cancel wait" in f.read_text() and "Gemini" in f.read_text()
    for f in Path("/app/ui/assets").glob("*.js")
)
client = TestClient(app, base_url="https://prooftest.in")
for path in ("/", "/login", "/app/new-analysis", "/health"):
    assert client.get(path).status_code == 200
print("Full UI and routes OK")


async def config(*cmd, **kwargs):
    assert "GEMINI_API_KEY" not in kwargs["env"]
    result = subprocess.run([cmd[0], "-G", *cmd[1:]], capture_output=True, check=True).stdout
    for part in (
        b"hostname worker.example.org",
        b"hostkeyalias prooftest-worker.internal",
        b"stricthostkeychecking true",
        b"user runner",
    ):
        assert part in result, part
    raise StopAsyncIteration()


asyncio.create_subprocess_exec = config
try:
    asyncio.run(sandbox_client.exchange(b""))
except StopAsyncIteration:
    print("OpenSSH config OK")
