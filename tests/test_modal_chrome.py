"""Paid-provider opt-in. Requires localhost Vite and a configured development worker."""

import hashlib
import json
import os
import re
from dataclasses import replace
from functools import partial
from urllib.parse import urlsplit

import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("PROOFTEST_CHROME_MODAL_TEST") != "1", reason="Live Gemini and Modal opt-in"
)


@pytest.mark.parametrize("ext", ["py", "java", "c", "cpp", "go", "js", "ts"])
def test_chrome_repair(ext, monkeypatch, tmp_path):
    import test_analyses as api
    from playwright.sync_api import sync_playwright
    from pypdf import PdfReader
    from test_local_languages import SAMPLES

    origin = "http://localhost:5173"
    source = "n = int(input())\nprint(n - 10 if n >= 100 else n)\n" if ext == "py" else SAMPLES[ext]
    monkeypatch.setenv("PROOFTEST_ISOLATED_WORKER", "1")
    monkeypatch.setenv("PROOFTEST_MODAL_BATCH", "1")
    monkeypatch.setenv("PROOFTEST_MODAL_DEV", "1")
    monkeypatch.setenv("PROOFTEST_MODAL_DEV_STATE", str(tmp_path))
    (tmp_path / "enabled").touch()
    monkeypatch.delenv("PROOFTEST_LOCAL_PYTHON", raising=False)
    monkeypatch.setattr(api, "SETTINGS", replace(api.SETTINGS, frontend_origins=(origin,)))
    monkeypatch.setattr(api, "TestClient", partial(api.TestClient, client=("127.0.0.1", 50000)))
    fixture = api.analysis_client.__wrapped__()
    client, app, _ = next(fixture)
    runs = []
    reviews = []
    cancellations = []

    def route(r):
        req = r.request
        url = urlsplit(req.url)
        if (url.scheme, url.netloc) != ("http", "localhost:5173"):
            return r.abort()
        if not url.path.startswith(("/api/", "/auth/")):
            return r.continue_()
        headers = {
            k: v for k, v in req.headers.items() if k in {"content-type", "x-csrf-token", "accept"}
        }
        headers["origin"] = origin
        res = client.request(
            req.method,
            url.path + ("?" + url.query if url.query else ""),
            headers=headers,
            content=req.post_data_buffer,
        )
        if url.path.endswith("/sandbox-queue") and res.status_code == 200:
            if res.json()["state"] == "cancelled":
                cancellations.append(True)
        if res.status_code == 200 and url.path.endswith("/code-tests"):
            runs.append(res.json())
        if res.status_code == 200 and "gemini" in url.path:
            reviews.append(res.json())
        r.fulfill(
            status=res.status_code,
            body=res.content,
            content_type=res.headers.get("content-type", "application/json"),
        )

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", chromium_sandbox=True)
            page = browser.new_page()
            page.route("**/*", route)
            page.goto(origin + "/app/new-analysis")
            page.locator("input[type=file]").first.set_input_files(
                dict(name="Main." + ext, mimeType="text/plain", buffer=source.encode())
            )
            page.locator("#brief").fill("99 => 99\n100 => 100\n101 => 91")
            page.get_by_role("button", name=re.compile("^Analyze ")).first.click()
            page.get_by_text("View findings", exact=True).first.click()
            page.get_by_label(re.compile("I reviewed this ")).check()
            page.get_by_label(re.compile("Auto-repair failed cases")).check()
            run = page.get_by_text(re.compile("Run .* tests"))
            # Keep a deterministic place occupied without spending a second VM.
            queue = app.state.worker_admission.queue
            assert queue.claim("fixture-active", None)
            ahead = queue.join("fixture-ahead")
            run.click()
            page.get_by_text(re.compile("^Queue position 2 ")).wait_for(timeout=20000)
            queue.status("fixture-ahead", ahead, cancel=True)
            page.get_by_text(re.compile("^Queue position 1 ")).wait_for(timeout=10000)
            page.get_by_role("button", name="Cancel wait").click()
            run.wait_for(timeout=10000)
            assert cancellations == [True] and not queue.waiting and not runs
            queue.release()
            page.get_by_label(re.compile("I reviewed this ")).check()
            page.get_by_label(re.compile("Auto-repair failed cases")).check()
            run.click()
            run.wait_for(timeout=600000)
            assert page.get_by_text("3 of 3 cases passed").count()
            assert 1 <= len(reviews) <= 3
            assert all(r["example"] and r["explanation"] and r["check"] for r in reviews)

            def save(label):
                with page.expect_download() as download:
                    page.get_by_text(label).click()
                file = tmp_path / download.value.suggested_filename
                download.value.save_as(file)
                return file

            code = save(re.compile("Download best tested "))
            report = json.loads(save("Download verification JSON").read_text(encoding="utf8"))
            pdf = PdfReader(save("Download tested PDF"))
            assert code.suffix == "." + ext and report["extension"] == ext
            assert report["baseline_passed"] == 2 and report["best_round"] > 0
            assert (
                hashlib.sha256(code.read_bytes()).hexdigest()
                == report["draft_sha256"]
                == runs[-1]["draft_sha256"]
            )
            assert code.read_bytes().decode() == reviews[report["best_round"] - 1]["corrected_code"]
            assert [r["stdout"].strip() for r in runs[-1]["results"]] == ["99", "100", "91"]
            assert "3/3" in pdf.pages[0].extract_text()
            assert page.get_by_label("Code draft").input_value().strip() == source.strip()
            browser.close()
    finally:
        next(fixture, None)
