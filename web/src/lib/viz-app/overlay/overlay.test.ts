import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { StageEnv } from "@/lib/visualizer/render/stage";
import { CAPABLE, fakeCanvases, MemoryStore, type FakeCanvases } from "@/lib/visualizer/render/testing";
import { Ticker } from "@/lib/visualizer/render/ticker";
import { Watchdog } from "@/lib/visualizer/render/watchdog";
import type { OverlayElement, OverlayOptions, OverlayPage } from "../displays/types";
import { CLOSE } from "../live/protocol";
import { FakeServer, FakeTime } from "../live/testing";
import { lyricsAt, newElement, placed, progressOf, textColor, withOpacity } from "./layout";
import { imagePath, loadOverlayPage, OVERLAY_HEADER, OverlayGone, tokenFromHash } from "./public-api";
import { startOverlay, type OverlayView } from "./runtime";
import { TOKEN_KEY, takeToken } from "./token";

const TOKEN = "viz_abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG";
const KEY = "k_track_1";

let canvases: FakeCanvases;
beforeAll(() => {
  canvases = fakeCanvases();
});
afterAll(() => canvases.restore());

function options(over: Partial<OverlayOptions> = {}): OverlayOptions {
  return {
    version: 1,
    width: 1920,
    height: 1080,
    fps: 30,
    quality: "balanced",
    transparent: true,
    background: "#000000",
    preset: null,
    controls: {},
    elements: [newElement("visual", []), newElement("track", []), newElement("artwork", [])],
    show: { title: true, artist: true, album: false, artwork: true, progress: true, lyrics: true },
    palette: "player",
    colors: [],
    font: "system",
    player: null,
    hide_explicit: false,
    when_idle: "hide",
    ...over,
  };
}

function page(over: Partial<OverlayPage> = {}): OverlayPage {
  return {
    id: "o1",
    name: "Stream",
    options: options(),
    preset: { ref: "builtin:aurora", name: "Aurora", flashing: "none", motion: "low", document: null, controls: {} },
    safety: { flashing: "standard", motion: "standard", brightness: 1, contrast: 1, intensity: 1, speed: 1 },
    state: null,
    track: null,
    palette: null,
    server_time: 0,
    ...over,
  };
}

describe("the overlay's secret", () => {
  it("is only a viz_ token, from the fragment", () => {
    expect(tokenFromHash(`#${TOKEN}`)).toBe(TOKEN);
    expect(tokenFromHash("#viz_short")).toBeNull();
    expect(tokenFromHash("#snr_abcdefghijklmnopqrstuvwxyz")).toBeNull();
    expect(tokenFromHash(`#${TOKEN}<script>`)).toBeNull();
  });

  it("leaves the address and the history at once, and stays with the tab for a reload", () => {
    const store = new Map<string, string>();
    const session = { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => void store.set(k, v) };
    const history = { state: { n: 1 }, replaceState: vi.fn() };
    let later: (() => void) | null = null;
    expect(takeToken({ hash: `#${TOKEN}`, pathname: "/overlay", search: "" }, history, session, (fn) => (later = fn))).toBe(TOKEN);
    expect(history.replaceState).toHaveBeenCalledWith({ n: 1 }, "", "/overlay");
    later!();
    expect(history.replaceState).toHaveBeenLastCalledWith(null, "", "/overlay");
    expect(store.get(TOKEN_KEY)).toBe(TOKEN);
    // OBS reloads the page as its address is now: without the fragment.
    expect(takeToken({ hash: "", pathname: "/overlay", search: "" }, history, session)).toBe(TOKEN);
    expect(takeToken({ hash: "#other", pathname: "/overlay", search: "" }, history, session)).toBeNull();
  });

  it("goes in a header, never in an address, without cookies or a referrer", async () => {
    const fetcher = vi.fn(async () => new Response(JSON.stringify(page()), { status: 200 }));
    await loadOverlayPage(TOKEN, undefined, fetcher);
    const [url, init] = fetcher.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/public/visualizer/overlay");
    expect(url).not.toContain(TOKEN);
    expect(init).toMatchObject({ credentials: "omit", cache: "no-store", referrerPolicy: "no-referrer", headers: { [OVERLAY_HEADER]: TOKEN } });
    await expect(loadOverlayPage(TOKEN, undefined, async () => new Response("{}", { status: 404 }))).rejects.toBeInstanceOf(OverlayGone);
    expect(imagePath("asset:12345678-1234-4234-8234-123456789abc")).toBe("/images/12345678-1234-4234-8234-123456789abc");
    expect(imagePath("../../me")).toBeNull();
  });
});

