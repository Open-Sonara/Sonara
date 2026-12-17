import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { accessClosed, accessEnded, guestApi, retryGuest } from "./guest-client";
import { guestSessions, markOf, useGuestState, type GuestSession } from "./guest-session";

const LINK = "link-token-0123456789-abcdefgh";
const session = (over: Partial<GuestSession> = {}): GuestSession => ({ ref: "r1", name: "Garden party", token: "sbg_one", until: "2026-12-24T10:00:00Z", mark: markOf(LINK), kept: false, ...over });
const refusal = (status: number, code: string) => new ApiError({ status, code, message: "No." });

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.history.replaceState(null, "", "/blend-guest");
});

describe("the calls of the guest page", () => {
  const answer = (status: number, body: unknown = null) => new Response(body === null ? null : JSON.stringify(body), { status });

  it("sends the guest's token in a header, without cookies, and never in the address", async () => {
    const fetched = vi.spyOn(globalThis, "fetch").mockImplementation(async () => answer(200, { items: [], next: null }));
    await guestApi.tracks("sbg_secret", 50);
    const [url, init] = fetched.mock.calls[0];
    expect(url).toBe("/api/v1/public/blends/me/tracks?after=50&limit=50");
    expect(init).toMatchObject({ method: "GET", credentials: "omit", cache: "no-store", referrerPolicy: "no-referrer", headers: { "X-Blend-Guest": "sbg_secret" } });
    for (const call of [guestApi.me, guestApi.options, guestApi.votes, guestApi.leave]) await call("sbg_secret");
    expect(fetched.mock.calls.every(([address]) => !String(address).includes("sbg_"))).toBe(true);
  });

  it("sends a link's token in the body, and agreement only when joining", async () => {
    const fetched = vi.spyOn(globalThis, "fetch").mockImplementation(async () => answer(200, {}));
    await guestApi.invitation(LINK);
    await guestApi.join({ token: LINK, name: "Gwen", choices: { attribution: false, compatibility: false, anonymous: false }, consent_version: 1 });
    expect(fetched.mock.calls.map(([url]) => url)).toEqual(["/api/v1/public/blends/invitation", "/api/v1/public/blends/join"]);
    const bodies = fetched.mock.calls.map(([, init]) => JSON.parse(String(init?.body)) as Record<string, unknown>);
    expect(bodies[0]).toEqual({ token: LINK });
    expect(bodies[1]).toMatchObject({ token: LINK, agree: true });
  });

  it("reads refusals, gateway pages and a missing connection", async () => {
    const fetched = vi.spyOn(globalThis, "fetch");
    fetched.mockResolvedValueOnce(answer(409, { error: { code: "blend_archived", message: "This Blend has ended." } }));
    await expect(guestApi.me("t")).rejects.toMatchObject({ status: 409, code: "blend_archived", message: "This Blend has ended." });
    fetched.mockResolvedValueOnce(new Response("<html>Bad gateway</html>", { status: 502 }));
    await expect(guestApi.me("t")).rejects.toMatchObject({ status: 502, code: "service_unavailable" });
    fetched.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await expect(guestApi.me("t")).rejects.toMatchObject({ status: 0, code: "network_error" });
    fetched.mockResolvedValueOnce(answer(204));
    await expect(guestApi.leave("t")).resolves.toBeNull();
  });

  it("tells access that is over from a Blend that is closed for now", () => {
    expect(accessEnded(refusal(401, "unauthenticated"))).toBe(true);
    expect(accessClosed(refusal(401, "unauthenticated"))).toBe(false);
    for (const [status, code] of [[409, "blend_archived"], [409, "guests_disabled"], [409, "blends_disabled"], [503, "maintenance"]] as const) {
      expect(accessClosed(refusal(status, code))).toBe(true);
      expect(retryGuest(0, refusal(status, code))).toBe(false);
    }
    expect(accessClosed(refusal(409, "conflict"))).toBe(false);
    expect(retryGuest(0, refusal(500, "internal_error"))).toBe(true);
    expect(retryGuest(2, refusal(0, "network_error"))).toBe(false);
  });
});

describe("what the guest page remembers", () => {
  it("takes the link out of the address at once and keeps it for this tab", async () => {
    window.history.replaceState({ own: 1 }, "", `/blend-guest?x=1#${LINK}`);
    const replaced = vi.spyOn(window.history, "replaceState");
    const { result, unmount } = renderHook(() => useGuestState());
    expect(result.current).toEqual({ link: LINK, sessions: [] });
    expect(window.location.hash).toBe("");
    expect(window.location.search).toBe("?x=1");
    expect(window.localStorage).toHaveLength(0);
    // once more without the state of the page, which is how Next's router learns about it
    await waitFor(() => expect(replaced).toHaveBeenCalledTimes(2));
    expect(replaced.mock.calls.map(([state, , url]) => [state, url])).toEqual([[{ own: 1 }, "/blend-guest?x=1"], [null, "/blend-guest?x=1"]]);
    unmount();
    expect(renderHook(() => useGuestState()).result.current?.link).toBe(LINK); // a reload of the tab
    act(() => guestSessions.forgetLink());
    expect(window.sessionStorage).toHaveLength(0);
  });

  it("notices another link opened in the same tab", () => {
    const { result } = renderHook(() => useGuestState());
    expect(result.current?.link).toBeNull();
    act(() => {
      window.history.replaceState(null, "", "/blend-guest#another");
      window.dispatchEvent(new Event("hashchange"));
    });
    expect(result.current?.link).toBe("another");
    expect(window.location.hash).toBe("");
  });

  it("keeps a guest's token for the tab, or on the device when asked, never in both", () => {
    const { result } = renderHook(() => useGuestState());
    act(() => guestSessions.save(session()));
    expect(window.localStorage).toHaveLength(0);
    expect(result.current?.sessions).toEqual([session()]);
    act(() => guestSessions.save(session({ kept: true })));
    expect(window.sessionStorage).toHaveLength(0);
    expect(result.current?.sessions).toEqual([session({ kept: true })]);
    act(() => guestSessions.save(session({ ref: "r2", name: "Other", token: "sbg_two" })));
    expect(result.current?.sessions.map((s) => s.ref)).toEqual(["r2", "r1"]);
    act(() => guestSessions.forget("r1"));
    expect(result.current?.sessions.map((s) => s.ref)).toEqual(["r2"]);
    expect(window.localStorage).toHaveLength(0);
  });

  it("stores only the end of the link with it", () => {
    renderHook(() => useGuestState());
    act(() => guestSessions.save(session({ kept: true })));
    const stored = JSON.stringify({ ...window.localStorage });
    expect(stored).toContain(markOf(LINK));
    expect(stored).not.toContain(LINK);
  });

  it("survives broken and blocked storage", () => {
    window.localStorage.setItem("sonara.blend-guest", "{broken");
    window.sessionStorage.setItem("sonara.blend-guest", JSON.stringify([null, { ref: "r1" }, 3]));
    const { result } = renderHook(() => useGuestState());
    expect(result.current?.sessions).toEqual([]);
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("Full", "QuotaExceededError");
    });
    act(() => guestSessions.save(session({ ref: "r3" })));
    expect(result.current?.sessions.map((s) => s.ref)).toEqual(["r3"]); // as long as the page is open
    act(() => guestSessions.forget("r3"));
  });
});
