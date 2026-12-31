# Isolated worker release gate

Status is disabled and unprovisioned. Do not expose the local server, Docker Desktop or the SSH worker to the Internet. This is a single-worker design for validation on dedicated Linux compute. No cloud resources or keys are created by the repository.

## Trust boundaries

The browser submits consent, draft and fixed examples to the authenticated code-tests endpoint. The API checks CSRF, origin and analysis ownership and chooses the language from the stored filename. Only the API compares expected output. The worker sees source, stdin, language, automated mode, a pseudonymous owner digest, random case ID and expiry. SSH authenticates the channel. A digest binds each response to its request. There is no durable source queue. Jobs are synchronous and an interrupted batch returns no partial verification.

Use a separate API identity with no Docker privileges or worker filesystem access. The client uses the system OpenSSH binary, private DNS prooftest-worker.internal, a pinned /etc/prooftest/worker_known_hosts and a dedicated /etc/prooftest/worker_key readable only by that API identity. Do not forward agents or user keys. Only the API host should reach the worker SSH port. Deny worker outbound traffic and metadata access. Never provision database or Gemini credentials on the worker.

## Worker host contract

Use a dedicated disposable Linux VM with hardware virtualization, cgroup v2, Docker and audited Kata Containers configured under io.containerd.kata.v2. Verify real guest isolation independently. Docker runtime name checks alone cannot prove VM isolation. Do not substitute runc. The existing in-guest cgroup, seccomp, network and filesystem checks must pass unchanged. Preload both reviewed images. Store the full local sha256 image ID for the additional languages in root-owned /etc/prooftest/runner-image.

Install only backend/__init__.py, backend/python_sandbox.py, backend/sandbox_worker.py and scripts/sandbox_worker_entry.py under root-owned /opt/prooftest-worker preserving paths. The runner account needs the dedicated Docker socket, which grants host-level power. Isolate that host from all application services. Disable password authentication, interactive access, forwarding and user environment overrides. Restrict its sole authorized key with restrict and this forced command.

    /usr/bin/python3 -I -B -S /opt/prooftest-worker/scripts/sandbox_worker_entry.py

Use a private runner-owned /var/lib/prooftest-worker directory and synchronized clocks. Without an enabled marker file there, new cases fail closed. Removing the marker stops admission only. Host locking admits one batch at a time, up to 15 per owner and 40 total per rolling minute. Ledger entries contain only timestamps, owner digests and case IDs, pruned on subsequent admissions. Destroy the volume with the host. Stale pt-case containers prevent admission pending inspection and cleanup.

## Before activation

Keep PROOFTEST_ISOLATED_WORKER unset and PROOFTEST_LOCAL_PYTHON unset on the public API. After review, the remote API mode requires PROOFTEST_ISOLATED_WORKER=1 alone. No local fallback exists for remote mode. Keep all forwarding traffic private. Test SSH authentication, VM creation, guest limits, cancellation, crash cleanup, worker replacement, overload and all seven languages on the actual dedicated host. Require independent security review, a host watchdog for interrupted processes and explicit release approval. Local subprocess tests replace SSH and the VM runtime with a test adapter and cannot establish public readiness.


After separate authorization on a configured private test host, run PROOFTEST_KATA_ACCEPTANCE=1 python -m pytest tests/test_sandbox_worker.py -k dedicated_worker. This uses the real SSH client and synthetic programs for both matching and deliberately wrong expectations. Inspect VM lifecycle independently.

## Optional Modal VM provider

Disabled by default. A separate Linux SSH broker still validates requests, locks admission and tracks quotas. In Modal mode this broker needs no Docker access. It requires outbound access to Modal and a dedicated, restricted workspace credential. The broker sees submitted data. The configured cloud provider also receives the source and stdin. Do not use confidential data or enable public traffic before provider disclosure, consent and retention review.

For a private acceptance run, install scripts/modal-requirements.txt into a separate environment. Confirm workspace credentials and available spending allowance first. From the repository root, python -m scripts.modal_image exports the exact reviewed Docker image ID in backend/python_sandbox.py, compresses it in a temporary directory and builds a private Modal image with two trusted Python files. This transfers a large image and can incur charges. No project directory, environment file, API key or submitted source goes into the build. Record the returned image ID as PROOFTEST_MODAL_IMAGE. Set PROOFTEST_MODAL_ACCEPTANCE=1 and run python -m pytest tests/test_modal_runner.py -k real_modal_vm with both test and SDK dependencies. The seven cases request fourteen disposable VMs. No app deployment is required. Check billing and termination after the test.

For the broker, the optional root-owned /etc/prooftest/provider file must contain modal. The image ID belongs in /etc/prooftest/modal-image and the restricted SDK profile in /etc/prooftest/modal.toml. Install the SDK dependencies into the root-owned /opt/prooftest-worker/sdk and include backend/modal_runner.py. Keep the broker disabled until verified. Never place credentials in guest images or upload them to the application repository.

Each VM requests blocked networking, no identity token, a 100 second lifetime and capped resources. It runs a trusted supervisor that loads the fixed Docker archive offline. Only an inner non-root, read-only, network-disabled container runs the submitted program. The API keeps expected answers and compares returned output. No fallback is allowed. Live acceptance must verify nested Docker, cgroup and network enforcement, image loading time, VM cleanup, cancellation and cost. A mock SDK test cannot establish any of these.

