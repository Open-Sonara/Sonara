import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, apiRequest, buildUrl, setUnauthorizedHandler } from "./client";
import { clearCsrfToken, getCsrfToken, readCsrfCookie, setCsrfToken } from "./csrf";
import { ApiError, errorMessage, parseRetryAfter } from "./errors";

type FetchMock = ReturnType<typeof vi.fn<typeof fetch>>;

function jsonResponse(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  return new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

function errorBody(code: string, message: string, details?: unknown) {
  return { error: { code, message, details, request_id: "req-1" } };
}

let fetchMock: FetchMock;

beforeEach(() => {
  fetchMock = vi.fn<typeof fetch>();
  vi.stubGlobal("fetch", fetchMock);
  clearCsrfToken();
  document.cookie = "sonara_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
});

afterEach(() => {
  vi.unstubAllGlobals();
  setUnauthorizedHandler(null);
});

function lastInit(): RequestInit {
  const call = fetchMock.mock.calls.at(-1);
  return (call?.[1] ?? {}) as RequestInit;
}

function headerOf(init: RequestInit, name: string): string | undefined {
  return (init.headers as Record<string, string>)[name];
}

describe("buildUrl", () => {
  it("prefixes /api/v1 and drops empty query values", () => {
    expect(buildUrl("/users", { q: "zo ey", limit: 50, cursor: null, x: undefined, y: "" })).toBe(
      "/api/v1/users?q=zo+ey&limit=50",
    );
    expect(buildUrl("system/info")).toBe("/api/v1/system/info");
  });
});

describe("apiRequest", () => {
  it("sends same-origin credentials and JSON", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { ok: true }));
    await api.post("/things", { a: 1 });
    const init = lastInit();
    expect(init.credentials).toBe("same-origin");
    expect(init.body).toBe(JSON.stringify({ a: 1 }));
    expect(headerOf(init, "Content-Type")).toBe("application/json");
  });

  it("sends X-CSRF-Token on unsafe methods only, from memory", async () => {
    setCsrfToken("mem-token");
    fetchMock.mockImplementation(async () => jsonResponse(200, {}));
    for (const method of ["POST", "PUT", "PATCH", "DELETE"] as const) {
      await apiRequest("/x", { method, body: method === "DELETE" ? undefined : {} });
      expect(headerOf(lastInit(), "X-CSRF-Token")).toBe("mem-token");
    }
    await api.get("/x");
    expect(headerOf(lastInit(), "X-CSRF-Token")).toBeUndefined();
  });

  it("falls back to the sonara_csrf cookie when no token is in memory", async () => {
    document.cookie = "sonara_csrf=cookie%2Btoken; path=/";
    fetchMock.mockResolvedValue(jsonResponse(204, undefined));
    await api.delete("/x");
    expect(headerOf(lastInit(), "X-CSRF-Token")).toBe("cookie+token");
  });

  it("remembers csrf_token from session responses", async () => {
    fetchMock.mockResolvedValue(jsonResponse(200, { user: {}, csrf_token: "fresh" }));
    await api.post("/auth/login", { username: "a", password: "b" });
    expect(getCsrfToken()).toBe("fresh");
  });

  it("returns undefined for 204", async () => {
    fetchMock.mockResolvedValue(new Response(null, { status: 204 }));
    await expect(api.post("/setup/integrations/ack")).resolves.toBeUndefined();
  });

  it("parses the error envelope into an ApiError with fields", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse(
        422,
        errorBody("validation_error", "username: must be 3-32 characters", {
          fields: { username: ["must be 3-32 characters"], "body.transcoding.high_kbps": ["too high"] },
        }),
      ),
    );
    const error = await api.post("/users", {}).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(422);
    expect(apiError.code).toBe("validation_error");
    expect(apiError.message).toBe("username: must be 3-32 characters");
    expect(apiError.requestId).toBe("req-1");
    expect(apiError.fields.username).toEqual(["must be 3-32 characters"]);
    expect(apiError.fieldErrors).toEqual({
      username: "must be 3-32 characters",
      "transcoding.high_kbps": "too high",
    });
  });

  it("handles non-JSON error bodies", async () => {
    fetchMock.mockResolvedValue(new Response("<html>Bad gateway</html>", { status: 502, headers: { "Content-Type": "text/html" } }));
    const error = (await api.get("/system/info").catch((e: unknown) => e)) as ApiError;
    expect(error.status).toBe(502);
    expect(error.code).toBe("service_unavailable");
    expect(error.fields).toEqual({});
  });

  it("reports network failures as status 0", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    const error = (await api.get("/system/info").catch((e: unknown) => e)) as ApiError;
    expect(error.status).toBe(0);
    expect(error.code).toBe("network_error");
    expect(error.isNetworkError).toBe(true);
  });

  it("exposes Retry-After on 429", async () => {
    fetchMock.mockResolvedValue(jsonResponse(429, errorBody("rate_limited", "Too many attempts"), { "Retry-After": "42" }));
    const error = (await api.post("/auth/login", {}).catch((e: unknown) => e)) as ApiError;
    expect(error.retryAfterSeconds).toBe(42);
    expect(errorMessage(error)).toBe("Too many attempts. Try again in 42 seconds.");
  });

  it("retries once with a fresh token after csrf_failed", async () => {
    setCsrfToken("stale");
    fetchMock
      .mockResolvedValueOnce(jsonResponse(403, errorBody("csrf_failed", "CSRF")))
      .mockResolvedValueOnce(jsonResponse(200, { user: {}, csrf_token: "rotated" }))
      .mockResolvedValueOnce(jsonResponse(200, { done: true }));
    await expect(api.put("/settings/audio", {})).resolves.toEqual({ done: true });
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(fetchMock.mock.calls[1][0]).toBe("/api/v1/auth/me");
    expect(headerOf(lastInit(), "X-CSRF-Token")).toBe("rotated");
  });
});