describe("an overlay's layout", () => {
  it("keeps parts on the page and gives new ones their own ids", () => {
    const e = newElement("track", []);
    expect(placed(e, { x: 90 })).toMatchObject({ x: 50, width: 50 });
    expect(placed(e, { width: 400, height: -3 })).toMatchObject({ width: 100, height: 1, x: 0 });
    expect(newElement("track", [e]).id).toBe("track-2");
  });

  it("finds a readable color, and the line being sung", () => {
    expect(textColor({ color: null, background: null, background_opacity: 0 }, ["#101010", "#f0e0a0"])).toBe("#f0e0a0");
    expect(textColor({ color: null, background: "#ffffff", background_opacity: 0.9 }, ["#f0f0f0"])).toBe("#111111");
    expect(textColor({ color: "#ff0000", background: null, background_opacity: 0 }, [])).toBe("#ff0000");
    expect(withOpacity("#102030", 0.5)).toBe("rgba(16, 32, 48, 0.5)");
    expect(withOpacity(null, 1)).toBeUndefined();
    const lines = [0, 5000, 9000].map((t) => ({ time_ms: t, text: `at ${t}`, words: [] }));
    expect(lyricsAt({ synced: true, lines, offset_ms: 0 }, 6000)).toMatchObject({ index: 1, previous: { text: "at 0" }, current: { text: "at 5000" }, next: { text: "at 9000" } });
    expect(lyricsAt({ synced: false, lines, offset_ms: 0 }, 6000).current).toBeNull();
    expect(progressOf(50, 200)).toBe(0.25);
    expect(progressOf(5, 0)).toBe(0);
  });
});

// --- the page at work ----------------------------------------------------------------------------------------------------

const settle = async () => {
  for (let i = 0; i < 30; i += 1) await Promise.resolve();
  await new Promise((resolve) => setTimeout(resolve, 0));
  for (let i = 0; i < 30; i += 1) await Promise.resolve();
};

function world(pages: OverlayPage[]) {
  const time = new FakeTime();
  const server = new FakeServer();
  const asked: string[] = [];
  const answers = [...pages];
  let current = pages[0];
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    asked.push(url);
    expect((init.headers as Record<string, string>)[OVERLAY_HEADER]).toBe(TOKEN);
    if (url.endsWith("/overlay")) {
      current = answers.shift() ?? current;
      return current ? new Response(JSON.stringify(current), { status: 200 }) : new Response("{}", { status: 404 });
    }
    if (url.includes("/artwork")) return new Response(new Blob(["png"]), { status: 200 });
    if (url.includes("/lyrics")) return new Response("{}", { status: 404 });
    return new Response("{}", { status: 404 });
  });
  const frames = new Map<number, (now: number) => void>();
  let handles = 0;
  const ask = (cb: (now: number) => void) => {
    frames.set((handles += 1), cb);
    return handles;
  };
  const env: Partial<StageEnv> = {
    ticker: new Ticker({ request: ask, cancel: (h) => void frames.delete(h), later: (cb) => ask(() => cb()), clear: (h) => void frames.delete(h), now: time.perf, hidden: () => false, onVisibility: () => () => undefined }),
    watchdog: new Watchdog(new MemoryStore()),
    capabilities: () => CAPABLE,
    canvas: () => document.createElement("canvas"),
    pixelRatio: () => 1,
    observeSize: (_e, l) => {
      l(640, 360);
      return () => undefined;
    },
    observeView: (_e, l) => {
      l(true);
      return () => undefined;
    },
    now: time.perf,
  };
  const urls = { made: [] as string[], revoked: [] as string[] };
  const views: OverlayView[] = [];
  const run = startOverlay(TOKEN, {
    onView: (v) => views.push(v),
    env,
    fetch: fetcher,
    link: { socket: server.factory, timers: time, wall: time.wall, perf: time.perf, url: "ws://x/ws/visualizer", online: () => () => undefined },
    perf: time.perf,
    decode: async () => null,
    objectUrl: {
      create: () => {
        const url = `blob:${urls.made.length + 1}`;
        urls.made.push(url);
        return url;
      },
      revoke: (url) => void urls.revoked.push(url),
    },
  });
  return { time, server, asked, fetcher, run, views, urls, last: () => views.at(-1)!, paint: () => [...frames.values()].forEach((cb) => cb(time.perf())) };
}

