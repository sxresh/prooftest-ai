"""Run on Linux with python3 -m unittest discover -s tests -p worker_linux_checks.py."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import sandbox_worker as worker


class WorkerChecks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        state = patch.object(worker, "STATE", Path(temp.name))
        state.start()
        self.addCleanup(state.stop)
        self.flag = worker.STATE / "enabled"
        self.flag.touch()

    def test_switch(self):
        self.flag.unlink()
        with self.assertRaises(RuntimeError), worker.reserve("a", "1"):
            self.fail()

    def test_replay(self):
        with worker.reserve("a", "1"):
            pass
        with self.assertRaises(worker.AdmissionDenied), worker.reserve("a", "1"):
            self.fail()

    def test_concurrency(self):
        with worker.reserve("a", "1"):
            with self.assertRaises(worker.WorkerOccupied), worker.reserve("b", "2"):
                self.fail()

    def test_capacity(self):
        for i in range(15):
            with worker.reserve("a", str(i)):
                pass
        with self.assertRaises(worker.AdmissionDenied), worker.reserve("a", "extra"):
            self.fail()
        for i in range(15, 40):
            with worker.reserve(str(i), str(i)):
                pass
        with self.assertRaises(worker.AdmissionDenied), worker.reserve("new", "new"):
            self.fail()
        with patch.object(worker.time, "time", return_value=worker.time.time() + 61):
            with worker.reserve("a", "new"):
                pass
