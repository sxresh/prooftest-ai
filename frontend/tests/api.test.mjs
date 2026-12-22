import assert from "node:assert/strict";
import { test } from "node:test";
import {
  ApiRequestError,
  createAnalysis,
  downloadAnalysisReport,
  deleteAnalysis,
  getAnalysis,
  listAnalyses,
  REPORT_FORMATS,
} from "../src/lib/api.ts";

const sourceText = "def prove(value):\n    return value\n";
const csrfToken = "session-bound-csrf-test-token";
const request = {
  source: { kind: "text", filename: "proof.py", source_text: sourceText },
};

const successfulResponse = {
  request_id: "req_12345678-1234-5678-1234-567812345678",
  analysis_id: "an_12345678-1234-5678-1234-567812345678",
  status: "completed",
  created_at: "2026-11-14T10:00:00Z",
  completed_at: "2026-11-14T10:00:01Z",
  filename: "proof.py",
  ruff_status: "completed",
  ruff_message: null,
  findings_truncated: false,
  findings: [
    {
      finding_id: "fd_12345678-1234-5678-1234-567812345678",
      category: "static_analysis",
      rule_id: "AST100",
      origin: "python_ast",
      title: "Function has no docstring",
      message: "Add a short docstring.",
      severity: "info",
      file_path: "proof.py",
      line_start: 1,
      line_end: 1,
      column_start: 1,
      source_location: "proof.py:1:1",
    },
  ],
  suggestions: [
    {
      suggestion_id: "sg_12345678-1234-5678-1234-567812345678",
      text: "Consider documenting the function's behavior.",
      advisory: true,
      model_identifier: "test-model",
    },
  ],
  ai_assistance: { status: "completed", code: null },
};

const historyResponse = {
  items: [
    {
      analysis_id: "an_12345678-1234-5678-1234-567812345678",
      status: "completed",
      filename: "src/proof.py",
      created_at: "2026-11-14T10:00:00Z",
      completed_at: "2026-11-14T10:00:01Z",
      finding_count: 1,
      suggestion_count: 0,
      ruff_status: "completed",
      findings_truncated: false,
      ai_status: "not_requested",
    },
  ],
  next_cursor: "opaque-cursor-value",
};

async function withMockedFetch(fetchImplementation, callback) {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = fetchImplementation;
  try {
    return await callback();
  } finally {
    globalThis.fetch = originalFetch;
  }
}

test("posts the exact request with credentials and the session CSRF token; parses 201", async () => {
  let calledUrl;
  let calledInit;
  const result = await withMockedFetch(
    async (url, init) => {
      calledUrl = url;
      calledInit = init;
      return new Response(JSON.stringify(successfulResponse), {
        status: 201,
        headers: { "Content-Type": "application/json" },
      });
    },
    () => createAnalysis(request, csrfToken),
  );

  assert.equal(calledUrl, "/api/v1/analyses");
  assert.equal(calledInit.method, "POST");
  assert.equal(calledInit.credentials, "include");
  assert.equal(calledInit.headers["X-CSRF-Token"], csrfToken);
  assert.equal(calledInit.headers["Content-Type"], "application/json");
  assert.deepEqual(JSON.parse(calledInit.body), {
    source: request.source,
    include_ai_explanation: false,
  });
  assert.deepEqual(result, successfulResponse);
});

for (const [status, code] of [
  [400, "invalid_request"],
  [401, "unauthenticated"],
  [403, "origin_not_allowed"],
  [403, "csrf_invalid"],
  [409, "analysis_already_active"],
  [413, "request_too_large"],
  [422, "invalid_input"],
  [429, "rate_limit_exceeded"],
  [503, "analysis_unavailable"],
]) {
  test(`maps ${status} ${code} using the safe API error envelope`, async () => {
    const requestId = "req_87654321-4321-8765-4321-876543218765";
    await withMockedFetch(
      async () =>
        new Response(
          JSON.stringify({
            error: { code, message: "The request was safely rejected.", request_id: requestId },
          }),
          { status, headers: { "Content-Type": "application/json" } },
        ),
      async () => {
        await assert.rejects(createAnalysis(request, csrfToken), (error) => {
          assert.ok(error instanceof ApiRequestError);
          assert.equal(error.status, status);
          assert.equal(error.code, code);
          assert.equal(error.message, "The request was safely rejected.");
          assert.equal(error.requestId, requestId);
          return true;
        });
      },
    );
  });
}

