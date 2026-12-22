import assert from "node:assert/strict";
import { test } from "node:test";
import config, { localFrontendOrigin } from "../vite.config.ts";

const authProxy = config.server.proxy["/auth"];

test("only the public API base URL is exposed through Vite environment variables", () => {
  assert.deepEqual(config.envPrefix, ["VITE_API_BASE_URL"]);
});

function createProxyRequest(existingOrigin = undefined) {
  const headers = new Map();
  if (existingOrigin !== undefined) headers.set("origin", existingOrigin);
  return {
    headers,
    hasHeader(name) {
      return headers.has(name.toLowerCase());
    },
    setHeader(name, value) {
      headers.set(name.toLowerCase(), value);
    },
  };
}

function proxyAuthRequest(request, proxyRequest) {
  let onProxyRequest;
  authProxy.configure({
    on(eventName, callback) {
      assert.equal(eventName, "proxyReq");
      onProxyRequest = callback;
    },
  });
  onProxyRequest(proxyRequest, request);
  return proxyRequest.headers.get("origin");
}

test("missing Origin is derived from the active local Vite port", () => {
  assert.equal(localFrontendOrigin({ socket: { localPort: 5173 } }), "http://localhost:5173");
  assert.equal(localFrontendOrigin({ socket: { localPort: 5175 } }), "http://localhost:5175");
  assert.equal(localFrontendOrigin({ socket: { localPort: 8000 } }), undefined);
});

test("auth proxy supplies the origin for normal development and E2E ports", () => {
  for (const port of [5173, 5175]) {
    const proxyRequest = createProxyRequest();
    assert.equal(
      proxyAuthRequest({ socket: { localPort: port } }, proxyRequest),
      `http://localhost:${port}`,
    );
  }
});

test("auth proxy preserves an existing Origin header", () => {
  const proxyRequest = createProxyRequest("https://localhost:5173");

  assert.equal(
    proxyAuthRequest({ socket: { localPort: 5175 } }, proxyRequest),
    "https://localhost:5173",
  );
});

test("auth proxy does not synthesize origins for unsupported ports", () => {
  const proxyRequest = createProxyRequest();

  assert.equal(proxyAuthRequest({ socket: { localPort: 5174 } }, proxyRequest), undefined);
});