describe("an overlay at work", () => {
  const runs: { stop(): void }[] = [];
  afterEach(() => {
    for (const r of runs.splice(0)) r.stop();
  });

  it("says its secret only in the socket's hello, and asks for no waveform", async () => {
    const w = world([page()]);
    runs.push(w.run);
    await settle();
    expect(w.last().phase).toBe("ready");
    const ws = w.server.current!;
    expect(ws.url).toBe("ws://x/ws/visualizer");
    w.server.open({ role: "overlay" });
    expect(ws.sent[0]).toEqual({ type: "hello", version: 1, role: "overlay", id: expect.any(String), token: TOKEN });
    const asked = ws.last("subscribe")!;
    expect(asked.streams).not.toContain("waveform");
    expect(asked.streams).toContain("preset");
    expect(w.asked.every((url) => !url.includes(TOKEN))).toBe(true);
  });

  it("shows nothing about a track the server holds back, and the cover of one it sends, one at a time", async () => {
    const w = world([page()]);
    runs.push(w.run);
    const container = document.createElement("div");
    w.run.mount(container);
    await settle();
    const ws = w.server.current!;
    w.server.open({ role: "overlay", streams: ["state", "palette", "levels", "bands", "beats", "preset"], hz: 30 });
    ws.say({ type: "state", state: null, track: null });
    await settle();
    expect(w.last()).toMatchObject({ state: null, track: null, artwork: null });
    const playing = (key: string) => ({ type: "state", state: { track_id: null, position: 1, duration: 200, playing: true, rate: 1, at: w.time.now, basis: "measured", reason: null, mode: "view" }, track: { key, title: "Night Drive", artists: ["Kai"], artwork: true } });
    ws.say(playing(KEY));
    await settle();
    w.time.advance(1300); // the lyrics are asked for once more
    await settle();
    expect(w.last()).toMatchObject({ track: { key: KEY, title: "Night Drive" }, artwork: "blob:1", lyrics: null });
    expect(w.asked.filter((u) => u.includes("/lyrics"))).toHaveLength(2);
    ws.say(playing("k_track_2"));
    await settle();
    w.time.advance(1300);
    await settle();
    expect(w.urls.revoked).toEqual(["blob:1"]);
    expect(w.last().artwork).toBe("blob:2");
    await vi.waitFor(() => {
      w.paint();
      expect(container.childElementCount).toBe(1);
    });
  });

  it("loads what to draw again when its owner changed it, and stops when its address was replaced", async () => {
    const w = world([page(), page({ options: options({ fps: 20 }) })]);
    runs.push(w.run);
    await settle();
    const ws = w.server.current!;
    w.server.open({ role: "overlay" });
    ws.say({ type: "command", action: "reload" });
    await settle();
    expect(w.last().options?.fps).toBe(20);
    expect(ws.last("subscribe")).toMatchObject({ hz: 20 });
    ws.drop(CLOSE.UNAUTHENTICATED);
    await settle();
    expect(w.last().phase).toBe("gone");
    expect(w.last().options).toBeNull();
  });

  it("previews options not saved yet without asking for more than the server sends", async () => {
    const w = world([page()]);
    runs.push(w.run);
    await settle();
    const moved: OverlayElement[] = [newElement("visual", []), newElement("spectrum", [])];
    w.run.preview(options({ elements: moved, show: { ...options().show, album: true } }));
    expect(w.last().options?.elements.map((e) => e.kind)).toEqual(["visual", "spectrum"]);
    w.run.preview(null);
    expect(w.last().options?.elements.map((e) => e.kind)).toEqual(["visual", "track", "artwork"]);
  });

  it("draws nothing for a secret that doesn't work, and looks again later", async () => {
    const w = world([]);
    runs.push(w.run);
    await settle();
    expect(w.last().phase).toBe("gone");
    expect(w.server.sockets).toHaveLength(0);
    w.time.advance(60_000);
    await settle();
    expect(w.asked.filter((u) => u.endsWith("/overlay"))).toHaveLength(2);
  });
});