test("does not submit when the CSRF token is missing", async () => {
  let fetchCalled = false;
  await withMockedFetch(
    async () => {
      fetchCalled = true;
      return new Response(null, { status: 201 });
    },
    async () => {
      await assert.rejects(createAnalysis(request, undefined), (error) => {
        assert.ok(error instanceof ApiRequestError);
        assert.equal(error.status, 403);
        assert.equal(error.code, "csrf_invalid");
        assert.equal(error.requestId, null);
        return true;
      });
    },
  );
  assert.equal(fetchCalled, false);
});

test("does not log source text, credentials, or CSRF tokens", async (context) => {
  const consoleMethods = ["debug", "info", "log", "warn", "error"];
  const spies = consoleMethods.map((method) => context.mock.method(console, method));

  await withMockedFetch(
    async () =>
      new Response(JSON.stringify(successfulResponse), {
        status: 201,
        headers: { "Content-Type": "application/json" },
      }),
    () => createAnalysis(request, csrfToken),
  );

  for (const spy of spies) assert.equal(spy.mock.callCount(), 0);
});

test("lists analyses with backend defaults and no CSRF header", async () => {
  let calledUrl;
  let calledInit;
  const result = await withMockedFetch(
    async (url, init) => {
      calledUrl = url;
      calledInit = init;
      return new Response(JSON.stringify(historyResponse), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    },
    () => listAnalyses(),
  );

  assert.equal(calledUrl, "/api/v1/analyses");
  assert.equal(calledInit.credentials, "include");
  assert.equal(calledInit.method, undefined);
  assert.deepEqual(calledInit.headers, { Accept: "application/json" });
  assert.deepEqual(result, historyResponse);
});

test("lists analyses with limit and URL-encodes the opaque cursor without modifying it", async () => {
  const cursor = "v1|2026-11-14T10:00:00+00:00?after=a&b";
  let calledUrl;
  let calledInit;
  const result = await withMockedFetch(
    async (url, init) => {
      calledUrl = url;
      calledInit = init;
      return new Response(JSON.stringify(historyResponse), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    },
    () => listAnalyses(7, cursor),
  );

  const expectedQuery = new URLSearchParams({ limit: "7", cursor }).toString();
  assert.equal(calledUrl, `/api/v1/analyses?${expectedQuery}`);
  assert.equal(calledInit.credentials, "include");
  assert.equal(calledInit.headers["X-CSRF-Token"], undefined);
  assert.deepEqual(result, historyResponse);
});

for (const limit of [0, -1, 51, 1.5, Number.NaN, Number.POSITIVE_INFINITY]) {
  test(`rejects invalid history limit ${String(limit)} without a request`, async () => {
    let fetchCalled = false;
    await withMockedFetch(
      async () => {
        fetchCalled = true;
        return new Response(JSON.stringify(historyResponse), { status: 200 });
      },
      async () => {
        await assert.rejects(listAnalyses(limit), (error) => {
          assert.ok(error instanceof ApiRequestError);
          assert.equal(error.status, 422);
          assert.equal(error.code, "invalid_input");
          return true;
        });
      },
    );
    assert.equal(fetchCalled, false);
  });
}

test("retrieves an analysis by preserving the returned public ID", async () => {
  const analysisId = successfulResponse.analysis_id;
  let calledUrl;
  let calledInit;
  const result = await withMockedFetch(
    async (url, init) => {
      calledUrl = url;
      calledInit = init;
      return new Response(JSON.stringify(successfulResponse), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    },
    () => getAnalysis(analysisId),
  );

  assert.equal(calledUrl, `/api/v1/analyses/${analysisId}`);
  assert.equal(calledInit.credentials, "include");
  assert.equal(calledInit.headers["X-CSRF-Token"], undefined);
  assert.deepEqual(result, successfulResponse);
});

test("deletes an analysis with credentials and CSRF, and handles an empty 204 response", async () => {
  let calledUrl;
  let calledInit;
  const result = await withMockedFetch(
    async (url, init) => {
      calledUrl = url;
      calledInit = init;
      return new Response(null, { status: 204 });
    },
    () => deleteAnalysis(successfulResponse.analysis_id, csrfToken),
  );

  assert.equal(calledUrl, `/api/v1/analyses/${successfulResponse.analysis_id}`);
  assert.equal(calledInit.method, "DELETE");
  assert.equal(calledInit.credentials, "include");
  assert.equal(calledInit.headers["X-CSRF-Token"], csrfToken);
  assert.equal(result, undefined);
});

for (const csrfValue of [undefined, null, "", "   "]) {
  test(`does not delete when CSRF is missing or blank (${String(csrfValue)})`, async () => {
    let fetchCalled = false;
    await withMockedFetch(
      async () => {
        fetchCalled = true;
        return new Response(null, { status: 204 });
      },
      async () => {
        await assert.rejects(deleteAnalysis(successfulResponse.analysis_id, csrfValue), (error) => {
          assert.ok(error instanceof ApiRequestError);
          assert.equal(error.status, 403);
          assert.equal(error.code, "csrf_invalid");
          return true;
        });
      },
    );
    assert.equal(fetchCalled, false);
  });
}

const historyApiMethods = [
  ["history", () => listAnalyses()],
  ["detail", () => getAnalysis(successfulResponse.analysis_id)],
  ["delete", () => deleteAnalysis(successfulResponse.analysis_id, csrfToken)],
];

for (const [method, call] of historyApiMethods) {
  test(`maps a safe API error envelope for ${method}`, async () => {
    const requestId = "req_history_123";
    await withMockedFetch(
      async () =>
        new Response(
          JSON.stringify({
            error: { code: "analysis_not_found", message: "The analysis was not found.", request_id: requestId },
          }),
          { status: 404, headers: { "Content-Type": "application/json" } },
        ),
      async () => {
        await assert.rejects(call(), (error) => {
          assert.ok(error instanceof ApiRequestError);
          assert.equal(error.status, 404);
          assert.equal(error.code, "analysis_not_found");
          assert.equal(error.message, "The analysis was not found.");
          assert.equal(error.requestId, requestId);
          return true;
        });
      },
    );
  });
}

test("maps malformed success JSON to a safe API error", async () => {
  await withMockedFetch(
    async () => new Response("not-json", { status: 200 }),
    async () => {
      await assert.rejects(listAnalyses(), (error) => {
        assert.ok(error instanceof ApiRequestError);
        assert.equal(error.status, 200);
        assert.equal(error.code, null);
        assert.equal(error.message, "The server returned an unexpected response. Please try again.");
        return true;
      });
    },
  );
});

for (const [operation, call, malformedBody] of [
  ["history", () => listAnalyses(), { items: "not-an-array", next_cursor: null }],
  ["detail", () => getAnalysis(successfulResponse.analysis_id), { analysis_id: "missing-fields" }],
]) {
  test(`rejects a malformed successful ${operation} response`, async () => {
    await withMockedFetch(
      async () => new Response(JSON.stringify(malformedBody), { status: 200 }),
      async () => {
        await assert.rejects(call(), (error) => {
          assert.ok(error instanceof ApiRequestError);
          assert.equal(error.status, 200);
          assert.equal(error.code, null);
          assert.equal(error.message, "The server returned an unexpected response. Please try again.");
          return true;
        });
      },
    );
  });
}

test("maps malformed error bodies to a generic message without exposing response text", async () => {
  await withMockedFetch(
    async () => new Response("internal stack trace detail", { status: 503 }),
    async () => {
      await assert.rejects(getAnalysis(successfulResponse.analysis_id), (error) => {
        assert.ok(error instanceof ApiRequestError);
        assert.equal(error.status, 503);
        assert.equal(error.code, null);
        assert.equal(error.message, "The request could not be completed. Please try again.");
        assert.doesNotMatch(error.message, /internal stack/u);
        return true;
      });
    },
  );
});

for (const format of REPORT_FORMATS) {
  test(`downloads ${format} from the report endpoint with session credentials`, async () => {
    let calledUrl;
    let calledInit;
    const filename = `prooftest-analysis-${successfulResponse.analysis_id}.${format}`;
    const result = await withMockedFetch(
      async (url, init) => {
        calledUrl = url;
        calledInit = init;
        return new Response(format === "pdf" ? new Uint8Array([37, 80, 68, 70]) : "{}", {
          status: 200,
          headers: {
            "Content-Type": format === "pdf" ? "application/pdf" : "application/json",
            "Content-Disposition": `attachment; filename=\"${filename}\"`,
          },
        });
      },
      () => downloadAnalysisReport(successfulResponse.analysis_id, format),
    );

    assert.equal(
      calledUrl,
      `/api/v1/analyses/${successfulResponse.analysis_id}/reports/${format}`,
    );
    assert.equal(calledInit.credentials, "include");
    assert.equal(calledInit.method, undefined);
    assert.equal(calledInit.headers.Accept, {
      json: "application/json",
      sarif: "application/sarif+json",
      html: "text/html",
      pdf: "application/pdf",
    }[format]);
    assert.ok(result.blob instanceof Blob);
    assert.equal(result.filename, filename);
  });
}

for (const contentDisposition of [null, "attachment; filename=../bad.pdf", "attachment; filename*=UTF-8''%GG"]) {
  test("uses a safe fallback filename for missing or malformed download headers", async () => {
    const result = await withMockedFetch(
      async () => new Response("report", { status: 200, headers: contentDisposition ? { "Content-Disposition": contentDisposition } : {} }),
      () => downloadAnalysisReport(successfulResponse.analysis_id, "pdf"),
    );
    assert.equal(result.filename, `prooftest-analysis-${successfulResponse.analysis_id}.pdf`);
  });
}

test("accepts a correctly encoded server-generated filename", async () => {
  const filename = `prooftest-analysis-${successfulResponse.analysis_id}.sarif`;
  const result = await withMockedFetch(
    async () => new Response("{}", {
      status: 200,
      headers: { "Content-Disposition": `attachment; filename*=UTF-8''${encodeURIComponent(filename)}` },
    }),
    () => downloadAnalysisReport(successfulResponse.analysis_id, "sarif"),
  );
  assert.equal(result.filename, filename);
});

test("recognizes JSON error envelopes and never returns them as report blobs", async () => {
  const privateFailureText = "internal service details must not be shown";
  await withMockedFetch(
    async () => new Response(JSON.stringify({ error: { code: "report_generation_failed", message: privateFailureText, request_id: "req_test" } }), {
      status: 503,
      headers: { "Content-Type": "application/json" },
    }),
    async () => {
      await assert.rejects(downloadAnalysisReport(successfulResponse.analysis_id, "pdf"), (error) => {
        assert.ok(error instanceof ApiRequestError);
        assert.equal(error.status, 503);
        assert.equal(error.code, "report_download_failed");
        assert.doesNotMatch(error.message, /internal service/u);
        return true;
      });
    },
  );
});

test("rejects successful JSON error envelopes instead of treating them as reports", async () => {
  await withMockedFetch(
    async () => new Response(JSON.stringify({ error: { code: "failure", message: "hidden", request_id: "req_test" } }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    }),
    async () => {
      await assert.rejects(downloadAnalysisReport(successfulResponse.analysis_id, "json"), (error) => {
        assert.ok(error instanceof ApiRequestError);
        assert.equal(error.status, 200);
        assert.equal(error.code, "report_download_failed");
        return true;
      });
    },
  );
});

test("rejects HTTP download failures with a generic message", async () => {
  await withMockedFetch(
    async () => new Response("private stack trace", { status: 502 }),
    async () => {
      await assert.rejects(downloadAnalysisReport(successfulResponse.analysis_id, "pdf"), (error) => {
        assert.ok(error instanceof ApiRequestError);
        assert.equal(error.status, 502);
        assert.doesNotMatch(error.message, /private stack/u);
        return true;
      });
    },
  );
});

test("coalesces duplicate same-format requests and allows retry after failure", async () => {
  let calls = 0;
  let release;
  await withMockedFetch(
    async () => {
      calls += 1;
      if (calls === 1) return new Response("temporary failure", { status: 503 });
      return await new Promise((resolve) => { release = resolve; });
    },
    async () => {
      await assert.rejects(downloadAnalysisReport(successfulResponse.analysis_id, "html"));
      const first = downloadAnalysisReport(successfulResponse.analysis_id, "html");
      const duplicate = downloadAnalysisReport(successfulResponse.analysis_id, "html");
      assert.equal(first, duplicate);
      assert.equal(calls, 2);
      release(new Response("<html></html>", { status: 200, headers: { "Content-Type": "text/html" } }));
      const [download] = await Promise.all([first, duplicate]);
      assert.equal(download.filename, `prooftest-analysis-${successfulResponse.analysis_id}.html`);
    },
  );
});
