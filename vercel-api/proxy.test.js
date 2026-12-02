import assert from "node:assert/strict";
import test from "node:test";
import proxy from "./api/[...path].js";

test("returns a clear error when the backend origin is not configured", async () => {
  const savedOrigin = process.env.API_ORIGIN;
  delete process.env.API_ORIGIN;

  try {
    const response = await proxy.fetch(new Request("https://app.example/api/health"));
    assert.equal(response.status, 503);
    assert.deepEqual(await response.json(), {
      detail: "The API backend is not configured.",
    });
  } finally {
    if (savedOrigin === undefined) {
      delete process.env.API_ORIGIN;
    } else {
      process.env.API_ORIGIN = savedOrigin;
    }
  }
});

test("forwards API requests and preserves backend session cookies", async () => {
  const savedOrigin = process.env.API_ORIGIN;
  const savedFetch = globalThis.fetch;
  process.env.API_ORIGIN = "https://api.example";

  globalThis.fetch = async (target, init) => {
    assert.equal(target.href, "https://api.example/api/users?active=true");
    assert.equal(init.method, "POST");
    assert.equal(init.headers.get("cookie"), "pccoe_session=old");
    assert.equal(await new Response(init.body).text(), "payload");
    return new Response("created", {
      status: 201,
      headers: { "set-cookie": "pccoe_session=new; HttpOnly; Secure; SameSite=Lax" },
    });
  };

  try {
    const request = new Request("https://app.example/api/users?active=true", {
      method: "POST",
      headers: { cookie: "pccoe_session=old" },
      body: "payload",
    });
    const response = await proxy.fetch(request);

    assert.equal(response.status, 201);
    assert.equal(await response.text(), "created");
    assert.deepEqual(response.headers.getSetCookie(), [
      "pccoe_session=new; HttpOnly; Secure; SameSite=Lax",
    ]);
  } finally {
    globalThis.fetch = savedFetch;
    if (savedOrigin === undefined) {
      delete process.env.API_ORIGIN;
    } else {
      process.env.API_ORIGIN = savedOrigin;
    }
  }
});
