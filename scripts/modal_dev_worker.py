"""Development-only stdin worker for a separate Modal SDK virtual environment."""

import os
import sys
from pathlib import Path


def main():
    if os.environ.get("PROOFTEST_MODAL_DEV") != "1":
        return 1
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from backend import sandbox_worker

    sandbox_worker.STATE = Path(os.environ["PROOFTEST_MODAL_DEV_STATE"])
    os.environ["PROOFTEST_WORKER_PROVIDER"] = "modal"
    return sandbox_worker.main()


if __name__ == "__main__":
    sys.exit(main())
