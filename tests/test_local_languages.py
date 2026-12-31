import os

import pytest

from backend.python_sandbox import run_case

SAMPLES = {
    "java": "public class Main {public static void main(String[] args){int n=new java.util.Scanner(System.in).nextInt();System.out.println(n>=100?n-10:n);}}",
    "c": '#include <stdio.h>\nint main(void){int n;scanf("%d",&n);printf("%d",n>=100?n-10:n);}',
    "cpp": "#include <iostream>\nint main(){int n;std::cin>>n;std::cout<<(n>=100?n-10:n);}",
    "go": 'package main\nimport "fmt"\nfunc main(){var n int;fmt.Scan(&n);if n>=100{n-=10};fmt.Println(n)}',
    "js": 'const n=Number(require("fs").readFileSync(0,"utf8"));console.log(n>=100?n-10:n);',
    "ts": 'const n:number=Number(require("fs").readFileSync(0,"utf8"));console.log(n>=100?n-10:n);',
}


@pytest.mark.skipif(os.getenv("PROOFTEST_SANDBOX_TESTS") != "1", reason="Docker Desktop opt-in")
@pytest.mark.parametrize("ext", SAMPLES)
def test_boundary(ext):
    src = SAMPLES[ext]
    assert run_case(src, "100", "100", language=ext)["status"] == "mismatch"
    assert (
        run_case(src.replace(">=", ">"), "100", "100", language=ext, automated=True)["status"]
        == "passed"
    )
    assert run_case("}}}", "100", "", language=ext)["status"] == "compile_error"


@pytest.mark.parametrize("ext", SAMPLES)
def test_repair_prompt(ext):
    import json

    from backend.gemini import prompt

    evidence = {"attempt": 1, "tests": [{"stdin": "100", "expected": "100", "status": "mismatch"}]}
    message = prompt(SAMPLES[ext], ext, [], json.dumps(evidence), repair=True)
    data = json.loads(message.split("\n", 1)[1])
    assert data["source"] == SAMPLES[ext]
    assert data["fixed_cases"] == evidence


def test_unknown_runtime():
    with pytest.raises(ValueError):
        run_case("x", "", "", language="other")


@pytest.mark.skipif(os.getenv("PROOFTEST_SANDBOX_TESTS") != "1", reason="Docker Desktop opt-in")
def test_node_isolation():
    source = """const fs=require('fs');
console.log(process.getuid(), Object.keys(require('os').networkInterfaces()).join(','),
            Boolean(process.env.GEMINI_API_KEY), fs.existsSync('/var/run/docker.sock'));"""
    assert run_case(source, "", "65534 lo false false", language="js")["status"] == "passed"
