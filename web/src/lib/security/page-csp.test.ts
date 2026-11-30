// @vitest-environment node
import { describe, expect, it, vi } from "vitest";
import { apiBaseUrl, isPageRequest, pagePolicy, storageMediaOrigins } from "@/lib/security/page-csp";

const SESSION = "abcDEF0123456789_-session";

function mediaSrc(policy: string | null): string[] {
  const directive = (policy ?? "").split(";").map((d) => d.trim()).find((d) => d.startsWith("media-src "));
  return directive ? directive.split(/\s+/).slice(1) : [];
}

function answering(body: unknown, status = 200) {
  return vi.fn(async () => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));
}

describe("isPageRequest", () => {
  it("is true for documents and frames, false for data requests", () => {
    expect(isPageRequest(new Headers({ "sec-fetch-dest": "document" }))).toBe(true);
    expect(isPageRequest(new Headers({ "sec-fetch-dest": "iframe" }))).toBe(true);
    expect(isPageRequest(new Headers({ "sec-fetch-dest": "empty" }))).toBe(false);
    expect(isPageRequest(new Headers({ "sec-fetch-dest": "document", rsc: "1" }))).toBe(false);
    expect(isPageRequest(new Headers({ "sec-fetch-dest": "document", "next-router-prefetch": "1" }))).toBe(false);
    expect(isPageRequest(new Headers({ "sec-fetch-dest": "document", "next-action": "abc" }))).toBe(false);
    // Browsers without Fetch Metadata: by what they accept.
    expect(isPageRequest(new Headers({ accept: "text/html,application/xhtml+xml" }))).toBe(true);
    expect(isPageRequest(new Headers({ accept: "*/*" }))).toBe(false);
  });
});

describe("storageMediaOrigins", () => {
  it("asks the API with the visitor's session and keeps only safe origins", async () => {
    const fetchImpl = answering({ origins: ["https://bucket.s3.amazonaws.com", "https://x.example.com; script-src *", 5] });
    await expect(storageMediaOrigins(SESSION, { apiUrl: "http://api:8000", fetchImpl })).resolves.toEqual(["https://bucket.s3.amazonaws.com"]);
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("http://api:8000/api/v1/storage/media-origins");
    expect((init.headers as Record<string, string>).cookie).toBe(`sonara_session=${SESSION}`);
    expect(init.redirect).toBe("error");
  });

  it("gives none when signed out, on errors, or for a cookie that isn't a session token", async () => {
    await expect(storageMediaOrigins(SESSION, { apiUrl: "http://api:8000", fetchImpl: answering({ error: {} }, 401) })).resolves.toEqual([]);
    const failing = vi.fn(async () => {
      throw new TypeError("fetch failed");
    });
    await expect(storageMediaOrigins(SESSION, { apiUrl: "http://api:8000", fetchImpl: failing })).resolves.toEqual([]);
    const unused = answering({ origins: ["https://bucket.s3.amazonaws.com"] });
    await expect(storageMediaOrigins("x; other=1", { apiUrl: "http://api:8000", fetchImpl: unused })).resolves.toEqual([]);
    expect(unused).not.toHaveBeenCalled();
  });
});

describe("pagePolicy", () => {
  const page = new Headers({ "sec-fetch-dest": "document" });

  it("adds the environment's and the storage locations' origins for signed-in visitors", async () => {
    const fetchImpl = answering({ origins: ["https://bucket.s3.amazonaws.com"] });
    const policy = await pagePolicy({ headers: page, session: SESSION, env: { SONARA_CSP_MEDIA_ORIGINS: "http://minio.lan:9000", SONARA_API_URL: "http://127.0.0.1:8011/" }, fetchImpl });
    expect(mediaSrc(policy).slice(-2)).toEqual(["http://minio.lan:9000", "https://bucket.s3.amazonaws.com"]);
    expect((fetchImpl.mock.calls[0] as unknown as [string])[0]).toBe("http://127.0.0.1:8011/api/v1/storage/media-origins");
  });

  it("doesn't ask the API for signed-out visitors or data requests", async () => {
    const fetchImpl = answering({ origins: ["https://bucket.s3.amazonaws.com"] });
    const signedOut = await pagePolicy({ headers: page, session: undefined, env: {}, fetchImpl });
    expect(mediaSrc(signedOut)).not.toContain("https://bucket.s3.amazonaws.com");
    expect(mediaSrc(signedOut)[0]).toBe("'self'");
    expect(await pagePolicy({ headers: new Headers({ "sec-fetch-dest": "empty" }), session: SESSION, env: {}, fetchImpl })).toBeNull();
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("reaches the API through the compose service by default", () => {
    expect(apiBaseUrl({})).toBe("http://api:8000");
    expect(apiBaseUrl({ SONARA_API_URL: "http://localhost:8000//" })).toBe("http://localhost:8000");
  });
});