The Modal acceptance suite shares an ephemeral app across cases to avoid app creation throttling. Each VM is still disposable. For later broker use, /etc/prooftest/modal-app can identify an existing app for lookup without creation. Without this setting the worker opens a temporary app per case and can hit provider rate limits. The batch transport timeout is 250 seconds and the API batch deadline is 650 seconds. Interactive use needs a job queue and cancellation before release.

Docker Desktop exports an OCI index. The inner Docker daemon loads the reviewed amd64 config digest. Verify both pins against the archive on each rebuild. The VM branch checks zero system swap and no active non-loopback interfaces or external routes because the guest kernel exposes inactive tunnel devices and lacks cgroup swap accounting. The desktop and Kata checks remain separate. No source is sent in process arguments. Stored build layers include toolchains and the trusted supervisor.

## Batch execution and browser verification

PROOFTEST_MODAL_BATCH=1 on the API sends one ordered list of up to five stdin values per version. The Modal worker checks and reserves the whole batch under its lock. It resolves the image once and shares one app context. Up to three threads create separate disposable VMs, each with a new inner container. The client rejects missing, extra or incorrectly bound replies and compares each output with its expected answer locally. Never enable batching for Kata.

For local integration testing only, set PROOFTEST_ISOLATED_WORKER=1, PROOFTEST_MODAL_BATCH=1 and PROOFTEST_MODAL_DEV=1 in the test process. Leave PROOFTEST_LOCAL_PYTHON unset. Set PROOFTEST_MODAL_PYTHON to the absolute interpreter of the Modal SDK environment and PROOFTEST_MODAL_IMAGE to a reviewed image ID. The development process runs scripts/modal_dev_worker.py with a restricted environment and the local SDK login. Its admission directory defaults to ~/.prooftest-modal and requires an enabled marker. The browser test supplies a temporary directory. Development transport requires a loopback request in development and cannot be selected in production. The Linux SSH path remains separate.

The opt-in test requires an already running localhost Vite app, Chrome, Python Playwright, pypdf, and Gemini enabled in the test process. With the worker interpreter and image configured, run PROOFTEST_CHROME_MODAL_TEST=1 python -m pytest tests/test_modal_chrome.py. This consumes provider credits and sends synthetic examples to Gemini and Modal. It uses disposable authenticated FastAPI TestClient sessions and SQLite. It does not verify Google sign-in, production HTTPS, the SSH transport or production quotas. The CLI credentials stay outside the repository. Source downloads and PDFs generated by the test contain synthetic code.

## Production preflight and backpressure

With isolated execution enabled the production API requires a non-root Linux runtime
with OpenSSH. Mount regular files at /etc/prooftest/worker_key (API uid, 0400) and
/etc/prooftest/worker_known_hosts (root or API uid, 0444). Mount read-only.
Do not inject migration or Modal credentials into the API. Local runner flags are
forbidden. The worker entrypoint and API must agree on exit codes. Code 76 means
the host lock was occupied before execution. The API retries after one and three
seconds with fresh envelopes. Code 75 means quota or duplicate admission denied.
Other worker failures do not trigger automatic execution retries.
A busy API replies with 429 and Retry-After 5. Quota refusal uses 60 seconds.
The browser allows one retry for these two reasons while the current draft is active.
Production checks must include pinned host authentication, disconnects, quotas,
non-sensitive sample execution, cleanup and denial of unauthorized jobs.

## Single-process verification queue

Use one API process and one worker ledger. The container accepts up to 40
concurrent connections/tasks with a two-second keepalive. Ordinary API routes
share three active slots. Health and sandbox traffic are separate. This ceiling
is for polling, not parallel execution. Recheck memory and database pool usage
on production-like hardware. Multiple replicas require shared admission state.

POST code-tests with enqueue=true. An immediate run returns 200. On contention
202 provides a random account-bound ticket, state and one-based waiting position.
POST sandbox-queue with action poll or cancel and the ticket, using the session,
origin and CSRF headers. On ready, submit code-tests again with the ticket.
The server validates ownership again. Tickets contain no source. Keep polling
every 1.5 seconds. A missing heartbeat expires after 15 seconds, ready polls
cannot extend that lease, and total wait is capped at ten minutes. Restarting
the process loses waiting tickets. Cancellation removes pending work only.
One active execution and 24 waiting accounts are allowed. Each account can hold
one waiting ticket. A repeat from the active owner rotates behind other waiters.

Modal workers reserve up to 40 cases per account and 200 total in a rolling
24 hours, including failed starts and repair attempts. Exit 77 maps to
sandbox_budget without an automatic retry. Keep modal-budget in the persistent
worker state directory. These are per-ledger case limits, not currency limits.
The provider billing dashboard and spend controls still require independent review.

Run python -m pytest -qs tests/test_ticket_queue.py. On Windows Docker Desktop
set PROOFTEST_SANDBOX_TESTS=1 to use disposable Python cases instead of the
fixture executor. This does not call Modal, Gemini or Neon.
