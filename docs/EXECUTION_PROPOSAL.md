# Isolated execution proposal

Public execution remains a proposal. Local opt-in tests are described below. Generating or downloading a plan never queues work.

## First release boundary

Start with a single Python file and explicit standard input and expected stdout pairs. The user must confirm the cases and opt in to a specific source revision. Generated placeholders and source text checks are ineligible. Reject archives, dependency installation, shell commands and network access. Treat model output and submitted files as untrusted.

## Proposed flow

1. FastAPI verifies session, origin, CSRF, ownership, per-user limits and a digest binding the exact file to the confirmed cases. Return an opaque job ID. Limit concurrent jobs and expire queue entries.
2. A separate executor on disposable compute receives only the source, case inputs, job ID and deadline. Never expose application credentials, host directories or a container socket to the workload. The API process has no container management privileges.
3. Start a fresh isolated sandbox per case with a pinned runtime, non-root UID, no network, read-only root, bounded scratch space, all capabilities dropped, no new privileges and a restrictive syscall policy. Require a hardened isolation layer for public untrusted workloads. Fail closed if enforcement is missing.
4. Proposed initial limits per case are 2 CPU seconds, 5 seconds wall time, 128 MiB RAM, 16 processes and 32 KiB combined stdout and stderr. A separate watchdog kills the entire job on timeout, cancellation or output overflow. Destroy the sandbox on every path.
5. Compare stdout outside the sandbox. Keep expected results immutable. Distinguish pass, mismatch, runtime error, timeout, resource limit and infrastructure failure. Show exactly which cases ran. Never turn partial results into a verification claim.
6. Scope results to the owner. Escape output when rendering. Avoid logging source, inputs and output. Delete temporary payloads on completion or expiry.

## Release gates

Require independent security review, explicit approval, verified isolation and cleanup, cross-account denial tests, cancellation and resource-limit tests, and a working kill switch. Keep execution disabled until those gates pass. No deployment or infrastructure is authorized by this document.

## Local implementation status

A development-only prototype now supports single-file stdin/stdout tests on Windows with Docker Desktop Linux containers. The public release gates above remain open. The local API process has Docker access and invokes the CLI directly. This is a shared-kernel boundary for trusted samples, unsuitable for hostile code or public service. Never expose this server through a tunnel. No independent worker, durable job queue, cancellation API or cross-process quota exists. Closing a tab does not cancel a submitted batch.

Use Python image python@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 from the official Docker image library. Pull it explicitly before use. Run one loopback Uvicorn process in development with --no-proxy-headers and PROOFTEST_LOCAL_PYTHON=1. Leave this variable unset to disable. The endpoint requires an authenticated session, allowed local origin, CSRF token, owned Python analysis, explicit consent and a supplied draft. Only use localhost port 5173. The analysis identifies the owner and language, not the original file contents. Verification covers the submitted draft digest only.

A request runs up to five cases in sequence, 32 KiB of UTF-8 source, 2000 characters per stdin and expected field, 15 cases per minute per process. Each case has a 4-second interpreter deadline, 2 CPU seconds per process, 128 MiB memory, 16 PIDs and 32 KiB combined output. Compare UTF-8 stdout with CRLF normalized and one trailing newline ignored. Nonzero exit never passes. Results are separate from static reports and exist in memory or user exports only. Exports contain test data and actual output. Avoid secrets. Docker removal runs in a finally block. After a daemon or host crash check for orphaned pt-case- containers before restarting.

## Additional local runtimes

The same local opt-in enables POST /api/v1/analyses/code-tests for Python and six additional languages. The legacy python-tests endpoint accepts Python only. The server derives the runtime from the authenticated owner's completed analysis. A ZIP project, external dependencies, command arguments and interactive prompts are unsupported. Use Main in Java 17, C17, C++17, Go with CGO off, JavaScript on Node or TypeScript targeting CommonJS. TypeScript supplies minimal require and process declarations.

Build from the repository root in PowerShell and pin the resulting local image ID in the server process before starting it. The base is pinned but Debian packages can change on rebuild. Review the image before use.

~~~powershell
Get-Content -Raw scripts/Dockerfile.sandbox | docker build -t prooftest-sandbox:local -
$env:PROOFTEST_RUNNER_IMAGE = docker image inspect prooftest-sandbox:local --format '{{.Id}}'
~~~

The six additional runtimes have 384 MiB memory, 48 tasks, 64 MiB temporary storage and a 14 second compiler deadline. C, C++ and Go also get a 32 MiB executable temporary filesystem for the binary. The compiler runs inside each disposable container. Compiler diagnostics are not returned. Python's AST policy does not apply to other languages. Automatic repair may execute unreviewed model output with explicit consent. Use only trusted, non-sensitive local examples. Three proposals maximum, unchanged tests, no replacement on regressions. Passing a sample suite does not establish general correctness.

An independent worker path is now implemented but disabled. See SANDBOX_WORKER.md. Local mode still uses Docker Desktop directly.
