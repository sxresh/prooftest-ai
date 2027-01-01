# ProofTest

**Check your code against your requirements, review proposed fixes, and see which tests pass before and after a change.**

ProofTest is a web app for students and developers reviewing human-written or AI-generated code. It separates what a tool can spot by reading code from what a test can demonstrate by running it.

[Try the guided example](https://prooftest.in/#how-it-works) · [Open the workspace](https://prooftest.in/app) · [Explore the architecture](docs/ARCHITECTURE.md)

## A bug that runs without errors

A store offers a ₹10 discount **only when the price is above ₹100**. This Python program runs, but it also gives the discount at exactly ₹100.

```python
price = int(input())
print(price - 10 if price >= 100 else price)
```

The proposed fix changes `>=` to `>`. Checking values on both sides of the cutoff shows why the change matters.

| Input | Expected | Original | After the fix |
| ---: | ---: | ---: | ---: |
| 99 | 99 | 99 · Pass | 99 · Pass |
| **100** | **100** | **90 · Fail** | **100 · Pass** |
| 101 | 91 | 91 · Pass | 91 · Pass |

*Illustrative comparison.* The fix resolves the boundary case and preserves both neighbouring cases. Other inputs remain unverified.

## Choose the right check

| Mode | What it tells you | Does it run your code? |
| --- | --- | --- |
| **Quick check** | Finds syntax problems and selected code-quality issues. | No |
| **Requirement check** | Matches explicit text rules against source and highlights relevant lines for review. Plain-language notes guide the reviewer. | No |
| **Test & verify** | Compares actual output with expected output for selected inputs. | Only after separate approval, when sandbox execution is available |

## Try it yourself

1. **Code** · Open the workspace, choose Python and paste the program above. Select **Test & verify**.
2. **Issues** · Enter the examples below, one per line. Check the code, review the cases and approve the test run if available.
3. **Fixes** · In the draft, replace `>=` with `>`. Compare the draft with the original and repeat the same tests.
4. **Results** · Inspect expected and actual outputs. Look for regressions, where a previously passing case now fails. Download your edited code separately from the analysis report.

```text
99 => 99
100 => 100
101 => 91
```

For a source-only check, use `include: total` or `exclude: print(` to look for literal text. A match can occur in a comment, so it does not prove runtime behaviour.

## Languages and tools

| Component | Technology |
| --- | --- |
| Python static checks | Python AST and Ruff |
| Other static checks | Tree-sitter for Java, JavaScript, TypeScript, C, C++ and Go |
| Web interface | React, TypeScript, Vite and Monaco Editor |
| API and storage | FastAPI, PostgreSQL, SQLAlchemy and Alembic |
| Sign-in | Google OpenID Connect |
| Project tests | pytest, Node.js test runner and Playwright |

**Optional repair.** Where enabled, Gemini can propose a draft. The automatic repair workflow tries up to three rounds, compares results and checks for regressions. Review the evidence before adopting a change.

**Availability.** Static checks cover seven languages. File support, sandbox execution and AI assistance depend on the deployment. A static-only deployment cannot verify runtime behaviour.

## Privacy and evidence

- Paste code, upload a file or select one source file from a ZIP. Static analysis sends the selected source to the server without executing it.
- Remove credentials and private data first. Approved sandbox tests and optional cloud AI review can send data to additional services.
- Reports may include filenames and identifiers. Review them before sharing. Keep your own copy of the source.
- **Not run**, **incomplete** and **failed** are different outcomes. A timeout leaves a case unverified. Passing tests provide evidence only for the cases that ran.

## Developer documentation

[Architecture](docs/ARCHITECTURE.md) · [Security design](docs/SECURITY_DESIGN.md) · [Development workflow](docs/DEVELOPMENT_WORKFLOW.md) · [Hosting checklist](docs/FULL_HOSTING.md) · [Progress and known limitations](docs/PROGRESS.md)
