"""Local Vite and Chrome with FastAPI, SQLite and stubbed cloud providers."""

import hashlib
import json
import os
import re
from dataclasses import replace
from functools import partial
from urllib.parse import urlsplit

import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("PROOFTEST_UI_CHROME") != "1", reason="Local Vite and Chrome required"
)


@pytest.mark.parametrize("ext", ["py", "java", "c", "cpp", "go", "js", "ts"])
def test_chrome_repair(ext, monkeypatch, tmp_path):
    import test_analyses as api
    from playwright.sync_api import sync_playwright
    from test_local_languages import SAMPLES

    origin = "http://localhost:5173"
    source = "n = int(input())\nprint(n - 10 if n >= 100 else n)\n" if ext == "py" else SAMPLES[ext]
    monkeypatch.setattr(api, "SETTINGS", replace(api.SETTINGS, frontend_origins=(origin,)))
    monkeypatch.setattr(api, "TestClient", partial(api.TestClient, client=("127.0.0.1", 50000)))
    fixture = api.analysis_client.__wrapped__()
    client, app, _ = next(fixture)
    runs = []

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
        if url.path.endswith("/code-tests"):
            data = req.post_data_json
            runs.append(data)
            updated = data["draft"] != source
            results = [
                dict(
                    status="passed" if updated or c["stdin"] != "100" else "mismatch",
                    stdout=c["expected"] if updated or c["stdin"] != "100" else "90",
                )
                for c in data["cases"]
            ]
            return r.fulfill(
                json=dict(
                    results=results, draft_sha256=hashlib.sha256(data["draft"].encode()).hexdigest()
                )
            )
        if url.path.endswith("/gemini"):
            assert req.post_data_json["repair"]
            return r.fulfill(
                json=dict(
                    corrected_code=source.replace(">=", ">"),
                    check=dict(incomplete=False, truncated=False, issues=[], remaining=0),
                    explanation="Check the boundary.",
                    example="100",
                )
            )
        res = client.request(
            req.method,
            url.path + ("?" + url.query if url.query else ""),
            headers=headers,
            content=req.post_data_buffer,
        )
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
            page.set_default_timeout(9000)

            def capture(name):
                if ext == "py":
                    page.screenshot(path=str(tmp_path / f"{name}.png"), animations="disabled")

            def button(name):
                return page.get_by_role("button", name=name, exact=True)

            page.goto(origin + "/app")
            page.locator(".workspace-menu summary").click()
            assert page.locator(".workspace-menu a").first.is_visible()
            page.locator(".workspace-menu summary").click()
            capture("dashboard")
            page.locator(".dashboard-action").click()
            page.locator("#project-name").fill("Discount calculator")
            page.locator("input[type=file]").first.set_input_files(
                dict(name="Main." + ext, mimeType="text/plain", buffer=source.encode())
            )
            page.locator("#brief").fill("Discount above 100.\n99 => 99\n100 => 100\n101 => 91")
            page.locator(".monaco-editor").first.wait_for()
            capture("editor")
            page.get_by_role("button", name=re.compile("^Analyze ")).first.click()
            button("View results").click()
            capture("overview")
            button("Tests (3)").click()
            assert page.locator(".case-row").count() == 3
            page.locator(".case-row textarea").first.fill("98")
            page.locator(".case-row textarea").nth(1).fill("98")
            consent = page.get_by_label(re.compile("I reviewed this "))
            consent.check()
            fixed = button("Download fixed code")
            if ext == "py":
                button("Run Python tests").click()
                page.locator("[data-outcome=mismatch]").wait_for()
                assert not fixed.is_visible()
                assert "10 too low" in page.locator(".failure-proof").first.inner_text()
                button("Overview").click()
                assert "Failed" in page.locator(".requirement-proof").inner_text()
                button("Tests (3)").click()
                runs.clear()
                consent.check()
            page.get_by_label(re.compile("Auto-repair failed cases")).check()
            page.get_by_text(re.compile("Run .* tests")).click()
            fixed.wait_for()
            assert len(runs) == 2 and runs[0]["cases"] == runs[1]["cases"]
            assert runs[0]["cases"][0]["stdin"] == "98"
            assert page.locator(".case-grid [data-outcome=passed]").count() == 3
            with page.expect_download() as dl:
                fixed.click()
            assert dl.value.suggested_filename.endswith("." + ext)
            assert dl.value.path().read_text() == source.replace(">=", ">")
            if ext == "py":
                with page.expect_download() as data_file:
                    button("Download verification JSON").click()
                evidence = json.loads(data_file.value.path().read_text(encoding="utf8"))
                assert evidence["before_requirements"][0]["status"] == "Failed"
                assert (
                    evidence["requirement_evidence"]["rules"][0]["status"] == "Linked tests passed"
                )
                assert evidence["baseline_results"][1]["stdout"] == "90"
                assert evidence["rounds"][0]["fixed"] == [2]
                button("Overview").click()
                assert "Linked tests passed" in page.locator(".requirement-proof").inner_text()
                capture("evidence")
                button("Switch to dark theme").click()
                button("Code").click()
                page.get_by_text("Tested changes", exact=True).wait_for()
                button("Tests (3)").click()
            for width in (1280, 390):
                page.set_viewport_size({"width": width, "height": 820})
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                capture(f"results{width}")
            page.locator(".case-row textarea").first.fill("77")
            assert not fixed.is_visible()
            if ext == "py":
                button("Report").click()
                with page.expect_download() as report:
                    button("Download JSON report").click()
                assert report.value.suggested_filename.endswith(".json")
                page.goto(origin + "/app/new-analysis")
                page.locator(".analysis-editor-heading .sample-link").click()
                assert "100 => 100" in page.locator("#brief").input_value()
                page.locator(".monaco-editor").first.wait_for()
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                capture("mobile-editor")
                page.locator("#brief").fill(
                    "Only subtract 10 above 100.\n99 => 99\n100 => 100\n101 => 91\nReject negative input"
                )
                button("Analyze Python").click()
                button("View results").click()
                button("Review tests").click()
                assert page.locator(".case-row").count() == 4
                assert page.locator(".case-row input:checked").count() == 3
                page.locator(".case-row input[type=checkbox]").nth(3).check()
                assert "Enter the expected output" in page.get_by_role("alert").first.inner_text()
                assert not button("Run Python tests").is_enabled()
                button("Run options \u2193").click()
                assert page.locator("#test-options").evaluate("e=>e===document.activeElement")
                button("Fix").click()
                assert not button("Suggest a fix").is_enabled()
                assert not page.get_by_text("chrome://on-device-internals").count()
                page.goto(origin + "/app/history")
                page.get_by_text("View details", exact=True).first.click()
                page.get_by_text("No test data saved", exact=True).wait_for()
                assert not fixed.is_visible()
            browser.close()
    finally:
        next(fixture, None)
