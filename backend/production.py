"""Full single-origin container. Run only with a dedicated external Modal worker."""

import os
from pathlib import Path
from tempfile import NamedTemporaryFile


# Spawned AST workers re-import this module under the analysis deadline.
def install_identity(source: Path, target: Path):
    """Convert runtime mounts into owner-only files for the non-root OpenSSH client."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey,
        Ed25519PublicKey,
    )
    from cryptography.hazmat.primitives.serialization import (
        load_ssh_private_key,
        load_ssh_public_key,
    )

    info = target.lstat()
    if (
        target.is_symlink()
        or not target.is_dir()
        or info.st_mode & 0o077
        or info.st_uid != os.getuid()
    ):
        raise ValueError("Unsafe worker identity directory")
    key = (source / "worker_key").read_bytes()
    pin = (source / "worker_known_hosts").read_bytes().strip()
    if not isinstance(load_ssh_private_key(key, password=None), Ed25519PrivateKey):
        raise ValueError("Expected dedicated Ed25519 identity")
    alias, sep, public = pin.partition(b" ")
    if (
        not sep
        or alias != b"prooftest-worker.internal"
        or len(pin.splitlines()) != 1
        or not isinstance(load_ssh_public_key(public), Ed25519PublicKey)
    ):
        raise ValueError("Expected one pinned Ed25519 worker host")
    for name, contents in (("worker_key", key), ("worker_known_hosts", pin)):
        with NamedTemporaryFile(dir=target, delete=False) as f:
            f.write(contents.rstrip() + b"\n")
        os.replace(f.name, target / name)


def application():
    from backend.api.app import validate_production_worker
    from backend.preview import make_preview, preview_settings

    settings = preview_settings(os.environ, full=True)
    install_identity(Path("/etc/secrets"), Path("/etc/prooftest"))
    validate_production_worker()
    return make_preview(settings, Path("/app/ui"))


if __name__ == "__main__":
    from backend.analysis_engine import warm_parser

    warm_parser()

    import uvicorn

    try:
        app = application()
    except Exception:
        raise SystemExit("Invalid full hosting configuration or missing worker identity.") from None
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=int(os.getenv("PORT", "10000")),
        proxy_headers=False,
        access_log=False,
        limit_concurrency=40,
        timeout_keep_alive=2,
        timeout_graceful_shutdown=30,
    )