describe("401 handling", () => {
  it("calls the unauthorized handler for 401 on ordinary calls", async () => {
    const handler = vi.fn();
    setUnauthorizedHandler(handler);
    fetchMock.mockResolvedValue(jsonResponse(401, errorBody("unauthenticated", "No session")));
    await expect(api.get("/library/roots")).rejects.toBeInstanceOf(ApiError);
    expect(handler).toHaveBeenCalledTimes(1);
    expect(handler.mock.calls[0][1]).toBe("/library/roots");
  });

  it("does not call the handler for /auth/me", async () => {
    const handler = vi.fn();
    setUnauthorizedHandler(handler);
    fetchMock.mockResolvedValue(jsonResponse(401, errorBody("unauthenticated", "No session")));
    await expect(api.get("/auth/me")).rejects.toMatchObject({ status: 401 });
    expect(handler).not.toHaveBeenCalled();
  });

  it("does not call the handler for invalid_credentials (wrong password)", async () => {
    const handler = vi.fn();
    setUnauthorizedHandler(handler);
    fetchMock.mockResolvedValue(jsonResponse(401, errorBody("invalid_credentials", "Wrong username or password")));
    await expect(api.post("/auth/login", {})).rejects.toMatchObject({ code: "invalid_credentials" });
    expect(handler).not.toHaveBeenCalled();
  });

  it("respects skipAuthRedirect", async () => {
    const handler = vi.fn();
    setUnauthorizedHandler(handler);
    fetchMock.mockResolvedValue(jsonResponse(401, errorBody("unauthenticated", "No session")));
    await expect(api.post("/auth/logout", undefined, { skipAuthRedirect: true })).rejects.toBeInstanceOf(ApiError);
    expect(handler).not.toHaveBeenCalled();
  });

  it("unsubscribe only removes its own handler", () => {
    const a = vi.fn();
    const b = vi.fn();
    const unsubscribeA = setUnauthorizedHandler(a);
    setUnauthorizedHandler(b);
    unsubscribeA();
    // b is still registered
    return (async () => {
      fetchMock.mockResolvedValue(jsonResponse(401, errorBody("unauthenticated", "No session")));
      await api.get("/x").catch(() => undefined);
      expect(b).toHaveBeenCalled();
      expect(a).not.toHaveBeenCalled();
    })();
  });
});

describe("helpers", () => {
  it("parses Retry-After dates and seconds", () => {
    expect(parseRetryAfter("120")).toBe(120);
    const now = Date.parse("2026-11-27T18:00:00Z");
    expect(parseRetryAfter("Fri, 27 Nov 2026 18:01:00 GMT", now)).toBe(60);
    expect(parseRetryAfter(null)).toBeNull();
    expect(parseRetryAfter("soon")).toBeNull();
  });

  it("reads the csrf cookie among others", () => {
    expect(readCsrfCookie("a=1; sonara_csrf=abc%3D%3D; b=2")).toBe("abc==");
    expect(readCsrfCookie("a=1")).toBeNull();
  });
});

describe("protection_pending (Sonara Vault)", () => {
  afterEach(() => vi.useRealTimers());

  const pending = () => jsonResponse(409, errorBody("protection_pending", "Protecting first.", { operation_id: "op", job_id: "job" }));

  it("sends a change again while its protection is being made", async () => {
    vi.useFakeTimers();
    fetchMock.mockResolvedValueOnce(pending()).mockResolvedValueOnce(pending()).mockResolvedValueOnce(jsonResponse(200, { ok: true }));
    const result = api.delete<{ ok: boolean }>("/library/roots/r1");
    await vi.advanceTimersByTimeAsync(1000);
    await vi.advanceTimersByTimeAsync(2000);
    await expect(result).resolves.toEqual({ ok: true });
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(fetchMock.mock.calls.every(([url]) => url === "/api/v1/library/roots/r1")).toBe(true);
  });

  it("answers at once when asked not to wait, for reads, and for other conflicts", async () => {
    fetchMock.mockImplementation(async () => pending());
    await expect(api.post("/things", {}, { waitForProtection: false })).rejects.toMatchObject({ code: "protection_pending" });
    await expect(api.get("/things")).rejects.toMatchObject({ code: "protection_pending" });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    fetchMock.mockImplementation(async () => jsonResponse(409, errorBody("protection_blocked", "Blocked.", { operation_id: "op", reason: "destination_disabled" })));
    await expect(api.delete("/things/1")).rejects.toMatchObject({ code: "protection_blocked" });
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("gives up after about three minutes, and stops when the caller aborts", async () => {
    vi.useFakeTimers();
    fetchMock.mockImplementation(async () => pending());
    const result = api.delete("/things/1");
    const settled = expect(result).rejects.toMatchObject({ code: "protection_pending" });
    await vi.advanceTimersByTimeAsync(200_000);
    await settled;
    expect(fetchMock).toHaveBeenCalledTimes(14);

    const controller = new AbortController();
    const aborted = api.delete("/things/2", { signal: controller.signal });
    const stopped = expect(aborted).rejects.toMatchObject({ name: "AbortError" });
    await vi.advanceTimersByTimeAsync(10);
    controller.abort();
    await stopped;
  });
});
