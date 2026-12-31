"""Cross-language parsing through the real bounded worker."""

import pytest

from backend.analysis_engine import analyze_source


@pytest.mark.parametrize(
    "name,valid,invalid",
    [
        ("Example.java", "class Example { int a = 1; }", "class Example { int a = 1 }"),
        ("main.c", "int main(void){return 0;}", "int main(void){return 0}"),
        ("main.cpp", "int main(){return 0;}", "int main(){return 0}"),
        ("main.go", "package main\nfunc main() {}\n", "package main\nfunc main() {"),
        ("index.js", "const ok = true;", "const x = ;"),
        ("index.ts", "let x: number = 2;", "let x: number = ;"),
    ],
)
def test_language(name, valid, invalid):
    assert not analyze_source(valid, name).findings
    findings = analyze_source(invalid, name).findings
    assert findings and findings[0].severity == "error"
    assert findings[0].origin == "analysis_engine"
    assert findings[0].line_number > 0
