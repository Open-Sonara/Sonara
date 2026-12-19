import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { linkPage } from "./fixtures";
import { forgetLink, linkTrouble, publicLink, retryLink, useOpenedLink } from "./public-link";

const TOKEN = "Pg2Ts3Wo498N1DfdNHa_47RCttozJgyxjD0zDutrJAc";
const fetched = vi.fn<typeof fetch>();

const answer = (status: number, body: unknown, headers: Record<string, string> = {}) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });
const failure = (status: number, details: unknown = null) => answer(status, { error: { code: "x", message: "No", details, request_id: "r" } });

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("fetch", fetched);
  fetched.mockReset();
  localStorage.clear();
  sessionStorage.clear();
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  forgetLink();
  window.history.replaceState(null, "", "/");
});

function open(address: string) {
  window.history.replaceState(null, "", address);
  const hook = renderHook(() => useOpenedLink());
  act(() => vi.runAllTimers());
  return hook;
}

describe("a link's token", () => {
  it("leaves the address at once and is written nowhere", async () => {
    const entries = window.history.length;
    const { result } = open(`/shared#${TOKEN}`);
    expect(result.current).toEqual({ visit: 1 }); // what query keys hold, in place of the token
    expect(window.location.href).not.toContain(TOKEN);
    expect(window.location.pathname + window.location.hash).toBe("/shared");
    expect(window.history.length).toBe(entries); // no entry to go back to it
    expect(JSON.stringify(window.history.state)).not.toContain(TOKEN);
    expect(localStorage.length + sessionStorage.length).toBe(0);
    expect(document.cookie).not.toContain(TOKEN);
  });

  it("goes to the server in a header only, without cookies, referrer or cache", async () => {
    open(`/shared#${TOKEN}`);
    fetched.mockImplementation(async () => answer(200, linkPage()));
    await publicLink.page();
    await publicLink.card("svg");
    expect(fetched.mock.calls.map(([url]) => url)).toEqual(["/api/v1/public/insights/link", "/api/v1/public/insights/link/card.svg"]);
    for (const [url, init] of fetched.mock.calls) {
      expect(String(url)).not.toContain(TOKEN);
      expect(init).toMatchObject({ headers: { "X-Insights-Link": TOKEN }, credentials: "omit", cache: "no-store", referrerPolicy: "no-referrer" });
      expect(init?.body).toBeUndefined();
    }
  });

  it("is replaced by another link opened in the same tab", async () => {
    const { result } = open(`/shared#${TOKEN}`);
    act(() => {
      window.history.replaceState(null, "", "/shared#another");
      window.dispatchEvent(new HashChangeEvent("hashchange"));
      vi.runAllTimers();
    });
    expect(result.current).toEqual({ visit: 2 });
    expect(window.location.hash).toBe("");
    fetched.mockResolvedValue(answer(200, linkPage()));
    await publicLink.page();
    expect(fetched.mock.calls[0][1]).toMatchObject({ headers: { "X-Insights-Link": "another" } });
  });

  it("isn't there without one", () => {
    expect(open("/shared").result.current).toEqual({ visit: 0 });
  });

  it("is cut to a length no link has, so nothing endless is sent", async () => {
    open(`/shared#${"a".repeat(5000)}`);
    fetched.mockResolvedValue(answer(200, linkPage()));
    await publicLink.page();
    expect((fetched.mock.calls[0][1]?.headers as Record<string, string>)["X-Insights-Link"]).toHaveLength(200);
  });
});

describe("why a link shows nothing", () => {
  const troubleOf = async (response: Response | Error) => {
    if (response instanceof Error) fetched.mockRejectedValue(response);
    else fetched.mockResolvedValue(response);
    return linkTrouble(await publicLink.page().catch((e: unknown) => e));
  };

  it("is one answer for every 404, and is only asked again while the server is counting", async () => {
    expect(await troubleOf(failure(404))).toBe("ended");
    expect(await troubleOf(failure(429))).toBe("often");
    expect(await troubleOf(failure(503, { reason: "busy" }))).toBe("busy");
    expect(await troubleOf(failure(503, { reason: "maintenance" }))).toBe("closed");
    expect(await troubleOf(failure(500))).toBe("failed");
    expect(await troubleOf(new TypeError("Failed to fetch"))).toBe("offline");
    expect(linkTrouble(new Error("?"))).toBe("failed");
  });

  it("is asked for again by itself only when the server is still counting", () => {
    const error = (status: number, reason?: string) => new ApiError({ status, code: "x", message: "", details: reason ? { reason } : null });
    expect(retryLink(0, error(503, "busy"))).toBe(true);
    expect(retryLink(20, error(503, "busy"))).toBe(false);
    for (const status of [404, 429, 500, 0]) expect(retryLink(0, error(status))).toBe(false);
  });

  it("lets a question that isn't wanted any more go", async () => {
    fetched.mockRejectedValue(new DOMException("gone", "AbortError"));
    await expect(publicLink.page(new AbortController().signal)).rejects.toMatchObject({ name: "AbortError" });
  });
});
