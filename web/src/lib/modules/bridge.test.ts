import { describe, expect, it, vi } from "vitest";
import {
  BridgeError,
  bridgeMessage,
  clampHeight,
  ComponentStorage,
  handleRequest,
  navigablePath,
  RateLimiter,
  responseFor,
  STORAGE_TOTAL_LIMIT,
  targetRules,
  type BridgeDeps,
} from "./bridge";

function memory() {
  const map = new Map<string, string>();
  return { map, getItem: (k: string) => map.get(k) ?? null, setItem: (k: string, v: string) => void map.set(k, v), removeItem: (k: string) => void map.delete(k) };
}

function deps(capabilities: string[], overrides: Partial<BridgeDeps> = {}): BridgeDeps {
  return {
    capabilities,
    playback: { play: vi.fn(), pause: vi.fn(), toggle: vi.fn(), next: vi.fn(), previous: vi.fn(), seek: vi.fn() },
    navigate: vi.fn(),
    runAction: vi.fn(async () => ({ message: "Saved.", blocks: [] })),
    storage: new ComponentStorage(memory(), "u1", "io.example.mod", "board"),
    ...overrides,
  };
}

describe("which messages are accepted", () => {
  const frame = {} as Window;
  it("only from the component's own frame, with sonara: 1 and a type", () => {
    expect(bridgeMessage({ source: frame, data: { sonara: 1, type: "ready" } }, frame)).toEqual({ sonara: 1, type: "ready" });
    expect(bridgeMessage({ source: {} as Window, data: { sonara: 1, type: "ready" } }, frame)).toBeNull();
    expect(bridgeMessage({ source: frame, data: { sonara: 2, type: "ready" } }, frame)).toBeNull();
    expect(bridgeMessage({ source: frame, data: { sonara: 1 } }, frame)).toBeNull();
    expect(bridgeMessage({ source: frame, data: "ready" }, frame)).toBeNull();
    expect(bridgeMessage({ source: frame, data: [1] }, frame)).toBeNull();
    expect(bridgeMessage({ source: null, data: { sonara: 1, type: "ready" } }, null)).toBeNull();
  });
});

describe("requests", () => {
  it("are refused without their capability", async () => {
    const d = deps(["playback.state"]);
    await expect(handleRequest("playback.play", {}, d)).rejects.toMatchObject({ code: "not_allowed" });
    await expect(handleRequest("navigate", { path: "/albums" }, d)).rejects.toMatchObject({ code: "not_allowed" });
    await expect(handleRequest("action.run", { action: "save" }, d)).rejects.toMatchObject({ code: "not_allowed" });
    await expect(handleRequest("storage.get", { key: "x" }, d)).rejects.toMatchObject({ code: "not_allowed" });
    expect(d.playback.play).not.toHaveBeenCalled();
    await expect(handleRequest("eval", {}, d)).rejects.toMatchObject({ code: "unknown_method" });
  });

  it("control playback with playback.control (seek in milliseconds)", async () => {
    const d = deps(["playback.control"]);
    for (const m of ["play", "pause", "toggle", "next", "previous"] as const) {
      await expect(handleRequest(`playback.${m}`, undefined, d)).resolves.toBeNull();
      expect(d.playback[m]).toHaveBeenCalledTimes(1);
    }
    await handleRequest("playback.seek", { position_ms: 61_500 }, d);
    expect(d.playback.seek).toHaveBeenCalledWith(61.5);
    await expect(handleRequest("playback.seek", { position_ms: "soon" }, d)).rejects.toMatchObject({ code: "invalid" });
    await expect(handleRequest("playback.seek", { position_ms: -1 }, d)).rejects.toMatchObject({ code: "invalid" });
  });

  it("open Sonara paths only", async () => {
    const d = deps(["navigate"]);
    await handleRequest("navigate", { path: "/albums/42" }, d);
    expect(d.navigate).toHaveBeenCalledWith("/albums/42");
    for (const path of ["//evil.example", "https://evil.example", "albums", "/a\\b", "/a\nb", "", 7]) await expect(handleRequest("navigate", { path }, d)).rejects.toMatchObject({ code: "invalid" });
    expect(d.navigate).toHaveBeenCalledTimes(1);
  });

  it("run the module's page actions and pass their answer on", async () => {
    const d = deps(["module.actions"]);
    await expect(handleRequest("action.run", { action: "note", value: "hi" }, d)).resolves.toEqual({ message: "Saved.", blocks: [] });
    expect(d.runAction).toHaveBeenCalledWith("note", "hi");
    await expect(handleRequest("action.run", { action: "Bad Name" }, d)).rejects.toMatchObject({ code: "invalid" });
    const failing = deps(["module.actions"], { runAction: vi.fn(async () => Promise.reject(new Error("Module is down."))) });
    await expect(handleRequest("action.run", { action: "note" }, failing)).rejects.toMatchObject({ code: "failed", message: "Module is down." });
  });

  it("answer in the bridge's response shape", () => {
    expect(responseFor(3, { ok: true, result: undefined })).toEqual({ sonara: 1, type: "response", id: 3, ok: true, result: null });
    expect(responseFor(4, { ok: false, error: new BridgeError("not_allowed", "No.") })).toEqual({ sonara: 1, type: "response", id: 4, ok: false, error: { code: "not_allowed", message: "No." } });
    expect(responseFor(5, { ok: false, error: new Error("boom") })).toMatchObject({ error: { code: "failed" } });
  });
});

