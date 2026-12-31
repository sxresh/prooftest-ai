# Full hosting preflight

Status is local only. Applying a Blueprint can trigger an initial deployment even
when automatic updates are off. Do not apply until release approval.

## Choose one configuration

- deploy/render.yaml builds Dockerfile.render for static review without cloud repair or execution.
- deploy/render-full.yaml builds Dockerfile.full for a single API process, React,
  Gemini and the separate SSH worker. It requests one free Singapore web service.
  The free tier is for acceptance testing only. Select a production-suitable
  service and review costs before a public launch. No uptime or zero-cost guarantee.

The full image needs the following runtime configuration before first start.

1. Set the public hostname to prooftest.in only after GoDaddy activation.
   Require edge HTTPS. Verify HTTP redirects before enabling Google OAuth.
   Register https://prooftest.in and https://prooftest.in/auth/callback with a
   separate Google web client. Keep localhost on the development client.
2. Supply GOOGLE_OIDC_CLIENT_ID, GOOGLE_OIDC_CLIENT_SECRET, pooled Neon DATABASE_URL
   with the limited runtime role, and a new server-only GEMINI_API_KEY restricted
   to the intended API. Revoke any exposed key before use. Run migrations separately.
   Keep the two independent 256-bit generated PKCE and CSRF secrets stable.
3. Provision a separate managed Linux SSH host with persistent worker state.
   Use the Modal instructions in SANDBOX_WORKER.md. Install the SDK only there.
   The worker needs Modal egress, never database or Gemini access. Require provider
   modal, a reviewed immutable image ID and the admission enabled marker.
   The API requests batches. Kata mode cannot accept this format.
4. Set PROOFTEST_WORKER_HOST to the dedicated host DNS name, port 22.
   Restrict reachability, require the dedicated runner account and enforce the
   forced command with no shell, forwarding or password login. Confirm the host
   fingerprint independently. Supply two Render secret files before first start
   via a preconfigured environment group or manual service configuration.
   The manifest alone does not install the files. Use an unencrypted dedicated
   Ed25519 client identity named worker_key and a single worker_known_hosts line
   with the alias prooftest-worker.internal followed by ssh-ed25519 and the
   verified host public key. Never reuse a personal key. The entrypoint installs
   these files at mode 0600 in the container's private /etc/prooftest directory.
   Keep that directory ephemeral and writable only by UID 10001.
5. Never place secrets in Vite variables, Git, image build instructions, logs or
   chat. Keep Modal tokens, migration URLs and local runner switches off the API.
   Set provider spend controls independently. Application reservations count cases
   and estimate usage. They do not enforce a dollar ceiling. Maintain one API
   process and one ledger until shared scheduling is available.

## Offline checks

Run from the repo root with Docker Desktop and PowerShell.

```powershell
docker build -f Dockerfile.full -t prooftest-full:check .
Get-Content tests/full_image_checks.py | docker run --rm -i -e PT_IMAGE_TEST=1 --network none --read-only --tmpfs /tmp --tmpfs /etc/prooftest:uid=10001,gid=10001,mode=0700 --tmpfs /etc/secrets:uid=10001,gid=10001,mode=0700 --cap-drop ALL --security-opt no-new-privileges prooftest-full:check python -B -
```

## Release gates

The offline check uses synthetic credentials and ssh -G. It cannot prove a live
handshake. Verify the actual host, a mismatched pin refusal, forced command,
VM cleanup and quotas before enabling public access. Check domain and certificate,
Google callback, API error redaction, simultaneous users, connection timeouts,
all seven repair flows, billing alerts and a database restore. /ready checks
database access only. The service must not claim verified execution during outages.
