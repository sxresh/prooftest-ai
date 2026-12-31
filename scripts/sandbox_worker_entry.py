"""Root-owned forced command on the dedicated worker only."""

import os
import sys
from pathlib import Path


def main():
    if os.environ.get("SSH_ORIGINAL_COMMAND") != "verify" or os.getuid() == 0:
        return 1
    os.umask(0o077)
    os.environ.clear()
    os.environ["PATH"] = "/usr/bin:/bin"
    config = Path("/etc/prooftest")
    provider = (
        (config / "provider").read_text().strip() if (config / "provider").exists() else "kata"
    )
    os.environ["PROOFTEST_WORKER_PROVIDER"] = provider
    if provider == "modal":
        os.environ["PROOFTEST_MODAL_IMAGE"] = (config / "modal-image").read_text().strip()
        os.environ["MODAL_CONFIG_PATH"] = str(config / "modal.toml")
        if (config / "modal-app").exists():
            os.environ["PROOFTEST_MODAL_APP"] = (config / "modal-app").read_text().strip()
        os.environ["HOME"] = "/var/lib/prooftest-worker"
        import site

        site.addsitedir("/opt/prooftest-worker/sdk")
    elif provider == "kata":
        os.environ["PROOFTEST_RUNNER_IMAGE"] = (config / "runner-image").read_text().strip()
    else:
        return 1
    sys.path.insert(0, "/opt/prooftest-worker")
    from backend.sandbox_worker import main as run

    return run()


if __name__ == "__main__":
    sys.exit(main())