describe("the rate limit", () => {
  it("allows about 30 requests a second per frame", () => {
    const limiter = new RateLimiter(30, 1000);
    const allowed = Array.from({ length: 40 }, (_, i) => limiter.allow(1000 + i)).filter(Boolean).length;
    expect(allowed).toBe(30);
    expect(limiter.allow(1999)).toBe(false);
    expect(limiter.allow(2001)).toBe(true);
  });
});

describe("storage", () => {
  it("keeps JSON values per user, module and component", async () => {
    const store = memory();
    const d = deps(["storage"], { storage: new ComponentStorage(store, "u1", "io.example.mod", "board") });
    await handleRequest("storage.set", { key: "notes", value: { a: [1, 2] } }, d);
    await expect(handleRequest("storage.get", { key: "notes" }, d)).resolves.toEqual({ a: [1, 2] });
    await expect(handleRequest("storage.get", { key: "other" }, d)).resolves.toBeNull();
    expect([...store.map.keys()]).toEqual(["sonara.component.u1.io.example.mod.board"]);
    // Another component (or person) doesn't see it.
    expect(new ComponentStorage(store, "u2", "io.example.mod", "board").get("notes")).toBeNull();
    await handleRequest("storage.remove", { key: "notes" }, d);
    expect(store.map.size).toBe(0);
    await expect(handleRequest("storage.set", { key: "bad key!", value: 1 }, d)).rejects.toMatchObject({ code: "invalid" });
  });

  it("refuses values over 4 KB and more than 64 KB per component", () => {
    const s = new ComponentStorage(memory(), "u1", "m", "c");
    expect(() => s.set("big", "x".repeat(4100))).toThrow(expect.objectContaining({ code: "quota" }));
    // Sixteen values of about 4 KB fit in 64 KB; the seventeenth doesn't.
    for (let i = 0; i < 16; i += 1) s.set(`k${i}`, "x".repeat(4000));
    expect(() => s.set("k16", "x".repeat(4000))).toThrow(expect.objectContaining({ code: "quota" }));
    expect(JSON.stringify(Object.fromEntries(Array.from({ length: 16 }, (_, i) => [`k${i}`, JSON.stringify("x".repeat(4000))]))).length).toBeLessThan(STORAGE_TOTAL_LIMIT);
    // Replacing a value counts the new size, not both.
    expect(() => s.set("k0", "y".repeat(4000))).not.toThrow();
    expect(() => s.set("fn", () => 1)).toThrow(expect.objectContaining({ code: "invalid" }));
  });
});

describe("helpers", () => {
  it("navigable paths", () => {
    expect(navigablePath("/")).toBe("/");
    expect(navigablePath("/search?q=a")).toBe("/search?q=a");
    expect(navigablePath("//x")).toBeNull();
    expect(navigablePath("/" + "a".repeat(600))).toBeNull();
  });

  it("clamps embed heights to 40–1200", () => {
    expect(clampHeight(10)).toBe(40);
    expect(clampHeight(5000)).toBe(1200);
    expect(clampHeight(300.4)).toBe(300);
    expect(clampHeight("300")).toBeNull();
  });

  it("knows what each target gets", () => {
    expect(targetRules.pointer("seek_bar")).toBe(true);
    expect(targetRules.pointer("embed")).toBe(false);
    expect(targetRules.resize("embed")).toBe(true);
    expect(targetRules.resize("visualizer")).toBe(false);
    expect(targetRules.visual("background")).toBe(true);
    expect(targetRules.visual("embed")).toBe(false);
  });
});
