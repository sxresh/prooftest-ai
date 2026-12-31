import os

import pytest

from backend.python_sandbox import run_case

pytestmark = pytest.mark.skipif(
    os.getenv("PROOFTEST_SANDBOX_TESTS") != "1", reason="Requires local Docker Desktop"
)


@pytest.mark.parametrize(
    "source,stdin,expected,status",
    [
        ("print(int(input()) * 2)", "12\n", "24", "passed"),
        ("print('wrong')", "", "right", "mismatch"),
        ("print('é')", "", "é", "passed"),
        ("print('a  ')", "", "a", "mismatch"),
        ("raise ValueError()", "", "", "runtime_error"),
        ("if True", "", "", "runtime_error"),
        ("import time; time.sleep(8)", "", "", "timeout"),
        ("while True: pass", "", "", "resource_limit"),
        ("print('x'*40000)", "", "", "output_limit"),
        ("import sys; sys.stderr.write('x'*40000)", "", "", "output_limit"),
        ("open('/blocked','w')", "", "", "runtime_error"),
        ("open('/tmp/isolated','w').close()", "", "", "passed"),
        ("import os;print(os.path.exists('/tmp/isolated'))", "", "False", "passed"),
        (
            "import os;print(os.getuid(),sorted(os.listdir('/sys/class/net')))",
            "",
            "65534 ['lo']",
            "passed",
        ),
    ],
)
def test_real_isolation(source, stdin, expected, status):
    result = run_case(source, stdin, expected)
    assert result["status"] == status
    if status not in ("passed", "mismatch"):
        assert "stdout" not in result


@pytest.mark.parametrize("source", ["import os", "open('file')", "print(__builtins__)", "if :"])
def test_automated_drafts_blocked(source):
    assert run_case(source, "", "", automated=True) == {"status": "blocked"}


def test_automated_draft_retested():
    assert run_case("print(int(input()) + 1)", "5", "6", automated=True)["status"] == "passed"
