const hopByHopHeaders = [
  "connection",
  "content-length",
  "host",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
];

export default {
  async fetch(request) {
    const apiOrigin = process.env.API_ORIGIN;
    if (!apiOrigin) {
      return Response.json(
        { detail: "The API backend is not configured." },
        { status: 503 },
      );
    }

    let origin;
    try {
      origin = new URL(apiOrigin);
    } catch (error) {
      if (!(error instanceof TypeError)) {
        throw error;
      }
      return Response.json(
        { detail: "API_ORIGIN must be a valid HTTPS origin." },
        { status: 500 },
      );
    }
    if (
      origin.protocol !== "https:" ||
      origin.username ||
      origin.password ||
      origin.pathname !== "/" ||
      origin.search ||
      origin.hash
    ) {
      return Response.json(
        { detail: "API_ORIGIN must be an HTTPS origin without a path." },
        { status: 500 },
      );
    }

    const incoming = new URL(request.url);
    const target = new URL(incoming.pathname + incoming.search, origin);
    const headers = new Headers(request.headers);
    for (const header of hopByHopHeaders) {
      headers.delete(header);
    }

    const init = {
      method: request.method,
      headers,
      redirect: "manual",
    };
    if (request.method !== "GET" && request.method !== "HEAD") {
      init.body = request.body;
      init.duplex = "half";
    }

    const upstream = await fetch(target, init);
    const responseHeaders = new Headers();
    for (const [name, value] of upstream.headers) {
      if (name.toLowerCase() !== "set-cookie") {
        responseHeaders.append(name, value);
      }
    }
    const setCookies = upstream.headers.getSetCookie?.() ?? [];
    for (const cookie of setCookies) {
      responseHeaders.append("set-cookie", cookie);
    }
    const location = upstream.headers.get("location");
    if (location) {
      const redirectTarget = new URL(location, origin);
      if (redirectTarget.origin === origin.origin) {
        const frontendOrigin = new URL(request.url).origin;
        responseHeaders.set(
          "location",
          new URL(
            redirectTarget.pathname + redirectTarget.search + redirectTarget.hash,
            frontendOrigin,
          ).toString(),
        );
      }
    }
    for (const header of hopByHopHeaders) {
      responseHeaders.delete(header);
    }

    return new Response(upstream.body, {
      status: upstream.status,
      statusText: upstream.statusText,
      headers: responseHeaders,
    });
  },
};
